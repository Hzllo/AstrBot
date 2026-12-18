"""Remote OpenViking identity, connection, recall limits and delivery contracts."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from mcp.types import CallToolResult, TextContent

from astrbot.core.memory import agent as agent_module
from astrbot.core.memory import identity as identity_module
from astrbot.core.memory import manager as manager_module
from astrbot.core.memory.agent import apply_memory
from astrbot.core.memory.capture import source_session_id
from astrbot.core.memory.identity import (
    MEMORY_IDENTITY_PREF_KEY,
    MemoryIdentityStore,
    delivery_owner,
    parse_memory_identity,
)
from astrbot.core.memory.manager import MemoryManager, MemoryOperationError

ENDPOINT = "https://memory.test"
SECTION = {
    "available": True,
    "endpoint": ENDPOINT + "/",
    "account": "haulgo-test",
    "userId": "tms-7",
    "apiKey": "key-v1",
    "version": 1,
    "contributeToTeam": True,
    "canWithdrawTeam": False,
}


class Prefs:
    def __init__(self):
        self.values = {}

    async def global_get(self, key, default=None):
        return self.values.get(key, default)

    async def global_put(self, key, value):
        self.values[key] = value

    async def global_remove(self, key):
        self.values.pop(key, None)


class FakeMCP:
    connections = []

    def __init__(self):
        self.tools = []
        self.cleaned = False

    async def connect_to_server(self, config, name):
        FakeMCP.connections.append(config)

    async def list_tools_and_save(self):
        self.tools = [SimpleNamespace(name=name) for name in ("search", "read")]

    async def cleanup(self):
        self.cleaned = True


class Remote:
    """A minimal official OpenViking HTTP surface."""

    def __init__(self):
        self.requests = []
        self.user = "tms-7"
        self.healthy = True
        self.archive_status = "pending"
        self.fail_commit = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        self.requests.append((request.method, request.url.path, body, request))
        path = request.url.path
        if path == "/health":
            if not self.healthy:
                return httpx.Response(503)
            return httpx.Response(200, json={"healthy": True, "version": "0.5.8"})
        if path == "/api/v1/system/status":
            return ok({"user": self.user})
        if path.endswith("/messages/batch"):
            return ok({"added": len(body["messages"])})
        if path.endswith("/commit"):
            if self.fail_commit:
                raise httpx.ConnectError("lost")
            sid = path.split("/")[4]
            return ok(
                {
                    "status": "accepted",
                    "task_id": "task",
                    "archive_uri": f"viking://user/{self.user}/sessions/{sid}/history/archive_001",
                }
            )
        if path.endswith("/retry"):
            return ok({"status": "accepted", "task_id": "retry"})
        if "/archives/" in path:
            return ok(
                {
                    "archive_id": path.rsplit("/", 1)[-1],
                    "status": self.archive_status,
                    "messages_sha256": "a" * 64,
                }
            )
        return httpx.Response(
            409,
            json={
                "status": "error",
                "error": {"code": "CONFLICT", "message": "secret"},
            },
        )


def owner(user_id="7", **changes):
    return delivery_owner(parse_memory_identity(user_id, {**SECTION, **changes}))


def ok(result):
    return httpx.Response(200, json={"status": "ok", "result": result})


@pytest.fixture
def prefs(monkeypatch):
    store = Prefs()
    monkeypatch.setattr(identity_module, "sp", store)
    return store


@pytest.fixture
def remote(monkeypatch):
    server = Remote()
    real = httpx.AsyncClient
    monkeypatch.setattr(
        manager_module.httpx,
        "AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(server), **kwargs),
    )
    FakeMCP.connections = []
    monkeypatch.setattr(manager_module, "MCPClient", FakeMCP)
    return server


def make_manager(db=None):
    config = SimpleNamespace(default_conf={})
    memory = MemoryManager(MagicMock(), config, None, db or MagicMock())
    memory._tools = [SimpleNamespace(name="haulbot_memory_search", active=False)]
    return memory


def event(kind, seq, payload, eid=None):
    from datetime import UTC, datetime

    return SimpleNamespace(
        type=kind,
        seq=seq,
        payload=payload,
        event_id=eid or str(seq),
        created_at=datetime(2026, 12, 14, tzinfo=UTC),
    )


def turn(eid, seq, owner, text, *, allowed=True):
    permission = {"allowed": allowed, "owner": owner}
    return [
        event("turn.started", seq, {"trigger": {"haulbot_memory": permission}}, eid),
        event(
            "message.appended",
            seq + 1,
            {"turn_id": eid, "message": {"role": "user", "content": text}},
        ),
        event("turn.finished", seq + 2, {"turn_id": eid, "status": "completed"}),
    ]


def delivery_db(state, events):
    db = MagicMock()
    record = SimpleNamespace(scope_id="cid", value=state)
    db.get_preferences = AsyncMock(side_effect=lambda **_: [record])

    async def save(scope, cid, key, value):
        record.value = json.loads(json.dumps(value))

    db.insert_preference_or_update = AsyncMock(side_effect=save)
    db.conversation_store.events = AsyncMock(
        side_effect=lambda cid, after_seq, limit: [
            row for row in events if row.seq > after_seq
        ]
    )
    return db, record


def test_bootstrap_memory_section_is_validated_at_the_trust_boundary():
    record = parse_memory_identity("7", SECTION)
    assert record == {
        "userId": "7",
        "endpoint": ENDPOINT,
        "account": "haulgo-test",
        "ovUserId": "tms-7",
        "apiKey": "key-v1",
        "version": "1",
        "contributeToTeam": True,
        "canWithdrawTeam": False,
    }
    for broken in (
        {"available": False},
        {"endpoint": "ftp://memory.test"},
        {"endpoint": "https://user:pass@memory.test"},
        {"userId": "../owner"},
        {"apiKey": ""},
        {"version": None},
    ):
        assert parse_memory_identity("7", {**SECTION, **broken}) is None


@pytest.mark.asyncio
async def test_same_version_refreshes_display_flags_without_new_connection(prefs):
    store = MemoryIdentityStore(make_manager())
    await store.apply(parse_memory_identity("7", SECTION))
    rotated = {**SECTION, "apiKey": "key-other", "contributeToTeam": False}
    await store.apply(parse_memory_identity("7", rotated))
    saved = await store.saved()
    # Only memory.version decides whether the key and connection change.
    assert saved["apiKey"] == "key-v1"
    assert (saved["contributeToTeam"], saved["canWithdrawTeam"]) == (False, False)

    await store.apply(parse_memory_identity("7", {**rotated, "version": 2}))
    assert (await store.saved())["apiKey"] == "key-other"
    # Same version on a new endpoint or account replaces the whole connection.
    for change in ({"endpoint": "https://memory-2.test"}, {"account": "haulgo-2"}):
        moved = {**rotated, "version": 2, "apiKey": "key-moved", **change}
        await store.apply(parse_memory_identity("7", moved))
        saved = await store.saved()
        assert saved["apiKey"] == "key-moved"
        assert {name: saved[name] for name in change} == change
    await store.apply(parse_memory_identity("8", {**SECTION, "userId": "tms-8"}))
    assert (await store.saved())["ovUserId"] == "tms-8"
    await store.clear()
    assert MEMORY_IDENTITY_PREF_KEY not in prefs.values


@pytest.mark.asyncio
async def test_cycle_states_and_reconnect_on_version_endpoint_or_account_change(
    prefs, remote
):
    memory = make_manager()
    memory._deliver = AsyncMock()
    await memory._cycle()
    assert memory.status()["state"] == "no_identity"
    assert memory._tools[0].active is False

    await memory.identity.apply(parse_memory_identity("7", SECTION))
    await memory._cycle()
    status = memory.status()
    assert status["state"] == "ready" and memory._tools[0].active is True
    assert status["runtime_version"] == "0.5.8"
    assert status["endpoint"] == ENDPOINT and "apiKey" not in json.dumps(status)
    health, keyed = remote.requests[0][3], remote.requests[1][3]
    assert "X-API-Key" not in health.headers
    assert keyed.headers["X-API-Key"] == "key-v1"
    assert FakeMCP.connections[0]["url"] == ENDPOINT + "/mcp"
    assert FakeMCP.connections[0]["type"] == "streamable_http"
    assert FakeMCP.connections[0]["headers"] == {"X-API-Key": "key-v1"}

    await memory.identity.apply(
        parse_memory_identity("7", {**SECTION, "canWithdrawTeam": True})
    )
    await memory._cycle()
    assert len(FakeMCP.connections) == 1

    await memory.identity.apply(
        parse_memory_identity("7", {**SECTION, "version": 2, "apiKey": "key-v2"})
    )
    await memory._cycle()
    assert len(FakeMCP.connections) == 2
    assert FakeMCP.connections[1]["headers"] == {"X-API-Key": "key-v2"}

    # Same version, new endpoint or account: reconnect and recheck the key's user.
    base = {**SECTION, "version": 2, "apiKey": "key-v2"}
    for change in (
        {"endpoint": "https://memory-2.test"},
        {"endpoint": "https://memory-2.test", "account": "haulgo-other"},
    ):
        remote.requests.clear()
        await memory.identity.apply(parse_memory_identity("7", {**base, **change}))
        await memory._cycle()
        assert FakeMCP.connections[-1]["url"] == change["endpoint"] + "/mcp"
        assert [path for _, path, *_ in remote.requests] == [
            "/health",
            "/api/v1/system/status",
        ]
        assert str(remote.requests[0][3].url).startswith(change["endpoint"])
        assert memory.status()["account"] == change.get("account", "haulgo-test")
    assert len(FakeMCP.connections) == 4

    # A stale local switch is ignored; only the bootstrap identity turns memory off.
    memory.config_manager.default_conf["long_term_memory"] = {"enabled": False}
    await memory._cycle()
    assert memory.status()["state"] == "ready" and memory._client is not None
    await memory.identity.clear()
    await memory._cycle()
    assert memory.status()["state"] == "no_identity" and memory._client is None
    await memory.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["health", "foreign_key"])
async def test_failed_health_check_marks_memory_unreachable(prefs, remote, failure):
    memory = make_manager()
    await memory.identity.apply(parse_memory_identity("7", SECTION))
    if failure == "health":
        remote.healthy = False
    else:
        remote.user = "tms-other"
    task = asyncio.create_task(memory._run())
    for _ in range(100):
        await asyncio.sleep(0.01)
        if memory.status()["state"] == "unreachable":
            break
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert memory.status()["state"] == "unreachable"
    assert memory._tools[0].active is False
    assert "key-v1" not in (memory.status()["last_error"] or "")
    await memory.close()


@pytest.mark.asyncio
async def test_api_errors_keep_the_code_without_remote_details(prefs, remote):
    memory = make_manager()
    memory._deliver = AsyncMock()
    await memory.identity.apply(parse_memory_identity("7", SECTION))
    await memory._cycle()
    with pytest.raises(MemoryOperationError, match="Reload") as error:
        await memory.api("POST", "/api/v1/unknown")
    assert error.value.code == "CONFLICT" and "secret" not in str(error.value)
    await memory.close()


def ready_manager(client):
    memory = make_manager()
    memory._state = "ready"
    memory._http = MagicMock()
    memory._identity = {
        "userId": "7",
        "ovUserId": "tms-7",
        "apiKey": "k",
        "endpoint": "https://memory.test",
        "account": "test",
    }
    memory._client = client
    return memory


@pytest.mark.asyncio
async def test_slow_recall_is_released_and_repeated_failures_open_the_breaker(
    monkeypatch,
):
    release = asyncio.Event()

    async def slow(name, arguments, timeout):
        await release.wait()

    client = SimpleNamespace(call_tool_with_reconnect=AsyncMock(side_effect=slow))
    memory = ready_manager(client)
    monkeypatch.setattr(agent_module, "RECALL_TIMEOUT_SECONDS", 0.05)
    extras = {}
    event = SimpleNamespace(get_extra=extras.get, set_extra=extras.__setitem__)
    for _ in range(3):
        req = SimpleNamespace(
            prompt="query", extra_user_content_parts=[], func_tool=None
        )
        async with asyncio.timeout(1):
            await apply_memory(event, req, SimpleNamespace(memory_manager=memory))
        assert req.extra_user_content_parts == []
    assert client.call_tool_with_reconnect.await_count == 3
    # The breaker now skips recall without touching the remote service.
    with pytest.raises(ValueError, match="paused"):
        await memory.raw_tool("search", {"query": "q"})
    assert client.call_tool_with_reconnect.await_count == 3

    memory._breaker_until = 0.0
    client.call_tool_with_reconnect = AsyncMock(
        return_value=CallToolResult(content=[TextContent(type="text", text="ok")])
    )
    await memory.raw_tool("search", {"query": "q"})
    assert memory._failures == 0


@pytest.mark.asyncio
async def test_delivery_uses_official_session_api_for_the_owning_account(prefs, remote):
    events = (
        turn("mine", 1, owner(), "remember this")
        + turn("off", 4, owner(), "never export", allowed=False)
        + turn("theirs", 7, owner("8"), "other account")
    )
    db, record = delivery_db({"cursor": 0, "archives": []}, events)
    memory = make_manager(db)
    await memory.identity.apply(parse_memory_identity("7", SECTION))
    await memory._cycle()

    sid = source_session_id("cid")
    calls = [(method, path) for method, path, *_ in remote.requests[2:]]
    assert calls == [
        ("POST", f"/api/v1/sessions/{sid}/messages/batch"),
        ("POST", f"/api/v1/sessions/{sid}/commit"),
        ("GET", f"/api/v1/sessions/{sid}/archives/archive_001"),
    ]
    batch = remote.requests[2][2]["messages"]
    assert [message["source_message_ids"] for message in batch] == [["2"]]
    assert batch[0]["parts"] == [{"type": "text", "text": "remember this"}]
    assert remote.requests[3][2] == {"keep_recent_count": 0}
    assert record.value == {
        "cursor": 9,
        "archives": [{"session_id": sid, "archive_id": "archive_001", "retries": 0}],
        "owner": owner(),
        "uncommitted": False,
    }
    assert memory.status()["pending"] == 1

    remote.archive_status = "failed"
    remote.requests.clear()
    await memory._deliver(memory._identity)
    assert remote.requests[-1][1].endswith("/archives/archive_001/retry")
    assert remote.requests[-1][2] == {"expected_messages_sha256": "a" * 64}
    assert record.value["archives"][0]["retries"] == 1
    await memory.close()


@pytest.mark.asyncio
async def test_lost_commit_is_retried_without_resending_messages(prefs, remote):
    db, record = delivery_db({"cursor": 0, "archives": []}, turn("t", 1, owner(), "x"))
    memory = make_manager(db)
    await memory.identity.apply(parse_memory_identity("7", SECTION))
    remote.fail_commit = True
    await memory._cycle()
    assert record.value["cursor"] == 3 and record.value["uncommitted"] is True

    remote.fail_commit = False
    remote.requests.clear()
    await memory._deliver(memory._identity)
    paths = [path for _, path, *_ in remote.requests]
    assert not any(path.endswith("/messages/batch") for path in paths)
    assert any(path.endswith("/commit") for path in paths)
    assert record.value["uncommitted"] is False
    await memory.close()


@pytest.mark.asyncio
async def test_switching_accounts_discards_the_previous_accounts_pending_work(
    prefs, remote
):
    stale = {"session_id": "old", "archive_id": "archive_009", "retries": 0}
    db, record = delivery_db(
        {"cursor": 0, "archives": [stale], "owner": owner()},
        turn("old", 1, owner(), "previous account"),
    )
    memory = make_manager(db)
    await memory.identity.apply(
        parse_memory_identity("8", {**SECTION, "userId": "tms-8"})
    )
    remote.user = "tms-8"
    await memory._cycle()
    assert [path for _, path, *_ in remote.requests[2:]] == []
    assert record.value == {
        "cursor": 3,
        "archives": [],
        "owner": owner("8", userId="tms-8"),
    }
    await memory.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", [{"endpoint": "https://memory-2.test"}, {"account": "haulgo-other"}]
)
async def test_switching_endpoint_or_account_drops_pending_work_of_the_old_one(
    prefs, remote, change
):
    stale = {"session_id": "old", "archive_id": "archive_009", "retries": 0}
    db, record = delivery_db(
        {"cursor": 0, "archives": [stale], "owner": owner(), "uncommitted": True},
        turn("old", 1, owner(), "previous connection"),
    )
    memory = make_manager(db)
    await memory.identity.apply(parse_memory_identity("7", {**SECTION, **change}))
    await memory._cycle()
    # Health and the key's status check only: no batch, commit or archive call.
    assert [path for _, path, *_ in remote.requests] == [
        "/health",
        "/api/v1/system/status",
    ]
    assert record.value == {"cursor": 3, "archives": [], "owner": owner(**change)}
    await memory.close()


@pytest.mark.asyncio
async def test_stop_drains_inflight_calls_before_closing_the_connection():
    release = asyncio.Event()
    entered = asyncio.Event()

    async def call(name, arguments, timeout):
        entered.set()
        await release.wait()
        return CallToolResult(content=[TextContent(type="text", text="ok")])

    client = SimpleNamespace(
        call_tool_with_reconnect=call, cleanup=AsyncMock(), tools=[]
    )
    memory = ready_manager(client)
    memory._http = SimpleNamespace(aclose=AsyncMock())
    pending = asyncio.create_task(memory.raw_tool("read", {"uri": "u"}))
    await entered.wait()
    stopping = asyncio.create_task(memory._stop())
    await asyncio.sleep(0)
    assert not stopping.done()
    with pytest.raises(ValueError):
        await memory.raw_tool("read", {"uri": "u"})
    release.set()
    await asyncio.gather(pending, stopping)
    client.cleanup.assert_awaited_once()
    assert memory._client is None and memory._http is None


@pytest.mark.asyncio
async def test_reconnect_refuses_page_and_recall_until_the_new_key_is_verified(
    prefs, remote
):
    memory = make_manager()
    memory._deliver = AsyncMock()
    await memory.identity.apply(parse_memory_identity("7", SECTION))
    await memory._cycle()
    assert await memory.api("GET", "/api/v1/system/status") == {"user": "tms-7"}

    verifying, release = asyncio.Event(), asyncio.Event()
    request = memory._request

    async def slow_request(method, path, **kwargs):
        if path == "/api/v1/system/status" and not release.is_set():
            verifying.set()
            await release.wait()
        return await request(method, path, **kwargs)

    memory._request = slow_request
    await memory.identity.apply(
        parse_memory_identity("7", {**SECTION, "endpoint": "https://memory-2.test"})
    )
    cycle = asyncio.create_task(memory._cycle())
    await verifying.wait()
    for call in (
        memory.api("GET", "/api/v1/fs/ls"),
        memory.api("POST", "/api/v1/fs/write", json={}),
        memory.api("DELETE", "/api/v1/fs"),
        memory.raw_tool("search", {"query": "q"}),
    ):
        with pytest.raises(ValueError, match="unavailable"):
            await call
    release.set()
    await cycle
    assert await memory.api("GET", "/api/v1/system/status") == {"user": "tms-7"}
    await memory.close()


@pytest.mark.asyncio
async def test_switching_accounts_mid_cycle_never_uses_the_previous_identity(
    prefs, remote
):
    db = MagicMock()
    db.insert_preference_or_update = AsyncMock()
    memory = make_manager(db)
    memory._client = None
    blocked, release = asyncio.Event(), asyncio.Event()
    delivered = []

    async def deliver(identity):
        delivered.append(identity["ovUserId"])
        if identity["ovUserId"] == "tms-7":
            blocked.set()
            await release.wait()
            # The previous round must not move delivery state of any identity.
            await memory._save_delivery("cid", {"cursor": 9, "archives": []})

    memory._deliver = deliver
    await memory.identity.apply(parse_memory_identity("7", SECTION))
    runner = asyncio.create_task(memory._run())
    await asyncio.wait_for(blocked.wait(), 1)
    assert memory.status()["user_root"] == "viking://user/tms-7"

    # Another employee signs in while the previous round is still running.
    await memory.identity.apply(
        parse_memory_identity("8", {**SECTION, "userId": "tms-8", "apiKey": "key-8"})
    )
    status = memory.status()
    assert status["state"] == "no_identity" and status["user_root"] is None
    with pytest.raises(ValueError):
        memory.user_root
    for call in (
        memory.api("GET", "/api/v1/fs/ls"),
        memory.api("POST", "/api/v1/content/write", json={}),
        memory.raw_tool("search", {"query": "q"}),
    ):
        with pytest.raises(ValueError, match="unavailable"):
            await call
    req = SimpleNamespace(prompt="query", extra_user_content_parts=[], func_tool=None)
    extras = {}
    event = SimpleNamespace(get_extra=extras.get, set_extra=extras.__setitem__)
    await apply_memory(event, req, SimpleNamespace(memory_manager=memory))
    assert req.extra_user_content_parts == []

    # The old round finishes; its outcome is dropped and the new identity is
    # handled at once instead of after the next idle interval.
    remote.user = "tms-8"
    ready = asyncio.Event()
    set_state = memory._set_state

    def track(state, error=""):
        set_state(state, error)
        if state == "ready":
            ready.set()

    memory._set_state = track
    release.set()
    # Well under the 5-second idle interval: the wake sent mid-round is not lost.
    await asyncio.wait_for(ready.wait(), 1)
    assert memory.status()["user_root"] == "viking://user/tms-8"
    assert delivered[:2] == ["tms-7", "tms-8"]
    db.insert_preference_or_update.assert_not_awaited()
    keyed = [r for r in remote.requests if r[1] == "/api/v1/system/status"]
    assert keyed[-1][3].headers["X-API-Key"] == "key-8"
    runner.cancel()
    await asyncio.gather(runner, return_exceptions=True)
    await memory.close()


@pytest.mark.asyncio
async def test_signing_out_mid_cycle_drops_the_identity_at_once(prefs, remote):
    memory = make_manager()
    blocked, release = asyncio.Event(), asyncio.Event()

    async def deliver(identity):
        blocked.set()
        await release.wait()

    memory._deliver = deliver
    await memory.identity.apply(parse_memory_identity("7", SECTION))
    cycle = asyncio.create_task(memory._cycle())
    await asyncio.wait_for(blocked.wait(), 1)
    await memory.identity.clear()
    assert memory.status()["state"] == "no_identity"
    assert memory.status()["user_root"] is None
    release.set()
    await cycle
    # The finished round does not mark the signed-out identity ready again.
    assert memory.status()["state"] == "no_identity"
    await memory.close()


@pytest.mark.asyncio
async def test_refreshing_display_flags_keeps_the_connection(prefs, remote):
    memory = make_manager()
    memory._deliver = AsyncMock()
    await memory.identity.apply(parse_memory_identity("7", SECTION))
    await memory._cycle()
    await memory.identity.apply(
        parse_memory_identity("7", {**SECTION, "canWithdrawTeam": True})
    )
    assert memory.status()["state"] == "ready"
    assert memory.status()["user_root"] == "viking://user/tms-7"
    await memory.close()
