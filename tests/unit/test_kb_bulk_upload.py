"""Bounded multi-document imports keep each document durable and retryable."""

import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import NAMESPACE_URL, uuid5

import pytest
import pytest_asyncio
from sqlalchemy import event
from sqlalchemy.orm import Session

from astrbot.core.knowledge_base.models import KBDocument


def document(index, chunks=None):
    return {
        "doc_id": str(uuid5(NAMESPACE_URL, f"synthetic-bulk-document-{index}")),
        "file_name": f"source-{index}.md",
        "file_type": "md",
        "pre_chunked_text": chunks
        if chunks is not None
        else [f"Source evidence: synthetic-{index}\n\nDocument text."],
    }


@pytest_asyncio.fixture
async def bulk_kb(tmp_path, monkeypatch):
    from astrbot.core.knowledge_base import kb_mgr

    root = tmp_path / "knowledge"
    monkeypatch.setattr(kb_mgr, "FILES_PATH", str(root))
    monkeypatch.setattr(kb_mgr, "DB_PATH", root / "kb.db")

    async def embed(texts, **kwargs):
        return [[float(len(text)), 1.0] for text in texts]

    embedding = SimpleNamespace(
        get_dim=lambda: 2,
        get_embeddings_batch=AsyncMock(side_effect=embed),
    )
    providers = SimpleNamespace(get_provider_by_id=AsyncMock(return_value=embedding))
    manager = kb_mgr.KnowledgeBaseManager(providers)
    await manager.initialize()
    kb = await manager.create_kb("Bulk fixtures", embedding_provider_id="fixture")
    saves = AsyncMock(wraps=kb.vec_db.embedding_storage.save_index)
    monkeypatch.setattr(kb.vec_db.embedding_storage, "save_index", saves)
    commits = {"metadata": 0, "chunks": 0}

    def metadata_commit(connection):
        commits["metadata"] += 1

    def chunks_commit(connection):
        commits["chunks"] += 1

    event.listen(kb.kb_db.engine.sync_engine, "commit", metadata_commit)
    event.listen(kb.vec_db.document_storage.engine.sync_engine, "commit", chunks_commit)
    yield SimpleNamespace(
        kb=kb,
        manager=manager,
        embedding=embedding.get_embeddings_batch,
        saves=saves,
        commits=commits,
    )
    await manager.terminate()


@pytest.mark.asyncio
async def test_bulk_shares_embedding_index_and_sql_commits_without_merging_documents(
    bulk_kb,
):
    host = bulk_kb
    for index in range(4):
        item = document(index)
        await host.kb.upload_document(file_content=None, **item)
    baseline = host.embedding.await_count, host.saves.await_count, dict(host.commits)
    host.embedding.reset_mock()
    host.saves.reset_mock()
    host.commits.update(metadata=0, chunks=0)
    items = [
        document(index, [f"Source {index}", f"Body {index}"]) for index in range(4, 8)
    ]
    result = await host.kb.upload_documents(items)
    assert all(isinstance(result[item["doc_id"]], KBDocument) for item in items)
    assert (host.embedding.await_count, host.saves.await_count) == (1, 1)
    assert host.commits == {"metadata": 2, "chunks": 1}
    assert baseline == (4, 4, {"metadata": 12, "chunks": 4})
    expected_embedding = []
    for item in items:
        stored = result[item["doc_id"]]
        assert stored.doc_name == item["file_name"] and stored.chunk_count == 2
        assert stored.file_size == sum(map(len, item["pre_chunked_text"]))
        chunks = await host.kb.get_chunks_by_doc_id(item["doc_id"])
        assert [chunk["content"] for chunk in chunks] == item["pre_chunked_text"]
        assert all(chunk["kb_id"] == host.kb.kb.kb_id for chunk in chunks)
        expected_embedding.extend(
            f"{item['file_name'][:-3]}\n\n{chunk}" for chunk in item["pre_chunked_text"]
        )
    assert host.embedding.await_args.args[0] == expected_embedding
    assert (host.kb.kb.doc_count, host.kb.kb.chunk_count) == (8, 12)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid", ["duplicate", "missing_id", "invalid_id", "count", "size"]
)
async def test_bulk_rejects_invalid_batch_before_any_write(bulk_kb, invalid):
    items = [document(0)]
    if invalid == "duplicate":
        items.append(copy.deepcopy(items[0]))
    elif invalid == "missing_id":
        del items[0]["doc_id"]
    elif invalid == "invalid_id":
        items[0]["doc_id"] = "not-a-uuid"
    elif invalid == "count":
        items = [document(index) for index in range(33)]
    else:
        items[0]["pre_chunked_text"] = ["x" * 262145]
    with pytest.raises(ValueError):
        await bulk_kb.kb.upload_documents(items)
    bulk_kb.embedding.assert_not_awaited()
    bulk_kb.saves.assert_not_awaited()
    assert await bulk_kb.kb.list_documents() == []
    assert bulk_kb.commits == {"metadata": 0, "chunks": 0}


@pytest.mark.asyncio
async def test_bulk_isolates_invalid_chunks_and_preserves_existing_manual_content(
    bulk_kb,
):
    manual = document(0, ["Manual text must stay."])
    await bulk_kb.kb.upload_document(file_content=None, **manual)
    before = await bulk_kb.kb.get_chunks_by_doc_id(manual["doc_id"])
    invalid = document(1, [" ", ""])
    conflict = document(0, ["Different generated text."])
    good = document(2)
    result = await bulk_kb.kb.upload_documents([invalid, conflict, good])
    assert isinstance(result[invalid["doc_id"]], Exception)
    assert isinstance(result[conflict["doc_id"]], Exception)
    assert isinstance(result[good["doc_id"]], KBDocument)
    assert await bulk_kb.kb.get_chunks_by_doc_id(manual["doc_id"]) == before
    assert await bulk_kb.kb.get_document(invalid["doc_id"]) is None


@pytest.mark.asyncio
async def test_bulk_reuses_only_identical_committed_documents_after_reopen(bulk_kb):
    items = [document(index) for index in range(3)]
    first = await bulk_kb.kb.upload_documents(items)
    kb_id = bulk_kb.kb.kb.kb_id
    await bulk_kb.manager.terminate()
    await bulk_kb.manager.initialize()
    kb = await bulk_kb.manager.get_kb(kb_id)
    bulk_kb.embedding.reset_mock()
    again = await kb.upload_documents(items)
    assert set(first) == set(again)
    assert all(isinstance(item, KBDocument) for item in again.values())
    bulk_kb.embedding.assert_not_awaited()
    assert len(await kb.list_documents()) == 3
    assert kb.vec_db.embedding_storage.index.ntotal == 3


@pytest.mark.asyncio
async def test_bulk_index_failure_cleans_new_documents_and_keeps_committed_ones(
    bulk_kb,
):
    previous = document(0)
    await bulk_kb.kb.upload_document(file_content=None, **previous)
    before = await bulk_kb.kb.get_chunks_by_doc_id(previous["doc_id"])
    save = bulk_kb.saves.side_effect
    bulk_kb.saves.side_effect = [OSError("Synthetic index failure"), None, None, None]
    items = [document(1), document(2)]
    failed = await bulk_kb.kb.upload_documents(items)
    assert all(isinstance(result, Exception) for result in failed.values())
    assert await bulk_kb.kb.get_chunks_by_doc_id(previous["doc_id"]) == before
    assert len(await bulk_kb.kb.list_documents()) == 1
    assert await bulk_kb.kb.vec_db.count_documents() == 1
    assert bulk_kb.kb.vec_db.embedding_storage.index.ntotal == 1
    bulk_kb.saves.side_effect = save
    retried = await bulk_kb.kb.upload_documents(items)
    assert all(isinstance(result, KBDocument) for result in retried.values())
    assert bulk_kb.kb.vec_db.embedding_storage.index.ntotal == 3


@pytest.mark.asyncio
async def test_bulk_metadata_failure_is_isolated_then_retryable(bulk_kb):
    items = [document(0), document(1)]

    def reject_document(mapper, connection, target):
        if target.doc_id == items[0]["doc_id"]:
            raise RuntimeError("Synthetic document metadata failure")

    event.listen(KBDocument, "before_insert", reject_document)
    try:
        result = await bulk_kb.kb.upload_documents(items)
    finally:
        event.remove(KBDocument, "before_insert", reject_document)
    assert isinstance(result[items[0]["doc_id"]], Exception)
    assert isinstance(result[items[1]["doc_id"]], KBDocument)
    assert await bulk_kb.kb.get_document(items[0]["doc_id"]) is None
    assert await bulk_kb.kb.get_chunks_by_doc_id(items[0]["doc_id"]) == []
    assert bulk_kb.kb.vec_db.embedding_storage.index.ntotal == 1
    retry = await bulk_kb.kb.upload_documents(items)
    assert all(isinstance(value, KBDocument) for value in retry.values())
    assert bulk_kb.kb.vec_db.embedding_storage.index.ntotal == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["before_commit", "after_commit"])
async def test_bulk_uncertain_metadata_commit_preserves_durable_rows(bulk_kb, phase):
    await bulk_kb.kb.upload_document(file_content=None, **document(0))
    items = [document(1), document(2)]
    failed_once = False

    def fail_commit(session):
        nonlocal failed_once
        if (
            session.get_bind() is bulk_kb.kb.kb_db.engine.sync_engine
            and not session.in_nested_transaction()
            and not failed_once
        ):
            failed_once = True
            raise OSError("Synthetic commit acknowledgement failure")

    event.listen(Session, phase, fail_commit)
    try:
        result = await bulk_kb.kb.upload_documents(items)
    finally:
        event.remove(Session, phase, fail_commit)
    assert failed_once and all(
        isinstance(value, Exception) for value in result.values()
    )
    count = 1 if phase == "before_commit" else 3
    assert len(await bulk_kb.kb.list_documents()) == count
    assert bulk_kb.kb.vec_db.embedding_storage.index.ntotal == count
    embedded = bulk_kb.embedding.await_count
    retry = await bulk_kb.kb.upload_documents(items)
    assert all(isinstance(value, KBDocument) for value in retry.values())
    assert bulk_kb.embedding.await_count == embedded + (phase == "before_commit")
    assert len(await bulk_kb.kb.list_documents()) == 3
    assert bulk_kb.kb.vec_db.embedding_storage.index.ntotal == 3


@pytest.mark.asyncio
async def test_bulk_stats_failure_retains_committed_data_and_retries_without_embedding(
    bulk_kb, monkeypatch
):
    items = [document(0), document(1)]
    update = bulk_kb.kb.kb_db.update_kb_stats
    monkeypatch.setattr(
        bulk_kb.kb.kb_db,
        "update_kb_stats",
        AsyncMock(side_effect=OSError("Synthetic stats failure")),
    )
    result = await bulk_kb.kb.upload_documents(items)
    assert all(isinstance(value, Exception) for value in result.values())
    assert len(await bulk_kb.kb.list_documents()) == 2
    assert bulk_kb.kb.vec_db.embedding_storage.index.ntotal == 2
    calls = bulk_kb.embedding.await_count, bulk_kb.saves.await_count
    monkeypatch.setattr(bulk_kb.kb.kb_db, "update_kb_stats", update)
    retried = await bulk_kb.kb.upload_documents(items)
    assert all(isinstance(value, KBDocument) for value in retried.values())
    assert (bulk_kb.embedding.await_count, bulk_kb.saves.await_count) == calls
    assert (bulk_kb.kb.kb.doc_count, bulk_kb.kb.kb.chunk_count) == (2, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["embedding", "storage"])
async def test_bulk_cancellation_drains_writes_and_can_retry(
    bulk_kb, monkeypatch, phase
):
    entered, release = asyncio.Event(), asyncio.Event()
    target = (
        bulk_kb.embedding if phase == "embedding" else bulk_kb.kb.vec_db.insert_batch
    )

    async def blocked(*args, **kwargs):
        result = await target(*args, **kwargs)
        entered.set()
        await release.wait()
        return result

    if phase == "embedding":
        monkeypatch.setattr(
            bulk_kb.kb.vec_db.embedding_provider, "get_embeddings_batch", blocked
        )
    else:
        monkeypatch.setattr(bulk_kb.kb.vec_db, "insert_batch", blocked)
    items = [document(0), document(1)]
    work = asyncio.create_task(bulk_kb.kb.upload_documents(items))
    await asyncio.wait_for(entered.wait(), 5)
    work.cancel()
    await asyncio.sleep(0)
    if phase == "storage":
        assert bulk_kb.kb._write_lock.locked() and not work.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await work
    if phase == "embedding":
        assert await bulk_kb.kb.list_documents() == []
        assert bulk_kb.kb.vec_db.embedding_storage.index.ntotal == 0
    else:
        assert len(await bulk_kb.kb.list_documents()) == 2
        assert bulk_kb.kb.vec_db.embedding_storage.index.ntotal == 2
    before = bulk_kb.embedding.await_count
    result = await bulk_kb.kb.upload_documents(items)
    assert all(isinstance(value, KBDocument) for value in result.values())
    assert bulk_kb.embedding.await_count == before + (phase == "embedding")
    assert len(await bulk_kb.kb.list_documents()) == 2


@pytest.mark.asyncio
async def test_bulk_retry_removes_uncommitted_chunk_residue_before_success(bulk_kb):
    item = document(0)
    await bulk_kb.kb.vec_db.insert_batch(
        contents=["Uncommitted stale text"],
        metadatas=[
            {
                "kb_id": bulk_kb.kb.kb.kb_id,
                "kb_doc_id": item["doc_id"],
                "chunk_index": 0,
            }
        ],
    )
    assert await bulk_kb.kb.get_document(item["doc_id"]) is None
    result = await bulk_kb.kb.upload_documents([item])
    assert isinstance(result[item["doc_id"]], KBDocument)
    chunks = await bulk_kb.kb.get_chunks_by_doc_id(item["doc_id"])
    assert [chunk["content"] for chunk in chunks] == item["pre_chunked_text"]
    assert bulk_kb.kb.vec_db.embedding_storage.index.ntotal == 1
