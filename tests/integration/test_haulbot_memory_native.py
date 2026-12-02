"""Native Session durability checks against a prepared desktop memory runtime."""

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
