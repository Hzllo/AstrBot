"""Connect HaulBot to the account's remote OpenViking memory service."""

from __future__ import annotations

import asyncio
import re
import secrets
import time
from contextlib import suppress
from datetime import timedelta
from typing import TYPE_CHECKING

import httpx

from astrbot.core import logger
from astrbot.core.agent.mcp_client import MCPClient

from .capture import event_messages, source_session_id
from .identity import CONNECTION_FIELDS, MemoryIdentityStore, delivery_owner

_RPC_CAPACITY = 4
_CYCLE_SECONDS = 5
_HEALTH_INTERVAL_SECONDS = 30
_REQUEST_TIMEOUT_SECONDS = 15
_BREAKER_FAILURES = 3
_BREAKER_SECONDS = 60
_ARCHIVE_RETRIES = 3
# The official batch endpoint accepts at most 100 messages per request.
_BATCH_MESSAGES = 100

if TYPE_CHECKING:
    from astrbot.core.agent.conversation_events import ConversationEventWriter


class MemoryOperationError(ValueError):
    """A safe native failure code that the Dashboard may map to an HTTP status."""

    def __init__(self, code: str) -> None:
        messages = {
            "INVALID_ARGUMENT": "The memory request is invalid.",
            "PERMISSION_DENIED": "This memory operation is not permitted.",
            "NOT_FOUND": "The requested memory item was not found.",
            "CONFLICT": "The memory content changed. Reload it before saving.",
            "FAILED_PRECONDITION": "The memory operation requires a ready configuration.",
            "RESOURCE_EXHAUSTED": "The memory resource limit was reached.",
        }
        self.code = code if code in messages else "MEMORY_OPERATION_FAILED"
        super().__init__(
            messages.get(code, "The memory operation failed; inspect its task status.")
        )


class MemoryManager:
    """Manage optional memory without changing chat or knowledge-base ownership.

    Whether memory is on comes only from the bootstrap (``memory.available``).
    States: ``no_identity`` (no key from the bootstrap or the first check is
    still running), ``unreachable`` (the remote service failed its health
    check) and ``ready``.
    """

    def __init__(self, context, config_manager, provider_manager, db) -> None:
        self.context = context
        self.config_manager = config_manager
        self.provider_manager = provider_manager
        self.db = db
        self.identity = MemoryIdentityStore(self)
        self._client: MCPClient | None = None
        self._http: httpx.AsyncClient | None = None
        self._identity: dict | None = None
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._closed = False
        self._calls = asyncio.Semaphore(_RPC_CAPACITY)
        self._stop_lock = asyncio.Lock()
        self._stopping = False
        self._state = "no_identity"
        self._error = ""
        self._remote_version: str | None = None
        self._next_health = 0.0
        self._failures = 0
        self._breaker_until = 0.0
        self._run_id = secrets.token_hex(12)
        self._pending = 0
        self._failed = 0
        # Bumped whenever the identity changes; a cycle started under an older
        # generation may finish but never writes its outcome back.
        self._generation = 0
        self._round = 0

    def status(self) -> dict:
        identity = self._identity or {}
        return {
            "state": self._state,
            "pending": self._pending,
            "failed": self._failed,
            "last_error": self._error or None,
            "endpoint": identity.get("endpoint"),
            "account": identity.get("account"),
            "user_root": self.user_root if identity else None,
            "runtime_version": self._remote_version,
        }

    @property
    def tms_user_id(self) -> str | None:
        """TMS user of the current identity, or None when there is none."""
        return (self._identity or {}).get("userId")

    @property
    def user_root(self) -> str:
        """The current OpenViking user's namespace, such as ``viking://user/tms-1``."""
        identity = self._identity
        if not identity:
            raise ValueError("Long-term memory is disabled or unavailable")
        return f"viking://user/{identity['ovUserId']}"

    @property
    def owner(self) -> str:
        """Opaque owner of the current connection, as recorded by :func:`delivery_owner`."""
        identity = self._identity
        if not identity:
            raise ValueError("Long-term memory is disabled or unavailable")
        return delivery_owner(identity)

    async def initialize(self) -> None:
        from .agent import MemoryTool

        tools = [MemoryTool(operation) for operation in ("search", "read", "remember")]
        self.context.add_llm_tools(*tools)
        self._tools = tools
        self._task = asyncio.create_task(self._run(), name="haulbot-memory")

    def wake(self) -> None:
        """Re-evaluate the identity now instead of at the next cycle."""
        self._wake.set()

    def invalidate(self) -> None:
        """Drop the current identity at once because another account takes over.

        Page, search, recall and delivery calls are refused from this point until
        the background cycle verifies the new identity; nothing falls back to the
        previous key or user root.
        """
        self._generation += 1
        self._identity = None
        self._stopping = True
        self._remote_version = None
        self._pending = self._failed = 0
        self._set_state("no_identity")
        self._wake.set()

    def _stale(self) -> bool:
        return self._round != self._generation

    def _set_state(self, state: str, error: str = "") -> None:
        self._state = state
        self._error = error
        for tool in getattr(self, "_tools", []):
            tool.active = state == "ready"

    async def capture_permission(
        self,
        writer: ConversationEventWriter | None,
        *,
        owner: str | None,
        prompt: str | None = None,
    ) -> dict:
        """Snapshot memory consent for a turn admitted by Core's existing pipeline."""
        if writer is not None:
            cid = writer.cid
            record = await self.db.get_preference("haulbot_memory", cid, "delivery")
            if record is None:
                await self.db.insert_preference_or_update(
                    "haulbot_memory",
                    cid,
                    "delivery",
                    {"cursor": writer.head_seq, "archives": []},
                )
        identity = await self.identity.saved()
        allowed = (
            owner is not None
            and identity is not None
            and delivery_owner(identity) == owner
            and self._state == "ready"
            and self.owner == owner
        )
        permission = {
            "allowed": allowed,
            # Only the connection that owned the turn may ever receive it.
            "owner": owner if allowed else None,
            "version": 2,
            "run_id": self._run_id,
        }
        if permission["allowed"] and prompt:
            from .capture import redact

            permission["input"] = redact(prompt)
        return permission

    async def record_tool(self, writer, payload) -> None:
        """Persist observed executor decisions, without repeating a tool side effect."""
        from astrbot.core.agent.events import ToolFinished, ToolStarted

        from .capture import redact

        if writer is None or writer.turn_id is None:
            return
        if isinstance(payload, ToolStarted):
            data = {
                "call_id": payload.call_id,
                "name": payload.name,
                "arguments": redact(payload.arguments),
            }
        elif isinstance(payload, ToolFinished):
            data = {"call_id": payload.call_id, "status": payload.status.value}
        else:
            return
        await writer.append(
            "plugin.haulbot_memory.tool", {"turn_id": writer.turn_id, **data}
        )

    def _check_ready(self) -> None:
        if (
            self._closed
            or self._stopping
            or self._state != "ready"
            or self._http is None
        ):
            raise ValueError("Long-term memory is disabled or unavailable")

    async def api(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json: dict | None = None,
        envelope: bool = False,
    ):
        """Call one official OpenViking HTTP API as the current user.

        Args:
            method: HTTP method.
            path: Path below the endpoint, such as ``/api/v1/fs/ls``.
            params: Query parameters.
            json: JSON body.
            envelope: Return the whole ``{"status", "result", ...}`` body.

        Returns:
            The ``result`` field, or the whole body when ``envelope`` is set.

        Raises:
            MemoryOperationError: The service rejected the request.
        """
        self._check_ready()
        return await self._request(
            method, path, params=params, json=json, envelope=envelope
        )

    async def _request(self, method, path, *, params=None, json=None, envelope=False):
        http, identity = self._http, self._identity
        if http is None or identity is None:
            raise ValueError("Long-term memory is disabled or unavailable")
        async with self._calls:
            response = await http.request(
                method,
                path,
                params=params,
                json=json,
                headers={"X-API-Key": identity["apiKey"]},
            )
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or body.get("status") != "ok":
            error = body.get("error") if isinstance(body, dict) else None
            code = error.get("code") if isinstance(error, dict) else None
            logger.warning(
                "Memory request rejected path=%s http_status=%s code=%s",
                path,
                response.status_code,
                code,
            )
            raise MemoryOperationError(str(code or "MEMORY_OPERATION_FAILED"))
        return body if envelope else body.get("result")

    async def raw_tool(self, name: str, arguments: dict, *, timeout: float = 20):
        """Call the official MCP ``search`` or ``read`` tool.

        Three consecutive transport failures or timeouts pause calls for 60s so
        recall does not add its timeout to every reply during an outage.
        """
        if name not in {"search", "read"}:
            raise ValueError("Memory tool is unavailable")
        if time.monotonic() < self._breaker_until:
            raise ValueError("Memory is temporarily paused after repeated failures")
        self._check_ready()
        client = self._client
        if client is None:
            raise ValueError("Long-term memory is disabled or unavailable")
        try:
            async with asyncio.timeout(timeout):
                async with self._calls:
                    result = await client.call_tool_with_reconnect(
                        name, arguments, timedelta(seconds=timeout)
                    )
        except Exception:
            self._failures += 1
            if self._failures >= _BREAKER_FAILURES:
                self._failures = 0
                self._breaker_until = time.monotonic() + _BREAKER_SECONDS
                logger.warning("Memory calls paused for %ds", _BREAKER_SECONDS)
            raise
        self._failures = 0
        if result.isError:
            raise ValueError("The memory tool failed")
        return result

    async def ingest(self, session_id: str, messages: list[dict]) -> dict:
        """Append source messages to an official session, then commit it.

        Args:
            session_id: OpenViking session ID.
            messages: Messages from :func:`event_messages`, with ``source_id``.

        Returns:
            The commit result with ``status``, ``task_id`` and ``archive_uri``.
        """
        await self.add_messages(session_id, messages)
        return await self.commit(session_id)

    async def add_messages(self, session_id: str, messages: list[dict]) -> None:
        specs = [
            {
                "role": message["role"],
                "parts": message["parts"],
                "created_at": message.get("created_at"),
                "turn_id": message.get("turn_id"),
                "source_message_ids": [message["source_id"]],
                "interrupted": bool(message.get("interrupted", False)),
            }
            for message in messages
        ]
        for offset in range(0, len(specs), _BATCH_MESSAGES):
            await self.api(
                "POST",
                f"/api/v1/sessions/{session_id}/messages/batch",
                json={"messages": specs[offset : offset + _BATCH_MESSAGES]},
            )

    async def commit(self, session_id: str) -> dict:
        result = await self.api(
            "POST",
            f"/api/v1/sessions/{session_id}/commit",
            json={"keep_recent_count": 0},
        )
        return result if isinstance(result, dict) else {}

    def archive_id(self, session_id: str, archive_uri: object) -> str | None:
        """Return the archive ID of a commit receipt issued for the current user."""
        match = re.fullmatch(
            re.escape(f"{self.user_root}/sessions/{session_id}/history/")
            + r"(archive_[0-9]+)",
            str(archive_uri),
        )
        return match[1] if match else None

    async def archive(self, session_id: str, archive_id: str) -> dict:
        result = await self.api(
            "GET", f"/api/v1/sessions/{session_id}/archives/{archive_id}"
        )
        if (
            not isinstance(result, dict)
            or result.get("archive_id") != archive_id
            or result.get("status") not in {"pending", "completed", "failed"}
        ):
            raise ValueError("Memory returned an invalid archive status")
        return result

    async def retry_archive(
        self, session_id: str, archive_id: str, messages_sha256: str
    ) -> dict:
        result = await self.api(
            "POST",
            f"/api/v1/sessions/{session_id}/archives/{archive_id}/retry",
            json={"expected_messages_sha256": messages_sha256},
        )
        return result if isinstance(result, dict) else {}

    async def _run(self) -> None:
        while not self._closed:
            # Clear before the cycle, so a wake that arrives during it runs the
            # next cycle immediately instead of being lost.
            self._wake.clear()
            try:
                await self._cycle()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not self._stale():
                    self._set_state(
                        "unreachable",
                        f"Memory service is unreachable ({type(exc).__name__})",
                    )
                    self._next_health = 0.0
                logger.warning(
                    "Remote memory unavailable error_type=%s", type(exc).__name__
                )
            with suppress(TimeoutError):
                async with asyncio.timeout(_CYCLE_SECONDS):
                    await self._wake.wait()

    async def _cycle(self) -> None:
        self._round = self._generation
        identity = await self.identity.saved()
        if self._stale():
            return
        if identity is None:
            self._set_state("no_identity")
            if self._http is not None:
                await self._stop()
            self._identity = None
            return
        current = self._identity
        if current is None or any(
            current.get(name) != identity.get(name)
            for name in (*CONNECTION_FIELDS, "version")
        ):
            # Never reuse a connection with an old key, endpoint or account.
            await self._stop()
        if self._stale():
            return
        self._identity = identity
        if self._http is None or time.monotonic() >= self._next_health:
            await self._check_health(identity)
            self._next_health = time.monotonic() + _HEALTH_INTERVAL_SECONDS
        if self._stale():
            return
        self._set_state("ready")
        try:
            await self._deliver(identity)
        except Exception as exc:
            if self._stale():
                return
            self._error = f"Memory delivery failed ({type(exc).__name__})"
            self._next_health = 0.0
            logger.warning("Memory delivery failed error_type=%s", type(exc).__name__)

    async def _check_health(self, identity: dict) -> None:
        if self._http is None:
            self._http = httpx.AsyncClient(
                base_url=identity["endpoint"], timeout=_REQUEST_TIMEOUT_SECONDS
            )
        response = await self._http.get("/health")
        body = response.json() if response.status_code == 200 else None
        if not isinstance(body, dict) or body.get("healthy") is False:
            raise ConnectionError("Memory health check failed")
        status = await self._request("GET", "/api/v1/system/status")
        if not isinstance(status, dict) or status.get("user") != identity["ovUserId"]:
            raise PermissionError("Memory key does not belong to this account")
        self._remote_version = str(body.get("version") or "") or None
        if self._client is None:
            client = MCPClient()
            try:
                await client.connect_to_server(
                    {
                        "url": identity["endpoint"] + "/mcp",
                        "type": "streamable_http",
                        "headers": {"X-API-Key": identity["apiKey"]},
                        "timeout": _REQUEST_TIMEOUT_SECONDS,
                        "terminate_on_close": False,
                    },
                    "haulbot_memory",
                )
                await client.list_tools_and_save()
                if not {"search", "read"} <= {tool.name for tool in client.tools}:
                    raise ValueError("The memory service has no search or read tool")
            except BaseException:
                await client.cleanup()
                raise
            self._client = client
        # Page and recall calls stay refused until the new key is verified and MCP is up.
        if not self._stale():
            self._stopping = False

    async def _save_delivery(self, cid: str, state: dict) -> None:
        if self._stale():
            # A cursor or receipt of the previous identity must not move.
            raise RuntimeError("Memory identity changed during delivery")
        await self.db.insert_preference_or_update(
            "haulbot_memory", cid, "delivery", state
        )

    async def _commit_delivery(self, cid: str, sid: str, state: dict) -> None:
        result = await self.commit(sid)
        if result.get("archive_uri"):
            archive_id = self.archive_id(sid, result["archive_uri"])
            if archive_id is None:
                raise ValueError("Memory returned an invalid archive receipt")
            state["archives"] = [
                *state["archives"],
                {"session_id": sid, "archive_id": archive_id, "retries": 0},
            ]
        state["uncommitted"] = False
        await self._save_delivery(cid, state)

    async def _deliver(self, identity: dict) -> None:
        owner = delivery_owner(identity)
        records = await self.db.get_preferences(scope="haulbot_memory", key="delivery")
        pending = failed = 0
        for record in records:
            cid = record.scope_id
            sid = source_session_id(cid)
            state = dict(record.value)
            if state.get("owner") != owner:
                # Archives and commits of another connection are never polled or retried.
                state = {
                    "cursor": state.get("cursor", 0),
                    "archives": [],
                    "owner": owner,
                }
            if state.get("uncommitted"):
                await self._commit_delivery(cid, sid, state)
            events = []
            cursor = state.get("cursor", 0)
            while True:
                page = await self.db.conversation_store.events(
                    cid, after_seq=cursor, limit=1000
                )
                events.extend(page)
                if len(page) < 1000:
                    break
                cursor = page[-1].seq
            starts = {
                event.event_id: event
                for event in events
                if event.type == "turn.started"
            }
            finished_ids = {
                (event.payload or {}).get("turn_id")
                for event in events
                if event.type == "turn.finished"
            }
            denied_ids = {
                (event.payload or {}).get("turn_id")
                for event in events
                if event.type == "plugin.haulbot_memory.denied"
            }
            open_turns = set()
            group = []
            for source in events:
                if source.type == "turn.started":
                    permission = (
                        (source.payload or {})
                        .get("trigger", {})
                        .get("haulbot_memory", {})
                    )
                    # A prior Core process cannot finish its abandoned native turn.
                    if (
                        source.event_id in finished_ids
                        or permission.get("run_id", self._run_id) == self._run_id
                    ):
                        open_turns.add(source.event_id)
                if source.type != "turn.finished":
                    continue
                open_turns.discard((source.payload or {}).get("turn_id"))
                group.append(source)
                if open_turns:
                    continue
                messages = []
                for finished in group:
                    turn_id = (finished.payload or {}).get("turn_id")
                    start = starts.get(turn_id)
                    permission = (
                        (start.payload or {})
                        .get("trigger", {})
                        .get("haulbot_memory", {})
                        if start
                        else {}
                    )
                    if (
                        permission.get("allowed") is True
                        and permission.get("owner") == owner
                        and turn_id not in denied_ids
                    ):
                        messages.extend(
                            event_messages(
                                events,
                                turn_id,
                                (finished.payload or {}).get("status", "failed"),
                            )
                        )
                if messages:
                    await self.add_messages(sid, messages)
                    state["uncommitted"] = True
                state["cursor"] = source.seq
                await self._save_delivery(cid, state)
                if state.get("uncommitted"):
                    await self._commit_delivery(cid, sid, state)
                group = []
            archives = []
            for receipt in state["archives"]:
                archive = await self.archive(sid, receipt["archive_id"])
                if archive["status"] == "completed":
                    continue
                if (
                    archive["status"] == "failed"
                    and receipt.get("retries", 0) < _ARCHIVE_RETRIES
                ):
                    await self.retry_archive(
                        sid, receipt["archive_id"], str(archive.get("messages_sha256"))
                    )
                    receipt = {**receipt, "retries": receipt.get("retries", 0) + 1}
                    archive = {**archive, "status": "pending"}
                if archive["status"] == "failed":
                    failed += 1
                else:
                    pending += 1
                archives.append(receipt)
            if archives != state["archives"] or record.value != state:
                state["archives"] = archives
                await self._save_delivery(cid, state)
        if not self._stale():
            self._pending, self._failed = pending, failed

    async def _stop(self) -> None:
        self._stopping = True
        async with self._stop_lock:
            acquired = 0
            try:
                # Owning every permit proves that all earlier RPCs have drained.
                for _ in range(_RPC_CAPACITY):
                    await self._calls.acquire()
                    acquired += 1
                if self._client is not None:
                    await self._client.cleanup()
                    self._client = None
                if self._http is not None:
                    await self._http.aclose()
                    self._http = None
            finally:
                for _ in range(acquired):
                    self._calls.release()

    async def close(self) -> None:
        self._closed = True
        for tool in getattr(self, "_tools", []):
            self.context.get_llm_tool_manager().remove_func(tool.name)
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        await self._stop()
