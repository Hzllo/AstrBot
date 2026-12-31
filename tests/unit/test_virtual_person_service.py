"""Virtual-person initialization through its public management boundary."""

import asyncio
import copy
import hashlib
import json
import re
import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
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
from astrbot.core.provider.sources import request_retry
from astrbot.core.umop_config_router import UmopConfigRouter
from astrbot.core.utils.shared_preferences import SharedPreferences
from astrbot.dashboard.responses import ApiError
from astrbot.dashboard.services import virtual_person_analysis as analysis_module
from astrbot.dashboard.services import virtual_person_service as module
from astrbot.dashboard.services.virtual_person_service import VirtualPersonService

# Fixture sources fall inside every task's one-year collection window.
RECENT = (datetime.now(UTC) - timedelta(days=30)).replace(microsecond=0).isoformat()


def material(source_id, text, *, sender="employee", automation=False, kind="messages"):
    return {
        "source_id": source_id,
        "kind": kind,
        "title": source_id,
        "text": text,
        "url": "https://example.com/source",
        "created_at": RECENT,
        "modified_at": None,
        "sender_id": sender,
        "owner_authored": True,
        "automation": automation,
    }


def page(items=(), *, cursor=None, issues=(), skipped=0, failed=0, stats=None):
    return {
        "items": list(items),
        "next_cursor": cursor,
        "issues": list(issues),
        "discovered": len(items) + skipped + failed,
        "skipped": skipped,
        "failed": failed,
        "stats": stats or {},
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
        self.start_times = []
        self.block = None

    async def initialization_identity(self):
        return copy.deepcopy(self.identity)

    async def collect_initialization_page(
        self, source, cursor=None, *, start_time, end_time
    ):
        self.start_times.append(start_time)
        self.end_times.append(end_time)
        self.calls.append((source, copy.deepcopy(cursor)))
        if self.block is not None:
            await self.block.wait()
        return copy.deepcopy(self.pages[source][(cursor or {}).get("page", 0)])


def transcript_lines(prompt):
    """Read a compact transcript's numbered lines the way the model sees them."""
    result = []
    for match in re.finditer(
        r"^#(\d+)( \(上文\))?(?: \[[^\]]*\])? ?([^\n]*)", prompt, re.MULTILINE
    ):
        speaker, _, text = match[3].partition(": ")
        result.append(
            {
                "ref": int(match[1]),
                "context": bool(match[2]),
                "owner": speaker == "我",
                "automation": speaker.endswith("(自动)"),
                "text": text if speaker else "",
            }
        )
    return result


def fixture_model_value(system_prompt, prompt):
    if system_prompt.startswith(analysis_module.TOPIC_PROMPT):
        points = json.loads(prompt)["points"]
        return {
            "title": points[0]["topic"],
            "scope": "",
            "points": [
                {
                    "text": point["text"],
                    "input_ids": [point["id"]],
                    "as_of": point["as_of"],
                    "status": point["status"],
                }
                for point in points
            ],
        }
    if system_prompt.startswith(analysis_module.CATEGORY_PROMPT):
        numbers = [int(line.partition(".")[0]) for line in prompt.splitlines()]
        return {"categories": [{"name": "Fixture category", "topics": numbers}]}
    if system_prompt.startswith(analysis_module.RELATION_PROMPT):
        notes = json.loads(prompt)["notes"]
        return {key: notes[0][key] for key in ("role", "topics", "tone")}
    if system_prompt.startswith(analysis_module.PERSONA_PROMPT):
        sample = json.loads(prompt)["samples"][0]
        quote = sample["text"][:80]
        if "." in quote:
            quote = quote.partition(".")[0] + "."
        return {
            "who": "Fixture Employee, fixture work",
            "personality": ["Direct", "Calm", "Careful"],
            "reply": {
                "length": "Short replies.",
                "tone": "Plain wording.",
                "address": "Uses names.",
                "group_private": "Shorter in groups.",
                "uncertain": "Confirms first.",
            },
            "examples": [
                {
                    "situation": "Reply",
                    "sample": sample["id"],
                    "quote": quote,
                }
            ],
        }
    assert system_prompt.startswith(analysis_module.EXTRACTION_PROMPT)
    result = {kind: [] for kind in analysis_module.KINDS}
    lines = transcript_lines(prompt)
    if lines:
        result["knowledge"] = [
            {
                "topic": "Fixture work handbook",
                "text": "Confirm fixture work using concise, clear replies.",
                "refs": [line["ref"] for line in lines],
                "as_of": None,
                "status": "current",
            }
        ]
    own = next(
        (line for line in lines if line["owner"] and not line["automation"]), None
    )
    if own is not None:
        reference = [own["ref"]]
        result["profile"] = [
            {
                "text": "Fixture work",
                "refs": reference,
                "as_of": None,
                "status": "current",
            }
        ]
        result["memories"] = [
            {
                "text": "Prefers concise replies",
                "refs": reference,
                "as_of": None,
                "status": "current",
            },
            {
                "text": "May prefer brief status reports",
                "refs": reference,
                "as_of": None,
                "status": "uncertain",
            },
        ]
    return result


def extraction_calls(calls):
    return [
        call
        for call in calls
        if call["system_prompt"].startswith(analysis_module.EXTRACTION_PROMPT)
    ]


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
                fixture_model_value(kwargs["system_prompt"], kwargs["prompt"])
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
    """Serve the official session API from the fixture's operation vocabulary."""
    remote = MemoryFixture()
    manager = MemoryManager(
        SimpleNamespace(), host.acm, host.core.provider_manager, host.db
    )
    pending = {}

    async def handle(request):
        _, sid, *rest = request.url.path.removeprefix("/api/v1/").split("/")
        body = json.loads(request.content or b"{}")
        if rest == ["messages", "batch"]:
            pending.setdefault(sid, []).extend(
                {
                    "source_id": message["source_message_ids"][0],
                    "role": message["role"],
                    "parts": message["parts"],
                    "created_at": message["created_at"],
                }
                for message in body["messages"]
            )
            return httpx.Response(200, json={"status": "ok", "result": {}})
        if rest == ["commit"]:
            operation = "ingest_turn"
            arguments = {"session_id": sid, "messages": pending.pop(sid, [])}
        elif rest[-1] == "retry":
            operation = "tasks.retry"
            arguments = {
                "session_id": sid,
                "archive_id": rest[1],
                "messages_sha256": body["expected_messages_sha256"],
            }
        else:
            operation = "sessions.archive"
            arguments = {"session_id": sid, "archive_id": rest[1]}
        result = await remote.call_tool_with_reconnect(
            "haulbot_manage", {"operation": operation, "arguments": arguments}, None
        )
        if result.isError:
            error = {"code": "INVALID_ARGUMENT", "message": "rejected"}
            return httpx.Response(400, json={"status": "error", "error": error})
        return httpx.Response(
            200,
            json={"status": "ok", "result": json.loads(result.content[0].text)},
        )

    manager._state = "ready"
    manager._identity = {
        "userId": "tms-user",
        "endpoint": "http://memory.test",
        "account": "fixture-account",
        "ovUserId": "owner",
        "apiKey": "k",
    }
    manager._http = httpx.AsyncClient(
        transport=httpx.MockTransport(handle), base_url="http://memory.test"
    )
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
        # Equal texts share a direction; different texts are nearly orthogonal.
        return [
            [
                byte - 127.5
                for part in range(8)
                for byte in hashlib.sha512(f"{part}:{text}".encode()).digest()
            ]
            for text in texts
        ]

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
    memory = SimpleNamespace(status=lambda: {"state": "no_identity"})
    reloads = []

    async def reload_pipeline_scheduler(conf_id):
        # Record which routes existed when a profile's pipeline was (re)built.
        reloads.append((conf_id, dict(router.umop_to_conf_id)))

    core = SimpleNamespace(
        astrbot_config=config,
        astrbot_config_mgr=acm,
        persona_mgr=persona,
        kb_manager=knowledge,
        provider_manager=providers,
        memory_manager=memory,
        reload_pipeline_scheduler=reload_pipeline_scheduler,
        pipeline_scheduler_mapping={},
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
        reloads=reloads,
    )
    await service.close()
    await knowledge.terminate()
    await prefs.close()


async def settled(
    service,
    task_id,
    statuses=("ready", "completed", "partial", "failed", "paused", "cancelled"),
    *,
    timeout=10,
):
    async with asyncio.timeout(timeout):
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
    assert (
        host.acm.default_conf["agent"]["config"]["model"]
        == baseline["agent"]["config"]["model"]
    )
    assert (
        host.acm.default_conf["agent"]["config"]["persona"]["persona_id"]
        == result["outputs"]["persona"]["id"]
    )
    assert host.acm.default_conf["kb_names"] == ["handbook", "我的知识库", "官方知识库"]
    saved = json.loads((host.root / "profile.json").read_text(encoding="utf-8-sig"))
    assert saved["kb_names"] == host.acm.default_conf["kb_names"]
    assert saved["agent"]["config"]["persona"]["persona_id"] == "我的人格"
    assert await host.db.get_preferences(scope="umo", key="config_binding") == bindings
    assert "binding" not in result["stage"]


@pytest.mark.asyncio
@pytest.mark.parametrize("apply_to_employee", [True, False])
async def test_saving_can_apply_results_to_the_employee_bot_only(
    host, apply_to_employee
):
    host.core.astrbot_config["platform"].append(
        {"id": "other-bot", "name": "Other Bot", "type": "aiocqhttp"}
    )
    baseline = copy.deepcopy(dict(host.acm.default_conf))
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    await host.service.apply(
        task["id"], memory_fact_ids=[], apply_to_employee=apply_to_employee
    )
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    if not apply_to_employee:
        assert dict(host.acm.default_conf) == baseline
    else:
        assert (
            host.acm.default_conf["agent"]["config"]["model"]
            == baseline["agent"]["config"]["model"]
        )
    assert host.acm.ucr.get_conf_id_for_umop("other-bot:GroupMessage:x") is None
    routed = host.acm.ucr.get_conf_id_for_umop("employee-bot:GroupMessage:x")
    if not apply_to_employee:
        assert routed is None and "employee_profiles" not in result
        return
    assert result["employee_profiles"] == ["default"]
    assert routed is None
    profile = host.acm.default_conf
    persona_id = result["outputs"]["persona"]["id"]
    kb = await host.knowledge.get_kb(result["outputs"]["knowledge_base"]["id"])
    assert profile["agent"]["config"]["persona"]["persona_id"] == persona_id
    assert profile["kb_names"] == ["handbook", kb.kb.kb_name, "官方知识库"]
    assert profile["agent"]["config"]["model"] == baseline["agent"]["config"]["model"]
    # A second save updates the same default profile without creating a route.
    repeated = await host.service.start("fixture")
    await settled(host.service, repeated["id"])
    await host.service.apply(repeated["id"], memory_fact_ids=[])
    await settled(host.service, repeated["id"], ("completed", "partial", "failed"))
    assert host.acm.ucr.get_conf_id_for_umop("employee-bot:GroupMessage:x") is None
    assert host.acm.default_conf["kb_names"] == [
        "handbook",
        kb.kb.kb_name,
        "官方知识库",
    ]


@pytest.mark.asyncio
async def test_binding_merges_existing_libraries_without_duplicates(host):
    await host.knowledge.create_kb(
        "官方知识库", embedding_provider_id="haulbot_local_embedding"
    )
    profile = host.acm.default_conf
    profile["kb_names"] = ["官方知识库", "handbook", "handbook"]
    result = await applied(host)
    assert result["employee_profiles"] == ["default"]
    assert profile["kb_names"] == ["官方知识库", "handbook", "我的知识库"]
    assert host.reloads == [("default", {})]


@pytest.mark.asyncio
async def test_binding_skips_unrelated_library_with_the_official_name(host):
    manual = await host.knowledge.create_kb(
        "官方知识库", embedding_provider_id="haulbot_local_embedding"
    )
    manual.kb.embedding_provider_id = "other"
    await applied(host)
    assert host.acm.default_conf["kb_names"] == ["handbook", "我的知识库"]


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
    previous_hashes = {
        note["_input_hash"] for note in record["_analysis"] if note is not None
    }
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
        note["_input_hash"] for note in record["_analysis"] if note is not None
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("interruption", ["failure", "cancel"])
async def test_approved_curation_defers_outputs_and_retries_saved_materials(
    host, monkeypatch, interruption
):
    remote = enable_memory(host)
    remote.finish.set()
    host.model.block = asyncio.Event()
    original_model = host.model.text_chat
    embedding = await host.core.provider_manager.get_provider_by_id(
        "haulbot_local_embedding"
    )
    original_embed = embedding.get_embeddings_batch
    embedding_calls = 0
    fail = interruption == "failure"

    async def embed(texts, **kwargs):
        nonlocal embedding_calls
        embedding_calls += 1
        return await original_embed(texts, **kwargs)

    async def summarize(**kwargs):
        response = await original_model(**kwargs)
        if fail:
            response.completion_text = "invalid-json"
        return response

    monkeypatch.setattr(embedding, "get_embeddings_batch", embed)
    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    try:
        await asyncio.wait_for(host.model.started.wait(), 5)
        await host.service.use_collected(task["id"], "fixture")
        pending = await host.service.task(task["id"])
        assert pending["draft"] is None
        assert not await host.knowledge.list_kbs()
        assert embedding_calls == 0 and not remote.calls
        assert len(await host.persona.get_all_personas()) == 1
        assert pending["progress"]["knowledge_base"]["completed"] == 0
        assert pending["progress"]["knowledge_base"]["total"] is None
        collection_calls = copy.deepcopy(host.employee.calls)
        if interruption == "failure":
            host.model.block.set()
            stopped = await settled(host.service, task["id"], ("failed",))
            assert stopped["stage"] == "NO_VALID_ANALYSIS"
        else:
            stopped = await host.service.cancel(task["id"])
            assert stopped["status"] == "cancelled"
        assert not await host.knowledge.list_kbs()
        assert all(
            output["status"] != "processing" for output in stopped["outputs"].values()
        )
        fail = False
        host.model.block.set()
        await host.service.retry(task["id"])
        result = await settled(
            host.service, task["id"], ("completed", "partial", "failed")
        )
        assert all(
            output["status"] == "completed" for output in result["outputs"].values()
        ), result
        assert embedding_calls > 0 and host.employee.calls == collection_calls
        kb = await host.knowledge.get_kb(result["outputs"]["knowledge_base"]["id"])
        documents = await kb.list_documents()
        assert (
            len(documents) == 1
            and documents[0].doc_name == "Fixture category｜Fixture work handbook.md"
        )
        text = "\n".join(
            chunk["content"]
            for chunk in await kb.get_chunks_by_doc_id(documents[0].doc_id)
        )
        assert "Confirm fixture work" in text
        assert "An automated sample" not in text and "token=" not in text
    finally:
        host.model.block.set()


@pytest.mark.asyncio
async def test_curated_topics_use_bounded_batches_after_the_shared_analysis(
    host, monkeypatch
):
    monkeypatch.setattr(analysis_module, "ANALYSIS_CHARS", 4000)
    count = 65
    host.employee.pages["messages"] = [
        page(
            [
                material(f"messages:bulk-{index}", f"Raw context {index} retained.")
                for index in range(count)
            ]
        )
    ]
    host.employee.pages["documents"] = [page()]
    bulk = []
    owner_writes = 0
    upload = kb_mgr.KBHelper.upload_documents
    persist = host.db.insert_preference_or_update

    async def summarize(**kwargs):
        value = fixture_model_value(kwargs["system_prompt"], kwargs["prompt"])
        if is_extraction(kwargs):
            value["knowledge"] = [
                {
                    "topic": "Dispatch procedure " + line["text"].split()[2],
                    "text": f"Validate assignment {line['text'].split()[2]}.",
                    "refs": [line["ref"]],
                    "as_of": None,
                    "status": "current",
                }
                for line in fresh_lines(kwargs)
            ]
        return LLMResponse(role="assistant", completion_text=json.dumps(value))

    async def upload_documents(kb, documents, **kwargs):
        bulk.append(copy.deepcopy(documents))
        return await upload(kb, documents, **kwargs)

    async def save(scope, scope_id, key, value):
        nonlocal owner_writes
        if scope == "virtual_person" and key == "owner":
            owner_writes += 1
        return await persist(scope, scope_id, key, value)

    host.model.text_chat = summarize
    monkeypatch.setattr(kb_mgr.KBHelper, "upload_documents", upload_documents)
    monkeypatch.setattr(host.db, "insert_preference_or_update", save)
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    assert ready["status"] == "ready", ready
    assert len(ready["draft"]["knowledge"]) == count
    assert not bulk and not await host.knowledge.list_kbs()
    await host.service.use_collected(task["id"], "fixture")
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["outputs"]["knowledge_base"]["status"] == "completed", result
    assert [len(batch) for batch in bulk] == [32, 32, 1]
    assert all(
        sum(len(chunk) for document in batch for chunk in document["pre_chunked_text"])
        <= 262144
        for batch in bulk
    )
    ids = {document["doc_id"] for batch in bulk for document in batch}
    kb = await host.knowledge.get_kb(result["outputs"]["knowledge_base"]["id"])
    assert len(ids) == count
    assert {document.doc_id for document in await kb.list_documents()} == ids
    assert all(
        document.doc_name.startswith("Fixture category｜Dispatch procedure ")
        for document in await kb.list_documents()
    )
    assert result["progress"]["knowledge_base"] == {
        "completed": count,
        "total": count,
        "failed": 0,
    }
    assert owner_writes <= 10 + 3 * len(bulk)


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
        "memory": {"state": "no_identity"},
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
    assert {fact["supported"] for fact in ready["draft"]["facts"]} == {True, False}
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
async def test_concurrent_sources_checkpoint_all_inflight_pages_before_use_collected(
    host,
):
    remote = enable_memory(host)
    remote.finish.set()
    sources = ("messages", "documents", "meetings")
    host.employee.pages = {
        source: [
            page(
                [
                    material(
                        f"{source}:{index}", "Synthetic source evidence", kind=source
                    )
                ],
                cursor={"page": index + 1},
            )
            for index in range(3)
        ]
        for source in sources
    }
    entered = [asyncio.Event(), asyncio.Event()]
    release = [asyncio.Event(), asyncio.Event()]
    arrivals, active, calls = [set(), set()], set(), []
    original = host.employee.collect_initialization_page

    async def fetch(source, cursor=None, *, start_time, end_time):
        index = (cursor or {}).get("page", 0)
        assert index < 2, "A new page started after use-collected approval"
        assert source not in active, "Pagination within one source must stay sequential"
        active.add(source)
        arrivals[index].add(source)
        calls.append((source, index))
        if len(arrivals[index]) == 3:
            entered[index].set()
        try:
            await release[index].wait()
            return await original(
                source, cursor, start_time=start_time, end_time=end_time
            )
        finally:
            active.remove(source)

    async def summarize(**kwargs):
        return bounded_analysis_response(kwargs)

    host.employee.collect_initialization_page = fetch
    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    approving = None
    try:
        await asyncio.wait_for(entered[0].wait(), 5)
        assert active == set(sources)
        release[0].set()
        await asyncio.wait_for(entered[1].wait(), 5)
        approving = asyncio.create_task(
            host.service.use_collected(task["id"], "fixture")
        )
        async with asyncio.timeout(5):
            while True:
                if (await host.service.task(task["id"]))["use_collected"]:
                    break
                await asyncio.sleep(0.01)
        release[1].set()
        await asyncio.wait_for(approving, 5)
        result = await settled(
            host.service, task["id"], ("completed", "partial", "failed")
        )
        assert all(
            output["status"] == "completed" for output in result["outputs"].values()
        ), result
        assert not active and sorted(calls) == sorted(
            (source, index) for source in sources for index in range(2)
        )
        record = host.service._tasks[task["id"]]
        assert set(record["_materials"]) == {
            f"{source}:{index}" for source in sources for index in range(2)
        }
        stored = (
            await host.db.get_preference("virtual_person", task["id"], "task")
        ).value
        assert stored["_materials"] == record["_materials"]
        assert all(result["counts"][source]["fetched"] == 2 for source in sources)
    finally:
        for event in release:
            event.set()
        if approving is not None:
            await asyncio.gather(approving, return_exceptions=True)


@pytest.mark.asyncio
async def test_public_progress_exposes_unknown_totals_and_completed_work(host):
    remote = enable_memory(host)
    remote.finish.set()
    host.employee.block = asyncio.Event()
    host.model.block = asyncio.Event()
    task = await host.service.start("fixture")
    try:
        collecting = await host.service.task(task["id"])
        assert json.loads(json.dumps(collecting))["progress"] == {
            name: {"completed": 0, "total": None, "failed": 0}
            for name in ("analysis", "merge", "knowledge_base", "memory")
        }
        host.employee.block.set()
        await asyncio.wait_for(host.model.started.wait(), 5)
        analyzing = await host.service.task(task["id"])
        assert analyzing["progress"]["analysis"] == {
            "completed": 0,
            "total": 1,
            "failed": 0,
        }
        assert analyzing["progress"]["merge"] == {
            "completed": 0,
            "total": None,
            "failed": 0,
        }
        host.model.block.set()
        ready = await settled(host.service, task["id"])
        assert ready["progress"]["analysis"] == {
            "completed": 1,
            "total": 1,
            "failed": 0,
        }
        assert ready["progress"]["knowledge_base"] == {
            "completed": 0,
            "total": 1,
            "failed": 0,
        }
        assert ready["progress"]["memory"] == {
            "completed": 0,
            "total": None,
            "failed": 0,
        }
        await host.service.use_collected(task["id"], "fixture")
        applied = await settled(
            host.service, task["id"], ("completed", "partial", "failed")
        )
        assert applied["progress"]["knowledge_base"] == {
            "completed": 1,
            "total": 1,
            "failed": 0,
        }
        assert applied["progress"]["memory"] == {
            "completed": 1,
            "total": 1,
            "failed": 0,
        }
        for snapshot in (collecting, analyzing, ready, applied):
            for progress in snapshot["progress"].values():
                assert (
                    isinstance(progress["completed"], int)
                    and progress["completed"] >= 0
                )
                assert (
                    progress["total"] is None
                    or 0 <= progress["completed"] <= progress["total"]
                )
    finally:
        host.employee.block.set()
        host.model.block.set()


@pytest.mark.asyncio
async def test_collection_logs_numeric_statistics_and_continues_to_analysis(
    host, monkeypatch
):
    lines = []
    monkeypatch.setattr(
        module.logger, "info", lambda message, *args: lines.append(message % args)
    )
    stale = material("messages:stale", "Fixture stale body")
    stale["created_at"] = "2000-01-01T00:00:00+00:00"
    named = material("messages:named", "Fixture named body", sender="peer")
    named.update(
        chat_type="group", chat_name="Fixture Room", sender_name="Fixture Peer"
    )
    private = material("messages:private", "Fixture private body", sender="peer")
    private.update(chat_type="p2p", peer_id="ou_fixture_peer")
    host.employee.pages["messages"][1]["items"] += [stale, named, private]
    host.employee.pages["documents"] = [
        page(
            issues=[
                {"code": "OUTSIDE_WINDOW", "count": 2},
                {"code": "DOCUMENT_UNDATED", "count": 1},
            ],
            skipped=3,
            stats={
                "documents_search_dated": 3,
                "documents_search_outside_window": 1,
                "documents_drive_shortcut_target_time": 2,
                "documents_drive_shortcut_target_unavailable": 1,
                "documents_wiki_dated": 1,
                "documents_wiki_outside_window": 1,
                "documents_wiki_undated": 1,
                "Bad key!": 9,
            },
        )
    ]
    host.employee.pages["meetings"] = [
        page(stats={"meetings_vc_search_SOURCE_UNAVAILABLE": 2})
    ]

    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])

    # Collection diagnostics never stop the task: analysis follows directly.
    assert ready["status"] == "ready" and host.model.calls
    assert "collect_only" not in ready and "collection_stats" not in ready
    [line] = [line for line in lines if line.startswith("VP_COLLECTION_STATS ")]
    stats = json.loads(line.split(" stats=", 1)[1])
    assert stats["sources"] == {"messages": 5, "documents": 0, "meetings": 0}
    assert stats["outside_window"] == {
        "archived_dropped": {"messages": 1, "documents": 0, "meetings": 0},
        "documents_skipped": 2,
        "documents_undated": 1,
    }
    assert stats["document_times"]["drive"]["shortcut_target_time"] == 2
    assert stats["document_times"]["drive"]["shortcut_target_unavailable"] == 1
    assert stats["document_times"]["wiki"] == {
        "dated": 1,
        "undated": 1,
        "outside_window": 1,
        "shortcut_target_time": 0,
        "shortcut_target_unavailable": 0,
    }
    assert stats["chat"]["group"] == 1 and stats["chat"]["p2p"] == 1
    assert stats["coverage"]["chat_name_in_group"] == 1.0
    assert stats["coverage"]["peer_id_in_p2p"] == 1.0
    messages = stats["progress"]["messages"]
    # The out-of-window message the source still returned is the earliest seen.
    assert messages["pages"] == 2 and messages["earliest_after_start_minutes"] < 0
    assert stats["progress"]["meetings"]["errors"] == {
        "meetings_vc_search_SOURCE_UNAVAILABLE": 2
    }
    assert stats["extraction_windows"] >= 1
    assert stats["counts"]["documents"]["skipped"] == 3
    for secret in ("Fixture", "fixture-secret", "concise", "messages:", "ou_", "干跑"):
        assert secret not in line
    assert not any("DRY_RUN" in line for line in lines)
    assert ready["window"] == {
        "start": host.service._tasks[task["id"]]["start_time"],
        "end": host.service._tasks[task["id"]]["created_at"],
        "documents_outside_window": 2,
        "documents_undated": 1,
    }


def test_documents_keep_only_the_lower_window_bound():
    record = {
        "start_time": "2025-01-01T00:00:00+00:00",
        "created_at": "2026-01-01T00:00:00+00:00",
    }
    edited_later = material("documents:later", "Body", kind="documents")
    edited_later.update(modified_at="2026-02-01T00:00:00+00:00")
    message_later = material("messages:later", "Body")
    message_later.update(created_at="2026-02-01T00:00:00+00:00")
    edited_before = {**edited_later, "modified_at": "2024-12-31T23:59:00+00:00"}

    assert module._in_window(edited_later, record)
    assert not module._in_window(message_later, record)
    assert not module._in_window(edited_before, record)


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

    async def fetch(source, cursor=None, *, start_time, end_time):
        if source == "messages" and cursor == {"page": 1}:
            entered.set()
            await release.wait()
        return await original(source, cursor, start_time=start_time, end_time=end_time)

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
    assert [call for call in host.employee.calls if call[0] == "messages"] == [
        ("messages", None),
        ("messages", {"page": 1}),
    ]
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
    original_page = host.employee.collect_initialization_page
    entered, release = asyncio.Event(), asyncio.Event()
    collector = None

    async def fetch(source, cursor=None, *, start_time, end_time):
        nonlocal collector
        if source == "messages" and cursor is None:
            collector = asyncio.current_task()
        return await original_page(
            source, cursor, start_time=start_time, end_time=end_time
        )

    async def identity():
        if asyncio.current_task() is collector:
            entered.set()
            await release.wait()
        return await original()

    host.employee.collect_initialization_page = fetch
    host.employee.initialization_identity = identity
    task = await host.service.start("fixture")
    await asyncio.wait_for(entered.wait(), 5)
    await host.service.use_collected(task["id"], "fixture")
    release.set()
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["status"] == "partial", result
    assert [call for call in host.employee.calls if call[0] == "messages"] == [
        ("messages", None)
    ]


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

    async def fetch(source, cursor=None, *, start_time, end_time):
        if source == "messages" and cursor == {"page": 1}:
            entered.set()
            await asyncio.Event().wait()
        return await original(source, cursor, start_time=start_time, end_time=end_time)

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
    record.update(draft=None, _analysis=[], _merges={}, status="failed")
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
    record.update(status="ready", stage="ready", use_collected=True)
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

    async def fetch(source, cursor=None, *, start_time, end_time):
        if cursor == {"page": 1}:
            page_entered.set()
            await page_release.wait()
        return await original_page(
            source, cursor, start_time=start_time, end_time=end_time
        )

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
    collection_calls = copy.deepcopy(host.employee.calls)
    await host.service.close()
    resumed = VirtualPersonService(host.core, host.db)
    try:
        await resumed.initialize()
        await asyncio.sleep(0.01)
        assert (await resumed.task(task["id"]))["status"] == "failed"
        assert host.employee.calls == collection_calls
        await resumed.use_collected(task["id"], "fixture")
        result = await settled(resumed, task["id"], ("completed", "partial", "failed"))
        assert result["status"] == "partial", result
        assert host.employee.calls == collection_calls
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

    async def blocked(source, cursor=None, *, start_time, end_time):
        if source == "messages" and cursor == {"page": 1}:
            entered.set()
            await asyncio.Event().wait()
        return await collect(source, cursor, start_time=start_time, end_time=end_time)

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
    assert len(await kb.list_documents()) == 1
    assert "fixture-secret" not in str(
        [await kb.get_chunks_by_doc_id(doc.doc_id) for doc in await kb.list_documents()]
    )
    assert (
        host.acm.default_conf["agent"]["config"]["model"]
        == baseline["agent"]["config"]["model"]
    )
    assert (
        host.acm.default_conf["agent"]["config"]["persona"]["persona_id"]
        == created.persona_id
    )
    original = await host.persona.get_persona("default")
    assert original.tools == tools and original.skills == skills
    assert original.custom_error_message == "Manual error"
    assert (
        host.acm.get_conf(umo)["agent"]["config"]["persona"]["persona_id"] == "default"
    )
    assert result["outputs"]["memory"]["status"] == "unavailable"
    assert result["outputs"]["memory"]["error"] == "MEMORY_NOT_ENABLED"
    assert host.core.memory_manager.status()["state"] == "no_identity"
    await host.service.apply(task["id"])
    repeated = await settled(
        host.service, task["id"], ("completed", "partial", "failed")
    )
    assert repeated["outputs"]["persona"]["id"] == created.persona_id
    assert len(await kb.list_documents()) == 1
    assert len(await host.persona.get_all_personas()) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("failed_branch", [None, "persona", "knowledge_base", "memory"])
async def test_output_branches_enter_together_and_retry_only_the_failed_branch(
    host, monkeypatch, failed_branch
):
    remote = enable_memory(host)
    remote.finish.set()
    arrivals, calls = set(), {"persona": 0, "knowledge_base": 0, "memory": 0}
    entered, release = asyncio.Event(), asyncio.Event()
    fail = failed_branch

    async def boundary(branch, operation, *args, **kwargs):
        calls[branch] += 1
        arrivals.add(branch)
        if len(arrivals) == 3:
            entered.set()
        await release.wait()
        if fail == branch:
            raise ValueError("Synthetic permanent output failure")
        return await operation(*args, **kwargs)

    create_persona = host.persona.create_persona
    create_kb = host.knowledge.create_kb
    call = remote.call_tool_with_reconnect

    async def persona(**kwargs):
        return await boundary("persona", create_persona, **kwargs)

    async def knowledge(**kwargs):
        return await boundary("knowledge_base", create_kb, **kwargs)

    async def memory(name, arguments, timeout):
        if arguments["operation"] == "ingest_turn":
            return await boundary("memory", call, name, arguments, timeout)
        return await call(name, arguments, timeout)

    monkeypatch.setattr(host.persona, "create_persona", persona)
    monkeypatch.setattr(host.knowledge, "create_kb", knowledge)
    monkeypatch.setattr(remote, "call_tool_with_reconnect", memory)
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    try:
        await host.service.use_collected(task["id"], "fixture")
        await asyncio.wait_for(entered.wait(), 5)
        assert calls == {"persona": 1, "knowledge_base": 1, "memory": 1}
    finally:
        release.set()
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["status"] == "partial", result
    for branch, output in result["outputs"].items():
        assert output["status"] == ("failed" if branch == fail else "completed")
    if failed_branch is not None:
        before = dict(calls)
        fail = None
        await host.service.retry(task["id"])
        result = await settled(
            host.service, task["id"], ("completed", "partial", "failed")
        )
        assert all(
            output["status"] == "completed" for output in result["outputs"].values()
        )
        assert calls == {
            branch: amount + (branch == failed_branch)
            for branch, amount in before.items()
        }
    assert len(await host.persona.get_all_personas()) == 2
    kb = await host.knowledge.get_kb(result["outputs"]["knowledge_base"]["id"])
    assert len(await kb.list_documents()) == 1 and len(remote.sources) == 1
    assert result["progress"]["knowledge_base"] == {
        "completed": 1,
        "total": 1,
        "failed": 0,
    }
    assert result["progress"]["memory"] == {"completed": 1, "total": 1, "failed": 0}


@pytest.mark.asyncio
async def test_retry_waits_for_a_collected_terminal_checkpoint(host, monkeypatch):
    remote = enable_memory(host)
    remote.finish.set()
    create_kb = host.knowledge.create_kb
    persist = host.db.insert_preference_or_update
    entered, release = asyncio.Event(), asyncio.Event()
    fail, held = True, False

    async def create(**kwargs):
        if fail:
            raise ValueError("Synthetic knowledge creation failure")
        return await create_kb(**kwargs)

    async def save(scope, scope_id, key, value):
        nonlocal held
        if (
            scope == "virtual_person"
            and key == "task"
            and value["status"] == "partial"
            and value["outputs"]["knowledge_base"]["status"] == "failed"
            and not held
        ):
            held = True
            entered.set()
            await release.wait()
        return await persist(scope, scope_id, key, value)

    monkeypatch.setattr(host.knowledge, "create_kb", create)
    monkeypatch.setattr(host.db, "insert_preference_or_update", save)
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    retrying = None
    try:
        await host.service.use_collected(task["id"], "fixture")
        await asyncio.wait_for(entered.wait(), 5)
        partial = await host.service.task(task["id"])
        assert partial["status"] == "partial" and partial["can_retry"]
        fail = False
        retrying = asyncio.create_task(host.service.retry(task["id"]))
        done, _ = await asyncio.wait([retrying], timeout=0.05)
        assert not done, "A retry must wait for the terminal checkpoint to finish"
        release.set()
        await asyncio.wait_for(retrying, 5)
        result = await settled(
            host.service, task["id"], ("completed", "partial", "failed")
        )
        assert all(
            output["status"] == "completed" for output in result["outputs"].values()
        ), result
    finally:
        release.set()
        if retrying is not None:
            await asyncio.gather(retrying, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("interruption", ["cancel", "account_change"])
async def test_stopping_output_work_drains_all_three_branches(
    host, monkeypatch, interruption
):
    remote = enable_memory(host)
    entered, release = asyncio.Event(), asyncio.Event()
    memory_release = asyncio.Event()
    others_stopped = asyncio.Event()
    active, arrived = set(), set()

    async def boundary(branch):
        active.add(branch)
        arrived.add(branch)
        if len(arrived) == 3:
            entered.set()
        try:
            await (memory_release if branch == "memory" else release).wait()
        finally:
            active.remove(branch)
            if branch != "persona" and not active.intersection(
                {"knowledge_base", "memory"}
            ):
                others_stopped.set()

    async def persona(**kwargs):
        await boundary("persona")

    async def knowledge(**kwargs):
        await boundary("knowledge_base")

    call = remote.call_tool_with_reconnect

    async def memory(name, arguments, timeout):
        if arguments["operation"] == "ingest_turn":
            await boundary("memory")
        return await call(name, arguments, timeout)

    monkeypatch.setattr(host.persona, "create_persona", persona)
    monkeypatch.setattr(host.knowledge, "create_kb", knowledge)
    monkeypatch.setattr(remote, "call_tool_with_reconnect", memory)
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    stopping = None
    try:
        await host.service.use_collected(task["id"], "fixture")
        await asyncio.wait_for(entered.wait(), 5)
        if interruption == "cancel":
            stopping = asyncio.create_task(host.service.cancel(task["id"]))
        else:
            host.employee.identity["open_id"] = "different-employee"
            memory_release.set()
            stopping = asyncio.create_task(
                settled(host.service, task["id"], ("paused", "failed"))
            )
        await asyncio.wait_for(others_stopped.wait(), 5)
        assert active == {"persona"} and not stopping.done()
        release.set()
        stopped = await asyncio.wait_for(stopping, 5)
        if interruption == "cancel":
            assert stopped["status"] == "cancelled"
            assert not remote.calls
        else:
            assert (
                stopped["status"] == "paused" and stopped["stage"] == "ACCOUNT_CHANGED"
            )
            assert len(remote.calls) == 1
        assert not active and len(arrived) == 3
        assert len(await host.persona.get_all_personas()) == 1
        assert not await host.knowledge.list_kbs()
    finally:
        release.set()
        memory_release.set()
        if stopping is not None:
            await asyncio.gather(stopping, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("facts_per_analysis, padding", [(50, 0), (5, 1900)])
async def test_memory_batches_use_two_bounded_calls(
    host, monkeypatch, facts_per_analysis, padding
):
    monkeypatch.setattr(analysis_module, "ANALYSIS_CHARS", 18000)
    host.employee.pages["messages"] = [
        page(
            [
                material(f"messages:facts-{index}", str(index) * 6000)
                for index in range(6)
            ]
        )
    ]
    host.employee.pages["documents"] = [page()]
    remote = enable_memory(host)
    remote.finish.set()
    call = remote.call_tool_with_reconnect
    entered, release = asyncio.Event(), asyncio.Event()
    active = maximum = submissions = 0

    async def summarize(**kwargs):
        response = bounded_analysis_response(kwargs)
        if not is_extraction(kwargs):
            return response
        line = fresh_lines(kwargs)[0]
        value = json.loads(response.completion_text)
        value["memories"] = [
            {
                "text": f"Synthetic fact {line['text'][0]}:{index}" + "x" * padding,
                "refs": [line["ref"]],
                "as_of": None,
                "status": "current",
            }
            for index in range(facts_per_analysis)
        ]
        response.completion_text = json.dumps(value)
        return response

    async def memory(name, arguments, timeout):
        nonlocal active, maximum, submissions
        if arguments["operation"] != "ingest_turn":
            return await call(name, arguments, timeout)
        submissions += 1
        active += 1
        maximum = max(maximum, active)
        if active == 2:
            entered.set()
        try:
            await release.wait()
            return await call(name, arguments, timeout)
        finally:
            active -= 1

    host.model.text_chat = summarize
    remote.call_tool_with_reconnect = memory
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    assert ready["status"] == "ready", ready
    fact_count = 3 * facts_per_analysis
    assert len(ready["draft"]["facts"]) == fact_count
    try:
        await host.service.use_collected(task["id"], "fixture")
        await asyncio.wait_for(entered.wait(), 5)
        assert submissions == 2
    finally:
        release.set()
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["outputs"]["memory"]["status"] == "completed", result
    batches = host.service._tasks[task["id"]]["_application"]["memory"]
    assert submissions == len(batches) >= 2 and maximum == 2 and active == 0
    if facts_per_analysis == 50:
        assert len(batches) >= 3
    assert all(len(batch["arguments"]["messages"]) <= 50 for batch in batches)
    assert all(
        sum(
            len(json.dumps(message, ensure_ascii=False))
            for message in batch["arguments"]["messages"]
        )
        <= 24000
        for batch in batches
    )
    assert len(remote.sources) == fact_count
    assert result["progress"]["memory"] == {
        "completed": fact_count,
        "total": fact_count,
        "failed": 0,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status_code, recover, attempts",
    [
        (None, True, 3),
        (429, True, 3),
        (429, False, 3),
        (400, False, 1),
        (401, False, 1),
    ],
)
async def test_memory_delivery_has_a_finite_transient_retry_budget(
    host, monkeypatch, status_code, recover, attempts
):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    remote = enable_memory(host)
    remote.finish.set()
    call = remote.call_tool_with_reconnect
    submissions = []

    async def memory(name, arguments, timeout):
        if arguments["operation"] == "ingest_turn":
            submissions.append(copy.deepcopy(arguments["arguments"]))
            if not recover or len(submissions) < attempts:
                if status_code is None:
                    raise ConnectionError("Synthetic memory transport failure")
                request = httpx.Request("POST", "https://example.com/memory")
                raise httpx.HTTPStatusError(
                    "Synthetic memory HTTP failure",
                    request=request,
                    response=httpx.Response(status_code, request=request),
                )
        return await call(name, arguments, timeout)

    remote.call_tool_with_reconnect = memory
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    await host.service.use_collected(task["id"], "fixture")
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["outputs"]["memory"]["status"] == (
        "completed" if recover else "failed"
    ), result
    assert len(submissions) == attempts
    assert all(arguments == submissions[0] for arguments in submissions)
    assert result["outputs"]["persona"]["status"] == "completed"
    assert result["outputs"]["knowledge_base"]["status"] == "completed"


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
    assert {message["created_at"] for message in remote.sources.values()} == {None}
    # Memory bodies are clean fact sentences; provenance stays in the draft.
    assert {
        part["text"] for message in remote.sources.values() for part in message["parts"]
    } == {"Prefers concise replies", "[待确认信息] May prefer brief status reports"}
    for hidden in (RECENT, "messages:", "sha256", "initialization summary"):
        assert hidden not in str(remote.sources)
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
async def test_late_observations_reach_the_persona_input_and_memories(host):
    host.employee.pages["messages"] = [
        page(
            [
                material("messages:early", "Earlier work. " * 10000),
                material("messages:late", "I now handle the late project."),
            ]
        )
    ]
    calls = []

    async def summarize(**kwargs):
        calls.append(kwargs)
        value = fixture_model_value(kwargs["system_prompt"], kwargs["prompt"])
        if is_extraction(kwargs):
            value = {kind: [] for kind in analysis_module.KINDS}
            for line in fresh_lines(kwargs):
                late = line["text"].startswith("I now handle")
                value["profile"].append(
                    {
                        "text": "Late project responsibility"
                        if late
                        else "Earlier work responsibility",
                        "refs": [line["ref"]],
                        "as_of": None,
                        "status": "current",
                    }
                )
                value["memories"].append(
                    {
                        "text": "Late project" if late else "Earlier work",
                        "refs": [line["ref"]],
                        "as_of": None,
                        "status": "current",
                    }
                )
        return LLMResponse(role="assistant", completion_text=json.dumps(value))

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    result = await settled(host.service, task["id"])
    assert result["status"] == "ready", result
    [persona] = [
        call
        for call in calls
        if call["system_prompt"].startswith(analysis_module.PERSONA_PROMPT)
    ]
    observations = json.loads(persona["prompt"])["identity_observations"]
    assert observations[0] == "Earlier work responsibility"
    assert "Late project responsibility" in observations
    assert any(fact["text"] == "Late project" for fact in result["draft"]["facts"])
    assert [entry["text"] for entry in result["draft"]["profile"]] == observations
    assert all(
        len(call["prompt"]) <= analysis_module.ANALYSIS_CHARS
        for call in extraction_calls(calls)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid", ["format", "empty", "wrong_type", "blank_statement"]
)
async def test_analysis_corrects_one_invalid_response_without_replaying_it(
    host, monkeypatch, caplog, invalid
):
    original = host.model.text_chat
    timeout = asyncio.timeout
    analysis_timeouts = []

    def bounded(delay):
        if delay == module.MODEL_REQUEST_TIMEOUT:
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
                value["memories"][0]["text"] = " \n\t"
                response.completion_text = json.dumps(value)
        return response

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    result = await settled(host.service, task["id"])
    assert result["status"] == "ready", result
    leaf_calls = extraction_calls(host.model.calls)
    assert len(leaf_calls) == 2
    first, corrected = leaf_calls
    assert first["prompt"] == corrected["prompt"]
    assert all(
        call["contexts"] == [] and call["func_tool"] is None
        for call in (first, corrected)
    )
    assert "synthetic-invalid-response" not in str(corrected)
    # Every model request, including the correction, has its own bounded timeout.
    assert analysis_timeouts == [module.MODEL_REQUEST_TIMEOUT] * len(host.model.calls)
    assert {call["timeout"] for call in host.model.calls} == {
        module.MODEL_REQUEST_TIMEOUT
    }
    assert len(host.service._tasks[task["id"]]["_analysis"]) == 1
    warnings = [
        entry.getMessage()
        for entry in caplog.records
        if "Virtual-person extraction rejected" in entry.getMessage()
    ]
    reason = {
        "format": "invalid_json",
        "empty": "empty_output",
        "wrong_type": "empty_output",
        "blank_statement": "invalid_structure",
    }[invalid]
    assert len(warnings) == 1 and f"reason={reason}" in warnings[0]
    assert "output_chars=" in warnings[0]
    if invalid in {"empty", "wrong_type"}:
        assert "output_chars=0" in warnings[0]
    assert "synthetic-invalid-response" not in caplog.text
    completed_model_calls = len(host.model.calls)
    await host.service.cancel(task["id"])
    repeated = await host.service.start("fixture")
    cached = await settled(host.service, repeated["id"])
    assert cached["status"] == "ready" and cached["draft"] == result["draft"]
    assert len(host.model.calls) == completed_model_calls
    assert analysis_timeouts == [module.MODEL_REQUEST_TIMEOUT] * completed_model_calls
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
    assert result["status"] == "failed" and result["stage"] == "NO_VALID_ANALYSIS"
    assert len(host.model.calls) == 2
    assert len(record["_materials"]) == 3 and record["_analysis"] == [None]
    assert all(output["completed"] == 0 for output in result["outputs"].values())


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [ConnectionError, TimeoutError])
async def test_analysis_transport_failure_does_not_trigger_content_correction(
    host, monkeypatch, caplog, failure
):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    original = host.model.text_chat

    async def summarize(**kwargs):
        await original(**kwargs)
        raise failure("Synthetic transport failure")

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    result = await settled(host.service, task["id"])
    assert result["status"] == "failed" and result["stage"] == "NO_VALID_ANALYSIS"
    leaf_calls = extraction_calls(host.model.calls)
    assert len(leaf_calls) == 3
    assert len({call["system_prompt"] for call in leaf_calls}) == 1
    assert all(call["request_max_retries"] == 1 for call in host.model.calls)
    assert host.service._tasks[task["id"]]["_analysis"] == [None]
    assert "Virtual-person extraction rejected" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code, attempts", [(429, 3), (400, 1), (401, 1)])
async def test_analysis_retries_only_transient_http_errors(
    host, monkeypatch, caplog, status_code, attempts
):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)

    async def summarize(**kwargs):
        host.model.calls.append(kwargs)
        request = httpx.Request("POST", "https://example.com/model")
        raise httpx.HTTPStatusError(
            "token=fixture-private-error",
            request=request,
            response=httpx.Response(status_code, request=request),
        )

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    result = await settled(host.service, task["id"])
    assert result["status"] == "failed"
    assert len(host.model.calls) == attempts
    assert len({call["system_prompt"] for call in host.model.calls}) == 1
    assert "fixture-private-error" not in caplog.text
    assert "Virtual-person extraction rejected" not in caplog.text


@pytest.mark.asyncio
async def test_analysis_can_recover_inside_its_finite_transport_budget(
    host, monkeypatch
):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    original = host.model.text_chat

    async def summarize(**kwargs):
        response = await original(**kwargs)
        if len(host.model.calls) < 3:
            raise ConnectionError("Synthetic network interruption")
        return response

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    assert ready["status"] == "ready", ready
    leaf_calls = extraction_calls(host.model.calls)
    assert len(leaf_calls) == 3
    assert len({call["system_prompt"] for call in leaf_calls}) == 1


def is_extraction(kwargs):
    return kwargs["system_prompt"].startswith(analysis_module.EXTRACTION_PROMPT)


def fresh_lines(kwargs):
    return [line for line in transcript_lines(kwargs["prompt"]) if not line["context"]]


def bounded_analysis_response(kwargs):
    return LLMResponse(
        role="assistant",
        completion_text=json.dumps(
            fixture_model_value(kwargs["system_prompt"], kwargs["prompt"])
        ),
    )


def synthetic_batch_response(kwargs):
    if is_extraction(kwargs):
        line = next(line for line in fresh_lines(kwargs) if line["owner"])
        value = {kind: [] for kind in analysis_module.KINDS}
        value["memories"] = [
            {
                "text": "Synthetic fact " + line["text"][:6],
                "refs": [line["ref"]],
                "as_of": None,
                "status": "current",
            }
        ]
        return LLMResponse(role="assistant", completion_text=json.dumps(value))
    return bounded_analysis_response(kwargs)


@pytest.mark.asyncio
async def test_synthetic_initialization_performance_acceptance(host, monkeypatch):
    remote = enable_memory(host)
    remote.finish.set()
    delay, runs, semantics = 0.01, [], []
    phrase = "Fixture speaking style."
    text = "".join(
        f"{index:06d}" + phrase + "x" * (5994 - len(phrase)) for index in range(480)
    )
    host.employee.pages["documents"] = [page()]
    for label, concurrency, budget, expected_batches in (
        ("baseline", 1, 18000, 240),
        # Conversation fields appear once per transcript header, not per line.
        ("optimized", 6, 64000, 48),
    ):
        monkeypatch.setattr(module, "ANALYSIS_CONCURRENCY", concurrency)
        monkeypatch.setattr(analysis_module, "ANALYSIS_CHARS", budget)
        owner = "benchmark-owner"
        host.employee.identity["open_id"] = owner
        host.employee.pages["messages"] = [
            page(
                [
                    material(f"messages:benchmark-{concurrency}", text, sender=owner),
                    material(f"messages:reply-{concurrency}", phrase, sender=owner),
                ]
            )
        ]
        active = maximum = 0
        calls = []

        async def summarize(**kwargs):
            nonlocal active, maximum
            calls.append(kwargs)
            active += 1
            maximum = max(maximum, active)
            try:
                await asyncio.sleep(delay)
                return bounded_analysis_response(kwargs)
            finally:
                active -= 1

        host.model.text_chat = summarize
        began = time.perf_counter()
        task = await host.service.start("fixture")
        ready = await settled(host.service, task["id"], timeout=30)
        analysis_seconds = time.perf_counter() - began
        assert ready["status"] == "ready", ready
        assert ready["progress"]["analysis"] == {
            "completed": expected_batches,
            "total": expected_batches,
            "failed": 0,
        }
        assert (
            len(ready["draft"]["knowledge"]) == 1 and len(ready["draft"]["facts"]) == 2
        )
        semantics.append(
            (
                ready["draft"]["persona_prompt"],
                [(fact["text"], fact["supported"]) for fact in ready["draft"]["facts"]],
                [
                    section["text"]
                    for section in ready["draft"]["knowledge"][0]["sections"]
                ],
            )
        )
        await host.service.use_collected(task["id"], "fixture")
        applied = await settled(
            host.service, task["id"], ("completed", "partial", "failed"), timeout=30
        )
        assert all(
            output["status"] == "completed" for output in applied["outputs"].values()
        ), applied
        kb = await host.knowledge.get_kb(applied["outputs"]["knowledge_base"]["id"])
        documents = await kb.list_documents()
        assert (
            len(documents) == 1
            and documents[0].doc_name == "Fixture category｜Fixture work handbook.md"
        )
        assert applied["outputs"]["memory"]["completed"] == 1
        assert maximum == concurrency and active == 0
        requests = [(call["system_prompt"], call["prompt"]) for call in calls]
        assert len(requests) == len(set(requests)), "A model request was repeated"
        assert len(extraction_calls(calls)) == expected_batches
        runs.append(
            {
                "mode": label,
                "concurrency": concurrency,
                "input_budget_chars": budget,
                "batches": expected_batches,
                "model_delay_seconds": delay,
                "analysis_seconds": round(analysis_seconds, 4),
                "total_seconds": round(time.perf_counter() - began, 4),
                "max_active": maximum,
                "model_calls": len(calls),
                "memory_facts": applied["outputs"]["memory"]["completed"],
                "knowledge_documents": len(documents),
                "knowledge_chunks": documents[0].chunk_count,
            }
        )
    assert semantics[0] == semantics[1]
    assert runs[1]["model_calls"] < runs[0]["model_calls"]
    assert runs[1]["analysis_seconds"] < runs[0]["analysis_seconds"]
    print(
        json.dumps(
            {
                "benchmark": "virtual_person_initialization",
                "source_chars": len(text),
                "runs": runs,
            }
        )
    )


@pytest.mark.asyncio
async def test_thousand_analysis_batches_keep_scheduling_bounded(host, monkeypatch):
    monkeypatch.setattr(analysis_module, "ANALYSIS_CHARS", 7000)
    batch_count = 1000
    text = "".join(f"{index:06d}" + "x" * 5994 for index in range(batch_count))
    host.employee.pages["messages"] = [page([material("messages:scale", text)])]
    host.employee.pages["documents"] = [page()]
    active = maximum = 0
    calls = []

    async def summarize(**kwargs):
        nonlocal active, maximum
        calls.append(kwargs["prompt"])
        active += 1
        maximum = max(maximum, active)
        try:
            await asyncio.sleep(0)
            return synthetic_batch_response(kwargs)
        finally:
            active -= 1

    host.model.text_chat = summarize
    began = time.perf_counter()
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"], timeout=45)
    assert ready["status"] == "ready", ready
    assert ready["progress"]["analysis"] == {
        "completed": batch_count,
        "total": batch_count,
        "failed": 0,
    }
    assert maximum == 6 and active == 0
    assert len(ready["draft"]["facts"]) == batch_count
    # Distinct memories need no synthesis call: there is no general merge level.
    assert len(calls) == batch_count == len(set(calls))
    print(
        json.dumps(
            {
                "benchmark": "virtual_person_scheduling_scale",
                "batches": batch_count,
                "seconds": round(time.perf_counter() - began, 4),
                "max_active": maximum,
                "model_calls": len(calls),
            }
        )
    )


@pytest.mark.asyncio
async def test_analysis_batches_use_six_bounded_model_calls(host, monkeypatch):
    monkeypatch.setattr(analysis_module, "ANALYSIS_CHARS", 18000)
    host.employee.pages["messages"] = [
        page(
            [
                material(f"messages:parallel-{index}", str(index % 10) * 6000)
                for index in range(12)
            ]
        )
    ]
    host.employee.pages["documents"] = [page()]
    active = maximum = batches = 0

    async def summarize(**kwargs):
        nonlocal active, maximum, batches
        if is_extraction(kwargs):
            batches += 1
            active += 1
            maximum = max(maximum, active)
            try:
                await asyncio.sleep(0.01)
            finally:
                active -= 1
        return bounded_analysis_response(kwargs)

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    assert ready["status"] == "ready", ready
    assert batches == 6
    assert maximum == 6


@pytest.mark.asyncio
@pytest.mark.parametrize("interruption", ["failure", "cancel"])
async def test_analysis_retry_keeps_completed_batches_without_collecting_again(
    host, monkeypatch, interruption
):
    monkeypatch.setattr(analysis_module, "ANALYSIS_CHARS", 18000)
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
    entered, release = asyncio.Event(), asyncio.Event()
    active = 0

    async def summarize(**kwargs):
        nonlocal active
        if is_extraction(kwargs):
            # Fixture texts repeat their index digit, identifying the batch.
            source_id = "messages:batch-" + fresh_lines(kwargs)[0]["text"][0]
            calls.append(source_id)
            active += 1
            try:
                if fail and source_id == "messages:batch-0":
                    entered.set()
                    await release.wait()
                    return LLMResponse(role="assistant", completion_text="invalid-json")
            finally:
                active -= 1
        return bounded_analysis_response(kwargs)

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    record = host.service._tasks[task["id"]]
    resumed = None
    try:
        await asyncio.wait_for(entered.wait(), 5)
        async with asyncio.timeout(5):
            while True:
                current = await host.service.task(task["id"])
                assert current["status"] == "analyzing", current
                if len(record["_analysis"]) == 3 and all(record["_analysis"][1:]):
                    break
                await asyncio.sleep(0.01)
        assert record["_analysis"][0] is None
        assert current["progress"]["analysis"] == {
            "completed": 2,
            "total": 3,
            "failed": 0,
        }
        completed = copy.deepcopy(record["_analysis"][1:])
        if interruption == "failure":
            release.set()
            failed = await settled(host.service, task["id"])
            assert failed["status"] == "ready"
            assert failed["progress"]["analysis"] == {
                "completed": 2,
                "total": 3,
                "failed": 1,
            }
            assert record["_analysis_failures"] == {"0": "INVALID_ANALYSIS"}
        else:
            cancelled = await host.service.cancel(task["id"])
            assert cancelled["status"] == "cancelled"
        assert active == 0
        assert record["_analysis"] == [None, *completed]
        stored = (
            await host.db.get_preference("virtual_person", task["id"], "task")
        ).value
        assert stored["_analysis"] == [None, *completed]
        retained = {
            key: copy.deepcopy(record[key])
            for key in ("_materials", "_sources", "counts")
        }
        collection_calls = copy.deepcopy(host.employee.calls)
        previous_calls = list(calls)
        await host.service.close()
        fail = False
        resumed = VirtualPersonService(host.core, host.db)
        await resumed.initialize()
        await resumed.retry(task["id"])
        ready = await settled(resumed, task["id"])
        restored = resumed._tasks[task["id"]]
        assert ready["status"] == "ready", ready
        assert host.employee.calls == collection_calls
        assert {key: restored[key] for key in retained} == retained
        assert restored["_analysis"][1:] == completed
        assert calls[len(previous_calls) :] == ["messages:batch-0"]
        assert all(note is not None for note in restored["_analysis"])
    finally:
        release.set()
        if resumed is not None:
            await resumed.close()


def topic_extraction(kwargs, topics):
    """Extract one knowledge point per window under one of a few shared topics."""
    line = fresh_lines(kwargs)[0]
    number = int(line["text"][:6])
    value = {kind: [] for kind in analysis_module.KINDS}
    value["knowledge"] = [
        {
            "topic": f"Topic {number % topics}",
            "text": f"Point {number}",
            "refs": [line["ref"]],
            "as_of": None,
            "status": "current",
        }
    ]
    return LLMResponse(role="assistant", completion_text=json.dumps(value))


@pytest.mark.asyncio
async def test_topic_writing_runs_concurrently_after_all_leaf_checkpoints(
    host, monkeypatch
):
    # Cluster by topic name so each shared topic forms one multi-point cluster.
    monkeypatch.setattr(module, "atom_text", lambda atom: atom["topic"])
    text = "".join(f"{index:06d}" + "x" * 5994 for index in range(480))
    host.employee.pages["messages"] = [page([material("messages:ordered", text)])]
    host.employee.pages["documents"] = [page()]
    active = maximum = 0
    arrivals, finished = [], []

    async def summarize(**kwargs):
        nonlocal active, maximum
        if is_extraction(kwargs):
            return topic_extraction(kwargs, 8)
        if kwargs["system_prompt"].startswith(analysis_module.TOPIC_PROMPT):
            assert all(
                note is not None
                for note in host.service._tasks[task["id"]]["_analysis"]
            )
            index = len(arrivals)
            arrivals.append(kwargs)
            active += 1
            maximum = max(maximum, active)
            try:
                await asyncio.sleep((9 - index) * 0.02)
                finished.append(index)
            finally:
                active -= 1
        return bounded_analysis_response(kwargs)

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    assert ready["status"] == "ready", ready
    assert maximum == 6 and active == 0
    assert len(arrivals) == 8 and sorted(finished) == list(range(8))
    assert finished != list(range(8))
    knowledge = ready["draft"]["knowledge"]
    assert sorted(topic["title"] for topic in knowledge) == [
        f"Topic {index}" for index in range(8)
    ]
    assert all(len(topic["sections"]) == 20 for topic in knowledge)
    assert ready["draft"]["categories"] == ["Fixture category"]
    record = host.service._tasks[task["id"]]
    assert len(record["_analysis"]) == 160 and all(record["_analysis"])
    assert ready["progress"]["analysis"] == {
        "completed": 160,
        "total": 160,
        "failed": 0,
    }
    # Eight topic documents and one classification call.
    assert ready["progress"]["merge"] == {"completed": 9, "total": 9, "failed": 0}


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["format", "unknown_input"])
async def test_topic_writing_corrects_invalid_response_with_the_same_points(
    host, monkeypatch, invalid
):
    monkeypatch.setattr(module, "atom_text", lambda atom: atom["topic"])
    monkeypatch.setattr(analysis_module, "ANALYSIS_CHARS", 7000)
    text = "".join(f"{index:06d}" + "x" * 5994 for index in range(2))
    host.employee.pages["messages"] = [page([material("messages:pair", text)])]
    host.employee.pages["documents"] = [page()]
    writes = []

    async def summarize(**kwargs):
        if is_extraction(kwargs):
            return topic_extraction(kwargs, 1)
        response = bounded_analysis_response(kwargs)
        if kwargs["system_prompt"].startswith(analysis_module.TOPIC_PROMPT):
            writes.append(copy.deepcopy(kwargs))
            if len(writes) == 1:
                if invalid == "format":
                    response.completion_text = "invalid-json"
                else:
                    value = json.loads(response.completion_text)
                    value["points"][0]["input_ids"] = ["p9"]
                    response.completion_text = json.dumps(value)
        return response

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    result = await settled(host.service, task["id"])
    assert result["status"] == "ready", result
    assert len(writes) == 2 and writes[0]["prompt"] == writes[1]["prompt"]
    assert writes[1]["system_prompt"] != writes[0]["system_prompt"]
    record = host.service._tasks[task["id"]]
    assert len(record["_analysis"]) == 2 and not record["_merge_failures"]
    [topic] = result["draft"]["knowledge"]
    assert len(topic["sections"]) == 2


@pytest.mark.asyncio
async def test_persona_over_the_limit_is_corrected_once_then_fails_without_truncating(
    host,
):
    original = host.model.text_chat

    async def summarize(**kwargs):
        response = await original(**kwargs)
        if kwargs["system_prompt"].startswith(analysis_module.PERSONA_PROMPT):
            value = json.loads(response.completion_text)
            value["personality"] = ["x" * 200] * 5
            value["reply"] = dict.fromkeys(value["reply"], "y" * 400)
            response.completion_text = json.dumps(value)
        return response

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    persona_calls = [
        call
        for call in host.model.calls
        if call["system_prompt"].startswith(analysis_module.PERSONA_PROMPT)
    ]
    assert len(persona_calls) == 2
    assert "under 3000 characters" in persona_calls[1]["system_prompt"]
    assert ready["status"] == "ready" and ready["draft"]["persona_prompt"] == ""
    assert ready["draft"]["persona_error"] == "PERSONA_TOO_LONG"
    assert ready["draft"]["knowledge"] and ready["draft"]["facts"]
    assert ready["can_retry"] and ready["progress"]["merge"]["failed"] == 1
    await host.service.use_collected(task["id"], "fixture")
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["outputs"]["persona"] == {
        **result["outputs"]["persona"],
        "status": "unavailable",
        "error": "PERSONA_TOO_LONG",
    }
    assert result["outputs"]["knowledge_base"]["status"] == "completed"


@pytest.mark.asyncio
async def test_persona_has_five_fixed_sections_within_the_limit(host):
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    prompt = ready["draft"]["persona_prompt"]
    assert 0 < len(prompt) <= analysis_module.PERSONA_CHARS
    assert [line for line in prompt.splitlines() if line.startswith("## ")] == [
        "## 我是谁",
        "## 性格",
        "## 回复方式",
        "## 示范",
        "## 固定规则",
    ]
    [persona] = [
        call
        for call in host.model.calls
        if call["system_prompt"].startswith(analysis_module.PERSONA_PROMPT)
    ]
    payload = json.loads(persona["prompt"])
    assert set(payload) == {"speech_statistics", "samples", "identity_observations"}
    # Only the owner's own non-automated lines are sampled.
    assert [sample["text"] for sample in payload["samples"]] == [
        "I prefer concise replies. token=[redacted]"
    ]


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
    assert host.service._tasks[task["id"]]["_analysis"] == [None]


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
        assert host.service._tasks[task["id"]]["_analysis"] == [None]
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
    assert len(await kb.list_documents()) == 1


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
    host.acm.default_conf["kb_names"] = ["handbook"]
    await host.service.retry(task["id"])
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["outputs"]["memory"]["status"] == "completed", result
    assert host.acm.default_conf["kb_names"] == ["handbook"]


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
        host.acm.default_conf["agent"]["config"]["persona"]["persona_id"] != "default"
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

    async def fetch(source, cursor=None, *, start_time, end_time):
        nonlocal failed
        if source == "messages" and cursor == {"page": 1} and not failed:
            failed = True
            raise RuntimeError("An external failure containing private fixture data")
        return await original(source, cursor, start_time=start_time, end_time=end_time)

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

    async def fetch(source, cursor=None, *, start_time, end_time):
        nonlocal failed
        if source == "messages" and cursor == {"page": 1} and not failed:
            failed = True
            raise RuntimeError("A transient external failure")
        return await original(source, cursor, start_time=start_time, end_time=end_time)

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
async def test_source_failed_rpc_retries_the_current_page_automatically(
    host, monkeypatch
):
    from astrbot.builtin_stars.haulbot_feishu_employee.worker_client import WorkerError

    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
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

    async def fetch(source, cursor=None, *, start_time, end_time):
        nonlocal failed
        attempts.append((source, copy.deepcopy(cursor)))
        if source == "messages" and cursor == {"page": 1} and not failed:
            failed = True
            raise WorkerError(
                "Initialization source temporarily failed", code="SOURCE_FAILED"
            )
        return await original(source, cursor, start_time=start_time, end_time=end_time)

    host.employee.collect_initialization_page = fetch
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    assert ready["status"] == "ready" and not ready["can_retry"], ready
    assert ready["counts"]["documents"]["fetched"] == 1
    assert ready["issues"] == []
    assert ready["counts"]["messages"]["fetched"] == 4
    assert ready["counts"]["messages"]["failed"] == 0
    assert attempts.count(("messages", None)) == 1
    assert attempts.count(("messages", {"page": 1})) == 2
    assert attempts.count(("documents", None)) == 1
    assert attempts.count(("meetings", None)) == 1
    assert set(host.employee.end_times) == {task["created_at"]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code, budget", [("SOURCE_FAILED", 3), ("SOURCE_UNAVAILABLE", 1)]
)
async def test_exhausted_source_rpc_keeps_its_cursor_for_user_retry(
    host, monkeypatch, code, budget
):
    from astrbot.builtin_stars.haulbot_feishu_employee.worker_client import WorkerError

    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    host.employee.pages["messages"][0] = page(
        copy.deepcopy(host.employee.pages["messages"][1]["items"]), cursor={"page": 1}
    )
    host.employee.pages["messages"][1] = page(
        [material("messages:later", "A later page.")]
    )
    host.employee.pages["documents"] = [
        page([material("documents:work", "Working document.", kind="documents")])
    ]
    fetch_page = host.employee.collect_initialization_page
    attempts = []
    fail = True

    async def fetch(source, cursor=None, *, start_time, end_time):
        attempts.append((source, copy.deepcopy(cursor)))
        if fail and source == "messages" and cursor == {"page": 1}:
            raise WorkerError("Synthetic collection failure", code=code)
        return await fetch_page(
            source, cursor, start_time=start_time, end_time=end_time
        )

    host.employee.collect_initialization_page = fetch
    task = await host.service.start("fixture")
    partial = await settled(host.service, task["id"])
    assert partial["status"] == "ready" and partial["can_retry"], partial
    assert partial["counts"]["messages"]["fetched"] == 3
    assert partial["counts"]["messages"]["failed"] == 1
    assert partial["counts"]["documents"]["fetched"] == 1
    assert partial["issues"] == [{"source": "messages", "code": code, "count": 1}]
    assert attempts.count(("messages", {"page": 1})) == budget
    assert host.service._tasks[task["id"]]["_sources"]["messages"]["cursor"] == {
        "page": 1
    }
    fail = False
    await host.service.retry(task["id"])
    result = await settled(host.service, task["id"])
    assert result["status"] == "ready" and not result["can_retry"], result
    assert result["counts"]["messages"]["fetched"] == 4
    assert result["counts"]["messages"]["failed"] == 0 and result["issues"] == []
    assert attempts.count(("messages", {"page": 1})) == budget + 1
    assert attempts.count(("messages", None)) == 1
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
    assert applied["outputs"]["persona"]["status"] == "completed"
    assert applied["outputs"]["knowledge_base"]["status"] == "completed"
    assert applied["outputs"]["memory"]["status"] == "empty"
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
            "apply_to_employee": True,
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
    failed = await settled(host.service, task["id"], ("partial", "failed"))
    assert failed["outputs"]["persona"]["status"] == "failed", failed
    assert failed["outputs"]["knowledge_base"]["status"] == "completed"
    assert failed["outputs"]["memory"]["status"] == "empty"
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
        if doc.doc_name == "Fixture category｜Fixture work handbook.md"
    )
    manual_document = await kb.upload_document(
        "manual.md", b"Manually maintained knowledge", "md"
    )
    host.employee.pages["messages"][1]["items"][0]["text"] = (
        "I prefer concise replies. Updated work material."
    )
    host.employee.pages["messages"][1]["items"][0]["modified_at"] = (
        "2025-01-03T03:04:05+00:00"
    )
    repeated = await host.service.start("fixture")
    await settled(host.service, repeated["id"])
    await host.service.apply(repeated["id"], memory_fact_ids=[])
    updated = await settled(
        host.service, repeated["id"], ("completed", "partial", "failed")
    )
    assert updated["outputs"]["knowledge_base"]["id"] == kb.kb.kb_id
    # Documents carry no source metadata: an unchanged topic keeps its document.
    assert await kb.get_document(old_source) is not None
    assert await kb.get_document(manual_document.doc_id) is not None
    assert len(await kb.list_documents()) == 2
    persona_id = first["outputs"]["persona"]["id"]
    await host.persona.update_persona(
        persona_id, system_prompt="A manual revision", tools=[]
    )
    manual = await host.service.start("fixture")
    await settled(host.service, manual["id"])
    await host.service.apply(manual["id"], memory_fact_ids=[])
    conflict = await settled(host.service, manual["id"], ("partial", "failed"))
    assert conflict["outputs"]["persona"]["status"] == "conflict"
    assert conflict["outputs"]["knowledge_base"]["status"] == "completed"
    assert conflict["outputs"]["memory"]["status"] == "empty"
    current = await host.persona.get_persona(persona_id)
    assert current.system_prompt == "A manual revision" and current.tools == []
    assert len(await kb.list_documents()) == 2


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
        doc
        for doc in await kb.list_documents()
        if doc.doc_name == "Fixture category｜Fixture work handbook.md"
    )
    for chunk in await kb.get_chunks_by_doc_id(own.doc_id):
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
    assert len(await kb.list_documents()) == 1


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
    original_model = host.model.text_chat

    async def summarize(**kwargs):
        response = await original_model(**kwargs)
        if is_extraction(kwargs) and "Newer source version." in kwargs["prompt"]:
            value = json.loads(response.completion_text)
            value["knowledge"][0]["text"] = "Confirmed newer dispatch procedure."
            response.completion_text = json.dumps(value)
        return response

    host.model.text_chat = summarize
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
    assert "Confirmed newer dispatch procedure." in str(expected_documents)
    assert "Newer source version." not in str(expected_documents)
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
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    if lose_ack:
        assert result["outputs"]["memory"]["status"] == "failed"
        await host.service.retry(task["id"])
        result = await settled(
            host.service, task["id"], ("completed", "partial", "failed")
        )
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
async def test_memory_stops_after_one_failed_native_archive_retry(host):
    remote = enable_memory(host)
    remote.fail_task = True
    remote.finish.set()
    call = remote.call_tool_with_reconnect

    async def never_recovers(name, arguments, timeout):
        result = await call(name, arguments, timeout)
        if arguments["operation"] == "tasks.retry":
            remote.recovered = False
        return result

    remote.call_tool_with_reconnect = never_recovers
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    await host.service.use_collected(task["id"], "fixture")
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["outputs"]["memory"]["status"] == "failed", result
    assert [call["operation"] for call in remote.calls].count("tasks.retry") == 1
    assert [call["operation"] for call in remote.calls].count("ingest_turn") == 1
    assert result["progress"]["memory"] == {"completed": 0, "total": 1, "failed": 1}


@pytest.mark.asyncio
async def test_expired_memory_wait_keeps_its_receipt_for_retry(host, monkeypatch):
    batch_timeout = module.MEMORY_BATCH_TIMEOUT
    monkeypatch.setattr(module, "MEMORY_BATCH_TIMEOUT", 0.05)
    remote = enable_memory(host)
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    await host.service.use_collected(task["id"], "fixture")
    failed = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert failed["outputs"]["memory"]["status"] == "failed", failed
    assert failed["outputs"]["memory"]["completed"] == 0
    monkeypatch.setattr(module, "MEMORY_BATCH_TIMEOUT", batch_timeout)
    remote.finish.set()
    await host.service.retry(task["id"])
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["outputs"]["memory"]["status"] == "completed", result
    assert [call["operation"] for call in remote.calls].count("ingest_turn") == 1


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
    # Supported facts existed; the owner selected none of them.
    assert applied["outputs"]["memory"] == {
        "status": "empty",
        "id": None,
        "completed": 0,
        "failed": 0,
        "error": "MEMORY_NONE_SELECTED",
    }
    assert applied["status"] == "partial" and remote.calls == []
    assert applied["progress"]["memory"] == {"completed": 0, "total": 0, "failed": 0}


@pytest.mark.asyncio
async def test_account_change_pauses_history_and_cannot_be_retried_as_another_employee(
    host,
):
    original = host.employee.collect_initialization_page

    async def change_account(source, cursor=None, *, start_time, end_time):
        result = await original(
            source, cursor, start_time=start_time, end_time=end_time
        )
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
async def test_initialization_freezes_default_three_month_window_and_analyzes_only_inside_it(
    host,
):
    stale = (datetime.now(UTC) - timedelta(days=400)).isoformat()
    old_message = material("messages:old", "Synthetic note from long ago")
    old_message["created_at"] = stale
    host.employee.pages["messages"][1]["items"].append(old_message)
    unedited = material(
        "documents:unedited", "Synthetic unedited manual", kind="documents"
    )
    edited = material("documents:edited", "Synthetic edited manual", kind="documents")
    for document in (unedited, edited):
        document.update(created_at=stale, owner_authored=False, sender_id="")
    edited["modified_at"] = RECENT
    host.employee.pages["documents"] = [page([unedited, edited])]
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    assert ready["status"] == "ready", ready
    created = datetime.fromisoformat(task["created_at"])
    assert task["collection_range"] == "3m"
    assert datetime.fromisoformat(task["start_time"]) == module.collection_start(
        created, "3m"
    )
    assert set(host.employee.start_times) == {task["start_time"]}
    assert set(host.employee.end_times) == {task["created_at"]}
    prompts = "".join(call["prompt"] for call in host.model.calls)
    assert "Synthetic edited manual" in prompts
    assert "Synthetic unedited manual" not in prompts
    assert "Synthetic note from long ago" not in prompts
    # Retry and "use collected" read the same frozen window from the archive.
    record = host.service._tasks[task["id"]]
    archived = {item["source_id"] for item in await host.service._materials(record)}
    assert "documents:edited" in archived
    assert {"documents:unedited", "messages:old"}.isdisjoint(archived)


@pytest.mark.parametrize(
    ("created", "collection_range", "expected"),
    [
        (
            datetime(2026, 12, 18, 9, 30, tzinfo=UTC),
            "1m",
            datetime(2026, 11, 18, 9, 30, tzinfo=UTC),
        ),
        (
            datetime(2026, 12, 18, 9, 30, tzinfo=UTC),
            "3m",
            datetime(2026, 9, 18, 9, 30, tzinfo=UTC),
        ),
        (
            datetime(2026, 12, 18, 9, 30, tzinfo=UTC),
            "6m",
            datetime(2026, 6, 18, 9, 30, tzinfo=UTC),
        ),
        (
            datetime(2026, 12, 18, 9, 30, tzinfo=UTC),
            "1y",
            datetime(2025, 12, 18, 9, 30, tzinfo=UTC),
        ),
        (datetime(2027, 1, 31, tzinfo=UTC), "1m", datetime(2026, 12, 31, tzinfo=UTC)),
        (datetime(2026, 5, 31, tzinfo=UTC), "3m", datetime(2026, 2, 28, tzinfo=UTC)),
        (datetime(2028, 8, 31, tzinfo=UTC), "6m", datetime(2028, 2, 29, tzinfo=UTC)),
        (datetime(2028, 2, 29, tzinfo=UTC), "1y", datetime(2027, 2, 28, tzinfo=UTC)),
    ],
)
def test_collection_start_steps_back_calendar_months(
    created, collection_range, expected
):
    assert module.collection_start(created, collection_range) == expected


@pytest.mark.asyncio
async def test_initialization_collects_only_the_chosen_range(host):
    task = await host.service.start("fixture", collection_range="3m")
    ready = await settled(host.service, task["id"])
    created = datetime.fromisoformat(task["created_at"])
    assert ready["collection_range"] == "3m"
    assert ready["window"]["start"] == task["start_time"]
    assert datetime.fromisoformat(task["start_time"]) == module.collection_start(
        created, "3m"
    )
    assert set(host.employee.start_times) == {task["start_time"]}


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
        "apply_to_employee": True,
    }
    assert restored["draft"] == ready["draft"]
    assert not any(key.startswith("_") for key in restored)
    await rebuilt.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "locale,persona_label,kb_label",
    [("zh-CN", "我的人格", "我的知识库"), ("en-US", "My persona", "My knowledge base")],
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


@pytest.mark.asyncio
async def test_partial_analysis_retry_adds_only_new_memory_and_keeps_completed_receipts(
    host, monkeypatch
):
    monkeypatch.setattr(analysis_module, "ANALYSIS_CHARS", 18000)
    host.employee.pages["messages"] = [
        page(
            [
                material(f"messages:increment-{index}", str(index) * 6000)
                for index in range(3)
            ]
        )
    ]
    host.employee.pages["documents"] = [page()]
    remote = enable_memory(host)
    remote.finish.set()
    failing = True
    leaves = []

    async def summarize(**kwargs):
        if not is_extraction(kwargs):
            return bounded_analysis_response(kwargs)
        lines = fresh_lines(kwargs)
        # Fixture texts repeat their index digit, identifying each source.
        ids = tuple(f"messages:increment-{line['text'][0]}" for line in lines)
        leaves.append(ids)
        second = "messages:increment-2" in ids
        if failing and second:
            return LLMResponse(role="assistant", completion_text="invalid-json")
        value = {kind: [] for kind in analysis_module.KINDS}
        value["memories"] = [
            {
                "text": "Second stable preference"
                if second
                else "First stable preference",
                "refs": [lines[0]["ref"]],
                "as_of": None,
                "status": "current",
            }
        ]
        return LLMResponse(role="assistant", completion_text=json.dumps(value))

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    assert ready["status"] == "ready" and ready["progress"]["analysis"]["failed"] == 1
    await host.service.use_collected(task["id"], "fixture")
    first = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert first["outputs"]["memory"]["status"] == "completed", first
    assert first["outputs"]["memory"]["completed"] == 1
    receipts = copy.deepcopy(host.service._tasks[task["id"]]["_application"]["memory"])
    assert len(receipts) == 1 and receipts[0]["completed"]
    calls = copy.deepcopy(host.employee.calls)
    previous_leaves = len(leaves)
    failing = False
    await host.service.retry(task["id"])
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["outputs"]["memory"]["status"] == "completed", result
    assert result["outputs"]["memory"]["completed"] == 2
    assert leaves[previous_leaves:] == [("messages:increment-2",)]
    assert host.employee.calls == calls
    assert [call["operation"] for call in remote.calls].count("ingest_turn") == 2
    assert len(remote.sources) == 2
    retained = host.service._tasks[task["id"]]["_application"]["memory"]
    assert retained[0] == receipts[0] and all(
        receipt["completed"] for receipt in retained
    )


@pytest.mark.asyncio
async def test_all_noise_analysis_finishes_without_inventing_persona_or_memories(host):
    remote = enable_memory(host)
    remote.finish.set()

    async def noise(**kwargs):
        return LLMResponse(
            role="assistant",
            completion_text=json.dumps({kind: [] for kind in analysis_module.KINDS}),
        )

    host.model.text_chat = noise
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    assert ready["status"] == "ready", ready
    assert ready["draft"]["knowledge"] == [] and ready["draft"]["facts"] == []
    assert ready["draft"]["persona_prompt"] == ""
    await host.service.use_collected(task["id"], "fixture")
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["status"] != "failed", result
    assert result["outputs"]["knowledge_base"]["completed"] == 0
    assert result["outputs"]["memory"]["status"] == "empty"
    assert result["outputs"]["memory"]["error"] == "MEMORY_NO_FACTS"
    assert result["outputs"]["memory"]["completed"] == 0 and not remote.calls
    assert len(await host.persona.get_all_personas()) == 1


async def applied(host, **arguments):
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    await host.service.apply(task["id"], memory_fact_ids=[], **arguments)
    return await settled(host.service, task["id"], ("completed", "partial", "failed"))


def employee_route(host, kind="GroupMessage"):
    return host.acm.get_conf_info(f"employee-bot:{kind}:probe", follow_route=True)["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("has_persona", [False, True])
@pytest.mark.parametrize("has_knowledge", [False, True])
async def test_reinitialize_only_missing_resources_and_bind_default(
    host, has_persona, has_knowledge
):
    remote = enable_memory(host)
    remote.finish.set()
    host.employee.pages["documents"] = [page()]
    if has_persona:
        await host.persona.create_persona("我的人格", "Keep my own wording.")
    if has_knowledge:
        original = await host.knowledge.create_kb(
            "我的知识库", embedding_provider_id="haulbot_local_embedding"
        )
    if has_persona and has_knowledge:
        host.core.provider_manager.provider_insts.clear()
    task = await host.service.start("fixture", missing_only=True)
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["status"] == "completed", result
    assert result["employee_profiles"] == ["default"]
    assert host.reloads == [("default", {})]
    profile = host.acm.default_conf
    assert profile["agent"]["config"]["persona"]["persona_id"] == "我的人格"
    assert profile["kb_names"] == ["handbook", "我的知识库", "官方知识库"]
    assert not remote.calls and result["outputs"]["memory"]["status"] == "empty"
    assert result["outputs"]["memory"]["error"] == "MEMORY_SKIPPED_REPAIR"
    persona = await host.persona.get_persona("我的人格")
    kb = await host.knowledge.get_kb_by_name("我的知识库")
    if has_persona:
        assert persona.system_prompt == "Keep my own wording."
        assert not any(
            c["system_prompt"].startswith(analysis_module.PERSONA_PROMPT)
            for c in host.model.calls
        )
    else:
        assert persona.system_prompt
    if has_knowledge:
        assert kb.kb.kb_id == original.kb.kb_id and not await kb.list_documents()
        assert not any(
            c["system_prompt"].startswith(analysis_module.CATEGORY_PROMPT)
            for c in host.model.calls
        )
    else:
        assert len(await kb.list_documents()) == 1
    if has_persona and has_knowledge:
        assert not host.employee.calls and not host.model.calls
    else:
        assert host.employee.calls.count(("messages", None)) == 1
        assert not result["draft"]["facts"]


@pytest.mark.asyncio
async def test_reinitialize_rebuilds_deleted_resources_and_preserves_edits(host):
    host.employee.pages["documents"] = [page()]
    first = await applied(host)
    kb_id = first["outputs"]["knowledge_base"]["id"]
    await host.persona.update_persona("我的人格", "Keep this edit")
    await host.knowledge.delete_kb(kb_id)
    task = await host.service.start("fixture", missing_only=True)
    rebuilt = await settled(
        host.service, task["id"], ("completed", "partial", "failed")
    )
    assert rebuilt["missing_outputs"] == ["knowledge_base"]
    assert rebuilt["status"] == "completed", rebuilt
    kb = await host.knowledge.get_kb_by_name("我的知识库")
    assert kb.kb.kb_id != kb_id and len(await kb.list_documents()) == 1
    assert (
        await host.persona.get_persona("我的人格")
    ).system_prompt == "Keep this edit"

    await host.knowledge.update_kb(kb.kb.kb_id, kb_name="Renamed")
    await host.persona.delete_persona("我的人格")
    host.acm.default_conf["kb_names"] = ["handbook"]
    task = await host.service.start("fixture", missing_only=True)
    repaired = await settled(
        host.service, task["id"], ("completed", "partial", "failed")
    )
    assert repaired["missing_outputs"] == ["persona"]
    assert repaired["status"] == "completed", repaired
    assert (await host.persona.get_persona("我的人格")).system_prompt
    assert host.acm.default_conf["kb_names"] == ["handbook", "Renamed", "官方知识库"]
    assert not await host.knowledge.get_kb_by_name("我的知识库")

    host.employee.calls.clear()
    host.model.calls.clear()
    host.acm.default_conf["agent"]["config"]["persona"]["persona_id"] = "default"
    task = await host.service.start(None, missing_only=True)
    assert task["missing_outputs"] == [] and task["employee_profiles"] == ["default"]
    assert (
        host.acm.default_conf["agent"]["config"]["persona"]["persona_id"] == "我的人格"
    )
    assert not host.employee.calls and not host.model.calls


@pytest.mark.asyncio
async def test_reinitialize_keeps_a_library_created_during_collection(host):
    host.employee.block = asyncio.Event()
    task = await host.service.start("fixture", missing_only=True)
    library = await host.knowledge.create_kb(
        "我的知识库", embedding_provider_id="haulbot_local_embedding"
    )
    host.employee.block.set()
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert not await library.list_documents()
    assert result["outputs"]["knowledge_base"]["error"] == "KNOWLEDGE_BASE_CONFLICT"
    assert result["outputs"]["persona"]["status"] == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize("removed", ["persona", "knowledge_base"])
async def test_reinitialize_does_not_confirm_a_binding_removed_during_collection(
    host, removed
):
    if removed == "persona":
        await host.persona.create_persona("我的人格", "Existing")
    else:
        library = await host.knowledge.create_kb(
            "我的知识库", embedding_provider_id="haulbot_local_embedding"
        )
    host.employee.block = asyncio.Event()
    task = await host.service.start("fixture", missing_only=True)
    if removed == "persona":
        await host.persona.delete_persona("我的人格")
    else:
        await host.knowledge.delete_kb(library.kb.kb_id)
    host.employee.block.set()
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert not result.get("employee_profiles")
    assert any(i["code"] == "EMPLOYEE_BINDING_FAILED" for i in result["issues"])
    assert not host.reloads


@pytest.mark.asyncio
async def test_reinitialize_after_automatic_application_found_an_existing_resource(
    host,
):
    await host.persona.create_persona("我的人格", "Mine")
    first = await host.service.start("fixture")
    await settled(host.service, first["id"])
    with pytest.raises(ApiError, match="Virtual-person"):
        await host.service.apply(first["id"])
    task = await host.service.start("fixture", missing_only=True)
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["missing_outputs"] == ["knowledge_base"]
    assert result["employee_profiles"] == ["default"]
    assert (await host.persona.get_persona("我的人格")).system_prompt == "Mine"
    assert result["outputs"]["memory"]["status"] == "empty"
    await host.service.cancel(first["id"])
    assert (await host.service.retry(first["id"]))["stage"] == "TASK_SUPERSEDED"


@pytest.mark.asyncio
async def test_reinitialize_still_applies_existing_resources_without_materials(host):
    original_pages = host.employee.pages
    host.employee.pages = {source: [page()] for source in host.employee.pages}
    await host.knowledge.create_kb(
        "我的知识库", embedding_provider_id="haulbot_local_embedding"
    )
    task = await host.service.start("fixture", missing_only=True)
    result = await settled(host.service, task["id"], ("failed", "partial"))
    assert result["stage"] == "NO_MATERIALS"
    assert result["employee_profiles"] == ["default"]
    assert host.acm.default_conf["kb_names"] == ["handbook", "我的知识库", "官方知识库"]
    assert result["outputs"]["persona"]["status"] != "completed"
    assert not host.model.calls

    host.employee.pages = original_pages
    newer = await host.service.start("fixture", missing_only=True)
    await settled(host.service, newer["id"], ("completed", "partial"))
    host.acm.default_conf["kb_names"] = ["handbook"]
    host.reloads.clear()
    await host.service.retry(task["id"])
    retired = await settled(host.service, task["id"], ("failed", "partial"))
    assert retired["stage"] == "TASK_SUPERSEDED"
    assert not host.reloads and host.acm.default_conf["kb_names"] == ["handbook"]


@pytest.mark.asyncio
async def test_default_profile_gets_updated_without_a_new_route(host):
    result = await applied(host)
    routed = employee_route(host)
    assert routed == "default" and result["employee_profiles"] == ["default"]
    assert (
        host.acm.default_conf["agent"]["config"]["persona"]["persona_id"]
        == result["outputs"]["persona"]["id"]
    )
    await applied(host)
    assert len(host.acm.get_conf_list()) == 1


@pytest.mark.asyncio
async def test_default_profile_keeps_global_sections(host):
    default = host.acm.confs["default"]
    default["provider"] = [{"id": "fixture-model", "key": ["fixture-api-key"]}]
    default["provider_sources"] = [
        {"id": "fixture-source", "key": "fixture-source-key"}
    ]
    default["dashboard"]["jwt_secret"] = "fixture-jwt-secret"
    await applied(host)
    assert employee_route(host) == "default"
    assert host.acm.default_conf["provider"] == default["provider"]
    assert host.acm.default_conf["provider_sources"] == default["provider_sources"]
    assert host.acm.default_conf["dashboard"]["jwt_secret"] == "fixture-jwt-secret"


@pytest.mark.asyncio
async def test_employee_sharing_a_custom_profile_does_not_change_routing(host):
    shared = await host.acm.create_conf(
        config=copy.deepcopy(dict(host.acm.confs["default"])), name="Shared"
    )
    host.core.astrbot_config["platform"].append(
        {"id": "other-bot", "name": "Other Bot", "type": "aiocqhttp"}
    )
    for bot in ("employee-bot", "other-bot"):
        await host.acm.ucr.update_route(f"{bot}:*:*", shared)
    before = copy.deepcopy(dict(host.acm.confs[shared]))
    result = await applied(host)
    routed = employee_route(host)
    assert routed == shared
    assert employee_route(host, "FriendMessage") == shared
    assert dict(host.acm.confs[shared]) == before
    assert (
        host.acm.get_conf_info("other-bot:GroupMessage:x", follow_route=True)["id"]
        == shared
    )
    assert result["employee_profiles"] == ["default"]
    count = len(host.acm.get_conf_list())
    await applied(host)
    assert len(host.acm.get_conf_list()) == count, "A second save must not copy again"


@pytest.mark.asyncio
async def test_existing_employee_route_does_not_block_default_binding(host):
    # A more specific route does not change the profile that receives generated resources.
    await host.acm.ucr.update_route("employee-bot:GroupMessage:*", "default")
    routes = dict(host.acm.ucr.umop_to_conf_id)
    result = await applied(host)
    assert result["employee_profiles"] == ["default"]
    assert dict(host.acm.ucr.umop_to_conf_id) == routes


@pytest.mark.asyncio
async def test_failed_profile_save_restores_the_previous_profile(host, monkeypatch):
    await applied(host)
    routed = employee_route(host)
    host.acm.confs[routed]["kb_names"] = ["manual"]
    before = copy.deepcopy(dict(host.acm.confs[routed]))
    original = host.core.reload_pipeline_scheduler

    async def failing(conf_id):
        await original(conf_id)
        if conf_id == routed and host.acm.confs[routed]["kb_names"] != ["manual"]:
            raise RuntimeError("Synthetic pipeline failure")

    host.core.reload_pipeline_scheduler = failing
    result = await applied(host)
    assert any(issue["code"] == "EMPLOYEE_BINDING_FAILED" for issue in result["issues"])
    assert dict(host.acm.confs[routed]) == before


@pytest.mark.asyncio
async def test_binding_uses_the_current_kb_name_and_drops_other_owners(host):
    first = await applied(host)
    routed = employee_route(host)
    kb_id = first["outputs"]["knowledge_base"]["id"]
    await host.knowledge.update_kb(kb_id, kb_name="Renamed knowledge")
    await host.db.insert_preference_or_update(
        "virtual_person",
        "previous-account",
        "owner",
        {"kb_name": "Previous account knowledge", "kb_id": None},
    )
    host.acm.confs[routed]["kb_names"] = [
        *host.acm.confs[routed]["kb_names"],
        "Previous account knowledge",
    ]
    await applied(host)
    names = host.acm.confs[routed]["kb_names"]
    assert "Renamed knowledge" in names and "Previous account knowledge" not in names
    assert "handbook" in names


@pytest.mark.asyncio
async def test_same_titled_topics_share_one_document_and_retire_next_round(
    host, monkeypatch
):
    round_text = {"value": "first"}

    async def summarize(**kwargs):
        if is_extraction(kwargs):
            line = fresh_lines(kwargs)[0]
            value = {kind: [] for kind in analysis_module.KINDS}
            value["knowledge"] = [
                {
                    "topic": "Same topic",
                    "text": f"{round_text['value']} point {index}",
                    "refs": [line["ref"]],
                    "as_of": None,
                    "status": "current",
                }
                for index in range(2)
            ]
            return LLMResponse(role="assistant", completion_text=json.dumps(value))
        return bounded_analysis_response(kwargs)

    host.model.text_chat = summarize
    first = await applied(host)
    kb = await host.knowledge.get_kb(first["outputs"]["knowledge_base"]["id"])
    assert len(first["draft"]["knowledge"]) == 1
    assert len(first["draft"]["knowledge"][0]["sections"]) == 2
    assert len(await kb.list_documents()) == 1
    round_text["value"] = "second"
    # Changed sources give the new round fresh extraction instead of a cached one.
    host.employee.pages["messages"][1]["items"][0]["text"] = "I prefer short replies."
    second = await applied(host)
    assert second["outputs"]["knowledge_base"]["status"] == "completed", second
    documents = await kb.list_documents()
    assert len(documents) == 1
    text = str(await kb.get_chunks_by_doc_id(documents[0].doc_id))
    assert "second point" in text and "first point" not in text


@pytest.mark.asyncio
async def test_persona_failure_does_not_block_retiring_old_topics(host):
    first = await applied(host)
    kb = await host.knowledge.get_kb(first["outputs"]["knowledge_base"]["id"])
    [old] = await kb.list_documents()
    original = host.model.text_chat

    async def summarize(**kwargs):
        response = await original(**kwargs)
        value = json.loads(response.completion_text)
        if is_extraction(kwargs):
            value["knowledge"][0]["text"] = "A changed procedure."
        if kwargs["system_prompt"].startswith(analysis_module.PERSONA_PROMPT):
            value["personality"] = ["x" * 200] * 5
            value["reply"] = dict.fromkeys(value["reply"], "y" * 400)
        response.completion_text = json.dumps(value)
        return response

    host.model.text_chat = summarize
    # A changed owner line gives the persona a new input instead of a cached result.
    host.employee.pages["messages"][1]["items"][0]["text"] = "I prefer short replies."
    second = await applied(host)
    assert second["draft"]["persona_error"] == "PERSONA_TOO_LONG"
    documents = await kb.list_documents()
    assert [doc.doc_id for doc in documents] != [old.doc_id] and len(documents) == 1


@pytest.mark.asyncio
async def test_persona_crash_is_a_retryable_persona_failure(host, monkeypatch):
    original = host.model.text_chat
    crash = {"on": True}

    async def summarize(**kwargs):
        if crash["on"] and kwargs["system_prompt"].startswith(
            analysis_module.PERSONA_PROMPT
        ):
            raise RuntimeError("Synthetic persona crash")
        return await original(**kwargs)

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    assert ready["draft"]["persona_error"] == "PERSONA_GENERATION_FAILED"
    assert not any(
        issue["code"] == "CONSOLIDATION_PARTIAL" for issue in ready["issues"]
    )
    assert ready["can_retry"]
    crash["on"] = False
    await host.service.retry(task["id"])
    retried = await settled(host.service, task["id"])
    assert retried["draft"]["persona_prompt"] and not retried["draft"]["persona_error"]


@pytest.mark.asyncio
async def test_failed_classification_is_reported_and_retried(host):
    original = host.model.text_chat
    fail = {"on": True}

    async def summarize(**kwargs):
        response = await original(**kwargs)
        if fail["on"] and kwargs["system_prompt"].startswith(
            analysis_module.CATEGORY_PROMPT
        ):
            response.completion_text = "invalid-json"
        return response

    host.model.text_chat = summarize
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    assert any(issue["code"] == "CATEGORIZATION_FAILED" for issue in ready["issues"])
    assert ready["draft"]["categories"] == [] and ready["can_retry"]
    fail["on"] = False
    await host.service.retry(task["id"])
    retried = await settled(host.service, task["id"])
    assert retried["draft"]["categories"] == ["Fixture category"]
    assert not any(
        issue["code"] == "CATEGORIZATION_FAILED" for issue in retried["issues"]
    )


@pytest.mark.asyncio
async def test_specific_route_of_another_bot_does_not_change_default_binding(host):
    own = await host.acm.create_conf(
        config=copy.deepcopy(dict(host.acm.confs["default"])), name="Employee only"
    )
    host.core.astrbot_config["platform"].append(
        {"id": "other-bot", "name": "Other Bot", "type": "aiocqhttp"}
    )
    await host.acm.ucr.update_route("employee-bot:*:*", own)
    # Probes do not match this one group's route, but it still uses the profile.
    await host.acm.ucr.update_route("other-bot:GroupMessage:one-group", own)
    before = copy.deepcopy(dict(host.acm.confs[own]))
    result = await applied(host)
    assert result["employee_profiles"]
    assert employee_route(host) == own
    assert dict(host.acm.confs[own]) == before
    assert (
        host.acm.default_conf["agent"]["config"]["persona"]["persona_id"]
        == result["outputs"]["persona"]["id"]
    )


@pytest.mark.asyncio
async def test_unselected_memory_reports_an_empty_reason_not_completion(host):
    enable_memory(host)
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    record = host.service._tasks[task["id"]]
    record["draft"]["facts"] = [
        fact for fact in record["draft"]["facts"] if not fact["supported"]
    ]
    assert record["draft"]["facts"]
    await host.service.apply(task["id"])
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["outputs"]["memory"]["status"] == "empty"
    assert result["outputs"]["memory"]["error"] == "MEMORY_ONLY_UNCERTAIN"
    # Only the documents coverage issue is unfinished; empty memory is not.
    assert result["issues"] == [
        {"source": "documents", "code": "MISSING_SCOPE", "count": 1}
    ]
    assert not result["can_retry"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state, code",
    [
        ("no_identity", "MEMORY_NOT_ENABLED"),
        ("unreachable", "MEMORY_UNREACHABLE"),
    ],
)
async def test_unready_memory_names_why_and_stays_retryable(host, state, code):
    host.core.memory_manager = SimpleNamespace(status=lambda: {"state": state})
    assert (await host.service.status())["memory"] == {"state": state}
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    await host.service.apply(task["id"])
    result = await settled(host.service, task["id"], ("completed", "partial", "failed"))
    assert result["outputs"]["memory"]["status"] == "unavailable"
    assert result["outputs"]["memory"]["error"] == code
    assert result["can_retry"]


@pytest.mark.asyncio
async def test_memory_delivered_to_another_user_is_written_again(host):
    remote = enable_memory(host)
    remote.finish.set()
    manager = host.core.memory_manager
    first = await host.service.start("fixture")
    await settled(host.service, first["id"])
    await host.service.apply(first["id"])
    await settled(host.service, first["id"], ("completed", "partial", "failed"))
    identity = module.digest(host.service._tasks[first["id"]]["_identity"])
    owner = (await host.db.get_preference("virtual_person", identity, "owner")).value
    assert owner["memory_user"] == manager.owner and owner["memory_facts"]
    ingested = [call["operation"] for call in remote.calls].count("ingest_turn")
    assert ingested == 1

    async def rerun():
        task = await host.service.start("fixture")
        await settled(host.service, task["id"])
        await host.service.apply(task["id"])
        return await settled(
            host.service, task["id"], ("completed", "partial", "failed")
        )

    same = await rerun()
    assert same["outputs"]["memory"]["status"] == "completed"
    assert [call["operation"] for call in remote.calls].count("ingest_turn") == 1

    # Another account on the same memory service is a different memory user.
    manager._identity = {**manager._identity, "account": "another-account"}
    moved = await rerun()
    assert moved["outputs"]["memory"]["status"] == "completed", moved
    assert [call["operation"] for call in remote.calls].count("ingest_turn") == 2
    owner = (await host.db.get_preference("virtual_person", identity, "owner")).value
    assert owner["memory_user"] == manager.owner


@pytest.mark.asyncio
async def test_round_model_name_survives_and_offline_model_blocks_retry(host):
    host.model.provider_config.pop("name")
    status = await host.service.status()
    assert status["providers"] == [
        {"id": "fixture", "name": "fixture-model", "model": "fixture-model"}
    ]
    task = await host.service.start("fixture")
    await settled(host.service, task["id"])
    await host.service.cancel(task["id"])
    cancelled = await host.service.task(task["id"])
    assert cancelled["provider_name"] == "fixture-model"
    assert cancelled["provider_available"] and cancelled["can_retry"]

    host.core.provider_manager.provider_insts = []
    offline = await host.service.task(task["id"])
    assert offline["provider_name"] == "fixture-model"
    assert not offline["provider_available"] and not offline["can_retry"]
    before = copy.deepcopy(host.service._tasks[task["id"]])
    with pytest.raises(ApiError) as caught:
        await host.service.retry(task["id"])
    assert caught.value.data == {"code": "MODEL_UNAVAILABLE"}
    assert host.service._tasks[task["id"]] == before


@pytest.mark.asyncio
async def test_timed_out_window_is_split_once_instead_of_repeated(host, monkeypatch):
    monkeypatch.setattr(module, "MODEL_REQUEST_TIMEOUT", 0.2)
    original = host.model.text_chat
    sizes = []

    async def slow_for_full_windows(**kwargs):
        if is_extraction(kwargs):
            sizes.append(len(fresh_lines(kwargs)))
            if sizes[-1] == 3:
                await asyncio.sleep(1)
        return await original(**kwargs)

    host.model.text_chat = slow_for_full_windows
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    assert ready["status"] == "ready", ready
    assert ready["progress"]["analysis"] == {"completed": 1, "total": 1, "failed": 0}
    # The full window timed out once and was not repeated; its halves ran once each.
    assert sizes == [3, 1, 2]
    assert ready["draft"]["facts"] and ready["draft"]["knowledge"]


@pytest.mark.asyncio
async def test_a_half_that_still_times_out_fails_its_window(host, monkeypatch):
    monkeypatch.setattr(module, "MODEL_REQUEST_TIMEOUT", 0.2)
    calls = []

    async def always_slow(**kwargs):
        calls.append(len(fresh_lines(kwargs)))
        await asyncio.sleep(1)

    host.model.text_chat = always_slow
    task = await host.service.start("fixture")
    result = await settled(host.service, task["id"])
    assert result["status"] == "failed" and result["stage"] == "NO_VALID_ANALYSIS"
    assert len(calls) == 2 and calls[1] < calls[0]
    assert host.service._tasks[task["id"]]["_analysis_failures"] == {
        "0": "ANALYSIS_BATCH_FAILED"
    }


def replacement_model(host):
    model = ModelFixture()
    model.provider_config = {"id": "replacement", "name": "Replacement", "enable": True}
    host.core.provider_manager.provider_insts.append(model)
    return model


@pytest.mark.asyncio
async def test_start_replaces_a_ready_draft_whose_model_went_offline(host):
    identity = module.digest(["fixture-tenant", "employee"])
    claim = {"application_task_id": None, "memory_facts": ["kept"]}
    await host.db.insert_preference_or_update(
        "virtual_person", identity, "owner", claim
    )
    old = await host.service.start("fixture")
    assert (await settled(host.service, old["id"]))["status"] == "ready"
    archive = host.service.root / old["id"]
    assert archive.is_dir()
    replacement = replacement_model(host)
    host.core.provider_manager.provider_insts.remove(host.model)

    new = await host.service.start("replacement")

    assert new["id"] != old["id"] and new["provider_name"] == "Replacement"
    assert old["id"] not in host.service._tasks and not archive.exists()
    assert await host.db.get_preference("virtual_person", old["id"], "task") is None
    owner = await host.db.get_preference("virtual_person", identity, "owner")
    assert owner.value == claim
    ready = await settled(host.service, new["id"])
    assert ready["status"] == "ready" and extraction_calls(replacement.calls)


@pytest.mark.asyncio
async def test_start_keeps_a_ready_draft_whose_model_is_still_enabled(host):
    old = await host.service.start("fixture")
    await settled(host.service, old["id"])
    replacement_model(host)
    with pytest.raises(ApiError) as caught:
        await host.service.start("replacement")
    assert caught.value.data == {"code": "TASK_BUSY"}
    assert (await host.service.start("fixture"))["id"] == old["id"]


@pytest.mark.asyncio
async def test_start_never_replaces_running_or_another_employees_work(host):
    host.model.block = asyncio.Event()
    running = await host.service.start("fixture")
    await asyncio.wait_for(host.model.started.wait(), 5)
    replacement_model(host)
    host.core.provider_manager.provider_insts.remove(host.model)
    with pytest.raises(ApiError) as caught:
        await host.service.start("replacement")
    assert caught.value.data == {"code": "TASK_BUSY"}
    assert running["id"] in host.service._tasks
    host.core.provider_manager.provider_insts.append(host.model)
    host.model.block.set()
    await settled(host.service, running["id"])

    host.core.provider_manager.provider_insts.remove(host.model)
    host.employee.identity["open_id"] = "another-employee"
    with pytest.raises(ApiError) as caught:
        await host.service.start("replacement")
    assert caught.value.data == {"code": "TASK_BUSY"}
    assert running["id"] in host.service._tasks


@pytest.mark.asyncio
async def test_split_halves_merge_when_only_one_dropped_a_reference(host, monkeypatch):
    monkeypatch.setattr(module, "MODEL_REQUEST_TIMEOUT", 0.2)
    original = host.model.text_chat

    async def slow_full_window_and_one_invalid_half(**kwargs):
        if not is_extraction(kwargs):
            return await original(**kwargs)
        size = len(fresh_lines(kwargs))
        if size == 3:
            await asyncio.sleep(1)
        response = await original(**kwargs)
        if size == 1:
            value = json.loads(response.completion_text)
            value["knowledge"].append({**value["knowledge"][0], "refs": [999]})
            response.completion_text = json.dumps(value)
        return response

    host.model.text_chat = slow_full_window_and_one_invalid_half
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    assert ready["status"] == "ready", ready
    note = host.service._tasks[task["id"]]["_analysis"][0]
    assert note["_dropped"] == 1
    assert set(note) == {*analysis_module.KINDS, "_dropped", "_input_hash"}
