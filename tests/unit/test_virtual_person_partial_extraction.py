"""Slow models: per-request timeouts, stopping extraction early and resuming it."""

import asyncio
import copy
import json

import pytest

from astrbot.core.provider.entities import LLMResponse
from astrbot.core.provider.sources import request_retry
from astrbot.dashboard.schemas import VirtualPersonUseCollectedRequest
from astrbot.dashboard.services import virtual_person_analysis as analysis_module
from astrbot.dashboard.services import virtual_person_service as module
from astrbot.dashboard.services.virtual_person_service import VirtualPersonService
from tests.unit.test_virtual_person_service import bounded_analysis_response
from tests.unit.test_virtual_person_service import enable_memory
from tests.unit.test_virtual_person_service import fresh_lines
from tests.unit.test_virtual_person_service import host as host
from tests.unit.test_virtual_person_service import is_extraction
from tests.unit.test_virtual_person_service import material
from tests.unit.test_virtual_person_service import page
from tests.unit.test_virtual_person_service import settled


def three_batches(host, monkeypatch):
    """Five fictional owner messages that plan into three extraction batches."""
    monkeypatch.setattr(analysis_module, "ANALYSIS_CHARS", 18000)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    host.employee.pages["messages"] = [
        page(
            [
                material(f"messages:batch-{index}", str(index) * 6000)
                for index in range(5)
            ]
        )
    ]
    host.employee.pages["documents"] = [page()]


def batch_of(kwargs):
    # Fixture texts repeat their index digit, identifying the first fresh source.
    return "messages:batch-" + fresh_lines(kwargs)[0]["text"][0]


async def approved_during_collection(host, apply_to_employee=True):
    """Reach the owner's state: use_collected approved before extraction began."""
    gate = asyncio.Event()
    read = host.employee.collect_initialization_page
    items = host.employee.pages["messages"][0]["items"]
    host.employee.pages["messages"] = [page(items, cursor={"page": 1}), page()]

    async def collect(source, cursor=None, **kwargs):
        if cursor:
            await gate.wait()
        return await read(source, cursor, **kwargs)

    host.employee.collect_initialization_page = collect
    task = await host.service.start("fixture")
    record = host.service._tasks[task["id"]]
    await wait_for(lambda: len(record["_materials"]) == len(items))
    await host.service.use_collected(task["id"], "fixture", apply_to_employee)
    gate.set()
    return task


async def wait_for(condition, seconds=5):
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_each_model_request_has_its_own_timeout(host, monkeypatch):
    monkeypatch.setattr(module, "MODEL_REQUEST_TIMEOUT", 0.3)
    timeouts = []

    async def slow(**kwargs):
        timeouts.append(kwargs["timeout"])
        await asyncio.sleep(0.2)
        if is_extraction(kwargs) and len(timeouts) == 1:
            return LLMResponse(role="assistant", completion_text="invalid-json")
        return bounded_analysis_response(kwargs)

    host.model.text_chat = slow
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    # The rejected answer and its correction together exceed one request's bound.
    assert ready["status"] == "ready", ready
    assert not host.service._tasks[task["id"]]["_analysis_failures"]
    assert set(timeouts) == {0.3}


@pytest.mark.asyncio
async def test_a_configured_longer_provider_timeout_is_kept(host):
    host.model.timeout = 900
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    assert {call["timeout"] for call in host.model.calls} == {900}


@pytest.mark.asyncio
async def test_invalid_references_drop_items_without_a_correction(host, caplog):
    original = host.model.text_chat

    async def unknown_reference(**kwargs):
        response = await original(**kwargs)
        if is_extraction(kwargs):
            value = json.loads(response.completion_text)
            value["memories"][0]["refs"] = [999]
            response.completion_text = json.dumps(value)
        return response

    host.model.text_chat = unknown_reference
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    assert ready["status"] == "ready", ready
    calls = [call for call in host.model.calls if is_extraction(call)]
    assert len(calls) == 1
    [note] = host.service._tasks[task["id"]]["_analysis"]
    assert note["_dropped"] == 1
    assert len(note["memories"]) == 1 and note["knowledge"]
    assert "Virtual-person extraction rejected" not in caplog.text
    assert "phase=extraction attempt=1 dropped=1" in caplog.text


@pytest.mark.asyncio
async def test_a_batch_whose_every_item_is_dropped_fails_after_one_correction(
    host, monkeypatch
):
    three_batches(host, monkeypatch)
    original = host.model.text_chat
    broken = "messages:batch-0"

    async def string_refs(**kwargs):
        response = await original(**kwargs)
        if is_extraction(kwargs) and batch_of(kwargs) == broken:
            value = json.loads(response.completion_text)
            for kind in ("knowledge", "profile", "memories", "relations"):
                for item in value[kind]:
                    item["refs"] = [f"#{number}" for number in item["refs"]]
            response.completion_text = json.dumps(value)
        return response

    host.model.text_chat = string_refs
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    record = host.service._tasks[task["id"]]
    calls = [
        call
        for call in host.model.calls
        if is_extraction(call) and batch_of(call) == broken
    ]
    assert len(calls) == 2
    assert "invalid_evidence" in calls[1]["system_prompt"]
    [failed] = record["_analysis_failures"]
    assert record["_analysis_failures"][failed] == "INVALID_ANALYSIS"
    assert record["_analysis"][int(failed)] is None
    assert broken in record["_analysis_uncovered_sources"]
    assert ready["status"] == "ready", ready
    # Only the two valid batches are reusable by a later task.
    cached = [n for n in host.service._cache(record).values() if "knowledge" in n]
    assert len(cached) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("apply_to_employee", [True, False])
async def test_stopping_extraction_saves_completed_batches_then_retry_finishes(
    host, monkeypatch, apply_to_employee
):
    three_batches(host, monkeypatch)
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []
    hold = True

    async def summarize(**kwargs):
        if is_extraction(kwargs):
            calls.append(batch_of(kwargs))
            if hold and calls[-1] == "messages:batch-0":
                entered.set()
                await release.wait()
        return bounded_analysis_response(kwargs)

    host.model.text_chat = summarize
    task = await approved_during_collection(host, apply_to_employee)
    record = host.service._tasks[task["id"]]
    await asyncio.wait_for(entered.wait(), 5)
    await wait_for(
        lambda: len(record["_analysis"]) == 3 and all(record["_analysis"][1:])
    )
    current = await host.service.task(task["id"])
    assert current["use_collected"] and current["can_use_collected"]
    assert current["apply_to_employee"] is apply_to_employee
    completed = copy.deepcopy(record["_analysis"][1:])
    collection_calls = copy.deepcopy(host.employee.calls)

    request = VirtualPersonUseCollectedRequest(provider_id="fixture")
    stopped = await host.service.use_collected(task["id"], **request.model_dump())
    assert stopped["apply_to_employee"] is apply_to_employee
    assert not stopped["can_use_collected"]
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["status"] == "partial", result
    assert record["_analysis_failures"] == {"0": "ANALYSIS_STOPPED"}
    assert record["_analysis"][1:] == completed
    assert {"source": "task", "code": "ANALYSIS_STOPPED", "count": 1} in result[
        "issues"
    ]
    assert result["draft"]["knowledge"]
    assert result["review"]["apply_to_employee"] is apply_to_employee
    assert result["outputs"]["knowledge_base"]["status"] == "completed"
    assert result["progress"]["analysis"] == {"completed": 2, "total": 3, "failed": 1}
    assert calls.count("messages:batch-0") == 1
    assert result["can_retry"] and "_analysis_stop" not in record

    hold = False
    before = list(calls)
    await host.service.retry(task["id"])
    finished = await settled(
        host.service, task["id"], ("completed", "partial", "failed")
    )
    assert finished["outputs"]["knowledge_base"]["status"] == "completed", finished
    assert finished["progress"]["analysis"] == {"completed": 3, "total": 3, "failed": 0}
    assert not any(issue["code"] == "ANALYSIS_STOPPED" for issue in finished["issues"])
    assert calls[len(before) :] == ["messages:batch-0"]
    assert record["_analysis"][1:] == completed
    assert host.employee.calls == collection_calls
    assert finished["review"]["apply_to_employee"] is apply_to_employee


async def restart(host) -> VirtualPersonService:
    """Install a new package: a fresh service loads the stored task."""
    await host.service.close()
    service = VirtualPersonService(host.core, host.db)
    await service.initialize()
    return service


@pytest.mark.asyncio
async def test_an_interrupted_approved_extraction_resumes_from_its_checkpoint(
    host, monkeypatch
):
    three_batches(host, monkeypatch)
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []
    hold = True

    async def summarize(**kwargs):
        if is_extraction(kwargs):
            calls.append(batch_of(kwargs))
            if hold and calls[-1] == "messages:batch-0":
                entered.set()
                await release.wait()
            if calls[-1] == "messages:batch-4" and hold:
                raise TimeoutError
        return bounded_analysis_response(kwargs)

    host.model.text_chat = summarize
    task = await approved_during_collection(host)
    record = host.service._tasks[task["id"]]
    await asyncio.wait_for(entered.wait(), 5)
    await wait_for(
        lambda: (
            record["_analysis"][1:2] != [None] and "2" in record["_analysis_failures"]
        )
    )
    completed = copy.deepcopy(record["_analysis"][1])
    collection_calls = copy.deepcopy(host.employee.calls)
    await host.service.close()
    stored = await host.db.get_preference("virtual_person", task["id"], "task")
    value = copy.deepcopy(stored.value)
    # A killed process leaves the task analyzing rather than paused.
    value.update(status="analyzing", stage="analyzing")
    await host.db.insert_preference_or_update(
        "virtual_person", task["id"], "task", value
    )
    hold = False
    release.set()
    before = list(calls)
    resumed = VirtualPersonService(host.core, host.db)
    try:
        await resumed.initialize()
        result = await settled(resumed, task["id"], ("completed", "partial", "failed"))
        restored = resumed._tasks[task["id"]]
        assert restored["_analysis_contract"] == module.ANALYSIS_CONTRACT
        assert result["stage"] != "TASK_SUPERSEDED", result
        assert result["outputs"]["knowledge_base"]["status"] == "completed", result
        assert sorted(calls[len(before) :]) == ["messages:batch-0", "messages:batch-4"]
        assert restored["_analysis"][1] == completed
        assert host.employee.calls == collection_calls
        assert result["review"]["apply_to_employee"]
    finally:
        release.set()
        await resumed.close()


@pytest.mark.asyncio
async def test_an_applied_round_retries_only_failed_batches_after_an_upgrade(
    host, monkeypatch
):
    three_batches(host, monkeypatch)
    enable_memory(host).finish.set()
    calls = []
    fail = True

    async def summarize(**kwargs):
        if is_extraction(kwargs):
            calls.append(batch_of(kwargs))
            if fail and calls[-1] == "messages:batch-0":
                raise TimeoutError
        return bounded_analysis_response(kwargs)

    host.model.text_chat = summarize
    task = await approved_during_collection(host)
    applied = await settled(
        host.service, task["id"], ("completed", "partial", "failed")
    )
    assert applied["status"] == "partial", applied
    assert applied["review"]["apply_to_employee"]
    record = host.service._tasks[task["id"]]
    assert record["_analysis_failures"] == {"0": "ANALYSIS_BATCH_FAILED"}
    completed = copy.deepcopy(record["_analysis"][1:])
    collection_calls = copy.deepcopy(host.employee.calls)
    resumed = await restart(host)
    try:
        current = await resumed.task(task["id"])
        assert current["can_retry"] and current["stage"] != "TASK_SUPERSEDED"
        fail = False
        before = list(calls)
        await resumed.retry(task["id"])
        result = await settled(resumed, task["id"], ("completed", "partial", "failed"))
        restored = resumed._tasks[task["id"]]
        assert calls[len(before) :] == ["messages:batch-0"]
        assert restored["_analysis"][1:] == completed
        assert result["progress"]["analysis"] == {
            "completed": 3,
            "total": 3,
            "failed": 0,
        }
        # Fictional batches carry no short owner samples, so no persona is written.
        assert result["outputs"]["persona"]["error"] == "NO_PERSONA_EVIDENCE"
        assert result["outputs"]["knowledge_base"]["status"] == "completed", result
        assert result["outputs"]["memory"]["status"] == "completed"
        assert not any(
            issue["code"] == "ANALYSIS_BATCH_FAILED" for issue in result["issues"]
        )
        assert result["review"]["apply_to_employee"]
        assert host.employee.calls == collection_calls
    finally:
        await resumed.close()
