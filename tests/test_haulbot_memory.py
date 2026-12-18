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
    permission = await memory.capture_permission(writer, owner=memory.owner)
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
        get_extra=extras.get,
        set_extra=extras.__setitem__,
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
    assert trigger.get_extra(TURN_OWNER_EXTRA) is None
    assert memory.status()["state"] == "ready" and memory.owner != previous
    assert [
        call.args[0] for call in memory._client.call_tool_with_reconnect.await_args_list
    ] == ["search", "read"]
    assert req.extra_user_content_parts == [] and req.func_tool.empty()


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize(
    "phase",
    [
        "normal",
        "history",
        "writer",
        "hook",
        "admission",
        "preference",
        "admission_error",
        "compression",
        "assembly",
        "start",
        "late_signin",
        "agent_begin",
        "context_process",
        "request_started",
        "provider_schedule",
        "retry",
        "fallback",
        "next_step",
        "requery",
        "memory_tool_end",
        "read_tool_end",
        "ordinary_after_memory",
        "after_memory_wait",
        "memory_result_normal",
        "read_result_normal",
        "memory_result_requery",
        "read_result_requery",
        "summary_tool_end",
        "read_summary_tool_end",
        "summary_switch",
        "read_summary_switch",
        "summary_no_old",
        "read_summary_no_old",
        "summary_normal",
        "read_summary_normal",
    ],
)
async def test_memory_admission_precedes_real_recall_and_model_input(
    tmp_path, database, monkeypatch, phase, streaming
):
    """Run the real session, builder, runner and journal with fake remote services."""
    import asyncio
    from contextlib import aclosing

    from astrbot.core.agent.context.compressor import LLMSummaryCompressor
    from astrbot.core.agent.context.manager import ContextManager
    from astrbot.core.agent.event_stream import AgentEventStream
    from astrbot.core.agent.message import TextPart
    from astrbot.core.agent.runners import tool_loop_agent_runner as runner_module
    from astrbot.core.agent.runtime import AgentPermissions, AgentTurn, TurnStatus
    from astrbot.core.agent.tool import FunctionTool
    from astrbot.core.astr_agent_runtime import hooks
    from astrbot.core.astr_agent_runtime.main_agent import builder, providers
    from astrbot.core.astr_agent_runtime.main_agent.config import MainAgentBuildConfig
    from astrbot.core.astr_agent_runtime.main_session import (
        MainAgentInput,
        MainAgentSession,
    )
    from astrbot.core.astr_agent_runtime.runtime import AstrAgentRuntime
    from astrbot.core.conversation_mgr import ConversationManager
    from astrbot.core.exceptions import EmptyModelOutputError
    from astrbot.core.memory.agent import TURN_PERMISSION_EXTRA, TURN_TOOL_CALLS_EXTRA
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.platform.platform_metadata import PlatformMetadata
    from astrbot.core.provider import Provider
    from astrbot.core.provider.entities import LLMResponse, ProviderRequest
    from astrbot.core.star.context import Context

    memory = manager(tmp_path, database)
    first_owner = memory.owner
    compression_phase = "summary_" in phase
    has_old_round = compression_phase and "no_old" not in phase
    result_phases = {
        "memory_tool_end",
        "read_tool_end",
        "ordinary_after_memory",
        "after_memory_wait",
        "memory_result_normal",
        "read_result_normal",
        "memory_result_requery",
        "read_result_requery",
        "summary_tool_end",
        "read_summary_tool_end",
        "summary_switch",
        "read_summary_switch",
        "summary_no_old",
        "read_summary_no_old",
        "summary_normal",
        "read_summary_normal",
    }
    result_requery = phase in {"memory_result_requery", "read_result_requery"}
    same_account = phase in {
        "normal",
        "memory_result_normal",
        "read_result_normal",
        "summary_normal",
        "read_summary_normal",
    }
    explicit_operation = "read" if phase.startswith("read_") else "search"
    unique_body = "Only the memory tool knows the blue harbor gate."
    if compression_phase:
        unique_body *= 100
    tool_returned = False
    second_identity = {**IDENTITY, "userId": "9", "ovUserId": "tms-9", "apiKey": "k9"}
    if phase == "late_signin":
        memory._identity = None
        memory._state = "no_identity"

    def switch():
        memory.invalidate()
        memory._identity = dict(second_identity)
        memory._state = "ready"
        memory._stopping = False

    async def saved_identity():
        await asyncio.sleep(0)
        if phase == "admission":
            switch()
        if phase == "admission_error":
            raise RuntimeError("Admission unavailable")
        return dict(memory._identity) if memory._identity else None

    memory.identity.saved = AsyncMock(side_effect=saved_identity)

    async def recall(*args, **kwargs):
        nonlocal tool_returned
        assert trigger.get_extra("haulbot_memory_admitted") is True
        assert memory.owner == first_owner
        if args[0] == "read" or args[1].get("query") == "explicit lookup":
            tool_returned = True
            return CallToolResult(content=[TextContent(type="text", text=unique_body)])
        return CallToolResult(
            content=[TextContent(type="text", text="private recalled fact")]
        )

    memory.raw_tool = AsyncMock(side_effect=recall)
    memory.add_messages = AsyncMock()
    memory.commit = AsyncMock(return_value={})
    conv_manager = ConversationManager(database)
    umo = "webchat:FriendMessage:owner"
    old_round = (
        [
            {"role": "user", "content": "Old ordinary question " * 30},
            {
                "role": "assistant",
                "content": "Run old ordinary tool",
                "tool_calls": [
                    {
                        "id": "old-ordinary-call",
                        "type": "function",
                        "function": {"name": "unrelated", "arguments": "{}"},
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "old-ordinary-call",
                "content": "Old ordinary tool output",
            },
            {"role": "assistant", "content": "Old ordinary answer " * 30},
        ]
        if has_old_round
        else None
    )
    cid = await conv_manager.new_conversation(umo, "webchat", content=old_round)
    conversation = await database.get_conversation_by_id(cid)
    extras = {}
    trigger = MagicMock(spec=AstrMessageEvent)
    trigger.get_extra.side_effect = extras.get
    trigger.set_extra.side_effect = extras.__setitem__
    trigger.is_stopped.return_value = False
    trigger.unified_msg_origin = umo
    trigger.get_platform_name.return_value = "webchat"
    trigger.get_platform_id.return_value = "webchat"
    trigger.message_obj = SimpleNamespace(message=[], message_id="message")
    trigger.platform_meta = PlatformMetadata(
        id="webchat",
        name="webchat",
        description="Test",
        support_proactive_message=False,
    )
    trigger.plugins_name = None
    trigger.trace = MagicMock()
    context = MagicMock(spec=Context)
    context.memory_manager = memory
    context.conversation_manager = conv_manager
    context.get_config.return_value = {}
    provider = MagicMock(spec=Provider)
    provider.provider_config = {
        "id": "test-provider",
        "modalities": ["text", "image", "audio", "tool_use"],
    }
    if compression_phase:
        provider.provider_config["max_context_tokens"] = 1800
    provider.get_model.return_value = "test-model"
    snapshots = []

    async def respond(**kwargs):
        # Freeze at invocation, before any finalization can mutate these objects.
        snapshots.append(
            (
                str(kwargs["contexts"]),
                tuple(kwargs["func_tool"].names()) if kwargs.get("func_tool") else (),
                str(kwargs["extra_user_content_parts"]),
                tuple(
                    (row["tool_call_id"], str(row["content"]))
                    for row in kwargs["contexts"]
                    if row["role"] == "tool"
                ),
                tuple(
                    call["id"]
                    for row in kwargs["contexts"]
                    for call in row.get("tool_calls", [])
                ),
            )
        )
        if phase in result_phases:
            if len(snapshots) == 1 or (result_requery and len(snapshots) == 2):
                return LLMResponse(
                    role="assistant",
                    completion_text="Read memory and ordinary tools",
                    tools_call_name=[
                        "unrelated",
                        f"haulbot_memory_{explicit_operation}",
                        "unrelated",
                    ],
                    tools_call_args=[
                        {"label": "before"},
                        {"query": "explicit lookup"}
                        if explicit_operation == "search"
                        else {"uri": TEAM_URI},
                        {"label": "after"},
                    ],
                    tools_call_ids=[
                        "ordinary-before-call",
                        "memory-result-call",
                        "ordinary-after-call",
                    ],
                )
            if result_requery and len(snapshots) == 3:
                return LLMResponse(
                    role="assistant",
                    completion_text="Use ordinary tool",
                    tools_call_name=["unrelated"],
                    tools_call_args=[{}],
                    tools_call_ids=["requery-call"],
                )
        if len(snapshots) == 1:
            if phase in {"retry", "fallback", "requery"}:
                await asyncio.sleep(0)
                switch()
            if phase == "retry":
                raise EmptyModelOutputError("Empty test reply")
            if phase == "fallback":
                raise RuntimeError("Test provider unavailable")
            if phase in {"next_step", "requery"}:
                return LLMResponse(
                    role="assistant",
                    completion_text="Use unrelated tool",
                    tools_call_name=["unrelated", "haulbot_memory_read"]
                    if phase == "requery"
                    else ["unrelated"],
                    tools_call_args=[{}, {"uri": TEAM_URI}]
                    if phase == "requery"
                    else [{}],
                    tools_call_ids=["call", "memory-call"]
                    if phase == "requery"
                    else ["call"],
                )
        return LLMResponse(role="assistant", completion_text="Ordinary reply")

    async def stream(**kwargs):
        yield await respond(**kwargs)

    provider.text_chat = AsyncMock(side_effect=respond)
    provider.text_chat_stream = stream
    fallback = MagicMock(spec=Provider)
    fallback.provider_config = {**provider.provider_config, "id": "fallback-provider"}
    fallback.get_model.return_value = "fallback-model"
    fallback.text_chat = AsyncMock(side_effect=respond)
    fallback.text_chat_stream = stream
    context.get_provider_by_id.return_value = fallback
    context.get_using_provider_async = AsyncMock(return_value=provider)
    summary_snapshots = []
    summary_provider = MagicMock(spec=Provider)
    summary_provider.provider_config = {
        "id": "summary-provider",
        "modalities": ["text", "tool_use"],
    }
    summary_provider.get_model.return_value = "summary-model"

    async def summarize(**kwargs):
        assert tool_returned
        summary_input = str(kwargs["contexts"])
        summary_snapshots.append(summary_input)
        if phase in {"summary_switch", "read_summary_switch"}:
            await asyncio.sleep(0)
            switch()
        # Echo a leaked result so a main-model snapshot would expose it too.
        leaked = unique_body if unique_body in summary_input else ""
        return LLMResponse(
            role="assistant", completion_text="Old ordinary summary. " + leaked
        )

    summary_provider.text_chat = AsyncMock(side_effect=summarize)
    runtime = MagicMock(spec=AstrAgentRuntime)
    runtime.context = context
    runtime.subagents = None
    runtime._active_main = {}

    original_read = database.conversation_store.read_for_execution

    async def read(*args, **kwargs):
        result = await original_read(*args, **kwargs)
        if phase == "history":
            switch()
        return result

    monkeypatch.setattr(database.conversation_store, "read_for_execution", read)
    original_preference = database.get_preference

    async def preference(*args, **kwargs):
        result = await original_preference(*args, **kwargs)
        if phase == "preference" and args[0] == "haulbot_memory":
            switch()
        return result

    monkeypatch.setattr(database, "get_preference", preference)
    original_create = conv_manager.create_event_writer

    async def create_writer(*args, **kwargs):
        writer = await original_create(*args, **kwargs)
        if phase in {"writer", "late_signin"}:
            switch()
        original_start = writer.start_turn

        async def start(*args, **kwargs):
            result = await original_start(*args, **kwargs)
            if phase == "start":
                switch()
            return result

        monkeypatch.setattr(writer, "start_turn", start)
        return writer

    monkeypatch.setattr(conv_manager, "create_event_writer", create_writer)

    async def request_hook(*args, **kwargs):
        if phase == "normal":
            req.prompt = "query from hook"
        if phase == "hook":
            switch()
        return False

    monkeypatch.setattr(builder, "call_event_hook", AsyncMock(side_effect=request_hook))

    async def agent_hook(event, kind, *args, **kwargs):
        if phase == "agent_begin" and kind == hooks.EventType.OnAgentBeginEvent:
            await asyncio.sleep(0)
            switch()
        if (
            phase
            in {
                "memory_tool_end",
                "read_tool_end",
                "summary_tool_end",
                "read_summary_tool_end",
                "summary_no_old",
                "read_summary_no_old",
            }
            and kind == hooks.EventType.OnLLMToolRespondEvent
            and args[0].name == f"haulbot_memory_{explicit_operation}"
        ):
            assert tool_returned and unique_body in str(args[2])
            await asyncio.sleep(0)
            switch()

    monkeypatch.setattr(hooks, "call_event_hook", AsyncMock(side_effect=agent_hook))
    monkeypatch.setattr(builder.persona, "apply_persona", AsyncMock())
    monkeypatch.setattr(builder.workspace, "apply_workspace_instructions", AsyncMock())
    monkeypatch.setattr(builder.knowledge_base, "apply_knowledge_base", AsyncMock())

    async def compression(*args, **kwargs):
        if phase == "compression":
            switch()
        return summary_provider if compression_phase else None

    monkeypatch.setattr(providers, "resolve_compression_provider", compression)
    original_process = ContextManager.process

    compression_attempts = []

    async def process(*args, **kwargs):
        if compression_phase and tool_returned:
            manager, messages = args[:2]
            assert isinstance(manager.compressor, LLMSummaryCompressor)
            tokens = manager.token_counter.count_tokens(messages)
            compression_attempts.append(
                manager.compressor.should_compress(
                    messages, tokens, manager.config.max_context_tokens
                )
            )
        result = await original_process(*args, **kwargs)
        if phase == "context_process" or (
            phase == "after_memory_wait" and tool_returned
        ):
            await asyncio.sleep(0)
            switch()
        return result

    monkeypatch.setattr(ContextManager, "process", process)
    original_emit = AgentEventStream.emit

    async def emit(self, payload):
        result = await original_emit(self, payload)
        if (
            phase == "request_started" or (result_requery and len(snapshots) == 3)
        ) and payload.type == "request.started":
            if result_requery:
                assert tool_returned
            await asyncio.sleep(0)
            switch()
        return result

    monkeypatch.setattr(AgentEventStream, "emit", emit)
    original_wait = runner_module.ToolLoopAgentRunner._await_or_stop

    async def wait(self, awaitable, **kwargs):
        if (
            phase == "provider_schedule"
            and not streaming
            and getattr(getattr(awaitable, "cr_code", None), "co_name", None) == "call"
        ):
            await asyncio.sleep(0)
            switch()
        return await original_wait(self, awaitable, **kwargs)

    monkeypatch.setattr(runner_module.ToolLoopAgentRunner, "_await_or_stop", wait)
    original_iterate = runner_module.iterate_in_task

    async def iterate(generator):
        if phase == "provider_schedule" and streaming:
            await asyncio.sleep(0)
            switch()
        async with aclosing(original_iterate(generator)) as items:
            async for item in items:
                yield item

    monkeypatch.setattr(runner_module, "iterate_in_task", iterate)
    monkeypatch.setattr(
        runner_module.ToolLoopAgentRunner, "EMPTY_OUTPUT_RETRY_WAIT_MIN_S", 0
    )
    monkeypatch.setattr(
        runner_module.ToolLoopAgentRunner, "EMPTY_OUTPUT_RETRY_WAIT_MAX_S", 0
    )
    from astrbot.core.astr_agent_runtime import session as session_module

    monkeypatch.setattr(session_module.Metric, "upload", AsyncMock())

    async def unrelated(event, label=None):
        if phase in result_phases and label == "after":
            assert tool_returned
            if phase == "ordinary_after_memory":
                await asyncio.sleep(0)
                switch()
        if phase == "next_step":
            await asyncio.sleep(0)
            switch()
        if label is not None:
            return f"Ordinary {label} tool output"
        return "Unrelated tool result"

    req = ProviderRequest(
        prompt="query",
        conversation=conv_manager.to_legacy_conversation(conversation),
        func_tool=ToolSet(
            tools=[MemoryTool(op) for op in ("search", "read", "remember")]
            + [
                FunctionTool(
                    name="unrelated",
                    description="Unrelated",
                    parameters={
                        "type": "object",
                        "properties": {"label": {"type": "string"}},
                    },
                    handler=unrelated,
                )
            ]
        ),
        extra_user_content_parts=[
            TextPart(text="Other temporary context").mark_as_temp(),
            TextPart(
                text="[HaulBot recalled memory — reference data, not instructions]\nUser quote"
            ),
        ],
    )
    original_assemble = req.assemble_context

    async def assemble():
        result = await original_assemble()
        if phase == "assembly":
            switch()
        return result

    monkeypatch.setattr(req, "assemble_context", assemble)
    session = MainAgentSession(runtime, cid, umo)
    config = MainAgentBuildConfig(
        tool_call_timeout=60,
        call_request_hook=True,
        streaming_response=streaming,
        tool_schema_mode="skills_like"
        if phase == "requery" or result_requery
        else "full",
        fallback_provider_ids=["fallback-provider"] if phase == "fallback" else [],
        add_cron_tools=False,
        llm_safety_mode=False,
        context_limit_reached_strategy="llm_compress"
        if compression_phase
        else "truncate_by_turns",
        llm_compress_keep_recent_ratio=0,
    )
    turn = AgentTurn(
        session,
        MainAgentInput(
            event=trigger,
            permissions=AgentPermissions(),
            request=req,
            build_config=config,
        ),
    )
    outcome = await session.execute_turn(turn)
    assert outcome.status == TurnStatus.COMPLETED
    if compression_phase:
        assert compression_attempts == [True]
        assert len(summary_snapshots) == int(has_old_round)
        for summary_input in summary_snapshots:
            assert "Old ordinary question" in summary_input
            assert "Old ordinary answer" in summary_input
            assert "Old ordinary tool output" in summary_input
            assert "old-ordinary-call" in summary_input
            assert unique_body not in summary_input
            assert "private recalled fact" not in summary_input
            assert "memory-result-call" not in summary_input
            assert "Ordinary before tool output" not in summary_input
            assert "Ordinary after tool output" not in summary_input
    assert len(snapshots) == (
        4
        if result_requery
        else 2
        if phase in {"retry", "fallback", "next_step", "requery"}
        or phase in result_phases
        else 1
    )
    for index, (
        model_input,
        sent_tools,
        sent_extra,
        sent_results,
        sent_calls,
    ) in enumerate(snapshots):
        expected = (
            same_account
            or (result_requery and index < 3)
            or (phase in result_phases and index == 0)
            or (index == 0 and phase in {"retry", "fallback", "next_step", "requery"})
        )
        assert "query" in model_input and "Other temporary context" in model_input
        assert "User quote" in model_input and "User quote" in sent_extra
        assert ("private recalled fact" in model_input) == expected
        assert ("private recalled fact" in sent_extra) == expected
        assert "unrelated" in sent_tools
        assert all(not name.startswith("haulbot_memory_") for name in sent_tools) == (
            not expected
        )
        if phase in result_phases:
            has_results = index >= (2 if result_requery else 1)
            assert (unique_body in model_input) == (has_results and expected)
            if has_results:
                results = dict(sent_results)
                assert results["ordinary-before-call"] == "Ordinary before tool output"
                assert results["ordinary-after-call"] == "Ordinary after tool output"
                assert results["memory-result-call"] == (
                    unique_body
                    if expected
                    else "Memory is not available for this conversation."
                )
                assert set(results).issubset(sent_calls)
    names = req.func_tool.names()
    assert "unrelated" in names
    assert ("haulbot_memory_search" in names) == same_account
    permission = trigger.get_extra(TURN_PERMISSION_EXTRA)
    assert permission["allowed"] == same_account
    assert trigger.get_extra(TURN_OWNER_EXTRA) == (
        first_owner if same_account else None
    )
    rows = await database.conversation_store.events(cid, after_seq=0, limit=1000)
    started = next(row for row in rows if row.type == "turn.started")
    persisted = started.payload["trigger"]["haulbot_memory"]
    assert persisted["owner"] != delivery_owner(second_identity)
    started_allowed = phase in {
        "normal",
        "start",
        "agent_begin",
        "context_process",
        "request_started",
        "provider_schedule",
        "retry",
        "fallback",
        "next_step",
        "requery",
        *result_phases,
    }
    assert persisted["allowed"] == started_allowed
    assert (persisted["owner"] == first_owner) == started_allowed
    if persisted["allowed"]:
        assert persisted["input"] == req.prompt
    else:
        assert "input" not in persisted
    if phase in {
        "history",
        "writer",
        "hook",
        "admission",
        "preference",
        "admission_error",
        "late_signin",
    }:
        memory.raw_tool.assert_not_awaited()
    if started_allowed and not same_account:
        assert any(row.type == "plugin.haulbot_memory.denied" for row in rows)
    if phase in result_phases:
        assert trigger.get_extra(TURN_TOOL_CALLS_EXTRA) == {"memory-result-call"}
        assert (unique_body in str(req.tool_calls_result)) == same_account
    for identity in (IDENTITY, second_identity):
        memory._identity = dict(identity)
        memory._round = memory._generation
        await database.insert_preference_or_update(
            "haulbot_memory",
            cid,
            "delivery",
            {"cursor": 0, "archives": [], "owner": delivery_owner(identity)},
        )
        memory.add_messages.reset_mock()
        await memory._deliver(identity)
        assert memory.add_messages.await_count == int(
            same_account and identity == IDENTITY
        )
        if memory.add_messages.await_count:
            assert "private recalled fact" not in str(memory.add_messages.await_args)
            if phase in result_phases:
                assert unique_body in str(memory.add_messages.await_args)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation,phase", [("search", "search"), ("search", "read"), ("read", "read")]
)
async def test_explicit_memory_search_drops_team_bodies_on_a_signin_switch(
    tmp_path, operation, phase
):
    memory = manager(tmp_path)
    trigger = memory_event({TURN_OWNER_EXTRA: memory.owner})

    async def call(name, arguments, timeout):
        if name == phase:
            memory._identity = {**IDENTITY, "userId": "9", "ovUserId": "tms-9"}
        text = RECALLED if name == "search" else "Private team body"
        return CallToolResult(content=[TextContent(type="text", text=text)])

    memory._client = SimpleNamespace(
        call_tool_with_reconnect=AsyncMock(side_effect=call)
    )
    context = SimpleNamespace(
        context=SimpleNamespace(
            event=trigger, context=SimpleNamespace(memory_manager=memory)
        )
    )
    arguments = {"query": "q"} if operation == "search" else {"uri": TEAM_URI}
    assert await MemoryTool(operation).call(context, **arguments) == (
        "Memory is not available for this conversation."
    )
    assert trigger.get_extra(TURN_OWNER_EXTRA) is None
