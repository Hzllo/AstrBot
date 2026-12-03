"""Bundled documents use the existing KB import and persistence interfaces."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
import pytest_asyncio


@pytest_asyncio.fixture
async def official_kb(tmp_path, monkeypatch, database):
    from astrbot.core.knowledge_base import kb_mgr
    from astrbot.core.knowledge_base.official import OfficialKnowledgeBase

    root = tmp_path / "kb"
    monkeypatch.setattr(kb_mgr, "FILES_PATH", str(root))
    monkeypatch.setattr(kb_mgr, "DB_PATH", root / "kb.db")
    embedded = []

    async def embed(texts, **kwargs):
        embedded.extend(texts)
        return [[1.0] + [0.0] * 511 for _ in texts]

    embedding = SimpleNamespace(
        get_dim=lambda: 512,
        get_embeddings_batch=embed,
        get_embedding=AsyncMock(return_value=[1.0] + [0.0] * 511),
    )
    providers = SimpleNamespace(get_provider_by_id=AsyncMock(return_value=embedding))
    manager = kb_mgr.KnowledgeBaseManager(providers)
    await manager.initialize()
    source = tmp_path / "official_documents"
    (source / "nested").mkdir(parents=True)
    (source / "nested" / "orders.md").write_text("# Orders\n\nOnly fixture content.")
    bootstrap = OfficialKnowledgeBase(manager, database, source_dir=source)
    yield bootstrap, manager, source, embedded
    await bootstrap.close()
    await manager.terminate()


@pytest.mark.asyncio
async def test_official_documents_are_imported_once_across_bootstrap_instances(
    official_kb, database
):
    from astrbot.core.knowledge_base.official import OfficialKnowledgeBase

    bootstrap, manager, source, embedded = official_kb
    await bootstrap.run_once()
    kb = await manager.get_kb_by_name("官方知识库")
    assert kb is not None and kb.kb.embedding_provider_id == "haulbot_local_embedding"
    docs = await kb.list_documents()
    assert [doc.doc_name for doc in docs] == ["nested/orders.md"]
    assert docs[0].chunk_count > 0 and embedded
    previous_id, previous_embedding_count = docs[0].doc_id, len(embedded)
    await OfficialKnowledgeBase(manager, database, source_dir=source).run_once()
    assert [doc.doc_id for doc in await kb.list_documents()] == [previous_id]
    assert len(embedded) == previous_embedding_count


@pytest.mark.asyncio
async def test_identical_unmanaged_document_is_preserved_on_first_sync_and_restart(
    official_kb, database
):
    from astrbot.core.knowledge_base.official import OfficialKnowledgeBase
    from astrbot.dashboard.services.knowledge_base_service import KnowledgeBaseService

    _, manager, source, embedded = official_kb
    kb = await manager.create_kb(
        kb_name="官方知识库", embedding_provider_id="haulbot_local_embedding"
    )
    name = "nested/orders.md"
    manual = await kb.upload_document(name, (source / name).read_bytes(), "md")
    kb_id = kb.kb.kb_id
    manual_chunks = await kb.get_chunks_by_doc_id(manual.doc_id)
    assert UUID(manual.doc_id).version == 4
    assert (
        await database.get_preference("official_knowledge_base", kb_id, "sources")
        is None
    )
    managed_id = None
    for imported in (1, 0):
        await manager.terminate()
        await manager.initialize()
        report = await OfficialKnowledgeBase(
            manager, database, source_dir=source
        ).run_once()
        assert report == {
            "imported": imported,
            "skipped": 1 - imported,
            "removed": 0,
            "failed": 0,
        }
        receipt = await database.get_preference(
            "official_knowledge_base", kb_id, "sources"
        )
        current_id = receipt.value[name]["doc_id"]
        assert UUID(current_id).version == 5
        if managed_id is not None:
            assert current_id == managed_id
        managed_id = current_id
        kb = await manager.get_kb(kb_id)
        docs = await kb.list_documents()
        assert {doc.doc_id for doc in docs} == {manual.doc_id, managed_id}
        assert {doc.doc_name for doc in docs} == {name}
        assert await kb.get_chunks_by_doc_id(manual.doc_id) == manual_chunks
        expected_chunks = manual.chunk_count * 2
        assert sum(doc.chunk_count for doc in docs) == expected_chunks
        assert (
            kb.vec_db.embedding_storage.index.ntotal == len(embedded) == expected_chunks
        )
        service = KnowledgeBaseService(SimpleNamespace(kb_manager=manager))
        stats = await service.get_kb_stats(kb_id)
        assert stats["doc_count"] == await kb.count_documents() == 2
        assert stats["chunk_count"] == expected_chunks
        listed = await service.list_documents(kb_id=kb_id, page=1, page_size=10)
        assert listed["total"] == len(listed["items"]) == 2


@pytest.mark.asyncio
async def test_unmanaged_same_name_is_preserved_and_only_owned_documents_are_updated(
    official_kb,
):
    bootstrap, manager, source, _ = official_kb
    kb = await manager.create_kb(
        kb_name="官方知识库", embedding_provider_id="haulbot_local_embedding"
    )
    old = await kb.upload_document("orders.md", b"Different old contents.", "md")
    manual = await kb.upload_document("notes.md", b"Personal manual document.", "md")
    await bootstrap.run_once()
    docs = await kb.list_documents()
    assert {doc.doc_name for doc in docs} == {
        "nested/orders.md",
        "orders.md",
        "notes.md",
    }
    assert await kb.get_document(old.doc_id) is not None
    official_id = next(doc.doc_id for doc in docs if doc.doc_name == "nested/orders.md")
    later_manual = await kb.upload_document(
        "nested/orders.md", b"Later personal document.", "md"
    )
    (source / "nested" / "orders.md").write_text("# Orders\n\nUpdated bundled content.")
    await bootstrap.run_once()
    assert await kb.get_document(official_id) is None
    assert await kb.get_document(manual.doc_id) is not None
    assert await kb.get_document(later_manual.doc_id) is not None
    assert len(await kb.list_documents()) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("after_commit", [False, True])
async def test_failed_import_preserves_old_document_and_retries_without_duplicate_receipt(
    official_kb, monkeypatch, after_commit
):
    bootstrap, manager, _, embedded = official_kb
    kb = await manager.create_kb(
        kb_name="官方知识库", embedding_provider_id="haulbot_local_embedding"
    )
    old = await kb.upload_document(
        "orders.md", b"Old document stays until success.", "md"
    )
    if after_commit:
        owner, method = manager.kb_db, "update_kb_stats"
    else:
        owner, method = (
            manager.provider_manager.get_provider_by_id.return_value,
            "get_embeddings_batch",
        )
    original = getattr(owner, method)
    monkeypatch.setattr(
        owner, method, AsyncMock(side_effect=RuntimeError("Fixture failure"))
    )
    report = await bootstrap.run_once()
    assert report["failed"] == 1
    assert await kb.get_document(old.doc_id) is not None
    committed = [
        doc.doc_id for doc in await kb.list_documents() if doc.doc_id != old.doc_id
    ]
    before_retry = len(embedded)
    monkeypatch.setattr(owner, method, original)
    await bootstrap.run_once()
    docs = await kb.list_documents()
    assert len(docs) == 2
    imported = next(doc for doc in docs if doc.doc_name == "nested/orders.md")
    assert await kb.get_document(old.doc_id) is not None
    if after_commit:
        assert [imported.doc_id] == committed
        assert len(embedded) == before_retry


@pytest.mark.asyncio
async def test_removed_source_deletes_only_its_managed_document(official_kb):
    bootstrap, manager, source, _ = official_kb
    await bootstrap.run_once()
    kb = await manager.get_kb_by_name("官方知识库")
    manual = await kb.upload_document(
        "nested/orders.md", b"Unmanaged manual contents.", "md"
    )
    (source / "nested" / "orders.md").unlink()
    await bootstrap.run_once()
    assert [doc.doc_id for doc in await kb.list_documents()] == [manual.doc_id]


@pytest.mark.asyncio
async def test_lost_receipt_after_committed_upload_reuses_its_stable_document(
    official_kb, database, monkeypatch
):
    from astrbot.core.knowledge_base.official import OfficialKnowledgeBase

    bootstrap, manager, source, embedded = official_kb
    original = database.insert_preference_or_update
    fail_once = [True]

    async def persist(scope, scope_id, key, value):
        if (
            scope == "official_knowledge_base"
            and any(not row.get("pending_metadata") for row in value.values())
            and fail_once
        ):
            fail_once.pop()
            raise RuntimeError("Receipt acknowledgement lost")
        return await original(scope, scope_id, key, value)

    monkeypatch.setattr(database, "insert_preference_or_update", persist)
    assert (await bootstrap.run_once())["failed"] == 1
    kb = await manager.get_kb_by_name("官方知识库")
    committed = [doc.doc_id for doc in await kb.list_documents()]
    before_retry = len(embedded)
    await OfficialKnowledgeBase(manager, database, source_dir=source).run_once()
    assert [doc.doc_id for doc in await kb.list_documents()] == committed
    assert len(embedded) == before_retry


@pytest.mark.asyncio
async def test_background_owner_starts_without_waiting_and_drains_current_import_on_close(
    official_kb, monkeypatch
):
    bootstrap, manager, source, _ = official_kb
    (source / "z.txt").write_text("Do not start this document after shutdown.")
    started, release = asyncio.Event(), asyncio.Event()
    embedding = manager.provider_manager.get_provider_by_id.return_value
    original = embedding.get_embeddings_batch

    async def gated(texts, **kwargs):
        started.set()
        await release.wait()
        return await original(texts, **kwargs)

    monkeypatch.setattr(embedding, "get_embeddings_batch", gated)
    bootstrap.start()
    await asyncio.wait_for(started.wait(), 5)
    closing = asyncio.create_task(bootstrap.close())
    await asyncio.sleep(0)
    try:
        assert not closing.done()
    finally:
        release.set()
        await closing
    kb = await manager.get_kb_by_name("官方知识库")
    assert [doc.doc_name for doc in await kb.list_documents()] == ["nested/orders.md"]


@pytest.mark.asyncio
async def test_conflicting_embedding_binding_is_reported_without_changing_the_user_library(
    official_kb,
):
    bootstrap, manager, _, embedded = official_kb
    kb = await manager.create_kb(
        kb_name="官方知识库", embedding_provider_id="custom-model"
    )
    with pytest.raises(ValueError, match="embedding"):
        await bootstrap.run_once()
    assert kb.kb.embedding_provider_id == "custom-model"
    assert await kb.list_documents() == [] and embedded == []


@pytest.mark.asyncio
async def test_manager_replacement_retains_one_write_owner_and_rejects_old_instance(
    official_kb,
):
    _, manager, _, _ = official_kb
    old = await manager.create_kb(
        kb_name="官方知识库", embedding_provider_id="haulbot_local_embedding"
    )
    original_lock = old._write_lock
    updated = await manager.update_kb(
        old.kb.kb_id, "官方知识库", description="Updated description"
    )
    assert updated is not old and updated._write_lock is original_lock
    with pytest.raises(RuntimeError, match="closed"):
        await old.upload_document("old.md", b"No stale writes.", "md")


@pytest.mark.asyncio
async def test_nested_supported_formats_are_read_only_and_os_files_are_ignored(
    official_kb,
):
    bootstrap, manager, source, _ = official_kb
    (source / "nested" / "policy.TXT").write_bytes(b"Supported future text source.\r\n")
    (source / ".DS_Store").write_bytes(b"OS metadata")
    (source / "unsupported.bin").write_bytes(b"Unsupported bytes")
    before = {
        path.relative_to(source): path.read_bytes()
        for path in source.rglob("*")
        if path.is_file()
    }
    report = await bootstrap.run_once()
    kb = await manager.get_kb_by_name("官方知识库")
    assert report["imported"] == 2
    assert {doc.doc_name for doc in await kb.list_documents()} == {
        "nested/orders.md",
        "nested/policy.TXT",
    }
    assert {
        path.relative_to(source): path.read_bytes()
        for path in source.rglob("*")
        if path.is_file()
    } == before


@pytest.mark.asyncio
async def test_missing_model_stays_in_background_and_logs_no_exception_payload(
    official_kb, monkeypatch, caplog
):
    bootstrap, manager, _, _ = official_kb
    reached = asyncio.Event()
    embedding = manager.provider_manager.get_provider_by_id.return_value

    async def unavailable(_):
        reached.set()
        raise RuntimeError("credential=fixture-private-value")

    monkeypatch.setattr(embedding, "get_embedding", unavailable)
    bootstrap.start()
    await asyncio.wait_for(reached.wait(), 5)
    await bootstrap.close()
    assert await manager.get_kb_by_name("官方知识库") is None
    assert "fixture-private-value" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("after_metadata", [False, True])
async def test_source_reversion_after_failed_cleanup_preserves_current_version_once(
    official_kb, monkeypatch, after_metadata
):
    from astrbot.core.db.vec_db.faiss_impl.vec_db import FaissVecDB

    bootstrap, manager, source, _ = official_kb
    path = source / "nested" / "orders.md"
    original_content = path.read_bytes()
    await bootstrap.run_once()
    kb = await manager.get_kb_by_name("官方知识库")
    first = (await kb.list_documents())[0]
    if after_metadata:
        owner, method = FaissVecDB, "delete_documents"
        original = owner.delete_documents

        async def fail_cleanup(self, metadata_filters):
            if metadata_filters.get("kb_doc_id") == first.doc_id:
                raise OSError("Fixture vector cleanup failure")
            return await original(self, metadata_filters)
    else:
        owner, method = kb.kb_db, "delete_document_by_id"
        original = owner.delete_document_by_id

        async def fail_cleanup(doc_id, vec_db):
            if doc_id == first.doc_id:
                raise OSError("Fixture document cleanup failure")
            return await original(doc_id, vec_db)

    monkeypatch.setattr(owner, method, fail_cleanup)
    path.write_text("# Orders\n\nChanged version B.")
    assert (await bootstrap.run_once())["failed"] == 1
    monkeypatch.setattr(owner, method, original)
    path.write_bytes(original_content)
    assert (await bootstrap.run_once())["failed"] == 0
    assert [doc.doc_id for doc in await kb.list_documents()] == [first.doc_id]
    assert await kb.get_chunk_count_by_doc_id(first.doc_id) == first.chunk_count
