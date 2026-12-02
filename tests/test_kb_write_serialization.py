"""Write races against temporary SQLite metadata, chunk storage and real FAISS."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import faiss
import pytest
import pytest_asyncio

from astrbot.core.knowledge_base.chunking.recursive import RecursiveCharacterChunker
from astrbot.core.knowledge_base.kb_db_sqlite import KBSQLiteDatabase
from astrbot.core.knowledge_base.kb_helper import KBHelper
from astrbot.core.knowledge_base.models import KnowledgeBase


class ContentionLock(asyncio.Lock):
    """Expose a queued writer so the test needs no timing-based sleeps."""

    def __init__(self):
        super().__init__()
        self.contended = asyncio.Event()

    async def acquire(self):
        if self.locked():
            self.contended.set()
        return await super().acquire()


class ControlledEmbeddings:
    def __init__(self):
        self.entered = [asyncio.Event(), asyncio.Event()]
        self.release = [asyncio.Event(), asyncio.Event()]
        self.calls = 0
        self.pause_queries = False
        self.query_entered = asyncio.Event()
        self.release_query = asyncio.Event()
        self.queries = 0

    def get_dim(self):
        return 4

    async def get_embeddings_batch(self, texts, **kwargs):
        index = self.calls
        self.calls += 1
        self.entered[index].set()
        await self.release[index].wait()
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    async def get_embedding(self, text):
        self.queries += 1
        self.query_entered.set()
        if self.pause_queries:
            await self.release_query.wait()
        return [1.0, 0.0, 0.0, 0.0]


class PausedMetadataDatabase(KBSQLiteDatabase):
    """Coordinate cancellation before metadata commit, retaining the real SQLite store."""

    def __init__(self, path):
        super().__init__(path)
        self.pause_next_write = False
        self.metadata_started = asyncio.Event()
        self.release_metadata = asyncio.Event()

    @asynccontextmanager
    async def get_db(self):
        if self.pause_next_write:
            self.pause_next_write = False
            self.metadata_started.set()
            await self.release_metadata.wait()
        async with super().get_db() as session:
            yield session


@pytest_asyncio.fixture
async def kb(tmp_path):
    db = PausedMetadataDatabase(str(tmp_path / "kb.db"))
    await db.initialize()
    record = KnowledgeBase(
        kb_name="Write serialization", embedding_provider_id="fixture"
    )
    async with db.get_db() as session, session.begin():
        session.add(record)
    embedding = ControlledEmbeddings()
    lock = ContentionLock()
    helper = KBHelper(
        kb_db=db,
        kb=record,
        provider_manager=SimpleNamespace(
            get_provider_by_id=AsyncMock(return_value=embedding)
        ),
        kb_root_dir=str(tmp_path),
        chunker=RecursiveCharacterChunker(),
        write_lock=lock,
    )
    await helper.initialize()
    try:
        yield helper, embedding, lock
    finally:
        for event in embedding.release:
            event.set()
        await helper.terminate()
        await db.close()


async def upload(helper, name, **kwargs):
    return await helper.upload_document(
        file_name=name + ".md",
        file_content=None,
        file_type="md",
        pre_chunked_text=[name + " fixture content"],
        **kwargs,
    )


async def competing_writer_reached_boundary(embedding, lock):
    """Both old overlapping writers and correctly queued writers can advance."""
    waiters = [
        asyncio.create_task(embedding.entered[1].wait()),
        asyncio.create_task(lock.contended.wait()),
    ]
    try:
        await asyncio.wait_for(
            asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED), 10
        )
    finally:
        for waiter in waiters:
            waiter.cancel()
        await asyncio.gather(*waiters, return_exceptions=True)


@pytest.mark.asyncio
async def test_two_uploads_preserve_both_sqlite_documents_and_faiss_vectors(kb):
    helper, embedding, lock = kb
    first = asyncio.create_task(upload(helper, "first"))
    await asyncio.wait_for(embedding.entered[0].wait(), 10)
    second = asyncio.create_task(upload(helper, "second"))
    try:
        await competing_writer_reached_boundary(embedding, lock)
        embedding.release[0].set()
        await asyncio.wait_for(first, 10)
        embedding.release[1].set()
        await asyncio.wait_for(second, 10)
        assert await helper.count_documents() == 2
        assert await helper.vec_db.count_documents() == 2
        saved = faiss.read_index(str(helper.kb_dir / "index.faiss"))
        assert saved.ntotal == 2
    finally:
        for event in embedding.release:
            event.set()
        await asyncio.gather(first, second, return_exceptions=True)


@pytest.mark.asyncio
async def test_cancelling_after_faiss_write_cleans_up_and_releases_the_writer(kb):
    helper, embedding, _ = kb
    helper.kb_db.pause_next_write = True
    embedding.release[0].set()
    task = asyncio.create_task(upload(helper, "cancelled"))
    await asyncio.wait_for(helper.kb_db.metadata_started.wait(), 10)
    assert faiss.read_index(str(helper.kb_dir / "index.faiss")).ntotal == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    assert await helper.count_documents() == 0
    assert await helper.vec_db.count_documents() == 0
    assert faiss.read_index(str(helper.kb_dir / "index.faiss")).ntotal == 0
    embedding.release[1].set()
    await upload(helper, "surviving")
    assert await helper.count_documents() == 1
    assert faiss.read_index(str(helper.kb_dir / "index.faiss")).ntotal == 1


@pytest.mark.asyncio
async def test_in_flight_retrieval_remains_available_when_an_upload_completes(kb):
    helper, embedding, _ = kb
    embedding.release[0].set()
    await upload(helper, "first")
    captured = helper.vec_db
    assert len(await captured.retrieve("fixture", k=2)) == 1
    embedding.query_entered.clear()
    embedding.pause_queries = True
    reading = asyncio.create_task(captured.retrieve("fixture", k=2))
    await asyncio.wait_for(embedding.query_entered.wait(), 10)
    try:
        embedding.release[1].set()
        await upload(helper, "second")
        embedding.release_query.set()
        results = await asyncio.wait_for(reading, 10)
        assert {result.data["text"] for result in results} == {
            "first fixture content",
            "second fixture content",
        }
        assert await helper.count_documents() == 2
        await helper.terminate()
        assert captured.document_storage.engine is None
    finally:
        embedding.release_query.set()
        await asyncio.gather(reading, return_exceptions=True)


@pytest.mark.asyncio
async def test_stable_document_id_is_committed_once_and_can_be_finalized(kb):
    helper, embedding, _ = kb
    embedding.release[0].set()
    stable_id = "7252c27a-1a30-50cd-967b-6c27dc805e70"
    first = await upload(helper, "stable", doc_id=stable_id)
    repeated = await upload(helper, "stable", doc_id=stable_id)
    await helper.finalize_document(stable_id)
    assert first.doc_id == repeated.doc_id == stable_id
    assert embedding.calls == 1
    assert await helper.count_documents() == 1
    assert helper.kb.doc_count == helper.kb.chunk_count == 1
    assert faiss.read_index(str(helper.kb_dir / "index.faiss")).ntotal == 1


@pytest.mark.asyncio
async def test_live_index_uses_reloaded_embedding_and_rerank_providers(kb):
    helper, original, _ = kb
    original.release[0].set()
    await upload(helper, "first")
    captured = helper.vec_db
    helper.kb.rerank_provider_id = "fixture-rerank"
    async with helper.kb_db.get_db() as session, session.begin():
        session.add(helper.kb)
    replacement = ControlledEmbeddings()
    ranker = SimpleNamespace(
        rerank=AsyncMock(return_value=[SimpleNamespace(index=0, relevance_score=1.0)])
    )
    providers = {"fixture": replacement, "fixture-rerank": ranker}
    helper.prov_mgr.get_provider_by_id.side_effect = lambda provider_id: providers[
        provider_id
    ]
    replacement.release[0].set()
    await upload(helper, "second")
    assert len(await captured.retrieve("fixture", k=2, rerank=True)) == 1
    assert replacement.queries == 1 and original.queries == 0
    ranker.rerank.assert_awaited_once()
    providers["fixture-rerank"] = None
    replacement.release[1].set()
    await upload(helper, "third")
    assert len(await captured.retrieve("fixture", k=3, rerank=True)) == 3
    assert replacement.queries == 2
    ranker.rerank.assert_awaited_once()


@pytest.mark.asyncio
async def test_clear_waits_for_active_upload_and_rejects_a_queued_writer(kb):
    helper, embedding, lock = kb
    writing = asyncio.create_task(upload(helper, "first"))
    await asyncio.wait_for(embedding.entered[0].wait(), 10)
    clearing = asyncio.create_task(helper.delete_vec_db())
    await asyncio.wait_for(lock.contended.wait(), 10)
    queued = asyncio.create_task(upload(helper, "must-not-recreate"))
    try:
        embedding.release[0].set()
        await asyncio.wait_for(writing, 10)
        await asyncio.wait_for(clearing, 10)
        with pytest.raises(RuntimeError, match="closed"):
            await asyncio.wait_for(queued, 10)
        assert not helper.kb_dir.exists()
        assert embedding.calls == 1
    finally:
        embedding.release[0].set()
        await asyncio.gather(writing, clearing, queued, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation",
    ["upload", "delete_document", "delete_chunk", "delete_vec_db", "finalize_document"],
)
async def test_retired_helpers_reject_every_write_before_touching_storage(
    kb, operation
):
    helper, embedding, _ = kb
    await helper.terminate()
    with pytest.raises(RuntimeError, match="closed"):
        if operation == "upload":
            await upload(helper, "closed")
        elif operation == "delete_chunk":
            await helper.delete_chunk("chunk", "document")
        elif operation == "delete_vec_db":
            await helper.delete_vec_db()
        else:
            await getattr(helper, operation)("document")
    assert embedding.calls == 0
    assert await helper.count_documents() == 0
