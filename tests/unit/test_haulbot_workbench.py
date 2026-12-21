"""Custom workbench apps: local-only creation, registered scripts and tools, data."""

import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest
import pytest_asyncio

from astrbot.builtin_stars.haulbot_workbench.main import LOCAL_ONLY, Main
from astrbot.builtin_stars.haulbot_workbench.runner import AppRunner
from astrbot.builtin_stars.haulbot_workbench.store import (
    AppError,
    AppStore,
    normalize_manifest,
)

COLLECT = """
import haulbot_app
args = haulbot_app.read_args()
text = haulbot_app.call_tool("feishu_read_messages", chat_id=args.get("chat", "oc_1"))
haulbot_app.append_data({"messages": text})
print("done")
"""
REPORT = 'import json\nprint(json.dumps({"orders": 12}))\n'


def event(local: bool):
    extras = {"chatui_origin": True} if local else {}
    return SimpleNamespace(
        get_extra=lambda key, default=None: extras.get(key, default),
        view_result=lambda **kwargs: kwargs,
    )


class Tools:
    def __init__(self):
        self.calls = []

        async def read(event, chat_id):
            self.calls.append((event.get_extra("chatui_origin"), chat_id))
            return f"messages of {chat_id}"

        async def send(event, text, chat_id):
            self.calls.append(("send", text))
            return "sent"

        self.tools = {
            "feishu_read_messages": SimpleNamespace(handler=read, mcp_client=None),
            "feishu_send_message": SimpleNamespace(handler=send, mcp_client=None),
        }

    def get_func(self, name):
        return self.tools.get(name)


@pytest_asyncio.fixture
async def plugin(tmp_path):
    main = object.__new__(Main)
    tools = Tools()
    jobs = []

    async def add_basic_job(**kwargs):
        jobs.append(kwargs)
        return SimpleNamespace(job_id=f"job-{len(jobs)}")

    main.context = SimpleNamespace(
        cron_manager=SimpleNamespace(
            add_basic_job=add_basic_job, delete_job=AsyncMock()
        ),
        get_llm_tool_manager=lambda: tools,
    )
    main.store = AppStore(tmp_path / "apps")
    main.runner = AppRunner(main.store, tools)
    main.tools, main.jobs = tools, jobs
    yield main
    await main.runner.close()


async def save(plugin, local=True, **changes):
    arguments = {
        "name": "群消息日报",
        "html": "<div id=app></div>",
        "user_confirmed": True,
        "scripts": {"collect.py": COLLECT, "report.py": REPORT},
        "buttons": [
            {"id": "refresh", "label": "刷新", "script": "collect.py"},
            {
                "id": "book",
                "label": "一键预约",
                "script": "report.py",
                "write": True,
                "confirm": "预约 12 个订单",
            },
        ],
        "tools": [{"name": "feishu_read_messages", "write": False}],
        "schedule": {"script": "collect.py", "cron": "0 18 * * *"},
        **changes,
    }
    return await plugin.workbench_save_app(event(local), **arguments)


@pytest.mark.asyncio
async def test_only_local_user_chat_can_create_and_save_apps(plugin):
    assert await plugin.workbench_preview_app(event(False), "日报", "<b>x</b>") == (
        LOCAL_ONLY
    )
    assert await save(plugin, local=False) == LOCAL_ONLY
    assert await plugin.workbench_list_apps(event(False)) == LOCAL_ONLY
    assert plugin.store.all() == []
    # Saving waits for the user's consent to the listed manifest.
    assert "user_confirmed" in await save(plugin, user_confirmed=False)
    assert plugin.store.all() == []

    preview = await plugin.workbench_preview_app(event(True), "日报", "<b>x</b>")
    assert preview["name"] == "app" and preview["data"]["html"] == "<b>x</b>"
    saved = json.loads(await save(plugin))
    (app,) = plugin.store.all()
    assert app["id"] == saved["app_id"] and app["origin"] == "chatui"
    # The future task runs the script directly with the manifest's schedule.
    (job,) = plugin.jobs
    assert job["cron_expression"] == "0 18 * * *"
    assert job["payload"] == {"app_id": app["id"], "script": "collect.py", "args": {}}
    assert app["cron_job_id"] == "job-1"


def test_manifest_buttons_must_run_registered_scripts_and_write_needs_wording():
    base = {"name": "x", "tools": [], "schedule": None}
    with pytest.raises(AppError):
        normalize_manifest(
            scripts={"a.py": ""},
            buttons=[{"id": "b", "script": "other.py"}],
            **base,
        )
    with pytest.raises(AppError):
        normalize_manifest(
            scripts={"a.py": ""},
            buttons=[{"id": "b", "script": "a.py", "write": True}],
            **base,
        )
    with pytest.raises(AppError):
        normalize_manifest(scripts={"../x.py": ""}, buttons=[], **base)


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        ("import json\nprint(json.dumps(", "report.py 第 2 行：语法错误"),
        ("x = 1\nreturn x\n", "report.py 第 2 行：语法错误"),
        ("import json\nimport requests_not_installed_x\n", "report.py 第 2 行"),
        ("from no_such_pkg_x.sub import thing\n", "report.py 第 1 行"),
    ],
)
def test_saving_rejects_scripts_that_do_not_compile_or_import(source, reason):
    with pytest.raises(AppError) as caught:
        normalize_manifest(
            name="x",
            scripts={"report.py": source},
            buttons=[],
            tools=[],
            schedule=None,
        )
    assert reason in str(caught.value)


def test_script_check_accepts_stdlib_helper_and_app_modules_without_running_them(
    tmp_path,
):
    marker = tmp_path / "ran.txt"
    main = (
        "import json, pathlib\nfrom datetime import date\nimport haulbot_app\n"
        "from helpers import fmt\nfrom . import helpers\n"
        f"pathlib.Path({str(marker)!r}).write_text('ran')\n"
    )
    manifest = normalize_manifest(
        name="x",
        scripts={"main.py": main, "helpers.py": "def fmt(v):\n    return v\n"},
        buttons=[],
        tools=[],
        schedule=None,
    )
    assert manifest["scripts"] == ["helpers.py", "main.py"]
    assert not marker.exists()


def test_only_python_scripts_are_accepted():
    with pytest.raises(AppError):
        normalize_manifest(
            name="x", scripts={"run.sh": "echo hi"}, buttons=[], tools=[], schedule=None
        )


@pytest.mark.asyncio
async def test_save_returns_script_problems_to_the_model(plugin):
    result = await save(
        plugin,
        user_confirmed=False,
        scripts={"collect.py": COLLECT, "report.py": "import yaml_x_missing\n"},
    )
    assert "report.py 第 1 行" in result and "yaml_x_missing" in result
    assert plugin.store.all() == []


def test_appending_data_keeps_history(tmp_path):
    store = AppStore(tmp_path)
    app = store.save(
        normalize_manifest(name="x", scripts={}, buttons=[], tools=[], schedule=None),
        "<p>x</p>",
        {},
    )
    store.append_data(app["id"], {"n": 1}, "2026-12-15")
    store.append_data(app["id"], {"n": 2}, "2026-12-16")
    # Updating the page keeps the data area.
    store.save({**store.get(app["id"])}, "<p>y</p>", {}, app_id=app["id"])
    store.append_data(app["id"], {"n": 3})
    assert [record["value"]["n"] for record in store.read_data(app["id"])] == [1, 2, 3]
    assert [record["date"] for record in store.read_data(app["id"])][:2] == [
        "2026-12-15",
        "2026-12-16",
    ]


@pytest.mark.asyncio
async def test_buttons_run_only_registered_scripts_and_writes_need_confirmation(
    plugin,
):
    app_id = json.loads(await save(plugin))["app_id"]
    with pytest.raises(AppError, match="确认"):
        await plugin.press_button(app_id, "book", {}, confirmed=False)
    with pytest.raises(AppError, match="清单"):
        await plugin.press_button(app_id, "rm-rf", {}, confirmed=True)
    with pytest.raises(AppError, match="清单"):
        await plugin.runner.run_script(app_id, "evil.py")

    result = await plugin.press_button(app_id, "book", {}, confirmed=True)
    assert result["ok"] and result["output"] == {"orders": 12}
    assert result["data"][-1]["value"] == {"orders": 12}

    # The script calls a confirmed tool through its own loopback token.
    result = await plugin.press_button(
        app_id, "refresh", {"chat": "oc_9"}, confirmed=False
    )
    assert result["ok"], result["error"]
    assert plugin.tools.calls == [(True, "oc_9")]
    assert result["data"][-1]["value"] == {"messages": "messages of oc_9"}
    # Its own append_data is recorded once; the printed text is not added again.
    assert [record["value"] for record in result["data"]].count("done") == 0
    assert plugin.runner.tokens == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("retry", ["omitted", "empty", "old_confirmation"])
async def test_new_flow_draft_survives_repeated_invalid_changes_and_recovers(
    plugin, retry
):
    flow = await flow_setup(plugin)
    arguments = {**flow.arguments, "name": "Draft D"}
    await plugin.workbench_save_app(event(True), user_confirmed=False, **arguments)
    count = len(plugin.store.all())
    for workflows in ({"run": {"steps": []}}, "not JSON"):
        result = await plugin.workbench_save_app(
            event(True), user_confirmed=True, **{**arguments, "workflows": workflows}
        )
        assert isinstance(result, str) and not result.startswith("{")
    retried = {**arguments}
    if retry == "omitted":
        retried.pop("workflows")
    elif retry == "empty":
        retried["workflows"] = {}
    result = await plugin.workbench_save_app(
        event(True), user_confirmed=True, **retried
    )
    assert isinstance(result, dict) and result["data"]["manifest"]["workflows"]
    assert len(plugin.store.all()) == count
    assert not any(app["name"] == "Draft D" for app in plugin.store.all())
    # A separate new app may reuse the scripts without inheriting this draft.
    ordinary = json.loads(
        await plugin.workbench_save_app(
            event(True),
            user_confirmed=True,
            **{
                key: value
                for key, value in {**arguments, "name": "Independent ordinary"}.items()
                if key != "workflows"
            },
        )
    )
    assert ordinary["saved"] is True
    assert not plugin.store.get(ordinary["app_id"]).get("workflows")
    preview = await plugin.workbench_save_app(
        event(True), user_confirmed=False, **arguments
    )
    saved = json.loads(
        await plugin.workbench_save_app(event(True), user_confirmed=True, **arguments)
    )
    record = plugin.store.get(saved["app_id"])
    assert record["workflows"] == preview["data"]["manifest"]["workflows"]
    assert len(plugin.store.all()) == count + 2
    assert all(
        app.get("workflows") for app in plugin.store.all() if app["name"] == "Draft D"
    )


@pytest.mark.asyncio
async def test_new_flow_draft_concurrent_missing_confirmations_cannot_save_ordinary_and_recovers(
    plugin,
):
    flow = await flow_setup(plugin)
    arguments = {**flow.arguments, "name": "Concurrent D"}
    await plugin.workbench_save_app(event(True), user_confirmed=False, **arguments)
    count = len(plugin.store.all())
    omitted = {key: value for key, value in arguments.items() if key != "workflows"}
    results = await asyncio.gather(
        *[
            plugin.workbench_save_app(event(True), user_confirmed=True, **omitted)
            for _ in range(2)
        ]
    )
    assert all(
        isinstance(result, dict) and result["data"]["manifest"]["workflows"]
        for result in results
    )
    assert len(plugin.store.all()) == count
    assert not any(app["name"] == "Concurrent D" for app in plugin.store.all())
    # Rejected edits invalidate the approval without clearing the flow marker.
    invalid = {**arguments, "workflows": {"run": {"steps": []}}}
    assert isinstance(
        await plugin.workbench_save_app(event(True), user_confirmed=True, **invalid),
        str,
    )
    stale = await plugin.workbench_save_app(
        event(True), user_confirmed=True, **arguments
    )
    assert isinstance(stale, dict) and len(plugin.store.all()) == count
    await plugin.workbench_save_app(event(True), user_confirmed=False, **arguments)
    saved = json.loads(
        await plugin.workbench_save_app(event(True), user_confirmed=True, **arguments)
    )
    assert plugin.store.get(saved["app_id"])["workflows"]
    assert len(plugin.store.all()) == count + 1
    ordinary = json.loads(await save(plugin, name="Unrelated ordinary", schedule=None))
    assert ordinary["saved"] is True and not plugin.store.get(ordinary["app_id"]).get(
        "workflows"
    )


@pytest.mark.asyncio
async def test_waiting_missing_confirmation_keeps_flow_context_after_other_call_saves(
    plugin,
):
    flow = await flow_setup(plugin)
    arguments = {**flow.arguments, "name": "Queued D"}
    await plugin.workbench_save_app(event(True), user_confirmed=False, **arguments)
    count = len(plugin.store.all())
    omitted = {key: value for key, value in arguments.items() if key != "workflows"}
    saved, waiting = await asyncio.gather(
        plugin.workbench_save_app(event(True), user_confirmed=True, **arguments),
        plugin.workbench_save_app(event(True), user_confirmed=True, **omitted),
    )
    assert json.loads(saved)["saved"] is True
    assert isinstance(waiting, dict) and waiting["data"]["manifest"]["workflows"]
    assert len(plugin.store.all()) == count + 1
    assert all(
        app.get("workflows") for app in plugin.store.all() if app["name"] == "Queued D"
    )


@pytest.mark.asyncio
async def test_tokens_are_bound_to_one_app_and_its_confirmed_tools(plugin):
    first = json.loads(await save(plugin))["app_id"]
    second = json.loads(
        await save(
            plugin,
            name="发消息",
            tools=[{"name": "feishu_send_message", "write": True}],
            schedule=None,
        )
    )["app_id"]
    await plugin.runner._ensure_server()
    plugin.runner.tokens["token-a"] = (first, "run-a")

    async def post(path, body, token="token-a"):
        async with aiohttp.ClientSession() as session:
            async with session.post(
                plugin.runner.endpoint + path,
                json=body,
                headers={"Authorization": f"Bearer {token}"},
            ) as response:
                return await response.json()

    # A tool confirmed only for the other app is refused for this token.
    refused = await post("/tool", {"name": "feishu_send_message", "args": {}})
    assert refused["ok"] is False and "清单" in refused["error"]
    assert plugin.tools.calls == []
    # Data calls reach only the token's own app.
    await post("/data/append", {"value": "a"})
    assert plugin.store.read_data(second) == []
    assert plugin.store.read_data(first)[-1]["value"] == "a"
    assert (await post("/data/read", {}, token="forged"))["ok"] is False

    # Deleting an app revokes its live tokens.
    await plugin.delete(first)
    assert (await post("/data/read", {}))["ok"] is False
    assert plugin.store.all()[0]["id"] == second


@pytest.mark.asyncio
async def test_write_tools_must_be_confirmed_as_writes(plugin):
    app_id = json.loads(
        await save(
            plugin,
            tools=[{"name": "feishu_send_message", "write": False}],
            schedule=None,
        )
    )["app_id"]
    from astrbot.builtin_stars.haulbot_workbench.runner import call_tool

    with pytest.raises(AppError, match="写操作"):
        await call_tool(
            plugin.tools,
            plugin.store.get(app_id),
            "feishu_send_message",
            {"text": "hi", "chat_id": "oc_1"},
            "run",
        )
    assert plugin.tools.calls == []


@pytest.mark.asyncio
async def test_scheduled_runs_use_the_registered_script_and_report_failures(plugin):
    app_id = json.loads(await save(plugin))["app_id"]
    await plugin._run_scheduled(app_id, "report.py")
    assert plugin.store.read_data(app_id)[-1]["value"] == {"orders": 12}
    with pytest.raises(AppError):
        await plugin._run_scheduled(app_id, "missing.py")


SEND = """
import haulbot_app
print(haulbot_app.call_tool("feishu_send_message", text="日报", chat_id="oc_1"))
"""


async def save_sender(plugin):
    return json.loads(
        await save(
            plugin,
            name="发日报",
            scripts={"send.py": SEND},
            buttons=[
                {"id": "peek", "label": "看看", "script": "send.py"},
                {
                    "id": "send",
                    "label": "发送",
                    "script": "send.py",
                    "write": True,
                    "confirm": "向群发送日报",
                },
            ],
            tools=[{"name": "feishu_send_message", "write": True}],
            schedule=None,
        )
    )["app_id"]


@pytest.mark.asyncio
async def test_write_tools_run_only_from_a_confirmed_write_button_or_schedule(plugin):
    app_id = await save_sender(plugin)
    # A read button running the same script cannot write.
    result = await plugin.press_button(app_id, "peek", {}, confirmed=True)
    assert not result["ok"] and "写操作按钮确认" in result["error"]
    # Neither can the chat model's run tool.
    result = json.loads(
        await plugin.workbench_run_app_script(event(True), app_id, "send.py")
    )
    assert not result["ok"] and "写操作按钮确认" in result["error"]
    assert plugin.tools.calls == []

    result = await plugin.press_button(app_id, "send", {}, confirmed=True)
    assert result["ok"], result["error"]
    assert plugin.tools.calls == [("send", "日报")]
    await plugin._run_scheduled(app_id, "send.py")
    assert plugin.tools.calls[-1] == ("send", "日报")
    assert plugin.runner._write_runs == set()


@pytest.mark.asyncio
async def test_saving_first_returns_the_scripts_for_the_user_to_confirm(plugin):
    pending = json.loads(await save(plugin, user_confirmed=False))
    assert pending["saved"] is False
    assert pending["script_sources"]["collect.py"] == COLLECT
    assert pending["manifest"]["buttons"][1]["write"] is True
    assert plugin.store.all() == []


@pytest.mark.asyncio
async def test_scripts_get_only_runtime_environment(plugin, monkeypatch):
    monkeypatch.setenv("HAULBOT_SECRET_SETTING", "secret")
    monkeypatch.setenv("LANG", "zh_CN.UTF-8")
    app_id = json.loads(
        await save(
            plugin,
            scripts={
                "env.py": "import json, os\nprint(json.dumps(sorted(os.environ)))\n"
            },
            buttons=[],
            tools=[],
            schedule=None,
        )
    )["app_id"]
    result = await plugin.runner.run_script(app_id, "env.py")
    assert "HAULBOT_SECRET_SETTING" not in result["output"]
    assert {
        "LANG",
        "PATH",
        "HAULBOT_APP_TOKEN",
        "HAULBOT_APP_ENDPOINT",
        "PYTHONUTF8",
        "PYTHONNOUSERSITE",
    } <= set(result["output"])


@pytest.mark.asyncio
async def test_script_output_is_capped_while_reading(plugin, monkeypatch):
    from astrbot.builtin_stars.haulbot_workbench import runner

    monkeypatch.setattr(runner, "MAX_OUTPUT", 10)
    app_id = json.loads(
        await save(
            plugin,
            scripts={"big.py": "print('x' * 100000)\nprint('tail')\n"},
            buttons=[],
            tools=[],
            schedule=None,
        )
    )["app_id"]
    result = await plugin.runner.run_script(app_id, "big.py")
    assert result["ok"] and result["output"] == "x" * 10


@pytest.mark.asyncio
async def test_dashboard_api_accepts_only_the_login_session(plugin):
    from starlette.requests import Request

    from astrbot.api.web import PluginRequest, bind_request_context

    app_id = json.loads(await save(plugin))["app_id"]

    async def call(handler, via, username, body=b"{}", **params):
        async def receive():
            return {"type": "http.request", "body": body}

        request = PluginRequest(
            Request(
                {
                    "type": "http",
                    "method": "POST",
                    "path": "/haulbot_workbench/apps",
                    "headers": [(b"content-type", b"application/json")],
                    "query_string": b"",
                },
                receive,
            ),
            username=username,
            auth_via=via,
        )
        with bind_request_context(request):
            return await handler(**params)

    for via, username in (("api_key", "api_key:k1"), ("jwt", "api_key:k1")):
        for handler, params, body in (
            (plugin.list_apps, {}, b"{}"),
            (plugin.get_app, {"app_id": app_id}, b"{}"),
            (plugin.rename_app, {"app_id": app_id}, b'{"name": "x"}'),
            (plugin.delete_app, {"app_id": app_id}, b"{}"),
            (
                plugin.run_action,
                {"app_id": app_id},
                b'{"button": "book", "confirmed": true}',
            ),
        ):
            response = await call(handler, via, username, body, **params)
            assert response.status_code == 403, (via, handler.__name__)
    (app,) = plugin.store.all()
    assert app["name"] == "群消息日报" and plugin.store.read_data(app_id) == []

    response = await call(plugin.list_apps, "jwt", "haulbot")
    assert json.loads(response.body)["data"][0]["id"] == app_id


QUERY = """import json, haulbot_app
print(json.dumps(haulbot_app.call_tool("read_records", **haulbot_app.read_args())))
"""
OPTIONS = """import json, haulbot_app
print(json.dumps(haulbot_app.call_tool("read_options", **haulbot_app.read_args())))
"""
COMMIT = """import json, haulbot_app
print(json.dumps(haulbot_app.call_tool("commit_record", **haulbot_app.read_args())))
"""
PREPARE_QUERY = """import json, haulbot_app
context = haulbot_app.read_args()
assert "run_id" not in context and "cursor" not in context
print(json.dumps({"items": [{"item_key": "source", "input": context["args"],
    "decision": "satisfied", "reason": "Read this batch"}]}))
"""
PREPARE_OPTIONS = """import json, haulbot_app
context = haulbot_app.read_args()
items = []
for key, rows in context["snapshots"]["A"].items():
    row = rows[0]
    items.append({"item_key": key, "input": {"key": key, "weight": row["weight"]},
                  "decision": "satisfied", "reason": "Current source record"})
print(json.dumps({"items": items}))
"""
PREPARE_COMMIT = """import json, haulbot_app
context = haulbot_app.read_args()
items = []
for key, rows in context["snapshots"]["B"].items():
    source = context["snapshots"]["A"][key][0]
    candidates = []
    for row in rows:
        candidates.append({"candidate_key": row["option"],
            "input": {"key": key, "choice": row["option"]},
            "ai_input": {"note": source["note"], "description": row["description"],
                         "undeclared": "must not reach the model"},
            "sort_values": {"quote": row["quote"]},
            "decision": "unknown" if source["note"] == "missing evidence" else
                        "satisfied" if row["capacity"] >= source["weight"] else "unsatisfied",
            "reason": "Missing historical evidence" if source["note"] == "missing evidence"
                      else "Capacity sufficient" if row["capacity"] >= source["weight"] else "Over capacity"})
    items.append({"item_key": key, "candidates": candidates})
print(json.dumps({"items": items}))
"""


async def flow_setup(
    plugin,
    *,
    ai=None,
    query=QUERY,
    commit=COMMIT,
    multiple=False,
    prepare_query=PREPARE_QUERY,
    prepare_commit=PREPARE_COMMIT,
):
    """Save independent original actions and create D through the real chat tool."""
    calls = []

    async def read_records(event, **args):
        calls.append(("A", event.unified_msg_origin, args))
        return [
            {"key": "1", "weight": 2, "note": "quiet vehicle required"},
            {"key": "2", "weight": 20, "note": "ordinary"},
            {"key": "3", "weight": 2, "note": "missing evidence"},
        ]

    async def read_options(event, key, weight):
        calls.append(("B", event.unified_msg_origin, {"key": key, "weight": weight}))
        options = [
            {
                "key": key,
                "option": "high",
                "capacity": 5,
                "quote": 20,
                "description": "quiet",
            }
        ]
        if multiple:
            options.insert(
                0,
                {
                    "key": key,
                    "option": "low",
                    "capacity": 5,
                    "quote": 10,
                    "description": "noisy",
                },
            )
        return options

    async def commit_record(event, key, choice):
        calls.append(("C", event.unified_msg_origin, {"key": key, "choice": choice}))
        return {"receipt": {"number": f"REC-{key}-{choice}"}}

    for name, handler in (
        ("read_records", read_records),
        ("read_options", read_options),
        ("commit_record", commit_record),
    ):
        plugin.tools.tools[name] = SimpleNamespace(
            handler=handler, mcp_client=None, active=True
        )

    async def original(name, source, tool, write=False):
        return json.loads(
            await save(
                plugin,
                name=name,
                scripts={"action.py": source},
                buttons=[
                    {
                        "id": "action",
                        "script": "action.py",
                        "write": write,
                        "confirm": "Commit this record" if write else "",
                    }
                ],
                tools=[{"name": tool, "write": write}],
                schedule=None,
            )
        )["app_id"]

    app_a = await original("Source", query, "read_records")
    app_b = await original("Options", OPTIONS, "read_options")
    app_c = await original("Commit", commit, "commit_record", True)
    row_schema = {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "key": {"type": "string"},
                "weight": {"type": "number"},
                "note": {"type": "string"},
            },
            "required": ["key", "weight", "note"],
        },
    }
    option_schema = {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "key": {"type": "string"},
                "option": {"type": "string"},
                "capacity": {"type": "number"},
                "quote": {"type": "number"},
                "description": {"type": "string"},
            },
            "required": ["key", "option", "capacity", "quote", "description"],
        },
    }
    receipt_schema = {
        "type": "object",
        "properties": {
            "receipt": {
                "type": "object",
                "properties": {"number": {"type": "string"}},
                "required": ["number"],
            }
        },
        "required": ["receipt"],
    }
    steps = []
    for alias, target, schema, join, receipt in (
        ("A", app_a, row_schema, "key", ""),
        ("B", app_b, option_schema, "key", ""),
        ("C", app_c, receipt_schema, "input.key", "receipt.number"),
    ):
        steps.append(
            {
                "alias": alias,
                "app_id": target,
                "action_id": "action",
                "prepare_script": f"prepare_{alias}.py",
                "input_mapping": f"Current {alias} fields",
                "rules": f"User rules for {alias}",
                "output_schema": schema,
                "join_key": join,
                "receipt_field": receipt,
                "ai": ai if alias == "C" else None,
                "sort": [{"field": "quote", "direction": "asc"}]
                if alias == "C"
                else [],
            }
        )
    arguments = {
        "name": "D",
        "html": "<button>Run batch</button>",
        "scripts": {
            "prepare_A.py": prepare_query,
            "prepare_B.py": PREPARE_OPTIONS,
            "prepare_C.py": prepare_commit,
        },
        "buttons": [{"id": "run", "script": "prepare_A.py"}],
        "tools": [],
        "workflows": {"run": {"steps": steps}},
    }
    preview = await plugin.workbench_save_app(
        event(True), user_confirmed=False, **arguments
    )
    assert preview["name"] == "app" and preview["data"]["title"] == "D"
    saved = json.loads(
        await plugin.workbench_save_app(event(True), user_confirmed=True, **arguments)
    )
    assert saved["saved"] is True
    return SimpleNamespace(
        id=saved["app_id"],
        a=app_a,
        b=app_b,
        c=app_c,
        calls=calls,
        preview=preview,
        arguments=arguments,
    )


async def next_flow(plugin, flow, result, confirm=True, user="local"):
    return await plugin._flows().resume(
        flow.id,
        result["run_id"],
        result["next"]["cursor"],
        user,
        confirm if result["next"]["type"] == "confirm" else None,
    )


async def finish_flow(plugin, flow, *, confirm=True):
    result = await plugin.press_button(
        flow.id, "run", {"batch": "current"}, confirmed=True
    )
    for _ in range(30):
        if result["next"] is None:
            return result
        result = await next_flow(plugin, flow, result, confirm)
    raise AssertionError("Flow did not finish")


@pytest.mark.asyncio
async def test_flow_real_chat_preview_and_changed_confirmation_reopens_view(plugin):
    from astrbot.core.platform.astr_message_event import AstrMessageEvent

    flow = await flow_setup(plugin)
    data = flow.preview["data"]
    assert data["html"] == flow.arguments["html"]
    assert data["script_sources"] == flow.arguments["scripts"]
    assert set(data["script_sources"]) == {
        "prepare_A.py",
        "prepare_B.py",
        "prepare_C.py",
    }
    pending = json.loads(flow.preview["text"])
    assert pending["manifest"] == data["manifest"]
    steps = data["manifest"]["workflows"]["run"]["steps"]
    assert [step["write"] for step in steps] == [False, False, True]
    assert all(len(step["definition_hash"]) == 64 for step in steps)
    stored = plugin.store.get(flow.id)
    assert stored["workflows"] == data["manifest"]["workflows"]
    local_event = event(True)
    local_event.view_result = lambda **kwargs: AstrMessageEvent.view_result(
        local_event, **kwargs
    )
    actual_view = await plugin.workbench_save_app(
        local_event, user_confirmed=False, **flow.arguments
    )
    assert (
        actual_view.data == data
        and actual_view.name == "app"
        and actual_view.title == "D"
    )
    # A confirmed call without an exact preceding preview cannot silently save.
    changed = {**flow.arguments, "app_id": flow.id}
    first = await plugin.workbench_save_app(
        event(True), user_confirmed=False, **changed
    )
    altered = {**changed, "html": "<p>Changed</p>"}
    reopened = await plugin.workbench_save_app(
        event(True), user_confirmed=True, **altered
    )
    assert reopened["data"]["html"] == "<p>Changed</p>"
    assert plugin.store.html(flow.id) == first["data"]["html"]
    assert json.loads(
        await plugin.workbench_save_app(event(True), user_confirmed=True, **altered)
    )["saved"]
    # Changes in an original action also invalidate a D preview.
    await plugin.workbench_save_app(event(True), user_confirmed=False, **altered)
    plugin.store.update(
        flow.c,
        buttons=[{**plugin.store.get(flow.c)["buttons"][0], "label": "Changed action"}],
    )
    reopened = await plugin.workbench_save_app(
        event(True), user_confirmed=True, **altered
    )
    assert (
        reopened["data"]["manifest"]["workflows"]["run"]["steps"][-1]["label"]
        == "Changed action"
    )


@pytest.mark.asyncio
async def test_flow_actual_mapping_rules_and_per_business_item_summary(plugin):
    flow = await flow_setup(plugin, ai={"enabled": False})
    plugin.context.llm_generate = AsyncMock(
        side_effect=AssertionError("AI is disabled")
    )
    result = await finish_flow(plugin, flow)
    assert result["kind"] == "workbench_flow" and result["next"] is None
    assert result["summary"] == {"success": 1, "skipped": 1, "pending": 1}
    assert {item["item_key"]: item["status"] for item in result["items"]} == {
        "1": "success",
        "2": "skipped",
        "3": "pending",
    }
    success = next(item for item in result["items"] if item["status"] == "success")
    assert success["business_id"] == "REC-1-high"
    assert success["output"] == {"receipt": {"number": "REC-1-high"}}
    assert [call[0] for call in flow.calls].count("A") == 1
    assert [call[0] for call in flow.calls].count("B") == 3
    assert [call for call in flow.calls if call[0] == "C"] == [
        (
            "C",
            f"haulbot_workbench:FriendMessage:{flow.c}",
            {"key": "1", "choice": "high"},
        )
    ]
    assert all("cursor" not in event for event in result["events"])
    assert plugin.store.read_data(flow.id) == []
    assert (
        len(plugin.store.read_data(flow.a)) == 1
        and len(plugin.store.read_data(flow.b)) == 3
    )
    assert len(plugin.store.read_data(flow.c)) == 1
    plugin.context.llm_generate.assert_not_awaited()


AI = {
    "enabled": True,
    "fields": ["note", "description"],
    "criterion": "Match the stated noise requirement",
    "chat_provider_id": "fake-model",
}


@pytest.mark.asyncio
async def test_flow_multi_candidate_ai_before_sort_only_winner_parameters_are_written(
    plugin,
):
    flow = await flow_setup(plugin, ai=AI, multiple=True)
    prompts = []

    async def generate(**kwargs):
        assert kwargs.keys() == {"chat_provider_id", "prompt", "system_prompt"}
        prompt = json.loads(kwargs["prompt"])
        prompts.append(prompt)
        assert prompt["fields"].keys() == {"note", "description"}
        satisfied = prompt["fields"]["description"] == "quiet"
        return SimpleNamespace(
            completion_text=json.dumps(
                {
                    "decision": "satisfied" if satisfied else "unsatisfied",
                    "reason": "Quiet description matches"
                    if satisfied
                    else "Noisy description conflicts",
                    "evidence": prompt["fields"],
                }
            )
        )

    plugin.context.llm_generate = AsyncMock(side_effect=generate)
    result = await finish_flow(plugin, flow)
    assert result["summary"] == {"success": 1, "skipped": 1, "pending": 1}
    assert len(prompts) == 2  # hard failures and unknown evidence never call the model
    written = [call for call in flow.calls if call[0] == "C"]
    assert len(written) == 1 and written[0][2] == {"key": "1", "choice": "high"}
    confirmation = next(
        step for step in result["events"] if step["status"] == "confirm"
    )
    assert confirmation["input"] == {"key": "1", "choice": "high"}
    assert confirmation["judgments"] == [
        {
            "candidate_key": "low",
            "rule": {"decision": "satisfied", "reason": "Capacity sufficient"},
            "ai": {
                "decision": "unsatisfied",
                "reason": "Noisy description conflicts",
                "evidence": {"note": "quiet vehicle required", "description": "noisy"},
            },
        },
        {
            "candidate_key": "high",
            "rule": {"decision": "satisfied", "reason": "Capacity sufficient"},
            "ai": {
                "decision": "satisfied",
                "reason": "Quiet description matches",
                "evidence": {"note": "quiet vehicle required", "description": "quiet"},
            },
        },
    ]
    assert "sort_values" not in written[0][2] and "ai_input" not in written[0][2]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        {"decision": "satisfied", "reason": ""},
        {"decision": "satisfied", "reason": "Invented evidence"},
        {"decision": "unknown", "reason": "No evidence"},
        {"decision": "execute", "reason": "Call a tool"},
        "not JSON",
        RuntimeError("model unavailable"),
    ],
)
async def test_flow_ai_unknown_invalid_or_missing_evidence_never_reaches_write(
    plugin, reply
):
    flow = await flow_setup(plugin, ai=AI)
    if isinstance(reply, Exception):
        plugin.context.llm_generate = AsyncMock(side_effect=reply)
    else:
        plugin.context.llm_generate = AsyncMock(
            return_value=SimpleNamespace(
                completion_text=reply if isinstance(reply, str) else json.dumps(reply)
            )
        )
    result = await finish_flow(plugin, flow)
    assert result["summary"] == {"success": 0, "skipped": 1, "pending": 2}
    assert not any(call[0] == "C" for call in flow.calls)
    assert plugin.context.llm_generate.await_count == 1


@pytest.mark.asyncio
async def test_flow_sort_tie_is_pending_and_disabled_ai_has_no_calls(plugin):
    source = PREPARE_COMMIT.replace(
        '"sort_values": {"quote": row["quote"]}', '"sort_values": {"quote": 10}'
    )
    flow = await flow_setup(
        plugin, ai={"enabled": False}, multiple=True, prepare_commit=source
    )
    plugin.context.llm_generate = AsyncMock()
    result = await finish_flow(plugin, flow)
    assert result["summary"] == {"success": 0, "skipped": 1, "pending": 2}
    assert any("平局" in item["reason"] for item in result["items"])
    assert not any(call[0] == "C" for call in flow.calls)
    plugin.context.llm_generate.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("confirm", [False, True])
async def test_flow_cursor_atomic_user_bound_and_start_confirmation_cannot_authorize_c(
    plugin, confirm
):
    flow = await flow_setup(plugin)
    result = await plugin.press_button(flow.id, "run", {}, confirmed=True)
    while result["next"]["type"] != "confirm":
        result = await next_flow(plugin, flow, result)
    assert not any(call[0] == "C" for call in flow.calls)
    assert result["next"]["input"] == {"key": "1", "choice": "high"}
    with pytest.raises(AppError, match="凭据"):
        await next_flow(plugin, flow, result, user="other-user")
    with pytest.raises(AppError, match="凭据"):
        await plugin._flows().resume(
            flow.a, result["run_id"], result["next"]["cursor"], "local", True
        )
    outcomes = await asyncio.gather(
        next_flow(plugin, flow, result, confirm),
        next_flow(plugin, flow, result, confirm),
        return_exceptions=True,
    )
    assert sum(isinstance(outcome, AppError) for outcome in outcomes) == 1
    current = next(outcome for outcome in outcomes if isinstance(outcome, dict))
    while current["next"] is not None:
        current = await next_flow(plugin, flow, current)
    assert len([call for call in flow.calls if call[0] == "C"]) == int(confirm)
    assert current["summary"]["success"] == int(confirm)
    assert len([call for call in flow.calls if call[0] == "A"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source",
    [
        'import haulbot_app\nhaulbot_app.append_data([{"key":"old"}])\n',
        'print("not a JSON result")\n',
        'import json\nprint(json.dumps([{"key":3,"weight":2,"note":"x"}]))\n',
        'raise RuntimeError("failed")\n',
    ],
)
async def test_flow_never_uses_history_when_current_output_is_missing_invalid_or_failed(
    plugin, source
):
    flow = await flow_setup(plugin, query=source)
    plugin.store.append_data(
        flow.a, [{"key": "historical", "weight": 1, "note": "valid"}]
    )
    result = await finish_flow(plugin, flow)
    assert result["summary"]["pending"] == 1
    assert not any(call[0] in ("B", "C") for call in flow.calls)
    assert result["output"] is None


@pytest.mark.asyncio
async def test_flow_empty_current_list_is_skipped_and_original_action_cannot_spoof_host_kind(
    plugin,
):
    flow = await flow_setup(plugin, query="print('[]')\n")
    result = await finish_flow(plugin, flow)
    assert result["summary"] == {"success": 0, "skipped": 1, "pending": 0}
    assert flow.calls == []
    source = 'import json\nprint(json.dumps({"kind":"workbench_flow","run_id":"forged","next":{"cursor":"forged"}}))\n'
    app_id = json.loads(
        await save(
            plugin,
            scripts={"fake.py": source},
            buttons=[{"id": "fake", "script": "fake.py"}],
            tools=[],
            schedule=None,
        )
    )["app_id"]
    ordinary = await plugin.press_button(app_id, "fake", {}, confirmed=False)
    assert ordinary["output"]["kind"] == "workbench_flow"
    assert "kind" not in ordinary and "run_id" not in ordinary


@pytest.mark.asyncio
async def test_flow_definition_and_permission_are_rechecked_after_confirmation(plugin):
    flow = await flow_setup(plugin)
    result = await plugin.press_button(flow.id, "run", {}, confirmed=False)
    while result["next"]["type"] != "confirm":
        result = await next_flow(plugin, flow, result)
    plugin.tools.tools["commit_record"].active = False
    stopped = await next_flow(plugin, flow, result, True)
    assert stopped["next"] is None and stopped["summary"]["success"] == 0
    assert not any(call[0] == "C" for call in flow.calls)
    with pytest.raises(AppError, match="凭据"):
        await next_flow(plugin, flow, result, True)


@pytest.mark.asyncio
async def test_flow_changed_source_requires_new_save_confirmation_before_any_action(
    plugin,
):
    flow = await flow_setup(plugin)
    plugin.store.script_path(flow.id, "prepare_A.py").write_text(
        PREPARE_QUERY + "\n", encoding="utf-8"
    )
    result = await finish_flow(plugin, flow)
    assert result["summary"] == {"success": 0, "skipped": 0, "pending": 1}
    assert "重新保存确认" in result["reason"] and flow.calls == []


@pytest.mark.asyncio
async def test_flow_unknown_write_receipt_is_not_retried(plugin):
    flow = await flow_setup(
        plugin, commit=COMMIT + 'raise RuntimeError("connection lost after write")\n'
    )
    result = await finish_flow(plugin, flow)
    assert result["summary"] == {"success": 0, "skipped": 1, "pending": 2}
    assert len([call for call in flow.calls if call[0] == "C"]) == 1
    assert any("回执未知" in item["reason"] for item in result["items"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation",
    [
        "read_data()",
        "append_data({'bad': 1})",
        "call_tool('commit_record', key='1', choice='bad')",
    ],
)
async def test_flow_prepare_has_no_host_history_or_write_capability(plugin, operation):
    flow = await flow_setup(
        plugin, prepare_query=f"import haulbot_app\nhaulbot_app.{operation}\n"
    )
    result = await finish_flow(plugin, flow)
    assert result["summary"] == {"success": 0, "skipped": 0, "pending": 1}
    assert flow.calls == [] and plugin.store.read_data(flow.id) == []
    assert plugin.runner._prepare_runs == set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mutation", ["missing", "self", "recursive", "undeclared", "schema"]
)
async def test_flow_save_rejects_invalid_or_recursive_references(plugin, mutation):
    flow = await flow_setup(plugin)
    arguments = copy.deepcopy(flow.arguments)
    arguments["app_id"] = flow.id
    step = arguments["workflows"]["run"]["steps"][0]
    if mutation == "missing":
        step["app_id"] = "f" * 32
    elif mutation == "self":
        step["app_id"] = flow.id
    elif mutation == "recursive":
        step["app_id"], step["action_id"] = flow.id, "run"
        arguments["app_id"] = ""
    elif mutation == "undeclared":
        step["action_id"] = "not_registered"
    else:
        step["output_schema"] = {
            "type": "object",
            "$ref": "https://invalid.example/schema",
        }
    result = await plugin.workbench_save_app(
        event(True), user_confirmed=False, **arguments
    )
    assert isinstance(result, str)
    assert len(plugin.store.all()) == 4


@pytest.mark.asyncio
async def test_flow_api_keeps_original_envelope_and_rejects_client_target_replacement(
    plugin,
):
    from starlette.requests import Request

    from astrbot.api.web import PluginRequest, bind_request_context

    flow = await flow_setup(plugin)

    async def post(body, user="user-a", via="jwt"):
        async def receive():
            return {"type": "http.request", "body": json.dumps(body).encode()}

        req = PluginRequest(
            Request(
                {
                    "type": "http",
                    "method": "POST",
                    "path": "/test",
                    "headers": [(b"content-type", b"application/json")],
                    "query_string": b"",
                },
                receive,
            ),
            username=user,
            auth_via=via,
        )
        with bind_request_context(req):
            return await plugin.run_action(flow.id)

    forbidden = await post({"button": "run"}, via="api_key")
    assert forbidden.status_code == 403 and flow.calls == []
    response = await post({"button": "run", "args": {}, "confirmed": True})
    payload = json.loads(response.body)
    assert payload["status"] == "ok" and payload["data"]["kind"] == "workbench_flow"
    result = payload["data"]
    body = {"run_id": result["run_id"], "cursor": result["next"]["cursor"]}
    assert (await post({**body, "args": {"forged": True}})).status_code == 400
    assert (await post(body, user="user-b")).status_code == 400
    assert (await post(body)).status_code == 200


async def resave_flow(plugin, flow):
    arguments = {**flow.arguments, "app_id": flow.id}
    preview = await plugin.workbench_save_app(
        event(True), user_confirmed=False, **arguments
    )
    assert preview["data"]["manifest"]["workflows"]
    assert json.loads(
        await plugin.workbench_save_app(event(True), user_confirmed=True, **arguments)
    )["saved"]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["2", "", " ", None, True, [], {}])
async def test_flow_rejects_wrong_or_invalid_input_key_before_write_confirmation(
    plugin, key
):
    source = PREPARE_COMMIT.replace(
        '"input": {"key": key, "choice": row["option"]}',
        f'"input": {{"key": {key!r}, "choice": row["option"]}}',
    )
    flow = await flow_setup(plugin, prepare_commit=source)
    result = await finish_flow(plugin, flow)
    assert result["summary"] == {"success": 0, "skipped": 1, "pending": 2}
    assert not any(call[0] == "C" for call in flow.calls)
    assert not any(step["status"] == "confirm" for step in result["events"])
    failed = next(item for item in result["items"] if item["item_key"] == "1")
    assert "参数关联键" in failed["reason"]


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", [None, {}, {"run": {"steps": []}}])
@pytest.mark.parametrize("existing", [False, True])
async def test_flow_preview_missing_empty_or_changed_workflows_cannot_drop_flow(
    plugin,
    replacement,
    existing,
):
    flow = await flow_setup(plugin)
    arguments = {**flow.arguments, **({"app_id": flow.id} if existing else {})}
    await plugin.workbench_save_app(event(True), user_confirmed=False, **arguments)
    changed = {**arguments}
    if replacement is None:
        changed.pop("workflows")
    else:
        changed["workflows"] = replacement
    previous_app = plugin.store.get(flow.id)
    response = await plugin.workbench_save_app(
        event(True), user_confirmed=True, **changed
    )
    assert plugin.store.get(flow.id) == previous_app
    assert len(plugin.store.all()) == 4
    if replacement is None or replacement == {}:
        assert response["data"]["manifest"]["workflows"]
    else:
        assert isinstance(response, str) and "流程需包含" in response
        # Even a rejected change consumes the previous approval.
        response = await plugin.workbench_save_app(
            event(True), user_confirmed=True, **arguments
        )
        assert isinstance(response, dict) and response["data"]["manifest"]["workflows"]


@pytest.mark.asyncio
async def test_flow_preview_workflow_rule_change_requires_exact_new_preview(plugin):
    flow = await flow_setup(plugin)
    arguments = {**flow.arguments, "app_id": flow.id}
    await plugin.workbench_save_app(event(True), user_confirmed=False, **arguments)
    changed = copy.deepcopy(arguments)
    changed["workflows"]["run"]["steps"][0]["rules"] = "Changed source rule"
    response = await plugin.workbench_save_app(
        event(True), user_confirmed=True, **changed
    )
    assert (
        response["data"]["manifest"]["workflows"]["run"]["steps"][0]["rules"]
        == "Changed source rule"
    )
    assert (
        plugin.store.get(flow.id)["workflows"]["run"]["steps"][0]["rules"]
        != "Changed source rule"
    )
    reverted = await plugin.workbench_save_app(
        event(True), user_confirmed=True, **arguments
    )
    assert isinstance(reverted, dict)


@pytest.mark.asyncio
async def test_existing_flow_without_pending_preview_cannot_be_cleared_by_omission(
    plugin,
):
    flow = await flow_setup(plugin)
    arguments = {
        key: value for key, value in flow.arguments.items() if key != "workflows"
    }
    response = await plugin.workbench_save_app(
        event(True), user_confirmed=True, app_id=flow.id, **arguments
    )
    assert (
        response["data"]["manifest"]["workflows"]
        == plugin.store.get(flow.id)["workflows"]
    )
    # Another conversation cannot consume this preview's confirmation.
    other = event(True)
    other.unified_msg_origin = "another-conversation"
    response = await plugin.workbench_save_app(
        other, user_confirmed=True, app_id=flow.id, **flow.arguments
    )
    assert isinstance(response, dict)
    ordinary = json.loads(await save(plugin, schedule=None))
    assert ordinary["saved"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("alias", ["A", "B"])
async def test_flow_wrapped_empty_rows_skip_first_or_intermediate_step(plugin, alias):
    flow = await flow_setup(
        plugin, query="print('{\"rows\":[]}')\n" if alias == "A" else QUERY
    )
    target = flow.a if alias == "A" else flow.b
    app = plugin.store.get(target)
    sources = {"action.py": "print('{\"rows\":[]}')\n"}
    plugin.store.save(app, "<p>Wrapped result</p>", sources, app_id=target)
    step = next(
        step
        for step in flow.arguments["workflows"]["run"]["steps"]
        if step["alias"] == alias
    )
    step["output_schema"] = {
        "type": "object",
        "properties": {
            "rows": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"id": {"type": "string"}},
                    "required": ["id"],
                },
            }
        },
        "required": ["rows"],
    }
    step["join_key"] = "rows.id"
    await resave_flow(plugin, flow)
    result = await finish_flow(plugin, flow)
    assert result["summary"] == {
        "success": 0,
        "skipped": 1 if alias == "A" else 3,
        "pending": 0,
    }
    assert result["next"] is None
    assert not any(call[0] == "C" for call in flow.calls)
    if alias == "A":
        assert flow.calls == []
    assert all(item["output"] == {"rows": []} for item in result["items"])


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["before_confirmation", "during_launch"])
async def test_flow_concurrent_save_cannot_replace_verified_entry_or_dependency(
    plugin,
    monkeypatch,
    phase,
):
    from pathlib import Path

    from astrbot.builtin_stars.haulbot_workbench import runner

    flow = await flow_setup(plugin)
    original_app = plugin.store.get(flow.c)
    sources = {
        "action.py": """import json, haulbot_app
from dependency import selected
args = haulbot_app.read_args()
args["choice"] = selected()
print(json.dumps(haulbot_app.call_tool("commit_record", **args)))
""",
        "dependency.py": 'def selected():\n    return "verified"\n',
    }
    manifest = normalize_manifest(
        name=original_app["name"],
        scripts=sources,
        buttons=original_app["buttons"],
        tools=original_app["tools"],
        schedule=None,
    )
    plugin.store.save(
        {**manifest, "origin": "chatui"}, "<p>Original</p>", sources, app_id=flow.c
    )
    await resave_flow(plugin, flow)
    result = await plugin.press_button(flow.id, "run", {}, confirmed=False)
    while result["next"]["type"] != "confirm":
        result = await next_flow(plugin, flow, result)
    replacement = {
        "action.py": sources["action.py"].replace(
            'args["choice"] = selected()',
            'args["key"] = "2"\nargs["choice"] = selected()',
        ),
        "dependency.py": 'def selected():\n    return "unconfirmed"\n',
    }
    changed = asyncio.Event()
    temporary_paths = []

    async def update():
        await asyncio.to_thread(
            plugin.store.save,
            {**manifest, "origin": "chatui"},
            "<p>Replacement</p>",
            replacement,
            app_id=flow.c,
        )
        changed.set()

    if phase == "before_confirmation":
        await update()
    else:
        spawn = runner.asyncio.create_subprocess_exec

        async def concurrent_spawn(*command, **kwargs):
            if kwargs["env"]["HAULBOT_APP_ID"] == flow.c:
                temporary_paths.append(Path(command[-1]))
                await update()
            return await spawn(*command, **kwargs)

        monkeypatch.setattr(runner.asyncio, "create_subprocess_exec", concurrent_spawn)
    result = await next_flow(plugin, flow, result, True)
    while result["next"] is not None:
        result = await next_flow(plugin, flow, result)
    assert changed.is_set()
    writes = [call for call in flow.calls if call[0] == "C"]
    if phase == "before_confirmation":
        assert writes == []
    else:
        assert len(writes) == 1 and writes[0][2] == {"key": "1", "choice": "verified"}
        assert temporary_paths and all(not path.exists() for path in temporary_paths)
    assert any("重新保存确认" in item["reason"] for item in result["items"])
    assert plugin.runner.tokens == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "order", ["full_full", "missing_full", "same_digest_new_version", "stale_invalid"]
)
async def test_queued_confirmation_cannot_approve_a_later_preview(
    plugin, monkeypatch, order
):
    import threading

    flow = await flow_setup(plugin)
    arguments = {**flow.arguments, "name": "Versioned draft"}
    await plugin.workbench_save_app(event(True), user_confirmed=False, **arguments)
    if order in ("full_full", "missing_full"):
        invalid = {**arguments, "workflows": {"run": {"steps": []}}}
        assert isinstance(
            await plugin.workbench_save_app(
                event(True), user_confirmed=True, **invalid
            ),
            str,
        )
    count = len(plugin.store.all())
    entered, release = threading.Event(), threading.Event()
    normalize = plugin._flows().normalize
    block_next = True

    def blocked_normalize(*args):
        nonlocal block_next
        if block_next:
            block_next = False
            entered.set()
            assert release.wait(5), "test did not release normalization"
        return normalize(*args)

    monkeypatch.setattr(plugin._flows(), "normalize", blocked_normalize)
    first_arguments = {**arguments}
    if order == "missing_full":
        first_arguments.pop("workflows")
    first_queued, second_queued = asyncio.Event(), asyncio.Event()
    second_arguments = (
        {**arguments, "workflows": {"run": {"steps": []}}}
        if order == "stale_invalid"
        else arguments
    )

    async def request(queued, supplied, confirmed=True):
        queued.set()
        return await plugin.workbench_save_app(
            event(True), user_confirmed=confirmed, **supplied
        )

    # Both requests capture the visible version before either can replace it.
    await plugin._app_save_lock.acquire()
    try:
        first = asyncio.create_task(
            request(
                first_queued, first_arguments, order in ("full_full", "missing_full")
            )
        )
        await first_queued.wait()
        second = asyncio.create_task(request(second_queued, second_arguments))
        await second_queued.wait()
    finally:
        plugin._app_save_lock.release()
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        assert not first.done() and not second.done()
    finally:
        release.set()
    results = await asyncio.wait_for(asyncio.gather(first, second), 10)
    assert isinstance(results[0], dict) and results[0]["data"]["manifest"]["workflows"]
    if order == "stale_invalid":
        assert isinstance(results[1], str) and "流程需包含" in results[1]
    else:
        assert isinstance(results[1], dict) and results[0]["data"] == results[1]["data"]
    assert len(plugin.store.all()) == count
    assert not any(app["name"] == arguments["name"] for app in plugin.store.all())
    saved = json.loads(
        await plugin.workbench_save_app(event(True), user_confirmed=True, **arguments)
    )
    record = plugin.store.get(saved["app_id"])
    assert record["workflows"] == results[0]["data"]["manifest"]["workflows"]
    assert len(plugin.store.all()) == count + 1
    duplicate = await plugin.workbench_save_app(
        event(True), user_confirmed=True, **arguments
    )
    assert isinstance(duplicate, dict) and len(plugin.store.all()) == count + 1


@pytest.mark.asyncio
@pytest.mark.parametrize("workflows", [{}, "{}"])
async def test_empty_flow_object_string_does_not_create_an_ordinary_app_draft(
    plugin, workflows
):
    arguments = {
        "name": "Ordinary empty flow",
        "html": "<p>ordinary</p>",
        "scripts": {"main.py": "print('{}')\n"},
        "buttons": [{"id": "run", "script": "main.py"}],
        "tools": [],
    }
    preview = json.loads(
        await plugin.workbench_save_app(
            event(True), user_confirmed=False, workflows=workflows, **arguments
        )
    )
    assert preview["saved"] is False and "workflows" not in preview["manifest"]
    for _ in range(2):
        saved = json.loads(
            await plugin.workbench_save_app(
                event(True), user_confirmed=True, **arguments
            )
        )
        assert saved["saved"] is True
        assert not plugin.store.get(saved["app_id"]).get("workflows")
    assert len(plugin.store.all()) == 2


@pytest.mark.asyncio
async def test_runtime_caught_json_error_discards_fallback(plugin, monkeypatch):
    runner = plugin.runner
    app_id = json.loads(await save(plugin))["app_id"]
    handler = AsyncMock(return_value="invalid JSON")
    plugin.tools.tools["feishu_read_messages"].handler = handler

    async def spawn(*command, env, **options):
        headers = {"Authorization": "Bearer " + env["HAULBOT_APP_TOKEN"]}

        def request(**body):
            return SimpleNamespace(headers=headers, json=AsyncMock(return_value=body))

        # Simulate a script catching call_json failure and recording a false zero.
        failed = await runner._handle_tool(
            request(name="feishu_read_messages", structured=True)
        )
        assert not json.loads(failed.body)["ok"]
        await runner._handle_append(request(value=[]))
        stdout, stderr = asyncio.StreamReader(), asyncio.StreamReader()
        stdout.feed_data(b"[]\n")
        stdout.feed_eof()
        stderr.feed_eof()
        return SimpleNamespace(
            stdout=stdout, stderr=stderr, returncode=0, wait=AsyncMock(return_value=0)
        )

    monkeypatch.setattr(runner, "_ensure_server", AsyncMock())
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    result = await runner.run_script(app_id, "collect.py")
    handler.assert_awaited_once()
    assert not result["ok"] and "JSON" in result["error"]
    assert plugin.store.read_data(app_id) == []
    assert not runner.tokens


@pytest.mark.asyncio
async def test_preview_replaces_scoped_instance_without_running_or_saving(
    plugin, database
):
    from astrbot.core.message.interactive_ui import ViewResult, ViewSpec, ViewStore

    source = event(True)
    source.unified_msg_origin = "webchat:FriendMessage:alice!session"
    # Query results enter the HTML via the Agent's existing authorized tools.
    result = await plugin.tools.tools["feishu_read_messages"].handler(source, "oc_real")
    first_html = f"<p>{result}</p>"
    first = await plugin.workbench_preview_app(source, "Page", first_html)
    assert len(first["instance_id"]) == 32
    assert json.loads(first["text"])["instance_id"] == first["instance_id"]
    latest_html = f"<table><tr><td>{result}</td></tr></table>"
    latest = await plugin.workbench_preview_app(
        source, "Renamed page", latest_html, instance_id=first["instance_id"]
    )
    assert latest["instance_id"] == first["instance_id"]
    assert latest["data"] == {"title": "Renamed page", "html": latest_html}
    assert plugin.tools.calls == [(True, "oc_real")]
    assert plugin.store.all() == plugin.jobs == []
    assert plugin.runner.tokens == {}

    snapshots = ViewStore(Path(database.db_path))
    scope = {
        "owner": "alice",
        "session_id": "session",
        "platform_id": "webchat",
        "history_platform_id": "webchat",
        "run_id": "turn-1",
    }
    spec = ViewSpec(name="app", target="chat_workbench_with_launcher")
    original = snapshots.create("haulbot_workbench", spec, ViewResult(**first), **scope)
    snapshots.bind_message(
        original["id"],
        "11",
        platform_id="webchat",
        session_id="session",
        history_platform_id="webchat",
    )
    updated = snapshots.create("haulbot_workbench", spec, ViewResult(**latest), **scope)
    assert updated["id"] == original["id"]
    assert updated["revision"] == original["revision"] + 1
    assert ViewStore(snapshots.path).get(updated["id"])["data"]["html"] == latest_html
    versions = snapshots.history_versions("alice", "session", "webchat")
    assert len(versions) == 1 and versions[original["id"]]["title"] == "Renamed page"

    other = event(True)
    other.unified_msg_origin = "webchat:FriendMessage:bob!session"
    denied = await plugin.workbench_preview_app(
        other, "Page", "<p>Other</p>", instance_id=first["instance_id"]
    )
    assert isinstance(denied, str) and "不属于" in denied
    separate = await plugin.workbench_preview_app(other, "Page", "<p>Other</p>")
    assert separate["instance_id"] != first["instance_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stale_name", "stale_html"),
    [
        ("Original", "<p>First</p>"),
        ("Original", "<p>Latest</p>"),
        ("Renamed", "<p>First</p>"),
    ],
)
async def test_renamed_preview_rejects_stale_confirmation_and_allows_independent_creation(
    plugin, stale_name, stale_html
):
    first = await plugin.workbench_preview_app(event(True), "Original", "<p>First</p>")
    latest = await plugin.workbench_preview_app(
        event(True), "Renamed", "<p>Latest</p>", instance_id=first["instance_id"]
    )
    assert latest["instance_id"] == first["instance_id"]
    stale = json.loads(await save(plugin, name=stale_name, html=stale_html))
    assert stale["saved"] is False
    assert plugin.store.all() == plugin.jobs == plugin.tools.calls == []

    saved = json.loads(await save(plugin, name="Renamed", html="<p>Latest</p>"))
    assert saved["saved"] is True
    assert len(plugin.store.all()) == len(plugin.jobs) == 1
    assert plugin.store.html(saved["app_id"]) == "<p>Latest</p>"
    assert plugin.store.get(saved["app_id"])["name"] == "Renamed"

    # An unrelated new application keeps the original direct-save behavior.
    independent = json.loads(
        await save(plugin, name="Independent", html="<p>First</p>")
    )
    assert independent["saved"] is True and independent["app_id"] != saved["app_id"]
    assert len(plugin.store.all()) == len(plugin.jobs) == 2
    stale = json.loads(await save(plugin, name="Original", html="<p>First</p>"))
    assert stale["saved"] is False
    assert len(plugin.store.all()) == len(plugin.jobs) == 2

    # Explicitly previewing a new app under the old name starts a separate instance.
    separate = await plugin.workbench_preview_app(
        event(True), "Original", "<p>Separate</p>"
    )
    assert separate["instance_id"] != first["instance_id"]
    recreated = json.loads(await save(plugin, name="Original", html="<p>Separate</p>"))
    assert recreated["saved"] is True
    assert len(plugin.store.all()) == len(plugin.jobs) == 3
    assert plugin.tools.calls == []


@pytest.mark.asyncio
async def test_latest_preview_chat_confirmation_save_run_update_and_reopen(plugin):
    title = "Confirmed page"
    first = await plugin.workbench_preview_app(event(True), title, "<p>First</p>")
    latest_html = "<p>Latest</p>"
    latest = await plugin.workbench_preview_app(
        event(True), title, latest_html, instance_id=first["instance_id"]
    )
    pending = json.loads(
        await save(plugin, name=title, html=latest_html, user_confirmed=False)
    )
    assert (
        pending["saved"] is False and pending["script_sources"]["collect.py"] == COLLECT
    )
    stale = json.loads(await save(plugin, name=title, html="<p>First</p>"))
    assert stale["saved"] is False and "最新预览" in stale["next"]
    assert plugin.store.all() == plugin.jobs == plugin.tools.calls == []
    assert latest["instance_id"] == first["instance_id"]
    saved = json.loads(await save(plugin, name=title, html=latest_html))
    assert saved["saved"] is True
    app_id = saved["app_id"]
    assert len(plugin.store.all()) == len(plugin.jobs) == 1
    assert plugin.tools.calls == []  # Saving never silently runs a business tool.
    result = await plugin.workbench_run_app_script(
        event(True), app_id, "collect.py", {"chat": "oc_query"}
    )
    assert json.loads(result)["ok"] is True
    assert plugin.tools.calls == [(True, "oc_query")]
    reopened = AppStore(plugin.store.root)
    history = reopened.read_data(app_id)
    assert history[-1]["value"] == {"messages": "messages of oc_query"}
    assert reopened.html(app_id) == latest_html
    revised_html = "<h1>Saved application revision</h1>"
    revised = await plugin.workbench_preview_app(
        event(True), title, revised_html, app_id=app_id
    )
    assert revised["instance_id"] != first["instance_id"]
    assert reopened.html(app_id) == latest_html
    pending = json.loads(
        await save(
            plugin, name=title, app_id=app_id, html=revised_html, user_confirmed=False
        )
    )
    assert pending["saved"] is False and len(plugin.jobs) == 1
    updated = json.loads(
        await save(plugin, name=title, app_id=app_id, html=revised_html)
    )
    assert updated["app_id"] == app_id
    reopened = AppStore(plugin.store.root)
    assert len(reopened.all()) == 1
    assert reopened.html(app_id) == revised_html
    assert reopened.read_data(app_id) == history
    assert plugin.tools.calls == [(True, "oc_query")]


@pytest.mark.asyncio
async def test_preview_script_failure_uses_original_saved_update_flow(plugin):
    app_id = json.loads(await save(plugin, schedule=None))["app_id"]
    failed_source = 'raise RuntimeError("controlled failure")\n'
    await save(
        plugin,
        app_id=app_id,
        scripts={"collect.py": failed_source},
        buttons=[{"id": "refresh", "script": "collect.py"}],
        schedule=None,
    )
    failed = json.loads(
        await plugin.workbench_run_app_script(event(True), app_id, "collect.py")
    )
    assert failed["ok"] is False
    assert plugin.store.read_data(app_id) == []
    repaired = json.loads(await save(plugin, app_id=app_id, schedule=None))
    assert repaired["app_id"] == app_id
    succeeded = json.loads(
        await plugin.workbench_run_app_script(event(True), app_id, "collect.py")
    )
    assert succeeded["ok"] is True
    assert plugin.store.read_data(app_id)[-1]["value"] == {
        "messages": "messages of oc_1"
    }
    assert len(plugin.store.all()) == 1 and plugin.jobs == []


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_result", [{"items": {"count": 2}}, '[{"count": 2}]'])
async def test_saved_json_helper_keeps_unrelated_structured_result_support(
    plugin, tool_result
):
    handler = AsyncMock(return_value=tool_result)
    plugin.tools.tools["feishu_read_messages"].handler = handler
    source = "import json, haulbot_app\nprint(json.dumps(haulbot_app.call_json('feishu_read_messages')))\n"
    saved = json.loads(
        await save(
            plugin,
            scripts={"collect.py": source},
            buttons=[{"id": "refresh", "script": "collect.py"}],
            schedule=None,
        )
    )
    result = await plugin.press_button(saved["app_id"], "refresh", {}, confirmed=False)
    expected = json.loads(tool_result) if isinstance(tool_result, str) else tool_result
    assert result["ok"] is True and result["output"] == expected
    assert plugin.store.read_data(saved["app_id"])[-1]["value"] == expected
    handler.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source_kind", ["native_json_text", "mcp_json_text", "mcp_structured"]
)
async def test_declared_saved_action_keeps_json_tool_output_and_persisted_records(
    plugin, source_kind
):
    expected = {"data": {"count": 7}}
    if source_kind == "native_json_text":
        handler = AsyncMock(return_value=json.dumps(expected))
        tool = SimpleNamespace(handler=handler, mcp_client=None)
    else:
        handler = AsyncMock(
            return_value=SimpleNamespace(
                isError=False,
                structuredContent=expected if source_kind == "mcp_structured" else None,
                content=[SimpleNamespace(text=json.dumps(expected))],
            )
        )
        tool = SimpleNamespace(mcp_client=object(), call=handler)
    plugin.tools.tools["query"] = tool
    html = """<button type="button" data-haulbot-action="read">Load</button>
<output id="value">Initial authorized snapshot</output>
<script>window.haulbot.onData(records => {
  if (records.length) document.getElementById("value").textContent = JSON.stringify(records.at(-1).value);
});</script>"""
    script = """import json, haulbot_app
value = haulbot_app.call_json("query")
haulbot_app.append_data(value)
print(json.dumps(value))
"""
    saved = json.loads(
        await save(
            plugin,
            html=html,
            scripts={"read.py": script},
            buttons=[{"id": "read", "script": "read.py"}],
            tools=[{"name": "query", "write": False}],
            schedule=None,
        )
    )
    app_id = saved["app_id"]
    handler.assert_not_awaited()
    assert plugin.store.read_data(app_id) == plugin.jobs == []
    result = await plugin.press_button(app_id, "read", {}, confirmed=False)
    assert result["ok"] is True and result["output"] == expected
    assert len(result["data"]) == 1 and result["data"][0]["value"] == expected
    reopened = AppStore(plugin.store.root)
    assert reopened.html(app_id) == html
    assert reopened.get(app_id)["buttons"][0]["id"] == "read"
    assert reopened.read_data(app_id) == result["data"]
    handler.assert_awaited_once()
