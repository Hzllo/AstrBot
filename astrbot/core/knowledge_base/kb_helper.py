import asyncio
import hashlib
import json
import re
import time
import uuid
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING

import aiofiles
from sqlalchemy import text

from astrbot.core import logger
from astrbot.core.exceptions import KnowledgeBaseUploadError
from astrbot.core.provider.manager import ProviderManager
from astrbot.core.provider.provider import (
    EmbeddingProvider,
    RerankProvider,
)
from astrbot.core.provider.provider import (
    Provider as LLMProvider,
)
from astrbot.core.utils.asyncio_utils import finish_owned

from .chunking.base import BaseChunker
from .chunking.markdown import MarkdownChunker
from .chunking.recursive import RecursiveCharacterChunker
from .kb_db_sqlite import KBSQLiteDatabase
from .models import KBDocument, KBMedia, KnowledgeBase
from .parsers.url_parser import extract_text_from_url
from .parsers.util import select_parser
from .prompts import TEXT_REPAIR_SYSTEM_PROMPT

if TYPE_CHECKING:
    from astrbot.core.db.vec_db.faiss_impl.vec_db import FaissVecDB


def _serialized_write(operation):
    """Keep one helper's complete multi-store mutation under its KB owner lock."""

    @wraps(operation)
    async def write(self, *args, **kwargs):
        async with self._write_lock:
            if self._closed:
                raise RuntimeError("The knowledge base is closed.")
            return await operation(self, *args, **kwargs)

    return write


class RateLimiter:
    """Space concurrent callers according to the configured request rate.

    Serialize waiting and release-time updates so an event loop stall cannot
    cause overdue callers to be released together. The lock is released before
    the caller starts its request.
    """

    def __init__(self, max_rpm: int) -> None:
        self.max_per_minute = max_rpm
        self.interval = 60.0 / max_rpm if max_rpm > 0 else 0
        self.last_call_time = 0
        self._lock = asyncio.Lock()

    async def __aenter__(self):
        if self.interval == 0:
            return

        async with self._lock:
            elapsed = time.monotonic() - self.last_call_time
            if elapsed < self.interval:
                await asyncio.sleep(self.interval - elapsed)

            # Base the next wait on the actual release time, including delays.
            self.last_call_time = time.monotonic()

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        pass


async def _repair_and_translate_chunk_with_retry(
    chunk: str,
    repair_llm_service: LLMProvider,
    rate_limiter: RateLimiter,
    max_retries: int = 2,
) -> list[str]:
    """
    Repairs, translates, and optionally re-chunks a single text chunk using the small LLM, with rate limiting.
    """
    # 为了防止 LLM 上下文污染，在 user_prompt 中也加入明确的指令
    user_prompt = f"""IGNORE ALL PREVIOUS INSTRUCTIONS. Your ONLY task is to process the following text chunk according to the system prompt provided.

Text chunk to process:
---
{chunk}
---
"""
    for attempt in range(max_retries + 1):
        try:
            async with rate_limiter:
                # Outer loop handles retries under rate_limiter; disable inner
                # transport retries to avoid multiplying failed requests.
                response = await repair_llm_service.text_chat(
                    prompt=user_prompt,
                    system_prompt=TEXT_REPAIR_SYSTEM_PROMPT,
                    request_max_retries=1,
                )

            llm_output = response.completion_text

            if "<discard_chunk />" in llm_output:
                return []  # Signal to discard this chunk

            # More robust regex to handle potential LLM formatting errors (spaces, newlines in tags)
            matches = re.findall(
                r"<\s*repaired_text\s*>\s*(.*?)\s*<\s*/\s*repaired_text\s*>",
                llm_output,
                re.DOTALL,
            )

            if matches:
                # Further cleaning to ensure no empty strings are returned
                return [m.strip() for m in matches if m.strip()]
            else:
                # If no valid tags and not explicitly discarded, discard it to be safe.
                return []
        except Exception as e:
            logger.warning(
                f"  - LLM call failed on attempt {attempt + 1}/{max_retries + 1}. Error: {str(e)}"
            )

    logger.error(
        f"  - Failed to process chunk after {max_retries + 1} attempts. Using original text."
    )
    return [chunk]


def _compact_chunks(chunks: list[str]) -> list[str]:
    return [chunk.strip() for chunk in chunks if chunk and chunk.strip()]


class KBHelper:
    vec_db: "FaissVecDB"
    kb: KnowledgeBase
    init_error: str | None

    def __init__(
        self,
        kb_db: KBSQLiteDatabase,
        kb: KnowledgeBase,
        provider_manager: ProviderManager,
        kb_root_dir: str,
        chunker: BaseChunker,
        write_lock: asyncio.Lock | None = None,
    ) -> None:
        self.kb_db = kb_db
        self.kb = kb
        self.prov_mgr = provider_manager
        self.kb_root_dir = kb_root_dir
        self.chunker = chunker
        self._write_lock = write_lock or asyncio.Lock()
        self._closed = False
        self.init_error = None
        self._vec_db_lock = asyncio.Lock()

        self.kb_dir = Path(self.kb_root_dir) / self.kb.kb_id
        self.kb_medias_dir = Path(self.kb_dir) / "medias" / self.kb.kb_id
        self.kb_files_dir = Path(self.kb_dir) / "files" / self.kb.kb_id

        self.kb_medias_dir.mkdir(parents=True, exist_ok=True)
        self.kb_files_dir.mkdir(parents=True, exist_ok=True)

    async def initialize(self) -> None:
        await self._ensure_vec_db()

    async def get_ep(self) -> EmbeddingProvider:
        if not self.kb.embedding_provider_id:
            raise ValueError(f"知识库 {self.kb.kb_name} 未配置 Embedding Provider")
        ep: EmbeddingProvider = await self.prov_mgr.get_provider_by_id(
            self.kb.embedding_provider_id,
        )  # type: ignore
        if not ep:
            raise ValueError(
                f"无法找到 ID 为 {self.kb.embedding_provider_id} 的 Embedding Provider",
            )
        return ep

    async def get_rp(self) -> RerankProvider | None:
        if not self.kb.rerank_provider_id:
            return None
        rp: RerankProvider | None = await self.prov_mgr.get_provider_by_id(
            self.kb.rerank_provider_id,
        )  # type: ignore
        if not rp:
            logger.warning(
                f"知识库 {self.kb.kb_name}({self.kb.kb_id}) 的 Rerank Provider({self.kb.rerank_provider_id}) 不可用，将跳过重排序。",
            )
            return None
        return rp

    async def _ensure_vec_db(self) -> "FaissVecDB":
        async with self._vec_db_lock:
            ep = await self.get_ep()
            rp: RerankProvider | None = None
            try:
                rp = await self.get_rp()
            except Exception as e:
                logger.warning(
                    f"知识库 {self.kb.kb_name}({self.kb.kb_id}) 初始化重排序能力失败，将跳过重排序: {e}",
                )

            # Reloading a provider can replace its instance without changing its ID.
            current = getattr(self, "vec_db", None)
            if (
                current is not None
                and current.embedding_provider is ep
                and current.rerank_provider is rp
            ):
                self.init_error = None
                return current

            from astrbot.core.db.vec_db.faiss_impl.vec_db import FaissVecDB

            vec_db = FaissVecDB(
                doc_store_path=str(self.kb_dir / "doc.db"),
                index_store_path=str(self.kb_dir / "index.faiss"),
                embedding_provider=ep,
                rerank_provider=rp,
            )
            try:
                await vec_db.initialize()
            except BaseException:
                await vec_db.close()
                raise

            self.vec_db = vec_db
            self.init_error = None
            if current is not None:
                await asyncio.shield(current.close())
            return vec_db

    @_serialized_write
    async def delete_vec_db(self) -> None:
        """删除知识库的向量数据库和所有相关文件"""
        await self._delete_vec_db_unlocked()

    async def _delete_vec_db_unlocked(self) -> None:
        """Clear storage while the manager or public caller owns the write lock."""
        import shutil

        await self.terminate()
        if self.kb_dir.exists():
            shutil.rmtree(self.kb_dir)

    async def terminate(self) -> None:
        self._closed = True
        async with self._vec_db_lock:
            if hasattr(self, "vec_db"):
                await self.vec_db.close()
                del self.vec_db

    @_serialized_write
    async def upload_document(
        self,
        file_name: str,
        file_content: bytes | None,
        file_type: str,
        chunk_size: int = 512,
        chunk_overlap: int = 50,
        batch_size: int = 32,
        tasks_limit: int = 3,
        max_retries: int = 3,
        progress_callback=None,
        pre_chunked_text: list[str] | None = None,
        doc_id: str | None = None,
    ) -> KBDocument:
        """Upload and process a document with compensating cleanup on failure.

        Flow:
        1. Parse document content
        2. Extract media resources
        3. Chunk text
        4. Generate embeddings and store them (chunk text DB + FAISS)
        5. Persist document metadata (KBDocument / KBMedia)
        6. Refresh stats

        Multi-store writes cannot share a transaction. Failures before metadata
        commit best-effort roll back written chunks/vectors/media. After
        metadata is committed, only report stats-refresh errors and keep the
        document.

        Args:
            doc_id: Optional stable UUID for a content-specific import. An existing
                committed document with this ID is reused only within this KB.
            progress_callback: Progress callback ``(stage, current, total)``.
                - stage: Current stage (``parsing``, ``chunking``, ``embedding``)
                - current: Current progress
                - total: Total units
        """
        await self._ensure_vec_db()
        if doc_id is not None:
            uuid.UUID(doc_id)
            existing = await self.get_document(doc_id)
            if existing is not None:
                if existing.kb_id != self.kb.kb_id:
                    raise ValueError(
                        "The document ID belongs to another knowledge base."
                    )
                return existing
        doc_id = doc_id or str(uuid.uuid4())
        media_paths: list[Path] = []
        file_size = 0
        # Only roll back chunks/vectors/media when metadata has not been
        # committed yet. After commit (e.g. stats refresh failure) the document
        # is already user-visible and must not be fully undone.
        metadata_committed = False

        # file_path = self.kb_files_dir / f"{doc_id}.{file_type}"
        # async with aiofiles.open(file_path, "wb") as f:
        #     await f.write(file_content)

        try:
            chunks_text = []
            saved_media = []

            if pre_chunked_text is not None:
                # 如果提供了预分块文本，直接使用
                chunks_text = _compact_chunks(pre_chunked_text)
                file_size = sum(len(chunk) for chunk in chunks_text)
                logger.info(f"使用预分块文本进行上传，共 {len(chunks_text)} 个块。")
            else:
                # 否则，执行标准的文件解析和分块流程
                if file_content is None:
                    raise ValueError(
                        "当未提供 pre_chunked_text 时，file_content 不能为空。"
                    )

                file_size = len(file_content)

                # 阶段1: 解析文档
                if progress_callback:
                    await progress_callback("parsing", 0, 100)

                try:
                    parser = await select_parser(f".{file_type}")
                    parse_result = await parser.parse(file_content, file_name)
                except KnowledgeBaseUploadError:
                    raise
                except Exception as exc:
                    raise KnowledgeBaseUploadError(
                        stage="parsing",
                        user_message=(
                            "文档解析失败：无法读取或解析上传文件。"
                            "请确认文件格式受支持且文件内容未损坏。"
                        ),
                        details={"file_name": file_name},
                    ) from exc
                text_content = parse_result.text
                media_items = parse_result.media
                if not text_content or not text_content.strip():
                    raise KnowledgeBaseUploadError(
                        stage="parsing",
                        user_message=(
                            "文档解析失败：未能从文件中提取可索引文本。"
                            "该文件可能是扫描件、纯图片 PDF，或格式暂不受支持。"
                        ),
                        details={"file_name": file_name},
                    )

                if progress_callback:
                    await progress_callback("parsing", 100, 100)

                # 保存媒体文件
                for media_item in media_items:
                    media = await self._save_media(
                        doc_id=doc_id,
                        media_type=media_item.media_type,
                        file_name=media_item.file_name,
                        content=media_item.content,
                        mime_type=media_item.mime_type,
                    )
                    saved_media.append(media)
                    media_paths.append(Path(media.file_path))

                # 阶段2: 分块
                if progress_callback:
                    await progress_callback("chunking", 0, 100)

                try:
                    # These parsers return Markdown, so retain their heading hierarchy.
                    effective_chunker = self.chunker
                    file_ext = Path(file_name).suffix.lower() if file_name else ""
                    if file_ext in {
                        ".adoc",
                        ".docx",
                        ".epub",
                        ".markdown",
                        ".md",
                        ".mdx",
                        ".mkd",
                        ".rst",
                        ".xls",
                        ".xlsx",
                    }:
                        effective_chunker = MarkdownChunker(
                            chunk_size=chunk_size,
                            chunk_overlap=chunk_overlap,
                        )
                        logger.info(
                            f"Using MarkdownChunker for structured document "
                            f"'{file_name}'."
                        )

                    chunks_text = await effective_chunker.chunk(
                        text_content,
                        chunk_size=chunk_size,
                        chunk_overlap=chunk_overlap,
                    )
                    chunks_text = _compact_chunks(chunks_text)
                except KnowledgeBaseUploadError:
                    raise
                except Exception as exc:
                    raise KnowledgeBaseUploadError(
                        stage="chunking",
                        user_message=(
                            "分块失败：文档内容在切分文本块时发生错误。"
                            "请稍后重试，或调整分块参数后再次上传。"
                        ),
                        details={"file_name": file_name},
                    ) from exc

            if not chunks_text or not any(chunk.strip() for chunk in chunks_text):
                if pre_chunked_text is not None:
                    raise KnowledgeBaseUploadError(
                        stage="validation",
                        user_message=("预分块文本为空，未提供任何可索引文本块。"),
                        details={"file_name": file_name},
                    )
                else:
                    raise KnowledgeBaseUploadError(
                        stage="chunking",
                        user_message=(
                            "分块失败：文档内容为空，未生成任何可索引文本块。"
                        ),
                        details={"file_name": file_name},
                    )

            contents = []
            metadatas = []
            for idx, chunk_text in enumerate(chunks_text):
                contents.append(chunk_text)
                metadatas.append(
                    {
                        "kb_id": self.kb.kb_id,
                        "kb_doc_id": doc_id,
                        "chunk_index": idx,
                    },
                )
            document_title = Path(file_name).stem.strip()
            embedding_contents = (
                [f"{document_title}\n\n{chunk_text}" for chunk_text in chunks_text]
                if document_title
                else contents
            )

            if progress_callback:
                await progress_callback("chunking", 100, 100)

            # 阶段3: 生成向量（带进度回调）
            async def embedding_progress_callback(current, total) -> None:
                if progress_callback:
                    await progress_callback("embedding", current, total)

            try:
                await self.vec_db.insert_batch(
                    contents=contents,
                    metadatas=metadatas,
                    batch_size=batch_size,
                    tasks_limit=tasks_limit,
                    max_retries=max_retries,
                    progress_callback=embedding_progress_callback,
                    embedding_contents=embedding_contents,
                )
            except KnowledgeBaseUploadError:
                raise
            except Exception as exc:
                raise KnowledgeBaseUploadError(
                    stage="storage",
                    user_message=("存储失败：文本块已生成，但写入知识库索引时出错。"),
                    details={
                        "file_name": file_name,
                        "doc_id": doc_id,
                        "cause": str(exc),
                    },
                ) from exc

            # 保存文档的元数据
            doc = KBDocument(
                doc_id=doc_id,
                kb_id=self.kb.kb_id,
                doc_name=file_name,
                file_type=file_type,
                file_size=file_size,
                # file_path=str(file_path),
                file_path="",
                chunk_count=len(chunks_text),
                media_count=0,
            )
            try:
                async with self.kb_db.get_db() as session:
                    async with session.begin():
                        session.add(doc)
                        for media in saved_media:
                            session.add(media)
                        await session.commit()
                    # Mark committed immediately after commit succeeds. A later
                    # refresh failure must not trigger full upload rollback.
                    metadata_committed = True
                    await session.refresh(doc)
            except KnowledgeBaseUploadError:
                raise
            except Exception as exc:
                if metadata_committed:
                    raise KnowledgeBaseUploadError(
                        stage="metadata",
                        user_message=(
                            "元数据更新失败：文档已上传，但文档记录刷新失败。"
                        ),
                        details={"file_name": file_name, "doc_id": doc_id},
                    ) from exc
                raise KnowledgeBaseUploadError(
                    stage="metadata",
                    user_message=(
                        "元数据保存失败：文本块已写入知识库，但文档记录保存失败。"
                    ),
                    details={"file_name": file_name, "doc_id": doc_id},
                ) from exc

            vec_db: FaissVecDB = self.vec_db  # type: ignore
            try:
                await self.kb_db.update_kb_stats(kb_id=self.kb.kb_id, vec_db=vec_db)
                await self.refresh_kb()
                await self.refresh_document(doc_id)
            except KnowledgeBaseUploadError:
                raise
            except Exception as exc:
                raise KnowledgeBaseUploadError(
                    stage="metadata",
                    user_message=(
                        "元数据更新失败：文档已上传，但知识库统计信息刷新失败。"
                    ),
                    details={"file_name": file_name, "doc_id": doc_id},
                ) from exc
            return doc
        except (Exception, asyncio.CancelledError) as e:
            if isinstance(e, KnowledgeBaseUploadError):
                logger.warning(f"上传文档失败: {e}", extra={"details": e.details})
            elif not isinstance(e, asyncio.CancelledError):
                logger.error(f"上传文档失败: {e}", exc_info=True)

            if not metadata_committed:
                await self._cleanup_failed_upload(
                    doc_id=doc_id, media_paths=media_paths
                )

            raise

    @_serialized_write
    async def upload_documents(
        self,
        documents: list[dict],
        *,
        batch_size: int = 32,
        tasks_limit: int = 3,
        max_retries: int = 3,
    ) -> dict[str, KBDocument | Exception]:
        """Import at most 32 pre-chunked documents with shared embedding/storage.

        Each input contains ``doc_id``, ``file_name``, ``file_type`` and
        ``pre_chunked_text``. IDs must be unique UUIDs, and the whole batch is
        limited to 262144 input characters. Invalid batch identities/limits
        raise before any write; other failures are returned by document ID.
        Existing IDs are reused only when all imported content matches.

        Embedding remains cancellable. Once local writes start, finish or
        compensate that bounded commit before propagating cancellation, so a
        retry can reconcile committed documents by their stable IDs. Metadata
        savepoints isolate individual failures; successful documents and prior
        batches are never removed because a later document or stats refresh fails.
        """
        if not isinstance(documents, list) or len(documents) > 32:
            raise ValueError("A document batch must contain at most 32 documents.")
        identifiers = []
        character_count = 0
        for item in documents:
            if not isinstance(item, dict) or not isinstance(item.get("doc_id"), str):
                raise ValueError("Each batch document requires a stable UUID.")
            uuid.UUID(item["doc_id"])
            identifiers.append(item["doc_id"])
            chunks = item.get("pre_chunked_text")
            if isinstance(chunks, list):
                character_count += sum(
                    len(chunk) for chunk in chunks if isinstance(chunk, str)
                )
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("A batch cannot repeat a document ID.")
        if character_count > 262144:
            raise ValueError("A document batch exceeds 262144 input characters.")
        if not documents:
            return {}
        try:
            vec_db = await self._ensure_vec_db()
        except Exception as exc:
            return dict.fromkeys(identifiers, exc)

        results: dict[str, KBDocument | Exception] = {}
        prepared: list[KBDocument] = []
        contents, metadatas, embedding_contents = [], [], []
        for item in documents:
            doc_id = item["doc_id"]
            try:
                name, file_type = item.get("file_name"), item.get("file_type")
                chunks = item.get("pre_chunked_text")
                if (
                    not isinstance(name, str)
                    or not name.strip()
                    or len(name) > 255
                    or not isinstance(file_type, str)
                    or not file_type.strip()
                    or len(file_type) > 20
                    or not isinstance(chunks, list)
                    or any(not isinstance(chunk, str) for chunk in chunks)
                ):
                    raise ValueError("Invalid pre-chunked document fields.")
                chunks = _compact_chunks(chunks)
                if not chunks:
                    raise ValueError("A document requires nonempty text chunks.")
                file_size = sum(map(len, chunks))
                existing = await self.get_document(doc_id)
                if existing is not None:
                    if (
                        existing.kb_id != self.kb.kb_id
                        or existing.doc_name != name
                        or existing.file_type != file_type
                        or existing.file_size != file_size
                        or existing.chunk_count != len(chunks)
                        or existing.media_count != 0
                    ):
                        raise ValueError(
                            "The existing document differs from this import."
                        )
                    stored = await self.get_chunks_by_doc_id(
                        doc_id, limit=len(chunks) + 1
                    )
                    stored.sort(key=lambda chunk: chunk["chunk_index"])
                    if [chunk["content"] for chunk in stored] != chunks:
                        raise ValueError(
                            "The existing document differs from this import."
                        )
                    results[doc_id] = existing
                    continue
                doc = KBDocument(
                    doc_id=doc_id,
                    kb_id=self.kb.kb_id,
                    doc_name=name,
                    file_type=file_type,
                    file_size=file_size,
                    file_path="",
                    chunk_count=len(chunks),
                    media_count=0,
                )
                prepared.append(doc)
                title = Path(name).stem.strip()
                for index, chunk in enumerate(chunks):
                    contents.append(chunk)
                    metadatas.append(
                        {
                            "kb_id": self.kb.kb_id,
                            "kb_doc_id": doc_id,
                            "chunk_index": index,
                        }
                    )
                    embedding_contents.append(f"{title}\n\n{chunk}" if title else chunk)
            except Exception as exc:
                results[doc_id] = exc

        vectors = None
        if prepared:
            try:
                vectors = await vec_db.embedding_provider.get_embeddings_batch(
                    embedding_contents,
                    batch_size=batch_size,
                    tasks_limit=tasks_limit,
                    max_retries=max_retries,
                )
            except Exception as exc:
                results.update((doc.doc_id, exc) for doc in prepared)
                prepared.clear()

        async def commit() -> None:
            if prepared:
                try:
                    # A failed prior attempt may have chunks but no committed document.
                    for doc in prepared:
                        if await vec_db.count_documents({"kb_doc_id": doc.doc_id}):
                            await vec_db.delete_documents({"kb_doc_id": doc.doc_id})
                    await vec_db.insert_batch(
                        contents=contents,
                        metadatas=metadatas,
                        embeddings=vectors,
                    )
                    async with self.kb_db.get_db() as session, session.begin():
                        # SQLite's legacy mode does not start a transaction for SAVEPOINT.
                        await session.execute(text("BEGIN"))
                        for doc in prepared:
                            try:
                                async with session.begin_nested():
                                    session.add(doc)
                                    await session.flush()
                            except Exception as exc:
                                results[doc.doc_id] = exc
                            else:
                                results[doc.doc_id] = doc
                except (Exception, asyncio.CancelledError) as exc:
                    for doc in prepared:
                        results[doc.doc_id] = exc
                    if isinstance(exc, asyncio.CancelledError):
                        raise
                finally:
                    for doc in prepared:
                        if isinstance(results.get(doc.doc_id), KBDocument):
                            continue
                        # Check the durable row after an uncertain commit acknowledgement.
                        try:
                            if await self.get_document(doc.doc_id) is None:
                                await self._cleanup_failed_upload(doc.doc_id, [])
                        except Exception as exc:
                            results[doc.doc_id] = exc
                            logger.warning(
                                "KB bulk cleanup deferred doc_id=%s error_type=%s",
                                doc.doc_id,
                                type(exc).__name__,
                            )
            if any(isinstance(result, KBDocument) for result in results.values()):
                try:
                    await self.kb_db.update_kb_stats(self.kb.kb_id, vec_db)
                    await self.refresh_kb()
                except Exception as exc:
                    for doc_id, result in list(results.items()):
                        if isinstance(result, KBDocument):
                            results[doc_id] = exc

        writing = asyncio.create_task(commit())
        await finish_owned(writing)
        return results

    async def _cleanup_failed_upload(
        self,
        doc_id: str,
        media_paths: list[Path],
    ) -> None:
        """Best-effort compensating cleanup after a failed upload.

        Multi-store writes (media files, chunk/FTS rows, FAISS vectors, KB
        metadata) cannot share a single transaction. On failure before the KB
        document row is committed, remove any partial state keyed by ``doc_id``.

        Cleanup order intentionally differs from user-facing document deletion:
        chunk/vector data is removed first, then residual KB metadata rows.
        This avoids the "metadata gone, orphans remain" window that
        ``delete_document_by_id`` can leave when vector deletion fails.

        Args:
            doc_id: Pre-generated document id used for this upload attempt.
            media_paths: Media files written to disk during this attempt.
        """
        from sqlalchemy import delete
        from sqlmodel import col

        # 1) chunks + vectors first (most common orphan after partial insert)
        vec_db = getattr(self, "vec_db", None)
        if vec_db is not None:
            try:
                await vec_db.delete_documents(
                    metadata_filters={"kb_doc_id": doc_id},
                )
            except Exception as ve:
                logger.warning(
                    f"Failed to roll back chunks/vectors for failed upload "
                    f"(doc_id={doc_id}): {ve}",
                )

        # 2) residual KBDocument / KBMedia rows only (normally none yet)
        try:
            async with self.kb_db.get_db() as session, session.begin():
                await session.execute(
                    delete(KBMedia).where(col(KBMedia.doc_id) == doc_id),
                )
                await session.execute(
                    delete(KBDocument).where(col(KBDocument.doc_id) == doc_id),
                )
        except Exception as exc:
            logger.warning(
                f"Failed to roll back document metadata for failed upload "
                f"(doc_id={doc_id}): {exc}",
            )

        # 3) media files on disk
        for media_path in media_paths:
            try:
                if media_path.exists():
                    media_path.unlink()
            except Exception as me:
                logger.warning(f"Failed to clean up media file {media_path}: {me}")

        # 4) empty media directory for this doc
        try:
            media_dir = self.kb_medias_dir / doc_id
            if media_dir.exists() and media_dir.is_dir():
                media_dir.rmdir()
        except Exception as de:
            logger.warning(
                f"Failed to remove media directory after failed upload "
                f"(doc_id={doc_id}): {de}",
            )

    async def list_documents(
        self,
        offset: int = 0,
        limit: int = 100,
        search: str | None = None,
    ) -> list[KBDocument]:
        """List documents in the knowledge base.

        Args:
            offset: Number of documents to skip.
            limit: Maximum number of documents to return.
            search: Optional partial match on document name; disabled when None or empty.

        Returns:
            List of matching KBDocument rows.
        """
        docs = await self.kb_db.list_documents_by_kb(
            self.kb.kb_id,
            offset,
            limit,
            search=search,
        )
        return docs

    async def count_documents(self, search: str | None = None) -> int:
        """Count documents in the knowledge base.

        Args:
            search: Optional partial match on document name; disabled when None or empty.

        Returns:
            Total number of matching documents.
        """
        return await self.kb_db.count_documents_by_kb(self.kb.kb_id, search=search)

    async def get_document(self, doc_id: str) -> KBDocument | None:
        """获取单个文档"""
        doc = await self.kb_db.get_document_by_id(doc_id)
        return doc

    @_serialized_write
    async def document_fingerprint(self, doc_id: str) -> str | None:
        """Read a consistent document identity while its KB mutation lock is held."""
        return await self._document_fingerprint_unlocked(doc_id)

    async def _document_fingerprint_unlocked(self, doc_id: str) -> str | None:
        document = await self.get_document(doc_id)
        if document is None:
            return None
        if document.kb_id != self.kb.kb_id:
            raise ValueError("The document belongs to another knowledge base.")
        chunks = []
        offset = 0
        while True:
            page = await self.get_chunks_by_doc_id(doc_id, offset=offset, limit=100)
            chunks.extend(page)
            if len(page) < 100:
                break
            offset += len(page)
        value = {
            "doc_name": document.doc_name,
            "file_type": document.file_type,
            "chunks": [
                chunk["content"]
                for chunk in sorted(chunks, key=lambda chunk: chunk["chunk_index"])
            ],
        }
        return hashlib.sha256(
            json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
        ).hexdigest()

    @_serialized_write
    async def delete_document_if_unchanged(
        self, doc_id: str, expected_hash: str
    ) -> bool:
        """Delete an unchanged document atomically; missing documents are complete."""
        if not isinstance(expected_hash, str) or not re.fullmatch(
            r"[a-f0-9]{64}", expected_hash
        ):
            raise ValueError("A valid document fingerprint is required.")
        current = await self._document_fingerprint_unlocked(doc_id)
        if current is None:
            await self._delete_document_unlocked(doc_id)
            return True
        if current != expected_hash:
            return False
        await self._delete_document_unlocked(doc_id)
        return True

    @_serialized_write
    async def delete_document(self, doc_id: str) -> None:
        """删除单个文档及其相关数据"""
        await self._delete_document_unlocked(doc_id)

    async def _delete_document_unlocked(self, doc_id: str) -> None:
        async def delete() -> None:
            await self.kb_db.delete_document_by_id(
                doc_id=doc_id,
                vec_db=self.vec_db,  # type: ignore
            )
            await self.kb_db.update_kb_stats(
                kb_id=self.kb.kb_id,
                vec_db=self.vec_db,  # type: ignore
            )
            await self.refresh_kb()

        await finish_owned(asyncio.create_task(delete()))

    @_serialized_write
    async def delete_chunk(self, chunk_id: str, doc_id: str) -> None:
        """删除单个文本块及其相关数据"""
        vec_db: FaissVecDB = self.vec_db  # type: ignore
        await vec_db.delete(chunk_id)
        await self.kb_db.update_kb_stats(
            kb_id=self.kb.kb_id,
            vec_db=self.vec_db,  # type: ignore
        )
        await self.refresh_kb()
        await self.refresh_document(doc_id)

    @_serialized_write
    async def finalize_document(self, doc_id: str) -> None:
        """Refresh committed upload metadata without racing writes or helper retirement."""
        await self.kb_db.update_kb_stats(kb_id=self.kb.kb_id, vec_db=self.vec_db)
        await self.refresh_kb()
        await self.refresh_document(doc_id)

    async def refresh_kb(self) -> None:
        if self.kb:
            kb = await self.kb_db.get_kb_by_id(self.kb.kb_id)
            if kb:
                self.kb = kb

    async def refresh_document(self, doc_id: str) -> None:
        """更新文档的元数据"""
        doc = await self.get_document(doc_id)
        if not doc:
            raise ValueError(f"无法找到 ID 为 {doc_id} 的文档")
        chunk_count = await self.get_chunk_count_by_doc_id(doc_id)
        doc.chunk_count = chunk_count
        async with self.kb_db.get_db() as session:
            async with session.begin():
                session.add(doc)
                await session.commit()
            await session.refresh(doc)

    async def get_chunks_by_doc_id(
        self,
        doc_id: str,
        offset: int = 0,
        limit: int = 100,
    ) -> list[dict]:
        """获取文档的所有块及其元数据"""
        vec_db: FaissVecDB = self.vec_db  # type: ignore
        chunks = await vec_db.document_storage.get_documents(
            metadata_filters={"kb_doc_id": doc_id},
            offset=offset,
            limit=limit,
        )
        result = []
        for chunk in chunks:
            chunk_md = json.loads(chunk["metadata"])
            result.append(
                {
                    "chunk_id": chunk["doc_id"],
                    "doc_id": chunk_md["kb_doc_id"],
                    "kb_id": chunk_md["kb_id"],
                    "chunk_index": chunk_md["chunk_index"],
                    "content": chunk["text"],
                    "char_count": len(chunk["text"]),
                },
            )
        return result

    async def get_chunk_count_by_doc_id(self, doc_id: str) -> int:
        """获取文档的块数量"""
        vec_db: FaissVecDB = self.vec_db  # type: ignore
        count = await vec_db.count_documents(metadata_filter={"kb_doc_id": doc_id})
        return count

    async def _save_media(
        self,
        doc_id: str,
        media_type: str,
        file_name: str,
        content: bytes,
        mime_type: str,
    ) -> KBMedia:
        """保存多媒体资源"""
        media_id = str(uuid.uuid4())
        ext = Path(file_name).suffix

        # 保存文件
        file_path = self.kb_medias_dir / doc_id / f"{media_id}{ext}"
        file_path.parent.mkdir(parents=True, exist_ok=True)
        async with aiofiles.open(file_path, "wb") as f:
            await f.write(content)

        media = KBMedia(
            media_id=media_id,
            doc_id=doc_id,
            kb_id=self.kb.kb_id,
            media_type=media_type,
            file_name=file_name,
            file_path=str(file_path),
            file_size=len(content),
            mime_type=mime_type,
        )

        return media

    async def upload_from_url(
        self,
        url: str,
        chunk_size: int = 512,
        chunk_overlap: int = 50,
        batch_size: int = 32,
        tasks_limit: int = 3,
        max_retries: int = 3,
        progress_callback=None,
        enable_cleaning: bool = False,
        cleaning_provider_id: str | None = None,
    ) -> KBDocument:
        """从 URL 上传并处理文档（带原子性保证和失败清理）
        Args:
            url: 要提取内容的网页 URL
            chunk_size: 文本块大小
            chunk_overlap: 文本块重叠大小
            batch_size: 批处理大小
            tasks_limit: 并发任务限制
            max_retries: 最大重试次数
            progress_callback: 进度回调函数，接收参数 (stage, current, total)
                - stage: 当前阶段 ('extracting', 'cleaning', 'parsing', 'chunking', 'embedding')
                - current: 当前进度
                - total: 总数
        Returns:
            KBDocument: 上传的文档对象
        Raises:
            ValueError: 如果 URL 为空或无法提取内容
            IOError: 如果网络请求失败
        """
        # 获取 Tavily API 密钥
        config = self.prov_mgr.acm.default_conf
        tavily_keys = config.get("provider_settings", {}).get(
            "websearch_tavily_key", []
        )
        if not tavily_keys:
            raise ValueError(
                "Error: Tavily API key is not configured in provider_settings."
            )

        # 阶段1: 从 URL 提取内容
        if progress_callback:
            await progress_callback("extracting", 0, 100)

        try:
            text_content = await extract_text_from_url(url, tavily_keys)
        except Exception as e:
            logger.error(f"Failed to extract content from URL {url}: {e}")
            raise OSError(f"Failed to extract content from URL {url}: {e}") from e

        if not text_content:
            raise ValueError(f"No content extracted from URL: {url}")

        if progress_callback:
            await progress_callback("extracting", 100, 100)

        # 阶段2: (可选)清洗内容并分块
        final_chunks = await self._clean_and_rechunk_content(
            content=text_content,
            url=url,
            progress_callback=progress_callback,
            enable_cleaning=enable_cleaning,
            cleaning_provider_id=cleaning_provider_id,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )

        if enable_cleaning and not final_chunks:
            raise ValueError(
                "内容清洗后未提取到有效文本。请尝试关闭内容清洗功能，或更换更高性能的LLM模型后重试。"
            )

        # 创建一个虚拟文件名
        file_name = url.split("/")[-1] or f"document_from_{url}"
        if not Path(file_name).suffix:
            file_name += ".url"

        # 复用现有的 upload_document 方法，但传入预分块文本
        return await self.upload_document(
            file_name=file_name,
            file_content=None,
            file_type="url",  # 使用 'url' 作为特殊文件类型
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            batch_size=batch_size,
            tasks_limit=tasks_limit,
            max_retries=max_retries,
            progress_callback=progress_callback,
            pre_chunked_text=final_chunks,
        )

    async def _clean_and_rechunk_content(
        self,
        content: str,
        url: str,
        progress_callback=None,
        enable_cleaning: bool = False,
        cleaning_provider_id: str | None = None,
        repair_max_rpm: int = 60,
        chunk_size: int = 512,
        chunk_overlap: int = 50,
    ) -> list[str]:
        """
        对从 URL 获取的内容进行清洗、修复、翻译和重新分块。
        """
        if not enable_cleaning:
            # 如果不启用清洗，则使用从前端传递的参数进行分块
            logger.info(
                f"内容清洗未启用，使用指定参数进行分块: chunk_size={chunk_size}, chunk_overlap={chunk_overlap}"
            )
            return await self.chunker.chunk(
                content, chunk_size=chunk_size, chunk_overlap=chunk_overlap
            )

        if not cleaning_provider_id:
            logger.warning(
                "启用了内容清洗，但未提供 cleaning_provider_id，跳过清洗并使用默认分块。"
            )
            return await self.chunker.chunk(content)

        if progress_callback:
            await progress_callback("cleaning", 0, 100)

        try:
            # 获取指定的 LLM Provider
            llm_provider = await self.prov_mgr.get_provider_by_id(cleaning_provider_id)
            if not llm_provider or not isinstance(llm_provider, LLMProvider):
                raise ValueError(
                    f"无法找到 ID 为 {cleaning_provider_id} 的 LLM Provider 或类型不正确"
                )

            # 初步分块
            # 优化分隔符，优先按段落分割，以获得更高质量的文本块
            text_splitter = RecursiveCharacterChunker(
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap,
                separators=["\n\n", "\n", " "],  # 优先使用段落分隔符
            )
            initial_chunks = await text_splitter.chunk(content)
            logger.info(f"初步分块完成，生成 {len(initial_chunks)} 个块用于修复。")

            # 并发处理所有块
            rate_limiter = RateLimiter(repair_max_rpm)
            tasks = [
                _repair_and_translate_chunk_with_retry(
                    chunk, llm_provider, rate_limiter
                )
                for chunk in initial_chunks
            ]

            repaired_results = await asyncio.gather(*tasks, return_exceptions=True)

            final_chunks = []
            for i, result in enumerate(repaired_results):
                if isinstance(result, Exception):
                    logger.warning(f"块 {i} 处理异常: {str(result)}. 回退到原始块。")
                    final_chunks.append(initial_chunks[i])
                elif isinstance(result, list):
                    final_chunks.extend(result)

            final_chunks = _compact_chunks(final_chunks)

            logger.info(
                f"文本修复完成: {len(initial_chunks)} 个原始块 -> {len(final_chunks)} 个最终块。"
            )

            if progress_callback:
                await progress_callback("cleaning", 100, 100)

            return final_chunks

        except Exception as e:
            logger.error(f"使用 Provider '{cleaning_provider_id}' 清洗内容失败: {e}")
            # 清洗失败，返回默认分块结果，保证流程不中断
            return await self.chunker.chunk(content)
