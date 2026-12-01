import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from astrbot.builtin_stars.haulbot_feishu_employee.adapter import (
    FeishuEmployeeAdapter,
    safe_status,
)
from astrbot.core.message.components import At, File, Image, Plain, Reply
from astrbot.core.message.message_event_result import (
    MessageChain,
    MessageEventResult,
)
from astrbot.builtin_stars.haulbot_feishu_employee.worker_client import (
    WorkerClient,
    WorkerError,
)


@pytest.fixture
def adapter(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "astrbot.builtin_stars.haulbot_feishu_employee.adapter.get_astrbot_plugin_data_path",
        lambda: str(tmp_path),
    )
    result = FeishuEmployeeAdapter(
        {
            "id": "employee",
            "app_id": "test-app",
            "app_secret": "test-secret",
            "allowed_chat_ids": ["chat"],
        },
        {},
        asyncio.Queue(),
    )
    result.employee_status = {
        "status": "running",
        "account": {"open_id": "self", "tenant_key": "tenant", "name": "Employee"},
    }
    result.worker = SimpleNamespace(
        request=AsyncMock(return_value={"identity": "user", "message_id": "sent"})
    )
    return result


def inbound(**changes):
    return {
        "message_id": "incoming",
        "chat_id": "chat",
        "chat_type": "group",
        "message_type": "text",
        "content": json.dumps({"text": "@_user_1 hello"}),
        "sender_id": "colleague",
        "sender_name": "Colleague",
        "self_id": "self",
        "tenant_key": "tenant",
        "mentions": [{"id": "self", "name": "Employee", "key": "@_user_1"}],
        "thread_id": "thread",
        "root_id": "root",
        "parent_id": "parent",
        "attachments": [],
        **changes,
    }


def test_event_preserves_identity_thread_and_real_mention(adapter):
    event = adapter.create_inbound_event(inbound())
    assert event.get_sender_id() == "colleague"
    assert event.get_self_id() == "self"
    assert event.role == "member"
    assert event.get_group_id() == "chat"
    assert any(
        isinstance(part, At) and part.qq == "self" for part in event.get_messages()
    )
    assert "hello" in event.message_str
    assert (
        event.unified_msg_origin
        != adapter.create_inbound_event(inbound(thread_id="other")).unified_msg_origin
    )
    assert event.get_extra("feishu_parent_id") == "parent"


@pytest.mark.parametrize(
    "changes",
    [
        {"tenant_key": "other"},
        {"self_id": "other"},
        {"chat_id": "not-allowed"},
        {"sender_id": "self"},
        {"sender_id": ""},
        {"message_id": ""},
    ],
)
def test_untrusted_inbound_is_rejected(adapter, changes):
    with pytest.raises(ValueError):
        adapter.create_inbound_event(inbound(**changes))


def test_media_is_confined_to_instance_directory(adapter, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("private")
    with pytest.raises(ValueError):
        adapter.create_inbound_event(
            inbound(attachments=[{"type": "file", "path": str(outside), "name": "x"}])
        )
    adapter.data_dir.mkdir(parents=True)
    inside = adapter.data_dir / "attachment.txt"
    inside.write_text("document")
    event = adapter.create_inbound_event(
        inbound(attachments=[{"type": "file", "path": str(inside), "name": "x"}])
    )
    assert any(isinstance(part, File) for part in event.get_messages())
    assert str(inside) in event._temporary_local_files


@pytest.mark.asyncio
async def test_reply_uses_bound_target_and_stable_keys(adapter):
    from astrbot.core.platform.astr_message_event import streaming_response_event

    event = adapter.create_inbound_event(inbound())
    token = streaming_response_event.set(event)
    try:
        await event.send(MessageChain([Plain("answer")]))
    finally:
        streaming_response_event.reset(token)
    method, params = adapter.worker.request.await_args.args
    assert method == "send"
    assert params["chat_id"] == "chat"
    assert params["thread_id"] == "thread"
    assert params["reply_to"] == "incoming"
    assert params["inbound_id"] == "incoming"
    assert params["idempotency_key"]
    assert event._has_send_oper


@pytest.mark.asyncio
async def test_processing_receipt_acknowledges_silent_pipeline_end(adapter):
    task = asyncio.create_task(adapter.handle_inbound(inbound()))
    event = await adapter._event_queue.get()
    await asyncio.sleep(0)
    adapter.worker.request.assert_not_awaited()
    event.request_processing_receipt().set_result(None)
    await task
    assert adapter.worker.request.await_args.args == (
        "complete",
        {"message_id": "incoming", "outcome": "completed"},
    )


def test_status_never_exposes_credentials():
    result = safe_status(
        {
            "status": "authorized",
            "account": {"open_id": "u", "tenant_key": "t", "access_token": "secret"},
            "scope": ["im:message"],
            "device_code": "secret",
            "app_secret": "secret",
        }
    )
    assert "secret" not in json.dumps(result)
    assert result["account"] == {"open_id": "u", "tenant_key": "t", "name": ""}


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", [False, True])
async def test_receipt_failure_or_cancel_does_not_confirm_completion(
    adapter, cancelled
):
    task = asyncio.create_task(adapter.handle_inbound(inbound()))
    event = await adapter._event_queue.get()
    receipt = event.request_processing_receipt()
    if cancelled:
        receipt.cancel()
    else:
        receipt.set_exception(RuntimeError("private backend detail"))
    await task
    outcome = adapter.worker.request.await_args.args[1]
    assert outcome["outcome"] == ("cancelled" if cancelled else "failed")
    assert "private" not in json.dumps(outcome)


@pytest.mark.asyncio
async def test_bot_identity_send_is_rejected(adapter):
    adapter.worker.request.return_value = {"identity": "bot", "message_id": "sent"}
    with pytest.raises(WorkerError):
        await adapter.send_chain(
            MessageChain([Plain("hello")]),
            {"chat_id": "chat", "inbound_id": "incoming"},
        )


@pytest.mark.asyncio
async def test_worker_protocol_handles_concurrency_redacts_errors_and_shutdown(
    tmp_path,
):
    script = tmp_path / "fake_worker.py"
    script.write_text("""import json,sys
for line in sys.stdin:
 frame=json.loads(line)
 if frame['method']=='fail':
  output={'id':frame['id'],'ok':False,'error':{'message':'test-secret rejected'}}
 else:
  output={'id':frame['id'],'ok':True,'result':{'method':frame['method']}}
 print(json.dumps(output),flush=True)
 if frame['method']=='shutdown': break
""")
    client = WorkerClient(lambda *_: None, secrets=("test-secret",))
    await client.open(Path(sys.executable), script)
    try:
        outputs = await asyncio.gather(client.request("one"), client.request("two"))
        assert [item["method"] for item in outputs] == ["one", "two"]
        with pytest.raises(WorkerError, match=r"\[redacted\] rejected"):
            await client.request("fail")
    finally:
        await client.close()
    assert client.process.returncode == 0
    assert not client._pending


@pytest.mark.asyncio
async def test_worker_eof_fails_pending_without_retry(tmp_path):
    script = tmp_path / "fake_worker.py"
    script.write_text("import sys\nsys.stdin.readline()\n")
    client = WorkerClient(lambda *_: None)
    await client.open(Path(sys.executable), script)
    try:
        with pytest.raises(WorkerError, match="disconnected"):
            await client.request("one")
        assert client._sequence == 1
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_plugin_lifecycle_registers_and_resumes_only_after_host_start():
    from astrbot.builtin_stars.haulbot_feishu_employee.main import Main
    from astrbot.core.platform.register import platform_cls_map

    configs = [
        {"id": "employee", "type": "feishu_employee", "enable": True},
        {"id": "disabled", "type": "feishu_employee", "enable": False},
        {"id": "other", "type": "lark", "enable": True},
    ]
    manager = SimpleNamespace(
        initialized=False,
        platforms_config=configs,
        resume_platform=AsyncMock(),
        suspend_platform=AsyncMock(),
    )
    apis = []
    context = SimpleNamespace(platform_manager=manager, registered_web_apis=apis)
    context.register_web_api = lambda *args: apis.append(args)
    plugin = Main(context)
    try:
        await plugin.initialize()
        assert "feishu_employee" in platform_cls_map
        manager.resume_platform.assert_not_awaited()
        await plugin.terminate()
        assert "feishu_employee" not in platform_cls_map
        assert not apis
        manager.initialized = True
        await plugin.initialize()
        manager.resume_platform.assert_awaited_once_with(configs[0])
    finally:
        await plugin.terminate()


@pytest.mark.asyncio
async def test_status_api_requires_dashboard_identity_and_returns_envelope(adapter):
    from astrbot.api.web import bind_request_context
    from astrbot.builtin_stars.haulbot_feishu_employee.main import Main

    plugin = Main(SimpleNamespace(get_platform_inst=lambda _: adapter))
    with bind_request_context(SimpleNamespace(username=None)):
        with pytest.raises(PermissionError):
            await plugin.status("employee")
    adapter.auth_status = AsyncMock(
        return_value={
            "status": "authorized",
            "account": {"open_id": "self", "tenant_key": "tenant"},
        }
    )
    with bind_request_context(SimpleNamespace(username="dashboard-user")):
        response = await plugin.status("employee")
    assert json.loads(response.body)["data"]["status"] == "authorized"


@pytest.mark.asyncio
async def test_restored_authorization_starts_without_opening_dashboard(
    tmp_path, monkeypatch
):
    import astrbot.builtin_stars.haulbot_feishu_employee.adapter as module

    root = tmp_path / "plugin"
    (root / "runtime").mkdir(parents=True)
    suffix = ".exe" if module.os.name == "nt" else ""
    for name in (f"node{suffix}", f"lark-cli{suffix}"):
        (root / "runtime" / name).touch()
    monkeypatch.setattr(module, "__file__", str(root / "adapter.py"))
    monkeypatch.setattr(
        module, "get_astrbot_plugin_data_path", lambda: str(tmp_path / "data")
    )
    started = asyncio.Event()
    calls = []

    class FakeWorker:
        def __init__(self, *args, **kwargs):
            pass

        async def open(self, node, entry):
            assert node == root / "runtime" / f"node{suffix}"
            assert entry == root / "worker/main.mjs"

        async def request(self, method, params=None, **kwargs):
            calls.append(method)
            if method == "configure":
                return {"status": "unauthorized"}
            if method == "auth.status":
                return {
                    "status": "authorized",
                    "account": {"open_id": "self", "tenant_key": "tenant"},
                }
            if method == "start":
                started.set()
                return {
                    "status": "running",
                    "account": {"open_id": "self", "tenant_key": "tenant"},
                }

        async def wait(self):
            await asyncio.Event().wait()

        async def close(self):
            pass

    monkeypatch.setattr(module, "WorkerClient", FakeWorker)
    target = module.FeishuEmployeeAdapter(
        {
            "id": "employee",
            "app_id": "app",
            "app_secret": "secret",
            "allowed_chat_ids": ["chat"],
        },
        {},
        asyncio.Queue(),
    )
    task = asyncio.create_task(target.run())
    try:
        await asyncio.wait_for(started.wait(), 1)
        assert calls == ["configure", "auth.status", "start"]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_root_reference_without_thread_does_not_split_a_chat(adapter):
    first = adapter.create_inbound_event(inbound(thread_id="", root_id="first-root"))
    second = adapter.create_inbound_event(inbound(thread_id="", root_id="second-root"))
    assert first.unified_msg_origin == second.unified_msg_origin
    assert first.target["thread_id"] == ""


def test_truthful_parent_quote_and_rich_text_reach_core(adapter):
    event = adapter.create_inbound_event(
        inbound(
            message_type="post",
            content=json.dumps(
                {
                    "title": "Question",
                    "content": [
                        [{"tag": "a", "text": "source", "href": "https://example.com"}]
                    ],
                }
            ),
            reply={
                "message_id": "parent",
                "sender_id": "author",
                "sender_name": "Author",
                "message_type": "text",
                "content": json.dumps({"text": "original answer"}),
            },
        )
    )
    assert event.message_str == "Question\nsource (https://example.com)"
    quote = next(part for part in event.get_messages() if isinstance(part, Reply))
    assert quote.id == "parent"
    assert quote.sender_id == "author"
    assert quote.message_str == "original answer"
    assert quote.chain[0].text == "original answer"


def test_unmatched_parent_quote_is_not_injected(adapter):
    event = adapter.create_inbound_event(
        inbound(reply={"message_id": "another", "sender_id": "author", "content": "{}"})
    )
    assert not any(isinstance(part, Reply) for part in event.get_messages())


@pytest.mark.asyncio
async def test_mixed_output_is_all_handed_off_when_first_delivery_fails(
    adapter, tmp_path
):
    image = tmp_path / "result.png"
    image.write_bytes(b"image payload")
    file = tmp_path / "result.txt"
    file.write_text("document")
    retained = []

    async def send(method, params):
        retained.append(params)
        if params["kind"] == "text":
            raise WorkerError("Temporary delivery failure; output is retained")
        return {"identity": "user", "message_id": params["kind"]}

    adapter.worker.request.side_effect = send
    event = adapter.create_inbound_event(inbound())
    with pytest.raises(WorkerError, match="retained"):
        await adapter.send_chain(
            MessageChain(
                [
                    Plain("answer"),
                    Image.fromFileSystem(str(image)),
                    File(name="result", file=str(file)),
                ]
            ),
            event.target,
            event,
        )
    assert [part["kind"] for part in retained] == ["text", "image", "file"]
    assert len({part["idempotency_key"] for part in retained}) == 3
    assert all(part["inbound_id"] == "incoming" for part in retained)


@pytest.mark.asyncio
async def test_respond_stage_swallowed_send_failure_is_not_completed(
    adapter, monkeypatch
):
    from astrbot.core.pipeline.respond.stage import RespondStage

    async def failed_image_conversion(self):
        raise ValueError("private image conversion detail")

    monkeypatch.setattr(Image, "convert_to_file_path", failed_image_conversion)
    monkeypatch.setattr(
        "astrbot.core.pipeline.respond.stage.call_event_hook",
        AsyncMock(return_value=False),
    )
    task = asyncio.create_task(adapter.handle_inbound(inbound()))
    event = await adapter._event_queue.get()
    event.set_result(MessageEventResult(chain=[Image(file="unavailable.png")]))
    stage = RespondStage()
    stage.config = {"provider_settings": {}}
    stage.platform_settings = {"path_mapping": []}
    stage.enable_seg = False

    await stage.process(event)
    assert event.get_result() is None
    event.request_processing_receipt().set_result(None)
    await task

    method, completion = adapter.worker.request.await_args.args
    assert method == "complete"
    assert completion["outcome"] == "failed"
    assert "private" not in json.dumps(completion)
    assert adapter.worker.request.await_count == 1
    assert adapter._event_queue.empty()


@pytest.mark.asyncio
async def test_streaming_send_failure_is_retained_when_caller_handles_error(adapter):
    task = asyncio.create_task(adapter.handle_inbound(inbound()))
    event = await adapter._event_queue.get()
    adapter.send_chain = AsyncMock(side_effect=WorkerError("private delivery detail"))

    async def chunks():
        yield MessageChain([Plain("answer")])

    with pytest.raises(WorkerError):
        await event.send_streaming(chunks())
    event.request_processing_receipt().set_result(None)
    await task
    assert adapter.worker.request.await_args.args[1]["outcome"] == "failed"
    adapter.send_chain.assert_awaited_once()
