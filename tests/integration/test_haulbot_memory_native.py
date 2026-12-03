"""Native Session durability checks against a prepared desktop memory runtime."""

import asyncio
import hashlib
import json
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.fixture
def native_runtime(monkeypatch):
    runtime = os.environ.get("HAULBOT_MEMORY_TEST_RUNTIME")
    if not runtime:
        pytest.skip("Requires the source-built desktop memory runtime")
    monkeypatch.syspath_prepend(str(Path(runtime) / "site-packages"))
    monkeypatch.syspath_prepend(
        str(Path(__file__).parents[2] / "third_party/openviking")
    )


@pytest.mark.asyncio
async def test_selected_responses_model_reaches_native_memory_vlm(
    native_runtime, monkeypatch
):
    import httpx
    import openai
    from openviking_cli.utils.config.vlm_config import VLMConfig

    from astrbot.core.memory.manager import MemoryManager
    from astrbot.core.provider.sources.openai_responses_source import (
        ProviderOpenAIResponses,
    )

    provider = object.__new__(ProviderOpenAIResponses)
    provider.provider_config = {
        "id": "selected-responses-model",
        "type": "openai_responses",
        "api_base": "http://memory-model.invalid/v1",
    }
    provider.model_name = "fixture-model"
    provider.request_headers = {"x-memory-fixture": "selected-profile"}
    provider.client = SimpleNamespace(api_key="fixture-key")
    profile = {
        "long_term_memory": {"enabled": True, "profile_id": "default"},
        "agent": {
            "runtime": "astrbot",
            "config": {"model": {"provider_id": "selected-responses-model"}},
        },
    }
    manager = MemoryManager(
        MagicMock(),
        SimpleNamespace(default_conf=profile, confs={"default": profile}),
        SimpleNamespace(
            inst_map={"selected-responses-model": provider}, provider_insts=[provider]
        ),
        MagicMock(),
    )
    calls = []

    def respond(request):
        assert request.url.path == "/v1/responses"
        assert request.headers["x-memory-fixture"] == "selected-profile"
        body = json.loads(request.content)
        assert body["model"] == "fixture-model"
        assert body["store"] is False
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "id": "resp_fixture",
                "object": "response",
                "created_at": 1,
                "status": "completed",
                "model": "fixture-model",
                "output": [
                    {
                        "type": "message",
                        "id": "msg_fixture",
                        "role": "assistant",
                        "status": "completed",
                        "content": [
                            {
                                "type": "output_text",
                                "text": '{"facts":["fixture fact"]}',
                                "annotations": [],
                            }
                        ],
                    }
                ],
                "usage": {"input_tokens": 3, "output_tokens": 4, "total_tokens": 7},
            },
        )

    class FixtureClient(openai.AsyncOpenAI):
        def __init__(self, **kwargs):
            kwargs["http_client"] = httpx.AsyncClient(
                transport=httpx.MockTransport(respond)
            )
            super().__init__(**kwargs)

    monkeypatch.setattr(openai, "AsyncOpenAI", FixtureClient)
    vlm, metadata = manager._project_model()
    assert metadata["protocol"] == "responses"
    config = VLMConfig(**vlm)
    try:
        result = await config.get_completion_async("Extract a JSON facts array.")
        assert json.loads(str(result)) == {"facts": ["fixture fact"]}
        assert len(calls) == 1
    finally:
        config.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("intervening_commit", [False, True])
async def test_native_delivery_recovers_lost_ack_and_preserves_archive_dedup(
    native_runtime,
    intervening_commit,
):
    from openviking.message import Message
    from openviking.message.part import TextPart
    from openviking.session.session import Session

    class Store:
        def __init__(self):
            self.files = {}
            self.fail_ack = True
            self.total_message_count = 0

        async def read_file(self, uri, **_):
            if uri not in self.files:
                raise FileNotFoundError(uri)
            value = self.files[uri]
            return value.decode() if isinstance(value, bytes) else value

        async def write_file(self, uri, content, *, lease_ref=None, **_):
            if lease_ref is not None:
                assert uri.rsplit("/", 1)[-1] in lease_ref
            if self.fail_ack and uri.endswith("/.haulbot_delivery.json"):
                self.fail_ack = False
                raise OSError("Simulated ACK failure after durable message write")
            self.files[uri] = content

    @asynccontextmanager
    async def state_lock(*filenames):
        yield set(filenames)

    store = Store()
    session = SimpleNamespace(
        _viking_fs=store,
        _session_uri="viking://user/owner/sessions/hb-test",
        ctx=None,
        _messages=[],
        _expiry_reporter=None,
        _state_lock=state_lock,
        _meta=SimpleNamespace(total_message_count=0),
        _rebuild_pending_tokens=AsyncMock(),
    )

    async def reload():
        raw = store.files.get(f"{session._session_uri}/messages.jsonl", b"")
        text = raw.decode() if isinstance(raw, bytes) else raw
        session._messages = [
            Message.from_dict(json.loads(line)) for line in text.splitlines()
        ]
        session._meta.total_message_count = store.total_message_count
        return text

    async def apply(messages):
        session._messages.extend(messages)
        session._meta.total_message_count += len(messages)

    async def save_meta(**_):
        store.total_message_count = session._meta.total_message_count

    session._reload = reload
    session._apply_appended_messages_to_state = apply
    session._save_meta = save_meta
    first = Message(id="hb_source_digest", role="user", parts=[TextPart(text="Hello")])
    with pytest.raises(OSError, match="ACK failure"):
        await Session._append_messages_authoritatively(
            session, [first], idempotent=True
        )
    if intervening_commit:
        await reload()
        await Session._record_haulbot_deliveries(session, session._messages)
        await save_meta()
        store.files[f"{session._session_uri}/messages.jsonl"] = b""
    await Session._append_messages_authoritatively(session, [first], idempotent=True)
    assert [message.id for message in session._messages] == (
        [] if intervening_commit else [first.id]
    )
    assert store.total_message_count == 1

    second = Message(id="hb_second_digest", role="user", parts=[])
    await Session._append_messages_authoritatively(session, [second], idempotent=True)
    store.files[f"{session._session_uri}/messages.jsonl"] = b""
    await Session._append_messages_authoritatively(session, [second], idempotent=True)
    assert session._messages == []
    assert store.total_message_count == 2
    changed = Message(id="hb_second_changed", role="user", parts=[])
    with pytest.raises(ValueError, match="different content"):
        await Session._append_messages_authoritatively(
            session, [changed], idempotent=True
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["find", "search", "grep", "glob"])
async def test_native_retrieval_scopes_results_and_projects_visible_text(
    native_runtime, monkeypatch, mode
):
    from openviking.server.haulbot_memory import dispatch
    from openviking.server.identity import RequestContext, Role
    from openviking_cli.exceptions import InvalidArgumentError, PermissionDeniedError
    from openviking_cli.session.user_id import UserIdentifier

    monkeypatch.setenv("HAULBOT_MANAGED_MEMORY", "1")
    ctx = RequestContext(
        user=UserIdentifier(account_id="haulbot", user_id="owner"), role=Role.ADMIN
    )
    allowed = "viking://user/owner/memories/preferences/test.md"
    uris = [
        allowed,
        "viking://user/other/memories/private.md",
        "viking://user/owner/privacy/credentials/key",
        "viking://user/owner/memories/.hidden",
    ]
    rows = [
        {
            "uri": uri,
            "abstract": "fixture-private",
            "score": 0.9,
            "content": "fixture-private",
            "line": 3,
            "headers": {"Authorization": "never-return"},
        }
        for uri in uris
    ]
    search = SimpleNamespace(
        find=AsyncMock(return_value={"memories": rows, "resources": []}),
        search=AsyncMock(return_value={"memories": rows, "resources": []}),
    )

    async def project(uri, content, context):
        assert uri == allowed and context is ctx
        return content.replace("fixture-private", "[redacted]")

    fs = SimpleNamespace(
        grep=AsyncMock(return_value={"matches": rows}),
        glob=AsyncMock(return_value={"matches": uris}),
        make_visible=AsyncMock(side_effect=project),
    )
    service = SimpleNamespace(search=search, fs=fs)
    result = await dispatch(
        service,
        ctx,
        "retrieval.query",
        {
            "mode": mode,
            "query": "**/*.md" if mode == "glob" else "fixture",
            "context_type": "all",
            "limit": 10,
        },
    )
    assert result["total"] == 1 and result["items"][0]["uri"] == allowed
    assert "fixture-private" not in str(result) and "never-return" not in str(result)
    if mode != "glob":
        assert "[redacted]" in str(result)
        fs.make_visible.assert_awaited_once()
    with pytest.raises(PermissionDeniedError):
        await dispatch(
            service,
            ctx,
            "retrieval.query",
            {"mode": mode, "query": "fixture", "uri": "viking://user/other/memories"},
        )
    with pytest.raises(InvalidArgumentError):
        await dispatch(
            service,
            ctx,
            "retrieval.query",
            {
                "mode": mode,
                "query": "fixture",
                "context_type": "resource",
                "uri": allowed,
            },
        )


def test_native_mcp_usage_projection_counts_real_operations(native_runtime):
    from openviking.observability.events import ObservabilityEvent
    from openviking.observability.usage_audit.projection import project_events

    events = [
        ObservabilityEvent(
            "mcp.operation",
            {"operation": operation, "result_count": 3},
            account_id="haulbot",
            user_id="owner",
        )
        for operation in (
            "find",
            "search",
            "session.commit",
            "add_resource",
            "unrecognized",
        )
    ]
    projection = project_events(events)
    assert sum(value[0] for value in projection.retrieval_rows.values()) == 2
    assert sum(value[1] for value in projection.retrieval_rows.values()) == 6
    assert sum(projection.context_rows.values()) == 2
    assert all(key[:2] == ("haulbot", "owner") for key in projection.retrieval_rows)


@pytest.mark.asyncio
async def test_native_stats_uses_persisted_owner_usage_and_full_activity_year(
    native_runtime, tmp_path
):
    from openviking.observability.events import ObservabilityEvent
    from openviking.observability.usage_audit.api_service import UsageAuditQueryService
    from openviking.observability.usage_audit.sqlite_store import SQLiteUsageAuditStore
    from openviking.server.haulbot_memory import memory_stats
    from openviking.server.identity import RequestContext, Role
    from openviking_cli.session.user_id import UserIdentifier

    ctx = RequestContext(
        user=UserIdentifier(account_id="haulbot", user_id="owner"), role=Role.ADMIN
    )
    store = SQLiteUsageAuditStore(tmp_path / "usage.sqlite", usage_retention_days=366)
    await store.initialize()
    events = [
        ObservabilityEvent(
            "vlm.call",
            {"prompt_tokens": 10, "completion_tokens": 5},
            account_id="haulbot",
            user_id="owner",
        ),
        ObservabilityEvent(
            "embedding.call",
            {"prompt_tokens": 17},
            account_id="haulbot",
            user_id="owner",
        ),
        ObservabilityEvent(
            "mcp.operation",
            {"operation": "find", "result_count": 1},
            account_id="haulbot",
            user_id="owner",
        ),
        ObservabilityEvent(
            "mcp.operation",
            {"operation": "session.commit"},
            timestamp=datetime.now(UTC) - timedelta(days=180),
            account_id="haulbot",
            user_id="owner",
        ),
        ObservabilityEvent(
            "vlm.call", {"prompt_tokens": 999}, account_id="haulbot", user_id="another"
        ),
        ObservabilityEvent(
            "vlm.call", {"prompt_tokens": 999}, account_id="another", user_id="owner"
        ),
    ]
    try:
        await store.record_batch(events)
        inventory = SimpleNamespace(
            get_counts=AsyncMock(
                return_value={"files": 3, "skills": 0, "memories": 2, "total": 5}
            )
        )
        runtime = SimpleNamespace(
            worker=SimpleNamespace(flush=AsyncMock()),
            api_service=UsageAuditQueryService(store=store, inventory=inventory),
        )
        service = SimpleNamespace(
            fs=SimpleNamespace(stat=AsyncMock(return_value={"count": 2}))
        )
        result = await memory_stats(service, ctx, {"timezone": "UTC"}, runtime)
        assert result["summary"]["today_tokens"] == {
            "vlm_input": 10,
            "vlm_output": 5,
            "embedding_input": 17,
            "total": 32,
        }
        assert result["summary"]["today_retrievals"] == {
            "find": 1,
            "search": 0,
            "total": 1,
        }
        assert result["summary"]["context_counts"]["files"] == 5
        assert len(result["daily_usage"]["items"]) == 14
        assert len(result["activity"]["items"]) == 365
        assert sum(row["count"] for row in result["activity"]["items"]) == 1
        assert inventory.get_counts.await_args.args[0].role == Role.USER
        disabled = await memory_stats(service, ctx, {}, None)
        assert not disabled["enabled"] and disabled["summary"] is None
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_native_mcp_replayed_ingest_does_not_repeat_activity(
    native_runtime, monkeypatch
):
    from openviking.observability import events
    from openviking.server import haulbot_memory, mcp_endpoint

    context = SimpleNamespace(
        request_context=SimpleNamespace(
            request=SimpleNamespace(
                app=SimpleNamespace(state=SimpleNamespace(usage_audit_runtime=None))
            )
        )
    )
    ctx = SimpleNamespace(account_id="haulbot", user=SimpleNamespace(user_id="owner"))
    monkeypatch.setattr(mcp_endpoint, "get_service", lambda: None)
    monkeypatch.setattr(mcp_endpoint, "_get_ctx", lambda: ctx)
    monkeypatch.setattr(
        haulbot_memory,
        "dispatch",
        AsyncMock(
            side_effect=[
                {"status": "accepted", "task_id": "task"},
                {"status": "completed", "task_id": "task", "replayed": True},
            ]
        ),
    )
    emit = MagicMock()
    monkeypatch.setattr(events, "try_publish_event", emit)
    await mcp_endpoint.haulbot_manage("ingest_turn", {}, context)
    await mcp_endpoint.haulbot_manage("ingest_turn", {}, context)
    emit.assert_called_once_with(
        "mcp.operation",
        {"operation": "session.commit", "account_id": "haulbot", "user_id": "owner"},
    )


@pytest.mark.asyncio
async def test_native_retrieval_usage_includes_agent_recall_and_file_search_once(
    native_runtime, monkeypatch
):
    from openviking.observability import events
    from openviking.server import haulbot_memory, mcp_endpoint
    from openviking.server.identity import RequestContext, Role
    from openviking_cli.session.user_id import UserIdentifier

    ctx = RequestContext(
        user=UserIdentifier(account_id="haulbot", user_id="owner"), role=Role.ADMIN
    )
    result = SimpleNamespace(total=2, to_dict=lambda: {"memories": [], "resources": []})
    service = SimpleNamespace(
        search=SimpleNamespace(
            find=AsyncMock(return_value=result), search=AsyncMock(return_value=result)
        )
    )
    monkeypatch.setenv("HAULBOT_MANAGED_MEMORY", "1")
    monkeypatch.setattr(mcp_endpoint, "get_service", lambda: service)
    monkeypatch.setattr(mcp_endpoint, "_get_ctx", lambda: ctx)
    monkeypatch.setattr(
        mcp_endpoint, "_format_search_result", AsyncMock(return_value="found")
    )
    monkeypatch.setattr(
        mcp_endpoint,
        "assemble_context",
        AsyncMock(
            return_value=SimpleNamespace(
                entries=[object()], digest="recalled", rendered="recalled"
            )
        ),
    )
    emit = MagicMock()
    monkeypatch.setattr(events, "try_publish_event", emit)
    monkeypatch.setattr(haulbot_memory, "try_publish_event", emit)
    assert await mcp_endpoint.find("query") == "found"
    assert await mcp_endpoint.search("query") == "found"
    assert await mcp_endpoint.search("query", mode="context") == "recalled"
    await haulbot_memory.dispatch(service, ctx, "files.search", {"query": "query"})
    assert emit.call_count == 4
    assert [call.args[1]["operation"] for call in emit.call_args_list] == [
        "find",
        "search",
        "search",
        "find",
    ]


def _managed_session(root, tracker, *, sid="hb-" + "a" * 32):
    """Real native append/dedup/Phase 1/archive reads with external queue replaced."""
    from openviking.message import Message
    from openviking.session.archive_store import ArchiveStore
    from openviking.session.session import Session

    uri = f"viking://user/owner/sessions/{sid}"
    ctx = SimpleNamespace(account_id="haulbot", user=SimpleNamespace(user_id="owner"))

    class Files:
        def path(self, value):
            assert value.startswith(uri + "/")
            return root / value[len(uri) + 1 :]

        async def read_file(self, value, **_):
            return self.path(value).read_text(encoding="utf-8")

        async def write_file(self, value=None, content=None, **kwargs):
            path = self.path(value or kwargs["uri"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(
                content if isinstance(content, bytes) else content.encode()
            )

        async def exists(self, value, **_):
            return self.path(value).exists()

        async def ls(self, value, *, offset=0, node_limit=100, **_):
            return [
                {"name": path.name}
                for path in sorted(self.path(value).iterdir())
                if path.is_dir()
            ][offset : offset + node_limit]

    @asynccontextmanager
    async def state_lock(*_):
        yield None

    files = Files()
    session = object.__new__(Session)
    session.session_id, session.ctx = sid, ctx
    session._session_uri, session._viking_fs = uri, files
    session._archives = ArchiveStore(files, ctx, uri)
    session._archive_meta_merge_lock = asyncio.Lock()
    session._state_lock = state_lock
    session._messages = []
    session._privacy_config_service = None
    session._tool_outputs = SimpleNamespace(externalize_group=AsyncMock())
    session._tool_output_externalization_config = None
    session._meta = SimpleNamespace(total_message_count=0)
    session._stats = SimpleNamespace(total_turns=0, total_tokens=0)
    session._rebuild_pending_tokens = AsyncMock()
    session._save_meta = AsyncMock()
    session._expiry_reporter = None
    state = SimpleNamespace(status="failed", commits=0)

    async def reload():
        try:
            text = await files.read_file(uri + "/messages.jsonl")
        except FileNotFoundError:
            text = ""
        session._messages = [
            Message.from_dict(json.loads(line)) for line in text.splitlines()
        ]
        return text

    session._reload = reload

    async def commit(*_, **__):
        state.commits += 1
        archive_uri = f"{uri}/history/archive_{state.commits:03d}"
        task = await tracker.create(
            "session_commit",
            resource_id=sid,
            account_id="haulbot",
            user_id="owner",
        )
        messages = list(session._messages)
        await session._write_phase1_marker(
            archive_uri,
            queue_message={
                "task_id": task.task_id,
                "session_id": sid,
                "session_uri": uri,
                "archive_uri": archive_uri,
            },
            original_messages=messages,
            archived_messages=messages,
            retained_messages=[],
            keep_recent_count=0,
            retention_mode=None,
            keep_recent_turn_count=0,
            retained_message_token_budget=0,
            min_raw_tail_steps=0,
        )
        await files.write_file(
            archive_uri + "/messages.jsonl",
            "".join(message.to_jsonl() + "\n" for message in messages).encode(),
        )
        await session._write_phase1_ready_marker(archive_uri)
        if state.status == "failed":
            await files.write_file(
                archive_uri + "/.failed.json", b'{"stage":"extract"}'
            )
            await tracker.fail(
                task.task_id,
                "Fixture extraction failed",
                account_id="haulbot",
                user_id="owner",
            )
        elif state.status == "completed":
            await files.write_file(
                archive_uri + "/.done", b'{"enable_working_memory":false}'
            )
            await tracker.complete(
                task.task_id, {}, account_id="haulbot", user_id="owner"
            )
        await files.write_file(uri + "/messages.jsonl", b"")
        session._messages = []
        return {
            "status": "accepted",
            "task_id": task.task_id,
            "archive_uri": archive_uri,
            "archived": True,
        }

    service = SimpleNamespace(
        sessions=SimpleNamespace(
            open=AsyncMock(return_value=session), commit_async=commit
        )
    )
    return SimpleNamespace(
        session=session, service=service, ctx=ctx, state=state, files=files, sid=sid
    )


def _ingest_payload(sid, source="fixture-fact"):
    return {
        "session_id": sid,
        "messages": [
            {
                "source_id": source,
                "role": "user",
                "parts": [{"type": "text", "text": source}],
            }
        ],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("archive_status", ["failed", "completed"])
@pytest.mark.parametrize("expire_tracker", [False, True])
async def test_managed_replay_proves_original_archive_after_lost_ack_and_tracker_restart(
    native_runtime, tmp_path, monkeypatch, archive_status, expire_tracker
):
    from openviking.server import haulbot_memory
    from openviking.service import task_tracker as tracker_module
    from openviking.service.task_store_sqlite import SQLiteTaskWorkStore
    from openviking.service.task_tracker import TaskTracker

    database_path = tmp_path / "native-tasks.db"
    tracker = TaskTracker(SQLiteTaskWorkStore(params={"path": str(database_path)}))
    await tracker.load()
    monkeypatch.setenv("HAULBOT_MANAGED_MEMORY", "1")
    fixture = _managed_session(tmp_path / "session", tracker)
    fixture.state.status = archive_status
    monkeypatch.setattr(haulbot_memory, "get_task_tracker", lambda: tracker)
    try:
        payload = _ingest_payload(fixture.sid)
        # Core loses this ACK; native work and its exact Phase 1 evidence remain durable.
        original = await haulbot_memory.dispatch(
            fixture.service, fixture.ctx, "ingest_turn", payload
        )
        fixture.state.status = "completed"
        unrelated = await haulbot_memory.dispatch(
            fixture.service,
            fixture.ctx,
            "ingest_turn",
            _ingest_payload(fixture.sid, "unrelated-turn"),
        )
        assert unrelated["archive_uri"] != original["archive_uri"]
        await tracker.close()
        tracker = TaskTracker(SQLiteTaskWorkStore(params={"path": str(database_path)}))
        await tracker.load()
        if expire_tracker:
            later = tracker_module.time.time() + tracker.TTL_FAILED + 10
            with monkeypatch.context() as clock_patch:
                clock_patch.setattr(tracker_module.time, "time", lambda: later)
                await tracker.delete_expired()
            assert not await tracker.list_tasks(account_id="haulbot", user_id="owner")
        fixture = _managed_session(tmp_path / "session", tracker)
        replay = await haulbot_memory.dispatch(
            fixture.service, fixture.ctx, "ingest_turn", payload
        )
        assert replay["status"] == archive_status
        assert replay["archive_uri"] == original["archive_uri"]
        assert replay["task_id"] == original["task_id"]
        assert replay["replayed"] is True
        raw = await fixture.files.read_file(original["archive_uri"] + "/messages.jsonl")
        assert replay["messages_sha256"] == hashlib.sha256(raw.encode()).hexdigest()
        assert fixture.state.commits == 0
    finally:
        await tracker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("archive_status", ["pending", "completed", "failed"])
@pytest.mark.parametrize("expire_tracker", [False, True])
async def test_managed_task_receipts_survive_restart_and_expiry_without_writes(
    native_runtime, tmp_path, monkeypatch, archive_status, expire_tracker
):
    from openviking.server import haulbot_memory
    from openviking.service import task_tracker as tracker_module
    from openviking.service.task_store_sqlite import SQLiteTaskWorkStore
    from openviking.service.task_tracker import TaskTracker

    database_path = tmp_path / "native-tasks.db"
    tracker = TaskTracker(SQLiteTaskWorkStore(params={"path": str(database_path)}))
    await tracker.load()
    monkeypatch.setenv("HAULBOT_MANAGED_MEMORY", "1")
    fixture = _managed_session(tmp_path / "session", tracker)
    fixture.state.status = archive_status
    try:
        original = await haulbot_memory.dispatch(
            fixture.service, fixture.ctx, "ingest_turn", _ingest_payload(fixture.sid)
        )
        fixture.state.status = "completed"
        unrelated = await haulbot_memory.dispatch(
            fixture.service,
            fixture.ctx,
            "ingest_turn",
            _ingest_payload(fixture.sid, "unrelated-turn"),
        )
        await tracker.close()
        tracker = TaskTracker(SQLiteTaskWorkStore(params={"path": str(database_path)}))
        await tracker.load()
        if expire_tracker:
            later = tracker_module.time.time() + tracker.TTL_FAILED + 10
            with monkeypatch.context() as clock_patch:
                clock_patch.setattr(tracker_module.time, "time", lambda: later)
                await tracker.delete_expired()
            assert (
                await tracker.get(
                    unrelated["task_id"], account_id="haulbot", user_id="owner"
                )
                is None
            )
            if archive_status != "pending":
                assert (
                    await tracker.get(
                        original["task_id"], account_id="haulbot", user_id="owner"
                    )
                    is None
                )
        fixture = _managed_session(tmp_path / "session", tracker)
        fixture.files.write_file = AsyncMock(wraps=fixture.files.write_file)
        monkeypatch.setattr(
            haulbot_memory,
            "get_task_tracker",
            MagicMock(side_effect=AssertionError("Receipts cannot depend on Task TTL")),
        )
        result = await haulbot_memory.dispatch(
            fixture.service,
            fixture.ctx,
            "tasks.receipts",
            {
                "session_id": fixture.sid,
                "task_ids": [unrelated["task_id"], original["task_id"]],
            },
        )
        assert result == [
            {
                "task_id": unrelated["task_id"],
                "session_id": fixture.sid,
                "archive_id": "archive_002",
                "status": "completed",
            },
            {
                "task_id": original["task_id"],
                "session_id": fixture.sid,
                "archive_id": "archive_001",
                "status": archive_status,
            },
        ]
        fixture.service.sessions.open.assert_awaited_once_with(
            fixture.sid, fixture.ctx, auto_create=False
        )
        fixture.files.write_file.assert_not_awaited()
        fixture.session._save_meta.assert_not_awaited()
        assert fixture.state.commits == 0
    finally:
        await tracker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("archive_status", ["pending", "completed", "failed"])
async def test_installed_task_checkpoint_reaches_native_receipts_without_reingestion(
    native_runtime, tmp_path, monkeypatch, database, archive_status
):
    from mcp.types import CallToolResult, TextContent
    from openviking.server import haulbot_memory
    from openviking.service import task_tracker as tracker_module
    from openviking.service.task_store_sqlite import SQLiteTaskWorkStore
    from openviking.service.task_tracker import TaskTracker

    from astrbot.core.agent.conversation_events import ConversationEventWriter
    from astrbot.core.memory.capture import event_messages, source_session_id
    from astrbot.core.memory.manager import MemoryManager

    store = database.conversation_store
    cid = (await store.create(umo="fixture", platform_id="fixture")).conversation_id
    sid = source_session_id(cid)
    writer = ConversationEventWriter(store, await store.read(cid))
    await writer.start_turn({"haulbot_memory": {"allowed": True}})
    turn_id = writer.turn_id
    await writer.append_message({"role": "user", "content": "An acknowledged fact."})
    await writer.finish_turn("completed")
    events = await store.events(cid)
    before = [event.model_dump() for event in events]
    database_path = tmp_path / "native-tasks.db"
    tracker = TaskTracker(SQLiteTaskWorkStore(params={"path": str(database_path)}))
    await tracker.load()
    monkeypatch.setenv("HAULBOT_MANAGED_MEMORY", "1")
    fixture = _managed_session(tmp_path / "native-session", tracker, sid=sid)
    fixture.state.status = archive_status
    try:
        original = await haulbot_memory.dispatch(
            fixture.service,
            fixture.ctx,
            "ingest_turn",
            {
                "session_id": sid,
                "messages": event_messages(events, turn_id, "completed"),
            },
        )
        await database.insert_preference_or_update(
            "haulbot_memory",
            cid,
            "delivery",
            {"cursor": writer.head_seq, "tasks": [original["task_id"]]},
        )
        await tracker.close()
        tracker = TaskTracker(SQLiteTaskWorkStore(params={"path": str(database_path)}))
        await tracker.load()
        later = tracker_module.time.time() + tracker.TTL_FAILED + 10
        with monkeypatch.context() as clock_patch:
            clock_patch.setattr(tracker_module.time, "time", lambda: later)
            await tracker.delete_expired()
        if archive_status != "pending":
            assert (
                await tracker.get(
                    original["task_id"], account_id="haulbot", user_id="owner"
                )
                is None
            )
        fixture = _managed_session(tmp_path / "native-session", tracker, sid=sid)
        fixture.service.sessions.get = AsyncMock(return_value=fixture.session)
        fixture.files.write_file = AsyncMock(wraps=fixture.files.write_file)
        calls = []

        async def native_bridge(name, arguments, timeout):
            assert name == "haulbot_manage"
            operation = arguments["operation"]
            assert operation in {"tasks.receipts", "sessions.archive"}
            calls.append(operation)
            result = await haulbot_memory.dispatch(
                fixture.service, fixture.ctx, operation, arguments["arguments"]
            )
            return CallToolResult(
                content=[TextContent(type="text", text=json.dumps(result))]
            )

        config = {"long_term_memory": {"enabled": True, "profile_id": "default"}}
        expected = {
            "cursor": writer.head_seq,
            "archives": []
            if archive_status == "completed"
            else [{"session_id": sid, "archive_id": "archive_001"}],
        }
        for _ in range(2):
            memory = MemoryManager(
                MagicMock(),
                SimpleNamespace(default_conf=config, confs={"default": config}),
                SimpleNamespace(inst_map={}, provider_insts=[]),
                database,
            )
            memory._state, memory._model = "ready", {"model": "fixture"}
            memory._client = SimpleNamespace(
                call_tool_with_reconnect=AsyncMock(side_effect=native_bridge)
            )
            await memory._deliver()
            assert (
                await database.get_preference("haulbot_memory", cid, "delivery")
            ).value == expected
            assert memory.status()["pending"] == int(archive_status == "pending")
            assert memory.status()["failed"] == int(archive_status == "failed")
        assert calls == ["tasks.receipts"] + ["sessions.archive"] * (
            0 if archive_status == "completed" else 2
        )
        assert [event.model_dump() for event in await store.events(cid)] == before
        fixture.files.write_file.assert_not_awaited()
        assert fixture.state.commits == 0
    finally:
        await tracker.close()


@pytest.mark.asyncio
async def test_managed_task_receipts_prove_recovery_owners_and_isolate_sessions(
    native_runtime, tmp_path, monkeypatch
):
    from openviking.server import haulbot_memory
    from openviking.service.task_store_sqlite import SQLiteTaskWorkStore
    from openviking.service.task_tracker import TaskTracker
    from openviking_cli.exceptions import FailedPreconditionError

    tracker = TaskTracker(
        SQLiteTaskWorkStore(params={"path": str(tmp_path / "tasks.db")})
    )
    await tracker.load()
    monkeypatch.setenv("HAULBOT_MANAGED_MEMORY", "1")
    fixture = _managed_session(tmp_path / "first", tracker)
    try:
        original = await haulbot_memory.dispatch(
            fixture.service, fixture.ctx, "ingest_turn", _ingest_payload(fixture.sid)
        )
        meta_uri = original["archive_uri"] + "/.meta.json"
        meta = json.loads(await fixture.files.read_file(meta_uri))
        meta["recovery"] = {
            "task_id": "recovery-task",
            "previous_task_id": "previous-recovery-task",
        }
        await fixture.files.write_file(meta_uri, json.dumps(meta))
        task_ids = [original["task_id"], "previous-recovery-task", "recovery-task"]
        result = await haulbot_memory.dispatch(
            fixture.service,
            fixture.ctx,
            "tasks.receipts",
            {"session_id": fixture.sid, "task_ids": task_ids},
        )
        assert result == [
            {
                "task_id": task_id,
                "session_id": fixture.sid,
                "archive_id": "archive_001",
                "status": "failed",
            }
            for task_id in task_ids
        ]
        other = _managed_session(tmp_path / "second", tracker, sid="hb-" + "b" * 32)
        await haulbot_memory.dispatch(
            other.service, other.ctx, "ingest_turn", _ingest_payload(other.sid)
        )
        with pytest.raises(FailedPreconditionError):
            await haulbot_memory.dispatch(
                other.service,
                other.ctx,
                "tasks.receipts",
                {"session_id": other.sid, "task_ids": [original["task_id"]]},
            )
    finally:
        await tracker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid",
    [
        "unknown_task",
        "multiple_archives",
        "missing_phase1",
        "not_ready",
        "missing_checksum",
        "missing_messages",
        "corrupt_messages",
        "raw_mismatch",
        "wrong_ids",
        "wrong_session",
        "wrong_archive",
    ],
)
async def test_managed_task_receipts_reject_unproven_or_ambiguous_archives(
    native_runtime, tmp_path, monkeypatch, invalid
):
    from openviking.server import haulbot_memory
    from openviking.service.task_store_sqlite import SQLiteTaskWorkStore
    from openviking.service.task_tracker import TaskTracker
    from openviking_cli.exceptions import FailedPreconditionError

    tracker = TaskTracker(
        SQLiteTaskWorkStore(params={"path": str(tmp_path / "tasks.db")})
    )
    await tracker.load()
    monkeypatch.setenv("HAULBOT_MANAGED_MEMORY", "1")
    fixture = _managed_session(tmp_path / "session", tracker)
    try:
        original = await haulbot_memory.dispatch(
            fixture.service, fixture.ctx, "ingest_turn", _ingest_payload(fixture.sid)
        )
        archive_uri = original["archive_uri"]
        task_id = original["task_id"]
        if invalid == "unknown_task":
            task_id = "unknown-task"
        elif invalid == "missing_messages":
            fixture.files.path(archive_uri + "/messages.jsonl").unlink()
        elif invalid == "raw_mismatch":
            await fixture.files.write_file(archive_uri + "/messages.jsonl", b"")
        else:
            if invalid == "multiple_archives":
                duplicate = await haulbot_memory.dispatch(
                    fixture.service,
                    fixture.ctx,
                    "ingest_turn",
                    _ingest_payload(fixture.sid, "duplicate-task"),
                )
                archive_uri = duplicate["archive_uri"]
            meta_uri = archive_uri + "/.meta.json"
            meta = json.loads(await fixture.files.read_file(meta_uri))
            if invalid == "missing_phase1":
                meta.pop("phase1")
            elif invalid == "not_ready":
                meta["phase1"]["status"] = "preparing"
            elif invalid == "missing_checksum":
                meta["phase1"].pop("messages_sha256")
            elif invalid == "wrong_ids":
                meta["phase1"]["archived_message_ids"] = ["different-message"]
            elif invalid == "wrong_session":
                meta["phase1"]["queue_message"]["session_id"] = "hb-" + "b" * 32
            elif invalid == "wrong_archive":
                meta["phase1"]["queue_message"]["archive_uri"] = archive_uri + "0"
            elif invalid == "corrupt_messages":
                raw = b"not-json\n"
                await fixture.files.write_file(archive_uri + "/messages.jsonl", raw)
                meta["phase1"]["messages_sha256"] = hashlib.sha256(raw).hexdigest()
            else:
                meta["phase1"]["queue_message"]["task_id"] = task_id
            await fixture.files.write_file(meta_uri, json.dumps(meta))
        fixture.files.write_file = AsyncMock(wraps=fixture.files.write_file)
        with pytest.raises(FailedPreconditionError):
            await haulbot_memory.dispatch(
                fixture.service,
                fixture.ctx,
                "tasks.receipts",
                {"session_id": fixture.sid, "task_ids": [task_id]},
            )
        fixture.files.write_file.assert_not_awaited()
    finally:
        await tracker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "task_ids", [None, [], [""], [" "], [1], ["x" * 129], ["task"] * 1001]
)
async def test_managed_task_receipts_validate_task_ids_before_opening_session(
    native_runtime, monkeypatch, task_ids
):
    from openviking.server.haulbot_memory import dispatch
    from openviking_cli.exceptions import InvalidArgumentError

    monkeypatch.setenv("HAULBOT_MANAGED_MEMORY", "1")
    sessions = SimpleNamespace(open=AsyncMock())
    with pytest.raises(InvalidArgumentError):
        await dispatch(
            SimpleNamespace(sessions=sessions),
            SimpleNamespace(user=SimpleNamespace(user_id="owner")),
            "tasks.receipts",
            {"session_id": "hb-" + "a" * 32, "task_ids": task_ids},
        )
    sessions.open.assert_not_awaited()


@pytest.mark.asyncio
async def test_managed_task_receipts_require_owner_and_retained_source_session(
    native_runtime, monkeypatch
):
    from openviking.server.haulbot_memory import dispatch
    from openviking_cli.exceptions import (
        FailedPreconditionError,
        InvalidArgumentError,
        NotFoundError,
        PermissionDeniedError,
    )

    monkeypatch.setenv("HAULBOT_MANAGED_MEMORY", "1")
    sid = "hb-" + "a" * 32
    sessions = SimpleNamespace(
        open=AsyncMock(side_effect=NotFoundError(sid, "session"))
    )
    service = SimpleNamespace(sessions=sessions)
    ctx = SimpleNamespace(user=SimpleNamespace(user_id="other"))
    arguments = {"session_id": sid, "task_ids": ["retained-task"]}
    with pytest.raises(PermissionDeniedError):
        await dispatch(service, ctx, "tasks.receipts", arguments)
    sessions.open.assert_not_awaited()
    ctx.user.user_id = "owner"
    with pytest.raises(InvalidArgumentError):
        await dispatch(
            service, ctx, "tasks.receipts", {**arguments, "session_id": "other"}
        )
    sessions.open.assert_not_awaited()
    with pytest.raises(FailedPreconditionError):
        await dispatch(service, ctx, "tasks.receipts", arguments)
    sessions.open.assert_awaited_once_with(sid, ctx, auto_create=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid", ["missing_phase1", "wrong_ids", "raw_mismatch", "multiple_archives"]
)
async def test_managed_replay_rejects_unproven_or_multiple_archive_receipts(
    native_runtime, tmp_path, monkeypatch, invalid
):
    from openviking.server import haulbot_memory
    from openviking.service.task_store_sqlite import SQLiteTaskWorkStore
    from openviking.service.task_tracker import TaskTracker
    from openviking_cli.exceptions import FailedPreconditionError

    tracker = TaskTracker(
        SQLiteTaskWorkStore(params={"path": str(tmp_path / "tasks.db")})
    )
    await tracker.load()
    monkeypatch.setattr(haulbot_memory, "get_task_tracker", lambda: tracker)
    monkeypatch.setenv("HAULBOT_MANAGED_MEMORY", "1")
    fixture = _managed_session(tmp_path / "session", tracker)
    payload = _ingest_payload(fixture.sid)
    try:
        original = await haulbot_memory.dispatch(
            fixture.service, fixture.ctx, "ingest_turn", payload
        )
        if invalid == "multiple_archives":
            other = _ingest_payload(fixture.sid, "other-archive")
            await haulbot_memory.dispatch(
                fixture.service, fixture.ctx, "ingest_turn", other
            )
            payload["messages"].extend(other["messages"])
        elif invalid == "raw_mismatch":
            await fixture.files.write_file(
                original["archive_uri"] + "/messages.jsonl", b""
            )
        else:
            meta_uri = original["archive_uri"] + "/.meta.json"
            meta = json.loads(await fixture.files.read_file(meta_uri))
            if invalid == "missing_phase1":
                meta.pop("phase1")
            else:
                meta["phase1"]["archived_message_ids"] = ["different-source-id"]
            await fixture.files.write_file(meta_uri, json.dumps(meta).encode())
        with pytest.raises(FailedPreconditionError):
            await haulbot_memory.dispatch(
                fixture.service, fixture.ctx, "ingest_turn", payload
            )
    finally:
        await tracker.close()
