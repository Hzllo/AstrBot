"""Owner-managed initialization of a virtual persona from authorized sources."""

from __future__ import annotations

import asyncio
import copy
import json
import os
import re
import tempfile
import traceback
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING
from uuid import NAMESPACE_URL, uuid4, uuid5

from astrbot.core import logger
from astrbot.core.db.po import Persona
from astrbot.core.i18n import get_config_locale, translate
from astrbot.core.memory.capture import redact, source_session_id
from astrbot.core.platform.register import platform_cls_map
from astrbot.core.provider.sources.local_embedding_source import (
    DEFAULT_LOCAL_EMBEDDING_PROVIDER_ID,
)
from astrbot.core.provider.sources.request_retry import retry_provider_request
from astrbot.core.utils.astrbot_path import get_astrbot_data_path
from astrbot.core.utils.asyncio_utils import finish_owned
from astrbot.core.utils.network_utils import is_connection_error
from astrbot.dashboard.responses import ApiError

from .virtual_person_analysis import (
    MERGE_CHARS,
    SYSTEM_PROMPT,
    AnalysisValidationError,
    analysis_batches,
    analysis_budget,
    analysis_parts,
    analysis_plan,
    combine_analysis,
    digest,
    merge_groups,
    normalize_material,
    parse_analysis,
)

if TYPE_CHECKING:
    from astrbot.builtin_stars.haulbot_feishu_employee.connection import (
        EmployeeConnection,
    )
    from astrbot.core.core_lifecycle import AstrBotCoreLifecycle
    from astrbot.core.db import BaseDatabase
    from astrbot.core.memory.manager import MemoryManager
    from astrbot.core.provider.provider import Provider

SOURCES = ("messages", "documents", "meetings")
ACTIVE = {"collecting", "analyzing", "applying"}
ANALYSIS_CONCURRENCY = 6
MEMORY_CONCURRENCY = 2
MEMORY_BATCH_MESSAGES = 50
MEMORY_BATCH_CHARS = 24000
MEMORY_BATCH_TIMEOUT = 600
KNOWLEDGE_BATCH_DOCUMENTS = 32
KNOWLEDGE_BATCH_CHARS = 262144


async def _parallel[T](
    items: Iterable[T], action: Callable[[T], Awaitable[None]], limit: int
) -> None:
    """Bound live work and retain completed checkpoints when one item fails."""
    remaining = iter(items)
    errors: list[Exception] = []

    async def worker() -> None:
        while not errors:
            try:
                item = next(remaining)
            except StopIteration:
                return
            try:
                await action(item)
            except ApiError as exc:
                if exc.data["code"] in {
                    "ACCOUNT_CHANGED",
                    "EMPLOYEE_UNAVAILABLE",
                    "TASK_SUPERSEDED",
                }:
                    raise
                errors.append(exc)
            except Exception as exc:
                errors.append(exc)

    workers = [asyncio.create_task(worker()) for _ in range(limit)]
    try:
        await asyncio.gather(*workers)
    finally:
        for task in workers:
            if not task.done() and not task.cancelling():
                task.cancel()
        await finish_owned(asyncio.gather(*workers, return_exceptions=True))
    if errors:
        raise errors[0]


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _output() -> dict:
    return {"status": "pending", "id": None, "completed": 0, "failed": 0, "error": None}


def _error(code: str, status: int = 409) -> ApiError:
    return ApiError(
        "Virtual-person operation is unavailable.",
        status_code=status,
        data={"code": code},
    )


def _report(record: dict, operation: str, exc: Exception) -> None:
    frames = " ".join(
        f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
        for frame in traceback.extract_tb(exc.__traceback__)
    )
    logger.warning(
        "Virtual-person operation failed task_id=%s operation=%s error_type=%s frames=%s",
        record["id"],
        operation,
        type(exc).__name__,
        frames,
    )


def _analysis_key(model: Provider, payload: dict) -> str:
    config = getattr(model, "provider_config", {})
    signature = [
        model.get_model(),
        {key: config.get(key) for key in ("id", "type", "api_base")},
    ]
    return digest([signature, SYSTEM_PROMPT, payload])


class VirtualPersonService:
    """Own initialization work independently of live message processing."""

    def __init__(self, core_lifecycle: AstrBotCoreLifecycle, db: BaseDatabase) -> None:
        self.core = core_lifecycle
        self.db = db
        self._initialized = False
        self._closed = False
        self.root = Path(get_astrbot_data_path()) / "virtual-person"
        self._lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()
        self._save_lock = asyncio.Lock()
        self._tasks: dict[str, dict] = {}
        self._workers: dict[str, asyncio.Task] = {}

    @staticmethod
    def _connection() -> EmployeeConnection | None:
        return getattr(platform_cls_map.get("feishu_employee"), "shared_account", None)

    async def initialize(self) -> None:
        """Load resumable work without waiting for the employee connection."""
        if self._initialized or self._closed:
            return
        async with self._lock:
            if self._initialized or self._closed:
                return
            records = await self.db.get_preferences(scope="virtual_person", key="task")
            self._tasks = {row.scope_id: copy.deepcopy(row.value) for row in records}
            for record in self._tasks.values():
                if "profile_id" in record:
                    # Installed desktop tasks contain collected sources, without outputs.
                    del record["profile_id"]
                    record.pop("_base_persona", None)
                    record.update(provider_id=None, use_collected=False)
                    await self._persist(record["id"], "task", record)
            self._initialized = True
            for record in self._tasks.values():
                if (
                    record["status"] in ACTIVE
                    or record["status"] == "paused"
                    or record["status"] == "ready"
                    and record.get("use_collected")
                ):
                    self._schedule(record, recovering=True)

    async def close(self) -> None:
        """Drain initialization work before Core dependencies close."""
        async with self._close_lock:
            if self._closed:
                return
            self._closed = True
            workers = list(self._workers.values())
            for worker in workers:
                worker.cancel()
            await finish_owned(asyncio.gather(*workers, return_exceptions=True))
            for record in self._tasks.values():
                if record["status"] in ACTIVE:
                    record.update(status="paused", stage="paused")
                    try:
                        await self._save(record)
                    except Exception as exc:
                        _report(record, "shutdown_checkpoint", exc)

    async def status(self) -> dict:
        connection = self._connection()
        identity = {}
        if connection is not None:
            try:
                identity = await connection.initialization_identity()
            except Exception:
                pass
        memory = getattr(self.core, "memory_manager", None)
        state = memory.status() if memory is not None else {}
        return {
            "account": {
                "authorized": identity.get("authorized") is True,
                "name": identity.get("name") or None,
            },
            "providers": [
                {
                    "id": provider.provider_config["id"],
                    "name": provider.provider_config.get("name")
                    or provider.provider_config["id"],
                    "model": provider.get_model(),
                }
                for provider in self._providers()
            ],
            "memory": {
                "enabled": state.get("enabled", False),
                "state": state.get("state", "unavailable"),
                "shared": True,
            },
            "task": self._public(
                max(self._tasks.values(), key=lambda x: x["created_at"])
            )
            if self._tasks
            else None,
        }

    def _providers(self) -> list[Provider]:
        manager = getattr(self.core, "provider_manager", None)
        return [
            provider
            for provider in getattr(manager, "provider_insts", [])
            if provider.provider_config.get("enable", True)
        ]

    def _provider(self, provider_id: str | None) -> Provider | None:
        return next(
            (
                provider
                for provider in self._providers()
                if provider.provider_config["id"] == provider_id
            ),
            None,
        )

    @staticmethod
    def _public(record: dict) -> dict:
        result = copy.deepcopy(
            {key: value for key, value in record.items() if not key.startswith("_")}
        )
        application = record.get("_application")
        result["review"] = (
            {
                "persona_prompt": application["persona_prompt"],
                "memory_fact_ids": copy.deepcopy(application["fact_ids"]),
            }
            if application
            else None
        )
        result["use_collected"] = record.get("use_collected", False)
        analysis_total = record.get("_analysis_total")
        application = record.get("_application")
        result["progress"] = {
            "analysis": {
                "completed": sum(note is not None for note in record["_analysis"]),
                "total": analysis_total,
            },
            "merge": {
                "completed": sum(
                    note is not None for level in record["_merges"] for note in level
                ),
                "total": record.get("_merge_total"),
            },
            "knowledge_base": {
                "completed": record["outputs"]["knowledge_base"]["completed"],
                "total": len(record["_materials"])
                if analysis_total is not None
                else None,
            },
            "memory": {
                "completed": record["outputs"]["memory"]["completed"],
                "total": len(application["fact_ids"]) if application else None,
            },
        }
        result["can_use_collected"] = (
            bool(record["_materials"])
            and application is None
            and not result["use_collected"]
            and record["stage"] != "TASK_SUPERSEDED"
            and record["status"]
            in {"collecting", "analyzing", "cancelled", "paused", "failed", "ready"}
        )
        result["can_apply"] = (
            bool(record.get("draft"))
            and record["status"] == "ready"
            and not result["use_collected"]
            and record["provider_id"] is not None
        )
        result["can_retry"] = (
            record["provider_id"] is not None
            and record["stage"] != "TASK_SUPERSEDED"
            and (
                record["status"] in {"partial", "failed", "paused", "cancelled"}
                or record["status"] == "ready"
                and not result["use_collected"]
                and any(progress["retry"] for progress in record["_sources"].values())
            )
            and (
                application is None
                or any(
                    output["status"] != "completed"
                    for output in record["outputs"].values()
                )
            )
        )
        return result

    async def _save(self, record: dict) -> None:
        record["updated_at"] = _now()
        await self._persist(record["id"], "task", record)

    async def _persist(self, scope_id: str, key: str, value: dict) -> None:
        snapshot = copy.deepcopy(value)

        async def write():
            async with self._save_lock:
                if key == "task":
                    # Page checkpoints may have queued before the approval changed.
                    snapshot["use_collected"] = self._tasks[scope_id].get(
                        "use_collected", False
                    )
                await self.db.insert_preference_or_update(
                    "virtual_person", scope_id, key, snapshot
                )

        writing = asyncio.create_task(write())
        await finish_owned(writing)

    def _get(self, task_id: str) -> dict:
        record = self._tasks.get(task_id)
        if record is None:
            raise _error("TASK_NOT_FOUND", 404)
        return record

    def _exclusive(self, task_id: str) -> None:
        for other in self._tasks.values():
            worker = self._workers.get(other["id"])
            if other["id"] != task_id and (
                other["status"] in ACTIVE | {"ready"}
                or worker is not None
                and not worker.done()
            ):
                raise _error("TASK_BUSY")

    async def task(self, task_id: str) -> dict:
        await self.initialize()
        return self._public(self._get(task_id))

    async def cancel(self, task_id: str) -> dict:
        await self.initialize()
        async with self._lock:
            record = self._get(task_id)
            if record["status"] == "completed":
                return self._public(record)
            record.update(status="cancelled", stage="cancelled")
            worker = self._workers.get(task_id)
            if worker is not None and not worker.done():
                worker.cancel()
            await self._save(record)
            if worker is not None and not worker.done():
                await finish_owned(asyncio.gather(worker, return_exceptions=True))
            return self._public(record)

    async def use_collected(self, task_id: str, provider_id: str) -> dict:
        """Approve generation and application using the task's saved materials."""
        await self.initialize()
        async with self._lock:
            if self._closed:
                raise _error("SERVICE_CLOSED", 503)
            record = self._get(task_id)
            self._exclusive(task_id)
            await self._identity(record)
            if record.get("use_collected") or record.get("_application"):
                if record["provider_id"] != provider_id:
                    raise _error("APPLICATION_FROZEN")
                return self._public(record)
            if not record["_materials"]:
                raise _error("NO_MATERIALS")
            if not self._public(record)["can_use_collected"]:
                raise _error("TASK_NOT_READY")
            if self._provider(provider_id) is None:
                raise _error("MODEL_UNAVAILABLE")
            worker = self._workers.get(task_id)
            changed_model = provider_id != record["provider_id"]
            if (
                record["status"] == "analyzing"
                and worker is not None
                and not worker.done()
            ):
                # Switch the owned workflow at its saved checkpoint so indexing
                # can start immediately under the newly persisted approval.
                worker.cancel()
                await finish_owned(asyncio.gather(worker, return_exceptions=True))
            if (
                worker is not None
                and not worker.done()
                and record["status"] not in ACTIVE
                and record["stage"] != "waiting_employee"
            ):
                await asyncio.shield(asyncio.gather(worker, return_exceptions=True))
            record = self._get(task_id)
            if record.get("use_collected"):
                return self._public(record)
            if not self._public(record)["can_use_collected"]:
                raise _error("TASK_NOT_READY")

            async def publish():
                record["provider_id"] = provider_id
                if changed_model:
                    record.update(
                        _analysis=[],
                        _merges=[],
                        draft=None,
                        _analysis_total=None,
                        _merge_total=None,
                        _analysis_plan=None,
                        _analysis_budget=None,
                    )
                record["use_collected"] = True
                if record["status"] == "collecting":
                    record["stage"] = "finishing_collection"
                else:
                    record.update(status="analyzing", stage="analyzing")
                try:
                    await self._save(record)
                except Exception as exc:
                    record["use_collected"] = False
                    worker = self._workers.get(task_id)
                    if worker is not None and not worker.done():
                        worker.cancel()
                        await finish_owned(
                            asyncio.gather(worker, return_exceptions=True)
                        )
                    record.update(status="failed", stage="INITIALIZATION_FAILED")
                    try:
                        await self._save(record)
                    except Exception as checkpoint_error:
                        _report(record, "direct_approval_checkpoint", checkpoint_error)
                    _report(record, "direct_approval_publication", exc)
                    raise _error("INITIALIZATION_FAILED", 503) from exc
                self._schedule(record)

            publishing = asyncio.create_task(publish())
            await finish_owned(publishing)
            return self._public(record)

    async def retry(self, task_id: str) -> dict:
        await self.initialize()
        async with self._lock:
            if self._closed:
                raise _error("SERVICE_CLOSED", 503)
            record = self._get(task_id)
            if record["stage"] == "TASK_SUPERSEDED":
                return self._public(record)
            self._exclusive(task_id)
            await self._identity(record)
            worker = self._workers.get(task_id)
            if worker is not None and not worker.done():
                if (
                    record["status"] in ACTIVE
                    or record["stage"] == "waiting_employee"
                    or record.get("use_collected")
                    and record["status"] == "ready"
                ):
                    return self._public(record)
                await asyncio.shield(worker)
            if not self._public(record)["can_retry"]:
                return self._public(record)
            if (
                not record.get("_application")
                and self._provider(record["provider_id"]) is None
            ):
                raise _error("MODEL_UNAVAILABLE")
            retry_sources = [
                source
                for source, progress in record["_sources"].items()
                if progress["retry"]
            ]
            if (
                record["status"] not in {"partial", "failed", "paused", "cancelled"}
                and not retry_sources
            ):
                return self._public(record)
            if record.get("_application"):
                record["issues"] = [
                    issue
                    for issue in record["issues"]
                    if issue["source"] != "task"
                    or issue["code"] != "APPLICATION_PUBLISH_FAILED"
                ]
                record.update(status="applying", stage="applying")
                await self._save(record)
                self._schedule(record)
            elif record.get("use_collected"):
                record.update(status="analyzing", stage="analyzing")
                await self._save(record)
                self._schedule(record)
            elif retry_sources:
                failures = {
                    source: record["_sources"][source]["failure_code"]
                    for source in retry_sources
                }
                for source in retry_sources:
                    record["_sources"][source].update(
                        done=False, retry=False, failure_code=None
                    )
                    record["counts"][source]["failed"] -= 1
                for issue in record["issues"]:
                    if (
                        issue["source"] in failures
                        and issue["code"] == failures[issue["source"]]
                    ):
                        issue["count"] -= 1
                record["issues"] = [
                    issue
                    for issue in record["issues"]
                    if issue["source"] != "task" and issue["count"] > 0
                ]
                record.update(
                    draft=None,
                    _analysis=[],
                    _merges=[],
                    _analysis_total=None,
                    _merge_total=None,
                    _analysis_plan=None,
                    _analysis_budget=None,
                    status="collecting",
                    stage="resuming",
                )
                await self._save(record)
                self._schedule(record)
            elif record["draft"] is not None:
                record.update(status="ready", stage="ready")
                await self._save(record)
            else:
                record.update(status="collecting", stage="resuming")
                await self._save(record)
                self._schedule(record)
            return self._public(record)

    async def apply(
        self,
        task_id: str,
        persona_prompt: str | None = None,
        memory_fact_ids: list[str] | None = None,
        expected_revision: str | None = None,
    ) -> dict:
        await self.initialize()
        async with self._lock:
            if self._closed:
                raise _error("SERVICE_CLOSED", 503)
            record = self._get(task_id)
            self._exclusive(task_id)
            draft = record.get("draft")
            if draft is None:
                raise _error("DRAFT_UNAVAILABLE")
            if expected_revision is not None and expected_revision != draft["revision"]:
                raise _error("DRAFT_CHANGED")
            existing = record.get("_application")
            prompt = (
                persona_prompt
                if persona_prompt is not None
                else (
                    existing["persona_prompt"] if existing else draft["persona_prompt"]
                )
            )
            if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 32000:
                raise _error("INVALID_PERSONA", 400)
            facts = {fact["id"]: fact for fact in draft["facts"]}
            selected = (
                memory_fact_ids
                if memory_fact_ids is not None
                else (
                    existing["fact_ids"]
                    if existing
                    else [fact["id"] for fact in facts.values() if fact["supported"]]
                )
            )
            if (
                not isinstance(selected, list)
                or len(selected) > 1000
                or any(
                    not isinstance(identifier, str) or identifier not in facts
                    for identifier in selected
                )
            ):
                raise _error("INVALID_FACT_SELECTION", 400)
            selected = list(dict.fromkeys(selected))
            prompt = redact(prompt.strip())
            if existing:
                if (
                    prompt != existing["persona_prompt"]
                    or selected != existing["fact_ids"]
                ):
                    raise _error("APPLICATION_FROZEN")
                return self._public(record)
            if record["status"] != "ready":
                raise _error("TASK_NOT_READY")
            worker = self._workers.get(task_id)
            if worker is not None and not worker.done():
                if worker is not asyncio.current_task():
                    if record.get("use_collected"):
                        raise _error("TASK_BUSY")
                    await asyncio.shield(worker)
            await self._identity(record)
            identity, owner = await self._owner(record)
            self._check_owner_task(record, owner)
            candidate = copy.deepcopy(record)
            candidate["_application"] = {
                "persona_prompt": prompt,
                "fact_ids": selected,
                "memory": [],
            }
            candidate.update(status="applying", stage="applying")
            owner["application_task_id"] = record["id"]

            async def publish():
                # Publish the new approval before its worker can write shared outputs.
                claimed = False
                try:
                    await self._save_owner(identity, owner)
                    claimed = True
                    await self._save(candidate)
                except Exception as exc:
                    if claimed:
                        # A lost task-write ACK must retain the exact approved review.
                        candidate.update(
                            status="paused", stage="APPLICATION_PUBLISH_FAILED"
                        )
                        self._issue(candidate, "task", "APPLICATION_PUBLISH_FAILED")
                        self._tasks[task_id] = candidate
                        try:
                            await self._save(candidate)
                        except Exception as checkpoint_error:
                            _report(candidate, "approval_checkpoint", checkpoint_error)
                    _report(candidate, "approval_publication", exc)
                    raise _error("APPLICATION_PUBLISH_FAILED", 503) from exc
                self._tasks[task_id] = candidate
                if self._closed:
                    candidate.update(status="paused", stage="paused")
                    await self._save(candidate)
                self._schedule(candidate)

            publishing = asyncio.create_task(publish())
            await finish_owned(publishing)
            return self._public(candidate)

    async def _owner(self, record: dict) -> tuple[str, dict]:
        identity = digest(record["_identity"])
        stored = await self.db.get_preference("virtual_person", identity, "owner")
        if stored:
            return identity, copy.deepcopy(stored.value)
        locale = get_config_locale(self.core.astrbot_config)
        names = {
            "employee": " ".join(record["account_name"].split())[:64]
            or record["_identity"][1][:64],
            "suffix": identity[:12],
        }
        persona_id = translate("virtual_person_name", locale, **names)
        kb_name = translate("virtual_person_kb_name", locale, **names)
        try:
            await self.core.persona_mgr.get_persona(persona_id)
        except ValueError:
            pass
        else:
            raise _error("PERSONA_CONFLICT")
        if await self.core.kb_manager.get_kb_by_name(kb_name):
            raise _error("KNOWLEDGE_BASE_CONFLICT")
        owner = {
            "application_task_id": None,
            "persona_id": persona_id,
            "persona_hash": None,
            "persona_pending": None,
            "kb_name": kb_name,
            "kb_id": None,
            "documents": {},
        }
        await self._save_owner(identity, owner)
        return identity, owner

    async def _save_owner(self, identity: str, owner: dict) -> None:
        await self._persist(identity, "owner", owner)

    def _check_owner_task(self, record: dict, owner: dict) -> None:
        task_id = owner.get("application_task_id")
        if task_id and task_id != record["id"]:
            current = self._tasks.get(task_id)
            if current is None or current["created_at"] > record["created_at"]:
                raise _error("TASK_SUPERSEDED")

    @staticmethod
    def _persona_hash(persona) -> str:
        return digest(
            {
                key: getattr(persona, key)
                for key in (
                    "system_prompt",
                    "begin_dialogs",
                    "tools",
                    "skills",
                    "custom_error_message",
                )
            }
        )

    def _check_work(self, record: dict) -> None:
        if self._closed or record["status"] == "cancelled":
            raise asyncio.CancelledError

    async def _write_persona(self, record: dict, identity: str, owner: dict) -> None:
        output = record["outputs"]["persona"]
        output.update(status="processing", id=owner["persona_id"], failed=0, error=None)
        await self._save(record)
        application = record["_application"]
        prompt = application["persona_prompt"]
        try:
            current = await self.core.persona_mgr.get_persona(owner["persona_id"])
        except ValueError:
            current = None
        if current is not None and self._persona_hash(current) not in {
            owner["persona_hash"],
            owner["persona_pending"],
        }:
            raise _error("PERSONA_CONFLICT")
        if current is None and owner["persona_hash"] is not None:
            raise _error("PERSONA_REMOVED")
        pending = (
            copy.copy(current)
            if current is not None
            else Persona(
                persona_id=owner["persona_id"], system_prompt=prompt, begin_dialogs=[]
            )
        )
        pending.system_prompt = prompt
        expected = self._persona_hash(pending)
        owner["persona_pending"] = expected
        await self._save_owner(identity, owner)
        self._check_work(record)
        if current is None:
            await finish_owned(
                asyncio.create_task(
                    self.core.persona_mgr.create_persona(
                        persona_id=owner["persona_id"], system_prompt=prompt
                    )
                )
            )
        elif self._persona_hash(current) != expected:
            await finish_owned(
                asyncio.create_task(
                    self.core.persona_mgr.update_persona(
                        persona_id=owner["persona_id"], system_prompt=prompt
                    )
                )
            )
        owner.update(persona_hash=expected, persona_pending=None)
        await self._save_owner(identity, owner)
        output.update(status="completed", completed=1)
        await self._save(record)

    async def _write_knowledge(self, record: dict, identity: str, owner: dict) -> None:
        output = record["outputs"]["knowledge_base"]
        output.update(status="processing", failed=0, error=None, completed=0)
        await self._save(record)
        self._check_work(record)
        await self._identity(record)
        manager = self.core.kb_manager
        kb = (
            await manager.get_kb(owner["kb_id"])
            if owner["kb_id"]
            else await manager.get_kb_by_name(owner["kb_name"])
        )
        if kb is None:
            if owner["kb_id"]:
                raise _error("KNOWLEDGE_BASE_REMOVED")
            kb = await manager.create_kb(
                kb_name=owner["kb_name"],
                embedding_provider_id=DEFAULT_LOCAL_EMBEDDING_PROVIDER_ID,
            )
        await self._identity(record)
        self._check_work(record)
        owner["kb_id"] = kb.kb.kb_id
        output["id"] = kb.kb.kb_id
        await self._save_owner(identity, owner)
        pending = []
        pending_chars = 0

        def failed(exc: Exception) -> None:
            if isinstance(exc, ApiError):
                if exc.data["code"] in {
                    "ACCOUNT_CHANGED",
                    "EMPLOYEE_UNAVAILABLE",
                    "TASK_SUPERSEDED",
                }:
                    raise exc
                output.update(status="conflict", error=exc.data["code"])
            else:
                _report(record, "knowledge_import", exc)
                output["error"] = "KNOWLEDGE_WRITE_FAILED"
            output["failed"] += 1

        async def flush_batch() -> None:
            nonlocal pending_chars
            if not pending:
                return
            self._check_work(record)
            await self._identity(record)
            self._check_work(record)
            for source_id, _, entry, _ in pending:
                owner["documents"][source_id] = entry
            await self._save_owner(identity, owner)
            uploads = [upload for _, upload, _, needed in pending if needed]
            results = {}
            if uploads:
                try:
                    if (
                        len(uploads) == 1
                        and sum(map(len, uploads[0]["pre_chunked_text"]))
                        > KNOWLEDGE_BATCH_CHARS
                    ):
                        upload = uploads[0]
                        current = await kb.get_document(upload["doc_id"])
                        if current is None:
                            results[upload["doc_id"]] = await kb.upload_document(
                                file_content=None, **upload
                            )
                        else:
                            if (
                                await kb.document_fingerprint(upload["doc_id"])
                                != pending[0][2]["document_hash"]
                            ):
                                raise _error("DOCUMENT_CONFLICT")
                            await kb.finalize_document(upload["doc_id"])
                            results[upload["doc_id"]] = current
                    else:
                        results = await kb.upload_documents(uploads)
                except Exception as exc:
                    results = {upload["doc_id"]: exc for upload in uploads}
            await self._identity(record)
            self._check_work(record)
            for _, upload, entry, needed in pending:
                result = results.get(upload["doc_id"])
                if needed and (result is None or isinstance(result, Exception)):
                    failed(
                        result
                        if isinstance(result, Exception)
                        else RuntimeError("A bulk import returned no document receipt.")
                    )
                else:
                    entry["completed"] = True
            # Publish durable new versions before deleting any owned old versions.
            await self._save_owner(identity, owner)
            cleanup_changed = False
            for _, _, entry, _ in pending:
                if not entry["completed"]:
                    continue
                try:
                    for previous in list(entry["cleanup"]):
                        self._check_work(record)
                        if not await kb.delete_document_if_unchanged(
                            previous["doc_id"], previous["document_hash"]
                        ):
                            raise _error("DOCUMENT_CONFLICT")
                        entry["cleanup"].remove(previous)
                        cleanup_changed = True
                    output["completed"] += 1
                except Exception as exc:
                    failed(exc)
            await self._identity(record)
            self._check_work(record)
            if cleanup_changed:
                await self._save_owner(identity, owner)
            await self._save(record)
            pending.clear()
            pending_chars = 0

        for item in await self._materials(record):
            self._check_work(record)
            content_hash = digest(item)
            source_key = digest([item["source_id"], content_hash])
            doc_id = str(
                uuid5(NAMESPACE_URL, f"haulbot:virtual-person:{identity}:{source_key}")
            )
            known = owner["documents"].get(item["source_id"])
            metadata = json.dumps(
                {
                    "version_sha256": content_hash,
                    **{
                        key: item[key]
                        for key in (
                            "source_id",
                            "title",
                            "url",
                            "created_at",
                            "modified_at",
                            "sender_id",
                            "owner_authored",
                            "automation",
                        )
                    },
                },
                ensure_ascii=False,
            )
            chunks = [
                f"Source evidence: {metadata}\n\n{item['text'][offset : offset + 1200]}"
                for offset in range(0, len(item["text"]), 1200)
            ]
            file_name = item["title"][:250] + ".md"
            expected = digest(
                {
                    "doc_name": file_name,
                    "file_type": "md",
                    "chunks": [chunk.strip() for chunk in chunks],
                }
            )
            try:
                cleanup = copy.deepcopy(known["cleanup"]) if known else []
                if known is not None:
                    fingerprint = await kb.document_fingerprint(known["doc_id"])
                    if fingerprint is None and known["completed"]:
                        raise _error("DOCUMENT_REMOVED")
                    if (
                        fingerprint is not None
                        and fingerprint != known["document_hash"]
                    ):
                        raise _error("DOCUMENT_CONFLICT")
                    if known["doc_id"] != doc_id:
                        cleanup.append(
                            {
                                "doc_id": known["doc_id"],
                                "document_hash": known["document_hash"],
                            }
                        )
                for previous in cleanup:
                    fingerprint = await kb.document_fingerprint(previous["doc_id"])
                    if (
                        fingerprint is not None
                        and fingerprint != previous["document_hash"]
                    ):
                        raise _error("DOCUMENT_CONFLICT")
                current = await kb.get_document(doc_id)
                if (
                    current is not None
                    and await kb.document_fingerprint(doc_id) != expected
                ):
                    raise _error("DOCUMENT_CONFLICT")
                entry = {
                    "doc_id": doc_id,
                    "document_hash": expected,
                    "completed": current is not None
                    and bool(known and known.get("completed"))
                    and known["doc_id"] == doc_id,
                    "cleanup": cleanup,
                }
            except Exception as exc:
                failed(exc)
                await self._save(record)
                continue
            chars = sum(map(len, chunks))
            if pending and (
                len(pending) >= KNOWLEDGE_BATCH_DOCUMENTS
                or pending_chars + chars > KNOWLEDGE_BATCH_CHARS
            ):
                await flush_batch()
            pending.append(
                (
                    item["source_id"],
                    {
                        "file_name": file_name,
                        "file_type": "md",
                        "pre_chunked_text": chunks,
                        "doc_id": doc_id,
                    },
                    entry,
                    not entry["completed"],
                )
            )
            pending_chars += chars
            if (
                len(pending) >= KNOWLEDGE_BATCH_DOCUMENTS
                or pending_chars >= KNOWLEDGE_BATCH_CHARS
            ):
                await flush_batch()
        await flush_batch()
        if output["status"] != "conflict":
            output["status"] = "failed" if output["failed"] else "completed"
        await self._save(record)

    async def _write_memory(self, record: dict, identity: str) -> None:
        output = record["outputs"]["memory"]
        if not record["_application"]["fact_ids"]:
            output.update(status="completed", completed=0, failed=0, error=None)
            await self._save(record)
            return
        manager = getattr(self.core, "memory_manager", None)
        state = manager.status() if manager is not None else {}
        if not state.get("enabled") or state.get("state") != "ready":
            output.update(
                status="unavailable",
                error="MEMORY_DISABLED"
                if not state.get("enabled")
                else "MEMORY_UNAVAILABLE",
            )
            await self._save(record)
            return
        application = record["_application"]
        if not application["memory"]:
            materials = {
                item["source_id"]: item for item in await self._materials(record)
            }
            facts = {fact["id"]: fact for fact in record["draft"]["facts"]}
            messages = []
            for fact_id in application["fact_ids"]:
                fact = facts[fact_id]
                evidence = [materials[source_id] for source_id in fact["source_ids"]]
                times = [item["created_at"] for item in evidence if item["created_at"]]
                created_at = max(times, key=datetime.fromisoformat) if times else None
                content = (
                    "Owner-reviewed initialization summary"
                    + (
                        " (inference explicitly selected by the owner)"
                        if not fact["supported"]
                        else ""
                    )
                    + ":\n"
                    + fact["text"]
                    + "\nEvidence (original source dates, unknown when absent):\n"
                )
                content += "\n".join(
                    json.dumps(
                        {
                            key: item[key]
                            for key in ("source_id", "title", "url", "created_at")
                        },
                        ensure_ascii=False,
                    )
                    for item in evidence
                )
                messages.append(
                    {
                        "source_id": "virtual-person:"
                        + digest(
                            [fact_id, [digest(item) for item in evidence], content]
                        ),
                        "role": "user",
                        "parts": [{"type": "text", "text": redact(content)}],
                        "created_at": created_at,
                    }
                )
            batches: list[list[dict]] = []
            batch: list[dict] = []
            size = 0
            for message in messages:
                amount = len(json.dumps(message, ensure_ascii=False))
                if batch and (
                    len(batch) >= MEMORY_BATCH_MESSAGES
                    or size + amount > MEMORY_BATCH_CHARS
                ):
                    batches.append(batch)
                    batch, size = [], 0
                batch.append(message)
                size += amount
            if batch:
                batches.append(batch)
            for batch in batches:
                application["memory"].append(
                    {
                        "arguments": {
                            "session_id": source_session_id(
                                "virtual-person:" + identity + ":" + digest(batch)
                            ),
                            "messages": batch,
                        },
                        "task_id": None,
                        "completed": False,
                        "failed": False,
                    }
                )
            await self._save(record)
        output.update(
            status="processing",
            completed=sum(
                len(item["arguments"]["messages"])
                for item in application["memory"]
                if item["completed"]
            ),
            failed=0,
            error=None,
        )
        await self._save(record)

        async def deliver(receipt: dict) -> None:
            amount = len(receipt["arguments"]["messages"])
            self._check_work(record)
            try:
                native_retries = 0
                checked_at = 0.0
                async with asyncio.timeout(MEMORY_BATCH_TIMEOUT):
                    while not receipt["completed"]:
                        self._check_work(record)
                        if (
                            receipt["task_id"] is None
                            or receipt["failed"]
                            or monotonic() - checked_at >= 5
                        ):
                            await self._identity(record)
                            checked_at = monotonic()
                        self._check_work(record)
                        if receipt["failed"]:
                            if native_retries:
                                raise _error("MEMORY_TASK_FAILED")
                            native_retries += 1
                            await self._retry_memory_archive(record, receipt, manager)
                            if receipt["completed"]:
                                break
                        if receipt["task_id"] is None:
                            submitted = await retry_provider_request(
                                "Virtual-person memory submission",
                                lambda: manager.call(
                                    "ingest_turn", copy.deepcopy(receipt["arguments"])
                                ),
                                max_attempts=3,
                                log_error_details=False,
                            )
                            if not submitted.get("task_id") or not submitted.get(
                                "archive_uri"
                            ):
                                raise _error("MEMORY_INVALID_RECEIPT")
                            receipt["task_id"] = submitted["task_id"]
                            receipt["archive_uri"] = submitted["archive_uri"]
                            output["id"] = receipt["task_id"]
                            if submitted.get("status") in {"failed", "cancelled"}:
                                receipt["failed"] = True
                            await self._save(record)
                            # Stop every branch before polling under a changed identity.
                            await self._identity(record)
                            self._check_work(record)
                            if receipt["failed"]:
                                continue
                        status = await self._memory_archive(receipt, manager)
                        if status["status"] == "completed":
                            receipt["completed"] = True
                        elif status["status"] == "failed":
                            receipt["failed"] = True
                            await self._save(record)
                        else:
                            await asyncio.sleep(0.5)
                await self._identity(record)
                self._check_work(record)
                output["completed"] += amount
            except ApiError as exc:
                if exc.data["code"] in {
                    "ACCOUNT_CHANGED",
                    "EMPLOYEE_UNAVAILABLE",
                    "TASK_SUPERSEDED",
                }:
                    raise
                _report(record, "memory_delivery", exc)
                output.update(error="MEMORY_WRITE_FAILED")
                output["failed"] += amount
            except Exception as exc:
                _report(record, "memory_delivery", exc)
                output.update(error="MEMORY_WRITE_FAILED")
                output["failed"] += amount
            await self._save(record)

        await _parallel(
            (receipt for receipt in application["memory"] if not receipt["completed"]),
            deliver,
            MEMORY_CONCURRENCY,
        )
        output["status"] = "failed" if output["failed"] else "completed"
        await self._save(record)

    @staticmethod
    async def _memory_archive(receipt: dict, manager: MemoryManager) -> dict:
        uri = receipt["archive_uri"]
        sid = receipt["arguments"]["session_id"]
        # The URI is a persisted native receipt; validate it before reading its archive.
        match = re.fullmatch(
            r"viking://user/owner/sessions/"
            + re.escape(sid)
            + r"/history/(archive_[0-9]+)",
            str(uri),
        )
        if match is None:
            raise _error("MEMORY_INVALID_RECEIPT")
        archive = await retry_provider_request(
            "Virtual-person memory receipt",
            lambda: manager.call(
                "sessions.archive", {"session_id": sid, "archive_id": match[1]}
            ),
            max_attempts=3,
            log_error_details=False,
        )
        if (
            archive.get("archive_id") != match[1]
            or archive.get("status") not in {"pending", "completed", "failed"}
            or not re.fullmatch(r"[0-9a-f]{64}", str(archive.get("messages_sha256")))
        ):
            raise _error("MEMORY_INVALID_RECEIPT")
        return archive

    async def _retry_memory_archive(
        self, record: dict, receipt: dict, manager: MemoryManager
    ) -> None:
        archive = await self._memory_archive(receipt, manager)
        if archive["status"] == "completed":
            receipt.update(completed=True, failed=False)
        else:
            result = await retry_provider_request(
                "Virtual-person memory retry",
                lambda: manager.call(
                    "tasks.retry",
                    {
                        "session_id": receipt["arguments"]["session_id"],
                        "archive_id": archive["archive_id"],
                        "messages_sha256": archive["messages_sha256"],
                    },
                ),
                max_attempts=3,
                log_error_details=False,
            )
            receipt.update(
                task_id=result.get("task_id"),
                archive_uri=result.get("archive_uri", receipt["archive_uri"]),
                completed=result.get("status") == "completed",
                failed=False,
            )
            if not receipt["completed"] and not receipt["task_id"]:
                raise _error("MEMORY_INVALID_RECEIPT")
        record["outputs"]["memory"]["id"] = receipt["task_id"]
        await self._save(record)

    async def _write_output(
        self, record: dict, name: str, operation: Callable[[], Awaitable[None]]
    ) -> None:
        if record["outputs"][name]["status"] == "completed":
            return
        started = monotonic()
        self._check_work(record)
        await self._identity(record)
        try:
            await operation()
        except ApiError as exc:
            if exc.data["code"] in {
                "EMPLOYEE_UNAVAILABLE",
                "ACCOUNT_CHANGED",
                "TASK_SUPERSEDED",
            }:
                raise
            record["outputs"][name].update(
                status="conflict", failed=1, error=exc.data["code"]
            )
            await self._save(record)
        except Exception as exc:
            _report(record, name, exc)
            record["outputs"][name].update(
                status="failed",
                failed=1,
                error={
                    "persona": "PERSONA_WRITE_FAILED",
                    "knowledge_base": "KNOWLEDGE_WRITE_FAILED",
                    "memory": "MEMORY_WRITE_FAILED",
                }[name],
            )
            await self._save(record)
        logger.info(
            "Virtual-person output finished task_id=%s output=%s outcome=%s "
            "elapsed_seconds=%.3f",
            record["id"],
            name,
            record["outputs"][name]["status"],
            monotonic() - started,
        )

    async def _apply_outputs(self, record: dict) -> None:
        identity, owner = await self._owner(record)
        if owner["application_task_id"] != record["id"]:
            raise _error("TASK_SUPERSEDED")
        record.update(status="applying", stage="applying")
        await self._save(record)

        operations = [
            asyncio.create_task(
                self._write_output(
                    record,
                    "persona",
                    lambda: self._write_persona(record, identity, owner),
                )
            ),
            asyncio.create_task(
                self._write_output(
                    record,
                    "knowledge_base",
                    lambda: self._write_knowledge(record, identity, owner),
                )
            ),
            asyncio.create_task(
                self._write_output(
                    record, "memory", lambda: self._write_memory(record, identity)
                )
            ),
        ]
        try:
            await asyncio.gather(*operations)
        finally:
            for operation in operations:
                if not operation.done() and not operation.cancelling():
                    operation.cancel()
            await finish_owned(asyncio.gather(*operations, return_exceptions=True))
        await self._identity(record)
        record["status"] = (
            "completed"
            if all(
                output["status"] == "completed" for output in record["outputs"].values()
            )
            and not record["issues"]
            and all(progress["done"] for progress in record["_sources"].values())
            else "partial"
        )
        record["stage"] = "finished"
        await self._save(record)

    async def start(self, provider_id: str) -> dict:
        await self.initialize()
        async with self._lock:
            if self._closed:
                raise _error("SERVICE_CLOSED", 503)
            if self._provider(provider_id) is None:
                raise _error("MODEL_UNAVAILABLE", 409)
            connection = self._connection()
            if connection is None:
                raise _error("EMPLOYEE_UNAVAILABLE", 503)
            try:
                identity = await connection.initialization_identity()
            except Exception as exc:
                raise _error("EMPLOYEE_UNAVAILABLE", 503) from exc
            if (
                not identity.get("authorized")
                or not identity.get("tenant_key")
                or not identity.get("open_id")
            ):
                raise _error("EMPLOYEE_UNAVAILABLE", 409)
            for record in self._tasks.values():
                worker = self._workers.get(record["id"])
                if (
                    record["status"] in {"completed", "partial", "failed", "cancelled"}
                    and worker is not None
                    and not worker.done()
                ):
                    await asyncio.shield(asyncio.gather(worker, return_exceptions=True))
                if (
                    record["status"] in ACTIVE | {"ready"}
                    or worker is not None
                    and not worker.done()
                ):
                    if record["provider_id"] == provider_id and record["_identity"] == [
                        identity["tenant_key"],
                        identity["open_id"],
                    ]:
                        return self._public(record)
                    raise _error("TASK_BUSY")
            record = {
                "id": uuid4().hex,
                "status": "collecting",
                "stage": "messages",
                "provider_id": provider_id,
                "account_name": str(identity.get("name") or ""),
                "created_at": _now(),
                "updated_at": _now(),
                "use_collected": False,
                "counts": {
                    source: dict.fromkeys(
                        ("discovered", "fetched", "skipped", "failed"), 0
                    )
                    for source in SOURCES
                },
                "issues": [],
                "draft": None,
                "outputs": {
                    key: _output() for key in ("persona", "knowledge_base", "memory")
                },
                "_identity": [identity["tenant_key"], identity["open_id"]],
                "_sources": {
                    source: {
                        "cursor": None,
                        "done": False,
                        "retry": False,
                        "failure_code": None,
                    }
                    for source in SOURCES
                },
                "_materials": {},
                "_analysis": [],
                "_merges": [],
                "_analysis_total": None,
                "_merge_total": None,
                "_analysis_plan": None,
                "_analysis_budget": None,
            }
            self._tasks[record["id"]] = record
            await self._save(record)
            self._schedule(record)
            return self._public(record)

    def _schedule(self, record: dict, *, recovering: bool = False) -> None:
        if self._closed or record["provider_id"] is None:
            return
        existing = self._workers.get(record["id"])
        if existing is not None and not existing.done():
            return
        self._workers[record["id"]] = asyncio.create_task(
            self._run(record, recovering=recovering),
            name=f"virtual-person-{record['id']}",
        )

    def _issue(self, record: dict, source: str, code: str, count: int = 1) -> None:
        code = (
            code
            if re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", code)
            else "SOURCE_UNAVAILABLE"
        )
        for issue in record["issues"]:
            if issue["source"] == source and issue["code"] == code:
                issue["count"] += count
                return
        record["issues"].append({"source": source, "code": code, "count": count})

    async def _identity(self, record: dict) -> EmployeeConnection:
        connection = self._connection()
        if connection is None:
            raise _error("EMPLOYEE_UNAVAILABLE")
        try:
            identity = await connection.initialization_identity()
        except Exception as exc:
            raise _error("EMPLOYEE_UNAVAILABLE") from exc
        if not identity.get("authorized"):
            raise _error("EMPLOYEE_UNAVAILABLE")
        if [identity.get("tenant_key"), identity.get("open_id")] != record["_identity"]:
            raise _error("ACCOUNT_CHANGED")
        return connection

    async def _snapshot(self, record: dict, material: dict) -> str:
        name = digest(material) + ".json"
        path = self.root / record["id"] / name

        def write():
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".source-")
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    json.dump(material, stream, ensure_ascii=False)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, path)
            finally:
                Path(temporary).unlink(missing_ok=True)

        writing = asyncio.create_task(asyncio.to_thread(write))
        await finish_owned(writing)
        return name

    async def _materials(self, record: dict) -> list[dict]:
        names = list(record["_materials"].values())

        def read() -> list[dict]:
            return [
                json.loads(
                    (self.root / record["id"] / name).read_text(encoding="utf-8")
                )
                for name in names
            ]

        reading = asyncio.create_task(asyncio.to_thread(read))
        return await finish_owned(reading)

    async def _collect(self, record: dict) -> None:
        started = monotonic()
        record.update(status="collecting", stage="collecting")
        await self._save(record)

        async def collect(source: str) -> None:
            progress = record["_sources"][source]
            while not progress["done"]:
                if record.get("use_collected"):
                    return

                async def read_page() -> dict | None:
                    self._check_work(record)
                    connection = await self._identity(record)
                    self._check_work(record)
                    if record.get("use_collected"):
                        return None
                    try:
                        return await connection.collect_initialization_page(
                            source,
                            copy.deepcopy(progress["cursor"]),
                            end_time=record["created_at"],
                        )
                    except Exception as exc:
                        if getattr(exc, "code", None) == "SOURCE_FAILED":
                            raise ConnectionError(
                                "Feishu collection temporarily failed"
                            ) from exc
                        raise

                try:
                    page = await retry_provider_request(
                        "Virtual-person collection",
                        read_page,
                        max_attempts=3,
                        log_error_details=False,
                    )
                    if page is None:
                        return
                except Exception as exc:
                    await self._identity(record)
                    code = (
                        "SOURCE_FAILED"
                        if is_connection_error(exc)
                        else "SOURCE_UNAVAILABLE"
                    )
                    self._issue(record, source, code)
                    record["counts"][source]["failed"] += 1
                    progress.update(done=True, retry=True, failure_code=code)
                    await self._save(record)
                    break
                delta = {
                    key: max(0, int(page.get(key, 0)))
                    for key in ("discovered", "skipped", "failed")
                }
                issues = list(page.get("issues", []))
                updates = {}
                for item in page.get("items", []):
                    try:
                        normalized = normalize_material(
                            item, source, record["_identity"][1]
                        )
                    except (ValueError, TypeError):
                        delta["failed"] += 1
                        issues.append({"code": "INVALID_SOURCE"})
                        continue
                    source_id = normalized["source_id"]
                    snapshot = await self._snapshot(record, normalized)
                    updates[source_id] = snapshot
                # A page's counters and cursor become durable together, after all snapshots.
                counts = record["counts"][source]
                for key, amount in delta.items():
                    counts[key] += amount
                counts["fetched"] += len(set(updates) - set(record["_materials"]))
                record["_materials"].update(updates)
                for issue in issues:
                    self._issue(
                        record,
                        source,
                        str(issue.get("code", "SOURCE_UNAVAILABLE")),
                        max(1, int(issue.get("count", 1))),
                    )
                next_cursor = page.get("next_cursor")
                if next_cursor is not None and next_cursor == progress["cursor"]:
                    self._issue(record, source, "INCOMPLETE_PAGINATION")
                    progress["done"] = True
                else:
                    progress.update(cursor=next_cursor, done=next_cursor is None)
                await self._save(record)

        await _parallel(SOURCES, collect, len(SOURCES))
        logger.info(
            "Virtual-person collection completed task_id=%s materials=%s "
            "elapsed_seconds=%.3f",
            record["id"],
            len(record["_materials"]),
            monotonic() - started,
        )

    async def _analyze(self, record: dict) -> None:
        started = monotonic()
        record.update(status="analyzing", stage="analyzing")
        await self._save(record)
        materials = await self._materials(record)
        if not materials:
            raise _error("NO_MATERIALS")
        model = self._provider(record["provider_id"])
        if model is None:
            raise _error("MODEL_UNAVAILABLE")
        cache = {}
        for previous in self._tasks.values():
            if previous["_identity"] == record["_identity"]:
                for notes in [previous["_analysis"], *previous["_merges"]]:
                    for note in notes:
                        if note is not None:
                            cache[note["_input_hash"]] = note
        try:
            budget = analysis_budget(
                getattr(model, "provider_config", {}).get("max_context_tokens", 0)
            )
            plan = record.get("_analysis_plan")
            if plan is None:
                if any(note is None for note in record["_analysis"]):
                    raise ValueError("An indexed analysis checkpoint requires its plan")
                parts = await asyncio.to_thread(analysis_parts, materials)
                plan = await asyncio.to_thread(
                    analysis_plan,
                    parts,
                    budget,
                    completed_prefix=len(record["_analysis"]),
                )
            batches = await asyncio.to_thread(
                analysis_batches, materials, budget, plan=plan
            )
        except (ValueError, TypeError) as exc:
            raise _error("ANALYSIS_LIMIT") from exc
        record["_analysis_plan"] = plan
        record["_analysis_budget"] = budget
        record["_analysis_total"] = len(batches)
        record["_merge_total"] = 0 if len(batches) == 1 else None
        record["_analysis"].extend([None] * (len(batches) - len(record["_analysis"])))
        await self._save(record)

        async def analyze(index: int) -> None:
            batch = batches[index]
            allowed = {item["source_id"]: item for item in batch}
            note = await self._analysis_note(
                record, model, {"materials": batch}, allowed, cache
            )
            record["_analysis"][index] = note
            await self._save(record)

        await _parallel(
            (index for index, note in enumerate(record["_analysis"]) if note is None),
            analyze,
            ANALYSIS_CONCURRENCY,
        )
        indexed = {item["source_id"]: item for item in materials}
        notes = record["_analysis"]
        level = 0
        while len(notes) > 1:
            if len(record["_merges"]) <= level:
                record["_merges"].append([])
            merged = record["_merges"][level]
            try:
                groups = merge_groups(notes, budget=min(MERGE_CHARS, budget))
            except ValueError as exc:
                raise _error("ANALYSIS_LIMIT") from exc
            del merged[len(groups) :]
            merged.extend([None] * (len(groups) - len(merged)))

            async def merge(index: int) -> None:
                group = groups[index]
                await self._identity(record)
                self._check_work(record)
                if len(group) == 1:
                    if (
                        merged[index] is not None
                        and merged[index]["_input_hash"] == group[0]["_input_hash"]
                    ):
                        return
                    combined = copy.deepcopy(group[0])
                else:
                    payload = {
                        "analyses": [
                            {
                                key: value
                                for key, value in note.items()
                                if not key.startswith("_")
                            }
                            for note in group
                        ]
                    }
                    if merged[index] is not None and merged[index][
                        "_input_hash"
                    ] == _analysis_key(model, payload):
                        return
                    source_ids = list(
                        dict.fromkeys(
                            source_id
                            for note in group
                            for source_id in note["_source_ids"]
                        )
                    )
                    combined = await self._analysis_note(
                        record,
                        model,
                        payload,
                        {key: indexed[key] for key in source_ids},
                        cache,
                    )
                merged[index] = combined
                await self._save(record)

            await _parallel(
                range(len(groups)),
                merge,
                ANALYSIS_CONCURRENCY,
            )
            notes = merged
            level += 1
        del record["_merges"][level:]
        record["_merge_total"] = sum(len(notes) for notes in record["_merges"])
        record["draft"], omitted = combine_analysis(
            record["_analysis"], indexed, notes[0]
        )
        for code, count in omitted.items():
            if count:
                self._issue(record, "analysis", code, count)
        record.update(status="ready", stage="ready")
        await self._save(record)
        logger.info(
            "Virtual-person analysis completed task_id=%s batches=%s merge_groups=%s "
            "concurrency=%s elapsed_seconds=%.3f",
            record["id"],
            len(batches),
            record["_merge_total"],
            ANALYSIS_CONCURRENCY,
            monotonic() - started,
        )

    async def _analysis_note(
        self, record: dict, model: Provider, payload: dict, allowed: dict, cache: dict
    ) -> dict:
        self._check_work(record)
        config = getattr(model, "provider_config", {})
        key = _analysis_key(model, payload)
        if key in cache:
            await self._identity(record)
            self._check_work(record)
            return copy.deepcopy(cache[key])
        prompt = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        budget = record.get("_analysis_budget") or analysis_budget(
            config.get("max_context_tokens", 0)
        )
        if "analyses" in payload:
            budget = min(MERGE_CHARS, budget)
        if len(prompt) > budget:
            raise _error("ANALYSIS_LIMIT")
        system_prompt = SYSTEM_PROMPT
        async with asyncio.timeout(120):
            for attempt in range(2):
                self._check_work(record)

                async def request():
                    self._check_work(record)
                    await self._identity(record)
                    self._check_work(record)
                    return await model.text_chat(
                        prompt=prompt,
                        system_prompt=system_prompt,
                        func_tool=None,
                        contexts=[],
                        request_max_retries=1,
                    )

                response = await retry_provider_request(
                    "Virtual-person analysis",
                    request,
                    max_attempts=3,
                    log_error_details=False,
                )
                self._check_work(record)
                text = response.completion_text
                try:
                    note = parse_analysis(text, allowed)
                except AnalysisValidationError as exc:
                    logger.warning(
                        "Virtual-person analysis rejected task_id=%s phase=%s "
                        "attempt=%s reason=%s output_chars=%s",
                        record["id"],
                        "merge" if "analyses" in payload else "batch",
                        attempt + 1,
                        str(exc),
                        len(text) if isinstance(text, str) else 0,
                    )
                    if attempt:
                        raise _error("INVALID_ANALYSIS") from exc
                    system_prompt = SYSTEM_PROMPT + (
                        f"\nThe previous output failed validation ({exc}). "
                        "Regenerate from the same input. Return only a complete JSON "
                        "object matching all field types and length limits. Use only "
                        "exact supplied source IDs; never invent or repair IDs. "
                        "Use empty arrays when evidence is unavailable."
                    )
                else:
                    break
        await self._identity(record)
        self._check_work(record)
        note.update(_source_ids=list(allowed), _input_hash=key)
        cache[key] = copy.deepcopy(note)
        return note

    async def _run(self, record: dict, *, recovering: bool = False) -> None:
        try:
            while recovering:
                try:
                    await self._identity(record)
                    break
                except ApiError as exc:
                    if exc.data["code"] != "EMPLOYEE_UNAVAILABLE":
                        raise
                    record.update(status="paused", stage="waiting_employee")
                    await self._save(record)
                    await asyncio.sleep(1)
            await self._identity(record)
            if record.get("_application"):
                await self._apply_outputs(record)
                return
            if record["draft"] is not None:
                record.update(status="ready", stage="ready")
                await self._save(record)
            else:
                if not record.get("use_collected"):
                    await self._collect(record)
                if record.get("use_collected"):
                    # Approval already covers the saved source snapshot, so index it
                    # while the independent persona/fact analysis is running.
                    identity, owner = await self._owner(record)
                    self._check_owner_task(record, owner)
                    owner["application_task_id"] = record["id"]
                    await self._save_owner(identity, owner)

                    async def analyze_approved() -> None:
                        await self._analyze(record)
                        if (
                            record["outputs"]["knowledge_base"]["status"]
                            == "processing"
                        ):
                            record.update(status="applying", stage="applying")
                            await self._save(record)

                    preparations = [
                        asyncio.create_task(analyze_approved()),
                        asyncio.create_task(
                            self._write_output(
                                record,
                                "knowledge_base",
                                lambda: self._write_knowledge(record, identity, owner),
                            )
                        ),
                    ]
                    try:
                        await asyncio.gather(*preparations)
                    finally:
                        for preparation in preparations:
                            if not preparation.done() and not preparation.cancelling():
                                preparation.cancel()
                        await finish_owned(
                            asyncio.gather(*preparations, return_exceptions=True)
                        )
                    record.update(status="ready", stage="ready")
                    await self._save(record)
                else:
                    await self._analyze(record)
            if record.get("use_collected"):
                try:
                    await self.apply(record["id"])
                finally:
                    record = self._get(record["id"])
                await self._apply_outputs(record)
        except asyncio.CancelledError:
            if record["status"] != "cancelled":
                record.update(status="paused", stage="paused")
            await self._save(record)
            raise
        except ApiError as exc:
            code = exc.data["code"]
            self._issue(record, "task", code)
            record.update(
                status="paused"
                if code in {"EMPLOYEE_UNAVAILABLE", "ACCOUNT_CHANGED"}
                else "failed",
                stage=code,
            )
            await self._save(record)
        except Exception as exc:
            _report(record, "initialization", exc)
            self._issue(record, "task", "INITIALIZATION_FAILED")
            record.update(status="failed", stage="INITIALIZATION_FAILED")
            await self._save(record)
