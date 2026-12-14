"""Loading stored tasks: current ones settle, earlier data is discarded."""

import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot.dashboard.services import virtual_person_service as module
from astrbot.dashboard.services.virtual_person_analysis import digest

VERSION = ("virtual_person", module.DATA_VERSION_SCOPE, "data_version")


class PreferenceStore:
    def __init__(self, record=None, *, current=True):
        self.rows = {}
        self.writes = []
        if record is not None:
            self.rows[("virtual_person", record["id"], "task")] = copy.deepcopy(record)
        if current:
            self.rows[VERSION] = {"version": module.DATA_VERSION}

    @property
    def tasks(self):
        return {
            scope_id: value
            for (scope, scope_id, key), value in self.rows.items()
            if key == "task"
        }

    async def get_preference(self, scope, scope_id, key):
        value = self.rows.get((scope, scope_id, key))
        return None if value is None else SimpleNamespace(value=copy.deepcopy(value))

    async def get_preferences(self, *, scope, key):
        return [
            SimpleNamespace(scope_id=row_scope_id, value=copy.deepcopy(value))
            for (row_scope, row_scope_id, row_key), value in self.rows.items()
            if (row_scope, row_key) == (scope, key)
        ]

    async def insert_preference_or_update(self, scope, scope_id, key, value):
        self.rows[(scope, scope_id, key)] = copy.deepcopy(value)
        if key == "task":
            self.writes.append(copy.deepcopy(value))

    async def remove_preference(self, scope, scope_id, key):
        self.rows.pop((scope, scope_id, key), None)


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
        "_merges": {},
        "_analysis_total": 0,
        "_merge_total": 0,
        "_analysis_failures": {},
        "_merge_failures": {},
        "_knowledge_total": 0,
    }


def load_service(record, tmp_path, monkeypatch, *, current=True):
    monkeypatch.setattr(module, "get_astrbot_data_path", lambda: str(tmp_path))
    resources = {
        name: AsyncMock() for name in ("kb_manager", "persona_mgr", "memory_manager")
    }
    model = SimpleNamespace(
        provider_config={"id": "fixture-provider", "enable": True},
        get_model=lambda: "fixture-model",
    )
    db = PreferenceStore(record, current=current)
    service = module.VirtualPersonService(
        SimpleNamespace(
            **resources, provider_manager=SimpleNamespace(provider_insts=[model])
        ),
        db,
    )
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
async def test_first_load_discards_earlier_data_once_and_keeps_owned_resources(
    tmp_path, monkeypatch
):
    original = frozen_task(current=True, status="partial")
    service, db, archive, _, resources = load_service(
        original, tmp_path, monkeypatch, current=False
    )
    identity = digest(original["_identity"])
    owner = {
        "application_task_id": original["id"],
        "persona_id": "fixture-persona",
        "kb_id": "fixture-kb",
        "documents": {"topic": {"source_ids": ["messages:fixture"]}},
        "memory_facts": ["fixture-fact"],
    }
    db.rows[("virtual_person", identity, "owner")] = copy.deepcopy(owner)
    memory = tmp_path / "memory"
    (memory / "workspace").mkdir(parents=True)
    (memory / "identity.json").write_text("{}")
    employee = tmp_path / "plugin_data" / "haulbot_feishu_employee" / "account"
    (employee / "initialization").mkdir(parents=True)
    (employee / "initialization" / "minutes.txt").write_text("synthetic")
    (employee / "session.json").write_text("{}")
    lines = []
    monkeypatch.setattr(
        module.logger, "info", lambda message, *args: lines.append(message % args)
    )

    await service.initialize()

    assert service._tasks == {} and db.tasks == {}
    assert not archive.exists() and not service.root.exists()
    assert not memory.exists()
    assert not (employee / "initialization").exists()
    assert (employee / "session.json").exists()
    assert db.rows[("virtual_person", identity, "owner")] == {
        **owner,
        "application_task_id": None,
        "memory_facts": [],
    }
    assert db.rows[VERSION] == {"version": module.DATA_VERSION}
    # Only removed directories are logged, never their contents.
    removed = json.loads(lines[-1].split("removed=", 1)[1])
    assert sorted(removed) == sorted(
        [str(service.root), str(memory), str(employee / "initialization")]
    )
    assert_no_resource_writes(service, resources)

    # Later starts keep tasks created after the cleanup.
    later = frozen_task(current=True)
    db.rows[("virtual_person", later["id"], "task")] = later
    archive.parent.mkdir(parents=True)
    archive.write_text("kept")
    restarted = module.VirtualPersonService(service.core, db)
    await restarted.initialize()
    assert list(restarted._tasks) == [later["id"]]
    assert archive.read_text() == "kept"


@pytest.mark.asyncio
@pytest.mark.parametrize("applied", [True, False])
async def test_changed_recipe_deletes_the_task_and_its_archive(
    tmp_path, monkeypatch, applied
):
    original = frozen_task(current=False, status="partial")
    if not applied:
        del original["_application"]
        original.update(draft=None, use_collected=False)
    service, db, archive, _, resources = load_service(original, tmp_path, monkeypatch)
    identity = digest(original["_identity"])
    db.rows[("virtual_person", identity, "owner")] = {
        "application_task_id": original["id"],
        "memory_facts": ["fixture-fact"],
    }

    await service.initialize()

    assert service._tasks == {} and db.tasks == {}
    assert not archive.parent.exists()
    assert db.rows[("virtual_person", identity, "owner")] == {
        "application_task_id": None,
        "memory_facts": ["fixture-fact"],
    }
    with pytest.raises(module.ApiError):
        await service.task(original["id"])
    assert_no_resource_writes(service, resources)
