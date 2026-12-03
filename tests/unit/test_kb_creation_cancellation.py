"""Creating a KB owns local transactions and every initializing connection."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from astrbot.core.db.vec_db.faiss_impl.document_storage import DocumentStorage


@pytest_asyncio.fixture
async def creation_manager(tmp_path, monkeypatch):
    from astrbot.core.knowledge_base import kb_mgr

    root = tmp_path / "knowledge"
    monkeypatch.setattr(kb_mgr, "FILES_PATH", str(root))
    monkeypatch.setattr(kb_mgr, "DB_PATH", root / "kb.db")
    provider = SimpleNamespace(get_dim=lambda: 2)
    manager = kb_mgr.KnowledgeBaseManager(
        SimpleNamespace(get_provider_by_id=AsyncMock(return_value=provider))
    )
    await manager.initialize()
    yield manager
    await manager.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["flush", "initialize", "commit"])
@pytest.mark.parametrize("cancellations", [1, 2])
async def test_create_kb_drains_local_transactions_before_propagating_cancellation(
    creation_manager, monkeypatch, phase, cancellations
):
    manager = creation_manager
    entered, release = asyncio.Event(), asyncio.Event()
    stores = []
    interrupted = False
    initialize = DocumentStorage.initialize
    flush, commit = AsyncSession.flush, AsyncSession.commit

    async def wait_for_release():
        nonlocal interrupted
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            interrupted = True
            raise

    async def initializing(store):
        stores.append(store)
        await initialize(store)
        if phase == "initialize":
            await wait_for_release()

    async def flushing(session, *args, **kwargs):
        result = await flush(session, *args, **kwargs)
        if phase == "flush" and session.bind is manager.kb_db.engine:
            await wait_for_release()
        return result

    async def committing(session, *args, **kwargs):
        result = await commit(session, *args, **kwargs)
        if phase == "commit" and session.bind is manager.kb_db.engine:
            await wait_for_release()
        return result

    monkeypatch.setattr(DocumentStorage, "initialize", initializing)
    monkeypatch.setattr(AsyncSession, "flush", flushing)
    monkeypatch.setattr(AsyncSession, "commit", committing)
    work = asyncio.create_task(
        manager.create_kb("Cancelled creation", embedding_provider_id="fixture")
    )
    try:
        await asyncio.wait_for(entered.wait(), 5)
        for _ in range(cancellations):
            work.cancel()
            await asyncio.sleep(0)
        assert not interrupted, "Cancellation interrupted a local SQLite operation"
        assert not work.done(), (
            "The caller returned before its local transaction drained"
        )
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(work, 5)
        if phase == "commit":
            assert len(manager.kb_insts) == 1
            assert await manager.kb_db.get_kb_by_name("Cancelled creation") is not None
            await manager.terminate()
        else:
            assert manager.kb_insts == {}
            assert await manager.kb_db.get_kb_by_name("Cancelled creation") is None
        assert all(store.engine is None for store in stores)
    finally:
        release.set()
        await asyncio.gather(work, return_exceptions=True)
        for store in stores:
            if store.engine is not None:
                await store.close()


@pytest.mark.asyncio
async def test_failed_vector_initialization_closes_unpublished_storage(
    creation_manager, monkeypatch
):
    initialize = DocumentStorage.initialize
    stores = []

    async def fail(store):
        stores.append(store)
        await initialize(store)
        raise OSError("Synthetic initialization failure")

    monkeypatch.setattr(DocumentStorage, "initialize", fail)
    try:
        with pytest.raises(OSError):
            await creation_manager.create_kb(
                "Failed creation", embedding_provider_id="fixture"
            )
        assert creation_manager.kb_insts == {}
        assert await creation_manager.kb_db.get_kb_by_name("Failed creation") is None
        assert stores and stores[0].engine is None
    finally:
        for store in stores:
            if store.engine is not None:
                await store.close()


@pytest.mark.asyncio
async def test_schema_probe_does_not_swallow_sql_cancellation(
    creation_manager, monkeypatch
):
    execute = AsyncConnection.execute

    async def cancelled(connection, statement, *args, **kwargs):
        if "ALTER TABLE documents ADD COLUMN kb_doc_id" in str(statement):
            raise asyncio.CancelledError
        return await execute(connection, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncConnection, "execute", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await creation_manager.create_kb(
            "Schema cancellation", embedding_provider_id="fixture"
        )
    assert creation_manager.kb_insts == {}
    assert await creation_manager.kb_db.get_kb_by_name("Schema cancellation") is None
