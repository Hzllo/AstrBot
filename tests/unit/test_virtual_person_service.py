"""Virtual-person initialization through its public management boundary."""

import asyncio
import copy
import json
import threading
from types import SimpleNamespace

import pytest
import pytest_asyncio
from mcp.types import CallToolResult, TextContent

from astrbot.core.astrbot_config_mgr import AstrBotConfigManager
from astrbot.core.config import AstrBotConfig
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.knowledge_base import kb_mgr
from astrbot.core.memory.manager import MemoryManager
from astrbot.core.persona_mgr import PersonaManager
from astrbot.core.platform.register import platform_cls_map
from astrbot.core.provider.entities import LLMResponse
from astrbot.core.umop_config_router import UmopConfigRouter
from astrbot.core.utils.shared_preferences import SharedPreferences
from astrbot.dashboard.responses import ApiError
from astrbot.dashboard.services import virtual_person_service as module
from astrbot.dashboard.services.virtual_person_service import VirtualPersonService


def material(source_id, text, *, sender="employee", automation=False, kind="messages"):
    return {
        "source_id": source_id,
        "kind": kind,
        "title": source_id,
        "text": text,
        "url": "https://example.com/source",
        "created_at": "2025-01-02T03:04:05+00:00",
        "modified_at": None,
        "sender_id": sender,
        "owner_authored": True,
        "automation": automation,
    }


def page(items=(), *, cursor=None, issues=(), skipped=0, failed=0):
    return {
        "items": list(items),
        "next_cursor": cursor,
        "issues": list(issues),
        "discovered": len(items) + skipped + failed,
        "skipped": skipped,
        "failed": failed,
    }


class EmployeeFixture:
    def __init__(self):
        self.identity = {
            "authorized": True,
            "tenant_key": "fixture-tenant",
            "open_id": "employee",
            "name": "Fixture Employee",
        }
        self.pages = {
            "messages": [
                page(cursor={"page": 1}),
                page(
                    [
                        material(
                            "messages:own",
                            "I prefer concise replies. token=fixture-secret",
                        ),
                        material(
                            "messages:peer", "I prefer elaborate replies", sender="peer"
                        ),
                        material(
                            "messages:auto", "An automated sample", automation=True
                        ),
                    ]
                ),
            ],
            "documents": [page(issues=[{"code": "MISSING_SCOPE"}], skipped=1)],
            "meetings": [page()],
        }
        self.calls = []
        self.end_times = []
        self.block = None

    async def initialization_identity(self):
        return copy.deepcopy(self.identity)

    async def collect_initialization_page(self, source, cursor=None, *, end_time):
        self.end_times.append(end_time)
        self.calls.append((source, copy.deepcopy(cursor)))
        if self.block is not None:
            await self.block.wait()
        return copy.deepcopy(self.pages[source][(cursor or {}).get("page", 0)])


class ModelFixture:
    def __init__(self):
        self.provider_config = {
            "id": "fixture",
            "name": "Fixture provider",
            "enable": True,
        }
        self.calls = []
        self.block = None
        self.started = asyncio.Event()

    def get_model(self):
        return "fixture-model"

    async def text_chat(self, **kwargs):
        self.calls.append(kwargs)
        self.started.set()
        if self.block is not None:
            await self.block.wait()
        return LLMResponse(
            role="assistant",
            completion_text=json.dumps(
                {
                    "persona_prompt": "Use concise, direct replies.",
                    "responsibilities": ["Fixture work"],
                    "capabilities": [],
                    "work_topics": ["Fixture topic"],
                    "facts": [
                        {
                            "text": "Prefers concise replies",
                            "source_ids": ["messages:own"],
                            "supported": True,
                        },
                        {
                            "text": "A peer prefers elaborate replies",
                            "source_ids": ["messages:peer"],
                            "supported": True,
                        },
                    ],
                    "examples": [
                        {
                            "text": "I prefer concise replies.",
                            "source_id": "messages:own",
                        },
                        {
                            "text": "I prefer elaborate replies",
                            "source_id": "messages:peer",
                        },
                        {"text": "An automated sample", "source_id": "messages:auto"},
                    ],
                }
            ),
        )


class MemoryFixture:
    def __init__(self):
        self.calls = []
        self.submitted = asyncio.Event()
        self.finish = asyncio.Event()
        self.sources = {}
        self.lose_ack = False
        self.fail_task = False
        self.recovered = False
        self.task_expired = False
        self.polling = asyncio.Event()
        self.sessions = set()

    async def call_tool_with_reconnect(self, name, arguments, timeout):
        assert name == "haulbot_manage"
        self.calls.append(copy.deepcopy(arguments))
        operation, payload = arguments["operation"], arguments["arguments"]
        if operation == "ingest_turn":
            replayed = payload["session_id"] in self.sessions
            self.sessions.add(payload["session_id"])
            self.archive_uri = f"viking://user/owner/sessions/{payload['session_id']}/history/archive_007"
            for message in payload["messages"]:
                old = self.sources.setdefault(message["source_id"], message)
                assert old == message
            self.submitted.set()
            if self.lose_ack:
                self.lose_ack = False
                raise RuntimeError(
                    "An external response containing token=private-detail"
                )
            result = {
                "session_id": payload["session_id"],
                "task_id": "memory-task",
                "status": "failed"
                if replayed and self.fail_task and not self.recovered
                else "accepted",
                "archive_uri": self.archive_uri,
                "archived": True,
            }
        elif operation == "task_status":
            self.polling.set()
            if self.task_expired and payload["task_id"] == "memory-task":
                return CallToolResult(
                    isError=True,
                    content=[
                        TextContent(type="text", text="Task not found or expired")
                    ],
                    structuredContent={"error": {"code": "INVALID_ARGUMENT"}},
                )
            result = {
                "status": "failed"
                if self.fail_task and not self.recovered
                else "completed"
                if self.finish.is_set()
                else "running",
                "meta": {"archive_uri": self.archive_uri},
            }
        elif operation == "sessions.archive":
            self.polling.set()
            assert payload["archive_id"] == "archive_007"
            result = {
                "archive_id": "archive_007",
                "messages_sha256": "c" * 64,
                "status": "failed"
                if self.fail_task and not self.recovered
                else "completed"
                if self.finish.is_set()
                else "pending",
            }
        elif operation == "tasks.retry":
            assert (
                payload["archive_id"] == "archive_007"
                and payload["messages_sha256"] == "c" * 64
            )
            self.recovered = True
            result = {
                "task_id": "memory-retry",
                "status": "accepted",
                "archive_uri": self.archive_uri,
            }
        else:
            raise AssertionError(operation)
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(result))]
        )


def enable_memory(host):
    remote = MemoryFixture()
    manager = MemoryManager(
        SimpleNamespace(), host.acm, host.core.provider_manager, host.db
    )
    manager._state = "ready"
    manager._client = remote
    host.core.memory_manager = manager
    return remote


@pytest_asyncio.fixture
async def host(tmp_path, monkeypatch, database):
    monkeypatch.setattr(module, "get_astrbot_data_path", lambda: str(tmp_path))
    root = tmp_path / "knowledge"
    monkeypatch.setattr(kb_mgr, "FILES_PATH", str(root))
    monkeypatch.setattr(kb_mgr, "DB_PATH", root / "kb.db")
    employee, model = EmployeeFixture(), ModelFixture()
    monkeypatch.setitem(
        platform_cls_map, "feishu_employee", SimpleNamespace(shared_account=employee)
    )
    prefs = SharedPreferences(database, str(tmp_path / "prefs.json"))
    await prefs.initialize()
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["agent"]["config"]["model"]["provider_id"] = "fixture"
    config["kb_names"] = ["handbook"]
    config["platform"] = [
        {"id": "employee-bot", "name": "Fixture Bot", "type": "feishu_employee"}
    ]
    config = AstrBotConfig(str(tmp_path / "profile.json"), config)
    router = UmopConfigRouter(prefs)
    acm = AstrBotConfigManager(config, router, prefs)
    acm.abconf_data = {}
    persona = PersonaManager(database, acm)
    await persona.initialize()

    async def embed(texts, **kwargs):
        return [[1.0] + [0.0] * 511 for _ in texts]

    embedding = SimpleNamespace(get_dim=lambda: 512, get_embeddings_batch=embed)

    async def provider(identifier):
        return (
            embedding
            if identifier == "haulbot_local_embedding"
            else model
            if identifier == "fixture"
            else None
        )

    providers = SimpleNamespace(get_provider_by_id=provider, provider_insts=[model])
    knowledge = kb_mgr.KnowledgeBaseManager(providers)
    await knowledge.initialize()
    memory = SimpleNamespace(status=lambda: {"enabled": False, "state": "disabled"})
    core = SimpleNamespace(
        astrbot_config=config,
        astrbot_config_mgr=acm,
        persona_mgr=persona,
        kb_manager=knowledge,
        provider_manager=providers,
        memory_manager=memory,
    )
    service = VirtualPersonService(core, database)
    await service.initialize()
    yield SimpleNamespace(
        service=service,
        core=core,
        employee=employee,
        model=model,
        acm=acm,
        persona=persona,
        knowledge=knowledge,
        root=tmp_path,
        db=database,
    )
    await service.close()
    await knowledge.terminate()
    await prefs.close()


async def settled(
    service,
    task_id,
    statuses=("ready", "completed", "partial", "failed", "paused", "cancelled"),
):
    async with asyncio.timeout(10):
        while True:
            task = await service.task(task_id)
            if task["status"] in statuses:
                return task
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_initialization_selects_a_global_model_without_a_profile(host):
    host.acm.default_conf["agent"]["runtime"] = "external"
    host.acm.default_conf["agent"]["config"]["model"]["provider_id"] = "missing"
    status = await host.service.status()
    assert status["providers"] == [
        {"id": "fixture", "name": "Fixture provider", "model": "fixture-model"}
    ]
    assert "profiles" not in status
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    assert ready["status"] == "ready" and ready["provider_id"] == "fixture"
    assert "profile_id" not in ready


@pytest.mark.asyncio
async def test_generated_resources_keep_all_bot_and_session_configuration(host):
    await host.persona.update_persona(
        "default", tools=[], skills=[], custom_error_message="Manual error"
    )
    await host.acm.sp.session_put(
        "employee-bot:FriendMessage:fixture-chat",
        "config_binding",
        {
            "profile_id": None,
            "overrides": {"agent.config.persona.persona_id": "default"},
        },
    )
    baseline = copy.deepcopy(dict(host.acm.default_conf))
    bindings = copy.deepcopy(
        await host.db.get_preferences(scope="umo", key="config_binding")
    )
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    await host.service.apply(task["id"], memory_fact_ids=[])
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    persona = await host.persona.get_persona(result["outputs"]["persona"]["id"])
    assert persona.tools is None and persona.skills is None
    assert persona.begin_dialogs == [] and persona.custom_error_message is None
    assert dict(host.acm.default_conf) == baseline
    assert await host.db.get_preferences(scope="umo", key="config_binding") == bindings
    assert "binding" not in result["stage"]


@pytest.mark.asyncio
async def test_installed_unapplied_task_keeps_materials_until_a_model_is_selected(host):
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    await host.service.cancel(task["id"])
    record = copy.deepcopy(host.service._tasks[task["id"]])
    del record["provider_id"]
    record.update(profile_id="removed-profile", _base_persona="removed-persona")
    preserved = {
        key: copy.deepcopy(record[key])
        for key in ("id", "created_at", "_materials", "_sources", "counts")
    }
    snapshots = {
        name: (host.service.root / task["id"] / name).read_bytes()
        for name in record["_materials"].values()
    }
    collection_calls = copy.deepcopy(host.employee.calls)
    await host.service.close()
    await host.db.insert_preference_or_update(
        "virtual_person", task["id"], "task", record
    )
    rebuilt = VirtualPersonService(host.core, host.db)
    try:
        await rebuilt.initialize()
        restored = await rebuilt.task(task["id"])
        assert restored["provider_id"] is None and restored["status"] == "cancelled"
        assert restored["can_use_collected"] and not restored["can_retry"]
        assert not restored["can_apply"] and not rebuilt._workers
        stored = (
            await host.db.get_preference("virtual_person", task["id"], "task")
        ).value
        assert "profile_id" not in stored and "_base_persona" not in stored
        assert {key: stored[key] for key in preserved} == preserved
        await rebuilt.use_collected(task["id"], "fixture")
        result = await settled(rebuilt, task["id"], ("completed", "partial", "failed"))
        assert result["outputs"]["persona"]["status"] == "completed", result
        assert host.employee.calls == collection_calls
        assert {key: rebuilt._tasks[task["id"]][key] for key in preserved} == preserved
        assert snapshots == {
            name: (rebuilt.root / task["id"] / name).read_bytes() for name in snapshots
        }
    finally:
        await rebuilt.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["ready", "analyzing"])
async def test_use_collected_can_change_the_model_without_recollecting(host, stage):
    if stage == "analyzing":
        host.model.block = asyncio.Event()
    task = await host.service.start("fixture")
    if stage == "analyzing":
        await asyncio.wait_for(host.model.started.wait(), 5)
    else:
        await settled(host.service, task["id"])
    record = host.service._tasks[task["id"]]
    sources = {
        key: copy.deepcopy(record[key]) for key in ("_materials", "_sources", "counts")
    }
    calls = len(host.employee.calls), len(host.model.calls)
    previous_hashes = {note["_input_hash"] for note in record["_analysis"]}
    selected = ModelFixture()
    selected.provider_config = {"id": "selected-model", "enable": True}
    host.core.provider_manager.provider_insts.append(selected)
    await host.service.use_collected(task["id"], "selected-model")
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["provider_id"] == "selected-model" and selected.calls
    assert result["outputs"]["persona"]["status"] == "completed", result
    assert (len(host.employee.calls), len(host.model.calls)) == calls
    assert {key: record[key] for key in sources} == sources
    assert not previous_hashes.intersection(
        note["_input_hash"] for note in record["_analysis"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("approval", ["reviewed", "collected"])
async def test_frozen_application_keeps_its_explicit_model(host, approval):
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    if approval == "reviewed":
        await host.service.apply(task["id"], memory_fact_ids=[])
    else:
        await host.service.use_collected(task["id"], "fixture")
    applied = await settled(
        host.service, task["id"], ("completed", "partial", "failed")
    )
    calls = len(host.employee.calls), len(host.model.calls)
    assert await host.service.use_collected(task["id"], "fixture") == applied
    with pytest.raises(ApiError) as caught:
        await host.service.use_collected(task["id"], "different-model")
    assert caught.value.data == {"code": "APPLICATION_FROZEN"}
    assert await host.service.task(task["id"]) == applied
    assert (len(host.employee.calls), len(host.model.calls)) == calls


@pytest.mark.asyncio
async def test_status_is_available_before_employee_plugin_or_models_load(database):
    service = VirtualPersonService(SimpleNamespace(), database)
    await service.initialize()
    await service.initialize()
    status = await service.status()
    assert status == {
        "account": {"authorized": False, "name": None},
        "providers": [],
        "memory": {"enabled": False, "state": "unavailable", "shared": True},
        "task": None,
    }
    await service.close()


@pytest.mark.asyncio
async def test_collection_keeps_partial_sources_and_owner_attribution_before_preview(
    host,
):
    before = (
        await host.persona.get_all_personas(),
        await host.knowledge.list_kbs(),
        copy.deepcopy(dict(host.acm.default_conf)),
    )
    started = await host.service.start("fixture")
    ready = await settled(host.service, started["id"])
    assert ready["status"] == "ready", ready
    assert ready["counts"]["messages"] == {
        "discovered": 3,
        "fetched": 3,
        "skipped": 0,
        "failed": 0,
    }
    assert ready["counts"]["documents"]["skipped"] == 1
    assert ready["issues"] == [
        {"source": "documents", "code": "MISSING_SCOPE", "count": 1}
    ]
    assert ready["draft"]["examples"] == [
        {"text": "I prefer concise replies.", "source_id": "messages:own"}
    ]
    assert [fact["supported"] for fact in ready["draft"]["facts"]] == [True, False]
    assert ready["can_apply"] and not any(
        output["completed"] for output in ready["outputs"].values()
    )
    assert "fixture-secret" not in str(host.model.calls)
    assert all(call["func_tool"] is None for call in host.model.calls)
    assert before == (
        await host.persona.get_all_personas(),
        await host.knowledge.list_kbs(),
        dict(host.acm.default_conf),
    )
    assert ("messages", {"page": 1}) in host.employee.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["ready", "cancelled", "paused", "failed"])
async def test_use_collected_generates_and_applies_saved_materials_once(host, status):
    remote = enable_memory(host)
    remote.finish.set()
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    record = host.service._tasks[task["id"]]
    record["status"] = status
    await host.service._save(record)
    assert (await host.service.task(task["id"]))["can_use_collected"]
    calls = copy.deepcopy(host.employee.calls)
    await host.service.use_collected(task["id"], "fixture")
    await host.service.use_collected(task["id"], "fixture")
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["status"] == "partial", result
    assert result["use_collected"] and not result["can_use_collected"]
    assert not result["can_apply"]
    assert all(output["status"] == "completed" for output in result["outputs"].values())
    assert result["review"] is not None
    before = (
        len(remote.calls),
        len(await host.persona.get_all_personas()),
        len(await host.knowledge.list_kbs()),
    )
    assert await host.service.use_collected(task["id"], "fixture") == result
    assert host.employee.calls == calls
    assert before == (
        len(remote.calls),
        len(await host.persona.get_all_personas()),
        len(await host.knowledge.list_kbs()),
    )


@pytest.mark.asyncio
async def test_use_collected_stops_after_the_inflight_page_is_saved(host):
    remote = enable_memory(host)
    remote.finish.set()
    original = host.employee.collect_initialization_page
    host.employee.pages["messages"][0] = page(
        copy.deepcopy(host.employee.pages["messages"][1]["items"]), cursor={"page": 1}
    )
    host.employee.pages["messages"][1] = page(
        [material("messages:last", "The current page is retained.")], cursor={"page": 2}
    )
    entered, release = asyncio.Event(), asyncio.Event()

    async def fetch(source, cursor=None, *, end_time):
        if source == "messages" and cursor == {"page": 1}:
            entered.set()
            await release.wait()
        return await original(source, cursor, end_time=end_time)

    host.employee.collect_initialization_page = fetch
    task = await host.service.start("fixture")
    await asyncio.wait_for(entered.wait(), 5)
    selected = await host.service.use_collected(task["id"], "fixture")
    assert selected["use_collected"] and selected["stage"] == "finishing_collection"
    assert host.model.calls == []
    release.set()
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["status"] == "partial", result
    assert result["counts"]["messages"]["fetched"] == 4
    assert host.employee.calls == [("messages", None), ("messages", {"page": 1})]
    assert host.service._tasks[task["id"]]["_sources"]["messages"]["cursor"] == {
        "page": 2
    }
    assert all(output["status"] == "completed" for output in result["outputs"].values())


@pytest.mark.asyncio
async def test_use_collected_does_not_start_a_page_after_its_identity_check(host):
    remote = enable_memory(host)
    remote.finish.set()
    host.employee.pages["messages"][0] = page(
        copy.deepcopy(host.employee.pages["messages"][1]["items"]), cursor={"page": 1}
    )
    original = host.employee.initialization_identity
    entered, release = asyncio.Event(), asyncio.Event()

    async def identity():
        if (
            asyncio.current_task().get_name().startswith("virtual-person-")
            and len(host.employee.calls) == 1
        ):
            entered.set()
            await release.wait()
        return await original()

    host.employee.initialization_identity = identity
    task = await host.service.start("fixture")
    await asyncio.wait_for(entered.wait(), 5)
    await host.service.use_collected(task["id"], "fixture")
    release.set()
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["status"] == "partial", result
    assert host.employee.calls == [("messages", None)]


@pytest.mark.asyncio
async def test_use_collected_requires_saved_materials_and_current_identity(host):
    host.employee.block = asyncio.Event()
    task = await host.service.start("fixture")
    assert not (await host.service.task(task["id"]))["can_use_collected"]
    with pytest.raises(ApiError) as caught:
        await host.service.use_collected(task["id"], "fixture")
    assert caught.value.data == {"code": "NO_MATERIALS"}
    host.employee.block.set()
    await settled(host.service, task["id"])
    host.employee.identity["open_id"] = "another-employee"
    with pytest.raises(ApiError) as caught:
        await host.service.use_collected(task["id"], "fixture")
    assert caught.value.data == {"code": "ACCOUNT_CHANGED"}
    host.employee.identity["authorized"] = False
    with pytest.raises(ApiError) as caught:
        await host.service.use_collected(task["id"], "fixture")
    assert caught.value.data == {"code": "EMPLOYEE_UNAVAILABLE"}
    assert not (await host.service.task(task["id"]))["use_collected"]
    assert await host.knowledge.list_kbs() == []


@pytest.mark.asyncio
async def test_use_collected_survives_restart_without_resuming_collection(host):
    remote = enable_memory(host)
    remote.finish.set()
    original = host.employee.collect_initialization_page
    host.employee.pages["messages"][0] = page(
        copy.deepcopy(host.employee.pages["messages"][1]["items"]), cursor={"page": 1}
    )
    entered = asyncio.Event()

    async def fetch(source, cursor=None, *, end_time):
        if source == "messages" and cursor == {"page": 1}:
            entered.set()
            await asyncio.Event().wait()
        return await original(source, cursor, end_time=end_time)

    host.employee.collect_initialization_page = fetch
    task = await host.service.start("fixture")
    await asyncio.wait_for(entered.wait(), 5)
    await host.service.use_collected(task["id"], "fixture")
    await host.service.close()
    calls = copy.deepcopy(host.employee.calls)
    resumed = VirtualPersonService(host.service.core, host.db)
    try:
        await resumed.initialize()
        result = await settled(resumed, task["id"], ("completed", "partial", "failed"))
        assert result["status"] == "partial", result
        assert result["use_collected"] and result["review"] is not None
        assert host.employee.calls == calls
        assert all(
            output["status"] == "completed" for output in result["outputs"].values()
        )
    finally:
        await resumed.close()


@pytest.mark.asyncio
async def test_cancelled_direct_analysis_retries_without_fetching_saved_sources(host):
    remote = enable_memory(host)
    remote.finish.set()
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    record = host.service._tasks[task["id"]]
    record.update(draft=None, _analysis=[], _merges=[], status="failed")
    await host.service._save(record)
    host.model.block = asyncio.Event()
    host.model.started.clear()
    await host.service.use_collected(task["id"], "fixture")
    await asyncio.wait_for(host.model.started.wait(), 5)
    cancelled = await host.service.cancel(task["id"])
    assert cancelled["status"] == "cancelled" and cancelled["use_collected"]
    assert (await host.service.use_collected(task["id"], "fixture"))[
        "status"
    ] == "cancelled"
    host.model.block = None
    calls = copy.deepcopy(host.employee.calls)
    await host.service.retry(task["id"])
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["status"] == "partial", result
    assert host.employee.calls == calls
    assert result["draft"]["revision"] == ready["draft"]["revision"]


@pytest.mark.asyncio
async def test_restart_applies_an_approved_ready_checkpoint_without_manual_review(host):
    remote = enable_memory(host)
    remote.finish.set()
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    await host.service.close()
    record = host.service._tasks[task["id"]]
    record["use_collected"] = True
    await host.service._save(record)
    stored = await host.db.get_preference("virtual_person", task["id"], "task")
    assert stored.value["status"] == "ready" and stored.value["use_collected"]
    resumed = VirtualPersonService(host.core, host.db)
    try:
        await resumed.initialize()
        result = await settled(resumed, task["id"], ("completed", "partial", "failed"))
        assert result["status"] == "partial", result
        assert result["review"] is not None
        assert all(
            output["status"] == "completed" for output in result["outputs"].values()
        )
    finally:
        await resumed.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("after_write", [False, True])
async def test_direct_approval_save_failure_preserves_the_latest_page_without_writes(
    host, monkeypatch, after_write
):
    remote = enable_memory(host)
    remote.finish.set()
    original_page = host.employee.collect_initialization_page
    host.employee.pages["messages"][0] = page(
        copy.deepcopy(host.employee.pages["messages"][1]["items"]), cursor={"page": 1}
    )
    host.employee.pages["messages"][1] = page(
        [material("messages:last", "The completed page remains saved.")],
        cursor={"page": 2},
    )
    page_entered, page_release = asyncio.Event(), asyncio.Event()
    save_entered, save_release = asyncio.Event(), asyncio.Event()

    async def fetch(source, cursor=None, *, end_time):
        if cursor == {"page": 1}:
            page_entered.set()
            await page_release.wait()
        return await original_page(source, cursor, end_time=end_time)

    host.employee.collect_initialization_page = fetch
    task = await host.service.start("fixture")
    await asyncio.wait_for(page_entered.wait(), 5)
    original_save = host.db.insert_preference_or_update
    failure = [True]

    async def persist(scope, scope_id, key, value):
        if (
            scope == "virtual_person"
            and key == "task"
            and value.get("use_collected")
            and failure
        ):
            failure.pop()
            save_entered.set()
            await save_release.wait()
            if after_write:
                await original_save(scope, scope_id, key, value)
            raise OSError("Fixture approval persistence failure")
        return await original_save(scope, scope_id, key, value)

    monkeypatch.setattr(host.db, "insert_preference_or_update", persist)
    checkpoint_ready = asyncio.Event()
    original_checkpoint = host.service._save

    async def save_checkpoint(value):
        if value["counts"]["messages"]["fetched"] == 4:
            checkpoint_ready.set()
        await original_checkpoint(value)

    monkeypatch.setattr(host.service, "_save", save_checkpoint)
    request = asyncio.create_task(host.service.use_collected(task["id"], "fixture"))
    await asyncio.wait_for(save_entered.wait(), 5)
    page_release.set()
    record = host.service._tasks[task["id"]]
    await asyncio.wait_for(checkpoint_ready.wait(), 5)
    checkpoint = copy.deepcopy(
        {key: record[key] for key in ("_materials", "_sources", "counts")}
    )
    save_release.set()
    with pytest.raises(ApiError) as caught:
        await request
    assert caught.value.status_code == 503
    assert record["status"] == "failed" and not record["use_collected"]
    assert {key: record[key] for key in checkpoint} == checkpoint
    stored = await host.db.get_preference("virtual_person", task["id"], "task")
    assert not stored.value["use_collected"]
    assert {key: stored.value[key] for key in checkpoint} == checkpoint
    assert await host.knowledge.list_kbs() == [] and remote.calls == []
    await host.service.close()
    resumed = VirtualPersonService(host.core, host.db)
    try:
        await resumed.initialize()
        await asyncio.sleep(0.01)
        assert (await resumed.task(task["id"]))["status"] == "failed"
        assert host.employee.calls == [("messages", None), ("messages", {"page": 1})]
        await resumed.use_collected(task["id"], "fixture")
        result = await settled(resumed, task["id"], ("completed", "partial", "failed"))
        assert result["status"] == "partial", result
        assert host.employee.calls == [("messages", None), ("messages", {"page": 1})]
    finally:
        await resumed.close()


@pytest.mark.asyncio
async def test_direct_approval_publication_drains_after_request_cancellation(
    host, monkeypatch
):
    remote = enable_memory(host)
    remote.finish.set()
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    original_save = host.db.insert_preference_or_update
    entered, release = asyncio.Event(), asyncio.Event()
    first = [True]

    async def persist(scope, scope_id, key, value):
        if (
            scope == "virtual_person"
            and key == "task"
            and value.get("use_collected")
            and first
        ):
            first.pop()
            entered.set()
            await release.wait()
        return await original_save(scope, scope_id, key, value)

    monkeypatch.setattr(host.db, "insert_preference_or_update", persist)
    request = asyncio.create_task(host.service.use_collected(task["id"], "fixture"))
    await asyncio.wait_for(entered.wait(), 5)
    request.cancel()
    await asyncio.sleep(0)
    assert not request.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await request
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["status"] == "partial" and result["use_collected"], result
    assert all(output["status"] == "completed" for output in result["outputs"].values())
    assert await host.service.use_collected(task["id"], "fixture") == result


@pytest.mark.asyncio
async def test_close_recovers_after_checkpoint_and_waits_for_same_employee(
    host, monkeypatch
):
    host.employee.pages["messages"][0] = page(
        [material("messages:first", "An earlier owner statement")], cursor={"page": 1}
    )
    entered = asyncio.Event()
    collect = host.employee.collect_initialization_page

    async def blocked(source, cursor=None, *, end_time):
        if source == "messages" and cursor == {"page": 1}:
            entered.set()
            await asyncio.Event().wait()
        return await collect(source, cursor, end_time=end_time)

    host.employee.collect_initialization_page = blocked
    task = await host.service.start("fixture")
    assert (await host.service.start("fixture"))["id"] == task["id"]
    await asyncio.wait_for(entered.wait(), 5)
    await host.service.close()
    await host.service.close()
    assert (await host.service.task(task["id"]))["status"] == "paused"
    host.employee.collect_initialization_page = collect
    host.employee.calls.clear()
    adapter = platform_cls_map["feishu_employee"]
    monkeypatch.delitem(platform_cls_map, "feishu_employee")
    resumed = VirtualPersonService(host.core, host.db)
    await resumed.initialize()
    await asyncio.sleep(0.02)
    assert (await resumed.task(task["id"]))["status"] == "paused"
    monkeypatch.setitem(platform_cls_map, "feishu_employee", adapter)
    ready = await settled(resumed, task["id"], ("ready", "failed"))
    assert ready["status"] == "ready", ready
    assert ready["counts"]["messages"]["fetched"] == 4
    assert ("messages", None) not in host.employee.calls
    await resumed.close()


@pytest.mark.asyncio
async def test_cancel_stops_future_collection_and_retry_keeps_frozen_draft(host):
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    calls = len(host.model.calls)
    cancelled = await host.service.cancel(task["id"])
    assert cancelled["status"] == "cancelled" and not cancelled["can_apply"]
    assert await host.knowledge.list_kbs() == []
    await host.service.retry(task["id"])
    retried = await settled(host.service, task["id"])
    assert retried["draft"] == ready["draft"]
    assert len(host.model.calls) == calls


@pytest.mark.asyncio
@pytest.mark.parametrize("tools,skills", [(None, []), ([], None)])
async def test_apply_uses_real_persona_kb_without_changing_bot_settings(
    host, tools, skills
):
    await host.persona.update_persona(
        "default", tools=tools, skills=skills, custom_error_message="Manual error"
    )
    umo = "employee-bot:FriendMessage:fixture-chat"
    await host.acm.sp.session_put(
        umo,
        "config_binding",
        {
            "profile_id": None,
            "overrides": {"agent.config.persona.persona_id": "default"},
        },
    )
    baseline = copy.deepcopy(dict(host.acm.default_conf))
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    await host.service.apply(
        task["id"],
        persona_prompt="Keep replies brief.",
        expected_revision=ready["draft"]["revision"],
    )
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["outputs"]["persona"]["status"] == "completed", result
    created = await host.persona.get_persona(result["outputs"]["persona"]["id"])
    assert created.system_prompt == "Keep replies brief."
    assert created.tools is None and created.skills is None
    assert created.custom_error_message is None
    kb = await host.knowledge.get_kb(result["outputs"]["knowledge_base"]["id"])
    assert kb.kb.kb_name != "官方知识库"
    assert len(await kb.list_documents()) == 3
    assert "fixture-secret" not in str(
        [await kb.get_chunks_by_doc_id(doc.doc_id) for doc in await kb.list_documents()]
    )
    assert dict(host.acm.default_conf) == baseline
    original = await host.persona.get_persona("default")
    assert original.tools == tools and original.skills == skills
    assert original.custom_error_message == "Manual error"
    assert (
        host.acm.get_conf(umo)["agent"]["config"]["persona"]["persona_id"] == "default"
    )
    assert result["outputs"]["memory"]["status"] == "unavailable"
    assert host.core.memory_manager.status()["enabled"] is False
    await host.service.apply(task["id"])
    repeated = await settled(
        host.service, task["id"], ("completed", "partial", "failed")
    )
    assert repeated["outputs"]["persona"]["id"] == created.persona_id
    assert len(await kb.list_documents()) == 3
    assert len(await host.persona.get_all_personas()) == 2


@pytest.mark.asyncio
async def test_memory_waits_for_native_receipt_and_preserves_owner_reviewed_selection(
    host,
):
    remote = enable_memory(host)
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    selected = [fact["id"] for fact in ready["draft"]["facts"]]
    await host.service.apply(task["id"], memory_fact_ids=selected)
    await asyncio.wait_for(remote.submitted.wait(), 5)
    pending = await host.service.task(task["id"])
    assert pending["status"] == "applying"
    assert pending["outputs"]["memory"]["status"] == "processing"
    assert pending["outputs"]["memory"]["completed"] == 0
    assert (
        host.acm.default_conf["agent"]["config"]["persona"]["persona_id"] == "default"
    )
    assert len(remote.sources) == 2
    assert {message["role"] for message in remote.sources.values()} == {"user"}
    assert {message["created_at"] for message in remote.sources.values()} == {
        "2025-01-02T03:04:05+00:00"
    }
    assert "owner-reviewed" in str(remote.sources).lower()
    assert "An automated sample" not in str(remote.sources)
    remote.finish.set()
    applied = await settled(
        host.service, task["id"], ("completed", "partial", "failed")
    )
    assert applied["outputs"]["memory"]["status"] == "completed", applied
    assert applied["outputs"]["memory"]["completed"] == 2
    await host.service.apply(task["id"])
    assert (
        len([call for call in remote.calls if call["operation"] == "ingest_turn"]) == 1
    )


@pytest.mark.asyncio
async def test_bounded_merge_uses_late_batches_in_the_unified_persona(host):
    host.employee.pages["messages"] = [
        page(
            [
                material("messages:early", "Earlier work. " * 2600),
                material("messages:late", "I now handle the late project."),
            ]
        )
    ]
    calls = []

    async def summarize(**kwargs):
        payload = json.loads(kwargs["prompt"])
        calls.append(payload)
        if "materials" in payload:
            references = list(
                dict.fromkeys(x["source_id"] for x in payload["materials"])
            )
            late = "messages:late" in references
            prompt = "Late project responsibility." if late else "Earlier work style."
            facts = [
                {
                    "text": "Late project" if late else "Earlier work",
                    "source_ids": references,
                    "supported": True,
                }
            ]
        else:
            assert "analyses" in payload
            late = any(
                "Late project" in x["persona_prompt"] for x in payload["analyses"]
            )
            prompt = (
                "Unified style and Late project responsibility."
                if late
                else "Unified earlier work style."
            )
            facts = [fact for note in payload["analyses"] for fact in note["facts"]]
        return LLMResponse(
            role="assistant",
            completion_text=json.dumps(
                {
                    "persona_prompt": prompt,
                    "responsibilities": [],
                    "capabilities": [],
                    "work_topics": [],
                    "facts": facts,
                    "examples": [],
                }
            ),
        )

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    result = await settled(host.service, task["id"])
    assert result["status"] == "ready", result
    assert (
        result["draft"]["persona_prompt"]
        == "Unified style and Late project responsibility."
    )
    assert any("analyses" in call for call in calls)
    assert any(fact["text"] == "Late project" for fact in result["draft"]["facts"])
    assert all(len(json.dumps(call, ensure_ascii=False)) < 30000 for call in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid", ["format", "empty", "wrong_type", "blank_persona", "unknown_evidence"]
)
async def test_analysis_corrects_one_invalid_response_without_replaying_it(
    host, monkeypatch, caplog, invalid
):
    original = host.model.text_chat
    timeout = asyncio.timeout
    analysis_timeouts = []

    def bounded(delay):
        if delay == 120:
            analysis_timeouts.append(delay)
        return timeout(delay)

    monkeypatch.setattr(module.asyncio, "timeout", bounded)

    async def summarize(**kwargs):
        response = await original(**kwargs)
        if len(host.model.calls) == 1:
            if invalid == "format":
                response.completion_text = "synthetic-invalid-response"
            elif invalid == "empty":
                response.completion_text = None
            elif invalid == "wrong_type":
                response.completion_text = 123
            else:
                value = json.loads(response.completion_text)
                if invalid == "blank_persona":
                    value["persona_prompt"] = " \n\t"
                else:
                    value["facts"][0]["source_ids"] = ["synthetic-invalid-response"]
                response.completion_text = json.dumps(value)
        return response

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    result = await settled(host.service, task["id"])
    assert result["status"] == "ready", result
    assert len(host.model.calls) == 2
    first, corrected = host.model.calls
    assert first["prompt"] == corrected["prompt"]
    assert all(
        call["contexts"] == [] and call["func_tool"] is None
        for call in (first, corrected)
    )
    assert "synthetic-invalid-response" not in str(corrected)
    assert analysis_timeouts == [120]
    assert len(host.service._tasks[task["id"]]["_analysis"]) == 1
    warnings = [
        entry.getMessage()
        for entry in caplog.records
        if "Virtual-person analysis rejected" in entry.getMessage()
    ]
    reason = {
        "format": "invalid_json",
        "empty": "empty_output",
        "wrong_type": "empty_output",
        "blank_persona": "invalid_structure",
        "unknown_evidence": "invalid_evidence",
    }[invalid]
    assert len(warnings) == 1 and f"reason={reason}" in warnings[0]
    assert "output_chars=" in warnings[0]
    if invalid in {"empty", "wrong_type"}:
        assert "output_chars=0" in warnings[0]
    assert "synthetic-invalid-response" not in caplog.text
    await host.service.cancel(task["id"])
    repeated = await host.service.start("fixture")
    cached = await settled(host.service, repeated["id"])
    assert cached["status"] == "ready" and cached["draft"] == result["draft"]
    assert len(host.model.calls) == 2 and analysis_timeouts == [120]
    assert all(output["completed"] == 0 for output in cached["outputs"].values())


@pytest.mark.asyncio
async def test_analysis_stops_after_two_invalid_responses_and_keeps_sources(host):
    original = host.model.text_chat

    async def summarize(**kwargs):
        response = await original(**kwargs)
        response.completion_text = "synthetic-invalid-response"
        return response

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    result = await settled(host.service, task["id"])
    record = host.service._tasks[task["id"]]
    assert result["status"] == "failed" and result["stage"] == "INVALID_ANALYSIS"
    assert len(host.model.calls) == 2
    assert len(record["_materials"]) == 3 and not record["_analysis"]
    assert all(output["completed"] == 0 for output in result["outputs"].values())


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [ConnectionError, TimeoutError])
async def test_analysis_transport_failure_does_not_trigger_content_correction(
    host, caplog, failure
):
    original = host.model.text_chat

    async def summarize(**kwargs):
        await original(**kwargs)
        raise failure("Synthetic transport failure")

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    result = await settled(host.service, task["id"])
    assert result["status"] == "failed" and result["stage"] == "INITIALIZATION_FAILED"
    assert len(host.model.calls) == 1
    assert host.service._tasks[task["id"]]["_analysis"] == []
    assert "Virtual-person analysis rejected" not in caplog.text


def bounded_analysis_response(payload):
    references = (
        [item["source_id"] for item in payload["materials"]]
        if "materials" in payload
        else [
            source_id
            for note in payload["analyses"]
            for fact in note["facts"]
            for source_id in fact["source_ids"]
        ]
    )
    return LLMResponse(
        role="assistant",
        completion_text=json.dumps(
            {
                "persona_prompt": "Use concise replies.",
                "responsibilities": [],
                "capabilities": [],
                "work_topics": [],
                "facts": [
                    {
                        "text": "Uses concise replies",
                        "source_ids": list(dict.fromkeys(references)),
                        "supported": True,
                    }
                ],
                "examples": [],
            }
        ),
    )


@pytest.mark.asyncio
async def test_analysis_retry_keeps_completed_batches_without_collecting_again(host):
    host.employee.pages["messages"] = [
        page(
            [
                material(f"messages:batch-{index}", str(index) * 6000)
                for index in range(5)
            ]
        )
    ]
    host.employee.pages["documents"] = [page()]
    calls = []
    fail = True

    async def summarize(**kwargs):
        payload = json.loads(kwargs["prompt"])
        calls.append(copy.deepcopy(payload))
        if (
            fail
            and "materials" in payload
            and payload["materials"][0]["source_id"] == "messages:batch-2"
        ):
            return LLMResponse(role="assistant", completion_text="invalid-json")
        return bounded_analysis_response(payload)

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    failed = await settled(host.service, task["id"])
    record = host.service._tasks[task["id"]]
    assert failed["status"] == "failed" and failed["stage"] == "INVALID_ANALYSIS"
    assert len(calls) == 3
    completed = copy.deepcopy(record["_analysis"])
    assert len(completed) == 1
    retained = {
        key: copy.deepcopy(record[key]) for key in ("_materials", "_sources", "counts")
    }
    collection_calls = copy.deepcopy(host.employee.calls)
    fail = False
    await host.service.retry(task["id"])
    ready = await settled(host.service, task["id"])
    assert ready["status"] == "ready", ready
    assert host.employee.calls == collection_calls
    assert {key: record[key] for key in retained} == retained
    assert record["_analysis"][:1] == completed
    assert calls[0] not in calls[3:]
    assert len(record["_analysis"]) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["format", "blank_persona"])
async def test_analysis_merge_corrects_invalid_response_with_the_same_evidence(
    host, invalid
):
    host.employee.pages["messages"] = [
        page(
            [
                material(f"messages:batch-{index}", str(index) * 6000)
                for index in range(3)
            ]
        )
    ]
    host.employee.pages["documents"] = [page()]
    merges = []

    async def summarize(**kwargs):
        payload = json.loads(kwargs["prompt"])
        if "analyses" in payload:
            merges.append(copy.deepcopy(kwargs))
            if len(merges) == 1:
                response = bounded_analysis_response(payload)
                if invalid == "format":
                    response.completion_text = "invalid-json"
                else:
                    value = json.loads(response.completion_text)
                    value["persona_prompt"] = " \n\t"
                    response.completion_text = json.dumps(value)
                return response
        return bounded_analysis_response(payload)

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    result = await settled(host.service, task["id"])
    assert result["status"] == "ready", result
    assert len(merges) == 2 and merges[0]["prompt"] == merges[1]["prompt"]
    record = host.service._tasks[task["id"]]
    assert len(record["_analysis"]) == 2 and len(record["_merges"][0]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("valid_response", [False, True])
async def test_analysis_account_change_blocks_retry_and_successful_cache(
    host, valid_response
):
    original = host.model.text_chat

    async def summarize(**kwargs):
        response = await original(**kwargs)
        host.employee.identity["open_id"] = "different-employee"
        if not valid_response:
            response.completion_text = "invalid-json"
        return response

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    result = await settled(host.service, task["id"])
    assert result["status"] == "paused" and result["stage"] == "ACCOUNT_CHANGED", result
    assert len(host.model.calls) == 1
    assert host.service._tasks[task["id"]]["_analysis"] == []


@pytest.mark.asyncio
async def test_analysis_cancellation_stops_correction_without_caching(host):
    original = host.model.text_chat
    correcting, release = asyncio.Event(), asyncio.Event()

    async def summarize(**kwargs):
        response = await original(**kwargs)
        if len(host.model.calls) == 1:
            response.completion_text = "invalid-json"
        else:
            correcting.set()
            await release.wait()
        return response

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    waiting = asyncio.create_task(correcting.wait())
    try:
        await asyncio.wait(
            [waiting, host.service._workers[task["id"]]],
            timeout=5,
            return_when=asyncio.FIRST_COMPLETED,
        )
        assert correcting.is_set(), await host.service.task(task["id"])
        cancelled = await host.service.cancel(task["id"])
        assert cancelled["status"] == "cancelled"
        assert len(host.model.calls) == 2
        assert host.service._tasks[task["id"]]["_analysis"] == []
    finally:
        release.set()
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)


@pytest.mark.asyncio
async def test_lost_memory_ack_retries_frozen_data_without_duplicate_outputs(host):
    remote = enable_memory(host)
    remote.lose_ack = True
    remote.finish.set()
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    await host.service.apply(task["id"])
    partial = await settled(host.service, task["id"], ("partial", "failed"))
    assert partial["outputs"]["memory"]["status"] == "failed"
    assert "private-detail" not in json.dumps(partial)
    assert len(remote.sources) == 1
    model_calls = len(host.model.calls)
    await host.service.retry(task["id"])
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["outputs"]["memory"]["status"] == "completed", result
    submissions = [
        call["arguments"] for call in remote.calls if call["operation"] == "ingest_turn"
    ]
    assert submissions[0] == submissions[1]
    assert len(remote.sources) == 1 and len(host.model.calls) == model_calls
    assert len(await host.persona.get_all_personas()) == 2
    kb = await host.knowledge.get_kb(result["outputs"]["knowledge_base"]["id"])
    assert len(await kb.list_documents()) == 3


@pytest.mark.asyncio
async def test_memory_cannot_complete_from_an_ack_without_an_archive_receipt(host):
    remote = enable_memory(host)
    call = remote.call_tool_with_reconnect

    async def unproven(name, arguments, timeout):
        if arguments["operation"] == "ingest_turn":
            return CallToolResult(
                content=[
                    TextContent(
                        type="text", text='{"status":"completed","archived":true}'
                    )
                ]
            )
        return await call(name, arguments, timeout)

    remote.call_tool_with_reconnect = unproven
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    await host.service.apply(task["id"])
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["outputs"]["memory"]["status"] == "failed", result
    assert result["outputs"]["memory"]["completed"] == 0
    remote.call_tool_with_reconnect = call
    remote.finish.set()
    await host.service.retry(task["id"])
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["outputs"]["memory"]["status"] == "completed", result


@pytest.mark.asyncio
async def test_cancel_during_memory_polling_keeps_receipt_and_configuration(host):
    remote = enable_memory(host)
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    await host.service.apply(task["id"])
    await asyncio.wait_for(remote.polling.wait(), 5)
    cancelled = await host.service.cancel(task["id"])
    assert cancelled["status"] == "cancelled"
    remote.finish.set()
    assert (
        host.acm.default_conf["agent"]["config"]["persona"]["persona_id"] == "default"
    )
    await host.service.retry(task["id"])
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["outputs"]["memory"]["completed"] == 1
    assert (
        len([call for call in remote.calls if call["operation"] == "ingest_turn"]) == 1
    )
    assert (
        host.acm.default_conf["agent"]["config"]["persona"]["persona_id"] == "default"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("archive_failed", [False, True])
async def test_restart_uses_persisted_archive_after_native_task_receipt_expires(
    host, archive_failed
):
    remote = enable_memory(host)
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    await host.service.apply(task["id"])
    await asyncio.wait_for(remote.polling.wait(), 5)
    await host.service.close()
    assert (await host.service.task(task["id"]))["status"] == "paused"

    remote.task_expired = True
    remote.fail_task = archive_failed
    remote.finish.set()
    remote.calls.clear()
    resumed = VirtualPersonService(host.core, host.db)
    await resumed.initialize()
    try:
        restored = await settled(
            resumed, task["id"], ("completed", "partial", "failed")
        )
        if archive_failed:
            assert restored["outputs"]["memory"]["status"] == "failed", restored
            await resumed.retry(task["id"])
            restored = await settled(
                resumed, task["id"], ("completed", "partial", "failed")
            )
        assert restored["outputs"]["memory"]["status"] == "completed", restored
        assert restored["outputs"]["memory"]["completed"] == 1
        assert not any(call["operation"] == "ingest_turn" for call in remote.calls)
        archive_reads = [
            call["arguments"]
            for call in remote.calls
            if call["operation"] == "sessions.archive"
        ]
        assert archive_reads
        assert all(
            read
            == {"session_id": next(iter(remote.sessions)), "archive_id": "archive_007"}
            for read in archive_reads
        )
        retries = [call for call in remote.calls if call["operation"] == "tasks.retry"]
        assert len(retries) == int(archive_failed)
        assert len(await host.persona.get_all_personas()) == 2
        assert len(await host.knowledge.list_kbs()) == 1
    finally:
        await resumed.close()


@pytest.mark.asyncio
async def test_retry_recovers_transient_source_failure_without_replaying_completed_pages(
    host,
):
    original = host.employee.collect_initialization_page
    failed = False

    async def fetch(source, cursor=None, *, end_time):
        nonlocal failed
        if source == "messages" and cursor == {"page": 1} and not failed:
            failed = True
            raise RuntimeError("An external failure containing private fixture data")
        return await original(source, cursor, end_time=end_time)

    host.employee.collect_initialization_page = fetch
    task = await host.service.start("fixture")
    first = await settled(host.service, task["id"])
    assert first["status"] == "failed"
    await host.service.retry(task["id"])
    result = await settled(host.service, task["id"])
    assert result["status"] == "ready", result
    assert result["counts"]["messages"]["fetched"] == 3
    assert host.employee.calls.count(("messages", None)) == 1
    assert host.employee.calls.count(("documents", None)) == 1


@pytest.mark.asyncio
async def test_source_issue_codes_and_counts_survive_retry_of_a_later_rpc(host):
    codes = (
        "SOURCE_UNAVAILABLE",
        "SOURCE_FAILED",
        "SEARCH_INCOMPLETE",
        "INCOMPLETE_PAGINATION",
        "MESSAGE_BODY_UNAVAILABLE",
        "DOCUMENT_BODY_UNAVAILABLE",
        "DOCUMENT_PARTIAL",
        "MEETING_ARTIFACTS_UNAVAILABLE",
    )
    host.employee.pages["messages"][0]["issues"] = [
        {"code": code, "count": 2} for code in codes
    ]
    host.employee.pages["documents"] = [page()]
    original = host.employee.collect_initialization_page
    failed = False

    async def fetch(source, cursor=None, *, end_time):
        nonlocal failed
        if source == "messages" and cursor == {"page": 1} and not failed:
            failed = True
            raise RuntimeError("A transient external failure")
        return await original(source, cursor, end_time=end_time)

    host.employee.collect_initialization_page = fetch
    task = await host.service.start("fixture")
    first = await settled(host.service, task["id"])
    actual = {
        issue["code"]: issue["count"]
        for issue in first["issues"]
        if issue["source"] == "messages"
    }
    assert actual == {code: 3 if code == "SOURCE_UNAVAILABLE" else 2 for code in codes}
    await host.service.retry(task["id"])
    result = await settled(host.service, task["id"])
    assert result["status"] == "ready", result
    assert result["issues"] == [
        {"source": "messages", "code": code, "count": 2} for code in codes
    ]


@pytest.mark.asyncio
async def test_source_failed_rpc_preserves_next_page_and_finishes_other_sources(host):
    from astrbot.builtin_stars.haulbot_feishu_employee.worker_client import WorkerError

    original_page = host.employee.pages["messages"][1]
    host.employee.pages["messages"][0] = page(
        copy.deepcopy(original_page["items"]), cursor={"page": 1}
    )
    host.employee.pages["messages"][1] = page(
        [material("messages:later", "A later page.")]
    )
    host.employee.pages["documents"] = [
        page([material("documents:work", "Working document.", kind="documents")])
    ]
    original = host.employee.collect_initialization_page
    attempts = []
    failed = False

    async def fetch(source, cursor=None, *, end_time):
        nonlocal failed
        attempts.append((source, copy.deepcopy(cursor)))
        if source == "messages" and cursor == {"page": 1} and not failed:
            failed = True
            raise WorkerError(
                "Initialization source temporarily failed", code="SOURCE_FAILED"
            )
        return await original(source, cursor, end_time=end_time)

    host.employee.collect_initialization_page = fetch
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    assert ready["status"] == "ready" and ready["can_retry"], ready
    assert ready["counts"]["documents"]["fetched"] == 1
    assert ready["counts"]["messages"]["fetched"] == 3
    assert ready["issues"] == [
        {"source": "messages", "code": "SOURCE_FAILED", "count": 1}
    ]
    await host.service.retry(task["id"])
    result = await settled(host.service, task["id"])
    assert result["status"] == "ready" and not result["can_retry"], result
    assert result["issues"] == []
    assert result["counts"]["messages"]["fetched"] == 4
    assert result["counts"]["messages"]["failed"] == 0
    assert attempts.count(("messages", None)) == 1
    assert attempts.count(("messages", {"page": 1})) == 2
    assert attempts.count(("documents", None)) == 1
    assert attempts.count(("meetings", None)) == 1
    assert set(host.employee.end_times) == {task["created_at"]}


@pytest.mark.asyncio
async def test_applied_coverage_issues_do_not_offer_a_noop_retry(host):
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    await host.service.apply(task["id"], memory_fact_ids=[])
    applied = await settled(
        host.service, task["id"], ("completed", "partial", "failed")
    )
    assert applied["status"] == "partial", applied
    assert all(
        output["status"] == "completed" for output in applied["outputs"].values()
    )
    assert applied["issues"] == [
        {"source": "documents", "code": "MISSING_SCOPE", "count": 1}
    ]
    assert not applied["can_retry"]
    before = copy.deepcopy(applied)
    config = copy.deepcopy(dict(host.acm.default_conf))
    calls = (len(host.model.calls), len(host.employee.calls))
    assert await host.service.retry(task["id"]) == before
    assert await host.service.task(task["id"]) == before
    assert dict(host.acm.default_conf) == config
    assert (len(host.model.calls), len(host.employee.calls)) == calls


@pytest.mark.asyncio
async def test_initial_owner_conflict_keeps_an_unfrozen_ready_draft(host):
    from astrbot.core.i18n import get_config_locale, translate

    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    name = translate(
        "virtual_person_name",
        get_config_locale(host.acm.default_conf),
        employee="Fixture Employee",
        suffix=module.digest(["fixture-tenant", "employee"])[:12],
    )
    await host.persona.create_persona(name, "A manually owned persona.")
    with pytest.raises(ApiError) as caught:
        await host.service.apply(task["id"], memory_fact_ids=[])
    assert caught.value.data == {"code": "PERSONA_CONFLICT"}
    unchanged = await host.service.task(task["id"])
    assert unchanged["status"] == "ready" and unchanged["can_apply"]
    assert unchanged["review"] is None and unchanged["draft"] == ready["draft"]
    assert await host.knowledge.list_kbs() == []
    await host.persona.delete_persona(name)
    await host.service.apply(task["id"], memory_fact_ids=[])
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["outputs"]["persona"]["status"] == "completed", result


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["owner_before", "task_before", "task_after"])
async def test_approval_publication_failure_is_recoverable_and_preserves_durable_review(
    host, monkeypatch, failure
):
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    write = host.db.insert_preference_or_update
    injected = False

    async def unreliable(database, scope, scope_id, key, value):
        nonlocal injected
        matching = (
            key == "owner" and value.get("application_task_id") == task["id"]
            if failure == "owner_before"
            else key == "task" and scope_id == task["id"] and value.get("_application")
        )
        if scope == "virtual_person" and matching and not injected:
            injected = True
            if failure == "task_after":
                await write(scope, scope_id, key, value)
            raise OSError("A simulated persistence failure or lost acknowledgment")
        return await write(scope, scope_id, key, value)

    monkeypatch.setattr(type(host.db), "insert_preference_or_update", unreliable)
    with pytest.raises(ApiError) as caught:
        await host.service.apply(
            task["id"], persona_prompt="The frozen approved text.", memory_fact_ids=[]
        )
    assert caught.value.data == {"code": "APPLICATION_PUBLISH_FAILED"}
    current = await host.service.task(task["id"])
    assert current["status"] not in {"collecting", "analyzing", "applying"}
    assert len(await host.persona.get_all_personas()) == 1
    assert await host.knowledge.list_kbs() == []
    if failure == "owner_before":
        assert current["status"] == "ready" and current["review"] is None
        await host.service.apply(
            task["id"], persona_prompt="The frozen approved text.", memory_fact_ids=[]
        )
    else:
        assert current["status"] == "paused" and current["can_retry"]
        assert current["review"] == {
            "persona_prompt": "The frozen approved text.",
            "memory_fact_ids": [],
        }
        persisted = await host.db.get_preference("virtual_person", task["id"], "task")
        assert (
            persisted.value["_application"]["persona_prompt"]
            == "The frozen approved text."
        )
        with pytest.raises(ApiError) as frozen:
            await host.service.apply(
                task["id"], persona_prompt="An unapproved replacement."
            )
        assert frozen.value.data == {"code": "APPLICATION_FROZEN"}
        await host.service.retry(task["id"])
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["outputs"]["persona"]["status"] == "completed", result
    persona = await host.persona.get_persona(result["outputs"]["persona"]["id"])
    assert persona.system_prompt == "The frozen approved text."
    assert not any(
        issue["code"] == "APPLICATION_PUBLISH_FAILED" for issue in result["issues"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["create_persona", "update_persona"])
async def test_persona_write_acknowledgment_loss_reuses_the_actual_default_values(
    host, monkeypatch, operation
):
    if operation == "update_persona":
        first = await host.service.start("fixture")
        await settled(host.service, first["id"])
        await host.service.apply(first["id"], memory_fact_ids=[])
        await settled(host.service, first["id"], ("completed", "partial", "failed"))
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    write = getattr(host.persona, operation)
    writes = []

    async def lose_ack(**kwargs):
        writes.append(kwargs)
        await write(**kwargs)
        raise OSError("Fixture persona write acknowledgment was lost")

    monkeypatch.setattr(host.persona, operation, lose_ack)
    await host.service.apply(
        task["id"], persona_prompt="The confirmed employee prompt.", memory_fact_ids=[]
    )
    failed = await settled(host.service, task["id"], ("failed",))
    persona_id = failed["outputs"]["persona"]["id"]
    actual = await host.persona.get_persona(persona_id)
    assert actual.system_prompt == "The confirmed employee prompt."
    assert actual.begin_dialogs == [] and actual.tools is None and actual.skills is None
    await host.service.retry(task["id"])
    applied = await settled(
        host.service, task["id"], ("completed", "partial", "failed")
    )
    assert applied["outputs"]["persona"]["status"] == "completed", applied
    assert applied["outputs"]["persona"]["id"] == persona_id
    assert len(writes) == 1 and len(await host.persona.get_all_personas()) == 2


@pytest.mark.asyncio
async def test_repeat_initialization_preserves_manual_persona_edits_and_source_versions(
    host,
):
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    await host.service.apply(task["id"], memory_fact_ids=[])
    first = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    kb = await host.knowledge.get_kb(first["outputs"]["knowledge_base"]["id"])
    old_source = next(
        doc.doc_id
        for doc in await kb.list_documents()
        if doc.doc_name == "messages:own.md"
    )
    manual_document = await kb.upload_document(
        "manual.md", b"Manually maintained knowledge", "md"
    )
    host.employee.pages["messages"][1]["items"][0]["text"] = (
        "I prefer concise replies. Updated work material."
    )
    repeated = await host.service.start("fixture")
    await settled(host.service, repeated["id"])
    await host.service.apply(repeated["id"], memory_fact_ids=[])
    updated = await settled(
        host.service, repeated["id"], ("completed", "partial", "failed")
    )
    assert updated["outputs"]["knowledge_base"]["id"] == kb.kb.kb_id
    assert await kb.get_document(old_source) is None
    assert await kb.get_document(manual_document.doc_id) is not None
    assert len(await kb.list_documents()) == 4
    persona_id = first["outputs"]["persona"]["id"]
    await host.persona.update_persona(
        persona_id, system_prompt="A manual revision", tools=[]
    )
    manual = await host.service.start("fixture")
    await settled(host.service, manual["id"])
    await host.service.apply(manual["id"], memory_fact_ids=[])
    conflict = await settled(host.service, manual["id"], ("partial", "failed"))
    assert conflict["outputs"]["persona"]["status"] == "conflict"
    current = await host.persona.get_persona(persona_id)
    assert current.system_prompt == "A manual revision" and current.tools == []
    assert len(await kb.list_documents()) == 4


@pytest.mark.asyncio
async def test_global_model_directory_excludes_disabled_and_nonchat_providers(host):
    disabled = ModelFixture()
    disabled.provider_config = {"id": "disabled", "enable": False}
    host.core.provider_manager.provider_insts.append(disabled)
    status = await host.service.status()
    assert [item["id"] for item in status["providers"]] == ["fixture"]
    for provider_id in ("missing", "disabled", "haulbot_local_embedding"):
        with pytest.raises(ApiError) as caught:
            await host.service.start(provider_id)
        assert caught.value.data == {"code": "MODEL_UNAVAILABLE"}
    assert host.employee.calls == []


@pytest.mark.asyncio
async def test_changed_managed_document_is_preserved_and_reported_as_conflict(host):
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    await host.service.apply(task["id"], memory_fact_ids=[])
    first = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    kb = await host.knowledge.get_kb(first["outputs"]["knowledge_base"]["id"])
    own = next(
        doc for doc in await kb.list_documents() if doc.doc_name == "messages:own.md"
    )
    chunk = (await kb.get_chunks_by_doc_id(own.doc_id))[0]
    await kb.delete_chunk(chunk["chunk_id"], own.doc_id)
    host.employee.pages["messages"][1]["items"][0]["text"] += " A changed source."
    repeated = await host.service.start("fixture")
    await settled(host.service, repeated["id"])
    await host.service.apply(repeated["id"], memory_fact_ids=[])
    result = await settled(
        host.service, repeated["id"], ("completed", "partial", "failed")
    )
    assert result["outputs"]["knowledge_base"]["status"] == "conflict", result
    assert await kb.get_document(own.doc_id) is not None
    assert await kb.get_chunks_by_doc_id(own.doc_id) == []
    assert len(await kb.list_documents()) == 3


@pytest.mark.asyncio
async def test_old_partial_retry_cannot_run_beside_a_new_ready_task(host):
    first = await host.service.start("fixture")
    await settled(host.service, first["id"])
    await host.service.apply(first["id"])
    await settled(host.service, first["id"], ("completed", "partial", "failed"))
    current = await host.service.start("fixture")
    await settled(host.service, current["id"])
    with pytest.raises(ApiError) as caught:
        await host.service.retry(first["id"])
    assert caught.value.data == {"code": "TASK_BUSY"}
    assert (await host.service.task(current["id"]))["status"] == "ready"


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["completed", "partial", "failed"])
async def test_new_initialization_waits_for_terminal_checkpoint_then_gets_a_new_task(
    host, monkeypatch, terminal
):
    entered, release, checking_identity = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    write = host.db.insert_preference_or_update
    target_id = None
    blocked = False

    async def delayed(database, scope, scope_id, key, value):
        nonlocal target_id, blocked
        if scope == "virtual_person" and key == "task":
            if target_id is None:
                target_id = scope_id
            if scope_id == target_id and value["status"] == terminal and not blocked:
                blocked = True
                entered.set()
                await release.wait()
        return await write(scope, scope_id, key, value)

    monkeypatch.setattr(type(host.db), "insert_preference_or_update", delayed)
    original_model = host.model.text_chat
    if terminal == "failed":

        async def invalid(**kwargs):
            return LLMResponse(role="assistant", completion_text="invalid-json")

        host.model.text_chat = invalid
    elif terminal == "completed":
        host.employee.pages["documents"] = [page()]
    first = await host.service.start("fixture")
    starting = None
    try:
        if terminal != "failed":
            await settled(host.service, first["id"])
            await host.service.apply(
                first["id"], memory_fact_ids=[] if terminal == "completed" else None
            )
        await asyncio.wait_for(entered.wait(), 5)
        assert (await host.service.task(first["id"]))["status"] == terminal
        host.model.text_chat = original_model
        identity = host.employee.initialization_identity

        async def checking():
            result = await identity()
            checking_identity.set()
            return result

        host.employee.initialization_identity = checking
        starting = asyncio.create_task(host.service.start("fixture"))
        await asyncio.wait_for(checking_identity.wait(), 5)
        assert not starting.done(), (
            "The old terminal worker still owns an unfinished checkpoint"
        )
        release.set()
        current = await asyncio.wait_for(starting, 5)
        assert current["id"] != first["id"]
        ready = await settled(host.service, current["id"])
        assert ready["status"] == "ready" and ready["can_apply"], ready
        with pytest.raises(ApiError) as caught:
            await host.service.retry(first["id"])
        assert caught.value.data == {"code": "TASK_BUSY"}
    finally:
        release.set()
        if starting is not None:
            await asyncio.gather(starting, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("recover_paused", [False, True])
async def test_superseded_application_cannot_restore_older_persona_or_knowledge(
    host, recover_paused
):
    host.employee.pages["documents"] = [page()]
    remote = enable_memory(host) if recover_paused else None
    first = await host.service.start("fixture")
    await settled(host.service, first["id"])
    await host.service.apply(first["id"], persona_prompt="Older approved prompt.")
    if remote is not None:
        await asyncio.wait_for(remote.polling.wait(), 5)
        host.employee.identity["authorized"] = False
        remote.finish.set()
        previous = await settled(host.service, first["id"], ("paused", "failed"))
        assert previous["status"] == "paused", previous
        host.employee.identity["authorized"] = True
    else:
        previous = await settled(host.service, first["id"], ("partial", "failed"))
        assert previous["status"] == "partial", previous
    history = copy.deepcopy(previous)

    host.employee.pages["messages"][1]["items"][0]["text"] = "Newer source version."
    async with asyncio.timeout(5):
        while True:
            newer = await host.service.start("fixture")
            if newer["id"] != first["id"]:
                break
            await asyncio.sleep(0.01)
    await settled(host.service, newer["id"])
    await host.service.apply(
        newer["id"], persona_prompt="Newer approved prompt.", memory_fact_ids=[]
    )
    latest = await settled(
        host.service, newer["id"], ("completed", "partial", "failed")
    )
    assert latest["outputs"]["persona"]["status"] == "completed", latest
    assert latest["outputs"]["knowledge_base"]["status"] == "completed", latest
    persona_id = latest["outputs"]["persona"]["id"]
    kb = await host.knowledge.get_kb(latest["outputs"]["knowledge_base"]["id"])
    expected_documents = [
        (document.doc_id, await kb.get_chunks_by_doc_id(document.doc_id))
        for document in await kb.list_documents()
    ]
    assert "Newer source version." in str(expected_documents)
    expected_config = copy.deepcopy(dict(host.acm.default_conf))

    resumed = host.service
    if recover_paused:
        await host.service.close()
        resumed = VirtualPersonService(host.core, host.db)
        await resumed.initialize()
    else:
        await resumed.retry(first["id"])
    try:
        old = await settled(resumed, first["id"], ("completed", "partial", "failed"))
        assert (
            await host.persona.get_persona(persona_id)
        ).system_prompt == "Newer approved prompt."
        assert [
            (document.doc_id, await kb.get_chunks_by_doc_id(document.doc_id))
            for document in await kb.list_documents()
        ] == expected_documents
        assert dict(host.acm.default_conf) == expected_config
        assert old["status"] == "failed" and old["stage"] == "TASK_SUPERSEDED", old
        assert {"source": "task", "code": "TASK_SUPERSEDED", "count": 1} in old[
            "issues"
        ]
        assert old["outputs"] == history["outputs"]
        assert old["draft"] == history["draft"] and old["review"] == history["review"]
        assert not old["can_retry"] and not old["can_apply"]
    finally:
        if resumed is not host.service:
            await resumed.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("lose_ack", [False, True])
async def test_failed_native_extraction_retries_archive_with_its_native_hash(
    host, lose_ack
):
    remote = enable_memory(host)
    remote.fail_task = True
    remote.lose_ack = lose_ack
    remote.finish.set()
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    await host.service.apply(task["id"])
    failed = await settled(host.service, task["id"], ("partial", "failed"))
    assert failed["outputs"]["memory"]["status"] == "failed"
    await host.service.retry(task["id"])
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["outputs"]["memory"]["status"] == "completed", result
    assert result["outputs"]["memory"]["id"] == "memory-retry"
    assert [call["operation"] for call in remote.calls].count("ingest_turn") == (
        2 if lose_ack else 1
    )
    retry = next(
        call["arguments"] for call in remote.calls if call["operation"] == "tasks.retry"
    )
    assert retry["messages_sha256"] == "c" * 64


@pytest.mark.asyncio
async def test_apply_rejects_stale_or_forged_draft_selection_before_writes(host):
    remote = enable_memory(host)
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    for payload, code in [
        ({"expected_revision": "0" * 64}, "DRAFT_CHANGED"),
        ({"memory_fact_ids": ["invented-fact"]}, "INVALID_FACT_SELECTION"),
    ]:
        with pytest.raises(ApiError) as caught:
            await host.service.apply(task["id"], **payload)
        assert caught.value.data == {"code": code}
    assert len(await host.persona.get_all_personas()) == 1
    assert await host.knowledge.list_kbs() == []
    await host.service.apply(task["id"], memory_fact_ids=[])
    applied = await settled(
        host.service, task["id"], ("completed", "partial", "failed")
    )
    assert applied["outputs"]["memory"]["status"] == "completed"
    assert applied["outputs"]["memory"]["completed"] == 0 and remote.calls == []


@pytest.mark.asyncio
async def test_account_change_pauses_history_and_cannot_be_retried_as_another_employee(
    host,
):
    original = host.employee.collect_initialization_page

    async def change_account(source, cursor=None, *, end_time):
        result = await original(source, cursor, end_time=end_time)
        host.employee.identity["open_id"] = "different-employee"
        return result

    host.employee.collect_initialization_page = change_account
    task = await host.service.start("fixture")
    paused = await settled(host.service, task["id"])
    assert paused["status"] == "paused" and paused["stage"] == "ACCOUNT_CHANGED"
    assert host.model.calls == []
    with pytest.raises(ApiError) as caught:
        await host.service.retry(task["id"])
    assert caught.value.data == {"code": "ACCOUNT_CHANGED"}
    assert await host.knowledge.list_kbs() == []


@pytest.mark.asyncio
async def test_repeated_unchanged_sources_reuse_fixed_analysis_and_keep_draft_identity(
    host,
):
    first = await host.service.start("fixture")
    ready = await settled(host.service, first["id"])
    await host.service.apply(first["id"], memory_fact_ids=[])
    await settled(host.service, first["id"], ("completed", "partial", "failed"))
    calls = len(host.model.calls)
    again = await host.service.start("fixture")
    second = await settled(host.service, again["id"])
    assert second["draft"] == ready["draft"]
    assert len(host.model.calls) == calls


@pytest.mark.asyncio
async def test_cancel_mid_page_retries_the_page_without_counting_it_twice(
    host, monkeypatch
):
    entered, release = threading.Event(), threading.Event()
    replace = module.os.replace
    blocked = False

    def atomic_replace(source, target):
        nonlocal blocked
        if not blocked and ".source-" in str(source):
            blocked = True
            entered.set()
            assert release.wait(5)
        return replace(source, target)

    monkeypatch.setattr(module.os, "replace", atomic_replace)
    task = await host.service.start("fixture")
    assert await asyncio.to_thread(entered.wait, 5)
    cancelling = asyncio.create_task(host.service.cancel(task["id"]))
    await settled(host.service, task["id"], ("cancelled",))
    await asyncio.sleep(0.02)
    release.set()
    await cancelling
    await host.service.retry(task["id"])
    ready = await settled(host.service, task["id"])
    assert ready["status"] == "ready", ready
    assert ready["counts"]["messages"] == {
        "discovered": 3,
        "fetched": 3,
        "skipped": 0,
        "failed": 0,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("select_inference", [False, True])
async def test_reviewed_prompt_and_fact_selection_survive_service_reconstruction(
    host, select_inference
):
    remote = enable_memory(host)
    remote.finish.set()
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    assert ready["review"] is None
    selected = (
        [fact["id"] for fact in ready["draft"]["facts"] if not fact["supported"]]
        if select_inference
        else []
    )
    await host.service.apply(
        task["id"],
        persona_prompt="The owner's reviewed prompt.",
        memory_fact_ids=selected,
    )
    await settled(host.service, task["id"], ("completed", "partial", "failed"))
    await host.service.close()
    rebuilt = VirtualPersonService(host.core, host.db)
    await rebuilt.initialize()
    restored = await rebuilt.task(task["id"])
    assert restored["review"] == {
        "persona_prompt": "The owner's reviewed prompt.",
        "memory_fact_ids": selected,
    }
    assert restored["draft"] == ready["draft"]
    assert not any(key.startswith("_") for key in restored)
    await rebuilt.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "locale,persona_label,kb_label",
    [("zh-CN", "虚拟人", "工作知识库"), ("en-US", "Virtual person", "Work knowledge")],
)
async def test_employee_resources_stay_unique_across_models_and_display_name_changes(
    host, locale, persona_label, kb_label
):
    host.core.astrbot_config["platform_settings"]["locale"] = locale
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    await host.service.apply(task["id"])
    first = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    persona_id = first["outputs"]["persona"]["id"]
    kb_id = first["outputs"]["knowledge_base"]["id"]
    kb = await host.knowledge.get_kb(kb_id)
    for name in (persona_id, kb.kb.kb_name):
        assert "Fixture Employee" in name
    assert persona_label in persona_id
    assert kb_label in kb.kb.kb_name
    original_kb_name = kb.kb.kb_name
    host.employee.identity["name"] = "Renamed Employee"
    host.core.astrbot_config["platform_settings"]["locale"] = "en-US"
    second_model = ModelFixture()
    second_model.provider_config = {"id": "another-model", "enable": True}
    host.core.provider_manager.provider_insts.append(second_model)
    task = await host.service.start("another-model")
    await settled(host.service, task["id"])
    await host.service.apply(task["id"])
    repeated = await settled(
        host.service, task["id"], ("completed", "partial", "failed")
    )
    assert repeated["outputs"]["persona"]["id"] == persona_id
    assert repeated["outputs"]["knowledge_base"]["id"] == kb_id
    assert (await host.knowledge.get_kb(kb_id)).kb.kb_name == original_kb_name
    assert len(await host.persona.get_all_personas()) == 2
