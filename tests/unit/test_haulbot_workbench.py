"""Custom workbench apps: local-only creation, registered scripts and tools, data."""

import json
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
