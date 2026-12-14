"""Owned SQLite/KB commits survive repeated cancellation and guarded deletion."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import aiosqlite
import pytest
import pytest_asyncio

from astrbot.core.knowledge_base.models import KBDocument
from astrbot.dashboard.services import virtual_person_service as module
from astrbot.dashboard.services.virtual_person_service import VirtualPersonService


@pytest_asyncio.fixture
async def owned_kb(tmp_path, monkeypatch):
    from astrbot.core.knowledge_base import kb_mgr

    root = tmp_path / "knowledge"
    monkeypatch.setattr(kb_mgr, "FILES_PATH", str(root))
    monkeypatch.setattr(kb_mgr, "DB_PATH", root / "kb.db")

    async def embed(texts, **kwargs):
        return [[float(len(text)), 1.0] for text in texts]

    provider = SimpleNamespace(
        get_dim=lambda: 2, get_embeddings_batch=AsyncMock(side_effect=embed)
    )
    manager = kb_mgr.KnowledgeBaseManager(
        SimpleNamespace(get_provider_by_id=AsyncMock(return_value=provider))
    )
    await manager.initialize()
    kb = await manager.create_kb("Owned fixtures", embedding_provider_id="fixture")
    yield SimpleNamespace(
        kb=kb, manager=manager, embedded=provider.get_embeddings_batch
    )
    await manager.terminate()


@pytest.mark.asyncio
async def test_persist_repeated_cancellation_finishes_real_sqlite_commit(
    database, tmp_path, monkeypatch
):
    monkeypatch.setattr(module, "get_astrbot_data_path", lambda: str(tmp_path))
    service = VirtualPersonService(SimpleNamespace(), database)
    entered, release = asyncio.Event(), asyncio.Event()
    commit = aiosqlite.Connection.commit
    interrupted = False
    writing = None

    async def blocked(connection):
        nonlocal interrupted, writing
        writing = asyncio.current_task()
        entered.set()
        try:
            await release.wait()
            return await commit(connection)
        except asyncio.CancelledError:
            interrupted = True
            raise

    monkeypatch.setattr(aiosqlite.Connection, "commit", blocked)
    work = asyncio.create_task(service._persist("fixture-owner", "owner", {"value": 1}))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        for _ in range(2):
            work.cancel()
            await asyncio.sleep(0)
        assert not interrupted, "Repeated caller cancellation reached the SQLite writer"
        assert not work.done() and service._save_lock.locked()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(work, 5)
        stored = await database.get_preference(
            "virtual_person", "fixture-owner", "owner"
        )
        assert stored.value == {"value": 1}
        await service._persist("fixture-owner", "owner", {"value": 2})
        assert (
            await database.get_preference("virtual_person", "fixture-owner", "owner")
        ).value == {"value": 2}
    finally:
        release.set()
        await asyncio.gather(work, return_exceptions=True)
        if writing is not None:
            await asyncio.gather(writing, return_exceptions=True)


@pytest.mark.asyncio
async def test_bulk_repeated_cancellation_keeps_commit_owned_and_reuses_documents(
    owned_kb, monkeypatch
):
    host = owned_kb
    entered, release = asyncio.Event(), asyncio.Event()
    insert = host.kb.vec_db.insert_batch
    interrupted = False
    writing = None

    async def blocked(*args, **kwargs):
        nonlocal interrupted, writing
        writing = asyncio.current_task()
        result = await insert(*args, **kwargs)
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            interrupted = True
            raise
        return result

    monkeypatch.setattr(host.kb.vec_db, "insert_batch", blocked)
    items = [
        {
            "doc_id": str(uuid4()),
            "file_name": f"source-{index}.md",
            "file_type": "md",
            "pre_chunked_text": [f"Fixture source {index}"],
        }
        for index in range(2)
    ]
    work = asyncio.create_task(host.kb.upload_documents(items))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        for _ in range(2):
            work.cancel()
            await asyncio.sleep(0)
        assert not interrupted, "Repeated cancellation interrupted the local KB commit"
        assert not work.done() and host.kb._write_lock.locked()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(work, 5)
        assert len(await host.kb.list_documents()) == 2
        assert host.kb.vec_db.embedding_storage.index.ntotal == 2
        embeddings = host.embedded.await_count
        result = await host.kb.upload_documents(items)
        assert all(isinstance(value, KBDocument) for value in result.values())
        assert host.embedded.await_count == embeddings
        assert host.kb.vec_db.embedding_storage.index.ntotal == 2
    finally:
        release.set()
        await asyncio.gather(work, return_exceptions=True)
        if writing is not None:
            await asyncio.gather(writing, return_exceptions=True)


@pytest.mark.asyncio
async def test_conditional_delete_rechecks_after_queued_manual_edit(owned_kb):
    kb = owned_kb.kb
    document = await kb.upload_document(
        "source.md", None, "md", pre_chunked_text=["Original text"]
    )
    expected = await kb.document_fingerprint(document.doc_id)
    chunks = await kb.get_chunks_by_doc_id(document.doc_id)
    async with kb._write_lock:
        deleting = asyncio.create_task(
            kb.delete_document_if_unchanged(document.doc_id, expected)
        )
        await asyncio.sleep(0)
        assert not deleting.done()
        await kb.vec_db.document_storage.update_document_by_doc_id(
            chunks[0]["chunk_id"], "Manual edit must remain"
        )
    assert not await deleting
    assert await kb.get_document(document.doc_id) is not None
    assert [
        chunk["content"] for chunk in await kb.get_chunks_by_doc_id(document.doc_id)
    ] == ["Manual edit must remain"]


@pytest.mark.asyncio
async def test_conditional_delete_accepts_unchanged_and_already_missing_documents(
    owned_kb,
):
    kb = owned_kb.kb
    document = await kb.upload_document(
        "source.md", None, "md", pre_chunked_text=["Original text"]
    )
    expected = await kb.document_fingerprint(document.doc_id)
    assert expected == module.digest(
        {"doc_name": "source.md", "file_type": "md", "chunks": ["Original text"]}
    )
    assert await kb.delete_document_if_unchanged(document.doc_id, expected)
    assert await kb.delete_document_if_unchanged(document.doc_id, expected)
    assert await kb.get_document(document.doc_id) is None
    assert kb.vec_db.embedding_storage.index.ntotal == 0


@pytest.mark.asyncio
async def test_source_cleanup_uses_conditional_delete_when_manual_edit_races(
    owned_kb, tmp_path, monkeypatch
):
    host, kb = owned_kb, owned_kb.kb
    monkeypatch.setattr(module, "get_astrbot_data_path", lambda: str(tmp_path))
    service = VirtualPersonService(SimpleNamespace(kb_manager=host.manager), None)
    service._save = AsyncMock()
    service._save_owner = AsyncMock()
    service._identity = AsyncMock()
    item = {
        "source_id": "messages:fixture",
        "title": "Fixture",
        "kind": "messages",
        "text": "Original owner statement",
        "url": None,
        "created_at": None,
        "modified_at": None,
        "sender_id": "fixture-owner",
        "owner_authored": True,
        "automation": False,
    }
    service._materials = AsyncMock(return_value=[item])
    topic_id = module.digest(["knowledge", "Fixture", "Operations"])
    topic_key = "knowledge:" + topic_id
    record = {
        "id": "fixture-task",
        "status": "applying",
        "outputs": {"knowledge_base": module._output()},
        "draft": {
            "knowledge": [
                {
                    "id": topic_id,
                    "title": "Fixture",
                    "scope": "Operations",
                    "sections": [
                        {
                            "heading": "Handling rule",
                            "text": "Confirm the original work statement.",
                            "source_ids": [item["source_id"]],
                            "as_of": None,
                            "status": "current",
                        }
                    ],
                }
            ]
        },
        "_analysis_failures": {},
        "_analysis_uncovered_sources": [],
    }
    owner = {"kb_id": kb.kb.kb_id, "kb_name": kb.kb.kb_name, "documents": {}}
    await service._write_knowledge(record, "fixture-identity", owner)
    old_id = owner["documents"][topic_key]["doc_id"]
    old_chunk = (await kb.get_chunks_by_doc_id(old_id))[0]
    record["draft"]["knowledge"][0]["sections"][0]["text"] = (
        "Confirm the changed work statement."
    )
    original_hash = kb.document_fingerprint
    conditional = getattr(kb, "delete_document_if_unchanged", None)
    edited = False

    async def manual_edit():
        nonlocal edited
        if not edited:
            async with kb._write_lock:
                await kb.vec_db.document_storage.update_document_by_doc_id(
                    old_chunk["chunk_id"], "Manual content remains"
                )
            edited = True

    async def stale_hash(doc_id):
        value = await original_hash(doc_id)
        current = owner["documents"][topic_key]
        if doc_id == old_id and current["doc_id"] != old_id and current["completed"]:
            await manual_edit()
        return value

    async def guarded(doc_id, expected_hash):
        if doc_id == old_id:
            await manual_edit()
        return await conditional(doc_id, expected_hash)

    monkeypatch.setattr(kb, "document_fingerprint", stale_hash)
    monkeypatch.setattr(kb, "delete_document_if_unchanged", guarded, raising=False)
    await service._write_knowledge(record, "fixture-identity", owner)
    assert edited
    output = record["outputs"]["knowledge_base"]
    assert output["status"] == "conflict" and output["error"] == "DOCUMENT_CONFLICT"
    assert await kb.get_document(old_id) is not None
    assert [chunk["content"] for chunk in await kb.get_chunks_by_doc_id(old_id)] == [
        "Manual content remains"
    ]
    assert len(await kb.list_documents()) == 2
