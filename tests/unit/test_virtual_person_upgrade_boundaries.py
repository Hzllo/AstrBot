"""Loading distributed checkpoints preserves evidence and frozen approvals."""

import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot.dashboard.services import virtual_person_service as module


class PreferenceStore:
    def __init__(self, record):
        self.tasks = {record["id"]: copy.deepcopy(record)}
        self.writes = []

    async def get_preferences(self, *, scope, key):
        assert (scope, key) == ("virtual_person", "task")
        return [
            SimpleNamespace(scope_id=task_id, value=copy.deepcopy(record))
            for task_id, record in self.tasks.items()
        ]

    async def insert_preference_or_update(self, scope, scope_id, key, value):
        assert (scope, key) == ("virtual_person", "task")
        self.tasks[scope_id] = copy.deepcopy(value)
        self.writes.append(copy.deepcopy(value))


def frozen_task(*, current, status="failed"):
    receipt = {
        "arguments": {"session_id": "fixture-session", "messages": []},
        "task_id": "fixture-native-task",
        "archive_uri": "viking://user/owner/sessions/fixture-session/history/archive_001",
        "completed": False,
        "failed": False,
    }
    if current:
        receipt["fact_ids"] = ["fixture-fact"]
    draft = {
        "persona_prompt": "An approved synthetic persona.",
        "facts": [
            {
                "id": "fixture-fact",
                "text": "Prefers a concise synthetic summary.",
                "source_ids": ["messages:fixture"],
                "supported": True,
            }
        ],
        "revision": "fixture-revision",
    }
    if current:
        draft.update(knowledge=[], profile=[], style=[])
    outputs = {
        name: module._output() for name in ("persona", "knowledge_base", "memory")
    }
    for output in outputs.values():
        output.update(status="completed", completed=1)
    outputs["memory"].update(status="processing", completed=0)
    return {
        "id": "fixture-upgrade-task",
        "status": status,
        "stage": "applying",
        "provider_id": "fixture-provider",
        "use_collected": True,
        "issues": [],
        "draft": draft,
        "outputs": outputs,
        "_identity": ["fixture-tenant", "fixture-owner"],
        "_application": {
            "persona_prompt": draft["persona_prompt"],
            "fact_ids": ["fixture-fact"],
            "memory": [receipt],
        },
        "_materials": {"messages:fixture": "fixture-source.json"},
        "_sources": {kind: {"done": True, "retry": False} for kind in module.SOURCES},
        "_analysis_contract": module.ANALYSIS_CONTRACT if current else "distributed-v1",
        "_analysis": [],
        "_merges": [],
        "_analysis_total": 0,
        "_merge_total": 0,
        "_analysis_failures": {},
        "_merge_failures": {},
        "_knowledge_total": 0,
    }


def load_service(record, tmp_path, monkeypatch):
    monkeypatch.setattr(module, "get_astrbot_data_path", lambda: str(tmp_path))
    resources = {
        name: AsyncMock() for name in ("kb_manager", "persona_mgr", "memory_manager")
    }
    db = PreferenceStore(record)
    service = module.VirtualPersonService(SimpleNamespace(**resources), db)
    service._schedule = Mock()
    service._apply_outputs = AsyncMock()
    archive = service.root / record["id"] / "fixture-source.json"
    archive.parent.mkdir(parents=True)
    archived = b'{"source_id":"messages:fixture","text":"Synthetic archive only"}'
    archive.write_bytes(archived)
    return service, db, archive, archived, resources


def assert_no_resource_writes(service, resources):
    service._schedule.assert_not_called()
    service._apply_outputs.assert_not_called()
    for resource in resources.values():
        assert resource.mock_calls == []


@pytest.mark.asyncio
async def test_current_failed_processing_load_settles_and_retains_native_receipt(
    tmp_path, monkeypatch
):
    original = frozen_task(current=True)
    service, db, archive, archived, resources = load_service(
        original, tmp_path, monkeypatch
    )
    await service.initialize()
    loaded = service._tasks[original["id"]]
    assert loaded["status"] == "failed"
    assert loaded["outputs"]["memory"]["status"] == "paused"
    assert loaded["outputs"]["memory"]["error"] == "OUTPUT_INTERRUPTED"
    assert loaded["_application"] == original["_application"]
    assert loaded["_materials"] == original["_materials"]
    assert loaded["draft"] == original["draft"]
    public = await service.task(original["id"])
    assert public["can_retry"]
    assert public["review"]["memory_fact_ids"] == original["_application"]["fact_ids"]
    assert db.tasks[original["id"]] == loaded
    assert archive.read_bytes() == archived
    assert_no_resource_writes(service, resources)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status", ["applying", "failed", "partial", "paused", "ready", "cancelled"]
)
async def test_old_unfinished_frozen_load_requires_curation_without_running_outputs(
    tmp_path, monkeypatch, status
):
    original = frozen_task(current=False, status=status)
    service, db, archive, archived, resources = load_service(
        original, tmp_path, monkeypatch
    )
    await service.initialize()
    loaded = service._tasks[original["id"]]
    assert (loaded["status"], loaded["stage"]) == ("failed", "CURATION_REQUIRED")
    assert loaded["_application"] == original["_application"]
    assert loaded["draft"] == original["draft"]
    assert loaded["_materials"] == original["_materials"]
    assert all(
        output["status"] != "processing" for output in loaded["outputs"].values()
    )
    public = await service.task(original["id"])
    assert not any(
        public[key] for key in ("can_retry", "can_use_collected", "can_apply")
    )
    assert db.tasks[original["id"]] == loaded
    assert archive.read_bytes() == archived
    assert_no_resource_writes(service, resources)


@pytest.mark.asyncio
async def test_old_completed_load_preserves_resources_and_frozen_selection(
    tmp_path, monkeypatch
):
    original = frozen_task(current=False, status="completed")
    original["stage"] = "finished"
    original["outputs"]["memory"].update(status="completed", completed=1)
    original["_application"]["memory"][0]["completed"] = True
    service, db, archive, archived, resources = load_service(
        original, tmp_path, monkeypatch
    )
    await service.initialize()
    public = await service.task(original["id"])
    assert service._tasks[original["id"]] == original
    assert db.tasks[original["id"]] == original and db.writes == []
    assert public["status"] == "completed"
    assert public["review"]["memory_fact_ids"] == original["_application"]["fact_ids"]
    assert (
        public["review"]["persona_prompt"] == original["_application"]["persona_prompt"]
    )
    assert not public["can_retry"] and not public["can_apply"]
    assert archive.read_bytes() == archived
    assert_no_resource_writes(service, resources)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["collecting", "analyzing", "paused", "ready"])
async def test_windowless_unapplied_load_is_superseded_without_resuming(
    tmp_path, monkeypatch, status
):
    original = frozen_task(current=False, status=status)
    del original["_application"]
    original.update(draft=None, use_collected=False)
    service, db, archive, archived, resources = load_service(
        original, tmp_path, monkeypatch
    )
    lines = []
    monkeypatch.setattr(
        module.logger, "info", lambda message, *args: lines.append(message % args)
    )
    await service.initialize()
    loaded = service._tasks[original["id"]]
    assert (loaded["status"], loaded["stage"]) == ("failed", "TASK_SUPERSEDED")
    # The dry-run checklist reads the upgrade outcome as status codes only.
    assert lines == [
        f"VP_DRY_RUN_STATS task_id={original['id']} "
        'upgrade={"status":"failed","stage":"TASK_SUPERSEDED"}'
    ]
    public = await service.task(original["id"])
    assert not any(
        public[key] for key in ("can_retry", "can_use_collected", "can_apply")
    )
    assert await service._materials(loaded) == []
    assert archive.read_bytes() == archived
    assert_no_resource_writes(service, resources)
