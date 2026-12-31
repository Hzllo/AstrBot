import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image as PillowImage

# Keep the modules patched below from the same plugin load as the adapter.
from astrbot.builtin_stars.haulbot_feishu_employee import adapter as adapter_module
from astrbot.builtin_stars.haulbot_feishu_employee import (
    connection as connection_module,
)
from astrbot.builtin_stars.haulbot_feishu_employee import media
from astrbot.builtin_stars.haulbot_feishu_employee.adapter import (
    FeishuEmployeeAdapter,
)
from astrbot.builtin_stars.haulbot_feishu_employee.connection import (
    EmployeeConnection,
    safe_status,
)
from astrbot.builtin_stars.haulbot_feishu_employee.main import (
    SESSION_REQUIRED,
    TOOL_ERRORS,
    TOOL_FAILED,
    Main,
)
from astrbot.builtin_stars.haulbot_feishu_employee.worker_client import (
    WorkerClient,
    WorkerError,
)
from astrbot.core.message.components import At, File, Image, Plain, Record, Reply, Video
from astrbot.core.message.message_event_result import (
    MessageChain,
    MessageEventResult,
)


@pytest.fixture
def adapter(tmp_path, monkeypatch):
    monkeypatch.setattr(
        connection_module, "get_astrbot_plugin_data_path",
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


@pytest.fixture
def reply_context(database, adapter):
    import time

    from astrbot.core.agent.tool import FunctionTool
    from astrbot.core.attention import Attention
    from astrbot.core.platform.astr_message_event import _FeishuTurn

    auth = SimpleNamespace(_identity_generation=1, _feishu_session=None)
    attention = Attention(database, {"platform": [adapter.config]})
    attention.login = _FeishuTurn(auth, ("login", "local", time.time() + 900), 1, owner="owner")
    adapter.connection.adapters["employee"] = adapter
    from astrbot.core.platform.sources.webchat.webchat_adapter import WebChatAdapter

    webchat = WebChatAdapter({"id": "webchat"}, {}, adapter._event_queue)
    reader = FunctionTool(
        "feishu_read_messages", "", {},
        handler=Main.feishu_read_messages, handler_module_path=Main.__module__,
    )
    tools = SimpleNamespace(
        get_func=lambda name: reader if name == reader.name else None,
        _check_tool_permission=AsyncMock(return_value=None),
    )
    adapter.connection.cli_identity = AsyncMock(return_value=adapter.employee_status["account"])
    return SimpleNamespace(
        get_db=lambda: database,
        attention=attention,
        get_llm_tool_manager=lambda: tools,
        persona_manager=SimpleNamespace(
            resolve_selected_persona=AsyncMock(return_value=("default", None, False)),
        ),
        get_platform_inst={"employee": adapter, "webchat": webchat}.get,
        conversations=SimpleNamespace(
            get_curr_conversation_id=AsyncMock(return_value=None),
            new_conversation=AsyncMock(return_value="conversation"),
            append_message=AsyncMock(),
            append_plugin_event=AsyncMock(),
            create_event_writer=AsyncMock(
                return_value=SimpleNamespace(append_message=AsyncMock())
            ),
        ),
        get_current_chat_provider_id=AsyncMock(return_value="fixture"),
        llm_generate=AsyncMock(),
    )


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

    monkeypatch.setattr(adapter_module, "RECENT_SESSIONS", 3)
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
    from astrbot.core.provider.entities import ProviderRequest

    context = SimpleNamespace(
        get_config=lambda umo=None: {"provider_settings": settings}
    )
    plugin = Main(context)
    event = SimpleNamespace(
        get_platform_name=lambda: platform,
        get_extra={}.get,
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
        {"peer_id": "colleague"},
        {"chat_type": "p2p", "peer_id": "colleague"},
        {"mentions": []},
        {"mentions": [{"id": "other"}]},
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
async def test_reply_uses_bound_target_and_stable_keys(adapter, reply_context):
    adapter.route["reply_mode"] = "auto"
    event = adapter.create_inbound_event(inbound())
    assert await event.prepare_reply(reply_context)
    event.set_extra("final_reply", "answer")
    assert await event.finish_reply() == "completed"
    method, params = adapter.worker.request.await_args.args
    assert method == "send"
    assert params["bot_id"] == "employee"
    assert params["chat_id"] == "oc_chat"
    assert params["thread_id"] == "thread"
    assert params["reply_to"] == "incoming"
    assert params["inbound_id"] == "incoming"
    assert params["idempotency_key"]
    assert params["text"] == "answer"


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
async def test_only_settled_answer_is_delivered_without_tool_or_reasoning_output(adapter, reply_context):
    adapter.route["reply_mode"] = "auto"
    event = adapter.create_inbound_event(inbound())
    assert await event.prepare_reply(reply_context)
    for kind in ("reasoning", "tool_call", "tool_call_result", "agent_stats", None):
        await event.send(MessageChain([Plain("private")], type=kind))
    adapter.worker.request.assert_not_awaited()
    event.set_extra("final_reply", "今天是 **星期三**，请看 [文档](https://example.com/help)。")
    await event.finish_reply()
    adapter.worker.request.assert_awaited_once()
    assert adapter.worker.request.await_args.args[1]["text"] == "今天是 星期三，请看 文档 (https://example.com/help)。"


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
    PillowImage.new("RGB", (3, 3)).save(image)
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
    PillowImage.new("RGB", (3, 3)).save(image)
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
async def test_plugin_lifecycle_registers_and_resumes_only_after_host_start(database):
    from astrbot.core.attention import Attention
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
    context = SimpleNamespace(
        platform_manager=manager, registered_web_apis=apis, attention=Attention(database, {})
    )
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
async def test_mixed_output_stops_when_first_delivery_fails(
    adapter, tmp_path
):
    image = tmp_path / "result.png"
    PillowImage.new("RGB", (3, 3)).save(image)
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
    assert [part["kind"] for part in retained] == ["text"]
    assert all(part["inbound_id"] == "incoming" for part in retained)


@pytest.mark.asyncio
async def test_intermediate_output_is_dropped_and_failure_is_retained(adapter, reply_context):
    from astrbot.core.pipeline.respond.stage import RespondStage

    adapter.route["reply_mode"] = "auto"
    task = asyncio.create_task(adapter.handle_inbound(inbound()))
    event = await adapter._event_queue.get()
    assert await event.prepare_reply(reply_context)
    event.set_result(MessageEventResult(chain=[Plain("tool details")]))
    await RespondStage().process(event)
    assert event.get_result() is None
    adapter.worker.request.assert_not_awaited()
    adapter.send_chain = AsyncMock(side_effect=WorkerError("private delivery detail"))
    event.set_extra("final_reply", "answer")
    event.request_processing_receipt().set_result(None)
    await task
    method, completion = adapter.worker.request.await_args.args
    assert method == "complete"
    assert completion["outcome"] == "failed"
    assert "private" not in json.dumps(completion)
    assert adapter.worker.request.await_count == 1
    adapter.send_chain.assert_awaited_once()


@pytest.fixture
def qr_connection(adapter, monkeypatch):
    from astrbot.core.platform.sources.lark.app_registration import LarkAppRegistration

    clock = SimpleNamespace(now=1000.0)
    clock.monotonic = lambda: clock.now
    monkeypatch.setattr(connection_module, "time", clock)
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
    monkeypatch.setattr(connection_module, "request_app_registration", begin)
    monkeypatch.setattr(connection_module, "poll_app_registration_once", poll)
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
    assert DEFAULT_CONFIG["reply_delay_seconds"] == 60
    assert SCHEMA["reply_delay_seconds"]["default"] == 60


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
    turn = _FeishuTurn(service, service._feishu_session, 0)
    return webchat_event({"_feishu_turn": turn, **payload})


@pytest.mark.asyncio
async def test_feishu_tools_require_verified_turn_not_channel(adapter):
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
    main_session = owner_event(_chatui_origin=True, _bot_umo="研发群:FriendMessage:研发群!owner!sid")
    existing = owner_event(_bot_umo=group)
    assert existing.unified_msg_origin == group
    assert existing.get_message_type().value == "GroupMessage"
    worker.return_value = {"message_id": "om_1", "sent_at": "now", "identity": "user"}
    assert (await plugin.feishu_send_message(existing, "hi", user_id="ou_x")).startswith("error:")
    worker.assert_not_awaited()
    for event in (chatui, main_session):
        assert json.loads(
            await plugin.feishu_send_message(event, "hi", user_id="ou_x")
        ) == {"message_id": "om_1", "sent_at": "now", "identity": "user"}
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


def employee_chat(adapter, context, prompt="请回复这个群", **payload):
    umo = adapter.create_inbound_event(inbound()).unified_msg_origin
    event = webchat_event(
        {
            "_feishu_turn": context.attention.login,
            "_chatui_origin": True,
            "_employee_chat": True,
            "_bot_umo": umo,
            **payload,
        }
    )
    event.message_obj.message_str = event.message_str = prompt
    return event


async def model_input(event, context, plugin):
    """Run the shared input preparation and the employee request hook."""
    from astrbot.core.agent_input import prepare_input_content
    from astrbot.core.provider.entities import ProviderRequest

    req = ProviderRequest(prompt=event.message_str)
    config = SimpleNamespace(
        provider_settings={"group_name_display": True},
        file_extract_enabled=False,
        timezone=None,
    )
    await prepare_input_content(
        event, context, config, SimpleNamespace(provider_config={}), req,
        collected_request=False, quote_image_ref=None, quoted_image_refs=set(),
    )
    await plugin.employee_reply_context(event, req)
    return req.system_prompt + "\n".join(part.text for part in req.extra_user_content_parts)


def employee_answer(
    adapter, context, *, umo="employee:GroupMessage:tenant/self/oc_chat/"
):
    from astrbot.core.attention import ActionScope
    from astrbot.core.db.po import InboxItem
    from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
    from astrbot.core.platform.message_session import MessageSession

    item = InboxItem(
        owner="owner",
        umo=umo,
        session_id="view",
        kind="task",
        title="联系群成员",
        content="请补充全名",
        status="working",
        updated=1,
        answer="林二",
        task_context={
            "instruction": "在这个群 @林，问他需要帮助吗",
            "requires_delivery": True,
        },
    )
    event = AgentWakeupEvent(
        context=context,
        session=MessageSession.from_str(umo),
        platform_meta=adapter.meta(),
        prompt=item.answer,
        source="inbox",
        source_id=item.id,
    )
    context.get_config = lambda **_: {}
    event.set_extra("working_items", {item.id: item})
    event.set_extra(
        "action_scope", ActionScope("owner", umo, "view", context.attention.login)
    )
    plugin = Main(context)
    plugin.connection = adapter.connection
    return plugin, event


@pytest.fixture(params=["chat", "card"])
def group_request(request, adapter, reply_context):
    if request.param == "card":
        plugin, event = employee_answer(adapter, reply_context)
    else:
        plugin = Main(reply_context)
        plugin.connection = adapter.connection
        event = employee_chat(adapter, reply_context, "在这个群 @林，问他需要帮助吗")
    reader = reply_context.get_llm_tool_manager().get_func("feishu_read_messages")
    reader.handler = plugin.feishu_read_messages
    return plugin, event


@pytest.mark.asyncio
async def test_group_mention_uses_known_id_and_confirms_one_delivery(
    adapter, reply_context, group_request
):
    from astrbot.core.astr_agent_runtime.tools.message_tools import (
        SendMessageToUserTool,
    )

    plugin, event = group_request
    await model_input(event, reply_context, plugin)
    adapter.connection.tool = AsyncMock(
        return_value={"items": [{"sender": "林二", "sender_id": "ou_member"}]}
    )
    if event.get_extra("working_items"):
        reply_context.llm_generate.return_value = model_result(send=True, identifiers=0)
    adapter.worker.request.return_value["mention_ids"] = ["ou_member"]
    result = await SendMessageToUserTool().call(
        SimpleNamespace(
            context=SimpleNamespace(
                event=event, context=reply_context, _output_turn=None, send_to_user=True
            )
        ),
        messages=[
            {"type": "mention_user", "mention_user_id": "ou_member"},
            {"type": "plain", "text": "有什么需要帮助的吗？"},
        ],
    )
    assert json.loads(result)["message_id"] == "sent"
    if event.get_extra("working_items"):
        adapter.connection.tool.assert_awaited_once()
        data = json.loads(reply_context.llm_generate.await_args.kwargs["prompt"])
        assert data["mention_names"] == {"ou_member": "林二"}
    else:
        adapter.connection.tool.assert_not_awaited()
        reply_context.llm_generate.assert_not_awaited()
    adapter.worker.request.assert_awaited_once()
    method, params = adapter.worker.request.await_args.args
    assert method == "send" and params["chat_id"] == "oc_chat"
    assert params["thread_id"] == event.session.session_id.split("/")[-1]
    assert params["verify_mentions"] is True
    assert params["text"] == '<at user_id="ou_member"></at> 有什么需要帮助的吗？'


@pytest.mark.asyncio
async def test_owner_answer_reads_chat_then_mentions_the_verified_member(
    adapter, reply_context
):
    plugin, event = employee_answer(adapter, reply_context)
    prompt = await model_input(event, reply_context, plugin)
    assert "你正在本机与员工本人对话" in prompt and "这是飞书对方的来信" not in prompt
    assert "mention_user_id" in prompt
    assert event.get_extra("employee_chat") == event.unified_msg_origin
    outcomes = []
    event.set_extra("report_tool_outcome", outcomes.append)
    rows = [
        {"sender": "林二", "sender_id": "ou_member"},
        {"sender": "林三", "sender_id": "ou_other"},
    ]
    adapter.connection.tool = AsyncMock(return_value={"items": rows})
    assert (await plugin.feishu_read_messages(event, chat_id="oc_other")).startswith(
        "error:"
    )
    assert await plugin.feishu_cli(event, ["--help"]) == SESSION_REQUIRED
    assert await plugin.feishu_search_targets(event, "user") == SESSION_REQUIRED
    assert (await plugin.feishu_reply_rule(event, "list")).startswith("error:")
    assert json.loads(await plugin.feishu_read_messages(event))["items"] == rows
    adapter.connection.tool.assert_awaited_once_with(
        "messages", {"chat_id": "oc_chat", "limit": 20, "page_token": ""}
    )
    reply_context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"send":true,"identifiers":0}'
    )
    chain = MessageChain().at("", "ou_member").message("需要帮助吗？")
    adapter.worker.request.return_value["mention_ids"] = ["ou_member"]
    await adapter.send_from_chat(reply_context, event, chain)
    adapter.connection.tool.assert_awaited_once()
    data = json.loads(reply_context.llm_generate.await_args.kwargs["prompt"])
    assert data["owner"] == event.inbox_item.task_context["instruction"]
    assert data["clarification"] == "林二"
    assert data["mention_names"] == {"ou_member": "林二"}
    method, params = adapter.worker.request.await_args.args
    assert method == "send" and params["chat_id"] == "oc_chat"
    assert params["verify_mentions"] is True
    assert params["text"] == '<at user_id="ou_member"></at> 需要帮助吗？'
    assert outcomes == ["delivered"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["disabled", "not_allowed", "denied"])
async def test_member_verification_preserves_history_access_controls(
    adapter, reply_context, failure
):
    from astrbot.core.attention import ActionDenied

    plugin, event = employee_answer(adapter, reply_context)
    await model_input(event, reply_context, plugin)
    manager = reply_context.get_llm_tool_manager()
    manager.get_func("feishu_read_messages").handler = plugin.feishu_read_messages
    manager.get_func("feishu_read_messages").active = failure != "disabled"
    if failure == "not_allowed":
        manager._check_tool_permission.return_value = "denied"
    adapter.connection.tool = AsyncMock(
        side_effect=WorkerError("private", code="RESOURCE_DENIED")
    )
    with pytest.raises(ActionDenied):
        await adapter.send_from_chat(
            reply_context, event, MessageChain().at("", "ou_member").message("需要帮助吗？")
        )
    if failure == "denied":
        adapter.connection.tool.assert_awaited_once()
        assert TOOL_ERRORS["RESOURCE_DENIED"] in event.get_extra("employee_receipt")
    else:
        adapter.connection.tool.assert_not_awaited()
    reply_context.llm_generate.assert_not_awaited()
    adapter.worker.request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mention_ids", [[], ["ou_other"], ["ou_member", "ou_other"]])
async def test_owner_requires_exact_mention_readback_without_resending(
    adapter, reply_context, group_request, mention_ids
):
    from astrbot.core.attention import ActionDenied

    plugin, event = group_request
    await model_input(event, reply_context, plugin)
    adapter.connection.tool = AsyncMock(
        return_value={"items": [{"sender": "林二", "sender_id": "ou_member"}]}
    )
    await plugin.feishu_read_messages(event)
    adapter.worker.request.return_value["mention_ids"] = mention_ids
    reply_context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"send":true,"identifiers":0}'
    )
    outcomes = []
    event.set_extra("report_tool_outcome", outcomes.append)
    chain = MessageChain().at("", "ou_member").message("需要帮助吗？")
    with pytest.raises(WorkerError) as uncertain:
        await adapter.send_from_chat(reply_context, event, chain)
    assert uncertain.value.code == "DELIVERY_UNCERTAIN"
    assert "未确认" in event.get_extra("employee_receipt")
    assert "delivered" not in outcomes
    with pytest.raises(ActionDenied, match="不要重复发送"):
        await adapter.send_from_chat(reply_context, event, chain)
    adapter.worker.request.assert_awaited_once()


@pytest.mark.asyncio
async def test_owner_card_private_reply_is_limited_to_the_same_contact(
    adapter, reply_context
):
    from astrbot.core.attention import ActionDenied

    plugin, event = employee_answer(
        adapter, reply_context, umo="employee:FriendMessage:tenant/self/oc_private/"
    )
    event.inbox_item.task_context["instruction"] = "回复当前联系人会议日期"
    event.inbox_item.answer = event.message_obj.message_str = "周一"
    adapter.config["private_targets"] = [{"id": "ou_peer", "name": "Camille"}]
    adapter.route = connection_module.bot_route(adapter.config)
    adapter.worker.request.return_value = {
        "peer_id": "ou_peer",
        "identity": "user",
        "message_id": "sent",
    }
    adapter.connection.tool = AsyncMock(return_value={"items": []})
    await model_input(event, reply_context, plugin)
    assert json.loads(await plugin.feishu_read_messages(event))["items"] == []
    adapter.connection.tool.assert_awaited_once_with(
        "messages", {"user_id": "ou_peer", "limit": 20, "page_token": ""}
    )
    reply_context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"send":true,"identifiers":0}'
    )
    await plugin.feishu_send_message(event, "周一开会")
    decision = json.loads(reply_context.llm_generate.await_args.kwargs["prompt"])
    assert decision["clarification"] == "周一" and decision["mention_names"] == {}
    method, params = adapter.worker.request.await_args.args
    assert method == "send" and params["peer_id"] == "ou_peer"

    plugin, event = employee_answer(adapter, reply_context, umo=event.unified_msg_origin)
    await model_input(event, reply_context, plugin)
    reply_context.llm_generate.reset_mock()
    adapter.worker.request.reset_mock()
    with pytest.raises(ActionDenied):
        await adapter.send_from_chat(
            reply_context, event, MessageChain().at("", "ou_member").message("周一开会")
        )
    reply_context.llm_generate.assert_not_awaited()
    assert all(
        call.args[0] == "session.target" for call in adapter.worker.request.await_args_list
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("other", [None, "ou_duplicate"])
async def test_owner_answer_requires_one_trusted_member_id(
    adapter, reply_context, other
):
    from astrbot.core.attention import ActionDenied

    plugin, event = employee_answer(adapter, reply_context)
    reader = reply_context.get_llm_tool_manager().get_func("feishu_read_messages")
    reader.handler = plugin.feishu_read_messages
    await model_input(event, reply_context, plugin)
    if other:
        rows = [{"sender": "林二", "sender_id": uid} for uid in ("ou_member", other)]
        adapter.connection.tool = AsyncMock(return_value={"items": rows})
        await plugin.feishu_read_messages(event)
    else:
        adapter.connection.tool = AsyncMock(return_value={"items": []})
    with pytest.raises(ActionDenied, match="请.*群成员"):
        await adapter.send_from_chat(
            reply_context,
            event,
            MessageChain().at("", "ou_member").message("需要帮助吗？"),
        )
    adapter.worker.request.assert_not_awaited()
    reply_context.llm_generate.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"owner": "another"},
        {"umo": "employee:GroupMessage:tenant/self/oc_other/"},
        {"session_id": "other"},
        {"kind": "approval"},
        {"status": "done"},
        {"delivery": {"draft": "external"}},
    ],
)
async def test_invalid_card_cannot_acquire_employee_authority(
    adapter, reply_context, change
):
    from astrbot.core.attention import ActionDenied

    plugin, event = employee_answer(adapter, reply_context)
    for key, value in change.items():
        setattr(event.inbox_item, key, value)
    assert "你正在本机与员工本人对话" not in await model_input(
        event, reply_context, plugin
    )
    assert await plugin.feishu_read_messages(event) == SESSION_REQUIRED
    with pytest.raises(ActionDenied):
        await adapter.send_from_chat(
            reply_context, event, MessageChain().message("你好")
        )
    adapter.worker.request.assert_not_awaited()
    reply_context.llm_generate.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("instruction", ["整理群记录", None])
async def test_owner_answer_cannot_authorize_a_new_send(
    adapter, reply_context, instruction
):
    plugin, event = employee_answer(adapter, reply_context)
    event.inbox_item.task_context = (
        {"instruction": instruction, "requires_delivery": False} if instruction else None
    )
    event.inbox_item.answer = event.message_obj.message_str = "发到群里"
    await model_input(event, reply_context, plugin)
    adapter.connection.tool = AsyncMock(return_value={"items": []})
    await plugin.feishu_read_messages(event)
    adapter.connection.tool.assert_awaited_once()
    reply_context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"send":true,"identifiers":0}'
    )
    result = await plugin.feishu_send_message(event, "群记录")
    assert result.startswith("error:") and "原事项未授权" in result
    adapter.worker.request.assert_not_awaited()
    reply_context.llm_generate.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("include_id", [False, True])
async def test_owner_answer_unconfirmed_group_send_cannot_complete(
    adapter, reply_context, include_id
):
    plugin, event = employee_answer(adapter, reply_context)
    event.inbox_item.task_context["instruction"] = "在群里 @所有人 通知开会"
    await model_input(event, reply_context, plugin)
    reply_context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"send":true,"identifiers":0}'
    )
    adapter.worker.request.return_value = {"identity": "user"}
    if include_id:
        adapter.worker.request.return_value["message_id"] = "sent"
    outcomes = []
    event.set_extra("report_tool_outcome", outcomes.append)
    await plugin.feishu_send_message(event, "开会", mention_all=True)
    adapter.worker.request.assert_awaited_once()
    assert "未确认" in event.get_extra("employee_receipt")
    assert "delivered" not in outcomes


@pytest.mark.asyncio
async def test_owner_card_uses_existing_authorization_and_rechecks_login(
    adapter, reply_context
):
    from astrbot.core.attention import ActionDenied

    plugin, event = employee_answer(adapter, reply_context)
    event.inbox_item.task_context["requires_delivery"] = None
    await model_input(event, reply_context, plugin)
    reply_context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"send":false}'
    )
    assert (await plugin.feishu_send_message(event, "开会")).startswith("error:")
    reply_context.llm_generate.assert_awaited_once()
    event.get_extra("action_scope").login._service._identity_generation += 1
    assert await plugin.feishu_read_messages(event) == SESSION_REQUIRED
    with pytest.raises(ActionDenied, match="no longer active"):
        await adapter.send_from_chat(
            reply_context, event, MessageChain().message("开会")
        )
    adapter.worker.request.assert_not_awaited()


@pytest.mark.asyncio
async def test_owner_model_knows_only_the_open_employee_session(adapter, reply_context):
    plugin = Main(reply_context)
    plugin.connection = adapter.connection
    adapter.config.update(
        group_targets=[{"id": "oc_chat", "name": "Alpha"}, {"id": "oc_beta", "name": "Beta"}],
        private_targets=[{"id": "ou_peer", "name": "Camille"}],
    )
    adapter.route = connection_module.bot_route(adapter.config)
    for chat_id, name in (("oc_chat", "Alpha"), ("oc_beta", "Beta")):
        source = adapter.create_inbound_event(inbound(chat_id=chat_id))
        event = employee_chat(adapter, reply_context, _bot_umo=source.unified_msg_origin)
        text = await model_input(event, reply_context, plugin)
        assert "Employee bot" in text and "飞书数字员工" in text
        assert "群聊" in text and name in text
        assert ("Beta" if name == "Alpha" else "Alpha") not in text
        assert "Camille" not in text and chat_id not in text
        assert "tenant/self" not in text and "本人" in text
        assert "send_message_to_user" in text and "mention_user_id" in text
    adapter.worker.request.assert_not_awaited()

    main = employee_chat(
        adapter, reply_context, _bot_umo="employee:FriendMessage:employee!owner!local",
        _employee_chat=False,
    )
    text = await model_input(main, reply_context, plugin)
    assert "Employee bot" in text and "用户聊天" in text
    assert all(name not in text for name in ("Alpha", "Beta", "Camille"))
    adapter.worker.request.assert_not_awaited()

    adapter.worker.request.return_value = {"peer_id": "ou_peer"}
    private = employee_chat(
        adapter, reply_context, _bot_umo="employee:FriendMessage:tenant/self/oc_private/",
    )
    text = await model_input(private, reply_context, plugin)
    assert "私聊" in text and "Camille" in text and "ou_peer" not in text
    assert "mention_user_id" not in text
    assert "Alpha" not in text and "Beta" not in text
    assert adapter.worker.request.await_args.args[0] == "session.target"
    reply_context.llm_generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_employee_tools_use_bound_chat_without_guessing(adapter, reply_context):
    plugin = Main(reply_context)
    plugin.connection = conn = adapter.connection
    conn.targets = AsyncMock(return_value={"items": [{"id": "oc_wrong", "name": "Other"}]})
    conn.tool = AsyncMock(return_value={"items": []})
    adapter.config["group_targets"].append({"id": "oc_wrong", "name": "Other"})
    adapter.route = connection_module.bot_route(adapter.config)
    event = employee_chat(adapter, reply_context, "看看 Other 群的消息")
    targets = json.loads(await plugin.feishu_search_targets(event, "group"))
    assert targets["items"] == [adapter.config["group_targets"][0]]
    assert not json.loads(await plugin.feishu_search_targets(event, "group", "Other"))["items"]
    assert (await plugin.feishu_search_targets(event, "group", "Other", scope="account")).startswith("error:")
    conn.targets.assert_not_awaited()
    assert (await plugin.feishu_read_messages(event, chat_id="oc_wrong")).startswith("error:")
    assert (await plugin.feishu_reply_rule(event, "list", target="Other")).startswith("error:")
    for args in (["im", "+chat-messages-list", "--chat-id", "oc_wrong"],
                 ["api", "POST", "/open-apis/search/v2/message"],
                 ["api", "POST", "search/v2/message"],
                 ["api", "GET", "im/v1/messages"],
                 ["event", "consume", "im.message.receive_v1"],
                 ["api", "GET", "/open-apis/im/v1/messages"]):
        assert (await plugin.feishu_cli(event, args)).startswith("error:")
    conn.tool.assert_not_awaited()
    adapter.worker.request.assert_not_awaited()
    assert json.loads(await plugin.feishu_read_messages(event, limit=3)) == {"items": []}
    method, params = conn.tool.await_args.args
    assert method == "messages" and params["chat_id"] == "oc_chat" and params["limit"] == 3
    assert params["thread_id"] == "thread" and params["bot_id"] == "employee"
    reply_context.llm_generate.assert_not_awaited()

    main = employee_chat(
        adapter, reply_context, _bot_umo="employee:FriendMessage:employee!owner!local",
        _employee_chat=False,
    )
    assert json.loads(await plugin.feishu_search_targets(main, "group"))["items"] == adapter.config["group_targets"]
    assert "Other" in await plugin.feishu_search_targets(main, "group", "Other", scope="account")
    conn.targets.assert_awaited_once_with("group", "Other", "")
    await plugin.feishu_read_messages(main, chat_id="oc_wrong")
    assert conn.tool.await_args.args[1]["chat_id"] == "oc_wrong"


@pytest.mark.asyncio
async def test_plain_and_private_reads_use_only_the_current_target(adapter, reply_context):
    plugin = Main(reply_context)
    plugin.connection = conn = adapter.connection
    conn.tool = AsyncMock(return_value={"items": []})
    group = employee_chat(adapter, reply_context, _bot_umo="employee:GroupMessage:tenant/self/oc_chat/")
    await plugin.feishu_read_messages(group)
    conn.tool.assert_awaited_once_with("messages", {"chat_id": "oc_chat", "limit": 20, "page_token": ""})
    adapter.worker.request.assert_not_awaited()

    adapter.config["private_targets"] = [{"id": "ou_peer", "name": "Camille"}]
    adapter.route = connection_module.bot_route(adapter.config)
    private = employee_chat(adapter, reply_context, _bot_umo="employee:FriendMessage:tenant/self/oc_private/")
    adapter.worker.request.return_value = {"peer_id": "ou_peer"}
    targets = json.loads(await plugin.feishu_search_targets(private, "user"))
    assert targets["items"] == adapter.config["private_targets"]
    assert not json.loads(await plugin.feishu_search_targets(private, "group"))["items"]
    assert (await plugin.feishu_read_messages(private, user_id="ou_wrong")).startswith("error:")
    await plugin.feishu_read_messages(private)
    assert conn.tool.await_count == 2
    conn.tool.assert_awaited_with("messages", {"user_id": "ou_peer", "limit": 20, "page_token": ""})
    adapter.worker.request.return_value = {"exit_code": 0}
    assert json.loads(await plugin.feishu_cli(private, ["docs", "+fetch", "--doc", "demo"]))["exit_code"] == 0


@pytest.mark.asyncio
async def test_workbench_keeps_chat_scope_only_for_delegated_runs(adapter, reply_context):
    from astrbot.builtin_stars.haulbot_workbench.runner import AppToolEvent
    from astrbot.builtin_stars.haulbot_workbench.store import AppError
    from astrbot.core.attention import ActionScope

    plugin = Main(reply_context)
    plugin.connection = conn = adapter.connection
    conn.tool, conn.targets = AsyncMock(return_value={"items": []}), AsyncMock(return_value={})
    login = reply_context.attention.login
    event = AppToolEvent("app", "run", login)
    event.set_extra("action_scope", ActionScope("owner", event.unified_msg_origin, "", login))
    await plugin.feishu_read_messages(event, chat_id="oc_other")
    assert conn.tool.await_args.args[1]["chat_id"] == "oc_other"
    conn.tool.reset_mock()
    group = employee_chat(adapter, reply_context).unified_msg_origin
    event.set_extra("action_scope", ActionScope("owner", group, "", login))
    with pytest.raises(AppError, match="当前会话"):
        await plugin.feishu_read_messages(event, chat_id="oc_other")
    with pytest.raises(AppError, match="当前会话"):
        await plugin.feishu_cli(event, ["im", "+chat-list"])
    conn.tool.assert_not_awaited()
    assert json.loads(await plugin.feishu_search_targets(event, "group"))["items"] == adapter.config["group_targets"]
    conn.targets.assert_not_awaited()
    await plugin.feishu_read_messages(event)
    assert conn.tool.await_args.args[1]["thread_id"] == "thread"


@pytest.mark.asyncio
async def test_invalid_bindings_do_not_read_or_expand_to_the_account(adapter, reply_context):
    plugin = Main(reply_context)
    plugin.connection = conn = adapter.connection
    conn.tool, conn.targets = AsyncMock(return_value={}), AsyncMock(return_value={})
    adapter.config["private_targets"] = [{"id": "ou_peer", "name": "Camille"}]
    adapter.route = connection_module.bot_route(adapter.config)
    event = employee_chat(adapter, reply_context)
    conn.cli_identity.return_value = {"open_id": "other", "tenant_key": "tenant"}
    await plugin.feishu_read_messages(event)
    conn.cli_identity.return_value = adapter.employee_status["account"]
    wrong_type = employee_chat(adapter, reply_context, _bot_umo="employee:FriendMessage:tenant/self/oc_chat/")
    await plugin.feishu_read_messages(wrong_type)
    conn.tool.assert_not_awaited()
    private = employee_chat(adapter, reply_context, _bot_umo="employee:FriendMessage:tenant/self/oc_private/")

    async def detach(*args):
        conn.adapters.clear()
        return {"peer_id": "ou_peer"}

    adapter.worker.request.side_effect = detach
    assert await plugin.feishu_search_targets(private, "user") == TOOL_ERRORS["CHAT_NOT_ALLOWED"]
    conn.targets.assert_not_awaited()
    conn.adapters["employee"] = adapter
    conn.worker = None
    assert "名称未知" in await model_input(private, reply_context, plugin)
    await plugin.feishu_read_messages(private)
    conn.tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_employee_denial_preserves_known_recipient(adapter, reply_context):
    from astrbot.core.provider.entities import LLMResponse

    reply_context.llm_generate.return_value = model_result(send=False, identifiers=0)
    for target, reason in (("oc_wrong", "当前会话"), ("", "授权")):
        plugin, event = employee_answer(adapter, reply_context)
        await model_input(event, reply_context, plugin)
        result = await plugin.feishu_send_message(event, "demo", chat_id=target)
        assert result.startswith("error:")
        reply = LLMResponse(role="assistant", completion_text="sent")
        await plugin.employee_receipt(event, reply)
        assert "Group" in reply.completion_text and reason in reply.completion_text
        assert "发给谁" not in reply.completion_text
    reply_context.llm_generate.assert_awaited_once()
    reply_context.llm_generate.side_effect = TimeoutError()
    plugin, event = employee_answer(adapter, reply_context)
    await model_input(event, reply_context, plugin)
    error = await plugin.feishu_send_message(event, "demo")
    assert "Group" in error and "授权校验未能完成" in error
    adapter.worker.request.assert_not_awaited()


@pytest.fixture
def employee_inbox(adapter, reply_context):
    from astrbot.dashboard.services.attention_service import AttentionService

    chat = SimpleNamespace(
        core_lifecycle=SimpleNamespace(star_context=reply_context),
        db=reply_context.get_db(),
        _bot_configs=lambda: [adapter.config],
    )
    return AttentionService(chat, "owner", reply_context.attention.login)


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["webchat", "employee"])
@pytest.mark.parametrize("instruction", ["查一下今天的消息", None])
async def test_local_card_answer_keeps_the_original_employee_tool_scope(
    adapter, reply_context, employee_inbox, platform, instruction
):
    from astrbot.dashboard.schemas import InboxDecisionRequest

    employee_inbox.chat.resolve_bot_session_umo = AsyncMock(return_value=None)
    await reply_context.get_db().create_platform_session("owner", platform, "room")
    reply_context.get_event_queue = lambda: adapter._event_queue
    scope = await employee_inbox.session_scope("room")
    task = await reply_context.attention.report(
        scope, title="查记录", content="重新查吗？", status="needs_you",
        task_context=(
            {"instruction": instruction, "requires_delivery": False} if instruction else None
        ),
    )
    await employee_inbox.decide(
        task.id, InboxDecisionRequest(action="answer", version=task.version, answer="再查一次")
    )
    event = adapter._event_queue.get_nowait()
    plugin = Main(reply_context)
    plugin.connection = adapter.connection
    args = ["im", "+messages-search", "--query", "会议"]
    adapter.worker.request.return_value = {"data": {"exit_code": 0}}
    try:
        assert event.get_extra("feishu_turn") is None
        assert json.loads(await plugin.feishu_cli(event, args)) == {"data": {"exit_code": 0}}
        adapter.worker.request.assert_awaited_once_with(
            "feishu.cli", {"argv": args}, timeout=180
        )
        assert adapter.connection.cli_identity.await_count == 2
        assert adapter.connection.cli_identity.await_args.args[0] is scope.login
        scope.login._service._identity_generation += 1
        assert await plugin.feishu_cli(event, args) == SESSION_REQUIRED
        adapter.worker.request.assert_awaited_once()
    finally:
        event.resolve_processing_receipt()
        await asyncio.gather(*reply_context.attention.running)


@pytest.mark.asyncio
@pytest.mark.parametrize("send", [True, False])
async def test_smart_reply_is_one_ordinary_owner_decision_even_after_restart(
    adapter, reply_context, employee_inbox, send
):
    from astrbot.core.attention import ActionScope
    from astrbot.core.db.attention import ItemConflict
    from astrbot.dashboard.schemas import InboxDecisionRequest, InboxItemView

    inbox = employee_inbox
    event = adapter.create_inbound_event(inbound(parent_id=""))
    assert await event.prepare_reply(reply_context)
    event.set_extra("final_reply", "draft")
    assert await event.finish_reply() == "pending_reply"
    adapter.worker.request.assert_not_awaited()
    await inbox.store.recover()
    assert not await inbox.store.inbox("other")
    assert not await inbox.reminders()
    assert not reply_context.attention.pending
    (item,) = await inbox.inbox()
    InboxItemView.model_validate(item)
    assert item["kind"] == "task" and item["status"] == "needs_you"
    assert item["draft"] == "draft" and item["target"] == "Group"
    assert "can_remember" not in item and item["expires"] is None
    assert "delivery" not in item and "incoming" not in str(item)
    with pytest.raises(ItemConflict):
        await inbox.attention.report(
            ActionScope("owner", event.unified_msg_origin, ""),
            title="override",
            content="other",
            status="needs_you",
            item_id=item["id"],
            version=1,
        )
    with pytest.raises(ValueError):
        InboxDecisionRequest(action="send", answer="raw instruction", version=1)
    with pytest.raises(ValueError):
        InboxDecisionRequest(action="send", remember=True, version=1)
    answer = "draft" if send else None
    decision = InboxDecisionRequest(action="send" if send else "cancel", version=1)
    outcomes = await asyncio.gather(
        *(inbox.decide(item["id"], decision) for _ in range(2)),
        return_exceptions=True,
    )
    assert sum(isinstance(value, ItemConflict) for value in outcomes) == 1
    assert outcomes.count(None) == 1
    decisions = [
        call.args[1]
        for call in adapter.worker.request.await_args_list
        if call.args[0] == "reply.decide"
    ]
    assert decisions == [
        {
            "action": decision.action,
            "text": answer,
            "message_id": "incoming",
            "chat_id": "oc_chat",
            "thread_id": "thread",
            "bot_id": "employee",
        }
    ]
    (final,) = await inbox.inbox()
    assert final["status"] == ("done" if send else "canceled")
    assert final["answer"] == answer and final["draft"] is None
    with pytest.raises(ItemConflict):
        await inbox.decide(item["id"], decision)
    same = adapter.create_inbound_event(inbound(message_id="same", parent_id=""))
    assert await same.prepare_reply(reply_context)
    same.set_extra("final_reply", "new reply")
    assert await same.finish_reply() == "pending_reply"
    reply_context.llm_generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_review_after_a_group_correction_drops_the_draft_and_accepts_owner_answer(
    adapter, reply_context, employee_inbox
):
    from astrbot.core.db.attention import ItemConflict
    from astrbot.dashboard.schemas import InboxDecisionRequest

    event = adapter.create_inbound_event(inbound(parent_id=""))
    assert await event.prepare_reply(reply_context)
    event.set_extra("final_reply", "旧地址")
    assert await event.finish_reply() == "pending_reply"
    (original,) = await employee_inbox.inbox()
    adapter.worker.request.side_effect = WorkerError("changed", code="REPLY_CHANGED")
    with pytest.raises(ItemConflict):
        await employee_inbox.decide(
            original["id"], InboxDecisionRequest(action="send", version=1)
        )
    adapter.worker.request.side_effect = None
    adapter.worker.request.return_value = {
        "incoming": {"revision": "r1", "changes": ["地点改到南门", "password=private"]}
    }
    (question,) = await employee_inbox.inbox()
    assert question["status"] == "needs_you" and not question["draft"]
    assert "地点改到南门" in question["content"] and "private" not in str(question)
    assert (await employee_inbox.inbox())[0]["version"] == question["version"]
    await employee_inbox.decide(
        question["id"],
        InboxDecisionRequest(action="answer", version=question["version"], answer="请回复南门见"),
    )
    turn = await asyncio.wait_for(adapter._event_queue.get(), 2)
    plugin = Main(reply_context)
    plugin.connection = adapter.connection
    reply_context.llm_generate.return_value = model_result(send=True, identifiers=0)
    adapter.worker.request.return_value = {"message_id": "sent", "identity": "user"}
    assert not (await plugin.feishu_send_message(turn, "南门见")).startswith("error:")
    method, params = adapter.worker.request.await_args.args
    assert method == "reply.decide" and params["revision"] == "r1"
    assert params["text"] == "南门见"
    turn.resolve_processing_receipt()
    await asyncio.gather(*adapter._inbound_tasks)
    (done,) = await employee_inbox.inbox()
    assert done["status"] == "done" and done["answer"] == "南门见"


@pytest.mark.asyncio
async def test_limited_reply_returns_only_for_review_without_replaying_the_agent(
    adapter, reply_context, employee_inbox
):
    review = {"revision": "r1", "changes": ["地点更正"]}
    event = adapter.create_inbound_event(inbound(parent_id="", review=review))
    assert not await event.prepare_reply(reply_context)
    assert await event.finish_reply() == "pending_reply"
    reply_context.conversations.append_message.assert_not_awaited()
    reply_context.llm_generate.assert_not_awaited()
    adapter.worker.request.assert_not_awaited()
    adapter.worker.request.return_value = {"incoming": review}
    (question,) = await employee_inbox.inbox()
    assert "地点更正" in question["content"] and not question["draft"]


@pytest.mark.asyncio
async def test_review_during_worker_handoff_keeps_the_question_open(
    adapter, reply_context, employee_inbox
):
    from astrbot.core.db.attention import ItemConflict
    from astrbot.dashboard.schemas import InboxDecisionRequest

    event = adapter.create_inbound_event(inbound())
    assert await event.prepare_reply(reply_context)
    event.set_extra("final_reply", "draft")
    assert await event.finish_reply() == "pending_reply"
    (item,) = await employee_inbox.inbox()
    adapter.worker.request.side_effect = WorkerError("pending", code="INBOUND_NOT_READY")
    with pytest.raises(ItemConflict):
        await employee_inbox.decide(
            item["id"], InboxDecisionRequest(action="send", version=1)
        )
    adapter.worker.request.side_effect = None
    (pending,) = await employee_inbox.inbox()
    assert pending["status"] == "needs_you" and pending["answer"] is None
    await employee_inbox.decide(
        item["id"], InboxDecisionRequest(action="cancel", version=pending["version"])
    )
    assert (await employee_inbox.inbox())[0]["status"] == "canceled"


@pytest.mark.asyncio
async def test_review_never_sends_after_manual_answer_or_unknown_delivery(
    adapter, reply_context, employee_inbox
):
    from astrbot.core.db.attention import ItemConflict
    from astrbot.dashboard.schemas import InboxDecisionRequest

    for key in ("manual", "uncertain"):
        event = adapter.create_inbound_event(inbound(message_id=key))
        assert await event.prepare_reply(reply_context)
        event.set_extra("final_reply", "draft")
        assert await event.finish_reply() == "pending_reply"
    adapter.worker.request.return_value = {
        "manual": "answered",
        "uncertain": "pending_reply",
    }
    pending, done = await employee_inbox.inbox()
    assert done["status"] == "done"
    decision = InboxDecisionRequest(action="send", version=1)
    with pytest.raises(ItemConflict):
        await employee_inbox.decide(done["id"], decision)
    with pytest.raises(ItemConflict):
        await employee_inbox.decide(pending["id"], decision)
    with pytest.raises(ItemConflict):
        await employee_inbox.decide(pending["id"], decision)
    assert (await employee_inbox.inbox())[0]["status"] == "unknown"
    assert [call.args[0] for call in adapter.worker.request.await_args_list].count(
        "reply.decide"
    ) == 1


@pytest.mark.asyncio
async def test_off_and_auto_only_affect_the_original_reply(
    adapter, reply_context, employee_inbox
):
    from astrbot.core.astr_agent_runtime.tools.message_tools import (
        SendMessageToUserTool,
    )
    from astrbot.core.attention import ActionScope

    adapter.route["reply_mode"] = "off"
    event = adapter.create_inbound_event(inbound())
    assert not await event.prepare_reply(reply_context)
    reply_context.conversations.append_message.assert_awaited_once()
    reply_context.llm_generate.assert_not_awaited()
    assert not await employee_inbox.inbox()
    adapter.route["reply_mode"] = "auto"
    event = adapter.create_inbound_event(inbound(message_id="next"))
    scope = ActionScope("owner", event.unified_msg_origin, "")
    await reply_context.attention.set_mode(scope, "ask", 0)
    assert await event.prepare_reply(reply_context)
    message = await SendMessageToUserTool().call(
        SimpleNamespace(context=SimpleNamespace(event=event)),
        messages=[{"type": "plain", "text": "extra"}],
    )
    assert message.startswith("error:")
    adapter.worker.request.assert_not_awaited()
    event.set_extra("final_reply", "reply")
    assert await event.finish_reply() == "completed"
    assert adapter.worker.request.await_args.args[1]["reply_to"] == "next"
    assert await reply_context.attention.restricted(scope)
    assert not await employee_inbox.inbox()
    previous = event.reply_history(
        [
            {"id": "private", "message": "private instructions"},
            {"id": "employee:last", "message": "delivered"},
            {"id": event.incoming_event_id, "message": "now"},
        ]
    )
    assert previous == ["delivered"]


@pytest.mark.asyncio
async def test_reply_rule_tools_require_an_explicit_owner_request_and_one_target(
    adapter, reply_context
):
    from astrbot.builtin_stars.haulbot_workbench.runner import AppToolEvent

    plugin = Main(reply_context)
    plugin.connection = adapter.connection
    event = employee_chat(adapter, reply_context, "以后群里有人打招呼，自动回复")
    set_rule = {"operation": "set", "condition": "打招呼", "action": "auto"}
    for other in (
        adapter.create_inbound_event(inbound()),
        employee_chat(adapter, reply_context, _chatui_origin=False),
        AppToolEvent("app", "run", reply_context.attention.login),
    ):
        assert (await plugin.feishu_reply_rule(other, **set_rule)).startswith("error:")
    reply_context.llm_generate.assert_not_awaited()
    for response in ("invalid", '{"explicit":false}', '{"explicit":1}'):
        reply_context.llm_generate.return_value = SimpleNamespace(
            completion_text=response
        )
        assert (await plugin.feishu_reply_rule(event, **set_rule)).startswith("error:")
    reply_context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"explicit":true}'
    )
    key = json.loads(await plugin.feishu_reply_rule(event, **set_rule))["rule_id"]
    result = json.loads(await plugin.feishu_reply_rule(event, "list"))
    assert result["target"] == "Group" and list(result["rules"]) == [key]
    assert "tools" not in reply_context.llm_generate.await_args.kwargs
    reply_context.llm_generate.return_value = SimpleNamespace(
        completion_text=json.dumps({"matches": {key: "hello"}, "uncertain": False})
    )
    incoming = adapter.create_inbound_event(inbound(parent_id=""))
    assert await incoming.prepare_reply(reply_context)
    assert incoming.get_extra("reply_instruction") == "打招呼"
    event.message_obj.message_str = "删除打招呼自动回复规则"
    reply_context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"explicit":true}'
    )
    await plugin.feishu_reply_rule(event, "delete", rule_id=key)
    assert not json.loads(await plugin.feishu_reply_rule(event, "list"))["rules"]
    incoming.set_extra("final_reply", "hi")
    assert await incoming.finish_reply() == "pending_reply"
    adapter.worker.request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("access", ["disabled", "persona", "admin", "approve", "deny", "revoked"])
async def test_smart_reply_extra_read_requires_session_and_tool_permission(
    adapter, reply_context, access
):
    from astrbot.builtin_stars.haulbot_feishu_employee.reply_policy import choose_reply
    from astrbot.core.attention import ActionScope
    from tests.fixtures.helpers import pending_approval

    context = reply_context
    event = adapter.create_inbound_event(inbound(parent_id=""))
    event.login = context.attention.login
    tool = context.get_llm_tool_manager().get_func("feishu_read_messages")
    if access == "disabled":
        tool.active = False
    elif access == "persona":
        context.persona_manager.resolve_selected_persona.return_value = ("p", {"tools": []}, False)
    elif access == "admin":
        context.get_llm_tool_manager()._check_tool_permission.return_value = "denied"
    else:
        scope = ActionScope("owner", event.unified_msg_origin, "", event.login)
        await context.attention.set_mode(scope, "ask", 0)
    context.llm_generate.side_effect = [
        model_result(read={"limit": 12}),
        model_result(matches={"rule": "hello"}, uncertain=False),
    ]
    adapter.worker.request.return_value = {"items": [{"message_id": "earlier", "text": "hello"}]}
    task = asyncio.create_task(choose_reply(
        context, event, {"rule": {"condition": "hello", "action": "auto"}}
    ))
    if access in ("approve", "deny", "revoked"):
        approval = await pending_approval(context.attention)
        assert approval.umo == event.unified_msg_origin
        adapter.worker.request.assert_not_awaited()
        if access == "revoked":
            tool.active = False
        await context.attention.decide("owner", approval.id, 1, access != "deny")
    decision, _ = await asyncio.wait_for(task, 2)
    assert decision == ("auto" if access == "approve" else "ask")
    assert adapter.worker.request.await_count == int(access == "approve")
    assert not context.attention.pending


@pytest.mark.asyncio
async def test_drafting_filters_share_the_inbound_read_budget(adapter, reply_context):
    event = adapter.create_inbound_event(inbound(parent_id="", thread_id=""))
    assert await event.prepare_reply(reply_context)
    plugin = Main(reply_context)
    adapter.worker.request.return_value = {
        "items": [
            {"message_id": "other", "text": "订单", "same_sender": False},
            {"message_id": "noise", "text": "无关", "same_sender": True},
            {"message_id": "match", "text": "订单进度", "same_sender": True},
        ],
        "has_more": True, "page_token": "opaque",
    }
    result = json.loads(await plugin.feishu_read_messages(
        event, day="2026-12-27", sender="same", keyword="订单", limit=14
    ))
    assert [row["id"] for row in result["items"]] == ["match"]
    assert result["page_token"] == "next" and event.discussion.pages == 1
    assert adapter.worker.request.await_args.args[1]["day"] == "2026-12-27"
    assert "opaque" not in str(result)
    invalid = await plugin.feishu_read_messages(event, page_token="next", keyword="变更")
    assert invalid.startswith("error:")
    adapter.worker.request.assert_awaited_once()
    await plugin.feishu_read_messages(event, page_token="next")
    args = adapter.worker.request.await_args.args[1]
    assert args["page_token"] == "opaque" and args["day"] == "2026-12-27"


@pytest.mark.asyncio
async def test_reply_follows_a_verified_quote_and_pages_only_its_own_conversation(
    adapter, reply_context, employee_inbox
):
    from astrbot.builtin_stars.haulbot_feishu_employee.reply_policy import (
        rule_scope,
        save_rule,
    )
    from astrbot.core.provider.entities import ProviderRequest

    scope = rule_scope(
        "owner", "employee", adapter.employee_status["account"], "oc_chat"
    )
    key = await save_rule(reply_context.get_db(), scope, "查询订单进度", "auto")
    source = adapter.create_inbound_event(
        inbound(
            content='{"text":"@_user_1 那单呢"}',
            reply={
                "message_id": "parent",
                "sender_id": "colleague",
                "message_type": "text",
                "content": '{"text":"昨天那票订单"}',
            },
            recent=[
                {"message_id": "before", "text": "查一下昨天的单"},
                {"message_id": "hidden", "text": "password=private"},
            ],
        )
    )
    reply_context.llm_generate.side_effect = [
        SimpleNamespace(completion_text=json.dumps(response))
        for response in (
            {"read": {"limit": 13, "keyword": "订单", "sender": "same"}},
            {"read": {"older": True}},
            {"matches": {key: "那单"}, "uncertain": False},
        )
    ]
    adapter.worker.request.side_effect = [
        {
            "items": [{"message_id": "noise", "text": "其他订单"}],
            "has_more": True,
            "page_token": "opaque",
        },
        {
            "items": [
                {"message_id": "order", "same_sender": True, "text": "订单 ABC-123"}
            ]
        },
        WorkerError("changed", code="REPLY_CHANGED"),
    ]
    assert await source.prepare_reply(reply_context)
    assert source.get_extra("reply_instruction") == "查询订单进度"
    calls = adapter.worker.request.await_args_list
    assert [call.args[0] for call in calls] == ["reply.context"] * 2
    assert calls[0].args[1] == {
        "bot_id": "employee",
        "message_id": "incoming",
        "limit": 13,
        "day": "",
        "page_token": "",
    }
    assert calls[1].args[1]["page_token"] == "opaque"
    first, _, last = reply_context.llm_generate.await_args_list
    assert "昨天那票订单" in first.kwargs["prompt"]
    assert "password" not in first.kwargs["prompt"]
    assert (
        "ABC-123" in last.kwargs["prompt"] and "其他订单" not in last.kwargs["prompt"]
    )
    assert "opaque" not in last.kwargs["prompt"]
    plugin = Main(reply_context)
    reply_context.get_config = lambda umo: {}
    req = ProviderRequest(prompt=source.message_str)
    await plugin.employee_reply_context(source, req)
    assert "ABC-123" in req.extra_user_content_parts[0].text
    assert (await plugin.feishu_read_messages(source, chat_id="oc_other")).startswith(
        "error:"
    )
    source.set_extra("final_reply", "已到仓")
    assert await source.finish_reply() == "pending_reply"
    assert len(calls) == 3
    adapter.worker.request.side_effect = None
    adapter.worker.request.return_value = {"incoming": "pending_reply"}
    (question,) = await employee_inbox.inbox()
    assert not question["draft"] and question["status"] == "needs_you"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "request_data, calls",
    [
        ({"limit": 51}, 0),
        ({"chat_id": "oc_another"}, 0),
        ({"older": True}, 0),
        ({"limit": 1}, 4),
    ],
)
async def test_inbound_history_bounds_and_no_cross_chat_redirect(
    adapter, reply_context, request_data, calls
):
    from astrbot.builtin_stars.haulbot_feishu_employee.reply_policy import choose_reply

    event = adapter.create_inbound_event(inbound(parent_id=""))
    event.login = reply_context.attention.login
    reply_context.llm_generate.return_value = SimpleNamespace(
        completion_text=json.dumps({"read": request_data})
    )
    adapter.worker.request.return_value = {"items": []}
    decision, _ = await choose_reply(
        reply_context, event, {"1": {"condition": "订单", "action": "auto"}}
    )
    assert decision == "ask" and adapter.worker.request.await_count == calls


@pytest.mark.asyncio
async def test_reply_context_caps_history_at_200_messages(adapter):
    event = adapter.create_inbound_event(inbound(parent_id=""))
    event.discussion.remaining = 1_000_000
    items = [
        {"message_id": f"m{index}", "text": "x"}
        for index in range(250)
    ]
    event.discussion._include(items)
    assert len(event.discussion.items) == 200


def test_inbound_reply_tools_require_trusted_implementations_and_read_only_annotations():
    from mcp.types import Tool, ToolAnnotations

    from astrbot.builtin_stars.haulbot_feishu_employee.reply_policy import (
        inbound_reply_tool,
    )
    from astrbot.core.agent.mcp_client import MCPTool
    from astrbot.core.agent.tool import FunctionTool
    from astrbot.core.astr_agent_runtime.tools.cron_tools import FutureTaskTool
    from astrbot.core.astr_agent_runtime.tools.knowledge_base_tools import (
        KnowledgeBaseQueryTool,
    )
    from astrbot.core.provider.tms_mcp import TMS_MCP_NAME

    assert inbound_reply_tool(KnowledgeBaseQueryTool())
    assert not inbound_reply_tool(FutureTaskTool())
    assert not inbound_reply_tool(FunctionTool("kunyun_query", "", {}))
    assert inbound_reply_tool(
        FunctionTool(
            "feishu_read_messages",
            "",
            {},
            handler=Main.feishu_read_messages,
            handler_module_path=Main.__module__,
        )
    )
    for readonly, builtin in [(True, True), (False, True), (True, False)]:
        tool = Tool(
            name="orders",
            inputSchema={},
            annotations=ToolAnnotations(readOnlyHint=readonly),
        )
        assert inbound_reply_tool(
            MCPTool(tool, None, TMS_MCP_NAME, builtin=builtin)
        ) == (readonly and builtin)


@pytest.mark.asyncio
async def test_smart_reply_falls_back_to_owner_on_conflict_missing_evidence_or_failure(
    adapter, reply_context
):
    from astrbot.builtin_stars.haulbot_feishu_employee.reply_policy import (
        choose_reply,
        rule_scope,
    )

    event = adapter.create_inbound_event(inbound(parent_id=""))
    rules = {key: {"condition": key, "action": key} for key in ("auto", "off")}
    for response in (
        {"matches": {}, "uncertain": False},
        {"matches": {"auto": "hello", "off": "hello"}, "uncertain": False},
        {"matches": {"auto": "hello"}, "uncertain": True},
        {"matches": {"auto": "not in message"}, "uncertain": False},
        {"matches": {"invented": "hello"}, "uncertain": False},
        {"action": "auto"},
    ):
        reply_context.llm_generate.return_value = SimpleNamespace(
            completion_text=json.dumps(response)
        )
        assert (await choose_reply(reply_context, event, rules))[0] == "ask"
    reply_context.llm_generate.side_effect = TimeoutError
    assert (await choose_reply(reply_context, event, rules))[0] == "ask"
    account = adapter.employee_status["account"]
    assert (
        len(
            {
                rule_scope("owner", "employee", account, "oc_chat"),
                rule_scope("other", "employee", account, "oc_chat"),
                rule_scope("owner", "another", account, "oc_chat"),
                rule_scope("owner", "employee", account, "oc_other"),
                rule_scope(
                    "owner", "employee", {**account, "open_id": "other"}, "oc_chat"
                ),
            }
        )
        == 5
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["feishu_send_message", "send_message_to_user"])
async def test_unapproved_send_cannot_be_reported_as_a_success(
    adapter, reply_context, tool
):
    from astrbot.core.provider.entities import LLMResponse

    plugin = Main(reply_context)
    event = employee_chat(adapter, reply_context)
    result = LLMResponse(role="assistant", completion_text="已发送所有内容")
    await plugin.employee_send_started(event, SimpleNamespace(name=tool), {})
    await plugin.employee_receipt(event, result)
    assert result.completion_text.startswith("未发送")
    adapter.worker.request.assert_not_awaited()


@pytest.mark.asyncio
async def test_employee_chat_only_sends_requested_waybills_once_with_real_mention(
    adapter, reply_context
):
    from astrbot.core.provider.entities import LLMResponse

    plugin = Main(reply_context)
    plugin.connection = adapter.connection
    text = "WB001\nWB002\nWB003\nWB004"
    prompt = "把这四条待审核的运单发到群里，并艾特所有人"
    reply_context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"send":true,"identifiers":4}'
    )
    for wrong in (
        text + "\n共四条",
        text + "\nWB005",
        text.replace("WB004", "WB003"),
        "WB001",
    ):
        plugin, event = employee_answer(adapter, reply_context)
        event.inbox_item.task_context["instruction"] = prompt
        await model_input(event, reply_context, plugin)
        assert (
            await plugin.feishu_send_message(event, wrong, mention_all=True)
        ).startswith("error:")
    assert reply_context.llm_generate.await_count == 4
    reply_context.llm_generate.reset_mock()
    wrong = employee_chat(adapter, reply_context, prompt)
    assert (
        await plugin.feishu_send_message(wrong, text, chat_id="oc_other")
    ).startswith("error:")
    assert (
        await plugin.feishu_cli(wrong, ["im", "+messages-send", "--text", text])
    ).startswith("error:")
    adapter.worker.request.assert_not_awaited()
    event = employee_chat(adapter, reply_context, prompt)
    adapter.connection.cli_identity.return_value = {"open_id": "other", "tenant_key": "tenant"}
    assert (await plugin.feishu_send_message(event, text, mention_all=True)).startswith("error:")
    adapter.worker.request.assert_not_awaited()
    adapter.connection.cli_identity.return_value = adapter.employee_status["account"]
    event = employee_chat(adapter, reply_context, prompt)
    adapter.worker.request.return_value["mention_all"] = True
    responses = await asyncio.gather(
        *(plugin.feishu_send_message(event, text, mention_all=True) for _ in range(2))
    )
    assert sum(response.startswith("error:") for response in responses) == 1
    reply_context.llm_generate.assert_not_awaited()
    adapter.worker.request.assert_awaited_once()
    method, params = adapter.worker.request.await_args.args
    assert (
        method == "send" and params["text"] == '<at user_id="all">所有人</at> ' + text
    )
    assert params["chat_id"] == "oc_chat" and params["thread_id"] == "thread"
    result = LLMResponse(role="assistant", completion_text="我发送了图片和统计")
    await plugin.employee_receipt(event, result)
    assert (
        "图片" not in result.completion_text and "已 @所有人" in result.completion_text
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    (
        {"identity": "bot", "message_id": "id"},
        {"identity": "user"},
        {"identity": "user", "message_id": False},
    ),
)
async def test_no_delivery_claim_when_receipt_is_invalid(adapter, reply_context, reply):
    from astrbot.core.provider.entities import LLMResponse

    plugin = Main(reply_context)
    plugin.connection = adapter.connection
    event = employee_chat(adapter, reply_context, "请回复 hello")
    adapter.worker.request.return_value = reply
    reply_context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"send":true,"identifiers":0}'
    )
    outcome = await plugin.feishu_send_message(event, "hello")
    assert outcome.isError and outcome.structuredContent == {"delivery": "unknown"}
    result = LLMResponse(role="assistant", completion_text="成功")
    await plugin.employee_receipt(event, result)
    assert "成功" not in result.completion_text and "未确认" in result.completion_text
    adapter.worker.request.assert_awaited_once()


@pytest.mark.asyncio
async def test_employee_attachments_validate_before_any_send_and_clean_up(
    adapter, reply_context, monkeypatch
):

    staged = []

    async def download(url, path, limit):
        staged.append(path)
        PillowImage.new("RGB", (2, 2)).save(path, "PNG")

    monkeypatch.setattr(media, "_download", download)
    image = Image.fromURL("https://example.invalid/proof?token=fixture")
    parts = MessageChain([Plain("one"), image, Plain(" two"), image])
    reply_context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"send":true,"identifiers":0}'
    )
    event = employee_chat(adapter, reply_context, "发正文和两张图")
    sent = []

    async def send(method, params):
        assert method == "send" and "https:" not in str(params)
        sent.append(params["kind"])
        if params["kind"] == "image":
            assert Path(params["path"]).is_file()
            raise WorkerError("private details")
        return {"identity": "user", "message_id": "one"}

    adapter.worker.request.side_effect = send
    with pytest.raises(WorkerError, match="已确认 1 项"):
        await adapter.send_from_chat(reply_context, event, parts)
    assert sent == ["text", "image"] and len(staged) == 2
    assert not any(path.parent.exists() for path in staged)
    assert "private" not in event.get_extra("employee_receipt")

    async def bad_image(url, path, limit):
        path.write_bytes(b"invalid image")

    monkeypatch.setattr(media, "_download", bad_image)
    with pytest.raises(ValueError, match="未发送"):
        await adapter.send_chain(parts, adapter.session_target(event.session))
    assert sent == ["text", "image"]


@pytest.mark.asyncio
async def test_employee_refuses_private_hosts_and_inline_credentials(
    adapter, reply_context, tmp_path
):
    from astrbot.builtin_stars.haulbot_feishu_employee.media import prepare_attachment
    from astrbot.core.attention import ActionDenied

    for url in (
        "https://127.0.0.1/image",
        "https://[::1]/file",
        "http://example.invalid/image",
        "https://10.0.0.1/f",
    ):
        with pytest.raises(ValueError, match="未发送"):
            await prepare_attachment(Image.fromURL(url), tmp_path, 1)
    event = employee_chat(adapter, reply_context)
    for text in (
        "https://example.invalid/pod?access_token=fixture",
        "![proof](https://example.invalid/img)",
        '<img src="https://example.invalid/img">',
        '<at user_id="all">所有人</at>',
        "[image upload failed, sending link] https://example.invalid/image",
    ):
        with pytest.raises((ActionDenied, ValueError)):
            await adapter.send_chain(
                MessageChain([Plain(text)]), adapter.session_target(event.session)
            )
    adapter.worker.request.assert_not_awaited()


def model_result(**data):
    return SimpleNamespace(completion_text=json.dumps(data, ensure_ascii=False))


async def queue_owner_input(adapter, reply_context, employee_inbox, owner):
    from astrbot.core.platform.astr_message_event import is_local_chat_event
    from astrbot.dashboard.schemas import InboxDecisionRequest

    source = adapter.create_inbound_event(
        inbound(parent_id="", content='{"text":"今天喝什么咖啡"}')
    )
    assert await source.prepare_reply(reply_context)
    source.set_extra("final_reply", "喝拿铁")
    assert await source.finish_reply() == "pending_reply"
    (item,) = await employee_inbox.inbox()
    await employee_inbox.decide(
        item["id"], InboxDecisionRequest(action="answer", answer=owner, version=1)
    )
    event = adapter._event_queue.get_nowait()
    assert event.message_obj.message_str == owner
    assert is_local_chat_event(event) and event.get_platform_name() == "webchat"
    assert (
        event.get_extra("employee_chat")
        == source.unified_msg_origin
        == event.unified_msg_origin
    )
    assert event.get_extra("feishu_turn") is employee_inbox.login
    assert event.get_extra("private_conversation_id") == source.cid
    local = reply_context.conversations.append_plugin_event.await_args.args[1]
    assert local["status"] == "instruction"
    assert local["message"] == [{"type": "plain", "text": owner}]
    assert (await employee_inbox.inbox())[0]["status"] == "working"
    reply_context.llm_generate.assert_not_awaited()
    return source, event


@pytest.mark.asyncio
async def test_inbox_runs_private_chat_with_lookup_then_reply(
    adapter, reply_context, employee_inbox
):
    owner = "先查一下群里最后一次讨论的时间，再回复他"
    source, event = await queue_owner_input(
        adapter, reply_context, employee_inbox, owner
    )
    plugin = Main(reply_context)
    plugin.connection = adapter.connection
    prompt = await model_input(event, reply_context, plugin)
    assert "喝拿铁" in prompt and "Group" in prompt and "Employee bot" in prompt
    adapter.connection.tool = AsyncMock(return_value={"text": "明天九点"})
    assert (await plugin.feishu_read_messages(event, chat_id="oc_other")).startswith("error:")
    adapter.connection.tool.assert_not_awaited()
    result = await plugin.feishu_read_messages(event)
    assert "明天九点" in result
    assert adapter.connection.tool.await_args.args[1]["thread_id"] == "thread"
    assert not any(
        c.args[0] == "reply.decide" for c in adapter.worker.request.await_args_list
    )
    reply_context.llm_generate.return_value = model_result(send=True, identifiers=0)
    assert "sent" in await plugin.feishu_send_message(event, "明天九点。")
    assert (await plugin.feishu_send_message(event, "重复")).startswith("error:")
    event.resolve_processing_receipt()
    await asyncio.gather(*adapter._inbound_tasks)
    calls = [
        c.args[1]
        for c in adapter.worker.request.await_args_list
        if c.args[0] == "reply.decide"
    ]
    assert len(calls) == 1 and calls[0]["text"] == "明天九点。"
    assert calls[0]["message_id"] == "incoming" and calls[0]["thread_id"] == "thread"
    assert not any(c.args[0] == "send" for c in adapter.worker.request.await_args_list)
    (final,) = await employee_inbox.inbox()
    assert final["status"] == "done" and final["answer"] == "明天九点。"
    log = reply_context.conversations.append_plugin_event.await_args
    assert log.kwargs["cid"] == source.cid
    assert "message" not in log.args[1] and log.args[1]["reply_id"]


@pytest.mark.asyncio
async def test_inbox_instruction_separates_reply_and_rule_and_records_the_turn(
    adapter, reply_context, employee_inbox
):
    from astrbot.builtin_stars.haulbot_feishu_employee.reply_policy import rules

    owner = (
        "你回复：我看看，能不能用经费报销；同时以后这种日常非业务问题，你正常闲聊就好了"
    )
    event, turn = await queue_owner_input(adapter, reply_context, employee_inbox, owner)
    text = "我看看，能不能用经费报销。"
    rule = {"condition": "日常非业务问题，正常闲聊", "action": "auto"}
    reply_context.llm_generate.side_effect = [
        model_result(send=True, identifiers=0),
        model_result(explicit=True),
    ]
    plugin = Main(reply_context)
    plugin.connection = adapter.connection
    assert "sent" in await plugin.feishu_send_message(turn, text)
    assert "rule_id" in await plugin.feishu_reply_rule(turn, "set", **rule)
    turn.resolve_processing_receipt()
    await asyncio.gather(*adapter._inbound_tasks)
    calls = [
        c.args[1]
        for c in adapter.worker.request.await_args_list
        if c.args[0] == "reply.decide"
    ]
    assert len(calls) == 1 and calls[0]["text"] == text
    assert calls[0]["message_id"] == "incoming" and calls[0]["thread_id"] == "thread"
    assert "以后" not in str(adapter.worker.request.await_args_list)
    assert "你回复" not in str(adapter.worker.request.await_args_list)
    assert all(
        "tools" not in c.kwargs for c in reply_context.llm_generate.await_args_list
    )
    saved = await rules(reply_context.get_db(), event.rule_scope)
    assert list(saved.values()) == [rule]
    (final,) = await employee_inbox.inbox()
    assert final["status"] == "done" and final["answer"] == text
    writer = reply_context.conversations.create_event_writer.return_value
    writer.append_message.assert_awaited_once()
    assert writer.append_message.await_args.args[0] == {
        "role": "assistant",
        "content": text,
    }
    assert owner not in str(writer.append_message.await_args)
    log = reply_context.conversations.append_plugin_event.await_args
    assert log.kwargs["cid"] == event.cid
    assert "message" not in log.args[1] and log.args[1]["rule"] == rule
    assert log.args[1]["status"] == "done" and log.args[1]["owner"] == "owner"
    reply_context.llm_generate.side_effect = None
    reply_context.llm_generate.return_value = model_result(
        matches={next(iter(saved)): "茶"}, uncertain=False
    )
    next_message = adapter.create_inbound_event(
        inbound(message_id="other", parent_id="", content='{"text":"今天喝什么茶"}')
    )
    assert await next_message.prepare_reply(reply_context)
    assert next_message.get_extra("reply_instruction") == rule["condition"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "research",
        "echo",
        "no_authorization",
        "private",
        "expired",
        "timeout",
        "uncertain",
        "rejected",
        "stopped",
    ],
)
async def test_inbox_instruction_never_falls_through_to_raw_send(
    adapter, reply_context, employee_inbox, case
):
    from astrbot.builtin_stars.haulbot_feishu_employee.reply_policy import rules

    instruction = "先调查一下原因，暂时不要发给对方"
    source, event = await queue_owner_input(
        adapter, reply_context, employee_inbox, instruction
    )
    plugin = Main(reply_context)
    plugin.connection = adapter.connection
    reply_context.llm_generate.return_value = model_result(
        send=case != "no_authorization", identifiers=0
    )
    if case == "expired":
        employee_inbox.login._service._identity_generation += 1
    if case == "timeout":
        reply_context.llm_generate.side_effect = TimeoutError()
    if case in ("uncertain", "rejected"):
        adapter.worker.request.side_effect = WorkerError(
            "failed",
            code="DELIVERY_UNCERTAIN" if case == "uncertain" else "INVALID_SEND",
        )
    if case == "research":
        event.set_extra("final_reply", "查到两个可能的原因。需要继续核实吗？")
    elif case != "stopped":
        text = {
            "echo": instruction,
            "private": "https://example.invalid/file?signature=fixture",
        }.get(case, "明天")
        result = await plugin.feishu_send_message(event, text)
        if case == "uncertain":
            assert result.isError and result.structuredContent == {
                "delivery": "unknown"
            }
        else:
            assert result.startswith("error:")
    event.resolve_processing_receipt(cancelled=case == "stopped")
    await asyncio.gather(*adapter._inbound_tasks)
    if case not in ("uncertain", "rejected"):
        assert not any(
            c.args[0] == "reply.decide" for c in adapter.worker.request.await_args_list
        )
    assert not await rules(reply_context.get_db(), source.rule_scope)
    (pending,) = await employee_inbox.inbox()
    assert pending["status"] == {"uncertain": "unknown", "rejected": "failed"}.get(
        case, "needs_you"
    )
    assert pending["version"] > 1
    assert instruction not in pending["content"]
    if case == "research":
        assert "继续核实" in pending["content"]


@pytest.mark.asyncio
async def test_question_offers_contextual_choices_then_replaces_the_old_draft(
    adapter, reply_context, employee_inbox
):
    from astrbot.builtin_stars.haulbot_attention.main import Main as InboxTools
    from astrbot.core.attention import ActionScope
    from astrbot.core.db.attention import ItemConflict
    from astrbot.dashboard.schemas import InboxDecisionRequest

    tools = InboxTools(reply_context)
    source = adapter.create_inbound_event(inbound(parent_id=""))
    assert await source.prepare_reply(reply_context)
    source.set_extra(
        "action_scope", ActionScope("owner", source.unified_msg_origin, "")
    )
    await tools.report_bot_item(
        source,
        "会议",
        "怎么安排会议？",
        "needs_you",
        suggestions=["先查日程", "再问参加人数"],
        recommendation="可能有时间冲突",
    )
    source.set_extra("final_reply", "上午九点")
    assert await source.finish_reply() == "pending_reply"
    (item,) = await employee_inbox.inbox()
    assert item["suggestions"] == ["先查日程", "再问参加人数"]
    assert (
        item["recommendation"] == "可能有时间冲突" and "怎么安排会议" in item["content"]
    )
    assert item["draft"] == "上午九点"
    answer = InboxDecisionRequest(
        action="answer", version=item["version"], answer=item["suggestions"][0]
    )
    results = await asyncio.gather(
        *(employee_inbox.decide(item["id"], answer) for _ in range(2)),
        return_exceptions=True,
    )
    assert sum(isinstance(outcome, ItemConflict) for outcome in results) == 1
    event = adapter._event_queue.get_nowait()
    assert adapter._event_queue.empty() and event.message_obj.message_str == "先查日程"
    await tools.report_bot_item(
        event,
        "时间冲突",
        "九点有冲突，改到几点？",
        "needs_you",
        suggestions=["十点", "十一点"],
    )
    event.resolve_processing_receipt()
    await asyncio.gather(*adapter._inbound_tasks)
    (updated,) = await employee_inbox.inbox()
    assert updated["id"] == item["id"] and updated["version"] > item["version"]
    assert not updated["draft"] and not updated["recommendation"]
    assert updated["suggestions"] == ["十点", "十一点"]
    assert "九点有冲突" in updated["content"]
    assert "怎么安排会议" not in updated["content"]
    assert updated["content"].splitlines()[0] == item["content"].splitlines()[0]
    with pytest.raises(ItemConflict):
        await employee_inbox.decide(
            item["id"], InboxDecisionRequest(action="send", version=updated["version"])
        )
    assert not any(
        c.args[0] in ("reply.decide", "send")
        for c in adapter.worker.request.await_args_list
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("caption", [None, "核对表格，只给我看结论。"])
async def test_inbox_attachments_are_local_input_not_permission(
    adapter, reply_context, employee_inbox, tmp_path, caption
):
    import wave

    from astrbot.dashboard.schemas import InboxDecisionRequest

    source = adapter.create_inbound_event(inbound())
    assert await source.prepare_reply(reply_context)
    source.set_extra("final_reply", "draft")
    await source.finish_reply()
    (item,) = await employee_inbox.inbox()
    refs = []
    for name, kind in (
        ("note.png", "image"),
        ("meeting.wav", "record"),
        ("clip.mp4", "video"),
        ("schedule.xlsx", "file"),
    ):
        path = tmp_path / name
        if kind == "record":
            with wave.open(str(path), "wb") as audio:
                audio.setparams((1, 2, 16000, 0, "NONE", ""))
                audio.writeframes(bytes(320))
        elif kind == "image":
            PillowImage.new("RGB", (2, 2)).save(path)
        else:
            path.write_bytes(b"test")
        attachment = await employee_inbox.chat.db.insert_attachment(
            str(path), kind, "application/octet-stream"
        )
        refs.append({"attachment_id": attachment.attachment_id, "filename": name})
    for action in ("send", "approve", "cancel", "archive", "reject"):
        with pytest.raises(ValueError):
            InboxDecisionRequest(action=action, version=1, attachments=refs)
    await employee_inbox.decide(
        item["id"],
        InboxDecisionRequest(
            action="answer", version=1, answer=caption, attachments=refs
        ),
    )
    turn = adapter._event_queue.get_nowait()
    assert turn.message_obj.message_str == (caption or "")
    assert [type(part) for part in turn.message_obj.message[-4:]] == [
        Image,
        Record,
        Video,
        File,
    ]
    assert turn.message_obj.message[-1].name == "schedule.xlsx"
    entry = reply_context.conversations.append_plugin_event.await_args.args[1]
    assert entry["message"][-1]["attachment_id"] == refs[-1]["attachment_id"]
    assert str(tmp_path) not in str(entry)
    plugin = Main(reply_context)
    plugin.connection = adapter.connection
    reply_context.llm_generate.return_value = model_result(
        send=caption is None, identifiers=0
    )
    assert (await plugin.feishu_send_message(turn, "不应发送")).startswith("error:")
    if caption is None:
        reply_context.llm_generate.assert_not_awaited()
    turn.set_extra("final_reply", "表格核对完成")
    turn.resolve_processing_receipt()
    await asyncio.gather(*adapter._inbound_tasks)
    (pending,) = await employee_inbox.inbox()
    assert pending["status"] == "needs_you" and not pending["draft"]
    assert "表格核对完成" in pending["content"]
    assert not any(
        c.args[0] in ("reply.decide", "send")
        for c in adapter.worker.request.await_args_list
    )


@pytest.mark.asyncio
async def test_owner_can_teach_a_rule_without_sending_a_reply(
    adapter, reply_context, employee_inbox
):
    from astrbot.builtin_stars.haulbot_feishu_employee.reply_policy import rules

    source, turn = await queue_owner_input(
        adapter, reply_context, employee_inbox, "以后这类询问要先问我，这次先不发。"
    )
    plugin = Main(reply_context)
    plugin.connection = adapter.connection
    reply_context.llm_generate.return_value = model_result(explicit=True)
    assert "rule_id" in await plugin.feishu_reply_rule(
        turn, "set", condition="此类询问", action="ask"
    )
    turn.resolve_processing_receipt()
    await asyncio.gather(*adapter._inbound_tasks)
    assert len(await rules(reply_context.get_db(), source.rule_scope)) == 1
    assert (await employee_inbox.inbox())[0]["status"] == "needs_you"
    assert not any(
        c.args[0] in ("reply.decide", "send")
        for c in adapter.worker.request.await_args_list
    )


@pytest.mark.asyncio
async def test_scheduled_group_check_uses_the_bound_inbox(
    database, adapter, reply_context, monkeypatch
):
    from astrbot.core.astr_agent_runtime.tools.cron_tools import FutureTaskTool
    from astrbot.core.attention import ActionDenied
    from astrbot.core.cron.manager import CronJobManager
    from astrbot.dashboard.services.cron_service import CronService, CronServiceError

    ctx = reply_context
    manager = ctx.cron_manager = CronJobManager(database)
    ctx.get_config = lambda **_: {"timezone": "Asia/Shanghai"}
    ctx.get_event_queue = lambda: adapter._event_queue
    service = CronService(SimpleNamespace(star_context=ctx, cron_manager=manager))
    source = "employee:FriendMessage:employee!owner!local"
    group = "employee:GroupMessage:tenant/self/oc_chat/"
    prompt = "请每两分钟检查 Group 群里有没有人 @我。"
    original = employee_chat(
        adapter, ctx, prompt, _bot_umo=source, _employee_chat=False
    )
    await ctx.attention.bind(original)
    context = SimpleNamespace(context=SimpleNamespace(context=ctx, event=original))
    request = {
        "action": "create",
        "name": "巡查",
        "note": "检查 Group 群里的 @我",
        "cron_expression": "*/2 * * * *",
    }
    tool = FutureTaskTool()
    await manager.start(ctx)
    manager.scheduler.pause()
    try:
        for invalid in (
            "{}",
            '{"kind":"mentions"}',
            '{"kind":"mentions","group":"not-assigned"}',
        ):
            ctx.llm_generate.return_value = SimpleNamespace(completion_text=invalid)
            rejection = await tool.call(context, **request)
            assert rejection.startswith("error:")
            if invalid != "{}":
                assert "CRON_UNIQUE_TARGET_REQUIRED" in rejection
        assert not await manager.list_jobs()
        ctx.llm_generate.return_value = SimpleNamespace(
            completion_text='{"kind":"mentions","group":"Group"}'
        )
        receipt = await tool.call(context, **request)
        (job,) = await manager.list_jobs()
        assert job.job_id in receipt and job.payload["_owner_instruction"] == prompt
        assert job.payload["_source_scope"]["umo"] == source
        assert job.payload["_action_scope"]["umo"] == job.payload["session"] == group
        assert job.job_id in await tool.call(context, action="list")
        (visible,) = await service.list_jobs(owner="owner")
        assert {"operation", "group"}.isdisjoint(visible["payload"])
        assert not any(key.startswith("_") for key in visible["payload"])
        with pytest.raises(CronServiceError):
            await service.update_job(job.job_id, {"session": source}, owner="owner")
        ctx.llm_generate.reset_mock()
        for result, reason in [
            ({"queued": 1}, "queued"),
            ({"queued": 0}, "checked"),
            ({"queued": 0, "reused": True}, "checked_recently"),
            ({"queued": 0, "catching_up": True}, "catching_up"),
            (WorkerError("failed", code="MISSING_SCOPE"), "authorization"),
            (WorkerError("failed"), "read_failed"),
        ]:
            adapter.worker.request = AsyncMock(side_effect=[result])
            await asyncio.wait_for(manager.run_job_now(job.job_id), 2)
            adapter.worker.request.assert_awaited_once_with(
                "group.reconcile",
                {
                    "bot_id": "employee",
                    "chat_id": "oc_chat",
                    "thread_id": "",
                    "tenant_key": "tenant",
                    "self_id": "self",
                },
            )
            latest = (await service.list_runs(owner="owner"))[0]
            assert latest["reason"] == reason
            assert latest["status"] == (
                "completed" if isinstance(result, dict) else "failed"
            )
            assert latest["session"] == group and not latest["message_id"]
        adapter.worker.request.reset_mock()
        with monkeypatch.context() as patch:
            patch.setattr(
                ctx.attention, "authorize", AsyncMock(side_effect=ActionDenied("denied"))
            )
            await manager.run_job_now(job.job_id)
            assert (await service.list_runs(owner="owner"))[0]["reason"] == "permission"
            adapter.worker.request.assert_not_awaited()
        adapter.route["group_chat_ids"] = []
        await manager.run_job_now(job.job_id)
        assert (await service.list_runs(owner="owner"))[0]["reason"] == "target"
        adapter.route["group_chat_ids"] = ["oc_chat"]
        adapter.connection.cli_identity.return_value = {
            "tenant_key": "other-tenant",
            "open_id": "self",
        }
        await manager.run_job_now(job.job_id)
        assert (await service.list_runs(owner="owner"))[0]["reason"] == "target"
        adapter.connection.cli_identity.return_value = adapter.employee_status[
            "account"
        ]
        adapter.connection.adapters.clear()
        await manager.run_job_now(job.job_id)
        assert (await service.list_runs(owner="owner"))[0]["reason"] == "target"
        ctx.get_platform_inst = lambda _: SimpleNamespace(
            meta=lambda: type(adapter.meta())("other", "Different platform", "employee")
        )
        await asyncio.wait_for(manager.run_job_now(job.job_id), 2)
        assert (await service.list_runs(owner="owner"))[0]["reason"] == "target"
        ctx.attention.login = None
        await manager.run_job_now(job.job_id)
        assert (await service.list_runs(owner="owner"))[0]["reason"] == "account"
        adapter.worker.request.assert_not_awaited()
        ctx.llm_generate.assert_not_awaited()
        assert ctx.get_event_queue().empty()
        assert not await ctx.attention.store.reminders("owner", ctx.attention.today())
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_scheduled_run_checks_employee_binding_independently_after_restart(
    adapter,
):
    connection = adapter.connection
    connection.ensure_started = AsyncMock()
    login = SimpleNamespace(current=lambda: True)
    first, following = SimpleNamespace(), SimpleNamespace()
    account = {"open_id": "self", "tenant_key": "tenant"}
    status = {
        "binding": {**account, "app_id": "app", "version": "first"},
        "account": account,
        "app_id": "app",
    }
    connection.worker.request.return_value = status
    await connection.cli_identity(login, scheduled_event=first)
    connection.worker = SimpleNamespace(request=AsyncMock(return_value=status))
    status["binding"]["version"] = "following"
    with pytest.raises(WorkerError) as denied:
        await connection.cli_identity(login, scheduled_event=first)
    assert denied.value.code == "ACCOUNT_CHANGED"
    result = await connection.cli_identity(login, scheduled_event=following)
    assert result["version"] == "following"
    assert not hasattr(login, "_employee_binding")


@pytest.mark.asyncio
@pytest.mark.parametrize("destination", ["local", "group"])
async def test_standard_form_binds_only_a_verified_destination(
    database, adapter, reply_context, destination
):
    from astrbot.core.cron.manager import CronJobManager
    from astrbot.dashboard.services.cron_service import CronService, CronServiceError

    ctx = reply_context
    manager = ctx.cron_manager = CronJobManager(database)
    ctx.get_config = lambda **_: {"timezone": "Asia/Shanghai"}
    ctx.get_event_queue = lambda: adapter._event_queue
    service = CronService(SimpleNamespace(star_context=ctx, cron_manager=manager))
    source = "employee:FriendMessage:employee!owner!local"
    group = "employee:GroupMessage:tenant/self/oc_chat/"
    local = destination == "local"
    request = {
        "session": source,
        "name": "Morning",
        "note": "整理我的工作计划" if local else "在 Group 群 @大家，到金铂天地吃早茶",
        "run_once": True,
        "run_at": "2099-12-28T09:45:00+08:00",
        "timezone": "Asia/Shanghai",
        "payload": {
            "_platform": {"data": {"check_inbox": True}},
            "_owner_instruction": "fake",
        },
    }
    ctx.llm_generate.return_value = SimpleNamespace(
        completion_text='{"kind":"local"}'
        if local
        else '{"kind":"task","group":"Group","delivery":"mention_all"}'
    )
    await manager.start(ctx)
    manager.scheduler.pause()
    try:
        with pytest.raises(CronServiceError):
            await service.create_job(request)
        with pytest.raises(CronServiceError):
            await service.create_job({**request, "note": ""}, owner="owner")
        assert not await manager.list_jobs()
        job = await service.create_job(request, owner="owner")
        assert job["payload"]["session"] == (source if local else group)
        assert not any(key.startswith("_") for key in job["payload"])
        sent = json.loads(ctx.llm_generate.await_args.kwargs["prompt"])
        assert (
            sent["owner"] == request["note"] and sent["schedule"]["from_form"] is True
        )
        task = asyncio.create_task(manager._run_job(job["job_id"]))
        event = await asyncio.wait_for(ctx.get_event_queue().get(), 2)
        execution = event.get_extra("cron_execution")
        assert execution.instruction == request["note"]
        plugin = Main(ctx)
        plugin.connection = adapter.connection
        adapter.connection.tool = AsyncMock(return_value={"items": []})
        if local:
            assert await plugin.feishu_read_messages(event) == SESSION_REQUIRED
            adapter.connection.cli_identity.assert_not_awaited()
            assert not event.get_extra("employee_chat")
        else:
            assert event.get_extra("employee_chat") == group
            assert execution.expected_delivery == "mention_all"
            denied = await plugin.feishu_read_messages(event, chat_id="oc_wrong")
            assert denied.startswith("error:")
            assert json.loads(await plugin.feishu_read_messages(event)) == {"items": []}
            adapter.connection.tool.assert_awaited_once()
            assert adapter.connection.tool.await_args.args[1]["chat_id"] == "oc_chat"
            assert await plugin.feishu_cli(event, ["--help"]) == SESSION_REQUIRED
        # A successful unrelated tool cannot stand in for a required group send.
        execution.tool_completed = True
        event.resolve_processing_receipt()
        await asyncio.wait_for(task, 2)
        (run,) = await service.list_runs(owner="owner")
        assert run["status"] == ("completed" if local else "failed")
        if not local:
            assert run["reason"] == "no_delivery"
        adapter.worker.request.assert_not_awaited()
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_unbound_employee_cron_requires_explicit_reconfirmation(
    database, adapter, reply_context
):
    from astrbot.core.attention import ActionScope
    from astrbot.core.cron.manager import CronJobManager, CronJobSchedulingError
    from astrbot.core.db.po import CronRun
    from astrbot.dashboard.services.cron_service import CronService, CronServiceError

    ctx = reply_context
    manager = ctx.cron_manager = CronJobManager(database)
    service = CronService(SimpleNamespace(star_context=ctx, cron_manager=manager))
    source = "employee:FriendMessage:employee!owner!local"
    target = "employee:GroupMessage:tenant/self/oc_chat/"
    ctx.get_config = lambda **_: {"timezone": "Asia/Shanghai"}
    ctx.llm_generate.return_value = SimpleNamespace(
        completion_text='{"kind":"mentions","group":"Group"}'
    )
    saved = await ctx.attention.snapshot(
        ActionScope("owner", source, "local", limit="auto")
    )
    job = await database.create_cron_job(
        name="群消息",
        job_type="active_agent",
        cron_expression="*/2 * * * *",
        payload={
            "session": source,
            "origin": "tool",
            "_action_scope": saved,
            "note": "旧内容",
        },
    )
    previous = CronRun(
        job_id=job.job_id,
        name=job.name,
        owner="owner",
        session=source,
        started_at=1,
        status="failed",
        reason="account",
    )
    await manager.history.begin(previous, consume=None)
    await manager.history.finish(previous)
    old_bound = []
    for session in (target, target.replace("oc_chat", "oc_removed")):
        old_bound.append(await database.create_cron_job(
            name="旧群巡查",
            job_type="active_agent",
            cron_expression="*/2 * * * *",
            payload={
                "session": session,
                "origin": "tool",
                "_action_scope": {**saved, "umo": session},
                "_owner_instruction": "每两分钟巡查当前群",
                "note": "查看群消息",
            },
        ))
    normal = await database.create_cron_job(
        name="普通任务",
        job_type="active_agent",
        cron_expression="0 9 * * *",
        payload={
            "session": "webchat:FriendMessage:webchat!owner!local",
            "note": "待办",
        },
    )
    plugin = Main(ctx)
    await plugin._pause_unverified_schedules(
        [{"type": "feishu_employee", "id": "employee"}]
    )
    await manager.start(ctx)
    manager.scheduler.pause()
    try:
        await manager.sync_from_db()
        paused = await database.get_cron_job(job.job_id)
        assert paused.status == "needs_confirmation" and not paused.enabled
        assert not paused.next_run_time and not manager.scheduler.get_job(job.job_id)
        for legacy in old_bound:
            assert (await database.get_cron_job(legacy.job_id)).status == "needs_confirmation"
            assert not manager.scheduler.get_job(legacy.job_id)
        assert manager.scheduler.get_job(normal.job_id)
        with pytest.raises(CronServiceError):
            await service.run_job_now(job.job_id, owner="owner")
        with pytest.raises(CronJobSchedulingError):
            await manager.update_job(job.job_id, enabled=True)
        await manager.run_job_now(job.job_id)
        adapter.worker.request.assert_not_awaited()
        change = {
            "session": source, "note": "每两分钟检查 Group 群里 @我的消息",
            "enabled": True, "run_once": False, "cron_expression": "*/2 * * * *",
        }
        for update in (
            {"note": change["note"]},
            {**change, "enabled": False},
            {k: v for k, v in change.items() if k != "cron_expression"},
            {k: v for k, v in change.items() if k != "enabled"},
            {"enabled": True},
            {"session": source},
            {**change, "note": "未明确群名"},
            {**change, "session": target.replace("employee:", "other:")},
            {**change, "session": target},
            {**change, "session": target.replace("oc_chat", "oc_unbound")},
            {**change, "run_once": True, "run_at": "2001-01-01T00:00:00Z"},
        ):
            with pytest.raises(CronServiceError):
                await service.update_job(job.job_id, update, owner="owner")
        with pytest.raises(CronServiceError):
            await service.update_job(job.job_id, change, owner="someone-else")
        assert (await database.get_cron_job(job.job_id)).status == "needs_confirmation"
        result = await service.update_job(job.job_id, change, owner="owner")
        assert (
            result["status"] == "scheduled"
            and result["enabled"]
            and not result["last_error"]
        )
        assert manager.scheduler.get_job(job.job_id)
        confirmed = await database.get_cron_job(job.job_id)
        assert confirmed.payload["_owner_instruction"] == change["note"]
        assert confirmed.payload["_source_scope"] == saved
        assert confirmed.payload["_action_scope"]["limit"] == "auto"
        assert confirmed.payload["_action_scope"]["umo"] == target
        await plugin._pause_unverified_schedules(
            [{"type": "feishu_employee", "id": "employee"}]
        )
        assert (await database.get_cron_job(job.job_id)).enabled
        adapter.worker.request.return_value = {"queued": 0}
        await manager.run_job_now(job.job_id)
        history = await service.list_runs(owner="owner")
        assert [run["reason"] for run in history] == ["checked", "account"]
        assert history[1]["id"] == previous.id
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    [
        "success",
        "implicit",
        "uncertain",
        "interrupted",
        "worker_denied",
        "wrong_chat",
        "wrong_login",
        "missing_mention",
        "unverified_mention",
        "refused",
    ],
)
async def test_scheduled_employee_delivery_tracks_only_bound_receipts(
    database,
    adapter,
    reply_context,
    scenario,
):
    """Exercise owner ChatUI -> one-shot wakeup -> employee channel without a network."""
    from astrbot.core.astr_agent_runtime.tools.cron_tools import FutureTaskTool
    from astrbot.core.cron.manager import CronJobManager
    from astrbot.core.platform.astr_message_event import is_local_chat_event
    from astrbot.core.provider.entities import ProviderRequest
    from astrbot.dashboard.services.cron_service import CronService

    ctx = reply_context
    manager = ctx.cron_manager = CronJobManager(database)
    ctx.get_event_queue = lambda: adapter._event_queue
    ctx.get_config = lambda **_: {"timezone": "Asia/Shanghai"}
    plugin = Main(ctx)
    plugin.connection = adapter.connection
    service = CronService(SimpleNamespace(star_context=ctx, cron_manager=manager))
    ctx.llm_generate.return_value = SimpleNamespace(completion_text='{"kind":"task"}')
    prompt = "等下九点四十五分的时候，在群里@大家，让大家记得吃早茶；地点是金铂天地"
    body = "大家记得吃早茶，地点是金铂天地。"
    original = employee_chat(adapter, ctx, prompt)
    await ctx.attention.bind(original)
    context = SimpleNamespace(context=SimpleNamespace(context=ctx, event=original))
    await manager.start(ctx)
    manager.scheduler.pause()
    try:
        receipt = await FutureTaskTool().call(
            context,
            action="create",
            name="群里提醒吃早茶",
            run_once=True,
            run_at="2099-12-28T09:45:00+08:00",
            note="在当前绑定的飞书群里 @所有人，提醒大家吃早茶。",
            expected_delivery=None if scenario == "implicit" else "mention_all",
        )
        (job,) = await manager.list_jobs()
        assert job.job_id in receipt and job.payload["_owner_instruction"] == prompt
        assert "_owner_instruction" not in service.serialize_job(job)["payload"]
        if scenario == "success":
            original.message_obj.message_str = original.message_str = (
                "只把时间改到九点五十分"
            )
            scheduled = manager.scheduler.get_job(job.job_id)
            ctx.llm_generate.return_value = model_result()
            for change in (
                {"run_once": False, "cron_expression": "* * * * *"},
                {"run_at": "2099-12-28T10:50:00+08:00"},
            ):
                rejected = await FutureTaskTool().call(
                    context, action="edit", job_id=job.job_id, **change
                )
                assert rejected.startswith("error:")
                sent = json.loads(ctx.llm_generate.await_args.kwargs["prompt"])
                assert sent["owner"] == prompt
                assert sent["schedule"]["change_request"] == original.message_str
                assert sent["schedule"]["previous"]["value"] == job.payload["run_at"]
                assert sent["schedule"]["value"] == next(
                    change[k] for k in ("cron_expression", "run_at") if k in change
                )
                assert manager.scheduler.get_job(job.job_id) is scheduled
                stored = await database.get_cron_job(job.job_id)
                assert stored.run_once and stored.payload == job.payload
            ctx.llm_generate.return_value = model_result(kind="task")
            updated = await FutureTaskTool().call(
                context,
                action="edit",
                job_id=job.job_id,
                note=job.payload["note"],
                run_at="2099-12-28T09:50:00+08:00",
            )
            assert updated.startswith("Updated future task")
            (edited,) = await manager.list_jobs()
            assert edited.payload["run_at"] == "2099-12-28T09:50:00+08:00"
            assert edited.payload["_owner_instruction"] == prompt
            assert edited.payload["expected_delivery"] == "mention_all"
            original.set_extra("_api_key_allow_admin_role", False)
            assert job.job_id not in await FutureTaskTool().call(context, action="list")
            assert (
                await FutureTaskTool().call(context, action="delete", job_id=job.job_id)
            ).startswith("error:")
        ctx.llm_generate.return_value = model_result(send=True, identifiers=0)
        task = asyncio.create_task(manager._run_job(job.job_id))
        event = await asyncio.wait_for(adapter._event_queue.get(), 2)
        assert event.unified_msg_origin == original.unified_msg_origin
        assert prompt in event.message_str
        assert not is_local_chat_event(event) and not event.get_extra("feishu_turn")
        req = ProviderRequest()
        await plugin.employee_reply_context(event, req)
        assert "feishu_send_message" in req.system_prompt
        assert "不要调用发送工具" not in req.system_prompt
        assert await plugin.feishu_cli(event, ["--help"]) == SESSION_REQUIRED
        if scenario in ("success", "implicit"):
            adapter.worker.request.return_value["mention_all"] = True
        elif scenario == "uncertain":
            adapter.worker.request.return_value = {"identity": "user"}
        elif scenario == "interrupted":
            adapter.worker.request.side_effect = asyncio.CancelledError
        elif scenario == "worker_denied":
            adapter.worker.request.side_effect = WorkerError(
                "Denied", code="CHAT_NOT_ALLOWED"
            )
        elif scenario == "wrong_login":
            ctx.attention.login._service._identity_generation += 1
        elif scenario == "refused":
            ctx.llm_generate.return_value = SimpleNamespace(
                completion_text='{"send":false}'
            )
        request = plugin.feishu_send_message(
            event,
            body,
            chat_id="oc_wrong" if scenario == "wrong_chat" else "",
            mention_all=scenario != "missing_mention",
        )
        if scenario == "interrupted":
            with pytest.raises(asyncio.CancelledError):
                await request
        else:
            outcome = await request
        if scenario in (
            "success",
            "implicit",
            "uncertain",
            "unverified_mention",
            "interrupted",
            "worker_denied",
        ):
            adapter.worker.request.assert_awaited_once()
            method, payload = adapter.worker.request.await_args.args
            assert method == "send" and payload["chat_id"] == "oc_chat"
            assert payload["text"] == '<at user_id="all">所有人</at> ' + body
            assert (
                json.loads(ctx.llm_generate.await_args.kwargs["prompt"])["owner"]
                == prompt
            )
            repeat = await plugin.feishu_send_message(event, body, mention_all=True)
            assert repeat.startswith("error:")
            adapter.worker.request.assert_awaited_once()
        else:
            assert outcome.startswith("error:")
            adapter.worker.request.assert_not_awaited()
        event.resolve_processing_receipt()
        await asyncio.wait_for(task, 2)
        (run,) = await service.list_runs(owner="owner")
        assert run["status"] == {
            "success": "completed",
            "implicit": "completed",
            "uncertain": "unknown",
            "interrupted": "unknown",
        }.get(scenario, "failed")
        if scenario in ("uncertain", "interrupted"):
            assert run["reason"] == "unconfirmed"
        if scenario == "worker_denied":
            assert run["reason"] == "delivery"
        confirmed = scenario in ("success", "implicit")
        if scenario == "unverified_mention":
            assert run["reason"] == "mention"
            assert "未确认" in event.get_extra("employee_receipt")
        assert run["message_id"] == ("sent" if confirmed or scenario == "unverified_mention" else "")
        assert run["mention_all"] is confirmed
        assert not await manager.list_jobs()
        assert not await ctx.attention.store.reminders("owner", ctx.attention.today())
        assert not await ctx.attention.store.inbox("owner")
    finally:
        await manager.shutdown()
