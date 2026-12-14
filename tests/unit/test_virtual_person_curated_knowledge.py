"""Curated topics replace only unchanged initialization-owned KB documents."""

import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from astrbot.dashboard.services import virtual_person_service as module
from astrbot.dashboard.services.virtual_person_service import VirtualPersonService


def material(source_id="messages:source"):
    return {
        "source_id": source_id,
        "title": "Fixture team chat",
        "kind": "messages",
        "text": "RAW_NOISE_MUST_STAY_IN_ARCHIVE. A long unrelated fixture exchange.",
        "url": "https://example.com/source",
        "created_at": "2026-01-01T08:00:00+00:00",
        "modified_at": "2026-01-02T08:00:00+00:00",
        "sender_id": "fixture-owner",
        "owner_authored": True,
        "automation": False,
    }


def topic(index=0, *, text="Validate the shipment cost before confirmation."):
    title, scope = f"Shipment pricing {index}", "Warehouse operations"
    return {
        "id": module.digest(["knowledge", title, scope]),
        "title": title,
        "scope": scope,
        "sections": [
            {
                "heading": "Pricing rule",
                "text": text,
                "source_ids": ["messages:source"],
                "as_of": "2026-01-02",
                "status": "current",
            }
        ],
    }


@pytest_asyncio.fixture
async def curated(tmp_path, monkeypatch):
    from astrbot.core.knowledge_base import kb_mgr

    root = tmp_path / "knowledge"
    monkeypatch.setattr(kb_mgr, "FILES_PATH", str(root))
    monkeypatch.setattr(kb_mgr, "DB_PATH", root / "kb.db")
    monkeypatch.setattr(module, "get_astrbot_data_path", lambda: str(tmp_path))

    async def embed(texts, **kwargs):
        return [[float(len(text)), 1.0] for text in texts]

    embedding = AsyncMock(side_effect=embed)
    provider = SimpleNamespace(get_dim=lambda: 2, get_embeddings_batch=embedding)
    manager = kb_mgr.KnowledgeBaseManager(
        SimpleNamespace(get_provider_by_id=AsyncMock(return_value=provider))
    )
    await manager.initialize()
    kb = await manager.create_kb("Curated fixture", embedding_provider_id="fixture")
    service = VirtualPersonService(SimpleNamespace(kb_manager=manager), None)
    service._save = AsyncMock()
    owner_saves = []

    async def save_owner(identity, owner):
        owner_saves.append(copy.deepcopy(owner))

    service._save_owner = AsyncMock(side_effect=save_owner)
    service._identity = AsyncMock()
    sources = [material(), material("messages:another")]
    service._materials = AsyncMock(side_effect=lambda record: copy.deepcopy(sources))
    owner = {"kb_id": kb.kb.kb_id, "kb_name": kb.kb.kb_name, "documents": {}}
    record = {
        "id": "fixture-task",
        "status": "applying",
        "outputs": {"knowledge_base": module._output()},
        "draft": {"knowledge": [topic()]},
        "_analysis_failures": {},
        "_analysis_uncovered_sources": [],
        "_knowledge_total": 1,
    }
    yield SimpleNamespace(
        kb=kb,
        manager=manager,
        service=service,
        record=record,
        owner=owner,
        sources=sources,
        embedding=embedding,
        owner_saves=owner_saves,
    )
    await manager.terminate()


async def import_topics(host):
    await host.service._write_knowledge(host.record, "fixture-identity", host.owner)
    return host.record["outputs"]["knowledge_base"]


async def document_text(kb, doc_id):
    chunks = await kb.get_chunks_by_doc_id(doc_id, limit=1000)
    return "\n".join(chunk["content"] for chunk in chunks)


async def owned_document(host, key="messages:legacy", *, text="Old raw fixture"):
    document = await host.kb.upload_document(
        "Legacy fixture.md", None, "md", pre_chunked_text=[text]
    )
    host.owner["documents"][key] = {
        "doc_id": document.doc_id,
        "document_hash": await host.kb.document_fingerprint(document.doc_id),
        "completed": True,
        "cleanup": [],
    }
    return document


@pytest.mark.asyncio
async def test_curated_topic_imports_business_markdown_without_source_metadata(
    curated,
):
    host = curated
    host.record["draft"]["knowledge"][0]["category"] = "Warehouse"
    output = await import_topics(host)
    documents = await host.kb.list_documents()
    assert len(documents) == 1
    assert documents[0].doc_name == "Warehouse｜Shipment pricing 0.md"
    text = await document_text(host.kb, documents[0].doc_id)
    assert text.startswith("Warehouse｜Shipment pricing 0")
    for value in (
        "Validate the shipment cost before confirmation.",
        "2026-01-02",
        "Warehouse operations",
        "来源数：1",
    ):
        assert value in text
    # Provenance stays in the draft and the owner ledger, not in retrieved chunks.
    for value in (
        "RAW_NOISE_MUST_STAY_IN_ARCHIVE",
        "messages:source",
        "https://example.com/source",
        "2026-01-01T08:00:00+00:00",
    ):
        assert value not in text
    assert output["status"] == "completed" and output["completed"] == 1
    assert host.owner["documents"]["knowledge:" + topic()["id"]]["source_ids"] == [
        "messages:source"
    ]


@pytest.mark.asyncio
async def test_all_curated_topics_replace_owned_raw_imports_and_keep_manual_files(
    curated,
):
    host = curated
    old = [
        await owned_document(host, "messages:legacy"),
        await owned_document(host, "documents:legacy"),
    ]
    manual = await host.kb.upload_document(
        "Manual fixture.md", None, "md", pre_chunked_text=["Keep manual upload"]
    )
    host.service.root.mkdir(parents=True, exist_ok=True)
    snapshot = host.service.root / "source-snapshot.json"
    snapshot.write_text("Raw fixture archive must remain")
    output = await import_topics(host)
    assert output["status"] == "completed" and output["completed"] == 1
    for document in old:
        assert await host.kb.get_document(document.doc_id) is None
    assert await host.kb.get_document(manual.doc_id) is not None
    assert len(await host.kb.list_documents()) == 2
    assert len(host.owner["documents"]) == 1
    assert snapshot.read_text() == "Raw fixture archive must remain"


@pytest.mark.asyncio
async def test_topic_retries_and_reordering_reuse_committed_documents(curated):
    host = curated
    host.record["draft"]["knowledge"] = [topic(0), topic(1)]
    host.record["_knowledge_total"] = 2
    await import_topics(host)
    before = {doc.doc_id for doc in await host.kb.list_documents()}
    embeddings = host.embedding.await_count
    host.record["draft"]["knowledge"].reverse()
    host.sources[0]["text"] += " More raw noise that is not curated knowledge."
    output = await import_topics(host)
    assert output["status"] == "completed" and output["completed"] == 2
    assert {doc.doc_id for doc in await host.kb.list_documents()} == before
    assert host.embedding.await_count == embeddings


@pytest.mark.asyncio
async def test_changed_topic_body_and_scope_replace_versions_without_duplication(
    curated,
):
    host = curated
    await import_topics(host)
    previous = (await host.kb.list_documents())[0].doc_id
    host.record["draft"]["knowledge"][0]["sections"][0]["text"] = (
        "Confirm the new shipment pricing schedule before quotation."
    )
    await import_topics(host)
    updated = (await host.kb.list_documents())[0]
    assert updated.doc_id != previous
    assert await host.kb.get_document(previous) is None
    assert "new shipment pricing schedule" in await document_text(
        host.kb, updated.doc_id
    )
    replacement = topic()
    replacement["scope"] = "Another warehouse"
    replacement["id"] = module.digest(
        ["knowledge", replacement["title"], replacement["scope"]]
    )
    host.record["draft"]["knowledge"] = [replacement]
    output = await import_topics(host)
    assert output["status"] == "completed"
    assert len(await host.kb.list_documents()) == 1
    assert await host.kb.get_document(updated.doc_id) is None


@pytest.mark.asyncio
async def test_partial_batches_keep_successes_and_old_imports_until_retry_finishes(
    curated, monkeypatch
):
    host = curated
    old = await owned_document(host)
    host.record["draft"]["knowledge"] = [topic(index) for index in range(35)]
    host.record["_knowledge_total"] = 35
    upload = host.kb.upload_documents
    calls = []
    fail = True

    async def partial(documents, **kwargs):
        nonlocal fail
        calls.append(len(documents))
        assert len(documents) <= 32
        assert (
            sum(
                len(chunk)
                for document in documents
                for chunk in document["pre_chunked_text"]
            )
            <= 262144
        )
        if len(calls) == 2 and fail:
            fail = False
            raise OSError("Synthetic second-batch failure")
        return await upload(documents, **kwargs)

    monkeypatch.setattr(host.kb, "upload_documents", partial)
    output = await import_topics(host)
    assert output["status"] == "failed" and output["completed"] == 32
    assert output["failed"] == 3 and calls == [32, 3]
    assert await host.kb.get_document(old.doc_id) is not None
    assert len(await host.kb.list_documents()) == 33
    successful = {
        doc.doc_id for doc in await host.kb.list_documents() if doc.doc_id != old.doc_id
    }
    embeddings = host.embedding.await_count
    calls.clear()
    output = await import_topics(host)
    assert output["status"] == "completed" and output["completed"] == 35
    assert output["failed"] == 0 and calls == [3]
    documents = {doc.doc_id for doc in await host.kb.list_documents()}
    assert successful <= documents and len(documents) == 35
    assert await host.kb.get_document(old.doc_id) is None
    assert host.embedding.await_count == embeddings + 1


@pytest.mark.asyncio
async def test_curated_batch_payload_stays_within_character_limit(curated, monkeypatch):
    host = curated
    host.record["draft"]["knowledge"] = [
        topic(index, text=f"Unique curated topic {index}. " * 3500)
        for index in range(4)
    ]
    host.record["_knowledge_total"] = 4
    upload = host.kb.upload_documents
    sizes = []

    async def counted(documents, **kwargs):
        sizes.append(
            sum(
                len(chunk)
                for document in documents
                for chunk in document["pre_chunked_text"]
            )
        )
        return await upload(documents, **kwargs)

    monkeypatch.setattr(host.kb, "upload_documents", counted)
    output = await import_topics(host)
    assert output["status"] == "completed" and output["completed"] == 4
    assert len(sizes) >= 2 and max(sizes) <= 262144


@pytest.mark.asyncio
async def test_untraceable_curated_source_does_not_import_or_delete_existing_data(
    curated,
):
    host = curated
    old = await owned_document(host)
    host.record["draft"]["knowledge"][0]["sections"][0]["source_ids"] = [
        "messages:invented"
    ]
    output = await import_topics(host)
    assert output["status"] == "conflict" and output["error"] == "INVALID_SOURCE"
    assert output["completed"] == 0
    assert await host.kb.get_document(old.doc_id) is not None
    assert len(await host.kb.list_documents()) == 1


@pytest.mark.asyncio
async def test_atomic_cleanup_retains_a_manual_edit_after_new_topics_commit(
    curated, monkeypatch
):
    host = curated
    old = await owned_document(host)
    chunk = (await host.kb.get_chunks_by_doc_id(old.doc_id))[0]
    conditional = host.kb.delete_document_if_unchanged
    called = False

    async def edit_then_delete(doc_id, expected):
        nonlocal called
        called = True
        assert doc_id == old.doc_id
        assert len(await host.kb.list_documents()) == 2
        assert any(
            any(
                entry["doc_id"] != old.doc_id and entry["completed"]
                for entry in saved["documents"].values()
            )
            for saved in host.owner_saves
        )
        async with host.kb._write_lock:
            await host.kb.vec_db.document_storage.update_document_by_doc_id(
                chunk["chunk_id"], "Manual edit must remain"
            )
        return await conditional(doc_id, expected)

    monkeypatch.setattr(host.kb, "delete_document_if_unchanged", edit_then_delete)
    output = await import_topics(host)
    assert called
    assert output["status"] == "conflict" and output["error"] == "DOCUMENT_CONFLICT"
    assert output["completed"] == 1
    assert await document_text(host.kb, old.doc_id) == "Manual edit must remain"
    assert len(await host.kb.list_documents()) == 2
    assert host.owner["documents"]["messages:legacy"]["doc_id"] == old.doc_id


@pytest.mark.asyncio
@pytest.mark.parametrize("removed", [False, True])
async def test_user_changes_to_a_curated_document_block_automatic_replacement(
    curated, removed
):
    host = curated
    await import_topics(host)
    current = (await host.kb.list_documents())[0]
    if removed:
        await host.kb.delete_document(current.doc_id)
    else:
        chunk = (await host.kb.get_chunks_by_doc_id(current.doc_id))[0]
        async with host.kb._write_lock:
            await host.kb.vec_db.document_storage.update_document_by_doc_id(
                chunk["chunk_id"], "Manual curated edit"
            )
    embeddings = host.embedding.await_count
    host.record["draft"]["knowledge"][0]["sections"][0]["text"] = "New model result"
    output = await import_topics(host)
    assert output["status"] == "conflict"
    assert output["error"] == ("DOCUMENT_REMOVED" if removed else "DOCUMENT_CONFLICT")
    assert host.embedding.await_count == embeddings
    assert len(await host.kb.list_documents()) == int(not removed)


@pytest.mark.asyncio
@pytest.mark.parametrize("analysis_failed", [False, True])
async def test_empty_knowledge_only_cleans_old_imports_after_successful_noise_analysis(
    curated, analysis_failed
):
    host = curated
    old = await owned_document(host)
    manual = await host.kb.upload_document(
        "Manual.md", None, "md", pre_chunked_text=["Manual fixture"]
    )
    host.record["draft"]["knowledge"] = []
    host.record["_knowledge_total"] = 0
    host.record["_analysis_failures"] = (
        {"0": "INVALID_ANALYSIS"} if analysis_failed else {}
    )
    # The failed window held every source, so none of them was covered.
    host.record["_analysis_uncovered_sources"] = (
        [item["source_id"] for item in host.sources] if analysis_failed else []
    )
    output = await import_topics(host)
    assert output["status"] == "completed" and output["completed"] == 0
    assert (await host.kb.get_document(old.doc_id) is not None) == analysis_failed
    assert await host.kb.get_document(manual.doc_id) is not None


@pytest.mark.asyncio
async def test_cancel_after_topic_commit_keeps_old_imports_and_reconciles_on_retry(
    curated, monkeypatch
):
    host = curated
    old = await owned_document(host)
    upload = host.kb.upload_documents
    entered = asyncio.Event()

    async def lose_ack(documents, **kwargs):
        result = await upload(documents, **kwargs)
        entered.set()
        await asyncio.Event().wait()
        return result

    monkeypatch.setattr(host.kb, "upload_documents", lose_ack)
    work = asyncio.create_task(import_topics(host))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        work.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(work, 5)
        assert await host.kb.get_document(old.doc_id) is not None
        assert len(await host.kb.list_documents()) == 2
        embeddings = host.embedding.await_count
        monkeypatch.setattr(host.kb, "upload_documents", upload)
        output = await import_topics(host)
        assert output["status"] == "completed" and output["completed"] == 1
        assert len(await host.kb.list_documents()) == 1
        assert await host.kb.get_document(old.doc_id) is None
        assert host.embedding.await_count == embeddings
    finally:
        await asyncio.gather(work, return_exceptions=True)


@pytest.mark.asyncio
async def test_cleanup_retry_removes_orphan_vectors_after_metadata_was_deleted(
    curated, monkeypatch
):
    host = curated
    old = await owned_document(host)
    delete = host.kb.vec_db.delete_documents
    fail = True

    async def interrupted(*args, **kwargs):
        nonlocal fail
        if fail:
            fail = False
            raise OSError("Synthetic vector deletion failure after metadata commit")
        return await delete(*args, **kwargs)

    monkeypatch.setattr(host.kb.vec_db, "delete_documents", interrupted)
    output = await import_topics(host)
    assert output["status"] == "failed" and output["completed"] == 1
    assert await host.kb.get_document(old.doc_id) is None
    assert await host.kb.vec_db.count_documents({"kb_doc_id": old.doc_id}) == 1
    assert "messages:legacy" in host.owner["documents"]
    embeddings = host.embedding.await_count
    output = await import_topics(host)
    assert output["status"] == "completed" and output["completed"] == 1
    assert await host.kb.vec_db.count_documents({"kb_doc_id": old.doc_id}) == 0
    assert "messages:legacy" not in host.owner["documents"]
    assert host.embedding.await_count == embeddings
    documents = await host.kb.list_documents()
    assert host.kb.kb.doc_count == len(documents) == 1
    assert host.kb.kb.chunk_count == sum(doc.chunk_count for doc in documents)


@pytest.mark.asyncio
@pytest.mark.parametrize("draft", [None, {}])
async def test_missing_curated_contract_never_treats_frozen_raw_work_as_empty_noise(
    curated, draft
):
    host = curated
    old = await owned_document(host)
    host.record["draft"] = draft
    host.record["_application"] = {"persona_prompt": "Old frozen fixture"}
    with pytest.raises(module.ApiError) as caught:
        await import_topics(host)
    assert caught.value.data == {"code": "CURATION_REQUIRED"}
    assert await host.kb.get_document(old.doc_id) is not None
    assert "messages:legacy" in host.owner["documents"]


@pytest.mark.asyncio
async def test_cleanup_does_not_start_after_the_identity_wait_cancels_work(
    curated, monkeypatch
):
    host = curated
    old = await owned_document(host)
    delete = AsyncMock(wraps=host.kb.delete_document_if_unchanged)
    monkeypatch.setattr(host.kb, "delete_document_if_unchanged", delete)

    async def identity(record):
        if record["outputs"]["knowledge_base"]["completed"] == 1:
            record["status"] = "cancelled"

    host.service._identity = identity
    with pytest.raises(asyncio.CancelledError):
        await import_topics(host)
    delete.assert_not_awaited()
    assert await host.kb.get_document(old.doc_id) is not None
    assert len(await host.kb.list_documents()) == 2


@pytest.mark.asyncio
async def test_partial_source_coverage_retires_only_successfully_rebuilt_knowledge(
    curated,
):
    host = curated
    first, second = topic(0), topic(1)
    second["sections"][0]["source_ids"] = ["messages:another"]
    host.record["draft"]["knowledge"] = [first, second]
    host.record["_knowledge_total"] = 2
    host.record["_analysis_uncovered_sources"] = []
    await import_topics(host)
    initial = {doc.doc_name: doc.doc_id for doc in await host.kb.list_documents()}
    raw_first = await owned_document(host, "messages:source")
    raw_second = await owned_document(host, "messages:another")
    second["sections"][0]["text"] = "Updated second-topic procedure"
    host.record["draft"]["knowledge"] = [second]
    host.record["_knowledge_total"] = 1
    host.record["_analysis_failures"] = {"0": "INVALID_ANALYSIS"}
    host.record["_analysis_uncovered_sources"] = ["messages:source"]
    output = await import_topics(host)
    assert output["status"] == "completed" and output["completed"] == 1
    assert await host.kb.get_document(initial["Shipment pricing 0.md"]) is not None
    assert await host.kb.get_document(raw_first.doc_id) is not None
    assert await host.kb.get_document(raw_second.doc_id) is None
    assert await host.kb.get_document(initial["Shipment pricing 1.md"]) is None
    assert len(await host.kb.list_documents()) == 3
    assert any(
        entry.get("source_ids") == ["messages:another"]
        for entry in host.owner["documents"].values()
    )
    host.record["_analysis_failures"] = {}
    host.record["_analysis_uncovered_sources"] = []
    output = await import_topics(host)
    assert output["status"] == "completed"
    assert await host.kb.get_document(initial["Shipment pricing 0.md"]) is None
    assert await host.kb.get_document(raw_first.doc_id) is None
    assert len(await host.kb.list_documents()) == 1


@pytest.mark.asyncio
async def test_failed_topic_writing_keeps_a_previously_curated_topic(curated):
    host = curated
    await import_topics(host)
    previous = (await host.kb.list_documents())[0]
    host.record["draft"]["knowledge"] = []
    host.record["_knowledge_total"] = 0
    host.record["_analysis_uncovered_sources"] = []
    host.record["_merge_failures"] = {"topic:fixture": "INVALID_ANALYSIS"}
    output = await import_topics(host)
    assert output["status"] == "completed" and output["completed"] == 0
    assert await host.kb.get_document(previous.doc_id) is not None
    host.record["_merge_failures"] = {}
    await import_topics(host)
    assert await host.kb.get_document(previous.doc_id) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("complete", [True, False])
async def test_old_topic_citing_sources_outside_this_round_retires_after_full_collection(
    curated, complete
):
    host = curated
    old = await owned_document(host, "knowledge:old-topic")
    host.owner["documents"]["knowledge:old-topic"]["source_ids"] = [
        "messages:source",
        "messages:outside-window",
    ]
    finished_sources(host)
    host.record["_sources"]["documents"]["retry"] = not complete
    output = await import_topics(host)
    assert output["status"] == "completed"
    assert (await host.kb.get_document(old.doc_id) is None) is complete


def finished_sources(host):
    sources = ("messages", "documents", "meetings")
    host.record["_sources"] = {
        source: {"done": True, "retry": False, "failure_code": None}
        for source in sources
    }
    host.record["counts"] = {
        source: {"discovered": 1, "fetched": 1, "skipped": 0, "failed": 0}
        for source in sources
    }
    # Ordinary window skips do not make a collection incomplete.
    host.record["issues"] = [
        {"source": "documents", "code": "OUTSIDE_WINDOW", "count": 2},
        {"source": "documents", "code": "DOCUMENT_UNDATED", "count": 1},
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "defect",
    [
        "INCOMPLETE_PAGINATION",
        "SEARCH_INCOMPLETE",
        "INVALID_SOURCE",
        "failed_item",
        "missing_progress",
        "missing_done",
    ],
)
async def test_incomplete_collection_keeps_old_topics_citing_missing_sources(
    curated, defect
):
    host = curated
    old = await owned_document(host, "knowledge:old-topic")
    host.owner["documents"]["knowledge:old-topic"]["source_ids"] = [
        "messages:source",
        "messages:not-collected",
    ]
    finished_sources(host)
    if defect == "failed_item":
        host.record["counts"]["messages"]["failed"] = 1
    elif defect == "missing_progress":
        del host.record["_sources"]
    elif defect == "missing_done":
        del host.record["_sources"]["meetings"]["done"]
    else:
        # The collector still marks the source done after these problems.
        host.record["issues"].append({"source": "messages", "code": defect, "count": 1})
    output = await import_topics(host)
    assert output["status"] == "completed"
    assert await host.kb.get_document(old.doc_id) is not None


@pytest.mark.asyncio
async def test_only_topic_writing_failures_hold_back_retirement(curated):
    host = curated
    old = await owned_document(host, "knowledge:old-topic")
    host.owner["documents"]["knowledge:old-topic"]["source_ids"] = ["messages:source"]
    host.record["_merge_failures"] = {"persona": "PERSONA_TOO_LONG"}
    await import_topics(host)
    assert await host.kb.get_document(old.doc_id) is None
    kept = await owned_document(host, "knowledge:kept-topic")
    host.owner["documents"]["knowledge:kept-topic"]["source_ids"] = ["messages:source"]
    host.record["_merge_failures"] = {"topic:abc": "INVALID_ANALYSIS"}
    await import_topics(host)
    assert await host.kb.get_document(kept.doc_id) is not None
