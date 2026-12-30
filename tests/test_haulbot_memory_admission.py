"""Existing transport and pipeline admission governs native memory activity."""

import asyncio
import copy
import json
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from mcp.types import CallToolResult, TextContent

from astrbot.builtin_stars.haulbot_feishu_employee.adapter import FeishuEmployeeAdapter
from astrbot.builtin_stars.haulbot_feishu_employee.connection import EmployeeConnection
from astrbot.builtin_stars.haulbot_feishu_employee.reply_policy import (
    rule_scope,
    save_rule,
)
from astrbot.core.agent_input import admit_agent_input, prepare_agent_input
from astrbot.core.astr_agent_runtime import AstrAgentRuntime
from astrbot.core.astr_agent_runtime import session as native_session
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.conversation_mgr import ConversationManager
from astrbot.core.memory.agent import MemoryTool
from astrbot.core.memory.manager import MemoryManager
from astrbot.core.message.components import Plain
from astrbot.core.pipeline.context import PipelineContext
from astrbot.core.pipeline.session_status_check.stage import SessionStatusCheckStage
from astrbot.core.pipeline.waking_check.stage import WakingCheckStage
from astrbot.core.pipeline.whitelist_check.stage import WhitelistCheckStage
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.provider.entities import LLMResponse
from astrbot.core.provider.func_tool_manager import FunctionToolManager
from astrbot.core.provider.provider import Provider
from astrbot.core.star.context import Context


@pytest_asyncio.fixture
async def admission_host(tmp_path, monkeypatch, database, request):
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["dashboard"]["username"] = "owner"
    config["provider_settings"]["streaming_response"] = False
    config["provider_settings"]["datetime_system_prompt"] = False
    config["agent"]["config"]["model"]["provider_id"] = "offline"
    tools = FunctionToolManager()
    tools.func_list = [
        MemoryTool(operation) for operation in ("search", "read", "remember")
    ]
    provider = MagicMock(spec=Provider)
    provider.provider_config = {"id": "offline", "modalities": ["text", "tool_use"]}
    provider.get_model.return_value = "offline"
    provider.meta.return_value = SimpleNamespace(type="fixture")

    async def generate(**kwargs):
        concise = "Prefer concise replies." in str(
            kwargs.get("extra_user_content_parts")
        )
        return LLMResponse(
            role="assistant", completion_text="Noted." if concise else "Offline reply"
        )

    provider.text_chat = AsyncMock(side_effect=generate)
    context = MagicMock(spec=Context)
    context.get_config.side_effect = lambda **_: config
    context.get_llm_tool_manager.return_value = tools
    context.get_using_provider_async = AsyncMock(return_value=provider)
    context.get_provider_by_id.return_value = provider
    context.get_current_chat_provider_id = AsyncMock(return_value="offline")
    context.provider_manager = SimpleNamespace(llm_tools=tools)
    context.conversation_manager = ConversationManager(database)
    context.conversations = context.conversation_manager
    context.attention = SimpleNamespace(current_login=lambda: SimpleNamespace(
        owner="owner", current=lambda: True,
    ))
    context.persona_manager = SimpleNamespace(
        resolve_selected_persona=AsyncMock(return_value=(None, None, False))
    )
    memory = MemoryManager(
        context,
        SimpleNamespace(default_conf=config, confs={"default": config}),
        context.provider_manager,
        database,
    )
    memory._state = "ready"
    memory._http = MagicMock()
    memory._identity = {
        "userId": "1",
        "endpoint": "https://memory.test",
        "account": "a",
        "ovUserId": "tms-1",
        "apiKey": "k",
    }
    # param False: the bootstrap issued no memory identity (memory.available=false).
    available = getattr(request, "param", True)
    if not available:
        memory._state = "no_identity"
    memory.identity.saved = AsyncMock(
        return_value=memory._identity if available else None
    )
    memory.add_messages = AsyncMock()
    memory.commit = AsyncMock(
        side_effect=lambda sid: {
            "status": "accepted",
            "task_id": "fixture-native-task",
            "archive_uri": f"viking://user/tms-1/sessions/{sid}/history/archive_001",
        }
    )
    memory.archive = AsyncMock(
        return_value={"archive_id": "archive_001", "status": "completed"}
    )

    async def mcp_response(name, arguments, timeout):
        assert name == "search"
        return CallToolResult(
            content=[TextContent(type="text", text="Prefer concise replies.")]
        )

    client = SimpleNamespace(
        call_tool_with_reconnect=AsyncMock(side_effect=mcp_response)
    )
    memory._client = client
    context.memory_manager = memory
    subagents = MagicMock()
    subagents.store.find_native_conversation.return_value = None
    runtime = AstrAgentRuntime(context, agent_configs=MagicMock(), subagents=subagents)
    monkeypatch.setattr(native_session.Metric, "upload", AsyncMock())
    pipeline_context = PipelineContext(
        config, SimpleNamespace(context=context), "default"
    )
    gates = [WakingCheckStage(), WhitelistCheckStage(), SessionStatusCheckStage()]
    for gate in gates:
        await gate.initialize(pipeline_context)
    monkeypatch.setattr(
        "astrbot.builtin_stars.haulbot_feishu_employee.connection.get_astrbot_plugin_data_path",
        lambda: str(tmp_path),
    )
    connection = EmployeeConnection()
    monkeypatch.setattr(FeishuEmployeeAdapter, "shared_account", connection)
    adapter = FeishuEmployeeAdapter(
        {
            "id": "employee",
            "reply_mode": "auto",
            "group_targets": [{"id": "oc_chat", "name": "Group"}],
            "private_targets": [{"id": "ou_peer", "name": "Peer"}],
        },
        {},
        asyncio.Queue(),
    )
    connection.employee_status = {
        "account": {"open_id": "self", "tenant_key": "tenant"}
    }

    connection.worker = SimpleNamespace(
        request=AsyncMock(return_value={"identity":"user","message_id":"om_verified"})
    )

    def event(kind="group", **changes):
        if kind == "webchat":
            message = AstrBotMessage()
            message.type = MessageType.FRIEND_MESSAGE
            message.self_id = "webchat"
            message.sender = MessageMember("owner", "Owner")
            message.message = [Plain("Remember the fixture preference")]
            message.message_str = "Remember the fixture preference"
            message.message_id = "web-message"
            return AstrMessageEvent(
                message.message_str,
                message,
                PlatformMetadata(id="webchat", name="webchat", description="Web"),
                "webchat!owner!fixture",
            )
        data = {
            "bot_id": "employee",
            "message_id": "incoming",
            "chat_id": "oc_chat" if kind == "group" else "oc_private",
            "chat_type": "group" if kind == "group" else "p2p",
            "peer_id": "ou_peer" if kind == "private" else "",
            "message_type": "text",
            "content": json.dumps({"text": "Fixture preference"}),
            "sender_id": "ou_peer",
            "self_id": "self",
            "tenant_key": "tenant",
            "mentions": [{"id": "self", "name": "Employee"}] if kind == "group" else [],
            **changes,
        }
        return adapter.create_inbound_event(data)

    async def dispatch(source, *, outcome="completed"):
        for gate in gates:
            await gate.process(source)
            if source.is_stopped():
                return None
        if source.get_extra("defer_reply"):
            assert await source.prepare_reply(context)
        input = await prepare_agent_input(context, source, streaming=False)
        if input is None:
            return None
        session = await runtime.open_session(source.unified_msg_origin, input=input)
        turn = await session.run_turn(
            input, admit=partial(admit_agent_input, context, input)
        )
        result = await asyncio.wait_for(turn.result(), 10)
        if source.get_extra("defer_reply"):
            # Only confirmed output should enter long-term memory.
            await memory._deliver(memory._identity)
            memory.add_messages.assert_not_awaited()
            source.set_extra("final_reply", result.text)
            assert await source.finish_reply() == outcome
        await memory._deliver(memory._identity)
        return result

    yield SimpleNamespace(
        event=event,
        dispatch=dispatch,
        memory=memory,
        provider=provider,
        context=context,
        config=config,
        gates=gates,
        database=database,
        client=client,
    )
    await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["group", "private", "webchat"])
async def test_authorized_native_turn_recalls_and_captures_memory(admission_host, kind):
    host = admission_host
    source = host.event(kind)
    result = await host.dispatch(source)
    assert result is not None and result.text == "Noted.", result
    calls = host.client.call_tool_with_reconnect.await_args_list
    assert [call.args[0] for call in calls] == ["search"]
    host.memory.commit.assert_awaited_once()
    messages = host.memory.add_messages.await_args.args[1]
    assert {message["role"] for message in messages} == {"user", "assistant"}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["group", "private"])
async def test_smart_draft_recalls_memory_without_sending_or_writing(
    admission_host, kind
):
    host = admission_host
    source = host.event(kind)
    source.adapter.route["reply_mode"] = "smart"
    store = host.context.attention.store = SimpleNamespace(
        db=host.database, create=AsyncMock()
    )
    await host.dispatch(source, outcome="pending_reply")

    host.client.call_tool_with_reconnect.assert_awaited_once()
    request = host.provider.text_chat.await_args.kwargs
    assert "Prefer concise replies." in str(request["extra_user_content_parts"])
    assert set(request["func_tool"].names()) == {"haulbot_memory_search"}
    assert store.create.await_args.args[0].delivery["draft"] == "Noted."
    host.memory.add_messages.assert_not_awaited()


@pytest.mark.asyncio
async def test_smart_rule_recalls_only_when_drafting_the_approved_reply(admission_host):
    host = admission_host
    source = host.event("group")
    source.adapter.route["reply_mode"] = "smart"
    host.context.attention.store = SimpleNamespace(db=host.database, create=AsyncMock())
    scope = rule_scope(
        "owner", "employee", source.adapter.employee_status["account"], "oc_chat"
    )
    key = await save_rule(host.database, scope, "Fixture preference", "auto")
    host.context.llm_generate = AsyncMock(
        return_value=LLMResponse(
            role="assistant",
            completion_text=json.dumps(
                {"matches": {key: "Fixture preference"}, "uncertain": False}
            ),
        )
    )
    await host.dispatch(source)
    assert "extra_user_content_parts" not in host.context.llm_generate.await_args.kwargs
    request = host.provider.text_chat.await_args.kwargs
    assert "Prefer concise replies." in str(request["extra_user_content_parts"])
    assert set(request["func_tool"].names()) == {"haulbot_memory_search"}
    host.context.attention.store.create.assert_not_awaited()
    host.memory.add_messages.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "changes"),
    [
        ("group", {"tenant_key": "another-tenant"}),
        ("group", {"self_id": "another-account"}),
        ("group", {"bot_id": "another-bot"}),
        ("group", {"mentions": []}),
        ("group", {"chat_id": "oc_outside"}),
        ("private", {"peer_id": "ou_outside"}),
    ],
)
async def test_transport_rejects_untrusted_sources_before_memory(
    admission_host, kind, changes
):
    host = admission_host
    with pytest.raises(ValueError):
        host.event(kind, **changes)
    host.provider.text_chat.assert_not_awaited()
    host.client.call_tool_with_reconnect.assert_not_awaited()
    host.memory.add_messages.assert_not_awaited()
    assert await host.database.get_preferences(scope="haulbot_memory") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rejection", ["whitelist", "blacklist", "provider_disabled"]
)
async def test_existing_pipeline_rejections_never_reach_memory(
    admission_host, rejection
):
    host = admission_host
    source = host.event()
    if rejection == "whitelist":
        host.gates[1].whitelist = {"another:GroupMessage:session"}
    elif rejection == "blacklist":
        host.config["platform_settings"]["id_blacklist"] = [source.unified_msg_origin]
    elif rejection == "provider_disabled":
        host.config["provider_settings"]["enable"] = False
    assert await host.dispatch(source) is None
    host.provider.text_chat.assert_not_awaited()
    host.client.call_tool_with_reconnect.assert_not_awaited()
    host.memory.add_messages.assert_not_awaited()
    assert await host.database.get_preferences(scope="haulbot_memory") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("selection", [[], ["haulbot_memory_search"]])
async def test_persona_tool_selection_remains_effective_while_automatic_memory_runs(
    admission_host, selection
):
    host = admission_host
    host.context.persona_manager.resolve_selected_persona.return_value = (
        "fixture",
        {"prompt": "", "tools": selection, "skills": []},
        False,
    )
    result = await host.dispatch(host.event())
    assert result is not None and result.text == "Noted."
    available = host.provider.text_chat.await_args.kwargs.get("func_tool")
    names = set(available.names()) if available else set()
    assert names & {
        "haulbot_memory_search",
        "haulbot_memory_read",
        "haulbot_memory_remember",
    } == set(selection)
    assert [
        call.args[0] for call in host.client.call_tool_with_reconnect.await_args_list
    ] == ["search"]
    host.memory.add_messages.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("admission_host", [False], indirect=True)
async def test_memory_off_in_bootstrap_keeps_normal_chat_without_recall_or_capture(
    admission_host,
):
    host = admission_host
    source = host.event()
    result = await host.dispatch(source)
    assert result is not None and result.text == "Offline reply"
    host.provider.text_chat.assert_awaited_once()
    host.client.call_tool_with_reconnect.assert_not_awaited()
    host.memory.add_messages.assert_not_awaited()
    records = await host.database.get_preferences(
        scope="haulbot_memory", key="delivery"
    )
    # Admission rejects memory before creating a delivery cursor.
    assert records == []
    assert source.get_extra("haulbot_memory_permission")["allowed"] is False
    cid = await host.context.conversation_manager.get_curr_conversation_id(
        source.unified_msg_origin
    )
    assert cid is not None
    events = await host.database.conversation_store.events(cid)
    start = next(event for event in events if event.type == "turn.started")
    assert start.payload["trigger"]["haulbot_memory"]["allowed"] is False
