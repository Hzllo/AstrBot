"""Behavioral contracts for HaulBot's managed native memory integration."""

from __future__ import annotations

import copy
import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp.types import CallToolResult, TextContent

from astrbot.core.agent.tool import ToolSet
from astrbot.core.memory.agent import MemoryTool, apply_memory
from astrbot.core.memory.capture import event_messages, redact, source_session_id
from astrbot.core.memory.manager import MemoryManager, MemoryOperationError
from astrbot.core.platform.astr_message_event import RETRIEVAL_QUERY_EXTRA
from astrbot.core.provider.sources.openai_responses_source import (
    ProviderOpenAIResponses,
)
from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial


def manager(tmp_path, database=None):
    config = {
        "long_term_memory": {"enabled": True, "profile_id": "default"},
        "dashboard": {"username": "owner"},
        "agent": {"runtime": "astrbot", "config": {"model": {"provider_id": "chat"}}},
    }
    context = MagicMock()
    config_manager = SimpleNamespace(default_conf=config, confs={"default": config})
    providers = SimpleNamespace(inst_map={}, provider_insts=[])
    result = MemoryManager(context, config_manager, providers, database or MagicMock())
    result.root = tmp_path
    result._state = "ready"
    return result


@pytest.mark.asyncio
async def test_overwrite_install_preserves_existing_delivery_cursor(tmp_path, database):
    """An installed checkpoint remains usable without replaying earlier turns."""
    await database.insert_preference_or_update(
        "haulbot_memory",
        "existing-conversation",
        "delivery",
        {"cursor": 17, "tasks": []},
    )
    memory = manager(tmp_path, database)
    memory._model = {"model": "test"}
    memory.call = AsyncMock()

    await memory._deliver()

    stored = await database.get_preference(
        "haulbot_memory", "existing-conversation", "delivery"
    )
    assert stored.value == {"cursor": 17, "archives": []}
    memory.call.assert_not_awaited()


@pytest.mark.asyncio
async def test_overwrite_install_recovers_pending_receipts_without_replaying_history(
    tmp_path, database
):
    cid = "existing-conversation"
    sid = source_session_id(cid)
    original = {"cursor": 17, "tasks": ["done-task", "pending-task", "failed-task"]}
    await database.insert_preference_or_update(
        "haulbot_memory", cid, "delivery", original
    )
    await database.insert_preference_or_update(
        "user", "owner", "fixture", {"keep": True}
    )
    memory = manager(tmp_path, database)
    memory._model = {"model": "test"}
    statuses = {"archive_002": "pending", "archive_003": "failed"}

    async def respond(operation, arguments):
        if operation == "tasks.receipts":
            assert arguments == {"session_id": sid, "task_ids": original["tasks"]}
            return [
                {
                    "task_id": "failed-task",
                    "session_id": sid,
                    "archive_id": "archive_003",
                    "status": "failed",
                },
                {
                    "task_id": "done-task",
                    "session_id": sid,
                    "archive_id": "archive_001",
                    "status": "completed",
                },
                {
                    "task_id": "pending-task",
                    "session_id": sid,
                    "archive_id": "archive_002",
                    "status": "pending",
                },
            ]
        assert operation == "sessions.archive"
        assert arguments["session_id"] == sid
        return {
            "archive_id": arguments["archive_id"],
            "status": statuses[arguments["archive_id"]],
        }

    memory.call = AsyncMock(side_effect=respond)
    await memory._deliver()
    stored = await database.get_preference("haulbot_memory", cid, "delivery")
    assert stored.value == {
        "cursor": 17,
        "archives": [
            {"session_id": sid, "archive_id": "archive_002"},
            {"session_id": sid, "archive_id": "archive_003"},
        ],
    }
    assert memory.status()["pending"] == memory.status()["failed"] == 1
    memory = manager(tmp_path, database)
    memory._model = {"model": "test"}
    memory.call = AsyncMock(side_effect=respond)
    statuses.update(archive_002="completed", archive_003="completed")
    await memory._deliver()
    assert [call.args[0] for call in memory.call.await_args_list] == [
        "sessions.archive",
        "sessions.archive",
    ]
    assert (await database.get_preference("haulbot_memory", cid, "delivery")).value == {
        "cursor": 17,
        "archives": [],
    }
    assert (await database.get_preference("user", "owner", "fixture")).value == {
        "keep": True
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        "missing",
        "duplicate",
        "unknown",
        "session",
        "archive",
        "status",
        "shape",
        "timeout",
    ],
)
async def test_overwrite_install_incomplete_proof_preserves_original_state(
    tmp_path, database, monkeypatch, failure
):
    cid = "existing-conversation"
    original = {"cursor": 17, "tasks": ["pending-task", "other-task"]}
    await database.insert_preference_or_update(
        "haulbot_memory", cid, "delivery", original
    )
    memory = manager(tmp_path, database)
    memory._model = {"model": "test"}
    result = [
        {
            "task_id": task_id,
            "session_id": source_session_id(cid),
            "archive_id": f"archive_00{index}",
            "status": "pending",
        }
        for index, task_id in enumerate(original["tasks"], 1)
    ]
    if failure == "missing":
        result.pop()
    elif failure == "duplicate":
        result[1] = dict(result[0])
    elif failure == "unknown":
        result[1]["task_id"] = "unrequested-task"
    elif failure == "session":
        result[1]["session_id"] = source_session_id("another-conversation")
    elif failure == "archive":
        result[1]["archive_id"] = "../archive_001"
    elif failure == "status":
        result[1]["status"] = "unknown"
    elif failure == "shape":
        result[1] = None
    memory.call = AsyncMock(return_value=result)
    if failure == "timeout":
        memory.call.side_effect = TimeoutError("No durable receipt returned")
    events = AsyncMock()
    monkeypatch.setattr(database.conversation_store, "events", events)

    with pytest.raises((ValueError, TimeoutError)):
        await memory._deliver()

    assert (
        await database.get_preference("haulbot_memory", cid, "delivery")
    ).value == original
    assert [call.args[0] for call in memory.call.await_args_list] == ["tasks.receipts"]
    events.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("tasks", [None, "task", [None], [""], [" "], ["x" * 129]])
async def test_overwrite_install_invalid_checkpoint_is_not_discarded(
    tmp_path, database, tasks
):
    original = {"cursor": 17, "tasks": tasks}
    await database.insert_preference_or_update(
        "haulbot_memory", "cid", "delivery", original
    )
    memory = manager(tmp_path, database)
    memory._model = {"model": "test"}
    memory.call = AsyncMock()
    with pytest.raises(ValueError, match="invalid task IDs"):
        await memory._deliver()
    assert (
        await database.get_preference("haulbot_memory", "cid", "delivery")
    ).value == original
    memory.call.assert_not_awaited()


@pytest.mark.asyncio
async def test_overwrite_install_resolves_all_batches_before_saving(
    tmp_path, database, monkeypatch
):
    cid = "cid"
    sid = source_session_id(cid)
    tasks = [f"task-{index}" for index in range(1001)]
    original = {"cursor": 17, "tasks": [*tasks, tasks[0]], "retained": "fixture"}
    await database.insert_preference_or_update(
        "haulbot_memory", cid, "delivery", original
    )
    memory = manager(tmp_path, database)
    memory._model = {"model": "test"}

    async def respond(operation, arguments):
        if operation == "sessions.archive":
            return {"archive_id": "archive_001", "status": "pending"}
        assert operation == "tasks.receipts"
        assert 1 <= len(arguments["task_ids"]) <= 1000
        return [
            {
                "task_id": task_id,
                "session_id": sid,
                "archive_id": "archive_001",
                "status": "pending",
            }
            for task_id in arguments["task_ids"]
        ]

    memory.call = AsyncMock(
        side_effect=[
            await respond("tasks.receipts", {"task_ids": tasks[:1000]}),
            TimeoutError("Second batch was interrupted"),
        ]
    )
    with pytest.raises(TimeoutError):
        await memory._deliver()
    assert (
        await database.get_preference("haulbot_memory", cid, "delivery")
    ).value == original

    saved = database.insert_preference_or_update
    memory.call = AsyncMock(side_effect=respond)
    monkeypatch.setattr(
        database,
        "insert_preference_or_update",
        AsyncMock(side_effect=OSError("Checkpoint save was interrupted")),
    )
    with pytest.raises(OSError):
        await memory._deliver()
    assert (
        await database.get_preference("haulbot_memory", cid, "delivery")
    ).value == original

    monkeypatch.setattr(database, "insert_preference_or_update", saved)
    memory.call.reset_mock()
    await memory._deliver()
    assert [call.args[0] for call in memory.call.await_args_list] == [
        "tasks.receipts",
        "tasks.receipts",
        "sessions.archive",
    ]
    assert memory.call.await_args_list[1].args[1]["task_ids"] == [tasks[-1]]
    assert (await database.get_preference("haulbot_memory", cid, "delivery")).value == {
        "cursor": 17,
        "retained": "fixture",
        "archives": [{"session_id": sid, "archive_id": "archive_001"}],
    }


@pytest.mark.asyncio
async def test_overwrite_install_initialization_clears_error_without_changing_models(
    tmp_path, database, monkeypatch
):
    await database.insert_preference_or_update(
        "haulbot_memory", "cid", "delivery", {"cursor": 17, "tasks": []}
    )
    memory = manager(tmp_path, database)
    model = {
        "model": "fixture-model",
        "provider_id": "fixture",
        "protocol": "responses",
    }
    memory._project_model = lambda: ({"model": "fixture-model"}, model)
    memory._error = "Memory initialization or delivery failed (KeyError)"
    memory._start = AsyncMock()
    memory._stop = AsyncMock()
    memory.call = AsyncMock()
    assert (await memory.capture_permission(SimpleNamespace(cid="cid", head_seq=30)))[
        "allowed"
    ]

    async def finish_cycle(seconds):
        memory._closed = True

    monkeypatch.setattr("astrbot.core.memory.manager.asyncio.sleep", finish_cycle)
    await memory.initialize()
    await memory._task
    assert memory.status()["state"] == "ready"
    assert memory.status()["last_error"] is None
    assert memory.status()["model"] == model
    assert (
        await database.get_preference("haulbot_memory", "cid", "delivery")
    ).value == {"cursor": 17, "archives": []}
    memory.call.assert_not_awaited()
    await memory.close()


@pytest.mark.asyncio
async def test_overwrite_install_delivers_only_new_events_after_lost_ack(
    tmp_path, database
):
    from astrbot.core.agent.conversation_events import ConversationEventWriter

    store = database.conversation_store
    conversation = await store.create(umo="owner", platform_id="fixture")
    cid = conversation.conversation_id
    memory = manager(tmp_path, database)
    memory._model = {"model": "test"}

    async def turn(text):
        writer = ConversationEventWriter(store, await store.read(cid))
        permission = await memory.capture_permission(writer)
        await writer.start_turn({"haulbot_memory": permission})
        await writer.append_message({"role": "user", "content": text})
        await writer.finish_turn("completed")
        return writer

    earlier = await turn("This turn was already delivered before the update.")
    await database.insert_preference_or_update(
        "haulbot_memory", cid, "delivery", {"cursor": earlier.head_seq, "tasks": []}
    )
    latest = await turn("This new turn should still reach memory.")
    memory.call = AsyncMock(side_effect=TimeoutError("Native acknowledgment was lost"))
    with pytest.raises(TimeoutError):
        await memory._deliver()
    original_request = memory.call.await_args
    assert original_request.args[0] == "ingest_turn"
    assert [
        part["text"]
        for message in original_request.args[1]["messages"]
        for part in message["parts"]
    ] == ["This new turn should still reach memory."]
    assert (await database.get_preference("haulbot_memory", cid, "delivery")).value == {
        "cursor": earlier.head_seq,
        "archives": [],
    }
    memory = manager(tmp_path, database)
    memory._model = {"model": "test"}
    memory.call = AsyncMock(
        return_value={
            "status": "completed",
            "archive_uri": f"viking://user/owner/sessions/{source_session_id(cid)}/history/archive_002",
        }
    )
    await memory._deliver()
    assert memory.call.await_args == original_request
    memory.call.reset_mock()
    await memory._deliver()
    memory.call.assert_not_awaited()
    assert (await database.get_preference("haulbot_memory", cid, "delivery")).value == {
        "cursor": latest.head_seq,
        "archives": [],
    }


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
@pytest.mark.parametrize("enabled", [True, False])
async def test_admitted_turn_registers_current_memory_setting_before_start(
    tmp_path, database, enabled
):
    memory = manager(tmp_path, database)
    memory._config["enabled"] = enabled
    writer = SimpleNamespace(cid="cid", head_seq=7)
    permission = await memory.capture_permission(writer)
    assert permission == {
        "allowed": enabled,
        "owner": "owner",
        "version": 1,
        "run_id": memory._run_id,
    }
    assert (await database.get_preference("haulbot_memory", "cid", "delivery")).value[
        "cursor"
    ] == 7


@pytest.mark.asyncio
async def test_delivery_replays_unacknowledged_and_skips_disabled_turn(tmp_path):
    db = MagicMock()
    state = {"cursor": 0, "archives": []}
    record = SimpleNamespace(scope_id="cid", value=state)
    db.get_preferences = AsyncMock(return_value=[record])
    db.insert_preference_or_update = AsyncMock()
    db.conversation_store.events = AsyncMock(
        return_value=[
            event(
                "turn.started",
                1,
                {"trigger": {"haulbot_memory": {"allowed": True}}},
                "turn",
            ),
            event(
                "message.appended",
                2,
                {"turn_id": "turn", "message": {"role": "user", "content": "remember"}},
            ),
            event("turn.finished", 3, {"turn_id": "turn", "status": "completed"}),
            event(
                "turn.started",
                4,
                {"trigger": {"haulbot_memory": {"allowed": False}}},
                "off",
            ),
            event(
                "message.appended",
                5,
                {
                    "turn_id": "off",
                    "message": {"role": "user", "content": "never export"},
                },
            ),
            event("turn.finished", 6, {"turn_id": "off", "status": "completed"}),
        ]
    )
    memory = manager(tmp_path, db)
    memory._model = {"model": "test"}
    memory.call = AsyncMock(
        side_effect=[
            {
                "task_id": "task",
                "status": "accepted",
                "archive_uri": f"viking://user/owner/sessions/{source_session_id('cid')}/history/archive_001",
            },
            {"archive_id": "archive_001", "status": "completed"},
        ]
    )
    await memory._deliver()
    assert memory.call.await_count == 2
    first = memory.call.await_args_list[0]
    assert (
        first.args[0] == "ingest_turn"
        and first.args[1]["messages"][0]["source_id"] == "2"
    )
    saved = db.insert_preference_or_update.await_args.args[-1]
    assert saved == {"cursor": 6, "archives": []}
    assert memory.call.await_args.args[0] == "sessions.archive"


@pytest.mark.asyncio
@pytest.mark.parametrize("replay_status", ["completed", "failed", "accepted"])
async def test_live_delivery_uses_durable_archive_receipts_after_lost_ack_and_restart(
    tmp_path, database, replay_status
):
    from astrbot.core.agent.conversation_events import ConversationEventWriter

    store = database.conversation_store
    conversation = await store.create(umo="owner", platform_id="fixture")
    cid = conversation.conversation_id
    sid = source_session_id(cid)
    first_payload = None
    calls = []
    archive_state = "pending" if replay_status == "accepted" else replay_status

    async def respond(name, arguments, timeout):
        nonlocal first_payload
        assert name == "haulbot_manage"
        operation, payload = arguments["operation"], arguments["arguments"]
        calls.append(copy.deepcopy(arguments))
        if operation == "ingest_turn":
            if first_payload is None:
                first_payload = copy.deepcopy(payload)
                raise TimeoutError("The first native acknowledgment was lost")
            original = payload == first_payload
            result = {
                "session_id": sid,
                "task_id": "expired-native-task" if original else "new-native-task",
                "status": replay_status if original else "completed",
                "archive_uri": f"viking://user/owner/sessions/{sid}/history/archive_00{1 if original else 2}",
                "archived": True,
                "replayed": original,
            }
        elif operation == "sessions.archive":
            assert payload == {"session_id": sid, "archive_id": "archive_001"}
            result = {"archive_id": "archive_001", "status": archive_state}
        elif operation == "task_status":
            return CallToolResult(
                isError=True,
                content=[TextContent(type="text", text="Task not found or expired")],
                structuredContent={"error": {"code": "INVALID_ARGUMENT"}},
            )
        else:
            raise AssertionError(operation)
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(result))]
        )

    client = SimpleNamespace(call_tool_with_reconnect=AsyncMock(side_effect=respond))

    def restarted():
        memory = manager(tmp_path, database)
        memory._model = {"model": "fixture"}
        memory._client = client
        return memory

    memory = restarted()

    async def turn(text):
        writer = ConversationEventWriter(store, await store.read(cid))
        permission = await memory.capture_permission(writer)
        await writer.start_turn({"haulbot_memory": permission})
        await writer.append_message({"role": "user", "content": text})
        await writer.finish_turn("completed")
        return writer

    first = await turn("Remember an authorized fact.")
    before = (await database.get_preference("haulbot_memory", cid, "delivery")).value
    with pytest.raises(TimeoutError):
        await memory._deliver()
    assert (
        await database.get_preference("haulbot_memory", cid, "delivery")
    ).value == before

    memory = restarted()
    await memory._deliver()
    expected = (
        []
        if replay_status == "completed"
        else [{"session_id": sid, "archive_id": "archive_001"}]
    )
    receipt = await database.get_preference("haulbot_memory", cid, "delivery")
    assert receipt.value == {"cursor": first.head_seq, "archives": expected}
    assert memory.status()["state"] == "ready"
    assert memory.status()["failed"] == int(replay_status == "failed")
    assert memory.status()["pending"] == int(replay_status == "accepted")

    memory = restarted()
    await memory._deliver()
    second = await turn("A subsequent authorized turn still reaches memory.")
    await memory._deliver()
    assert (await database.get_preference("haulbot_memory", cid, "delivery")).value == {
        "cursor": second.head_seq,
        "archives": expected,
    }
    assert memory.status()["state"] == "ready"
    assert [call["operation"] for call in calls].count("ingest_turn") == 3
    assert not any(call["operation"] == "task_status" for call in calls)
    if replay_status == "completed":
        assert not any(call["operation"] == "sessions.archive" for call in calls)
    archive_state = "completed"
    await memory._deliver()
    assert (await database.get_preference("haulbot_memory", cid, "delivery")).value == {
        "cursor": second.head_seq,
        "archives": [],
    }
    assert memory.status()["failed"] == memory.status()["pending"] == 0


@pytest.mark.asyncio
async def test_mcp_is_the_access_boundary_and_returns_real_json(tmp_path):
    memory = manager(tmp_path)
    client = SimpleNamespace(
        call_tool_with_reconnect=AsyncMock(
            return_value=CallToolResult(
                content=[
                    TextContent(
                        type="text",
                        text='{"items":[{"uri":"viking://user/owner/memories/item.md"}]}',
                    )
                ]
            )
        )
    )
    memory._client = client
    result = await memory.call("files.list", {})
    assert result["items"][0]["uri"].endswith("item.md")
    assert client.call_tool_with_reconnect.await_args.args[0] == "haulbot_manage"
    memory._config["enabled"] = False
    with pytest.raises(ValueError, match="disabled"):
        await memory.call("files.list", {})
    assert client.call_tool_with_reconnect.await_count == 1


# Events without a retrieval query extension: every platform except the Feishu employee.
EVENT = SimpleNamespace(get_extra=lambda key, default=None: default)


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
    event = SimpleNamespace(
        get_extra=lambda key, default=None: (
            extension if key == RETRIEVAL_QUERY_EXTRA else default
        )
    )
    req = SimpleNamespace(prompt="query", extra_user_content_parts=[], func_tool=None)
    await apply_memory(event, req, SimpleNamespace(memory_manager=memory))
    arguments = memory._client.call_tool_with_reconnect.await_args.args[1]
    assert arguments["query"] == (extension or "query")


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
    await apply_memory(EVENT, req, SimpleNamespace(memory_manager=memory))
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
    "enabled,state", [(False, "ready"), (True, "starting"), (True, "error")]
)
async def test_disabled_or_unready_memory_skips_recall_and_tool_calls(
    tmp_path, enabled, state
):
    memory = manager(tmp_path)
    memory._config["enabled"] = enabled
    memory._state = state
    client = SimpleNamespace(call_tool_with_reconnect=AsyncMock())
    memory._client = client
    tools = ToolSet(tools=[MemoryTool(op) for op in ("search", "read", "remember")])
    req = SimpleNamespace(prompt="query", extra_user_content_parts=[], func_tool=tools)
    await apply_memory(EVENT, req, SimpleNamespace(memory_manager=memory))
    assert not req.extra_user_content_parts and req.func_tool.empty()
    context = SimpleNamespace(
        context=SimpleNamespace(
            event=None, context=SimpleNamespace(memory_manager=memory)
        )
    )
    for operation, arguments in [
        ("search", {"query": "query"}),
        ("read", {"uri": "viking://user/owner/memories/item.md"}),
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
    await apply_memory(EVENT, req, SimpleNamespace(memory_manager=memory))
    assert req.prompt == "query" and req.extra_user_content_parts == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation,arguments",
    [
        ("search", {"query": "shipping preference"}),
        ("read", {"uri": "viking://user/owner/memories/preferences/item.md"}),
        ("remember", {"content": "An explicitly requested preference"}),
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
    context = SimpleNamespace(
        context=SimpleNamespace(
            event=trigger, context=SimpleNamespace(memory_manager=memory)
        )
    )
    result = await MemoryTool(operation).call(context, **arguments)
    assert result != "Memory is not available for this conversation."
    assert memory._client.call_tool_with_reconnect.await_count == 1


def test_native_dedup_rejects_changed_content_and_preserves_distinct_parts():
    path = (
        Path(__file__).parents[1]
        / "third_party/openviking/openviking/session/haulbot_delivery.py"
    )
    spec = importlib.util.spec_from_file_location("native_delivery", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    one = SimpleNamespace(id="hb_source_digest")
    assert module.select_new_messages([one], [one]) == []
    with pytest.raises(ValueError, match="different content"):
        module.select_new_messages([one], [SimpleNamespace(id="hb_source_changed")])
    a, b = (
        SimpleNamespace(id="hb_source_digest_0"),
        SimpleNamespace(id="hb_source_digest_1"),
    )
    assert module.select_new_messages([a], [a, b]) == [b]


@pytest.mark.parametrize(
    ("provider_class", "provider_type", "protocol", "backend"),
    [
        (
            ProviderOpenAIOfficial,
            "openai_chat_completion",
            "chat_completions",
            "openai",
        ),
        (ProviderOpenAIResponses, "openai_responses", "responses", "openai-responses"),
    ],
)
def test_model_projection_follows_selected_profile_without_mutating_provider(
    tmp_path, provider_class, provider_type, protocol, backend
):
    memory = manager(tmp_path)
    provider = object.__new__(provider_class)
    provider.provider_config = {
        "id": "chat",
        "type": provider_type,
        "model": "test-model",
        "api_base": "http://127.0.0.1:7777/v1",
        "key": ["not-a-real-key"],
    }
    provider.provider_settings = {}
    provider.model_name = "test-model"
    provider.request_headers = {}
    provider.chosen_api_key = "not-a-real-key"
    provider.client = SimpleNamespace(api_key="not-a-real-key")
    memory.provider_manager.inst_map["chat"] = provider
    vlm, model = memory._project_model()
    assert vlm["model"] == "test-model" and model["provider_id"] == "chat"
    assert vlm["provider"] == backend
    assert model["protocol"] == protocol
    assert provider.provider_config["key"] == ["not-a-real-key"]


@pytest.mark.asyncio
async def test_configured_model_is_visible_when_runtime_start_fails(tmp_path):
    from unittest.mock import patch

    memory = manager(tmp_path)
    model = {"provider_id": "chat", "model": "test-model", "protocol": "responses"}
    memory._project_model = lambda: ({"model": "test-model"}, model)
    memory._stop = AsyncMock()

    async def fail_start(vlm):
        memory._closed = True
        raise RuntimeError("runtime unavailable")

    memory._start = AsyncMock(side_effect=fail_start)
    with patch("astrbot.core.memory.manager.asyncio.sleep", new=AsyncMock()):
        await memory._run()
    assert memory.status()["state"] == "error"
    assert memory.status()["model"] == model


@pytest.mark.asyncio
async def test_model_configuration_clears_the_previous_error(tmp_path):
    class SavedConfig(dict):
        async def save_config_async(self):
            return None

    memory = manager(tmp_path)
    memory.config_manager.default_conf = SavedConfig(memory.config_manager.default_conf)
    memory._error = "previous configuration error"
    status = await memory.configure(True, "default")
    assert status["state"] == "starting"
    assert status["last_error"] is None


@pytest.mark.asyncio
async def test_remember_retries_are_stable_and_conversations_do_not_collide(tmp_path):
    memory = manager(tmp_path)
    memory._state = "ready"
    memory.call = AsyncMock(return_value={"task_id": "task"})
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
    await tool.call(context, content="A stable preference")
    await tool.call(context, content="A stable preference")
    assert memory.call.await_args_list[0] == memory.call.await_args_list[1]
    assert memory.call.await_args.args[0] == "ingest_turn"
    first = memory.call.await_args.args[1]
    trigger.unified_msg_origin = "feishu_employee:GroupMessage:" + "group" * 100
    await tool.call(context, content="A stable preference")
    second = memory.call.await_args.args[1]
    assert first["session_id"] != second["session_id"]
    assert first["messages"][0]["source_id"] != second["messages"][0]["source_id"]
    assert len(second["messages"][0]["source_id"]) <= 200


@pytest.mark.asyncio
async def test_configuration_switch_waits_for_old_native_tasks(tmp_path):
    memory = manager(tmp_path)
    memory.call = AsyncMock(return_value=[])
    assert await memory._has_active_tasks() is False
    memory.call.return_value = [{"task_id": "task", "status": "running"}]
    from unittest.mock import patch

    with patch("astrbot.core.memory.manager.asyncio.sleep", new=AsyncMock()):
        assert await memory._has_active_tasks() is True
    assert memory.call.await_args.args[0] == "tasks.list"


@pytest.mark.asyncio
async def test_failed_delivery_does_not_advance_ack(tmp_path):
    memory = manager(tmp_path)
    memory._model = {"model": "test"}
    memory.db.get_preferences = AsyncMock(
        return_value=[
            SimpleNamespace(scope_id="cid", value={"cursor": 0, "archives": []})
        ]
    )
    memory.db.conversation_store.events = AsyncMock(
        return_value=[
            event(
                "turn.started",
                1,
                {"trigger": {"haulbot_memory": {"allowed": True}}},
                "turn",
            ),
            event(
                "message.appended",
                2,
                {
                    "turn_id": "turn",
                    "message": {"role": "user", "content": "persist this"},
                },
            ),
            event("turn.finished", 3, {"turn_id": "turn", "status": "completed"}),
        ]
    )
    memory.db.insert_preference_or_update = AsyncMock()
    memory.call = AsyncMock(side_effect=TimeoutError("Response was lost"))
    with pytest.raises(TimeoutError):
        await memory._deliver()
    memory.db.insert_preference_or_update.assert_not_awaited()


@pytest.mark.asyncio
async def test_native_error_codes_have_safe_messages(tmp_path):
    memory = manager(tmp_path)
    memory._client = SimpleNamespace(
        call_tool_with_reconnect=AsyncMock(
            return_value=CallToolResult(
                content=[TextContent(type="text", text="secret upstream endpoint")],
                isError=True,
                structuredContent={
                    "error": {"code": "CONFLICT", "message": "secret upstream endpoint"}
                },
            )
        )
    )
    with pytest.raises(MemoryOperationError, match="Reload") as error:
        await memory.call("files.write", {})
    assert error.value.code == "CONFLICT"
    assert "secret" not in str(error.value)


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


@pytest.mark.asyncio
async def test_interleaved_turns_only_advance_a_complete_boundary(tmp_path):
    memory = manager(tmp_path)
    memory._model = {"model": "test"}
    row = SimpleNamespace(scope_id="cid", value={"cursor": 0, "archives": []})
    memory.db.get_preferences = AsyncMock(return_value=[row])
    a = event(
        "turn.started", 1, {"trigger": {"haulbot_memory": {"allowed": True}}}, "a"
    )
    b = event(
        "turn.started", 3, {"trigger": {"haulbot_memory": {"allowed": True}}}, "b"
    )
    rows = [
        a,
        event(
            "message.appended",
            2,
            {"turn_id": "a", "message": {"role": "user", "content": "a"}},
        ),
        b,
        event(
            "message.appended",
            4,
            {"turn_id": "b", "message": {"role": "user", "content": "b"}},
        ),
        event("turn.finished", 5, {"turn_id": "b", "status": "completed"}),
    ]
    memory.db.conversation_store.events = AsyncMock(return_value=rows)
    memory.db.insert_preference_or_update = AsyncMock()
    memory.call = AsyncMock(
        return_value={
            "status": "completed",
            "archive_uri": f"viking://user/owner/sessions/{source_session_id('cid')}/history/archive_001",
        }
    )
    await memory._deliver()
    memory.call.assert_not_awaited()
    memory.db.insert_preference_or_update.assert_not_awaited()
    rows.append(event("turn.finished", 6, {"turn_id": "a", "status": "completed"}))
    await memory._deliver()
    assert memory.call.await_count == 2
    assert memory.db.insert_preference_or_update.await_args.args[-1]["cursor"] == 6
    assert {
        call.args[1]["messages"][0]["source_id"] for call in memory.call.await_args_list
    } == {"2", "4"}


@pytest.mark.asyncio
async def test_unconfigured_transition_closes_old_client_and_disables_tools(tmp_path):
    from unittest.mock import patch

    memory = manager(tmp_path)
    memory._client = object()
    memory._project_model = lambda: ({}, None)
    memory._has_active_tasks = AsyncMock(return_value=False)
    tool = SimpleNamespace(active=True)
    memory._tools = [tool]

    async def stop():
        memory._client = None
        memory._closed = True

    memory._stop = AsyncMock(side_effect=stop)
    with patch("astrbot.core.memory.manager.asyncio.sleep", new=AsyncMock()):
        await memory._run()
    assert memory._client is None and tool.active is False
    assert memory.status()["state"] == "pending_configuration"


def test_windows_worker_preserves_explicit_ca_and_loads_private_dll_paths(
    tmp_path, monkeypatch
):
    import os
    import ssl

    import certifi

    from astrbot.core.memory import worker

    for directory in ("win32/lib", "Pythonwin", "pywin32_system32"):
        (tmp_path / directory).mkdir(parents=True)
    original = MagicMock()
    monkeypatch.setattr(ssl, "create_default_context", original)
    monkeypatch.setattr(worker.sys, "platform", "win32")
    monkeypatch.setattr(worker.sys, "path", list(worker.sys.path))
    add_dll = MagicMock(return_value="private-dll-handle")
    monkeypatch.setattr(os, "add_dll_directory", add_dll, raising=False)
    assert worker.configure_windows_runtime(tmp_path) == ["private-dll-handle"]
    ssl.create_default_context()
    assert original.call_args.kwargs["cafile"] == certifi.where()
    ssl.create_default_context(cafile="explicit.pem")
    assert original.call_args.kwargs["cafile"] == "explicit.pem"
    assert str(tmp_path / "win32/lib") in worker.sys.path
