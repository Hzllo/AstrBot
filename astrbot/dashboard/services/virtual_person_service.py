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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING
from uuid import NAMESPACE_URL, uuid4, uuid5

from astrbot.core import logger
from astrbot.core.config.default import DEFAULT_CONFIG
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
    CATEGORY_PROMPT,
    EXTRACTION_PROMPT,
    PERSONA_CHARS,
    PERSONA_PROMPT,
    RELATION_PROMPT,
    TOPIC_PROMPT,
    AnalysisValidationError,
    analysis_batches,
    analysis_budget,
    analysis_parts,
    analysis_plan,
    atom_text,
    build_draft,
    category_payload,
    cluster_atoms,
    collection_stats,
    digest,
    knowledge_atoms,
    memory_facts,
    normalize_material,
    parse_analysis,
    parse_categories,
    parse_persona,
    parse_relation,
    parse_topic,
    persona_payload,
    persona_samples,
    profile_candidates,
    profile_observations,
    relation_fact,
    relation_payload,
    relation_subjects,
    render_window,
    single_topic,
    speech_stats,
    topic_markdown,
    topic_payload,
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
# Each model request gets its own bound: slow free-tier models need about 100s per
# full extraction window under the analysis concurrency, with a long tail beyond that.
MODEL_REQUEST_TIMEOUT = 300
MEMORY_CONCURRENCY = 2
MEMORY_BATCH_MESSAGES = 50
MEMORY_BATCH_CHARS = 24000
MEMORY_BATCH_TIMEOUT = 600
KNOWLEDGE_BATCH_DOCUMENTS = 32
KNOWLEDGE_BATCH_CHARS = 262144
COLLECTION_WINDOW = timedelta(days=365)
DOCUMENT_ORIGINS = ("search", "drive", "wiki")
# The window rule is part of the recipe: derived analysis of other windows is invalid.
# Per-task bounds stay out so unchanged in-window sources still reuse analysis by input hash.
ANALYSIS_CONTRACT = digest(
    [
        EXTRACTION_PROMPT,
        TOPIC_PROMPT,
        CATEGORY_PROMPT,
        RELATION_PROMPT,
        PERSONA_PROMPT,
        "compact-transcript-topics-persona-v3",
        f"window-{COLLECTION_WINDOW.days}d-documents-by-modified-lower-bound",
    ]
)
EMPLOYEE_PLATFORM = "feishu_employee"
# Profile sections owned by the default profile: Bots, model credentials and system
# settings. A copied employee profile takes stock defaults for them.
GLOBAL_SECTIONS = frozenset(
    {
        "platform",
        "provider",
        "provider_sources",
        "dashboard",
        "callback_api_base",
        "disable_metrics",
        "http_proxy",
        "no_proxy",
        "log_file_enable",
        "log_file_max_mb",
        "log_file_path",
        "log_level",
        "pip_install_arg",
        "pypi_index_url",
        "temp_dir_max_size",
        "timezone",
        "trace_db_max_mb",
        "trace_db_path",
        "trace_enable",
        "trace_retention_days",
    }
)


def _profile_copy(source: dict) -> dict:
    config = copy.deepcopy(DEFAULT_CONFIG)
    config.update(
        {
            key: copy.deepcopy(value)
            for key, value in source.items()
            if key not in GLOBAL_SECTIONS
        }
    )
    return config


# Collector issues that leave a source finished but its results incomplete.
# Out-of-window and undated documents are ordinary skips.
INCOMPLETE_ISSUES = frozenset(
    {"INCOMPLETE_PAGINATION", "SEARCH_INCOMPLETE", "INVALID_SOURCE"}
)


def _collection_complete(record: dict) -> bool:
    """Whether every source was read in full, so absent sources really are gone."""
    sources = record.get("_sources")
    counts = record.get("counts")
    if not isinstance(sources, dict) or not isinstance(counts, dict):
        return False
    for source in SOURCES:
        progress = sources.get(source)
        if (
            not isinstance(progress, dict)
            or progress.get("done") is not True
            or progress.get("retry")
            or progress.get("failure_code")
            or counts.get(source, {}).get("failed", 1) != 0
        ):
            return False
    return not any(
        issue["source"] in SOURCES and issue["code"] in INCOMPLETE_ISSUES
        for issue in record.get("issues", [])
    )


# Codes that end a whole worker rather than one batch or synthesis unit.
STOPPING = {"ACCOUNT_CHANGED", "EMPLOYEE_UNAVAILABLE", "TASK_SUPERSEDED"}


def _in_window(material: dict, record: dict) -> bool:
    """Keep archived sources inside the task's frozen window.

    Documents use their last edit time and only the lower bound: a document
    edited after task creation is still fetched, at its current version.
    Meetings may lack a time because their discovery search is already windowed
    by the source; records created before the window existed keep nothing.
    """
    start = record.get("start_time")
    if start is None:
        return False
    if material["kind"] == "documents":
        when = material.get("modified_at") or material.get("created_at")
        return when is not None and datetime.fromisoformat(
            start
        ) <= datetime.fromisoformat(when)
    when = material.get("created_at")
    if when is None:
        return material["kind"] == "meetings"
    return (
        datetime.fromisoformat(start)
        <= datetime.fromisoformat(when)
        <= datetime.fromisoformat(record["created_at"])
    )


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


def _extracting(record: dict) -> bool:
    return (
        record["status"] == "analyzing"
        and record["stage"] == "analyzing"
        and record.get("draft") is None
        and not record.get("_analysis_stop")
    )


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _output() -> dict:
    return {"status": "pending", "id": None, "completed": 0, "failed": 0, "error": None}


def _pause_outputs(record: dict) -> bool:
    """Settle interrupted outputs without discarding their committed receipts."""
    changed = False
    for output in record["outputs"].values():
        if output["status"] == "processing":
            output.update(
                status="paused", error=output["error"] or "OUTPUT_INTERRUPTED"
            )
            changed = True
    return changed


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


def _analysis_key(model: Provider, payload: str, prompt: str) -> str:
    config = getattr(model, "provider_config", {})
    signature = [
        model.get_model(),
        {key: config.get(key) for key in ("id", "type", "api_base")},
    ]
    return digest([signature, prompt, payload])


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

    @staticmethod
    def _adopt_analysis_contract(record: dict) -> bool:
        if (
            record.get("_application")
            or record.get("_analysis_contract") == ANALYSIS_CONTRACT
        ):
            return False
        # Distributed trial checkpoints lack curated knowledge and evidenced profiles.
        # Their source archive and managed resource ledger remain authoritative.
        record.update(
            _analysis_contract=ANALYSIS_CONTRACT,
            _analysis=[],
            _analysis_plan=None,
            _analysis_total=None,
            _analysis_failures={},
            _merges={},
            _merge_total=None,
            _merge_failures={},
            _knowledge_total=None,
            draft=None,
        )
        record["issues"] = [
            issue for issue in record["issues"] if issue["source"] != "task"
        ]
        for output in record["outputs"].values():
            output.update(status="pending", completed=0, failed=0, error=None)
        if "start_time" not in record:
            # Archives collected before the one-year window lack conversation fields;
            # the owner starts a new collection instead of resuming or reusing them.
            record.update(status="failed", stage="TASK_SUPERSEDED")
        elif record["status"] not in ACTIVE | {"paused", "cancelled"}:
            record.update(status="failed", stage="CURATION_REQUIRED")
        return True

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
                if record["status"] not in ACTIVE and _pause_outputs(record):
                    await self._persist(record["id"], "task", record)
                if isinstance(record.get("_merges"), list):
                    # Frozen historical results kept level lists; progress reads a mapping.
                    record["_merges"] = {}
                if self._adopt_analysis_contract(record):
                    await self._persist(record["id"], "task", record)
                    # Upgrade outcome for collection diagnostics: status codes only.
                    logger.info(
                        "VP_TASK_UPGRADE task_id=%s upgrade=%s",
                        record["id"],
                        json.dumps(
                            {"status": record["status"], "stage": record["stage"]},
                            separators=(",", ":"),
                        ),
                    )
                if (
                    record.get("_application")
                    and record.get("_analysis_contract") != ANALYSIS_CONTRACT
                    and record["status"] != "completed"
                ):
                    record.update(status="failed", stage="CURATION_REQUIRED")
                    _pause_outputs(record)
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
                interrupted = _pause_outputs(record)
                if record["status"] in ACTIVE:
                    record.update(status="paused", stage="paused")
                    interrupted = True
                if interrupted:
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
        if result.get("draft"):
            view = result["draft"]
            requires_curation = "knowledge" not in view
            for field in ("knowledge", "profile", "categories", "examples"):
                view.setdefault(field, [])
            view.setdefault(
                "persona_error", "CURATION_REQUIRED" if requires_curation else None
            )
            for fact in view["facts"]:
                fact.setdefault("as_of", None)
                fact.setdefault("status", "uncertain")
        application = record.get("_application")
        result["review"] = (
            {
                "persona_prompt": application["persona_prompt"],
                "memory_fact_ids": copy.deepcopy(application["fact_ids"]),
                "apply_to_employee": application.get("apply_to_employee", False),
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
                "failed": len(record.get("_analysis_failures", {})),
            },
            "merge": {
                "completed": sum(
                    not note.get("_error") for note in record["_merges"].values()
                ),
                "total": record.get("_merge_total"),
                "failed": len(record.get("_merge_failures", {})),
            },
            "knowledge_base": {
                "completed": record["outputs"]["knowledge_base"]["completed"],
                "total": record.get("_knowledge_total"),
                "failed": record["outputs"]["knowledge_base"]["failed"],
            },
            "memory": {
                "completed": record["outputs"]["memory"]["completed"],
                "total": len(application["fact_ids"]) if application else None,
                "failed": record["outputs"]["memory"]["failed"],
            },
        }
        counters = record["_sources"]["documents"].get("counters", {})
        result["window"] = (
            {
                "start": record["start_time"],
                "end": record["created_at"],
                "documents_outside_window": sum(
                    counters.get(f"documents_{origin}_outside_window", 0)
                    for origin in DOCUMENT_ORIGINS
                ),
                "documents_undated": sum(
                    counters.get(f"documents_{origin}_undated", 0)
                    for origin in DOCUMENT_ORIGINS
                ),
            }
            if record.get("start_time")
            else None
        )
        result["can_use_collected"] = (
            bool(record["_materials"])
            and application is None
            and record["stage"] != "TASK_SUPERSEDED"
            and (
                not result["use_collected"]
                and record["status"]
                in {"collecting", "analyzing", "cancelled", "paused", "failed", "ready"}
                # An approved extraction can still stop its remaining batches.
                or _extracting(record)
            )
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
            and not (
                application and record.get("_analysis_contract") != ANALYSIS_CONTRACT
            )
            and (
                record["status"] in {"partial", "failed", "paused", "cancelled"}
                or record["status"] == "ready"
                and not result["use_collected"]
                and (
                    any(progress["retry"] for progress in record["_sources"].values())
                    or bool(record.get("_analysis_failures"))
                    or bool(record.get("_merge_failures"))
                )
            )
            and (
                application is None
                or record.get("use_collected")
                and bool(
                    record.get("_analysis_failures") or record.get("_merge_failures")
                )
                or any(
                    issue["code"] == "EMPLOYEE_BINDING_FAILED"
                    for issue in record["issues"]
                )
                or any(
                    output["status"] != "completed"
                    and not (
                        output["status"] == "unavailable"
                        and output["error"]
                        in {
                            "NO_PERSONA_EVIDENCE",
                            "PERSONA_TOO_LONG",
                            "PERSONA_GENERATION_FAILED",
                        }
                    )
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

    async def use_collected(
        self, task_id: str, provider_id: str, apply_to_employee: bool = True
    ) -> dict:
        """Approve generation and application using the task's saved materials."""
        await self.initialize()
        async with self._lock:
            if self._closed:
                raise _error("SERVICE_CLOSED", 503)
            record = self._get(task_id)
            self._exclusive(task_id)
            await self._identity(record)
            approved = bool(record.get("use_collected"))
            # Repeated during an approved extraction, this request stops the
            # remaining batches and generates from the completed ones.
            stopping = (
                approved
                and _extracting(record)
                and provider_id == record["provider_id"]
            )
            if approved or record.get("_application"):
                if record["provider_id"] != provider_id:
                    raise _error("APPLICATION_FROZEN")
                if not stopping or record.get("_application"):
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
            if record.get("use_collected") and not stopping:
                return self._public(record)
            # The cancelled extraction worker has just paused the task it stops.
            if not stopping and not self._public(record)["can_use_collected"]:
                raise _error("TASK_NOT_READY")

            async def publish():
                record["provider_id"] = provider_id
                record["apply_to_employee"] = apply_to_employee
                if stopping:
                    # Unfinished batches become retryable failures; see _analyze.
                    record["_analysis_stop"] = True
                if changed_model:
                    record.update(
                        _analysis=[],
                        _merges={},
                        draft=None,
                        _analysis_total=None,
                        _merge_total=None,
                        _analysis_plan=None,
                        _analysis_budget=None,
                        _analysis_failures={},
                        _merge_failures={},
                        _knowledge_total=None,
                    )
                record["use_collected"] = True
                if record["status"] == "collecting":
                    record["stage"] = "finishing_collection"
                else:
                    record.update(status="analyzing", stage="analyzing")
                try:
                    await self._save(record)
                except Exception as exc:
                    record["use_collected"] = approved
                    record.pop("_analysis_stop", None)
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
                and not record.get("_analysis_failures")
                and not record.get("_merge_failures")
            ):
                return self._public(record)
            # A retry runs every unfinished batch, including those an owner stopped.
            record.pop("_analysis_stop", None)
            if record.get("_application"):
                if record.get("use_collected") and (
                    record.get("_analysis_failures") or record.get("_merge_failures")
                ):
                    record["_pending_memory"] = copy.deepcopy(
                        record["_application"]["memory"]
                    )
                    record["_application"] = None
                    record["draft"] = None
                    record["_knowledge_total"] = None
                    for output in record["outputs"].values():
                        output.update(
                            status="pending", completed=0, failed=0, error=None
                        )
                    record.update(status="analyzing", stage="analyzing")
                    await self._save(record)
                    self._schedule(record)
                    return self._public(record)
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
                    _merges={},
                    _analysis_total=None,
                    _merge_total=None,
                    _analysis_plan=None,
                    _analysis_budget=None,
                    _analysis_failures={},
                    _merge_failures={},
                    _knowledge_total=None,
                    status="collecting",
                    stage="resuming",
                )
                await self._save(record)
                self._schedule(record)
            elif record.get("_analysis_failures") or record.get("_merge_failures"):
                record.update(draft=None, status="analyzing", stage="analyzing")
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
        apply_to_employee: bool | None = None,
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
            has_persona = bool(draft["persona_prompt"].strip())
            if (
                not isinstance(prompt, str)
                or len(prompt.strip()) > PERSONA_CHARS
                or not prompt.strip()
                and has_persona
                and not draft.get("persona_error")
            ):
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
            if not isinstance(selected, list) or any(
                not isinstance(identifier, str) or identifier not in facts
                for identifier in selected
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
                "memory": candidate.pop("_pending_memory", []),
                # Saving defaults to binding the results to the Feishu employee Bots.
                "apply_to_employee": record.get("apply_to_employee", True)
                if apply_to_employee is None
                else apply_to_employee,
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
            "memory_facts": [],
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
        if not record["_application"]["persona_prompt"]:
            output.update(
                status="unavailable",
                completed=0,
                failed=0,
                error=record["draft"].get("persona_error") or "NO_PERSONA_EVIDENCE",
            )
            await self._save(record)
            return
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
        draft = record.get("draft")
        if not isinstance(draft, dict) or not isinstance(draft.get("knowledge"), list):
            raise _error("CURATION_REQUIRED")
        topics = draft["knowledge"]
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
        materials = {item["source_id"]: item for item in await self._materials(record)}
        locale = get_config_locale(getattr(self.core, "astrbot_config", {}))
        analysis_failed = bool(record["_analysis_failures"])
        # Only a failed topic document can leave old knowledge unreplaced.
        merge_failed = any(
            str(key).startswith("topic:") for key in record.get("_merge_failures", {})
        )
        covered = (
            set(materials) - set(record["_analysis_uncovered_sources"])
            if "_analysis_uncovered_sources" in record
            else set()
            if analysis_failed
            else set(materials)
        )
        # After a complete collection, a source absent from this round (outside the
        # window or deleted) no longer needs a replacement before retirement.
        complete = not analysis_failed and _collection_complete(record)

        def can_retire(key: str, entry: dict) -> bool:
            if "source_ids" in entry:
                cited = set(entry["source_ids"])
                return (
                    bool(cited)
                    and (cited & set(materials) if complete else cited) <= covered
                    and not merge_failed
                )
            if key in materials:
                return key in covered
            return not analysis_failed and not merge_failed

        current_ids: set[str] = set()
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
            for topic_id, _, entry, _ in pending:
                owner["documents"][topic_id] = entry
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
                    output["completed"] += 1
            await self._save_owner(identity, owner)
            await self._save(record)
            pending.clear()
            pending_chars = 0

        for topic in topics:
            self._check_work(record)
            try:
                topic_id = "knowledge:" + topic["id"]
                source_ids = []
                for section in topic["sections"]:
                    references = section["source_ids"]
                    if not references or any(
                        source_id not in materials for source_id in references
                    ):
                        raise _error("INVALID_SOURCE")
                    source_ids.extend(references)
                if not source_ids:
                    raise _error("INVALID_SOURCE")
                topic = {"category": "", **topic}
                markdown = topic_markdown(topic, locale)
                chunks = [
                    chunk.strip()
                    for chunk in await kb.chunker.chunk(
                        markdown,
                        chunk_size=kb.kb.chunk_size or 512,
                        chunk_overlap=kb.kb.chunk_overlap or 0,
                    )
                    if chunk and chunk.strip()
                ]
                file_name = (
                    re.sub(
                        r'[\\/:*?"<>|\x00-\x1f]',
                        "_",
                        markdown.partition("\n")[0].strip(),
                    )
                    + ".md"
                )
                expected = digest(
                    {"doc_name": file_name, "file_type": "md", "chunks": chunks}
                )
                doc_id = str(
                    uuid5(
                        NAMESPACE_URL,
                        f"haulbot:virtual-person:{identity}:{topic_id}:{expected}",
                    )
                )
                known = owner["documents"].get(topic_id)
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
                        previous = {
                            "doc_id": known["doc_id"],
                            "document_hash": known["document_hash"],
                        }
                        if "source_ids" in known:
                            previous["source_ids"] = list(known["source_ids"])
                        cleanup.append(previous)
                current = await kb.get_document(doc_id)
                if (
                    current is not None
                    and await kb.document_fingerprint(doc_id) != expected
                ):
                    raise _error("DOCUMENT_CONFLICT")
                entry = {
                    "doc_id": doc_id,
                    "document_hash": expected,
                    "source_ids": sorted(set(source_ids)),
                    "completed": current is not None
                    and bool(known and known["completed"])
                    and known["doc_id"] == doc_id,
                    "cleanup": list(
                        {
                            (previous["doc_id"], previous["document_hash"]): previous
                            for previous in cleanup
                        }.values()
                    ),
                }
            except Exception as exc:
                failed(exc)
                await self._save(record)
                continue
            current_ids.add(doc_id)
            chars = sum(map(len, chunks))
            if pending and (
                len(pending) >= KNOWLEDGE_BATCH_DOCUMENTS
                or pending_chars + chars > KNOWLEDGE_BATCH_CHARS
            ):
                await flush_batch()
            pending.append(
                (
                    topic_id,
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

        # Successful source coverage authorizes retirement only after every new topic commits.
        # Keep prior knowledge for failed sources and leave original snapshots untouched.
        if not output["failed"]:
            changed = False
            for topic_id, entry in list(owner["documents"].items()):
                try:
                    for previous in list(entry["cleanup"]):
                        if not can_retire(topic_id, previous):
                            continue
                        self._check_work(record)
                        await self._identity(record)
                        self._check_work(record)
                        if previous["doc_id"] not in current_ids:
                            if not await kb.delete_document_if_unchanged(
                                previous["doc_id"], previous["document_hash"]
                            ):
                                raise _error("DOCUMENT_CONFLICT")
                        entry["cleanup"].remove(previous)
                        changed = True
                    if (
                        entry["doc_id"] not in current_ids
                        and not entry["cleanup"]
                        and can_retire(topic_id, entry)
                    ):
                        self._check_work(record)
                        await self._identity(record)
                        self._check_work(record)
                        if not await kb.delete_document_if_unchanged(
                            entry["doc_id"], entry["document_hash"]
                        ):
                            raise _error("DOCUMENT_CONFLICT")
                        del owner["documents"][topic_id]
                        changed = True
                except Exception as exc:
                    failed(exc)
            if changed:
                await self._save_owner(identity, owner)
        if output["status"] != "conflict":
            output["status"] = "failed" if output["failed"] else "completed"
        await self._save(record)

    async def _write_memory(self, record: dict, identity: str, owner: dict) -> None:
        output = record["outputs"]["memory"]
        application = record["_application"]
        selected = set(application["fact_ids"])
        delivered = set(owner.get("memory_facts", []))
        covered = set()
        for receipt in application["memory"]:
            if not isinstance(receipt.get("fact_ids"), list):
                raise _error("MEMORY_INVALID_RECEIPT")
            covered.update(receipt["fact_ids"])
            if receipt["completed"]:
                delivered.update(receipt["fact_ids"])
        if not selected and not application["memory"]:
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
        pending_ids = [
            identifier
            for identifier in application["fact_ids"]
            if identifier not in delivered | covered
        ]
        if pending_ids:
            facts = {fact["id"]: fact for fact in record["draft"]["facts"]}
            batches: list[list[tuple[str, dict]]] = []
            batch: list[tuple[str, dict]] = []
            size = 0
            for fact_id in pending_ids:
                # Clean fact sentences only; provenance stays in the draft by fact ID.
                content = facts[fact_id]["text"]
                message = {
                    "source_id": "virtual-person:" + digest([fact_id, content]),
                    "role": "user",
                    "parts": [{"type": "text", "text": redact(content)}],
                    "created_at": None,
                }
                amount = len(json.dumps(message, ensure_ascii=False))
                if batch and (
                    len(batch) >= MEMORY_BATCH_MESSAGES
                    or size + amount > MEMORY_BATCH_CHARS
                ):
                    batches.append(batch)
                    batch, size = [], 0
                batch.append((fact_id, message))
                size += amount
            if batch:
                batches.append(batch)
            for batch in batches:
                messages = [message for _, message in batch]
                application["memory"].append(
                    {
                        "fact_ids": [fact_id for fact_id, _ in batch],
                        "arguments": {
                            "session_id": source_session_id(
                                "virtual-person:" + identity + ":" + digest(messages)
                            ),
                            "messages": messages,
                        },
                        "task_id": None,
                        "completed": False,
                        "failed": False,
                    }
                )
        owner["memory_facts"] = sorted(delivered)
        await self._save_owner(identity, owner)
        output.update(
            status="processing",
            completed=len(selected & delivered),
            failed=0,
            error=None,
        )
        await self._save(record)

        async def deliver(receipt: dict) -> None:
            amount = len(selected & set(receipt["fact_ids"]))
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
                delivered.update(receipt["fact_ids"])
                owner["memory_facts"] = sorted(delivered)
                await self._save_owner(identity, owner)
                output["completed"] = len(selected & delivered)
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
        output["status"] = (
            "failed"
            if output["failed"]
            or any(not receipt["completed"] for receipt in application["memory"])
            else "completed"
        )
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
        except asyncio.CancelledError:
            output = record["outputs"][name]
            if output["status"] == "processing":
                output.update(status="paused", error="OUTPUT_INTERRUPTED")
                await self._save(record)
            raise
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
                    record,
                    "memory",
                    lambda: self._write_memory(record, identity, owner),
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
        if record["_application"].get("apply_to_employee"):
            self._set_stage_issue(record, "EMPLOYEE_BINDING_FAILED", 0)
            try:
                record["employee_profiles"] = await self._bind_employee(record, owner)
            except Exception as exc:
                _report(record, "employee_binding", exc)
                # Nothing was applied: the rollback restored the previous profiles.
                record.pop("employee_profiles", None)
                self._issue(record, "task", "EMPLOYEE_BINDING_FAILED")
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

    async def _bind_employee(self, record: dict, owner: dict) -> list[str]:
        """Select the saved persona and knowledge base for every Feishu employee Bot.

        An employee Bot whose profile is the default or is shared with any other
        platform first gets its own copy, routed to it, so other Bots keep their
        persona and knowledge bases. Any failure restores the previous profiles and
        routes before it is reported.
        """
        outputs = record["outputs"]
        persona = (
            owner["persona_id"] if outputs["persona"]["status"] == "completed" else None
        )
        kb_name = None
        if outputs["knowledge_base"]["status"] == "completed" and owner.get("kb_id"):
            # The knowledge base may have been renamed since it was created.
            kb = await self.core.kb_manager.get_kb(owner["kb_id"])
            kb_name = kb.kb.kb_name if kb is not None else None
        if persona is None and kb_name is None:
            return []
        manager = self.core.astrbot_config_mgr
        router = manager.ucr
        locale = get_config_locale(self.core.astrbot_config)
        platforms = self.core.astrbot_config.get("platform", [])

        def resolved(platform_id: str) -> dict[str, str]:
            return {
                info["id"]: info["name"]
                for kind in ("FriendMessage", "GroupMessage")
                for info in [
                    manager.get_conf_info(
                        f"{platform_id}:{kind}:probe", follow_route=True
                    )
                ]
            }

        shared = {"default"} | set(resolved("webchat"))
        for bot in platforms:
            if bot.get("type") != EMPLOYEE_PLATFORM and bot.get("id"):
                shared |= set(resolved(bot["id"]))
        employees = {
            bot["id"]
            for bot in platforms
            if bot.get("type") == EMPLOYEE_PLATFORM and bot.get("id")
        }
        # Probes miss session-specific routes: any route not owned by an employee
        # Bot (wildcards included) also marks its profile shared.
        shared |= {
            conf_id
            for pattern, conf_id in router.umop_to_conf_id.items()
            if pattern.split(":", 1)[0] not in employees
        }
        stale = set()
        for row in await self.db.get_preferences(scope="virtual_person", key="owner"):
            # Results of a previously bound Feishu account stop being selected.
            name = (row.value or {}).get("kb_name")
            if name and name != owner["kb_name"]:
                stale.add(name)
        stale.discard(kb_name)
        routes = dict(router.umop_to_conf_id)
        snapshots: dict[str, dict] = {}
        created: list[str] = []
        profiles: dict[str, str] = {}
        try:
            for bot in platforms:
                if bot.get("type") != EMPLOYEE_PLATFORM or not bot.get("id"):
                    continue
                current = resolved(bot["id"])
                if set(current) & shared:
                    name = translate(
                        "virtual_person_employee_profile",
                        locale,
                        employee=bot.get("name") or bot["id"],
                    )
                    source = (
                        manager.confs.get(next(iter(current)))
                        or manager.confs["default"]
                    )
                    conf_id = await manager.create_conf(
                        config=_profile_copy(source), name=name
                    )
                    created.append(conf_id)
                    # A routed profile without a pipeline would drop every message.
                    await self.core.reload_pipeline_scheduler(conf_id)
                    await router.update_route(f"{bot['id']}:*:*", conf_id)
                    current = resolved(bot["id"])
                    if set(current) != {conf_id}:
                        # A more specific route listed earlier still wins.
                        raise _error("EMPLOYEE_BINDING_FAILED")
                profiles.update(current)
            for conf_id in profiles:
                config = manager.confs[conf_id]
                if conf_id not in created:
                    snapshots[conf_id] = copy.deepcopy(dict(config))
                if persona is not None:
                    agent = config.setdefault("agent", {})
                    settings = agent.setdefault("config", {})
                    if agent.get("runtime") == "astrbot":
                        settings.setdefault("persona", {})["persona_id"] = persona
                    else:
                        settings["persona_id"] = persona
                names = [
                    name for name in config.get("kb_names", []) if name not in stale
                ]
                if kb_name is not None and kb_name not in names:
                    names.append(kb_name)
                config["kb_names"] = names
                await config.save_config_async()
                await self.core.reload_pipeline_scheduler(conf_id)
        except BaseException:
            await self._restore_profiles(snapshots, routes, created)
            raise
        return sorted(profiles.values())

    async def _restore_profiles(
        self, snapshots: dict[str, dict], routes: dict[str, str], created: list[str]
    ) -> None:
        """Put back profiles and routes changed by a failed employee binding."""
        manager = self.core.astrbot_config_mgr
        steps: list[Callable[[], Awaitable[object]]] = []
        for conf_id, snapshot in snapshots.items():

            async def restore(conf_id: str = conf_id, snapshot: dict = snapshot):
                config = manager.confs[conf_id]
                config.clear()
                config.update(snapshot)
                await config.save_config_async()
                await self.core.reload_pipeline_scheduler(conf_id)

            steps.append(restore)
        steps.append(lambda: manager.ucr.update_routing_data(routes))
        for conf_id in created:

            async def remove(conf_id: str = conf_id):
                await manager.delete_conf(conf_id)
                self.core.pipeline_scheduler_mapping.pop(conf_id, None)

            steps.append(remove)
        for step in steps:
            try:
                await step()
            except Exception as exc:
                logger.warning(
                    "Virtual-person employee rollback step failed error_type=%s",
                    type(exc).__name__,
                )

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
            created = datetime.now(UTC)
            record = {
                "id": uuid4().hex,
                "status": "collecting",
                "stage": "messages",
                "provider_id": provider_id,
                "account_name": str(identity.get("name") or ""),
                "start_time": (created - COLLECTION_WINDOW).isoformat(),
                "created_at": created.isoformat(),
                "updated_at": created.isoformat(),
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
                        # Collection diagnostics: page count, oldest item, worker counters.
                        "pages": 0,
                        "earliest": None,
                        "counters": {},
                    }
                    for source in SOURCES
                },
                "_materials": {},
                "_analysis": [],
                "_merges": {},
                "_analysis_total": None,
                "_analysis_contract": ANALYSIS_CONTRACT,
                "_analysis_failures": {},
                "_merge_total": None,
                "_merge_failures": {},
                "_knowledge_total": None,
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
            materials = (
                json.loads(
                    (self.root / record["id"] / name).read_text(encoding="utf-8")
                )
                for name in names
            )
            return [item for item in materials if _in_window(item, record)]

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
                            start_time=record["start_time"],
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
                    if normalized["created_at"] and (
                        progress["earliest"] is None
                        or datetime.fromisoformat(normalized["created_at"])
                        < datetime.fromisoformat(progress["earliest"])
                    ):
                        progress["earliest"] = normalized["created_at"]
                    snapshot = await self._snapshot(record, normalized)
                    updates[source_id] = snapshot
                # A page's counters and cursor become durable together, after all snapshots.
                counts = record["counts"][source]
                for key, amount in delta.items():
                    counts[key] += amount
                counts["fetched"] += len(set(updates) - set(record["_materials"]))
                record["_materials"].update(updates)
                progress["pages"] += 1
                for key, amount in dict(page.get("stats") or {}).items():
                    if re.fullmatch(r"[A-Za-z0-9_]{1,96}", str(key)):
                        progress["counters"][key] = progress["counters"].get(
                            key, 0
                        ) + max(0, int(amount))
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

    async def _log_collection(self, record: dict) -> None:
        """Log collection diagnostics: numbers and error codes only, never content."""
        try:
            materials = await self._materials(record)
            model = self._provider(record["provider_id"])
            budget = analysis_budget(
                getattr(model, "provider_config", {}).get("max_context_tokens", 0)
            )
            stats = await asyncio.to_thread(collection_stats, materials, budget)
        except Exception as exc:
            # Diagnostics never stop initialization.
            _report(record, "collection_stats", exc)
            return
        kept = {item["source_id"] for item in materials}
        dropped = [key for key in record["_materials"] if key not in kept]
        counters = record["_sources"]["documents"]["counters"]
        stats["outside_window"] = {
            # Returned by a source despite the window; messages and meetings are
            # filtered by the server, so their true out-of-window totals are unknowable.
            "archived_dropped": {
                kind: sum(key.startswith(f"{kind}:") for key in dropped)
                for kind in SOURCES
            },
            "documents_skipped": sum(
                counters.get(f"documents_{origin}_outside_window", 0)
                for origin in DOCUMENT_ORIGINS
            ),
            "documents_undated": sum(
                counters.get(f"documents_{origin}_undated", 0)
                for origin in DOCUMENT_ORIGINS
            ),
        }
        stats["document_times"] = {
            origin: {
                "dated": counters.get(f"documents_{origin}_dated", 0),
                "undated": counters.get(f"documents_{origin}_undated", 0),
                "outside_window": counters.get(f"documents_{origin}_outside_window", 0),
                "shortcut_target_time": counters.get(
                    f"documents_{origin}_shortcut_target_time", 0
                ),
                "shortcut_target_unavailable": counters.get(
                    f"documents_{origin}_shortcut_target_unavailable", 0
                ),
            }
            for origin in DOCUMENT_ORIGINS
        }
        start = datetime.fromisoformat(record["start_time"])
        stats["progress"] = {
            source: {
                "pages": progress["pages"],
                "earliest_after_start_minutes": None
                if progress["earliest"] is None
                else round(
                    (
                        datetime.fromisoformat(progress["earliest"]) - start
                    ).total_seconds()
                    / 60
                ),
                "failure_code": progress["failure_code"],
                "errors": {
                    key: amount
                    for key, amount in progress["counters"].items()
                    if not key.startswith("documents_")
                },
            }
            for source, progress in record["_sources"].items()
        }
        stats["counts"] = copy.deepcopy(record["counts"])
        logger.info(
            "VP_COLLECTION_STATS task_id=%s stats=%s",
            record["id"],
            json.dumps(stats, sort_keys=True, separators=(",", ":")),
        )

    def _set_stage_issue(self, record: dict, code: str, count: int) -> None:
        record["issues"] = [
            issue
            for issue in record["issues"]
            if not (issue["source"] == "task" and issue["code"] == code)
        ]
        if count:
            self._issue(record, "task", code, count)

    def _cache(self, record: dict) -> dict:
        cache = {}
        for previous in self._tasks.values():
            if (
                previous["_identity"] != record["_identity"]
                or previous.get("_analysis_contract") != ANALYSIS_CONTRACT
            ):
                continue
            for note in [*previous["_analysis"], *previous["_merges"].values()]:
                if note is not None and not note.get("_error"):
                    cache[note["_input_hash"]] = note
        return cache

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
        cache = self._cache(record)
        try:
            budget = analysis_budget(
                getattr(model, "provider_config", {}).get("max_context_tokens", 0)
            )
            plan = record.get("_analysis_plan")
            if plan is None:
                parts = await asyncio.to_thread(analysis_parts, materials)
                plan = await asyncio.to_thread(analysis_plan, parts, budget)
            batches = await asyncio.to_thread(
                analysis_batches, materials, budget, plan=plan
            )
            transcripts = await asyncio.to_thread(
                lambda: [render_window(batch)[0] for batch in batches]
            )
        except (ValueError, TypeError) as exc:
            raise _error("ANALYSIS_LIMIT") from exc
        record.update(
            _analysis_plan=plan,
            _analysis_budget=budget,
            _analysis_total=len(batches),
            _merge_total=None,
        )
        record["_analysis"].extend([None] * (len(batches) - len(record["_analysis"])))
        del record["_analysis"][len(batches) :]
        keys = [
            _analysis_key(model, transcript, EXTRACTION_PROMPT)
            for transcript in transcripts
        ]
        for index, key in enumerate(keys):
            note = record["_analysis"][index]
            if note is not None and note["_input_hash"] != key:
                record["_analysis"][index] = None
        failures = {
            str(index): code
            for key, code in record.get("_analysis_failures", {}).items()
            if str(key).isdigit()
            and (index := int(key)) < len(batches)
            and record["_analysis"][index] is None
        }
        record["_analysis_failures"] = failures
        record["_merge_failures"] = {}
        for code in (
            "ANALYSIS_STOPPED",
            "NO_VALID_ANALYSIS",
            "INVALID_ANALYSIS",
            "ANALYSIS_LIMIT",
            "MODEL_UNAVAILABLE",
            "INITIALIZATION_FAILED",
            "CONSOLIDATION_PARTIAL",
            "CONSOLIDATION_ROUTING_FAILED",
            "CATEGORIZATION_FAILED",
        ):
            self._set_stage_issue(record, code, 0)
        await self._save(record)

        async def analyze(index: int) -> None:
            batch = batches[index]
            try:
                note = cache.get(keys[index])
                if note is None:
                    note = await self._model_result(
                        record,
                        model,
                        transcripts[index],
                        EXTRACTION_PROMPT,
                        lambda text: parse_analysis(text, batch),
                        "extraction",
                    )
                    note.update(_input_hash=keys[index])
                    cache[keys[index]] = copy.deepcopy(note)
                record["_analysis"][index] = copy.deepcopy(note)
                failures.pop(str(index), None)
            except ApiError as exc:
                if exc.data["code"] in STOPPING:
                    raise
                failures[str(index)] = exc.data["code"]
            except Exception as exc:
                _report(record, "analysis_batch", exc)
                failures[str(index)] = "ANALYSIS_BATCH_FAILED"
            await self._save(record)

        pending = [
            index for index, note in enumerate(record["_analysis"]) if note is None
        ]
        if record.get("_analysis_stop"):
            # The owner stopped extraction: synthesize from completed batches and
            # leave the rest unfinished for a later retry.
            for index in pending:
                failures.setdefault(str(index), "ANALYSIS_STOPPED")
            pending = []
            await self._save(record)
        await _parallel(pending, analyze, ANALYSIS_CONCURRENCY)
        stopped = sum(code == "ANALYSIS_STOPPED" for code in failures.values())
        self._set_stage_issue(record, "ANALYSIS_BATCH_FAILED", len(failures) - stopped)
        self._set_stage_issue(record, "ANALYSIS_STOPPED", stopped)
        uncovered = {
            fragment["source_id"]
            for key in failures
            for fragment in batches[int(key)]
            if not fragment.get("context_only")
        }
        record["_analysis_uncovered_sources"] = sorted(uncovered)
        notes = [note for note in record["_analysis"] if note is not None]
        if not notes:
            raise _error("NO_VALID_ANALYSIS")
        record["draft"] = await self._synthesize(record, model, notes, materials, cache)
        record["_knowledge_total"] = len(record["draft"]["knowledge"])
        record.pop("_analysis_stop", None)
        record.update(status="ready", stage="ready")
        await self._save(record)
        logger.info(
            "Virtual-person extraction completed task_id=%s batches=%s failed_batches=%s "
            "synthesis_calls=%s failed_synthesis=%s knowledge=%s knowledge_documents=%s "
            "categories=%s persona_chars=%s concurrency=%s elapsed_seconds=%.3f",
            record["id"],
            len(batches),
            len(failures),
            record["_merge_total"],
            len(record["_merge_failures"]),
            json.dumps(record["_knowledge_stats"], separators=(",", ":")),
            record["_knowledge_total"],
            len(record["draft"]["categories"]),
            len(record["draft"]["persona_prompt"]),
            ANALYSIS_CONCURRENCY,
            monotonic() - started,
        )

    async def _embed(self, record: dict, texts: list[str]) -> list | None:
        """Embed with the local BGE model; a failure falls back to exact grouping."""
        if len(texts) < 2:
            return None
        embedding = await self.core.provider_manager.get_provider_by_id(
            DEFAULT_LOCAL_EMBEDDING_PROVIDER_ID
        )
        if embedding is None:
            return None
        try:
            vectors = await embedding.get_embeddings_batch(
                texts, batch_size=32, tasks_limit=2, max_retries=3
            )
            if len(vectors) != len(texts):
                raise ValueError("Embedding count does not match the input")
            return vectors
        except Exception as exc:
            _report(record, "consolidation_routing", exc)
            self._set_stage_issue(record, "CONSOLIDATION_ROUTING_FAILED", 1)
            return None

    async def _synthesize(
        self,
        record: dict,
        model: Provider,
        notes: list[dict],
        materials: list[dict],
        cache: dict,
    ) -> dict:
        """Write topics, relations and the persona, then classify topics."""
        record["stage"] = "consolidating"
        self._set_stage_issue(record, "CONSOLIDATION_ROUTING_FAILED", 0)
        failed = record["_merge_failures"] = {}
        slots = record["_merges"]
        locale = get_config_locale(self.core.astrbot_config)
        atoms = knowledge_atoms(notes)
        vectors = await self._embed(record, [atom_text(atom) for atom in atoms])
        try:
            clusters = await asyncio.to_thread(cluster_atoms, atoms, vectors)
        except ValueError as exc:
            _report(record, "consolidation_routing", exc)
            self._set_stage_issue(record, "CONSOLIDATION_ROUTING_FAILED", 1)
            clusters = await asyncio.to_thread(cluster_atoms, atoms, None)
        candidates = profile_candidates(notes)
        profile_vectors = await self._embed(
            record, [item["text"] for item in candidates]
        )
        try:
            observations = profile_observations(candidates, profile_vectors)
        except ValueError:
            observations = profile_observations(candidates)
        subjects = relation_subjects(materials)
        grouped: dict[str, list[dict]] = {}
        for note in notes:
            for relation in note["relations"]:
                if relation["subject"] in subjects:
                    grouped.setdefault(relation["subject"], []).append(relation)
        samples = persona_samples(materials)
        stats = speech_stats(materials)

        units: dict[str, tuple[str, str, Callable[[str | None], object]]] = {}
        for cluster in clusters:
            if len(cluster) > 1:
                key = "topic:" + digest([atom["id"] for atom in cluster])
                units[key] = (
                    topic_payload(cluster),
                    TOPIC_PROMPT,
                    lambda text, cluster=cluster: parse_topic(text, cluster),
                )
        for subject, relations in grouped.items():
            if len(relations) > 1:
                units["relation:" + subject] = (
                    relation_payload(subjects[subject]["name"], relations),
                    RELATION_PROMPT,
                    parse_relation,
                )
        if samples:
            units["persona"] = (
                persona_payload(stats, samples, observations),
                PERSONA_PROMPT,
                lambda text: parse_persona(text, samples, locale),
            )
        for key in [key for key in slots if key not in units and key != "categories"]:
            del slots[key]
        if not atoms:
            slots.pop("categories", None)
        record["_merge_total"] = len(units) + bool(atoms)
        await self._save(record)

        async def run(key: str) -> None:
            payload, prompt, parse = units[key]
            input_hash = _analysis_key(model, payload, prompt)
            known = slots.get(key)
            if known and known["_input_hash"] == input_hash and not known.get("_error"):
                return
            if input_hash in cache:
                slots[key] = copy.deepcopy(cache[input_hash])
                return
            try:
                result = await self._model_result(
                    record, model, payload, prompt, parse, key.partition(":")[0]
                )
                slots[key] = {"_input_hash": input_hash, "result": result}
                cache[input_hash] = copy.deepcopy(slots[key])
            except ApiError as exc:
                if exc.data["code"] in STOPPING:
                    raise
                code = exc.data["code"]
                if key == "persona":
                    code = (
                        "PERSONA_TOO_LONG"
                        if str(exc.__cause__) == "persona_too_long"
                        else "PERSONA_GENERATION_FAILED"
                    )
                failed[key] = code
                slots[key] = {"_input_hash": input_hash, "_error": code}
            except Exception as exc:
                _report(record, "consolidation_group", exc)
                failed[key] = (
                    "PERSONA_GENERATION_FAILED"
                    if key == "persona"
                    else "CONSOLIDATION_PARTIAL"
                )
                slots[key] = {"_input_hash": input_hash, "_error": failed[key]}
            await self._save(record)

        await _parallel(list(units), run, ANALYSIS_CONCURRENCY)

        def result(key: str) -> object | None:
            slot = slots.get(key)
            return None if slot is None or slot.get("_error") else slot["result"]

        topics = []
        for cluster in clusters:
            written = (
                result("topic:" + digest([atom["id"] for atom in cluster]))
                if len(cluster) > 1
                else None
            )
            # A failed group keeps its validated points as separate topics.
            topics.extend(
                [written] if written else [single_topic(atom) for atom in cluster]
            )
        topics.sort(key=lambda topic: (topic["title"], digest(topic)))
        if topics:
            titles = [topic["title"] for topic in topics]
            units["categories"] = (
                category_payload(titles),
                CATEGORY_PROMPT,
                lambda text: parse_categories(text, len(titles)),
            )
            await run("categories")
        names = result("categories") or [""] * len(topics)
        for topic, name in zip(topics, names, strict=True):
            topic["category"] = name
        facts = memory_facts(notes, locale)
        for subject, relations in sorted(grouped.items()):
            merged = (
                result("relation:" + subject) if len(relations) > 1 else relations[0]
            ) or max(
                relations, key=lambda item: (len(item["source_ids"]), digest(item))
            )
            facts.append(
                relation_fact(
                    subject,
                    subjects[subject],
                    merged,
                    sorted({s for item in relations for s in item["source_ids"]}),
                    locale,
                )
            )
        persona = result("persona") or {
            "prompt": "",
            "error": failed.get("persona", "NO_PERSONA_EVIDENCE"),
        }
        self._set_stage_issue(
            record,
            "CONSOLIDATION_PARTIAL",
            len([key for key in failed if key not in {"persona", "categories"}]),
        )
        # Uncategorized topics are visible and retryable, never silent.
        self._set_stage_issue(
            record, "CATEGORIZATION_FAILED", int("categories" in failed)
        )
        sizes = [len(cluster) for cluster in clusters]
        record["_knowledge_stats"] = {
            "points": len(atoms),
            "clusters": len(clusters),
            "single_point_clusters": sizes.count(1),
            "largest_cluster": max(sizes, default=0),
        }
        self._check_work(record)
        await self._identity(record)
        return await asyncio.to_thread(
            lambda: build_draft(
                topics=topics,
                facts=facts,
                persona=persona,
                observations=observations,
                materials=materials,
                locale=locale,
            )
        )

    async def _model_result[T](
        self,
        record: dict,
        model: Provider,
        prompt: str,
        base_prompt: str,
        parse: Callable[[str | None], T],
        phase: str,
    ) -> T:
        self._check_work(record)
        system_prompt = base_prompt
        # A configured provider timeout above the default is the owner's choice.
        configured = getattr(model, "timeout", None)
        limit = (
            max(MODEL_REQUEST_TIMEOUT, configured)
            if isinstance(configured, int | float)
            else MODEL_REQUEST_TIMEOUT
        )
        for attempt in range(2):

            async def request():
                await self._identity(record)
                self._check_work(record)
                async with asyncio.timeout(limit):
                    return await model.text_chat(
                        prompt=prompt,
                        system_prompt=system_prompt,
                        func_tool=None,
                        contexts=[],
                        request_max_retries=1,
                        timeout=limit,
                    )

            response = await retry_provider_request(
                "Virtual-person extraction",
                request,
                max_attempts=3,
                log_error_details=False,
            )
            self._check_work(record)
            text = response.completion_text
            try:
                result = parse(text)
            except AnalysisValidationError as exc:
                logger.warning(
                    "Virtual-person extraction rejected task_id=%s phase=%s attempt=%s reason=%s output_chars=%s",
                    record["id"],
                    phase,
                    attempt + 1,
                    str(exc),
                    len(text) if isinstance(text, str) else 0,
                )
                if attempt:
                    raise _error("INVALID_ANALYSIS") from exc
                system_prompt = base_prompt + (
                    f"\nThe previous output failed validation ({exc}). "
                    "Regenerate the complete JSON. "
                )
                system_prompt += (
                    f"Keep the rendered persona under {PERSONA_CHARS} characters "
                    "by writing fewer, shorter sentences. Example quotes must be "
                    "copied character for character from their sample."
                    if str(exc) == "persona_too_long"
                    else "Use only exact supplied reference numbers or ids; never "
                    "invent or guess them, and cover every supplied id when asked. "
                    "Use empty arrays when there is no usable evidence."
                )
            else:
                dropped = result.get("_dropped", 0) if isinstance(result, dict) else 0
                if dropped and phase != "extraction":
                    # Only extraction notes keep the count in their checkpoint.
                    del result["_dropped"]
                if dropped:
                    logger.info(
                        "Virtual-person extraction dropped invalid references "
                        "task_id=%s phase=%s attempt=%s dropped=%s",
                        record["id"],
                        phase,
                        attempt + 1,
                        dropped,
                    )
                await self._identity(record)
                self._check_work(record)
                return result
        raise _error("INVALID_ANALYSIS")

    async def _run(self, record: dict, *, recovering: bool = False) -> None:
        try:
            if self._adopt_analysis_contract(record):
                await self._save(record)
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
                    await self._log_collection(record)
                await self._analyze(record)
            if record.get("use_collected"):
                try:
                    await self.apply(record["id"])
                finally:
                    record = self._get(record["id"])
                await self._apply_outputs(record)
        except asyncio.CancelledError:
            _pause_outputs(record)
            if record["status"] != "cancelled":
                record.update(status="paused", stage="paused")
            await self._save(record)
            raise
        except ApiError as exc:
            _pause_outputs(record)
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
            _pause_outputs(record)
            _report(record, "initialization", exc)
            self._issue(record, "task", "INITIALIZATION_FAILED")
            record.update(status="failed", stage="INITIALIZATION_FAILED")
            await self._save(record)
