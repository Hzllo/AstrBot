"""Own the single-user memory process and access it exclusively through MCP."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import socket
import sys
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import aiohttp

from astrbot.core import logger
from astrbot.core.agent.mcp_client import MCPClient
from astrbot.core.provider.provider import Provider
from astrbot.core.utils.astrbot_path import get_astrbot_data_path

from .capture import event_messages, source_session_id

_RPC_CAPACITY = 4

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
    """Manage optional memory without changing chat or knowledge-base ownership."""

    def __init__(self, context, config_manager, provider_manager, db) -> None:
        self.context = context
        self.config_manager = config_manager
        self.provider_manager = provider_manager
        self.db = db
        self.root = Path(get_astrbot_data_path()) / "memory"
        self._client: MCPClient | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._embedding_server = None
        self._task: asyncio.Task | None = None
        self._closed = False
        self._lock = asyncio.Lock()
        self._calls = asyncio.Semaphore(_RPC_CAPACITY)
        self._stop_lock = asyncio.Lock()
        self._stopping = False
        self._state = "starting"
        self._error = ""
        self._model = None
        self._fingerprint = ""
        self._run_id = secrets.token_hex(12)
        self._pending = 0
        self._failed = 0
        self._config = self._settings()

    def _settings(self) -> dict:
        settings = self.config_manager.default_conf.get("long_term_memory", {})
        return {
            "enabled": bool(settings.get("enabled", True)),
            "profile_id": settings.get("profile_id", "default"),
        }

    def status(self) -> dict:
        return {
            **self._config,
            "state": self._state,
            "model": self._model,
            "pending": self._pending,
            "failed": self._failed,
            "last_error": self._error or None,
            "runtime_version": "0.5.7",
        }

    async def initialize(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        (self.root / "imports").mkdir(exist_ok=True, mode=0o700)
        from .agent import MemoryTool

        tools = [MemoryTool(operation) for operation in ("search", "read", "remember")]
        self.context.add_llm_tools(*tools)
        self._tools = tools
        self._task = asyncio.create_task(self._run(), name="haulbot-memory")

    def _project_model(self) -> tuple[dict, dict | None]:
        profile_id = self._config["profile_id"]
        profile = self.config_manager.confs.get(profile_id)
        if profile is None:
            raise ValueError("The selected memory configuration no longer exists")
        runner = profile.get("agent", {})
        model_id = (
            runner.get("config", {}).get("model", {}).get("provider_id")
            if runner.get("runtime") == "astrbot"
            else None
        )
        provider = self.provider_manager.inst_map.get(model_id)
        if provider is None:
            provider = next(iter(self.provider_manager.provider_insts), None)
        if provider is None:
            return {}, None
        if not isinstance(provider, Provider):
            raise ValueError("The selected memory model is not a chat provider")
        config = provider.provider_config
        provider_type = str(config.get("type", ""))
        protocol = (
            "responses" if provider_type == "openai_responses" else "chat_completions"
        )
        if provider_type not in {
            "openai_chat_completion",
            "openai_responses",
            "openai",
            "openrouter",
            "oai_aihubmix",
            "mirarouter",
        } or config.get("api_version"):
            raise ValueError(
                "Memory requires an OpenAI-compatible Chat Completions or Responses provider"
            )
        base = str(config.get("api_base") or "https://api.openai.com/v1").rstrip("/")
        if urlsplit(base).scheme not in {"http", "https"}:
            raise ValueError("The selected memory model has an invalid endpoint")
        key = provider.get_current_key()
        key = key or "local-no-key"
        vlm = {
            "provider": "openai-responses" if protocol == "responses" else "openai",
            "api_base": base,
            "api_key": key,
            "model": provider.get_model(),
            "max_concurrent": 2,
            "extra_headers": dict(provider.request_headers),
        }
        return vlm, {
            "provider_id": config.get("id"),
            "model": provider.get_model(),
            "protocol": protocol,
        }

    async def configure(self, enabled: bool, profile_id: str) -> dict:
        if type(enabled) is not bool or profile_id not in self.config_manager.confs:
            raise ValueError("Invalid memory configuration")
        async with self._lock:
            if self._closed:
                raise ValueError("Long-term memory is disabled or unavailable")
            self._config = {"enabled": enabled, "profile_id": profile_id}
            config = self.config_manager.default_conf
            config["long_term_memory"] = dict(self._config)
            self._state = "starting" if enabled else "disabled"
            self._error = ""
            for tool in getattr(self, "_tools", []):
                tool.active = enabled
            await config.save_config_async()
            if not enabled:
                await self._stop()
        return self.status()

    async def capture_permission(
        self, writer: ConversationEventWriter, *, prompt: str | None = None
    ) -> dict:
        """Snapshot memory consent for a turn admitted by Core's existing pipeline."""
        cid = writer.cid
        record = await self.db.get_preference("haulbot_memory", cid, "delivery")
        if record is None:
            await self.db.insert_preference_or_update(
                "haulbot_memory",
                cid,
                "delivery",
                {"cursor": writer.head_seq, "archives": []},
            )
        permission = {
            "allowed": self._config["enabled"],
            "owner": "owner",
            "version": 1,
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

    def _check_client(
        self, client: MCPClient | None, *, allow_unready: bool = False
    ) -> MCPClient:
        if (
            self._closed
            or self._stopping
            or not self._config["enabled"]
            or client is None
            or client is not self._client
            or (self._state != "ready" and not allow_unready)
        ):
            raise ValueError("Long-term memory is disabled or unavailable")
        return client

    async def call(self, operation: str, arguments: dict):
        allow_unready = operation in {"task_status", "tasks.list"}
        client = self._check_client(self._client, allow_unready=allow_unready)
        async with self._calls:
            self._check_client(client, allow_unready=allow_unready)
            async with asyncio.timeout(120):
                result = await client.call_tool_with_reconnect(
                    "haulbot_manage",
                    {"operation": operation, "arguments": arguments},
                    timedelta(seconds=115),
                )
        texts = [
            part.text
            for part in result.content
            if getattr(part, "type", None) == "text"
        ]
        if result.isError:
            error = (result.structuredContent or {}).get("error", {})
            raise MemoryOperationError(
                str(error.get("code", "MEMORY_OPERATION_FAILED"))
            )
        try:
            return json.loads("\n".join(texts))
        except ValueError as exc:
            raise ValueError("Memory returned an invalid result") from exc

    async def raw_tool(self, name: str, arguments: dict):
        if name not in {"search", "read"}:
            raise ValueError("Memory tool is unavailable")
        client = self._check_client(self._client)
        async with self._calls:
            self._check_client(client)
            async with asyncio.timeout(20):
                result = await client.call_tool_with_reconnect(
                    name, arguments, timedelta(seconds=18)
                )
        if result.isError:
            raise ValueError("The memory tool failed")
        return result

    async def _run(self) -> None:
        while not self._closed:
            try:
                async with self._lock:
                    self._config = self._settings()
                    if not self._config["enabled"]:
                        self._state = "disabled"
                        for tool in getattr(self, "_tools", []):
                            tool.active = False
                        await self._stop()
                    else:
                        try:
                            vlm, model = self._project_model()
                        except ValueError:
                            vlm, model = {}, None
                        if model is None:
                            self._state = "pending_configuration"
                            self._model = None
                            self._error = (
                                "A supported chat model must be configured for memory."
                            )
                            for tool in getattr(self, "_tools", []):
                                tool.active = False
                            if (
                                self._client is None
                                or not await self._has_active_tasks()
                            ):
                                await self._stop()
                            await asyncio.sleep(3)
                            continue
                        self._model = model
                        fingerprint = hashlib.sha256(
                            json.dumps(vlm, sort_keys=True).encode()
                        ).hexdigest()
                        if self._client is None or fingerprint != self._fingerprint:
                            self._state = "starting"
                            if (
                                self._client is not None
                                and await self._has_active_tasks()
                            ):
                                continue
                            await self._stop()
                            await self._start(vlm)
                            self._fingerprint = fingerprint
                        for tool in getattr(self, "_tools", []):
                            tool.active = True
                        self._state = "ready" if model else "pending_configuration"
                        self._error = ""
                        await self._deliver()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._state = "error"
                self._error = (
                    f"Memory initialization or delivery failed ({type(exc).__name__})"
                )
                logger.warning(
                    "Managed memory operation failed error_type=%s", type(exc).__name__
                )
                if self._process is not None and self._process.returncode is not None:
                    await self._stop()
            await asyncio.sleep(3)

    async def _has_active_tasks(self) -> bool:
        for status in ("pending", "running", "cancelling"):
            result = await self.call("tasks.list", {"status": status, "limit": 1})
            if result:
                await asyncio.sleep(3)
                return True
        return False

    async def _start(self, vlm: dict) -> None:
        from astrbot.core.provider.shared_embedding import SharedEmbeddingServer

        runtime = Path(os.environ.get("HAULBOT_MEMORY_RUNTIME_DIR", ""))
        if not runtime.is_absolute() or not (runtime / "site-packages").is_dir():
            raise ValueError("Bundled OpenViking runtime is unavailable")
        provider = self.provider_manager.inst_map.get("haulbot_local_embedding")
        if provider is None:
            raise ValueError("The shared embedding provider is unavailable")
        await provider.get_embedding("memory readiness")
        self._embedding_server = SharedEmbeddingServer(provider)
        await self._embedding_server.start()
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        identity_path = self.root / "identity.json"
        if identity_path.is_file():
            identity = json.loads(
                await asyncio.to_thread(identity_path.read_text, encoding="utf-8")
            )
        else:
            identity = {
                "root_key": secrets.token_urlsafe(48),
                "seed": secrets.token_urlsafe(48),
            }
            await self._write_json(identity_path, identity)
        config = {
            "default_account": "haulbot",
            "default_user": "owner",
            "storage": {"workspace": str((self.root / "workspace").resolve())},
            "server": {
                "host": "127.0.0.1",
                "port": port,
                "root_api_key": identity["root_key"],
                "auth_mode": "api_key",
                "cors_origins": [],
                "agent_evolution": {"enabled": True},
                "executor_threads": 4,
                "observability": {
                    "usage_audit": {"enabled": True, "usage_retention_days": 366}
                },
            },
            "embedding": {
                "dense": {
                    "provider": "openai",
                    "model": "bge-small-zh-v1.5-f16",
                    "api_key": self._embedding_server.token,
                    "api_base": self._embedding_server.base_url,
                    "dimension": 512,
                    "input": "text",
                    "encoding_format": "float",
                    "batch_size": 16,
                }
            },
            "vlm": vlm,
        }
        config_path = self.root / "runtime.json"
        await self._write_json(config_path, config)
        env = dict(os.environ)
        env.update(
            HAULBOT_MANAGED_MEMORY="1",
            HAULBOT_MEMORY_IMPORT_DIR=str((self.root / "imports").resolve()),
            PYTHONDONTWRITEBYTECODE="1",
        )
        log = await asyncio.to_thread((self.root / "runtime.log").open, "ab")
        try:
            self._process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-I",
                "-S",
                str(Path(__file__).with_name("worker.py")),
                "--runtime",
                str(runtime),
                "--config",
                str(config_path),
                stdin=asyncio.subprocess.PIPE,
                stdout=log,
                stderr=log,
                env=env,
                cwd=self.root,
            )
        finally:
            log.close()
        base = f"http://127.0.0.1:{port}"
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=4)
        ) as http:
            for _ in range(60):
                if self._process.returncode is not None:
                    raise RuntimeError("The bundled memory process exited")
                try:
                    async with http.get(base + "/health") as response:
                        if response.status == 200:
                            break
                except (aiohttp.ClientError, TimeoutError):
                    pass
                await asyncio.sleep(1)
            else:
                raise TimeoutError("Memory readiness timed out")
            headers = {"X-API-Key": identity["root_key"]}
            async with http.get(
                base + "/api/v1/admin/accounts/haulbot", headers=headers
            ) as response:
                exists = (
                    response.status == 200
                    and (await response.json()).get("status") == "ok"
                )
            if not exists:
                async with http.post(
                    base + "/api/v1/admin/accounts",
                    headers=headers,
                    json={
                        "account_id": "haulbot",
                        "admin_user_id": "owner",
                        "seed": identity["seed"],
                    },
                ) as response:
                    response.raise_for_status()
            async with http.post(
                base + "/api/v1/admin/accounts/haulbot/users/owner/key",
                headers=headers,
                json={"seed": identity["seed"]},
            ) as response:
                response.raise_for_status()
                token = (await response.json())["result"]["user_key"]
        client = MCPClient()
        try:
            await client.connect_to_server(
                {
                    "url": base + "/mcp",
                    "type": "streamable_http",
                    "headers": {"X-API-Key": token},
                    "timeout": 15,
                    "terminate_on_close": False,
                },
                "haulbot_memory",
            )
            await client.list_tools_and_save()
            if "haulbot_manage" not in {tool.name for tool in client.tools}:
                raise ValueError(
                    "The bundled memory source has no HaulBot MCP integration"
                )
        except BaseException:
            await client.cleanup()
            raise
        self._client = client
        self._stopping = False

    async def _write_json(self, path: Path, value: dict) -> None:
        def write():
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(value, stream)
            path.chmod(0o600)

        await asyncio.to_thread(write)

    async def _restore_delivery_archives(self, cid: str, state: dict) -> dict:
        """Convert installed task checkpoints only after proving their native archives."""
        if "archives" in state:
            return state
        tasks = state.get("tasks")
        if not isinstance(tasks, list) or any(
            not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 128
            for task_id in tasks
        ):
            raise ValueError("Memory delivery checkpoint contains invalid task IDs")
        tasks = list(dict.fromkeys(tasks))
        sid = source_session_id(cid)
        archives = []
        for offset in range(0, len(tasks), 1000):
            batch = tasks[offset : offset + 1000]
            result = await self.call(
                "tasks.receipts", {"session_id": sid, "task_ids": batch}
            )
            if not isinstance(result, list) or len(result) != len(batch):
                raise ValueError("Memory returned incomplete task archive receipts")
            receipts = {}
            requested = set(batch)
            for receipt in result:
                if (
                    not isinstance(receipt, dict)
                    or not isinstance(receipt.get("task_id"), str)
                    or receipt["task_id"] not in requested
                    or receipt["task_id"] in receipts
                    or receipt.get("session_id") != sid
                    or not isinstance(receipt.get("archive_id"), str)
                    or not re.fullmatch(r"archive_[0-9]+", receipt["archive_id"])
                    or receipt.get("status") not in ("pending", "completed", "failed")
                ):
                    raise ValueError("Memory returned an invalid task archive receipt")
                receipts[receipt["task_id"]] = receipt
            for task_id in batch:
                receipt = receipts[task_id]
                archive = {"session_id": sid, "archive_id": receipt["archive_id"]}
                if receipt["status"] != "completed" and archive not in archives:
                    archives.append(archive)
        restored = {key: value for key, value in state.items() if key != "tasks"}
        restored["archives"] = archives
        await self.db.insert_preference_or_update(
            "haulbot_memory", cid, "delivery", restored
        )
        return restored

    async def _deliver(self) -> None:
        if self._model is None:
            return
        records = await self.db.get_preferences(scope="haulbot_memory", key="delivery")
        self._pending = 0
        self._failed = 0
        for record in records:
            cid = record.scope_id
            state = await self._restore_delivery_archives(cid, dict(record.value))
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
                turn_id = (source.payload or {}).get("turn_id")
                open_turns.discard(turn_id)
                group.append(source)
                if open_turns:
                    continue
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
                    if permission.get("allowed") is True:
                        messages = event_messages(
                            events,
                            turn_id,
                            (finished.payload or {}).get("status", "failed"),
                        )
                        if messages:
                            sid = source_session_id(cid)
                            result = await self.call(
                                "ingest_turn",
                                {
                                    "session_id": sid,
                                    "messages": messages,
                                },
                            )
                            archive = re.fullmatch(
                                r"viking://user/owner/sessions/"
                                + re.escape(sid)
                                + r"/history/(archive_[0-9]+)",
                                str(result.get("archive_uri")),
                            )
                            if archive is None or result.get("status") not in {
                                "accepted",
                                "pending",
                                "completed",
                                "failed",
                            }:
                                raise ValueError(
                                    "Memory returned an invalid archive receipt"
                                )
                            receipt = {"session_id": sid, "archive_id": archive[1]}
                            if (
                                result["status"] != "completed"
                                and receipt not in state["archives"]
                            ):
                                state["archives"] = [*state["archives"], receipt]
                                await self.db.insert_preference_or_update(
                                    "haulbot_memory", cid, "delivery", state
                                )
                state["cursor"] = source.seq
                await self.db.insert_preference_or_update(
                    "haulbot_memory", cid, "delivery", state
                )
                group = []
            archives = []
            for receipt in state["archives"]:
                archive = await self.call("sessions.archive", receipt)
                status = archive.get("status")
                if archive.get("archive_id") != receipt["archive_id"] or status not in {
                    "pending",
                    "completed",
                    "failed",
                }:
                    raise ValueError("Memory returned an invalid archive status")
                if status == "failed":
                    self._failed += 1
                    archives.append(receipt)
                elif status != "completed":
                    self._pending += 1
                    archives.append(receipt)
            if archives != state["archives"]:
                state["archives"] = archives
                await self.db.insert_preference_or_update(
                    "haulbot_memory", cid, "delivery", state
                )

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
                if self._process is not None:
                    process = self._process
                    if process.stdin is not None:
                        process.stdin.close()
                    try:
                        await asyncio.wait_for(process.wait(), 12)
                    except TimeoutError:
                        process.kill()
                        await process.wait()
                    self._process = None
                if self._embedding_server is not None:
                    await self._embedding_server.close()
                    self._embedding_server = None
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
