"""Sync bundled official sources through the existing knowledge-base importer."""

from __future__ import annotations

import asyncio
import hashlib
import traceback
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import NAMESPACE_URL, uuid5

from astrbot.core import logger
from astrbot.core.provider.sources.local_embedding_source import (
    DEFAULT_LOCAL_EMBEDDING_PROVIDER_ID,
)

from .parsers.util import select_parser

if TYPE_CHECKING:
    from astrbot.core.db import BaseDatabase

    from .kb_helper import KBHelper
    from .kb_mgr import KnowledgeBaseManager

OFFICIAL_KB_NAME = "官方知识库"
OFFICIAL_DOCUMENTS = Path(__file__).with_name("official_documents")


def _log_failure(operation: str, exc: Exception, source_id: str = "") -> None:
    # Render stack locations without exception payloads, source lines or Loguru locals.
    frames = "\n".join(
        f"  {frame.filename}:{frame.lineno} in {frame.name}"
        for frame in traceback.extract_tb(exc.__traceback__)
    )
    logger.error(
        "Official KB %s failed source_id=%s error_type=%s\nTraceback (most recent call last):\n%s",
        operation,
        source_id,
        type(exc).__name__,
        frames,
    )


class OfficialKnowledgeBase:
    """Own bundled-document receipts and drain active imports before shutdown."""

    def __init__(
        self,
        manager: KnowledgeBaseManager,
        database: BaseDatabase,
        *,
        source_dir: Path = OFFICIAL_DOCUMENTS,
    ) -> None:
        self.manager = manager
        self.db = database
        self.source_dir = source_dir
        self._stopping = asyncio.Event()
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        """Schedule synchronization after Core startup, without waiting for embeddings."""
        if self._task is None and not self._stopping.is_set():
            self._task = asyncio.create_task(
                self._run(), name="official-knowledge-base"
            )

    async def _run(self) -> None:
        previous_error = None
        while not self._stopping.is_set():
            try:
                provider = await self.manager.provider_manager.get_provider_by_id(
                    DEFAULT_LOCAL_EMBEDDING_PROVIDER_ID
                )
                if provider is None:
                    raise ValueError("The bundled embedding provider is unavailable")
                await provider.get_embedding("Official knowledge base readiness")
                report = await self.run_once()
                if report["imported"] or report["removed"] or report["failed"]:
                    logger.info(
                        "Official KB sync imported=%s removed=%s failed=%s",
                        report["imported"],
                        report["removed"],
                        report["failed"],
                    )
                if not report["failed"]:
                    return
                previous_error = None
            except Exception as exc:
                if type(exc) is not previous_error:
                    _log_failure("startup sync", exc)
                previous_error = type(exc)
            try:
                await asyncio.wait_for(self._stopping.wait(), 60)
            except TimeoutError:
                pass

    async def _save(self, kb: KBHelper, sources: dict) -> None:
        await self.db.insert_preference_or_update(
            "official_knowledge_base", kb.kb.kb_id, "sources", sources
        )

    async def _sync_document(self, kb: KBHelper, path: Path, sources: dict) -> bool:
        name = path.relative_to(self.source_dir).as_posix()
        content = await asyncio.to_thread(path.read_bytes)
        digest = hashlib.sha256(content).hexdigest()
        identity = str(
            uuid5(NAMESPACE_URL, f"haulbot:official:{kb.kb.kb_id}:{name}:{digest}")
        )
        known = sources.get(name, {})
        current = await kb.get_document(identity)
        completed = (
            known.get("doc_id") == identity
            and not known.get("pending_metadata")
            and current is not None
        )
        if not completed:
            previous = list(known.get("pending_cleanup", []))
            if known:
                previous.append(known["doc_id"])
            owned = set(previous)
            previous = list(
                dict.fromkeys(doc_id for doc_id in previous if doc_id != identity)
            )
            # Record intent before upload: a committed document has a recoverable stable identity.
            sources[name] = {
                "sha256": digest,
                "doc_id": identity,
                "pending_metadata": True,
                "pending_cleanup": previous,
            }
            await self._save(kb, sources)
            if current is None:
                if identity in owned:
                    # Clean interrupted pre-metadata writes using the importer's existing delete path.
                    await kb.delete_document(identity)
                await kb.upload_document(
                    file_name=name,
                    file_content=content,
                    file_type=path.suffix.lower().lstrip("."),
                    doc_id=identity,
                    chunk_size=512,
                    chunk_overlap=50,
                    batch_size=32,
                    tasks_limit=3,
                )
            else:
                await kb.finalize_document(identity)
            sources[name]["pending_metadata"] = False
            await self._save(kb, sources)
            known = sources[name]
        # New content is committed and acknowledged before any old managed source is removed.
        for doc_id in known.get("pending_cleanup", []):
            await kb.delete_document(doc_id)
        if known.get("pending_cleanup"):
            known["pending_cleanup"] = []
            await self._save(kb, sources)
        return not completed

    async def run_once(self) -> dict[str, int]:
        """Apply source additions, updates and removals; retain failed work for retry."""
        if not self.source_dir.is_dir():
            raise ValueError("The bundled official document directory is unavailable")
        paths = await asyncio.to_thread(
            lambda: sorted(
                path
                for path in self.source_dir.rglob("*")
                if path.is_file() and not path.is_symlink() and path.name != ".DS_Store"
            )
        )
        present = {path.relative_to(self.source_dir).as_posix() for path in paths}
        kb = await self.manager.get_kb_by_name(OFFICIAL_KB_NAME)
        if (
            kb is not None
            and kb.kb.embedding_provider_id != DEFAULT_LOCAL_EMBEDDING_PROVIDER_ID
        ):
            logger.error(
                "Official KB sync blocked reason=embedding_binding_conflict kb_id=%s",
                kb.kb.kb_id,
            )
            raise ValueError(
                "Official knowledge base embedding binding conflicts with the bundled model"
            )
        if kb is None:
            kb = await self.manager.create_kb(
                kb_name=OFFICIAL_KB_NAME,
                embedding_provider_id=DEFAULT_LOCAL_EMBEDDING_PROVIDER_ID,
                chunk_size=512,
                chunk_overlap=50,
            )
        record = await self.db.get_preference(
            "official_knowledge_base", kb.kb.kb_id, "sources"
        )
        sources = dict(record.value) if record else {}
        report = {"imported": 0, "skipped": 0, "removed": 0, "failed": 0}
        for path in paths:
            if self._stopping.is_set():
                break
            try:
                await select_parser(path.suffix.lower())
            except ValueError:
                continue
            try:
                imported = await self._sync_document(kb, path, sources)
                report["imported" if imported else "skipped"] += 1
            except Exception as exc:
                report["failed"] += 1
                source_id = hashlib.sha256(
                    path.relative_to(self.source_dir).as_posix().encode()
                ).hexdigest()[:12]
                _log_failure("import", exc, source_id)
        for name in set(sources) - present:
            if self._stopping.is_set():
                break
            try:
                entry = sources[name]
                for doc_id in dict.fromkeys(
                    [entry["doc_id"], *entry.get("pending_cleanup", [])]
                ):
                    await kb.delete_document(doc_id)
                del sources[name]
                await self._save(kb, sources)
                report["removed"] += 1
            except Exception as exc:
                report["failed"] += 1
                _log_failure("source cleanup", exc)
        return report

    async def close(self) -> None:
        """Finish the current import before its embedding provider and KB are closed."""
        self._stopping.set()
        if self._task is not None:
            await self._task
            self._task = None
