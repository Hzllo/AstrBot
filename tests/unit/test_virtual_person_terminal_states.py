"""Terminal tasks settle outputs and retain curated-work recovery evidence."""

import asyncio
import copy
import json
from collections import Counter

import pytest
from test_virtual_person_service import (
    bounded_analysis_response,
    enable_memory,
    fresh_lines,
    is_extraction,
    material,
    page,
    settled,
)
from test_virtual_person_service import (
    host as host,
)

from astrbot.core.knowledge_base import kb_mgr
from astrbot.core.provider.entities import LLMResponse
from astrbot.core.provider.sources import request_retry
from astrbot.dashboard.services import virtual_person_analysis as analysis_module
from astrbot.dashboard.services import virtual_person_service as module
from astrbot.dashboard.services.virtual_person_service import VirtualPersonService


def source_checkpoint(service, task_id):
    record = service._tasks[task_id]
    return {
        key: copy.deepcopy(record[key]) for key in ("_materials", "_sources", "counts")
    }, {
        name: (service.root / task_id / name).read_bytes()
        for name in record["_materials"].values()
    }


def configure_sources(host, monkeypatch):
    monkeypatch.setattr(analysis_module, "ANALYSIS_CHARS", 18000)
    monkeypatch.setattr(module, "KNOWLEDGE_BATCH_DOCUMENTS", 1)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    host.employee.pages["messages"] = [
        page(
            [
                material(f"messages:terminal-{index}", str(index) * 6000)
                for index in range(6)
            ]
            # A short owner reply gives the persona a speaking sample.
            + [material("messages:terminal-short", "Short owner reply.")]
        )
    ]
    host.employee.pages["documents"] = [page()]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["validation", "transport"])
@pytest.mark.parametrize("all_failed", [False, True])
async def test_analysis_failures_finish_before_curated_outputs_and_retry_only_failed_slots(
    host, monkeypatch, failure, all_failed
):
    configure_sources(host, monkeypatch)
    remote = enable_memory(host)
    remote.finish.set()
    entered, release = asyncio.Event(), asyncio.Event()
    approved = False
    fail = True
    calls = Counter()
    uploads = []
    upload = kb_mgr.KBHelper.upload_documents

    async def summarize(**kwargs):
        if not approved:
            entered.set()
            await release.wait()
        if is_extraction(kwargs):
            key = module._analysis_key(
                host.model, kwargs["prompt"], analysis_module.EXTRACTION_PROMPT
            )
            calls[key] += 1
            first = fresh_lines(kwargs)[0]["text"]
            if fail and (all_failed or first.startswith("0")):
                if failure == "validation":
                    return LLMResponse(role="assistant", completion_text="invalid-json")
                raise ConnectionError("Synthetic analysis transport failure")
        return bounded_analysis_response(kwargs)

    async def upload_documents(kb, documents, **kwargs):
        record = host.service._tasks[task["id"]]
        assert record["draft"]["knowledge"]
        assert record["status"] == "applying"
        uploads.extend(copy.deepcopy(documents))
        return await upload(kb, documents, **kwargs)

    host.model.text_chat = summarize
    monkeypatch.setattr(kb_mgr.KBHelper, "upload_documents", upload_documents)
    task = await host.service.start("fixture")
    try:
        await asyncio.wait_for(entered.wait(), 5)
        checkpoint = source_checkpoint(host.service, task["id"])
        collection_calls = copy.deepcopy(host.employee.calls)
        initial = await host.service.task(task["id"])
        assert initial["draft"] is None and uploads == []
        assert all(
            output["status"] == "pending" for output in initial["outputs"].values()
        )
        approved = True
        await host.service.use_collected(task["id"], "fixture")
        terminal = await settled(host.service, task["id"], ("partial", "failed"))
        record = host.service._tasks[task["id"]]
        progress = terminal["progress"]["analysis"]
        assert progress["failed"] > 0
        assert progress["completed"] + progress["failed"] == progress["total"]
        assert all(
            output["status"] != "processing" for output in terminal["outputs"].values()
        )
        if all_failed:
            assert terminal["status"] == "failed"
            assert terminal["stage"] == "NO_VALID_ANALYSIS"
            assert terminal["draft"] is None and uploads == []
        else:
            assert terminal["status"] == "partial"
            assert terminal["draft"]["knowledge"] and uploads
            assert all(
                output["status"] == "completed"
                for output in terminal["outputs"].values()
            )
        assert source_checkpoint(host.service, task["id"]) == checkpoint
        completed = [copy.deepcopy(note) for note in record["_analysis"] if note]
        previous_calls = calls.copy()
        fail = False
        await host.service.retry(task["id"])
        result = await settled(
            host.service, task["id"], ("completed", "partial", "failed")
        )
        assert all(
            output["status"] == "completed" for output in result["outputs"].values()
        ), result
        assert result["progress"]["analysis"]["failed"] == 0
        assert host.employee.calls == collection_calls
        assert source_checkpoint(host.service, task["id"]) == checkpoint
        for note in completed:
            assert calls[note["_input_hash"]] == previous_calls[note["_input_hash"]]
            assert note in record["_analysis"]
    finally:
        release.set()


@pytest.mark.asyncio
@pytest.mark.parametrize("interruption", ["cancel", "identity"])
async def test_curated_output_interruption_settles_active_outputs_and_reuses_receipts(
    host, monkeypatch, interruption
):
    configure_sources(host, monkeypatch)
    remote = enable_memory(host)
    kb_pending, kb_release = asyncio.Event(), asyncio.Event()
    uploads = Counter()
    upload = kb_mgr.KBHelper.upload_documents

    async def summarize(**kwargs):
        response = bounded_analysis_response(kwargs)
        if is_extraction(kwargs):
            value = json.loads(response.completion_text)
            value["knowledge"][0]["topic"] = fresh_lines(kwargs)[0]["text"][:20]
            response.completion_text = json.dumps(value)
        return response

    async def upload_documents(kb, documents, **kwargs):
        for document in documents:
            uploads[document["doc_id"]] += 1
        if sum(uploads.values()) == 2:
            kb_pending.set()
            await kb_release.wait()
        return await upload(kb, documents, **kwargs)

    host.model.text_chat = summarize
    monkeypatch.setattr(kb_mgr.KBHelper, "upload_documents", upload_documents)
    task = await host.service.start("fixture")
    try:
        ready = await settled(host.service, task["id"], ("ready", "failed"))
        assert ready["status"] == "ready"
        assert len(ready["draft"]["knowledge"]) > 1
        checkpoint = source_checkpoint(host.service, task["id"])
        collection_calls = copy.deepcopy(host.employee.calls)
        analysis = copy.deepcopy(host.service._tasks[task["id"]]["_analysis"])
        await host.service.apply(task["id"])
        await asyncio.wait_for(kb_pending.wait(), 5)
        await asyncio.wait_for(remote.polling.wait(), 5)
        record = host.service._tasks[task["id"]]
        identity = module.digest(record["_identity"])
        owner = (
            await host.db.get_preference("virtual_person", identity, "owner")
        ).value
        first_key, first_receipt = next(
            (key, copy.deepcopy(entry))
            for key, entry in owner["documents"].items()
            if entry["completed"]
        )
        assert record["outputs"]["knowledge_base"]["completed"] == 1
        if interruption == "cancel":
            terminal = await host.service.cancel(task["id"])
            assert terminal["status"] == "cancelled"
        else:
            host.employee.identity["open_id"] = "different-employee"
            kb_release.set()
            terminal = await settled(host.service, task["id"], ("paused", "failed"))
            assert terminal["stage"] == "ACCOUNT_CHANGED"
        worker = host.service._workers.get(task["id"])
        if worker is not None:
            await asyncio.gather(worker, return_exceptions=True)
        terminal = await host.service.task(task["id"])
        assert all(
            output["status"] != "processing" for output in terminal["outputs"].values()
        ), terminal
        assert terminal["outputs"]["knowledge_base"]["status"] == "paused"
        assert terminal["outputs"]["knowledge_base"]["completed"] == 1
        saved_owner = (
            await host.db.get_preference("virtual_person", identity, "owner")
        ).value
        assert saved_owner["documents"][first_key] == first_receipt
        assert source_checkpoint(host.service, task["id"]) == checkpoint
        assert record["_analysis"] == analysis
        host.employee.identity["open_id"] = "employee"
        kb_release.set()
        remote.finish.set()
        await host.service.retry(task["id"])
        result = await settled(
            host.service, task["id"], ("completed", "partial", "failed")
        )
        assert all(
            output["status"] == "completed" for output in result["outputs"].values()
        ), result
        assert uploads[first_receipt["doc_id"]] == 1
        assert result["outputs"]["knowledge_base"]["completed"] == len(
            ready["draft"]["knowledge"]
        )
        assert source_checkpoint(host.service, task["id"]) == checkpoint
        assert record["_analysis"] == analysis
        assert host.employee.calls == collection_calls
    finally:
        kb_release.set()
        remote.finish.set()


@pytest.mark.asyncio
@pytest.mark.parametrize("old_contract", [False, True])
async def test_restoring_failed_processing_task_settles_or_requires_curation_without_losing_sources(
    host, old_contract
):
    task = await host.service.start("fixture")
    await settled(host.service, task["id"], ("ready", "failed"))
    await host.service.close()
    record = copy.deepcopy(host.service._tasks[task["id"]])
    record.update(status="failed", stage="INVALID_ANALYSIS", _knowledge_total=2000)
    record["_analysis_total"] = 331
    record["_analysis_failures"] = {"54": "INVALID_ANALYSIS"}
    record["outputs"]["knowledge_base"].update(
        status="processing", id="retained-kb", completed=1088
    )
    if old_contract:
        record["_analysis_contract"] = "obsolete-contract"
    identity = module.digest(record["_identity"])
    owner = {
        "kb_id": "retained-kb",
        "documents": {"legacy": {"doc_id": "retained-doc", "completed": True}},
    }
    await host.db.insert_preference_or_update(
        "virtual_person", identity, "owner", owner
    )
    await host.db.insert_preference_or_update(
        "virtual_person", task["id"], "task", record
    )
    checkpoint = source_checkpoint(host.service, task["id"])
    restored = VirtualPersonService(host.core, host.db)
    try:
        await restored.initialize()
        result = await restored.task(task["id"])
        assert result["status"] == "failed"
        assert all(
            output["status"] != "processing" for output in result["outputs"].values()
        )
        assert task["id"] not in restored._workers
        assert source_checkpoint(restored, task["id"]) == checkpoint
        assert (
            await host.db.get_preference("virtual_person", identity, "owner")
        ).value == owner
        if old_contract:
            assert result["stage"] == "CURATION_REQUIRED"
            assert result["draft"] is None
            assert result["progress"]["analysis"] == {
                "completed": 0,
                "failed": 0,
                "total": None,
            }
            assert result["progress"]["knowledge_base"] == {
                "completed": 0,
                "failed": 0,
                "total": None,
            }
        else:
            assert result["outputs"]["knowledge_base"]["status"] == "paused"
            assert result["outputs"]["knowledge_base"]["error"] == "OUTPUT_INTERRUPTED"
            assert result["progress"]["knowledge_base"] == {
                "completed": 1088,
                "failed": 0,
                "total": 2000,
            }
            assert result["progress"]["analysis"]["failed"] == 1
    finally:
        await restored.close()
