import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from astrbot.builtin_stars.haulbot_feishu_employee.adapter import (
    FeishuEmployeeAdapter,
)
from astrbot.builtin_stars.haulbot_feishu_employee.connection import (
    EmployeeConnection,
    safe_status,
)
from astrbot.builtin_stars.haulbot_feishu_employee.worker_client import (
    WorkerClient,
    WorkerError,
)
from astrbot.core.message.components import At, File, Image, Plain, Reply
from astrbot.core.message.message_event_result import (
    MessageChain,
    MessageEventResult,
)


@pytest.fixture
def adapter(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "astrbot.builtin_stars.haulbot_feishu_employee.connection.get_astrbot_plugin_data_path",
        lambda: str(tmp_path),
    )
    connection = EmployeeConnection()
    monkeypatch.setattr(FeishuEmployeeAdapter, "shared_account", connection)
    result = FeishuEmployeeAdapter(
        {
            "id": "employee",
            "name": "Employee bot",
            "group_targets": [{"id": "oc_chat", "name": "Group"}],
            "private_targets": [],
        },
        {},
        asyncio.Queue(),
    )
    connection.employee_status = {
        "status": "running",
        "app_ready": True,
        "account": {"open_id": "self", "tenant_key": "tenant", "name": "Employee"},
    }
    connection.worker = SimpleNamespace(
        request=AsyncMock(return_value={"identity": "user", "message_id": "sent"})
    )
    return result


def inbound(**changes):
    return {
        "bot_id": "employee",
        "message_id": "incoming",
        "chat_id": "oc_chat",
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
    assert event.get_group_id() == "oc_chat"
    assert any(
        isinstance(part, At) and part.qq == "self" for part in event.get_messages()
    )
    assert "hello" in event.message_str
    assert (
        event.unified_msg_origin
        != adapter.create_inbound_event(inbound(thread_id="other")).unified_msg_origin
    )
    assert event.get_extra("feishu_parent_id") == "parent"


@pytest.mark.asyncio
async def test_retrieval_query_carries_group_name_recent_lines_and_speaker(adapter):
    from astrbot.core.platform.astr_message_event import RETRIEVAL_QUERY_EXTRA

    first = adapter.create_inbound_event(
        inbound(chat_name="Ops group", content=json.dumps({"text": "Is it ready?"}))
    )
    assert first.message_obj.group.group_name == "Ops group"
    assert first.get_extra(RETRIEVAL_QUERY_EXTRA) == (
        "Colleague: Is it ready?\n群聊：Ops group"
    )
    await adapter.send_chain(MessageChain([Plain("Tomorrow.")]), first.target, first)
    second = adapter.create_inbound_event(
        inbound(
            message_id="next",
            chat_name="Ops group",
            content=json.dumps({"text": "That batch?"}),
        )
    )
    assert second.get_extra(RETRIEVAL_QUERY_EXTRA) == (
        "Colleague: That batch?\n群聊：Ops group\n我: Tomorrow.\nColleague: Is it ready?"
    )
    # The model still sees only the original message.
    assert second.message_str == "That batch?"
    other_thread = adapter.create_inbound_event(inbound(thread_id="other"))
    assert other_thread.get_extra(RETRIEVAL_QUERY_EXTRA) == "Colleague: hello"


@pytest.mark.asyncio
async def test_retrieval_query_leads_with_the_current_line_and_stays_short(adapter):
    from astrbot.core.platform.astr_message_event import RETRIEVAL_QUERY_EXTRA

    for index in range(3):
        event = adapter.create_inbound_event(
            inbound(
                message_id=f"m{index}",
                chat_name="Ops group",
                content=json.dumps({"text": f"Line {index} " + "x" * 100}),
            )
        )
    query = event.get_extra(RETRIEVAL_QUERY_EXTRA)
    lines = query.split("\n")
    assert lines[0].startswith("Colleague: Line 2") and lines[1] == "群聊：Ops group"
    assert lines[2].startswith("Colleague: Line 1") and lines[3].startswith(
        "Colleague: Line 0"
    )
    assert len(lines[0]) <= 400 and all(len(line) <= 150 for line in lines[1:])
    assert len(query) <= 500
    nameless = adapter.create_inbound_event(
        inbound(message_id="anon", sender_name="", thread_id="anon-thread")
    )
    assert nameless.get_extra(RETRIEVAL_QUERY_EXTRA) == "对方: hello"
    assert "colleague" not in nameless.get_extra(RETRIEVAL_QUERY_EXTRA)


def test_retrieval_query_keeps_most_of_a_long_current_line(adapter):
    from astrbot.core.platform.astr_message_event import RETRIEVAL_QUERY_EXTRA

    adapter.create_inbound_event(
        inbound(
            message_id="early",
            chat_name="Ops group",
            content=json.dumps({"text": "z" * 300}),
        )
    )
    event = adapter.create_inbound_event(
        inbound(
            message_id="long",
            chat_name="Ops group",
            content=json.dumps({"text": "y" * 600}),
        )
    )
    query = "Colleague: " + "y" * 389
    assert event.get_extra(RETRIEVAL_QUERY_EXTRA) == query + "\n群聊：Ops group"
    later = adapter.create_inbound_event(
        inbound(
            message_id="later",
            chat_name="Ops group",
            content=json.dumps({"text": "ok"}),
        )
    )
    context = later.get_extra(RETRIEVAL_QUERY_EXTRA).split("\n")[2:]
    # Earlier lines are context: each is cut to 150 characters.
    assert context == ["Colleague: " + "y" * 139, "Colleague: " + "z" * 139]
    assert len(event.get_extra(RETRIEVAL_QUERY_EXTRA)) <= 500


def test_recent_lines_keep_only_the_latest_sessions(adapter, monkeypatch):
    from astrbot.builtin_stars.haulbot_feishu_employee import adapter as module

    monkeypatch.setattr(module, "RECENT_SESSIONS", 3)
    for index in range(5):
        adapter.create_inbound_event(
            inbound(message_id=f"s{index}", thread_id=f"t{index}")
        )
    assert len(adapter._recent) == 3
    assert [key.rsplit("/", 1)[1] for key in adapter._recent] == ["t2", "t3", "t4"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "platform, settings, expected",
    [
        (
            "feishu_employee",
            {},
            "<system_reminder>发言人：Colleague\n群聊：Ops group</system_reminder>",
        ),
        ("feishu_employee", {"identifier": True, "group_name_display": True}, None),
        ("aiocqhttp", {}, None),
    ],
)
async def test_reply_prompt_names_speaker_and_group_only_for_the_employee(
    platform, settings, expected
):
    from astrbot.builtin_stars.haulbot_feishu_employee.main import Main
    from astrbot.core.provider.entities import ProviderRequest

    context = SimpleNamespace(
        get_config=lambda umo=None: {"provider_settings": settings}
    )
    plugin = Main(context)
    event = SimpleNamespace(
        get_platform_name=lambda: platform,
        get_sender_name=lambda: "Colleague",
        unified_msg_origin="bot:GroupMessage:chat",
        message_obj=SimpleNamespace(group=SimpleNamespace(group_name="Ops group")),
    )
    req = ProviderRequest(prompt="hello")
    await plugin.employee_reply_context(event, req)
    assert [part.text for part in req.extra_user_content_parts] == (
        [expected] if expected else []
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"tenant_key": "other"},
        {"self_id": "other"},
        {"chat_id": "not-allowed"},
        {"sender_id": "self"},
        {"sender_id": ""},
        {"message_id": ""},
        {"bot_id": "another-bot"},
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
    assert params["bot_id"] == "employee"
    assert params["chat_id"] == "oc_chat"
    assert params["thread_id"] == "thread"
    assert params["reply_to"] == "incoming"
    assert params["inbound_id"] == "incoming"
    assert params["idempotency_key"]
    assert event._has_send_oper


@pytest.mark.asyncio
async def test_employee_text_reply_renders_markdown_without_mutating_chain(adapter):
    from astrbot.core.provider.entities import LLMResponse

    original = "今天是 **星期三**，计算 2 * 3，代码 `**literal**`。"
    chain = MessageChain([Plain(original)])
    response = LLMResponse(
        role="assistant", completion_text=original, result_chain=chain
    )
    event = adapter.create_inbound_event(inbound())

    await adapter.send_chain(response.result_chain, event.target, event)

    method, params = adapter.worker.request.await_args.args
    assert method == "send"
    assert params["kind"] == "text"
    assert params["text"] == "今天是 星期三，计算 2 * 3，代码 **literal**。"
    assert chain.chain[0].text == original
    assert response.completion_text == original
    assert response.result_chain.chain[0].text == original


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("**星期三**，*天气* _晴朗_，~~旧安排~~", "星期三，天气 晴朗，旧安排"),
        (
            '```python\nvalue = "**literal**"\nresult = 2 * 3\n```',
            'value = "**literal**"\nresult = 2 * 3',
        ),
    ],
    ids=["inline-formatting", "fenced-code"],
)
async def test_employee_text_keeps_content_when_removing_formatting(
    adapter, source, expected
):
    event = adapter.create_inbound_event(inbound())

    await adapter.send_chain(MessageChain([Plain(source)]), event.target)

    assert adapter.worker.request.await_args.args[1]["text"].strip() == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "😀 [官网](https://example.com/a) 与 [文档](https://example.com/b?q=1#part)",
            "😀 官网 (https://example.com/a) 与 文档 (https://example.com/b?q=1#part)",
        ),
        (
            "网址 https://example.com/report 与 [https://example.com/help](https://example.com/help)",
            "网址 https://example.com/report 与 https://example.com/help",
        ),
    ],
    ids=["emoji-and-multiple-links", "bare-and-self-label-urls"],
)
async def test_employee_text_preserves_link_labels_and_destinations(
    adapter, source, expected
):
    event = adapter.create_inbound_event(inbound())

    await adapter.send_chain(MessageChain([Plain(source)]), event.target)

    assert adapter.worker.request.await_args.args[1]["text"] == expected


@pytest.mark.asyncio
async def test_employee_text_keeps_paragraphs_lists_and_table_values_readable(adapter):
    source = (
        "# 工作安排\n\n第一段：**交付**。\n\n第二段：*复核*。\n\n"
        "- 仓库：A\n- 件数：2\n\n"
        "| 项目 | 数量 |\n| --- | --- |\n| 苹果 | 3 |\n| 梨 | 5 |"
    )
    event = adapter.create_inbound_event(inbound())

    await adapter.send_chain(MessageChain([Plain(source)]), event.target)

    text = adapter.worker.request.await_args.args[1]["text"]
    assert text.splitlines()[0] == "工作安排"
    assert "第一段：交付。\n\n第二段：复核。" in text
    assert all(
        value in text
        for value in ["仓库：A", "件数：2", "项目", "数量", "苹果", "3", "梨", "5"]
    )
    assert "**" not in text
    assert "| --- | --- |" not in text


@pytest.mark.asyncio
async def test_employee_text_does_not_change_shared_markdown_config(
    adapter, monkeypatch
):
    from telegramify_markdown.config import get_runtime_config

    symbols = get_runtime_config().markdown_symbol
    monkeypatch.setattr(symbols, "heading_level_2", "CUSTOM-TG-HEADING")
    event = adapter.create_inbound_event(inbound())

    await adapter.send_chain(MessageChain([Plain("## 标题")]), event.target)

    assert adapter.worker.request.await_args.args[1]["text"] == "标题"
    assert symbols.heading_level_2 == "CUSTOM-TG-HEADING"
    assert get_runtime_config().markdown_symbol.heading_level_2 == "CUSTOM-TG-HEADING"


@pytest.mark.asyncio
async def test_employee_streaming_joins_markdown_and_preserves_original_chunks(adapter):
    event = adapter.create_inbound_event(inbound())
    chunks = [
        MessageChain([Plain("今天是 **星")]),
        MessageChain([Plain("期三**，请看 [文")]),
        MessageChain([Plain("档](https://example.com/help)。")]),
    ]
    originals = [chunk.chain[0].text for chunk in chunks]

    async def stream():
        yield MessageChain([Plain("private reasoning")], type="reasoning")
        for chunk in chunks:
            yield chunk

    await event.send_streaming(stream())

    adapter.worker.request.assert_awaited_once()
    text = adapter.worker.request.await_args.args[1]["text"]
    assert text == "今天是 星期三，请看 文档 (https://example.com/help)。"
    assert [chunk.chain[0].text for chunk in chunks] == originals


@pytest.mark.asyncio
async def test_employee_proactive_send_uses_the_same_plain_text_projection(adapter):
    from astrbot.core.platform.message_session import MessageSession

    event = adapter.create_inbound_event(inbound())
    session = MessageSession.from_str(event.unified_msg_origin)
    chain = MessageChain(
        [Plain("**主动"), Plain("提醒**：[文档](https://example.com/help)")]
    )

    await adapter.send_by_session(session, chain)

    method, params = adapter.worker.request.await_args.args
    assert method == "send"
    assert params["text"] == "主动提醒：文档 (https://example.com/help)"
    assert params["chat_id"] == "oc_chat"
    assert params["thread_id"] == "thread"
    assert [part.text for part in chain.chain] == [
        "**主动",
        "提醒**：[文档](https://example.com/help)",
    ]


@pytest.mark.asyncio
async def test_employee_text_projection_keeps_media_and_stable_delivery_keys(
    adapter, tmp_path
):
    image = tmp_path / "result.png"
    image.write_bytes(b"image payload")
    document = tmp_path / "result.txt"
    document.write_text("document")
    chain = MessageChain(
        [
            Plain("**附"),
            Plain("件**"),
            Image.fromFileSystem(str(image)),
            File(name="result", file=str(document)),
        ]
    )

    for _ in range(2):
        event = adapter.create_inbound_event(inbound())
        await adapter.send_chain(chain, event.target, event)

    sent = [call.args[1] for call in adapter.worker.request.await_args_list]
    assert [part["kind"] for part in sent[:3]] == ["text", "image", "file"]
    assert sent[0]["text"] == "附件"
    assert sent[1]["path"] == str(image)
    assert sent[2]["path"] == str(document)
    keys = [part["idempotency_key"] for part in sent]
    assert len(set(keys[:3])) == 3
    assert keys[:3] == keys[3:]
    assert all(part["inbound_id"] == "incoming" for part in sent)


@pytest.mark.asyncio
async def test_employee_formatting_only_text_does_not_block_media(adapter, tmp_path):
    image = tmp_path / "result.png"
    image.write_bytes(b"image payload")
    event = adapter.create_inbound_event(inbound())

    await adapter.send_chain(
        MessageChain([Plain("```\n```"), Image.fromFileSystem(str(image))]),
        event.target,
    )

    adapter.worker.request.assert_awaited_once()
    assert adapter.worker.request.await_args.args[1]["kind"] == "image"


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
        {"bot_id": "employee", "message_id": "incoming", "outcome": "completed"},
    )


def test_status_never_exposes_credentials():
    result = safe_status(
        {
            "status": "authorized",
            "account": {"open_id": "u", "tenant_key": "t", "access_token": "secret"},
            "scope": ["im:message"],
            "missing_scopes": [
                "im:message.send_as_user",
                {"access_token": "secret"},
            ],
            "device_code": "secret",
            "app_secret": "secret",
        }
    )
    assert "secret" not in json.dumps(result)
    assert result["account"] == {"open_id": "u", "tenant_key": "t", "name": ""}
    assert result["missing_scopes"] == ["im:message.send_as_user"]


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
            {"bot_id": "employee", "chat_id": "oc_chat", "inbound_id": "incoming"},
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
  output={'id':frame['id'],'ok':False,'error':{'code':'SOURCE_FAILED','message':'test-secret rejected'}}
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
        with pytest.raises(WorkerError, match=r"\[redacted\] rejected") as failure:
            await client.request("fail")
        assert failure.value.code == "SOURCE_FAILED"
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
        {
            "id": "employee",
            "type": "feishu_employee",
            "enable": True,
            "group_targets": [{"id": "oc_group", "name": "Group"}],
            "private_targets": [],
        },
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
        assert {(path, tuple(methods)) for path, _, methods, _ in apis} == {
            ("/haulbot_feishu_employee/account", ("GET",)),
            ("/haulbot_feishu_employee/authorize", ("POST",)),
            ("/haulbot_feishu_employee/targets", ("GET",)),
            ("/haulbot_feishu_employee/validate", ("POST",)),
        }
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

    plugin = Main(SimpleNamespace())
    plugin.connection = adapter.connection
    with bind_request_context(SimpleNamespace(username=None)):
        with pytest.raises(PermissionError):
            await plugin.status()
    adapter.connection.auth_status = AsyncMock(
        return_value={
            "status": "authorized",
            "account": {"open_id": "self", "tenant_key": "tenant"},
        }
    )
    with bind_request_context(SimpleNamespace(username="dashboard-user")):
        response = await plugin.status()
    assert json.loads(response.body)["data"]["status"] == "authorized"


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


@pytest.fixture
def qr_connection(adapter, monkeypatch):
    import astrbot.builtin_stars.haulbot_feishu_employee.connection as module
    from astrbot.core.platform.sources.lark.app_registration import LarkAppRegistration

    clock = SimpleNamespace(now=1000.0)
    clock.monotonic = lambda: clock.now
    monkeypatch.setattr(module, "time", clock)
    state = {"status": "unauthorized", "app_ready": False}
    calls = []

    async def request(method, params=None, **kwargs):
        calls.append((method, params))
        if method == "app.configure":
            state.update(status="unauthorized", app_ready=True)
        elif method == "auth.start":
            state.update(status="authorizing")
            return {
                "verification_url": "https://accounts.feishu.cn/verify?code=employee-code",
                "user_code": "employee-code",
                "expires_in": 600,
                "device_code": "never-exposed",
            }
        elif method == "start":
            state.update(status="running")
        elif method == "stop":
            state.update(status="authorized")
        elif method != "auth.status":
            raise AssertionError(method)
        return dict(state)

    worker = SimpleNamespace(
        request=AsyncMock(side_effect=request),
        secrets=(),
        close=AsyncMock(),
    )
    connection = adapter.connection
    connection.worker = worker
    connection.employee_status = safe_status(state)
    connection.ensure_started = AsyncMock()
    connection.adapters[adapter.config["id"]] = adapter
    registration = LarkAppRegistration(
        device_code="private-registration-device",
        user_code="application-code",
        verification_uri="https://open.feishu.cn/page/cli",
        verification_uri_complete="https://open.feishu.cn/page/cli?user_code=application-code",
        expires_in=300,
        interval=5,
    )
    begin = AsyncMock(return_value=registration)
    poll = AsyncMock(
        return_value={
            "status": "created",
            "app_id": "registered-test-app",
            "app_secret": "registered-test-secret",
            "tenant_brand": "feishu",
        }
    )
    monkeypatch.setattr(module, "request_app_registration", begin)
    monkeypatch.setattr(module, "poll_app_registration_once", poll)
    return SimpleNamespace(
        connection=connection,
        adapter=adapter,
        worker=worker,
        clock=clock,
        state=state,
        calls=calls,
        registration=registration,
        begin=begin,
        poll=poll,
    )


def test_employee_config_has_no_manual_application_fields():
    from astrbot.builtin_stars.haulbot_feishu_employee.adapter import (
        DEFAULT_CONFIG,
        SCHEMA,
    )

    assert "app_id" not in DEFAULT_CONFIG and "app_secret" not in DEFAULT_CONFIG
    assert "app_id" not in SCHEMA and "app_secret" not in SCHEMA
    assert "allow_all_chats" not in DEFAULT_CONFIG
    assert "allowed_chat_ids" not in DEFAULT_CONFIG
    assert DEFAULT_CONFIG["group_targets"] == []
    assert DEFAULT_CONFIG["private_targets"] == []


@pytest.mark.asyncio
async def test_status_before_scan_does_not_register_an_application(qr_connection):
    s = qr_connection
    result = await s.connection.auth_status()
    assert result["status"] == "unauthorized"
    assert result["app_ready"] is False
    assert result["authorization"] is None
    s.begin.assert_not_awaited()
    s.poll.assert_not_awaited()


@pytest.mark.asyncio
async def test_application_authorization_exists_before_any_bot_is_saved(qr_connection):
    s = qr_connection
    s.connection.adapters.clear()
    result = await s.connection.auth_start()
    assert result["authorization"]["stage"] == "application"
    assert result["status"] == "authorizing"
    assert not s.connection.adapters
    s.begin.assert_awaited_once()
    s.poll.assert_not_awaited()


@pytest.mark.asyncio
async def test_partial_employee_grant_remains_readable_and_can_be_reauthorized(
    qr_connection,
):
    s = qr_connection
    s.state.update(
        status="unauthorized",
        app_ready=True,
        scope=["offline_access", "search:message", "im:message", "im:resource"],
        missing_scopes=["im:message.send_as_user"],
        last_error="Missing required employee permissions: im:message.send_as_user",
    )
    status = await s.connection.auth_status()
    assert status["status"] == "unauthorized"
    assert status["app_ready"] is True
    assert status["missing_scopes"] == ["im:message.send_as_user"]
    assert not any(method == "start" for method, _ in s.calls)

    authorization = await s.connection.auth_start()
    assert authorization["status"] == "authorizing"
    assert authorization["app_ready"] is True
    assert authorization["authorization"]["stage"] == "employee"
    assert sum(method == "auth.start" for method, _ in s.calls) == 1
    s.begin.assert_not_awaited()
    s.poll.assert_not_awaited()
    assert not any(method == "app.configure" for method, _ in s.calls)


@pytest.mark.asyncio
async def test_application_scan_automatically_advances_to_employee_scan(qr_connection):
    s = qr_connection
    application = await s.connection.auth_start()
    assert application["status"] == "authorizing"
    assert application["app_ready"] is False
    assert application["authorization"]["stage"] == "application"
    assert application["authorization"]["user_code"] == "application-code"
    assert "private-registration-device" not in json.dumps(application)
    assert await s.connection.auth_start() == application
    s.begin.assert_awaited_once()
    assert (await s.connection.auth_status())["authorization"] == application[
        "authorization"
    ]
    s.poll.assert_not_awaited()

    s.clock.now += 5
    employee = await s.connection.auth_status()
    assert employee["status"] == "authorizing"
    assert employee["app_ready"] is True
    assert employee["authorization"]["stage"] == "employee"
    assert "never-exposed" not in json.dumps(employee)
    assert "registered-test-secret" not in json.dumps(employee)
    assert s.worker.secrets == ("registered-test-secret",)
    assert (
        "app.configure",
        {"app_id": "registered-test-app", "app_secret": "registered-test-secret"},
    ) in s.calls
    assert await s.connection.auth_start() == employee
    assert sum(method == "auth.start" for method, _ in s.calls) == 1

    s.state.update(
        status="authorized",
        account={"open_id": "self", "tenant_key": "tenant", "name": "Employee"},
        scope=["im:message"],
    )
    connected = await s.connection.auth_status()
    assert connected["status"] == "running"
    assert connected["authorization"] is None
    assert connected["account"]["open_id"] == "self"
    s.begin.assert_awaited_once()


@pytest.mark.asyncio
async def test_application_scan_respects_slow_down_and_expiry(qr_connection):
    s = qr_connection
    s.poll.return_value = {"status": "slow_down"}
    await s.connection.auth_start()
    s.clock.now += 5
    assert (await s.connection.auth_status())["status"] == "authorizing"
    s.poll.assert_awaited_once()
    s.clock.now += 9
    await s.connection.auth_status()
    s.poll.assert_awaited_once()
    s.clock.now += 1
    await s.connection.auth_status()
    assert s.poll.await_count == 2
    s.clock.now += 300
    expired = await s.connection.auth_status()
    assert expired["status"] == "unauthorized"
    assert expired["authorization"] is None
    assert "expired" in expired["last_error"]
    assert await s.connection.auth_status() == expired
    retried = await s.connection.auth_start()
    assert retried["authorization"]["stage"] == "application"
    assert retried["last_error"] == ""
    assert s.begin.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["denied", "expired", "error"])
async def test_application_scan_rejection_is_safe_and_retryable(qr_connection, status):
    s = qr_connection
    s.poll.return_value = {"status": status, "message": "private-remote-description"}
    await s.connection.auth_start()
    s.clock.now += 5
    result = await s.connection.auth_status()
    assert result["status"] == "unauthorized"
    assert result["app_ready"] is False
    assert result["authorization"] is None
    assert "private" not in json.dumps(result)
    assert await s.connection.auth_status() == result
    assert await s.connection.auth_status() == result
    s.begin.assert_awaited_once()
    retried = await s.connection.auth_start()
    assert retried["authorization"]["stage"] == "application"
    assert retried["last_error"] == ""
    assert s.begin.await_count == 2


@pytest.mark.asyncio
async def test_registration_network_failure_keeps_valid_qr_for_retry(qr_connection):
    s = qr_connection
    s.poll.side_effect = RuntimeError("private-registration-device private-remote")
    await s.connection.auth_start()
    s.clock.now += 5
    result = await s.connection.auth_status()
    assert result["status"] == "authorizing"
    assert result["authorization"]["stage"] == "application"
    assert result["authorization"]["expires_in"] == 295
    assert "private" not in json.dumps(result)
    await s.connection.auth_status()
    s.poll.assert_awaited_once()


@pytest.mark.asyncio
async def test_application_credentials_survive_retry_without_registering_again(
    qr_connection,
):
    s = qr_connection
    request = s.worker.request.side_effect
    fail_setup = True
    setup_attempts = 0

    async def retry_request(method, params=None, **kwargs):
        nonlocal setup_attempts
        if method == "app.configure":
            setup_attempts += 1
            if fail_setup:
                raise WorkerError("App configuration failed")
        return await request(method, params, **kwargs)

    s.worker.request.side_effect = retry_request
    await s.connection.auth_start()
    s.clock.now += 5
    failed = await s.connection.auth_status()
    assert failed["status"] == "error"
    assert failed["app_ready"] is False
    assert failed["authorization"] is None
    assert setup_attempts == 1
    fail_setup = False
    for _ in range(3):
        assert await s.connection.auth_status() == failed
    assert setup_attempts == 1
    result = await s.connection.auth_start()
    assert setup_attempts == 2
    assert result["authorization"]["stage"] == "employee"
    assert result["app_ready"] is True
    s.begin.assert_awaited_once()
    s.poll.assert_awaited_once()
    assert s.connection._pending_app is None


@pytest.mark.asyncio
async def test_saved_application_continues_after_cli_network_probe_failure(
    qr_connection,
):
    s = qr_connection
    request = s.worker.request.side_effect

    async def probe_failure(method, params=None, **kwargs):
        if method == "app.configure":
            s.state.update(status="unauthorized", app_ready=True)
            raise WorkerError("The CLI network probe failed")
        return await request(method, params, **kwargs)

    s.worker.request.side_effect = probe_failure
    await s.connection.auth_start()
    s.clock.now += 5
    result = await s.connection.auth_status()
    assert result["app_ready"] is True
    assert result["authorization"]["stage"] == "employee"
    assert s.connection._pending_app is None
    s.begin.assert_awaited_once()


@pytest.mark.asyncio
async def test_employee_qr_failure_keeps_application_for_retry(qr_connection):
    s = qr_connection
    request = s.worker.request.side_effect
    fail_auth = True

    async def retry_request(method, params=None, **kwargs):
        if method == "auth.start" and fail_auth:
            raise WorkerError("registered-test-secret must stay private")
        return await request(method, params, **kwargs)

    s.worker.request.side_effect = retry_request
    await s.connection.auth_start()
    s.clock.now += 5
    failed = await s.connection.auth_status()
    assert failed["status"] == "error"
    assert failed["app_ready"] is True
    assert failed["authorization"] is None
    assert "registered-test-secret" not in json.dumps(failed)
    fail_auth = False
    result = await s.connection.auth_start()
    assert result["authorization"]["stage"] == "employee"
    s.begin.assert_awaited_once()
    s.poll.assert_awaited_once()


@pytest.mark.asyncio
async def test_existing_application_only_needs_employee_qr(qr_connection):
    s = qr_connection
    s.state["app_ready"] = True
    result = await s.connection.auth_start()
    assert result["authorization"]["stage"] == "employee"
    s.begin.assert_not_awaited()
    s.poll.assert_not_awaited()
    s.clock.now += 600
    expired = await s.connection.auth_status()
    assert expired["status"] == "unauthorized"
    assert expired["authorization"] is None
    s.state["status"] = "unauthorized"
    assert (await s.connection.auth_start())["authorization"]["stage"] == "employee"
    s.begin.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"device_code": ""},
        {"expires_in": 0},
        {"expires_in": 999999},
        {"expires_in": True},
        {"interval": 0},
        {"interval": 61},
        {"interval": True},
        {"verification_uri_complete": "http://open.feishu.cn/page/cli"},
        {"verification_uri_complete": "https://open.feishu.cn.attacker.example/qr"},
        {"verification_uri_complete": "https://open.feishu.cn@attacker.example/qr"},
        {"verification_uri_complete": "https://open.feishu.cn:444/qr"},
        {
            "verification_uri_complete": "https://accounts.feishu.cn/qr?device_code=private-registration-device"
        },
    ],
)
async def test_invalid_application_qr_never_reaches_ui(qr_connection, changes):
    from dataclasses import replace

    s = qr_connection
    s.begin.return_value = replace(s.registration, **changes)
    result = await s.connection.auth_start()
    assert result["status"] == "error"
    assert result["authorization"] is None
    assert s.connection._registration is None
    s.poll.assert_not_awaited()
    assert await s.connection.auth_status() == result
    s.begin.return_value = s.registration
    retried = await s.connection.auth_start()
    assert retried["authorization"]["stage"] == "application"
    assert retried["last_error"] == ""


@pytest.mark.asyncio
async def test_concurrent_authorization_requests_reuse_one_application_qr(
    qr_connection,
):
    s = qr_connection
    results = await asyncio.gather(*(s.connection.auth_start() for _ in range(5)))
    s.begin.assert_awaited_once()
    assert all(result == results[0] for result in results)


@pytest.mark.asyncio
async def test_terminate_discards_private_registration_and_pending_credentials(
    qr_connection,
):
    s = qr_connection
    await s.connection.auth_start()
    s.connection._pending_app = {
        "app_id": "pending-app",
        "app_secret": "pending-secret",
    }
    await s.connection.close()
    assert s.connection._registration is None
    assert s.connection._authorization is None
    assert s.connection._pending_app is None
    with pytest.raises(WorkerError):
        await s.connection.auth_status()
    s.poll.assert_not_awaited()
    s.worker.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_reopening_authorization_preserves_active_qr_and_lifetime(qr_connection):
    s = qr_connection
    first = await s.connection.auth_start()
    s.poll.return_value = {"status": "pending"}
    s.clock.now += 20
    reopened = await s.connection.auth_status()
    assert (
        reopened["authorization"]["verification_url"]
        == first["authorization"]["verification_url"]
    )
    assert reopened["authorization"]["expires_in"] == 280
    assert await s.connection.auth_start() == reopened
    s.begin.assert_awaited_once()


@pytest.mark.asyncio
async def test_employee_denial_notification_allows_fresh_qr(qr_connection):
    s = qr_connection
    s.state["app_ready"] = True
    await s.connection.auth_start()
    s.state.update(status="unauthorized", last_error="Employee declined authorization")
    s.connection._notification("status", dict(s.state))
    result = await s.connection.auth_start()
    assert result["status"] == "authorizing"
    assert result["authorization"]["stage"] == "employee"
    assert result["last_error"] == ""
    assert sum(method == "auth.start" for method, _ in s.calls) == 2
    s.begin.assert_not_awaited()


@pytest.mark.asyncio
async def test_explicit_reauthorization_stops_running_worker_and_pending_inbound(
    qr_connection,
):
    s = qr_connection
    s.state.update(status="running", app_ready=True)
    pending = asyncio.create_task(asyncio.Event().wait())
    s.adapter._inbound_tasks.add(pending)
    result = await s.connection.auth_start()
    assert pending.cancelled()
    assert result["authorization"]["stage"] == "employee"
    assert [method for method, _ in s.calls] == ["auth.status", "stop", "auth.start"]
    s.begin.assert_not_awaited()


@pytest.mark.asyncio
async def test_closed_connection_discards_secrets_and_ignores_late_notifications(
    qr_connection,
):
    s = qr_connection
    s.worker.secrets = ("ephemeral-test-secret",)
    await s.connection.close()
    before = dict(s.connection.employee_status)
    s.connection._notification("status", {"status": "running", "app_ready": True})
    s.connection._notification("inbound", inbound())
    assert s.connection.employee_status == before
    assert s.worker.secrets == ()
    assert not s.adapter._inbound_tasks


@pytest.mark.asyncio
async def test_initial_registration_error_does_not_expose_remote_detail(qr_connection):
    s = qr_connection
    s.begin.side_effect = RuntimeError("private-external-response")
    result = await s.connection.auth_start()
    assert result["status"] == "error"
    assert result["authorization"] is None
    assert "private" not in json.dumps(result)
    assert s.connection._registration is None
    assert await s.connection.auth_status() == result
    s.begin.side_effect = None
    retried = await s.connection.auth_start()
    assert retried["authorization"]["stage"] == "application"
    assert retried["last_error"] == ""


@pytest.mark.asyncio
async def test_terminate_during_employee_auth_does_not_restore_qr(qr_connection):
    s = qr_connection
    s.state["app_ready"] = True
    request = s.worker.request.side_effect
    entered = asyncio.Event()
    release = asyncio.Event()

    async def delayed_request(method, params=None, **kwargs):
        if method == "auth.start":
            entered.set()
            await release.wait()
        return await request(method, params, **kwargs)

    s.worker.request.side_effect = delayed_request
    task = asyncio.create_task(s.connection.auth_start())
    await entered.wait()
    await s.connection.close()
    release.set()
    assert (await task)["authorization"] is None
    assert s.connection._authorization is None
    assert s.connection._closed


@pytest.mark.asyncio
async def test_worker_initialization_preserves_document_body_above_one_megabyte(
    tmp_path,
):
    script = tmp_path / "large-source-worker.py"
    script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        " frame=json.loads(line)\n"
        " result={'items':[{'text':'x'*(2*1024*1024)}]} if frame['method']=='initialization.collect' else {}\n"
        " print(json.dumps({'id':frame['id'],'ok':True,'result':result}),flush=True)\n"
        " if frame['method']=='shutdown': break\n"
    )
    client = WorkerClient(lambda *_: None)
    await client.open(Path(sys.executable), script)
    try:
        page = await client.request(
            "initialization.collect",
            {"source": "documents", "end_time": "2026-12-03T01:00:00+00:00"},
        )
        assert len(page["items"][0]["text"]) == 2 * 1024 * 1024
    finally:
        await client.close()


def tool_event(platform, chatui=False):
    extras = {"chatui_origin": True} if chatui else {}
    return SimpleNamespace(
        get_platform_name=lambda: platform,
        get_extra=lambda key, default=None: extras.get(key, default),
        unified_msg_origin=f"{platform}:FriendMessage:session",
        message_obj=SimpleNamespace(message_id="turn"),
    )


def webchat_event(payload):
    """Build an event the way the ChatUI queue does, with a dashboard payload."""
    from astrbot.core.platform import AstrBotMessage, MessageMember, MessageType
    from astrbot.core.platform.platform_metadata import PlatformMetadata
    from astrbot.core.platform.sources.webchat.webchat_adapter import WebChatAdapter

    adapter = SimpleNamespace(
        metadata=PlatformMetadata(name="webchat", description="", id="webchat")
    )
    adapter.meta = lambda: adapter.metadata
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.self_id = "webchat"
    message.sender = MessageMember("owner", "owner")
    message.session_id = "webchat!owner!cid"
    message.message_id = "turn"
    message.message = []
    message.message_str = "hi"
    message.raw_message = ("owner", "cid", payload)
    return WebChatAdapter.create_event(adapter, message)


def owner_event(**payload):
    from astrbot.dashboard.services.auth_service import AuthService, _FeishuTurn

    service = AuthService(None, {})
    service._feishu_session = ("fixture", "owner", 4102444800)
    turn = _FeishuTurn(service, service._feishu_session, 0).bind("cid", "turn")
    return webchat_event({"_feishu_turn": turn, **payload})


@pytest.mark.asyncio
async def test_feishu_tools_require_verified_turn_not_channel(adapter):
    from astrbot.builtin_stars.haulbot_feishu_employee.main import Main, SESSION_REQUIRED
    from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
    from astrbot.core.platform.message_session import MessageSession
    from astrbot.core.platform.platform_metadata import PlatformMetadata

    plugin = Main(SimpleNamespace())
    plugin.connection = adapter.connection
    adapter.connection.ensure_started = AsyncMock()
    worker = adapter.connection.worker.request
    calls = (
        lambda event: plugin.feishu_cli(event, ["--help"]),
        lambda event: plugin.feishu_search_targets(event, "group", "Ops"),
        lambda event: plugin.feishu_read_messages(event, chat_id="oc_chat"),
        lambda event: plugin.feishu_send_message(event, "hi", user_id="ou_x"),
    )
    chatui = owner_event(_chatui_origin=True)
    group = "研发群:GroupMessage:tenant/ou_self/oc_group/"
    rejected = [
        # Messages arriving from Feishu, whatever platform name they carry.
        tool_event("feishu_employee"),
        tool_event("lark"),
        tool_event("webchat"),
        tool_event("webchat", True),
        webchat_event({"_chatui_origin": True}),
        # API-key callers of the WebChat queue.
        webchat_event({"_chatui_origin": False}),
        webchat_event({}),
        # Scheduled, background and plugin wakeups, even started from ChatUI.
        *(
            AgentWakeupEvent(
                context=SimpleNamespace(),
                session=MessageSession.from_str(group),
                platform_meta=PlatformMetadata(
                    id="研发群", name="feishu_employee", description=""
                ),
                prompt="wake",
                source=source,
                source_event=chatui,
            )
            for source in ("cron", "background_task", "plugin")
        ),
    ]
    for event in rejected:
        for call in calls:
            assert await call(event) == SESSION_REQUIRED
    worker.assert_not_awaited()

    adapter.connection.cli_identity = AsyncMock(return_value={"version": "v1"})
    main_session = owner_event(_bot_umo="研发群:FriendMessage:研发群!owner!sid")
    existing = owner_event(_bot_umo=group)
    assert existing.unified_msg_origin == group
    assert existing.get_message_type().value == "GroupMessage"
    worker.return_value = {"message_id": "om_1", "sent_at": "now"}
    for event in (chatui, main_session, existing):
        assert json.loads(
            await plugin.feishu_send_message(event, "hi", user_id="ou_x")
        ) == {"message_id": "om_1", "sent_at": "now"}
    await plugin.feishu_send_message(chatui, "hi", user_id="ou_x")
    await plugin.feishu_send_message(chatui, "hi", user_id="ou_x")
    first, second = (call.args for call in worker.await_args_list[-2:])
    assert first[0] == "tool.send" and first == second
    assert first[1]["idempotency_key"] and first[1]["text"] == "hi"

    await plugin.feishu_read_messages(
        chatui, chat_id="oc_c", limit=5
    )
    assert worker.await_args.args == (
        "tool.messages",
        {"chat_id": "oc_c", "user_id": "", "limit": 5, "page_token": ""},
    )
    worker.side_effect = WorkerError("expired", code="AUTH_REQUIRED")
    assert "未授权" in await plugin.feishu_search_targets(
        chatui, "user", "Alex"
    )
    adapter.connection._closed = True
    assert "连接不可用" in await plugin.feishu_read_messages(
        chatui, chat_id="oc_c"
    )


@pytest.mark.asyncio
async def test_feishu_send_reports_uncertain_delivery(adapter):
    from astrbot.builtin_stars.haulbot_feishu_employee.main import (
        TOOL_ERRORS,
        TOOL_FAILED,
        Main,
    )

    plugin = Main(SimpleNamespace())
    plugin.connection = adapter.connection
    adapter.connection.ensure_started = AsyncMock()
    worker = adapter.connection.worker.request
    adapter.connection.cli_identity = AsyncMock(return_value={"version": "v1"})
    event = owner_event()
    uncertain = TOOL_ERRORS["DELIVERY_UNCERTAIN"]
    timed_out = WorkerError("timed out", code="WORKER_FAILED")
    timed_out.__cause__ = TimeoutError()
    for outcome in (
        WorkerError("slow", code="PROCESS_TIMEOUT"),
        WorkerError("no id", code="DELIVERY_UNCERTAIN"),
        timed_out,
        TimeoutError(),
    ):
        worker.side_effect = outcome
        assert await plugin.feishu_send_message(event, "hi", user_id="ou_x") == (
            uncertain
        )
    worker.side_effect = None
    worker.return_value = {"sent_at": "now"}
    assert await plugin.feishu_send_message(event, "hi", user_id="ou_x") == uncertain
    # Reading has no side effect, so a timeout keeps the generic retry advice.
    worker.side_effect = WorkerError("slow", code="PROCESS_TIMEOUT")
    assert await plugin.feishu_read_messages(event, chat_id="oc_c") == TOOL_FAILED


def test_native_feishu_bots_use_the_connected_app_secret(adapter, monkeypatch):
    from astrbot.core.platform.sources.lark import shared_app
    from astrbot.dashboard.services.config_service import BotConfigService

    connection = adapter.connection
    app_id = "cli_0123456789abcdef"
    cli_config = connection.data_dir / "cli" / "config.json"
    cli_config.parent.mkdir(parents=True)

    def bind(app):
        cli_config.write_text(
            json.dumps({"apps": [{"name": connection.profile, "appId": app}]})
        )

    bind(app_id)
    connection._save_native_app({"app_id": app_id, "app_secret": "secret-1"})
    if sys.platform != "win32":
        assert connection.native_app_path.stat().st_mode & 0o777 == 0o600
    assert connection.native_app_credentials() == {
        "app_id": app_id,
        "app_secret": "secret-1",
    }

    monkeypatch.setattr(shared_app, "_provider", connection.native_app_credentials)
    service = object.__new__(BotConfigService)
    service.config = {"platform": []}
    lark = {"id": "lark", "type": "lark", "feishu_connection": True, "app_secret": "x"}
    # The bot keeps only the app ID; the secret is resolved when it starts.
    saved = service._validate_bot_config(lark)
    assert saved["app_id"] == app_id and saved["app_secret"] == ""
    assert shared_app.resolve_bot_credentials(saved)["app_secret"] == "secret-1"
    # One connection backs one native bot; a second one is refused clearly.
    service.config = {"platform": [{**saved, "id": "lark"}]}
    with pytest.raises(ValueError, match="一个飞书连接只能创建一个"):
        service._validate_bot_config({**lark, "id": "lark-2"})
    assert service._validate_bot_config(lark)["app_id"] == app_id
    service.config = {"platform": []}
    # Bots configured with their own app keep working unchanged.
    own = {"id": "own", "type": "lark", "app_id": "cli_x", "app_secret": "own"}
    assert service._validate_bot_config(own) == own

    # Rebinding to another app or disconnecting invalidates and clears the copy.
    bind("cli_fedcba9876543210")
    with pytest.raises(ValueError, match="凭据已失效"):
        shared_app.resolve_bot_credentials(saved)
    assert not connection.native_app_path.exists()
    with pytest.raises(ValueError, match="连接飞书"):
        service._validate_bot_config(lark)
    bind(app_id)
    connection._save_native_app({"app_id": app_id, "app_secret": "secret-1"})
    cli_config.unlink()
    assert connection.native_app_credentials() is None
    assert not connection.native_app_path.exists()

    monkeypatch.setattr(shared_app, "_provider", None)
    with pytest.raises(ValueError, match="凭据已失效"):
        shared_app.resolve_bot_credentials(saved)


@pytest.mark.asyncio
async def test_native_feishu_bot_reports_invalid_credentials_when_started(monkeypatch):
    from astrbot.core.platform.sources.lark import shared_app
    from astrbot.core.platform.sources.lark.lark_adapter import LarkPlatformAdapter

    monkeypatch.setattr(shared_app, "_provider", None)
    bot = LarkPlatformAdapter(
        {"id": "lark", "type": "lark", "feishu_connection": True, "app_id": "cli_a"},
        {},
        asyncio.Queue(),
    )
    with pytest.raises(RuntimeError, match="凭据已失效"):
        await bot.run()
