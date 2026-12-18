"""Capture, recall and tool contracts of HaulBot's remote memory integration."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp.types import CallToolResult, TextContent

from astrbot.core.agent.tool import ToolSet
from astrbot.core.memory.agent import (
    RECALL_TIMEOUT_SECONDS,
    TURN_OWNER_EXTRA,
    MemoryTool,
    apply_memory,
)
from astrbot.core.memory.capture import event_messages, redact, source_session_id
from astrbot.core.memory.identity import delivery_owner
from astrbot.core.memory.manager import MemoryManager
from astrbot.core.platform.astr_message_event import RETRIEVAL_QUERY_EXTRA

IDENTITY = {
    "userId": "1",
    "endpoint": "https://memory.test",
    "account": "a",
    "ovUserId": "tms-1",
    "apiKey": "k",
}


def manager(tmp_path, database=None):
    config = {}
    config_manager = SimpleNamespace(default_conf=config)
    result = MemoryManager(MagicMock(), config_manager, None, database or MagicMock())
    result._state = "ready"
    result._http = MagicMock()
    result._identity = dict(IDENTITY)
    return result


def event(kind, seq, payload, eid=None):
    return SimpleNamespace(
        type=kind,
        seq=seq,
        payload=payload,
        event_id=eid or str(seq),
        created_at=datetime.now(UTC),
    )


def test_capture_preserves_tools_and_omits_temporary_memory():
    rows = [
        event(
            "message.appended",
            1,
            {
                "turn_id": "turn",
                "message": {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "real user"},
                        {"type": "text", "text": "recalled secret", "_no_save": True},
                    ],
                },
            },
        ),
        event(
            "message.appended",
            2,
            {
                "turn_id": "turn",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tool-1",
                            "function": {
                                "name": "read",
                                "arguments": '{"path":"safe","token":"secret"}',
                            },
                        }
                    ],
                },
            },
        ),
        event(
            "message.appended",
            3,
            {
                "turn_id": "turn",
                "message": {
                    "role": "tool",
                    "tool_call_id": "tool-1",
                    "content": "result",
                },
            },
        ),
    ]
    messages = event_messages(rows, "turn", "cancelled")
    assert len(messages) == 2
    assert messages[0]["parts"] == [{"type": "text", "text": "real user"}]
    tool = messages[1]["parts"][0]
    assert tool["tool_input"] == {"path": "safe", "token": "[redacted]"}
    assert tool["tool_name"] == "read" and tool["tool_output"] == "result"
    assert messages[1]["interrupted"] is True


def test_secret_redaction_and_stable_source_session():
    assert redact("Authorization: Bearer abc123") == "Authorization: Bearer [redacted]"
    assert source_session_id("cid") == source_session_id("cid")
    assert source_session_id("cid") != source_session_id("other")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "identity,allowed",
    [(IDENTITY, True), (None, False)],
)
async def test_admitted_turn_records_consent_and_owning_account_before_start(
    tmp_path, database, identity, allowed
):
    memory = manager(tmp_path, database)
    memory.identity.saved = AsyncMock(return_value=identity)
    writer = SimpleNamespace(cid="cid", head_seq=7)
    permission = await memory.capture_permission(writer)
    assert permission == {
        "allowed": allowed,
        "owner": identity and delivery_owner(identity),
        "version": 2,
        "run_id": memory._run_id,
    }
    assert (await database.get_preference("haulbot_memory", "cid", "delivery")).value[
        "cursor"
    ] == 7


def memory_event(extras=None):
    values = dict(extras or {})
    return SimpleNamespace(get_extra=values.get, set_extra=values.__setitem__)


@pytest.mark.asyncio
@pytest.mark.parametrize("extension", [None, "", "Earlier line\nSpeaker: query"])
async def test_recall_query_uses_the_prompt_unless_the_event_extends_it(
    tmp_path, extension
):
    memory = manager(tmp_path)
    memory._client = SimpleNamespace(
        call_tool_with_reconnect=AsyncMock(
            return_value=CallToolResult(content=[TextContent(type="text", text="")])
        )
    )
    event = memory_event({RETRIEVAL_QUERY_EXTRA: extension})
    req = SimpleNamespace(prompt="query", extra_user_content_parts=[], func_tool=None)
    await apply_memory(event, req, SimpleNamespace(memory_manager=memory))
    call = memory._client.call_tool_with_reconnect.await_args
    assert call.args[1]["query"] == (extension or "query")
    assert call.args[2].total_seconds() == RECALL_TIMEOUT_SECONDS


@pytest.mark.asyncio
async def test_recalled_context_is_temporary_and_keeps_selected_tools(tmp_path):
    memory = manager(tmp_path)
    memory._client = SimpleNamespace(
        call_tool_with_reconnect=AsyncMock(
            return_value=CallToolResult(
                content=[TextContent(type="text", text="remembered fact")]
            )
        )
    )
    tools = ToolSet(tools=[MemoryTool(op) for op in ("search", "read", "remember")])
    req = SimpleNamespace(prompt="query", extra_user_content_parts=[], func_tool=tools)
    trigger = memory_event()
    await apply_memory(trigger, req, SimpleNamespace(memory_manager=memory))
    assert trigger.get_extra(TURN_OWNER_EXTRA) == memory.owner
    assert memory.tms_user_id == "1"
    assert req.extra_user_content_parts[0]._no_save
    assert "reference data" in req.extra_user_content_parts[0].text
    assert req.func_tool.names() == [
        "haulbot_memory_search",
        "haulbot_memory_read",
        "haulbot_memory_remember",
    ]
    assert memory._client.call_tool_with_reconnect.await_args.args[0] == "search"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state",
    ["no_identity", "unreachable"],
)
async def test_unready_memory_skips_recall_and_tool_calls(tmp_path, state):
    memory = manager(tmp_path)
    memory._state = state
    client = SimpleNamespace(call_tool_with_reconnect=AsyncMock())
    memory._client = client
    tools = ToolSet(tools=[MemoryTool(op) for op in ("search", "read", "remember")])
    req = SimpleNamespace(prompt="query", extra_user_content_parts=[], func_tool=tools)
    await apply_memory(memory_event(), req, SimpleNamespace(memory_manager=memory))
    assert not req.extra_user_content_parts and req.func_tool.empty()
    context = SimpleNamespace(
        context=SimpleNamespace(
            event=None, context=SimpleNamespace(memory_manager=memory)
        )
    )
    for operation, arguments in [
        ("search", {"query": "query"}),
        ("read", {"uri": "viking://user/tms-1/memories/item.md"}),
        ("remember", {"content": "A preference"}),
    ]:
        assert await MemoryTool(operation).call(context, **arguments) == (
            "Memory is not available for this conversation."
        )
    client.call_tool_with_reconnect.assert_not_awaited()


@pytest.mark.asyncio
async def test_recall_failure_keeps_the_request_usable(tmp_path):
    memory = manager(tmp_path)
    memory._client = SimpleNamespace(
        call_tool_with_reconnect=AsyncMock(side_effect=RuntimeError("Fixture failure"))
    )
    req = SimpleNamespace(prompt="query", extra_user_content_parts=[], func_tool=None)
    await apply_memory(memory_event(), req, SimpleNamespace(memory_manager=memory))
    assert req.prompt == "query" and req.extra_user_content_parts == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation,arguments",
    [
        ("search", {"query": "shipping preference"}),
        ("read", {"uri": "viking://user/tms-1/memories/preferences/item.md"}),
    ],
)
async def test_admitted_feishu_conversation_can_call_memory_tools(
    tmp_path, operation, arguments
):
    memory = manager(tmp_path)
    memory._client = SimpleNamespace(
        call_tool_with_reconnect=AsyncMock(
            return_value=CallToolResult(
                content=[TextContent(type="text", text='{"ok":true}')]
            )
        )
    )
    trigger = MagicMock()
    trigger.get_platform_name.return_value = "feishu_employee"
    trigger.get_sender_id.return_value = "authorized-peer"
    trigger.get_group_id.return_value = "authorized-group"
    trigger.message_obj.message_id = "source-message"
    trigger.unified_msg_origin = "feishu_employee:GroupMessage:authorized-group"
    # The turn started under the connection that is still current.
    trigger.get_extra.side_effect = lambda key, default=None: (
        memory.owner if key == TURN_OWNER_EXTRA else default
    )
    context = SimpleNamespace(
        context=SimpleNamespace(
            event=trigger, context=SimpleNamespace(memory_manager=memory)
        )
    )
    result = await MemoryTool(operation).call(context, **arguments)
    assert result != "Memory is not available for this conversation."
    call = memory._client.call_tool_with_reconnect.await_args
    # Reads and searches use the official MCP tools with their own arguments.
    assert (call.args[0], call.args[1]) == (
        operation,
        arguments
        if operation == "read"
        else {**arguments, "mode": "context", "max_tokens": 1800},
    )


@pytest.mark.asyncio
async def test_remember_retries_are_stable_and_conversations_do_not_collide(tmp_path):
    memory = manager(tmp_path)
    memory.ingest = AsyncMock(return_value={"status": "accepted", "task_id": "task"})
    trigger = SimpleNamespace(
        message_obj=SimpleNamespace(message_id="source-message"),
        unified_msg_origin="webchat:FriendMessage:owner",
    )
    context = SimpleNamespace(
        context=SimpleNamespace(
            event=trigger, context=SimpleNamespace(memory_manager=memory)
        )
    )
    tool = MemoryTool("remember")
    assert json.loads(await tool.call(context, content="A stable preference")) == {
        "status": "accepted",
        "task_id": "task",
    }
    await tool.call(context, content="A stable preference")
    assert memory.ingest.await_args_list[0] == memory.ingest.await_args_list[1]
    first_sid, first = memory.ingest.await_args.args
    trigger.unified_msg_origin = "feishu_employee:GroupMessage:" + "group" * 100
    await tool.call(context, content="A stable preference")
    second_sid, second = memory.ingest.await_args.args
    assert first_sid != second_sid
    assert first[0]["source_id"] != second[0]["source_id"]
    assert len(second[0]["source_id"]) <= 200


def test_rebase_preserves_current_input_without_exporting_historical_context():
    rows = [
        event(
            "turn.started",
            1,
            {
                "trigger": {
                    "haulbot_memory": {"allowed": True, "input": "current user input"}
                }
            },
            "turn",
        ),
        event(
            "context.rebased",
            2,
            {
                "turn_id": "turn",
                "messages": [
                    {
                        "id": "old",
                        "message": {
                            "role": "user",
                            "content": "disabled historical data",
                        },
                    }
                ],
            },
        ),
        event(
            "message.appended",
            3,
            {
                "turn_id": "turn",
                "message": {"role": "assistant", "content": "current response"},
            },
        ),
    ]
    messages = event_messages(rows, "turn", "completed")
    assert messages[0]["source_id"] == "turn"
    assert messages[0]["parts"][0]["text"] == "current user input"
    assert "disabled historical data" not in str(messages)


def test_tool_status_uses_observed_executor_result_not_message_text():
    rows = [
        event(
            "plugin.haulbot_memory.tool",
            1,
            {
                "turn_id": "turn",
                "call_id": "tool",
                "name": "read",
                "arguments": {"path": "actual"},
            },
        ),
        event(
            "plugin.haulbot_memory.tool",
            2,
            {"turn_id": "turn", "call_id": "tool", "status": "failed"},
        ),
        event(
            "message.appended",
            3,
            {
                "turn_id": "turn",
                "message": {
                    "role": "tool",
                    "tool_call_id": "tool",
                    "content": "result",
                },
            },
        ),
    ]
    part = event_messages(rows, "turn", "completed")[0]["parts"][0]
    assert part["tool_status"] == "failed"
    assert part["tool_input"] == {"path": "actual"}


@pytest.mark.asyncio
async def test_observed_tool_event_is_persisted_with_turn_identity(tmp_path):
    from astrbot.core.agent.events import ToolFinished
    from astrbot.core.agent.runtime import TurnStatus

    memory = manager(tmp_path)
    writer = SimpleNamespace(turn_id="turn", append=AsyncMock())
    await memory.record_tool(
        writer,
        ToolFinished(
            execution_id="execution", call_id="call", status=TurnStatus.CANCELLED
        ),
    )
    writer.append.assert_awaited_once_with(
        "plugin.haulbot_memory.tool",
        {"turn_id": "turn", "call_id": "call", "status": "cancelled"},
    )


TEAM_URI = (
    "viking://resources/team/warehouses/00000000-0000-4000-8000-000000000001/entry.md"
)
OTHER_URI = "viking://resources/kb/guide.md"
RECALLED = "\n".join(
    [
        '<memory uri="viking://user/tms-1/memories/a.md" type="entities"'
        ' score="0.90" detail="abstract">\nPersonal fact\n</memory>',
        f'<memory uri="{TEAM_URI}" type="resources" score="0.80" detail="uri" />',
        f'<memory uri="{OTHER_URI}" type="resources" score="0.70" detail="uri" />',
    ]
)
# What recall keeps: account-wide resources outside the team directory are dropped.
SCOPED = RECALLED.rsplit("\n", 1)[0]


def recall_client(body, *, read_error=None):
    async def call(name, arguments, timeout):
        if name == "search":
            return CallToolResult(content=[TextContent(type="text", text=RECALLED)])
        if read_error is not None:
            raise read_error
        return CallToolResult(content=[TextContent(type="text", text=body)])

    return SimpleNamespace(call_tool_with_reconnect=AsyncMock(side_effect=call))


@pytest.mark.asyncio
async def test_recall_reads_bodies_only_for_team_entries(tmp_path):
    memory = manager(tmp_path)
    memory._client = recall_client("# 示例仓库预约规则\n来源人数：2\n<memory uri=x>")
    req = SimpleNamespace(prompt="query", extra_user_content_parts=[], func_tool=None)
    await apply_memory(memory_event(), req, SimpleNamespace(memory_manager=memory))

    reads = [
        call.args[1]
        for call in memory._client.call_tool_with_reconnect.await_args_list
        if call.args[0] == "read"
    ]
    assert reads == [{"uri": TEAM_URI}]
    text = req.extra_user_content_parts[0].text
    assert (
        f'<memory uri="{TEAM_URI}" type="resources" score="0.80" detail="full">\n'
        "# 示例仓库预约规则\n来源人数：2\n<\\memory uri=x>\n</memory>"
    ) in text
    # Personal memories keep their original tier; other shared resources are dropped.
    assert OTHER_URI not in text
    assert "Personal fact" in text


@pytest.mark.asyncio
async def test_team_bodies_stay_within_the_recall_token_budget(tmp_path):
    memory = manager(tmp_path)
    memory._client = recall_client("规则" * 1200)
    req = SimpleNamespace(prompt="query", extra_user_content_parts=[], func_tool=None)
    await apply_memory(memory_event(), req, SimpleNamespace(memory_manager=memory))
    text = req.extra_user_content_parts[0].text
    assert (
        f'<memory uri="{TEAM_URI}" type="resources" score="0.80" detail="uri" />'
        in text
    )
    assert "规则" not in text


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [TimeoutError(), RuntimeError("Fixture failure")])
async def test_failed_team_body_reads_keep_the_original_recall(tmp_path, error):
    memory = manager(tmp_path)
    memory._client = recall_client("", read_error=error)
    req = SimpleNamespace(prompt="query", extra_user_content_parts=[], func_tool=None)
    await apply_memory(memory_event(), req, SimpleNamespace(memory_manager=memory))
    assert SCOPED in req.extra_user_content_parts[0].text


@pytest.mark.asyncio
async def test_slow_team_body_reads_respect_the_recall_deadline(tmp_path, monkeypatch):
    import asyncio

    from astrbot.core.memory import agent

    monkeypatch.setattr(agent, "RECALL_TIMEOUT_SECONDS", 0.05)
    memory = manager(tmp_path)

    async def call(name, arguments, timeout):
        if name == "search":
            return CallToolResult(content=[TextContent(type="text", text=RECALLED)])
        await asyncio.sleep(5)

    memory._client = SimpleNamespace(
        call_tool_with_reconnect=AsyncMock(side_effect=call)
    )
    req = SimpleNamespace(prompt="query", extra_user_content_parts=[], func_tool=None)
    started = asyncio.get_running_loop().time()
    await apply_memory(memory_event(), req, SimpleNamespace(memory_manager=memory))
    assert asyncio.get_running_loop().time() - started < 1
    assert SCOPED in req.extra_user_content_parts[0].text
    # A cancelled body read never trips the memory circuit breaker.
    assert memory._failures == 0


@pytest.mark.asyncio
async def test_memory_search_tool_also_reads_team_bodies(tmp_path):
    memory = manager(tmp_path)
    memory._client = recall_client("团队正文")
    context = SimpleNamespace(
        context=SimpleNamespace(
            event=None, context=SimpleNamespace(memory_manager=memory)
        )
    )
    result = await MemoryTool("search").call(context, query="仓库预约")
    assert "团队正文" in result.content[0].text


@pytest.mark.asyncio
async def test_recall_keeps_only_my_memory_my_resources_and_team_knowledge(tmp_path):
    kept = [
        '<memory uri="viking://user/tms-1/memories/a.md" type="entities"'
        ' score="0.90" detail="abstract">\nPersonal fact\n</memory>',
        '<memory uri="viking://user/tms-1/resources/doc.md" type="resources"'
        ' score="0.85" detail="abstract">\nMy document\n</memory>',
        '<memory uri="viking://user/tms-1/skills/x" type="skills"'
        ' score="0.82" detail="abstract">\nMy experience\n</memory>',
        f'<memory uri="{TEAM_URI}" type="resources" score="0.80" detail="uri" />',
    ]
    dropped = [
        '<memory uri="viking://resources/kb/guide.md" type="resources"'
        ' score="0.70" detail="abstract">\nShared guide\n</memory>',
        '<memory uri="viking://resources/teamwork/a.md" type="resources"'
        ' score="0.60" detail="abstract">\nLook-alike folder\n</memory>',
        '<memory uri="viking://resources" type="resources" score="0.50"'
        ' detail="overview">\nAccount overview\n</memory>',
        '<memory type="resources" score="0.40" detail="abstract">\nNo URI\n</memory>',
        '<memory uri="viking://agent/skills/x" type="skills" score="0.39"'
        ' detail="abstract">\nShared skill\n</memory>',
        '<memory uri="viking://user/tms-1/peers/x" type="entities" score="0.38"'
        ' detail="abstract">\nPeer note\n</memory>',
        '<memory uri="viking://user/tms-2/memories/x" type="entities" score="0.37"'
        ' detail="abstract">\nSomeone else\n</memory>',
    ]
    # Interleave so filtering must work fragment by fragment.
    text = "\n".join(
        fragment
        for pair in zip(dropped, kept + [""] * len(dropped), strict=False)
        for fragment in pair
        if fragment
    )

    async def call(name, arguments, timeout):
        if name == "search":
            return CallToolResult(content=[TextContent(type="text", text=text)])
        return CallToolResult(content=[TextContent(type="text", text="团队正文")])

    for run in ("recall", "tool"):
        memory = manager(tmp_path)
        memory._client = SimpleNamespace(
            call_tool_with_reconnect=AsyncMock(side_effect=call)
        )
        if run == "recall":
            req = SimpleNamespace(
                prompt="query", extra_user_content_parts=[], func_tool=None
            )
            await apply_memory(
                memory_event(), req, SimpleNamespace(memory_manager=memory)
            )
            recalled = req.extra_user_content_parts[0].text
        else:
            context = SimpleNamespace(
                context=SimpleNamespace(
                    event=None, context=SimpleNamespace(memory_manager=memory)
                )
            )
            result = await MemoryTool("search").call(context, query="q")
            recalled = result.content[0].text
        # My memory, my resources and my own experience stay as they were.
        for fragment in kept[:3]:
            assert fragment in recalled
        # The team entry is kept and still receives its body.
        assert (
            f'<memory uri="{TEAM_URI}" type="resources" score="0.80" detail="full">'
            in recalled
        )
        assert "团队正文" in recalled
        for marker in (
            "Shared guide",
            "Look-alike folder",
            "Account overview",
            "No URI",
            "Shared skill",
            "Peer note",
            "Someone else",
        ):
            assert marker not in recalled


@pytest.mark.asyncio
async def test_recall_without_team_hits_is_still_scoped(tmp_path):
    memory = manager(tmp_path)
    shared = (
        '<memory uri="viking://resources/kb/a.md" type="resources" score="0.9"'
        ' detail="abstract">\nShared\n</memory>'
    )
    memory._client = SimpleNamespace(
        call_tool_with_reconnect=AsyncMock(
            return_value=CallToolResult(content=[TextContent(type="text", text=shared)])
        )
    )
    req = SimpleNamespace(prompt="query", extra_user_content_parts=[], func_tool=None)
    await apply_memory(memory_event(), req, SimpleNamespace(memory_manager=memory))
    # Nothing left in scope, so nothing is injected.
    assert req.extra_user_content_parts == []


@pytest.mark.asyncio
async def test_memory_search_tool_reports_no_context_when_all_is_out_of_scope(
    tmp_path,
):
    memory = manager(tmp_path)
    shared = (
        '<memory uri="viking://agent/skills/x" type="skills" score="0.9"'
        ' detail="abstract">\nShared skill\n</memory>'
    )
    memory._client = SimpleNamespace(
        call_tool_with_reconnect=AsyncMock(
            return_value=CallToolResult(content=[TextContent(type="text", text=shared)])
        )
    )
    context = SimpleNamespace(
        context=SimpleNamespace(
            event=None, context=SimpleNamespace(memory_manager=memory)
        )
    )
    assert (
        await MemoryTool("search").call(context, query="q")
        == "No matching context found."
    )


@pytest.mark.asyncio
async def test_a_turn_started_by_another_account_cannot_use_the_new_memory(tmp_path):
    memory = manager(tmp_path)
    previous = memory.owner
    client = SimpleNamespace(
        call_tool_with_reconnect=AsyncMock(
            return_value=CallToolResult(content=[TextContent(type="text", text="x")])
        )
    )
    memory._client = client
    memory.ingest = AsyncMock()
    # The turn was admitted for the first employee; another one signs in and the
    # new connection becomes ready before the turn calls its memory tools.
    memory._identity = {**IDENTITY, "userId": "9", "ovUserId": "tms-9", "apiKey": "k9"}
    assert memory.owner != previous
    extras = {TURN_OWNER_EXTRA: previous, "turn": True}
    trigger = SimpleNamespace(
        get_extra=lambda key, default=None: extras.get(key, default),
        unified_msg_origin="webchat:FriendMessage:a",
        message_obj=SimpleNamespace(message_id="m"),
    )
    context = SimpleNamespace(
        context=SimpleNamespace(
            event=trigger, context=SimpleNamespace(memory_manager=memory)
        )
    )
    for operation, arguments in [
        ("search", {"query": "q"}),
        ("read", {"uri": "viking://user/tms-9/memories/a.md"}),
        ("remember", {"content": "A preference"}),
    ]:
        assert await MemoryTool(operation).call(context, **arguments) == (
            "Memory is not available for this conversation."
        )
    tools = ToolSet(tools=[MemoryTool(op) for op in ("search", "read", "remember")])
    req = SimpleNamespace(prompt="query", extra_user_content_parts=[], func_tool=tools)
    await apply_memory(trigger, req, SimpleNamespace(memory_manager=memory))
    assert req.extra_user_content_parts == [] and req.func_tool.empty()
    client.call_tool_with_reconnect.assert_not_awaited()
    memory.ingest.assert_not_awaited()

    # A turn admitted without any account is also refused once one signs in.
    extras[TURN_OWNER_EXTRA] = None
    assert await MemoryTool("search").call(context, query="q") == (
        "Memory is not available for this conversation."
    )
    # The current account's own turn still works.
    extras[TURN_OWNER_EXTRA] = memory.owner
    assert await MemoryTool("search").call(context, query="q") != (
        "Memory is not available for this conversation."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("admitted", [True, False])
async def test_native_admission_replaces_the_recalled_owner_or_denies_memory(
    tmp_path, monkeypatch, admitted
):
    from astrbot.core.agent.runtime import TurnResult
    from astrbot.core.astr_agent_runtime import session as session_module

    memory = manager(tmp_path)
    memory.capture_permission = AsyncMock(
        return_value={"allowed": True, "owner": memory.owner},
        side_effect=None if admitted else RuntimeError("Admission unavailable"),
    )
    memory.raw_tool = AsyncMock(
        return_value=CallToolResult(content=[TextContent(type="text", text="")])
    )
    memory.ingest = AsyncMock()
    trigger = memory_event({TURN_OWNER_EXTRA: "owner-before-admission"})
    trigger.is_stopped = lambda: False
    trigger.trace = MagicMock()
    runtime = SimpleNamespace(
        context=SimpleNamespace(memory_manager=memory), _active_main={}
    )
    session = session_module.NativeAgentSession(runtime, "cid", "umo")
    runner = MagicMock()
    runner.streaming = False
    runner.run_context.context._output_turn = None
    writer = SimpleNamespace(start_turn=AsyncMock())
    req = SimpleNamespace(
        prompt="query", system_prompt="", func_tool=None, extra_user_content_parts=[]
    )
    session._build_config = MagicMock(return_value=SimpleNamespace(max_steps=1))
    session._prepare_turn = AsyncMock(
        return_value=SimpleNamespace(
            agent_runner=runner,
            provider_request=req,
            provider=SimpleNamespace(
                provider_config={"id": "test-provider"}, get_model=lambda: "test-model"
            ),
            conversation_events=writer,
        )
    )
    session._finish_turn = AsyncMock()
    turn = SimpleNamespace(
        input=SimpleNamespace(event=trigger, permissions=None, send_to_user=True),
        emit=MagicMock(),
    )
    monkeypatch.setattr(
        session_module, "execute_native_loop", AsyncMock(return_value=TurnResult())
    )
    await session.execute_turn(turn)
    assert trigger.get_extra(TURN_OWNER_EXTRA) == (memory.owner if admitted else None)
    if admitted:
        assert trigger.get_extra("haulbot_memory_admitted") is True
        assert (
            writer.start_turn.await_args.args[0]["haulbot_memory"]["owner"]
            == memory.owner
        )
        return

    context = SimpleNamespace(
        context=SimpleNamespace(event=trigger, context=runtime.context)
    )
    for operation, arguments in [
        ("search", {"query": "q"}),
        ("read", {"uri": "viking://user/tms-1/memories/a.md"}),
        ("remember", {"content": "A preference"}),
    ]:
        assert await MemoryTool(operation).call(context, **arguments) == (
            "Memory is not available for this conversation."
        )
    req.func_tool = ToolSet(
        tools=[MemoryTool(op) for op in ("search", "read", "remember")]
    )
    await apply_memory(trigger, req, runtime.context)
    assert req.extra_user_content_parts == [] and req.func_tool.empty()
    memory.raw_tool.assert_not_awaited()
    memory.ingest.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("switch_during", ["search", "read"])
async def test_recall_drops_results_when_another_account_is_ready_before_injection(
    tmp_path, switch_during
):
    memory = manager(tmp_path)
    previous = memory.owner

    async def call(name, arguments, timeout):
        if name == switch_during:
            memory.invalidate()
            memory._identity = {**IDENTITY, "userId": "9", "ovUserId": "tms-9"}
            memory._stopping = False
            memory._state = "ready"
        text = RECALLED if name == "search" else "Team body"
        return CallToolResult(content=[TextContent(type="text", text=text)])

    memory._client = SimpleNamespace(
        call_tool_with_reconnect=AsyncMock(side_effect=call)
    )
    trigger = memory_event()
    tools = ToolSet(tools=[MemoryTool(op) for op in ("search", "read", "remember")])
    req = SimpleNamespace(prompt="query", extra_user_content_parts=[], func_tool=tools)
    await apply_memory(trigger, req, SimpleNamespace(memory_manager=memory))
    assert trigger.get_extra(TURN_OWNER_EXTRA) == previous
    assert memory.status()["state"] == "ready" and memory.owner != previous
    assert [
        call.args[0] for call in memory._client.call_tool_with_reconnect.await_args_list
    ] == ["search", "read"]
    assert req.extra_user_content_parts == [] and req.func_tool.empty()
