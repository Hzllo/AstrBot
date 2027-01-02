"""Custom workbench apps: local-only creation, registered scripts and tools, data."""

import asyncio
import copy
import json
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
import pytest_asyncio
from mcp.types import CallToolResult, TextContent

# Keep the same module instance across Core plugin reloads during the suite.
from astrbot.builtin_stars.haulbot_workbench import runner
from astrbot.builtin_stars.haulbot_workbench.main import (
    LOCAL_ONLY,
    Main,
    _BackgroundSubscriber,
)
from astrbot.builtin_stars.haulbot_workbench.store import (
    AppError,
    AppStore,
    normalize_manifest,
)
from astrbot.core.provider.provider import Provider
from astrbot.core.star.context import Context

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
        get_session_id=lambda: "session",
        get_platform_id=lambda: "webchat",
        get_sender_id=lambda: "user",
    )


class Tools:
    def __init__(self):
        self.calls = []
        self._check_tool_permission = AsyncMock(return_value=None)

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
    main.runner = runner.AppRunner(main.store, tools)
    main.tools, main.jobs = tools, jobs
    yield main
    await main.runner.close()


async def save(plugin, local=True, **changes):
    arguments = {
        "name": "群消息日报",
        "html": "<div id=app></div>",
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
    result = await plugin.workbench_save_app(event(local), **arguments)
    return result["text"] if isinstance(result, dict) else result


def tool_failure(result):
    assert isinstance(result, CallToolResult) and result.isError
    failure = json.loads(result.content[0].text)
    assert failure["ok"] is False and failure["error"]
    return failure


@pytest.mark.asyncio
async def test_card_metadata_survives_preview_save_and_edits(plugin):
    icon = [
        {"d": "M10 10H90V90H10Z", "fill": "#2788FF"},
        {"d": "M20 40L50 20L80 40Z", "fill": "#a4d3ff"},
    ]
    preview = await plugin.workbench_preview_app(
        event(True), "Report", "<p>Summary</p>", description="Daily totals", icon=icon
    )
    app_id = preview["data"]["app_id"]
    saved = await plugin.workbench_save_app(event(True), app_id=app_id)
    fields = json.loads(saved["text"])["changes"]["fields"]
    assert "icon" in fields and "description" in fields
    updated = await plugin.workbench_save_app(
        event(True), app_id=app_id, description="Weekly totals"
    )
    assert json.loads(updated["text"])["changes"]["fields"] == ["description"]
    plugin.store.rename(app_id, "Weekly")
    record = AppStore(plugin.store.root).get(app_id)
    assert record["icon"] == icon and record["description"] == "Weekly totals"
    new_icon = [{"d": "M10 50L50 10L90 50L50 90Z", "fill": "#17ABA0"}]
    await plugin.workbench_save_app(event(True), app_id=app_id, icon=new_icon)
    changed = plugin.store.get(app_id)
    assert changed["icon"] == new_icon and changed["name"] == "Weekly"
    assert changed["description"] == "Weekly totals"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "icon",
    [
        "<svg/>",
        [{"d": "M0 0H100V100Z", "fill": "url(#foo)"}],
        [{"d": "M0 0H100V100Z", "fill": "#123456"}, {"d": "<svg/>", "fill": "#aaaaaa"}],
    ],
)
async def test_unusable_icon_does_not_block_app_save(plugin, icon):
    saved = await plugin.workbench_save_app(
        event(True), "App", "<p>Test</p>", icon=icon
    )
    assert saved["data"]["saved"]
    assert "icon" not in plugin.store.get(saved["data"]["app_id"])


@pytest.mark.asyncio
async def test_incremental_preview_save_and_explicit_deletion(plugin):
    app_id = json.loads(await save(plugin))["app_id"]
    previous = plugin.store.current(app_id)
    preview = await plugin.workbench_preview_app(
        event(True),
        app_id=app_id,
        html="<p>Page 2</p>",
        scripts=json.dumps({"collect.py": REPORT, "extra.py": "pass"}),
    )
    assert not preview["data"]["saved"]
    current = json.loads(await plugin.workbench_list_apps(event(True), app_id))
    assert current["scripts"] == {
        "collect.py": REPORT,
        "report.py": REPORT,
        "extra.py": "pass",
    }
    assert plugin.store.current(app_id).sources == previous.sources
    saved = await plugin.workbench_save_app(
        event(True), app_id=app_id, scripts={"extra.py": "print(42)"}
    )
    info = json.loads(saved["text"])
    assert info["ok"] and info["saved"] and info["changes"]["html"]
    assert info["changes"]["updated_scripts"] == ["collect.py", "extra.py"]
    updated = AppStore(plugin.store.root).current(app_id)
    assert updated.html == "<p>Page 2</p>"
    assert updated.sources["report.py"] == previous.sources["report.py"]
    for key in ("buttons", "tools", "schedule", "name"):
        assert updated.manifest[key] == previous.manifest[key]
    result = await plugin.workbench_save_app(
        event(True), app_id=app_id, scripts={}, delete_scripts='["extra.py"]'
    )
    assert json.loads(result["text"])["changes"]["deleted_scripts"] == ["extra.py"]
    assert plugin.store.current(app_id).sources == {
        "collect.py": REPORT,
        "report.py": REPORT,
    }
    assert not (plugin.store.app_dir(app_id) / "scripts" / "extra.py").exists()


@pytest.mark.asyncio
async def test_invalid_script_edits_return_failures_without_mutating_the_draft(plugin):
    app_id = json.loads(await save(plugin))["app_id"]
    await plugin.workbench_preview_app(event(True), app_id=app_id, html="<p>Draft</p>")
    before = await plugin.workbench_list_apps(event(True), app_id)
    for change, hint in (
        ({"delete_scripts": ["report.py"]}, "book"),
        ({"buttons": [], "delete_scripts": ["collect.py"]}, "定时"),
        ({"delete_scripts": ["../x.py"]}, "文件名"),
        ({"delete_scripts": [1]}, "文件名"),
        ({"delete_scripts": {}}, "列表"),
        ({"delete_scripts": ["report.py"], "scripts": {"report.py": "pass"}}, "同时"),
        ({"scripts": []}, "对象"),
        ({"scripts": {"Collect.py": "pass"}}, "大小写"),
    ):
        failed = tool_failure(
            await plugin.workbench_save_app(event(True), app_id=app_id, **change)
        )
        assert failed["saved"] is False and hint in failed["error"]
        assert await plugin.workbench_list_apps(event(True), app_id) == before
    result = await plugin.workbench_save_app(
        event(True),
        app_id=app_id,
        buttons=[],
        schedule={},
        delete_scripts=["report.py", "collect.py"],
    )
    assert result["data"]["saved"] and plugin.store.current(app_id).sources == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("app_id", [[], ["id"], {}, {"id": "x"}, 123, None, "invalid"])
async def test_bad_app_ids_never_create_an_app_or_leak_internal_errors(plugin, app_id):
    user = event(True)
    for tool, fields in (
        (plugin.workbench_preview_app, {"title": "Duplicate", "html": "<p>test</p>"}),
        (plugin.workbench_save_app, {"name": "Duplicate", "html": "<p>test</p>"}),
        (plugin.workbench_run_app_script, {"script": "main.py"}),
        (plugin.workbench_list_apps, {}),
    ):
        failure = tool_failure(await tool(user, app_id=app_id, **fields))
        assert "app_id" in failure["error"]
    assert not plugin.store.drafts and not plugin.store.all()


@pytest.mark.asyncio
async def test_case_only_rename_and_repair_after_missing_file(plugin):
    app_id = json.loads(await save(plugin))["app_id"]
    renamed = await plugin.workbench_save_app(
        event(True),
        app_id=app_id,
        buttons=[],
        scripts={"Report.py": REPORT},
        delete_scripts=["report.py"],
    )
    assert renamed["data"]["saved"]
    await plugin.workbench_preview_app(event(True), app_id=app_id, html="<p>fixed</p>")
    plugin.store.script_path(app_id, "Report.py").unlink()
    repaired = await plugin.workbench_save_app(event(True), app_id=app_id)
    assert repaired["data"]["saved"]
    assert plugin.store.current(app_id).sources == {
        "Report.py": REPORT,
        "collect.py": COLLECT,
    }


@pytest.mark.parametrize(
    "path",
    [
        "/Users/fixture user/private.txt",
        "/home/fixture/private.txt",
        r"C:\Users\fixture\private.txt",
    ],
)
def test_script_error_omits_absolute_paths_in_exception_details(path):
    stderr = f'  File "/tmp/scripts/query.py", line 7\nFileNotFoundError: {path!r}'
    message = runner._script_error(stderr.encode(), 1)
    assert "query.py" in message and "7" in message and "FileNotFoundError" in message
    assert "fixture" not in message and "private.txt" not in message


@pytest.mark.asyncio
async def test_script_errors_report_the_failing_source_line_without_raw_traceback(
    plugin,
):
    view = await plugin.workbench_save_app(
        event(True),
        "Error",
        "<div></div>",
        scripts={
            "fail.py": "import sys\nprint('private trace', file=sys.stderr)\nraise RuntimeError('Cookie: fixture-value')"
        },
        buttons=[{"id": "read", "script": "fail.py"}],
    )
    app_id = view["data"]["app_id"]
    failure = tool_failure(
        await plugin.workbench_run_app_script(event(True), app_id, "fail.py")
    )
    result = await plugin.press_button(app_id, "read", {}, confirmed=False)
    for message in (failure["error"], result["error"]):
        assert (
            "fail.py" in message and "第 3 行" in message and "RuntimeError" in message
        )
        assert not any(
            value in message
            for value in [
                "private trace",
                "fixture-value",
                "Traceback",
                str(plugin.store.root),
            ]
        )


@pytest.mark.asyncio
async def test_write_with_invalid_json_requires_checking_the_receipt(plugin):
    view = await plugin.workbench_save_app(
        event(True),
        "Send",
        "<div></div>",
        scripts={
            "send.py": "import haulbot_app\nhaulbot_app.call_tool('feishu_send_message', text='test', chat_id='local')\nprint('sent')"
        },
        buttons=[
            {
                "id": "send",
                "script": "send.py",
                "write": True,
                "confirm": "Send test",
                "strict_json": True,
            }
        ],
        tools=[{"name": "feishu_send_message", "write": True}],
    )
    result = await plugin.press_button(
        view["data"]["app_id"], "send", {}, confirmed=True
    )
    assert len(plugin.tools.calls) == 1
    assert not result["ok"] and result["write_uncertain"] and "核对" in result["error"]


@pytest.mark.asyncio
async def test_json_output_is_checked_only_when_requested(plugin):
    view = await plugin.workbench_save_app(
        event(True),
        name="Structured",
        html="<output/>",
        scripts={"read.py": "print({'key': 1})"},
        buttons=[{"id": "records", "script": "read.py", "strict_json": True}],
    )
    app_id = view["data"]["app_id"]
    result = await plugin.press_button(app_id, "records", {}, confirmed=False)
    assert not result["ok"] and "JSON" in result["error"]
    run = plugin.workbench_run_app_script
    failed = tool_failure(await run(event(True), app_id, "read.py", strict_json=True))
    assert "JSON" in failed["error"] and "read.py" in failed["error"]
    assert plugin.store.read_data(app_id) == []
    await plugin.workbench_save_app(
        event(True), app_id=app_id, scripts={"read.py": "pass"}
    )
    assert (
        "JSON"
        in tool_failure(await run(event(True), app_id, "read.py", strict_json=True))[
            "error"
        ]
    )
    await plugin.workbench_save_app(
        event(True), app_id=app_id, scripts={"read.py": "print('[]')"}
    )
    assert (
        json.loads(
            (await run(event(True), app_id, "read.py", strict_json=True))["text"]
        )["output"]
        == []
    )
    await plugin.workbench_save_app(
        event(True), app_id=app_id, scripts={"read.py": "print('text')"}, buttons=[]
    )
    assert (
        json.loads((await run(event(True), app_id, "read.py"))["text"])["output"]
        == "text"
    )


@pytest.mark.asyncio
async def test_active_workbench_is_temporary_validated_metadata_only(plugin):
    from astrbot.api.provider import ProviderRequest
    from astrbot.core.platform.sources.webchat.webchat_adapter import WebChatAdapter

    web = WebChatAdapter({"id": "webchat"}, {}, asyncio.Queue())
    saved = await plugin.workbench_save_app(
        event(True),
        name="Saved",
        html="private HTML",
        scripts={"read.py": "print('private script')"},
    )
    app_id = saved["data"]["app_id"]
    await plugin.workbench_preview_app(event(True), title="Draft", app_id=app_id)
    selection = {
        "plugin_name": "haulbot_workbench",
        "view_name": "app",
        "instance": app_id,
    }

    async def context(local=True, session="session", **overrides):
        payload = {
            "_chatui_origin": local,
            "_workbench_context": {**selection, **overrides},
            "message": [{"type": "plain", "text": "修改当前工作台"}],
        }
        user = web.create_event(await web.convert_message(("user", session, payload)))
        req = ProviderRequest(prompt=user.get_message_str())
        await plugin.workbench_context(user, req)
        assert not req.system_prompt and req.prompt == "修改当前工作台"
        if not req.extra_user_content_parts:
            return ""
        (part,) = req.extra_user_content_parts
        assert part._no_save and "private" not in part.text
        return part.text

    active = await context()
    assert "Draft" in active and app_id in active and "草稿" in active
    assert "Saved" in await context(session="different")
    assert not await context(local=False)
    assert not await context(plugin_name="unrelated")
    assert not await context(view_name="other")
    assert not await context(instance="../invalid")
    assert not await context(instance="a" * 32)
    await plugin.delete(app_id)
    assert not await context()


@pytest.mark.asyncio
async def test_tool_errors_only_reach_the_current_workbench_session(plugin):
    app_id = json.loads(await save(plugin))["app_id"]
    plugin._ensure_background_state()
    current, other, stranger = (
        _BackgroundSubscriber(name) for name in ("session", "other", "session")
    )
    plugin._background_subscribers[app_id, "user"] = {current, other}
    plugin._background_subscribers[app_id, "stranger"] = {stranger}
    tool_failure(await plugin.workbench_save_app(event(False), app_id=app_id))
    assert current.queue.empty()
    for operation, call in (
        ("preview", plugin.workbench_preview_app(event(True), app_id=app_id, html=" ")),
        (
            "save",
            plugin.workbench_save_app(
                event(True), app_id=app_id, scripts={"report.py": "if ("}
            ),
        ),
        ("run", plugin.workbench_run_app_script(event(True), app_id, "missing.py")),
    ):
        failure = tool_failure(await call)
        assert current.queue.get_nowait() == {"type": "tool_error", **failure}
        assert failure["operation"] == operation and failure["app_id"] == app_id
        assert other.queue.empty() and stranger.queue.empty()
    plugin.context.cron_manager.add_basic_job = AsyncMock(
        side_effect=RuntimeError("private detail")
    )
    failed = tool_failure(
        await plugin.workbench_save_app(
            event(True), app_id=app_id, html="<b>updated</b>"
        )
    )
    assert (
        failed["saved"]
        and "定时" in failed["error"]
        and "private detail" not in failed["error"]
    )
    assert plugin.store.html(app_id) == "<b>updated</b>"


@pytest.mark.asyncio
@pytest.mark.parametrize("history", ["webchat", "bot", "webchat_thread"])
async def test_inbox_answer_updates_the_original_workbench_draft(
    plugin, database, monkeypatch, history
):
    import time

    from astrbot.builtin_stars.haulbot_workbench import main
    from astrbot.core.agent_wakeup import wake_main_agent
    from astrbot.core.attention import Attention
    from astrbot.core.message import interactive_ui as ui
    from astrbot.core.message.message_event_result import MessageChain
    from astrbot.core.platform.astr_message_event import _FeishuTurn
    from astrbot.core.platform.platform_metadata import PlatformMetadata
    from astrbot.core.platform.sources.webchat.webchat_adapter import WebChatAdapter
    from astrbot.core.star.star import StarMetadata, star_map
    from astrbot.dashboard.schemas import InboxDecisionRequest
    from astrbot.dashboard.services.attention_service import AttentionService
    from astrbot.dashboard.services.chat_service import ChatService
    from tests.fixtures.helpers import pending_approval

    config = {"platform": [{"id": "bot", "type": "feishu_employee"}]}
    queue = asyncio.Queue()
    web = WebChatAdapter({"id": "webchat"}, {}, queue)
    bot = SimpleNamespace(meta=lambda: PlatformMetadata("feishu_employee", "", "bot"))
    ctx = plugin.context
    ctx.get_event_queue = lambda: queue
    ctx.get_platform_inst = {"webchat": web, "bot": bot}.get
    ctx.get_config = lambda **_: config
    ctx.get_db = lambda: database
    ctx.send_message = AsyncMock(return_value=False)
    ctx.attention = plugin.runner.attention = Attention(database, config)
    login = _FeishuTurn(
        SimpleNamespace(_identity_generation=1, _feishu_session=None),
        ("user", "test", time.time() + 600),
        1,
        owner="owner",
    )
    ctx.attention.login = login
    chat = ChatService(
        database,
        SimpleNamespace(
            star_context=ctx,
            plugin_manager=SimpleNamespace(context=ctx),
            astrbot_config=config,
            conversation_manager=None,
            platform_message_history_manager=None,
            umop_config_router=None,
        ),
    )
    service = AttentionService(chat, "user", login)

    session = "room"
    await database.create_platform_session(
        "user", platform_id="bot" if history == "bot" else "webchat", session_id=session
    )
    if history == "webchat_thread":
        thread = await database.create_webchat_thread(
            creator="user",
            parent_session_id=session,
            parent_message_id=1,
            base_event_id="base",
            selected_text="Report",
        )
        session = thread.thread_id
    scope = await service.session_scope(session)
    await ctx.attention.set_mode(scope, "ask", 0)
    payload = {
        "_chatui_origin": True,
        "_feishu_turn": login,
        "_platform_history_id": history,
        "message_id": "initial",
        "_bot_umo": scope.umo if history == "bot" else None,
    }
    direct = web.create_event(await web.convert_message(("user", session, payload)))
    draft = await plugin.workbench_preview_app(
        direct,
        "Report",
        "<p>Draft</p>",
        scripts={"read.py": COLLECT},
        tools=["feishu_read_messages"],
    )
    app_id = draft.data["app_id"]

    await wake_main_agent(
        ctx, umo=scope.umo, source="cron", action_scope=scope, user_prompt="Daily"
    )
    assert (
        tool_failure(await plugin.workbench_list_apps(queue.get_nowait()))["error"]
        == LOCAL_ONLY
    )
    item = await ctx.attention.report(
        scope, title="Report", content="Which data?", status="needs_you"
    )
    await service.decide(
        item.id,
        InboxDecisionRequest(action="answer", version=item.version, answer="Today"),
    )
    answer = queue.get_nowait()
    try:
        apps = await plugin.workbench_list_apps(answer)
        assert apps != LOCAL_ONLY
        assert [app["id"] for app in json.loads(apps)] == [app_id]
        page = await plugin.workbench_preview_app(
            answer, app_id=app_id, html="<p>Today</p>"
        )
        assert page.instance_id == draft.instance_id
        assert page.data["draft_id"] == draft.data["draft_id"]
        assert (
            json.loads(await plugin.workbench_list_apps(direct, app_id))["html"]
            == "<p>Today</p>"
        )

        read = plugin.tools.tools["feishu_read_messages"]
        read.name = "feishu_read_messages"
        read.handler = AsyncMock(return_value="messages")
        async with asyncio.TaskGroup() as tasks:
            task = tasks.create_task(
                plugin.workbench_run_app_script(answer, app_id, "read.py")
            )
            approval = await pending_approval(ctx.attention)
            assert approval.umo == scope.umo
            read.handler.assert_not_awaited()
            await service.decide(
                approval.id,
                InboxDecisionRequest(action="approve", version=approval.version),
            )
        run = task.result()
        assert run.data["ok"] and run.instance_id == draft.instance_id
        nested = read.handler.await_args.args[0]
        assert nested.get_extra("feishu_turn") is login
        assert nested.get_extra("action_scope").policy_key == scope.policy_key

        saved = await plugin.workbench_save_app(answer, app_id=app_id)
        assert saved.data["saved"] and saved.instance_id == draft.instance_id
        assert plugin.store.html(app_id) == "<p>Today</p>"
        monkeypatch.setitem(
            star_map,
            Main.__module__,
            StarMetadata(
                name=main.PLUGIN,
                module=main,
                star_cls=plugin,
                reserved=True,
                views=[ui.ViewSpec(name="app", target="chat_workbench_with_launcher")],
            ),
        )
        monkeypatch.setattr(ui, "view_store", ui.ViewStore(Path(database.db_path)))
        await ui.emit_view(answer, Main.__module__, page)
        await ui.emit_view(answer, Main.__module__, saved)
        await ctx.attention.capture_reply(answer, MessageChain().message("Saved"))
    finally:
        answer.resolve_processing_receipt()
        await asyncio.gather(*ctx.attention.running)

    ctx.send_message.assert_not_awaited()
    record, *_ = await chat.get_chat_view("user", saved.instance_id)
    assert record["message_id"] and record["session_id"] == session
    assert record["history_platform_id"] == history
    assert record["data"] == saved.data
    message = await database.get_platform_message_history_by_id(
        int(record["message_id"])
    )
    text, view = message.content["message"]
    assert text == {"type": "plain", "text": "Saved"}
    assert view["type"] == "view" and view["id"] == saved.instance_id
    assert view["revision"] == record["revision"] == 2
    with pytest.raises(ui.ViewError):
        await chat.get_chat_view("other", saved.instance_id)


@pytest.mark.asyncio
async def test_only_local_user_chat_can_create_and_save_apps(plugin):
    assert (
        tool_failure(
            await plugin.workbench_preview_app(event(False), "日报", "<b>x</b>")
        )["error"]
        == LOCAL_ONLY
    )
    assert tool_failure(await save(plugin, local=False))["error"] == LOCAL_ONLY
    assert (
        tool_failure(await plugin.workbench_list_apps(event(False)))["error"]
        == LOCAL_ONLY
    )
    assert plugin.store.all() == []
    preview = await plugin.workbench_preview_app(event(True), "日报", "<b>x</b>")
    assert (
        preview["name"] == "app" and preview["data"]["app_id"] != preview["instance_id"]
    )
    assert plugin.store.all() == []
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
        scripts={"collect.py": COLLECT, "report.py": "import yaml_x_missing\n"},
    )
    message = tool_failure(result)["error"]
    assert "report.py 第 1 行" in message and "yaml_x_missing" in message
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


def test_history_can_select_recent_records_and_windows(tmp_path):
    store = AppStore(tmp_path)
    app = store.save(
        normalize_manifest(name="x", scripts={}, buttons=[], tools=[], schedule=None),
        "<p>x</p>",
        {},
    )
    store.append_data(app["id"], {"n": 1}, "2026-12-15")
    store.append_data(app["id"], {"n": 2}, "2026-12-16")
    store.append_data(app["id"], {"n": 3}, "2026-12-17")
    latest = store.history(app["id"], None, limit=1)
    assert [record["value"]["n"] for record in latest] == [3]
    before = store.history(app["id"], None, before=latest[0]["at"], limit=1)
    assert [record["value"]["n"] for record in before] == [2]


def test_page_storage_is_scoped_by_app_and_user(tmp_path):
    store = AppStore(tmp_path)
    app = store.save(
        normalize_manifest(name="x", scripts={}, buttons=[], tools=[], schedule=None),
        "<p>x</p>",
        {},
    )
    store.write_storage(app["id"], "alice", "filter", {"status": "open"})
    assert store.read_storage(app["id"], "alice", "filter") == {
        "found": True,
        "value": {"status": "open"},
    }
    assert store.read_storage(app["id"], "bob", "filter") == {
        "found": False,
        "value": None,
    }
    store.remove_storage(app["id"], "alice", "filter")
    assert store.read_storage(app["id"], "alice", "filter")["found"] is False


@pytest.mark.asyncio
async def test_tool_call_timeout_returns_a_plugin_error(monkeypatch):
    async def never_returns(event):
        await asyncio.sleep(1)

    monkeypatch.setattr(runner, "TOOL_CALL_TIMEOUT", 0.01)
    tool = SimpleNamespace(handler=never_returns, mcp_client=None, name="slow")
    with pytest.raises(AppError, match="10 分钟"):
        await runner._invoke_tool_with_timeout(tool, SimpleNamespace(), {}, False)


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

    with pytest.raises(AppError, match="写操作"):
        await runner.call_tool(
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
    result = tool_failure(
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
async def test_script_output_is_not_capped_while_reading(plugin):
    size = 1024 * 1024 + 1
    app_id = json.loads(
        await save(
            plugin,
            scripts={"big.py": f"print('x' * {size})\n"},
            buttons=[],
            tools=[],
            schedule=None,
        )
    )["app_id"]
    result = await plugin.runner.run_script(app_id, "big.py")
    assert result["ok"] and len(result["output"]) == size


@pytest.mark.asyncio
async def test_dashboard_api_accepts_only_the_login_session(plugin, monkeypatch):
    from urllib.parse import urlencode

    from starlette.requests import Request

    from astrbot.api.web import PluginRequest, bind_request_context

    icon = [{"d": "M10 10H90V90H10Z", "fill": "#2788FF"}]
    original = await plugin.workbench_save_app(
        event(True), "群消息日报", "<p>Local</p>", description="群消息汇总", icon=icon
    )
    app_id = original["data"]["app_id"]

    async def call(handler, via, username, body=b"{}", query=b"", **params):
        async def receive():
            return {"type": "http.request", "body": body}

        request = PluginRequest(
            Request(
                {
                    "type": "http",
                    "method": "POST",
                    "path": "/haulbot_workbench/apps",
                    "headers": [(b"content-type", b"application/json")],
                    "query_string": query,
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
            (plugin.save_current, {"app_id": app_id}, b"{}"),
            (plugin.get_current, {"app_id": app_id}, b"{}"),
            (plugin.page_error, {"app_id": app_id}, b"{}"),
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
    listed = json.loads(response.body)["data"][0]
    assert listed["id"] == app_id and listed["description"] == "群消息汇总"
    assert listed["icon"] == icon
    view = await plugin.workbench_preview_app(
        event(True), "No buttons", "<p>A</p>", scripts={"r.py": REPORT}
    )
    new_id = view["data"]["app_id"]

    monkeypatch.setattr(
        "astrbot.dashboard.api.chat._feishu_turn", AsyncMock(return_value=None)
    )

    async def invoke(handler, session="session", **fields):
        params = {"session_id": session, "draft_id": view["data"]["draft_id"]}
        if not session:
            params = {}
        response = await call(
            handler,
            "jwt",
            "user",
            body=json.dumps({**params, **fields}).encode(),
            query=urlencode(params).encode(),
            app_id=new_id,
        )
        assert response.status_code == 200
        return json.loads(response.body)["data"]

    missing = await call(
        plugin.get_app, "jwt", "user", query=b"session_id=session", app_id=new_id
    )
    assert missing.status_code == 400
    current = json.loads(await plugin.workbench_list_apps(event(True), new_id))
    assert current["html"] == "<p>A</p>"
    draft = await invoke(plugin.get_current)
    error = {
        "page_id": draft["page_id"],
        "kind": "error",
        "line": 2,
        "column": 8,
        "message": "SyntaxError: Unexpected token\nprivate trace",
        "stack": "private stack",
    }
    assert (await invoke(plugin.page_error, "other", **error))["accepted"] is False
    assert (await invoke(plugin.page_error, **error))["accepted"] is True
    details = json.loads(await plugin.workbench_list_apps(event(True), new_id))
    assert details["page_error"] == {
        "kind": "error",
        "line": 2,
        "column": 8,
        "message": "SyntaxError: Unexpected token",
    }
    await invoke(plugin.get_current)
    assert not (await invoke(plugin.page_error, **error))["accepted"]
    assert not json.loads(await plugin.workbench_list_apps(event(True), new_id)).get(
        "page_error"
    )
    (button,) = draft["app"]["buttons"]
    assert draft["draft"] and not button["write"]
    assert (await invoke(plugin.run_action, button=button["id"]))["ok"]
    assert (await invoke(plugin.save_current))["saved"]
    view = await plugin.workbench_preview_app(
        event(True), app_id=new_id, html="<p>B</p>", scripts={"r.py": "print(8)"}
    )
    assert (await invoke(plugin.run_action, button=button["id"]))["output"] == 8
    assert (await invoke(plugin.get_current, "other"))["html"] == "<p>A</p>"
    result = await invoke(plugin.run_action, "other", button=button["id"])
    assert result["output"] == {"orders": 12}
    assert [r["value"] for r in result["data"]] == [{"orders": 12}]
    for invalid in ({"session_id": "other"}, {"draft_id": "missing"}):
        params = {
            "session_id": "session",
            "draft_id": view["data"]["draft_id"],
            **invalid,
        }
        response = await call(
            plugin.save_current,
            "jwt",
            "user",
            body=json.dumps(params).encode(),
            app_id=new_id,
        )
        assert (
            response.status_code == 400
            and "未保存" in json.loads(response.body)["message"]
        )
    unchanged = await invoke(plugin.save_current, None)
    assert unchanged["unchanged"] and not unchanged["saved"]
    saved = await invoke(plugin.get_app)
    assert saved["html"] == "<p>A</p>" and saved["data"][0]["value"] == {"orders": 12}
    assert (
        await invoke(
            plugin.page_error,
            page_id=saved["page_id"],
            kind="onData",
            message="invalid",
        )
    )["accepted"]
    # Reopening the saved page hides the old draft until that draft is opened again.
    active = json.loads(await plugin.workbench_list_apps(event(True), new_id))
    assert active["page_error"]["message"] == "invalid"
    assert active["html"] == "<p>A</p>" and active["scripts"]["r.py"] == REPORT
    run = await plugin.workbench_run_app_script(event(True), new_id, "r.py")
    assert not run["data"]["current"] and json.loads(run["text"])["output"] == {
        "orders": 12
    }
    other = event(True)
    other.get_session_id = lambda: "other"
    await plugin.workbench_save_app(other, app_id=new_id, html="<p>C</p>")
    current = json.loads(await plugin.workbench_list_apps(event(True), new_id))
    assert current["html"] == "<p>C</p>" and not current["page_error"]
    assert current["scripts"]["r.py"] == REPORT
    assert (await invoke(plugin.get_current))["html"] == "<p>B</p>"
    assert (
        json.loads(await plugin.workbench_list_apps(event(True), new_id))["html"]
        == "<p>B</p>"
    )
    assert (await invoke(plugin.save_current))["saved"]
    saved = await invoke(plugin.get_app)
    assert saved["html"] == "<p>B</p>"
    assert (
        await invoke(
            plugin.page_error,
            page_id=saved["page_id"],
            kind="onData",
            message="Bearer placeholder",
        )
    )["accepted"]
    details = json.loads(await plugin.workbench_list_apps(event(True), new_id))
    assert "placeholder" not in details["page_error"]["message"]
    for key in (
        "token",
        "cookie",
        "API-Key",
        "password",
        "authorization",
        "access_token",
    ):
        diagnostic = json.dumps({key: "fixture-value"})
        assert (
            await invoke(
                plugin.page_error,
                page_id=saved["page_id"],
                kind="error",
                message=diagnostic,
            )
        )["accepted"]
        details = json.loads(await plugin.workbench_list_apps(event(True), new_id))
        assert "fixture-value" not in details["page_error"]["message"]
    assert not json.loads(await plugin.workbench_list_apps(other, new_id)).get(
        "page_error"
    )
    await plugin.workbench_save_app(event(True), app_id=new_id, html="<p>fixed</p>")
    assert not (
        await invoke(
            plugin.page_error, page_id=saved["page_id"], kind="error", message="late"
        )
    )["accepted"]
    assert not json.loads(await plugin.workbench_list_apps(event(True), new_id)).get(
        "page_error"
    )
    view = await plugin.workbench_preview_app(
        event(True),
        app_id=new_id,
        schedule={"script": "r.py", "cron": "0 12 * * *"},
    )
    plugin.context.cron_manager.add_basic_job = AsyncMock(
        side_effect=OSError("private detail")
    )
    partial = await invoke(plugin.save_current)
    assert (
        partial["saved"]
        and "定时" in partial["error"]
        and "private detail" not in partial["error"]
    )


@pytest.mark.asyncio
async def test_slow_page_fetch_cannot_replace_a_newer_diagnostic(plugin, monkeypatch):
    import threading

    from starlette.requests import Request

    from astrbot.api.web import PluginRequest, bind_request_context

    app_id = json.loads(await save(plugin))["app_id"]
    entered, resume = threading.Event(), threading.Event()
    original = plugin.store.read_data

    def read(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            assert resume.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(plugin.store, "read_data", read)
    request = PluginRequest(
        Request(
            {
                "type": "http",
                "method": "GET",
                "headers": [],
                "path": "/apps",
                "query_string": b"session_id=session",
            }
        ),
        username="user",
        auth_via="jwt",
    )
    with bind_request_context(request):
        first = asyncio.create_task(plugin.get_app(app_id))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            newer = json.loads((await plugin.get_app(app_id)).body)["data"]
        finally:
            resume.set()
            await first
    assert plugin.store.pages["user", "session", app_id]["id"] == newer["page_id"]


@pytest.mark.asyncio
async def test_legacy_card_loads_only_the_bound_replys_app(plugin, monkeypatch):
    from astrbot.core.message.interactive_ui import ViewError, view_store
    from astrbot.dashboard.services import chat_service

    saved = await plugin.workbench_save_app(event(True), "Local", "<p>Saved</p>")
    app_id = saved["data"]["app_id"]
    view_id = "b" * 32
    original = {"title": "Old", "html": "<p>Old</p>"}
    record = {
        "id": view_id,
        "module": "workbench",
        "name": "app",
        "version": 1,
        "platform_id": "webchat",
        "history_platform_id": "webchat",
        "session_id": "session",
        "owner": "user",
        "message_id": "42",
        "data": original,
    }
    monkeypatch.setattr(view_store, "get", lambda _: record)
    metadata = SimpleNamespace(name="haulbot_workbench", reserved=True, star_cls=plugin)
    monkeypatch.setattr(
        chat_service,
        "resolve_view",
        lambda *_: (metadata, SimpleNamespace(name="app"), None),
    )
    calls = [
        {
            "name": "workbench_preview_app",
            "args": {"app_id": app_id, "html": original["html"]},
        },
        {
            "name": "workbench_save_app",
            "args": {"app_id": app_id, "html": "<p>Different</p>"},
        },
        {
            "name": "workbench_save_app",
            "args": {"app_id": app_id, "html": "<p>Changed again</p>"},
        },
    ]
    parts = [{"type": "view", "id": view_id}]
    message = SimpleNamespace(
        is_active=True,
        platform_id="webchat",
        user_id="session",
        sender_id="bot",
        content={"type": "bot", "message": parts},
    )
    session = SimpleNamespace(
        creator="user", session_id="session", platform_id="webchat", is_group=False
    )
    service = object.__new__(chat_service.ChatService)
    service.db = SimpleNamespace(
        get_platform_session_by_id=AsyncMock(return_value=session),
        get_platform_message_history_by_id=AsyncMock(return_value=message),
    )
    service.core_lifecycle = SimpleNamespace(
        plugin_manager=SimpleNamespace(
            context=SimpleNamespace(get_config=lambda **_: {})
        )
    )

    async def load():
        snapshot, *_ = await service.get_chat_view("user", view_id)
        return snapshot["data"]

    assert await load() == original
    parts.extend({"type": "tool_call", "tool_calls": [call]} for call in calls)
    assert await load() == {**original, "app_id": app_id, "change_id": view_id}
    assert "app_id" not in record["data"]
    with pytest.raises(ViewError):
        await service.get_chat_view("other", view_id)
    calls[-1]["args"]["app_id"] = "a" * 32
    assert await load() == original
    calls[-1]["args"]["app_id"] = app_id
    calls[-1]["result"] = json.dumps({"app_id": "a" * 32})
    assert await load() == original
    calls[-1].pop("result")
    parts.append({"type": "view", "id": "a" * 32})
    assert await load() == original
    parts.pop()
    calls[0]["result"] = json.dumps({"instance_id": "a" * 32})
    assert await load() == original
    calls[0]["result"] = json.dumps({"instance_id": view_id})
    assert (await load())["app_id"] == app_id
    plugin.store.delete(app_id)
    assert await load() == original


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
    view = await plugin.workbench_save_app(event(True), **arguments)
    saved = json.loads(view["text"])
    assert saved["saved"] is True
    return SimpleNamespace(
        id=saved["app_id"],
        a=app_a,
        b=app_b,
        c=app_c,
        calls=calls,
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


async def finish_flow(plugin, flow, *, confirm=True, turn=None):
    result = await plugin.press_button(
        flow.id, "run", {"batch": "current"}, confirmed=True, turn=turn
    )
    for _ in range(30):
        if result["next"] is None:
            return result
        result = await next_flow(plugin, flow, result, confirm)
    raise AssertionError("Flow did not finish")


@pytest.mark.asyncio
async def test_flow_actual_mapping_rules_and_per_business_item_summary(plugin):
    flow = await flow_setup(plugin, ai={"enabled": False})
    plugin.context.memory_manager = SimpleNamespace(
        owner="owner", status=lambda: {"state": "ready"}, raw_tool=AsyncMock()
    )
    plugin.context.llm_generate = AsyncMock(
        side_effect=AssertionError("AI is disabled")
    )
    result = await finish_flow(plugin, flow, turn=SimpleNamespace(current=lambda: True))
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
    plugin.context.memory_manager.raw_tool.assert_not_awaited()


AI = {
    "enabled": True,
    "fields": ["note", "description"],
    "criterion": "Match the stated noise requirement",
    "chat_provider_id": "fake-model",
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode", ["ready", "timeout", "account_switch", "stale_login", "no_login"]
)
async def test_independent_ai_uses_private_reference_only_for_current_fields(
    plugin, mode
):
    flow = await flow_setup(plugin, ai=AI)
    reference = "Prefer concise replies."

    async def search(*args, **kwargs):
        if mode == "timeout":
            raise TimeoutError
        if mode == "account_switch":
            memory.owner = "someone-else"
        return CallToolResult(content=[TextContent(type="text", text=reference)])

    memory = plugin.context.memory_manager = SimpleNamespace(
        owner="owner",
        status=lambda: {"state": "ready"},
        raw_tool=AsyncMock(side_effect=search),
    )
    fields = {"note": "quiet vehicle required", "description": "quiet"}

    async def generate(**kwargs):
        concise = reference in str(kwargs["extra_user_content_parts"])
        return SimpleNamespace(
            completion_text=json.dumps(
                {
                    "decision": "satisfied",
                    "reason": "Quiet" if concise else "The vehicle is quiet.",
                    "evidence": fields,
                }
            )
        )

    provider = MagicMock(spec=Provider)
    provider.text_chat = AsyncMock(side_effect=generate)
    plugin.context.provider_manager = SimpleNamespace(
        get_provider_by_id=AsyncMock(return_value=provider)
    )
    plugin.context.llm_generate = partial(Context.llm_generate, plugin.context)
    turn = (
        None
        if mode == "no_login"
        else SimpleNamespace(current=lambda: mode != "stale_login")
    )
    result = await finish_flow(plugin, flow, turn=turn)
    assert result["summary"] == {"success": 1, "skipped": 1, "pending": 1}
    expected = {"criterion": AI["criterion"], "fields": fields}
    if mode in {"stale_login", "no_login"}:
        memory.raw_tool.assert_not_awaited()
    else:
        memory.raw_tool.assert_awaited_once()
        call = memory.raw_tool.await_args
        assert call.args[0] == "search" and call.kwargs["timeout"] == 3
        assert json.loads(call.args[1]["query"]) == expected
    request = provider.text_chat.await_args.kwargs
    assert request["func_tool"] is None
    assert json.loads(request["prompt"]) == expected
    assert (reference in str(request["extra_user_content_parts"])) == (mode == "ready")
    confirmation = next(e for e in result["events"] if e["status"] == "confirm")
    judgment = confirmation["judgments"][0]["ai"]
    assert judgment["reason"] == (
        "Quiet" if mode == "ready" else "The vehicle is quiet."
    )
    assert judgment["evidence"] == fields
    assert reference not in str(result)
    assert reference not in str(flow.calls)


@pytest.mark.asyncio
async def test_flow_multi_candidate_ai_before_sort_only_winner_parameters_are_written(
    plugin,
):
    flow = await flow_setup(plugin, ai=AI, multiple=True)
    prompts = []

    async def generate(**kwargs):
        assert kwargs.pop("extra_user_content_parts") == []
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
    result = await plugin.workbench_save_app(event(True), **arguments)
    assert not tool_failure(result)["saved"]
    assert len(plugin.store.all()) == 4


@pytest.fixture
def post_flow_action(plugin, monkeypatch):
    from starlette.requests import Request

    monkeypatch.setattr(
        "astrbot.dashboard.api.chat._feishu_turn", AsyncMock(return_value=None)
    )

    from astrbot.api.web import PluginRequest, bind_request_context

    async def post(app_id, body, user="user-a", via="jwt"):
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
            return await plugin.run_action(app_id)

    return post


@pytest.mark.asyncio
async def test_flow_api_keeps_original_envelope_and_rejects_client_target_replacement(
    plugin, post_flow_action
):
    flow = await flow_setup(plugin)
    post = partial(post_flow_action, flow.id)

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


@pytest.mark.asyncio
async def test_background_workflows_wait_and_resume_independently(
    plugin, post_flow_action
):
    first = await flow_setup(plugin)
    second = await plugin.workbench_save_app(
        event(True), **(first.arguments | {"name": "Second batch"})
    )

    async def run(app_id, **body):
        response = await post_flow_action(app_id, {"background": True, **body})
        run_id = json.loads(response.body)["data"]["run_id"]
        await plugin._background_tasks[run_id]
        return run_id, plugin._background_runs[run_id]

    pending = []
    for app_id in (first.id, second["data"]["app_id"]):
        run_id, state = await run(app_id, button="run")
        assert state["status"] == "confirm"
        pending.append((app_id, run_id, state["result"]["next"]["cursor"]))

    for (app_id, run_id, cursor), confirm in zip(pending, (False, True), strict=True):
        _, state = await run(app_id, run_id=run_id, cursor=cursor, confirm=confirm)
        assert state["status"] == "success"
        assert state["result"]["summary"]["success"] == int(confirm)
    assert [call[0] for call in first.calls].count("C") == 1
    assert not plugin._flows().runs


async def resave_flow(plugin, flow):
    arguments = {**flow.arguments, "app_id": flow.id}
    view = await plugin.workbench_save_app(event(True), **arguments)
    assert json.loads(view["text"])["saved"]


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
async def test_only_explicit_workflow_update_can_rebind_a_changed_target(plugin):
    flow = await flow_setup(plugin)
    save_app = plugin.workbench_save_app
    initial = plugin.store.get(flow.id)["workflows"]
    await save_app(event(True), app_id=flow.a, scripts={"action.py": QUERY + "\n"})
    await save_app(event(True), app_id=flow.id, html="<p>New page</p>")
    assert plugin.store.get(flow.id)["workflows"] == initial
    stopped = await finish_flow(plugin, flow)
    assert (
        not flow.calls and flow.a in stopped["reason"] and "action" in stopped["reason"]
    )
    failed = tool_failure(
        await save_app(event(True), app_id=flow.id, delete_scripts=["prepare_B.py"])
    )
    assert "prepare_B.py" in failed["error"]
    failed = tool_failure(await save_app(event(True), app_id=flow.id, buttons=[]))
    assert "run" in failed["error"]
    await save_app(event(True), app_id=flow.id, workflows=flow.arguments["workflows"])
    assert plugin.store.get(flow.id)["workflows"] != initial
    await finish_flow(plugin, flow, confirm=False)
    assert flow.calls and not any(call[0] == "C" for call in flow.calls)


@pytest.mark.asyncio
async def test_save_page_only_retains_flow_and_sources(plugin):
    flow = await flow_setup(plugin)
    original = plugin.store.current(flow.id)
    view = await plugin.workbench_save_app(
        event(True), app_id=flow.id, html="<p>Updated</p>"
    )
    assert view["data"]["app_id"] == flow.id
    saved = plugin.store.current(flow.id)
    assert saved.manifest["workflows"] == original.manifest["workflows"]
    assert saved.sources == original.sources and saved.html == "<p>Updated</p>"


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
async def test_runtime_caught_tool_error_discards_fallback(plugin, monkeypatch):
    runner = plugin.runner
    app_id = json.loads(await save(plugin))["app_id"]
    handler = AsyncMock(side_effect=TimeoutError)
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
    assert not result["ok"] and "TimeoutError" in result["error"]
    assert plugin.store.read_data(app_id) == []
    assert not runner.tokens


@pytest.mark.asyncio
async def test_employee_turn_and_nested_tool_results_for_chat_and_dashboard(
    plugin, monkeypatch
):
    import time

    from starlette.requests import Request

    from astrbot.api.web import PluginRequest, bind_request_context
    from astrbot.builtin_stars.haulbot_feishu_employee.main import SESSION_REQUIRED
    from astrbot.builtin_stars.haulbot_feishu_employee.main import Main as Employee
    from astrbot.core.platform.astr_message_event import _FeishuTurn

    session = ("test", "user", time.time() + 600)
    service = SimpleNamespace(_identity_generation=1, _feishu_session=session)
    turn = _FeishuTurn(service, session, 1)
    employee = object.__new__(Employee)
    worker = AsyncMock()
    employee.connection = SimpleNamespace(
        _closed=False, cli_identity=AsyncMock(), worker=worker
    )
    plugin.tools.tools["feishu_cli"] = SimpleNamespace(handler=employee.feishu_cli)
    page = await plugin.workbench_preview_app(
        event(True), "Report", "<script>let rows={}</script>", scripts={"r.py": REPORT}
    )
    app_id = page["data"]["app_id"]
    script = """import json, haulbot_app
reply = haulbot_app.call_json("feishu_cli", argv=["query"])["data"]
if reply["exit_code"]:
    raise RuntimeError("query failed")
table = json.loads(reply["stdout"])["data"]
print(json.dumps([dict(zip(table["fields"], row, strict=True)) for row in table["data"]]))
"""
    saved = await plugin.workbench_save_app(
        event(True),
        app_id=app_id,
        html="<script>let rows=[]</script>",
        scripts={"r.py": script},
        tools=["feishu_cli"],
        buttons=[{"id": "refresh", "script": "r.py"}],
    )
    assert saved["instance_id"] == page[
        "instance_id"
    ] and "rows=[]" in plugin.store.html(app_id)
    failed = await plugin.workbench_run_app_script(event(True), app_id, "r.py")
    assert SESSION_REQUIRED in tool_failure(failed)["error"]
    worker.request.assert_not_awaited()
    assert plugin.store.read_data(app_id) == []

    def response(rows):
        return {
            "data": {
                "exit_code": 0,
                "stdout": json.dumps({"data": {"fields": ["id"], "data": rows}}),
            }
        }

    worker.request.return_value = response([[7]])
    user = event(True)
    user.get_extra = {"chatui_origin": True, "feishu_turn": turn}.get
    success = await plugin.workbench_run_app_script(user, app_id, "r.py")
    assert json.loads(success["text"])["output"] == [{"id": 7}]
    worker.request.return_value = response([])
    capture = AsyncMock(return_value=turn)
    monkeypatch.setattr("astrbot.dashboard.api.chat._feishu_turn", capture)
    host = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/test",
            "headers": [],
            "query_string": b"",
        },
        AsyncMock(
            return_value={"type": "http.request", "body": b'{"button":"refresh"}'}
        ),
    )
    with bind_request_context(PluginRequest(host, username="user", auth_via="jwt")):
        result = await plugin.run_action(app_id)
    capture.assert_awaited_once_with(host, True)
    assert json.loads(result.body)["data"]["output"] == []
    assert [r["value"] for r in plugin.store.read_data(app_id)] == [[{"id": 7}], []]
    assert employee.connection.cli_identity.await_count == 4
    assert worker.request.await_count == 2
    service._identity_generation += 1
    revoked = await plugin.workbench_run_app_script(user, app_id, "r.py")
    assert SESSION_REQUIRED in tool_failure(revoked)["error"]
    assert worker.request.await_count == 2
    assert not plugin.runner._calls


@pytest.mark.asyncio
async def test_local_refresh_distinguishes_no_new_data_from_empty_list(plugin):
    view = await plugin.workbench_save_app(
        event(True),
        name="Local",
        html="<output></output>",
        scripts={"read.py": "print('[1]')"},
        buttons=[{"id": "read", "script": "read.py"}],
    )
    app_id = view["data"]["app_id"]
    records = []
    for source, output, added in (
        ("print('[1]')", [1], True),
        ("pass", None, False),
        ("print('[]')", [], True),
        ("import haulbot_app\nhaulbot_app.append_data(None)", None, True),
        ("raise ValueError('local failure')", None, False),
        ("print('recovered')", "recovered", True),
    ):
        await plugin.workbench_save_app(
            event(True), app_id=app_id, scripts={"read.py": source}
        )
        result = await plugin.press_button(app_id, "read", {}, confirmed=False)
        if source.startswith("raise"):
            assert not result["ok"] and "local failure" in result["error"]
        else:
            assert result["ok"] and result["has_new_data"] is added
            assert result["output"] == output
        if added:
            records.append(output)
        expected = records[-1:]
        assert [item["value"] for item in result["data"]] == expected


@pytest.mark.asyncio
async def test_unsaved_run_then_save_and_reopen_in_place(plugin):
    view = await plugin.workbench_preview_app(
        event(True),
        "Trial",
        "<p>A</p>",
        scripts={"r.py": REPORT},
        buttons=[{"id": "refresh", "script": "r.py"}],
    )
    app_id = view["data"]["app_id"]
    run = await plugin.workbench_run_app_script(event(True), app_id, "r.py")
    result = json.loads(run["text"])
    assert result["output"] == {"orders": 12}
    assert plugin.store.all() == []
    saved = await plugin.workbench_save_app(event(True), app_id=app_id, html="<p>B</p>")
    assert saved["instance_id"] == view["instance_id"]
    other = event(True)
    other.get_session_id = lambda: "another"
    second = await plugin.workbench_save_app(other, app_id=app_id)
    assert (
        second["instance_id"] != view["instance_id"]
        and second["data"]["app_id"] == app_id
    )
    reopened = AppStore(plugin.store.root)
    assert reopened.html(app_id) == "<p>B</p>"
    assert [r["value"] for r in reopened.read_data(app_id)] == [result["output"]]
    await plugin.workbench_preview_app(
        event(True), app_id=app_id, scripts={"r.py": "print('[]')"}
    )
    run = await plugin.workbench_run_app_script(event(True), app_id, "r.py")
    assert json.loads(run["text"])["output"] == []
    assert [r["value"] for r in reopened.read_data(app_id)] == [result["output"]]
    other_copy = json.loads(await plugin.workbench_list_apps(other, app_id))
    assert other_copy["scripts"] == {"r.py": REPORT}
    other_run = await plugin.workbench_run_app_script(other, app_id, "r.py")
    assert json.loads(other_run["text"])["output"] == {"orders": 12}
    assert not other_run["data"]["current"]
    await plugin.workbench_save_app(other, app_id=app_id)
    assert reopened.current(app_id).sources == {"r.py": REPORT}
    assert [r["value"] for r in reopened.read_data(app_id)] == [result["output"]] * 2
    assert json.loads(await plugin.workbench_list_apps(event(True), app_id))[
        "scripts"
    ] == {"r.py": "print('[]')"}
    assert reopened.current(app_id).sources == {"r.py": REPORT}
    await plugin.workbench_save_app(event(True), app_id=app_id)
    assert reopened.read_data(app_id)[-1]["value"] == []
    assert (await plugin.press_button(app_id, "refresh", {}, confirmed=False))[
        "output"
    ] == []
    assert len(reopened.all()) == 1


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
    failed = tool_failure(
        await plugin.workbench_run_app_script(event(True), app_id, "collect.py")
    )
    assert failed["ok"] is False
    assert plugin.store.read_data(app_id) == []
    repaired = json.loads(await save(plugin, app_id=app_id, schedule=None))
    assert repaired["app_id"] == app_id
    succeeded = json.loads(
        (await plugin.workbench_run_app_script(event(True), app_id, "collect.py"))[
            "text"
        ]
    )
    assert succeeded["ok"] is True
    assert plugin.store.read_data(app_id)[-1]["value"] == {
        "messages": "messages of oc_1"
    }
    assert len(plugin.store.all()) == 1 and plugin.jobs == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_result", [{"items": {"count": 2}}, '[{"count": 2}]', "ordinary text", []]
)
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
    expected = (
        json.loads(tool_result)
        if isinstance(tool_result, str) and tool_result.startswith("[")
        else tool_result
    )
    assert result["ok"] is True and result["output"] == expected
    assert plugin.store.read_data(saved["app_id"])[-1]["value"] == expected
    handler.assert_awaited_once()


@pytest.mark.asyncio
async def test_local_tool_result_failure_cannot_be_saved_as_data(plugin):
    plugin.tools.tools["feishu_read_messages"].handler = AsyncMock(
        return_value=CallToolResult(
            isError=True, content=[TextContent(type="text", text="query failed")]
        )
    )
    app_id = json.loads(await save(plugin))["app_id"]
    failure = tool_failure(
        await plugin.workbench_run_app_script(event(True), app_id, "collect.py")
    )
    assert "query failed" in failure["error"]
    assert not plugin.store.read_data(app_id)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source_kind",
    ["native_json_text", "local_structured", "mcp_json_text", "mcp_structured"],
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
            return_value=CallToolResult(
                isError=False,
                structuredContent=expected
                if source_kind.endswith("_structured")
                else None,
                content=[
                    TextContent(
                        type="text",
                        text="chat text"
                        if source_kind.endswith("_structured")
                        else json.dumps(expected),
                    )
                ],
            )
        )
        tool = (
            SimpleNamespace(mcp_client=object(), call=handler)
            if source_kind.startswith("mcp_")
            else SimpleNamespace(handler=handler)
        )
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
    if source_kind.endswith("_structured"):
        await plugin.workbench_save_app(
            event(True),
            app_id=app_id,
            scripts={"read.py": script.replace("call_json", "call_tool")},
        )
        raw = await plugin.press_button(app_id, "read", {}, confirmed=False)
        assert raw["output"] == "chat text"
        handler.return_value.isError = True
        failed = await plugin.press_button(app_id, "read", {}, confirmed=False)
        assert not failed["ok"] and "chat text" in failed["error"]
        handler.return_value = CallToolResult(content=[], structuredContent=expected)
        structured_only = await plugin.press_button(app_id, "read", {}, confirmed=False)
        assert structured_only["output"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["ask", "full"])
async def test_scheduled_app_can_only_remind_its_bound_owner(plugin, database, mode):
    from astrbot.builtin_stars.haulbot_attention.main import Main as AttentionPlugin
    from astrbot.core.attention import ActionScope, Attention
    from tests.fixtures.helpers import pending_approval

    attention = Attention(database, {})
    plugin.context.attention = plugin.runner.attention = attention
    tool = object.__new__(AttentionPlugin)
    tool.context = plugin.context
    plugin.tools.tools["add_today_reminder"] = SimpleNamespace(
        name="add_today_reminder",
        active=True,
        handler_module_path=tool.__module__,
        handler=tool.add_today_reminder,
    )
    script = (
        "import haulbot_app\n"
        'print(haulbot_app.call_tool("add_today_reminder", title="看车", content="检查车辆安排"))'
    )
    app_id = json.loads(
        await save(
            plugin,
            scripts={"collect.py": script},
            buttons=[{"id": "refresh", "label": "提醒", "script": "collect.py"}],
            tools=[{"name": "add_today_reminder", "write": False}],
        )
    )["app_id"]
    scope = ActionScope("owner", "webchat:FriendMessage:room", "room", limit=mode)
    saved = await attention.snapshot(scope)
    attention.login = SimpleNamespace(owner="other", current=lambda: True)
    with pytest.raises(PermissionError):
        await plugin._run_scheduled(app_id, "collect.py", _action_scope=saved)
    attention.login = SimpleNamespace(owner="owner", current=lambda: True)
    task = asyncio.create_task(
        plugin._run_scheduled(app_id, "collect.py", _action_scope=saved)
    )
    if mode == "ask":
        item = await pending_approval(attention)
        assert not await attention.store.reminders("owner", attention.today())
        assert item.title == "workbench_run_app_script"
        await attention.decide("owner", item.id, item.version, True)
    await asyncio.wait_for(task, 5)
    (item,) = await attention.store.reminders("owner", attention.today())
    assert item.title == "看车"
    plugin.tools._check_tool_permission.assert_awaited()
    if mode == "full":
        plugin.tools._check_tool_permission.return_value = "forbidden"
        with pytest.raises(RuntimeError, match="当前身份不能使用工具"):
            await plugin._run_scheduled(app_id, "collect.py", _action_scope=saved)
        assert await attention.store.reminders("owner", attention.today()) == [item]
    before = plugin.store.read_data(app_id)
    await attention.store.acknowledge("owner", item.id)
    assert plugin.store.read_data(app_id) == before
    approvals = await attention.store.inbox("owner")
    assert [i.status for i in approvals] == (["done"] if mode == "ask" else [])
    assert not await attention.store.reminders("other", attention.today())


@pytest.mark.asyncio
async def test_background_run_publishes_completed_data_for_late_subscribers(plugin):
    app_id = json.loads(await save(plugin))["app_id"]
    plugin._background_runs = {}
    plugin._background_tasks = {}
    plugin._background_subscribers = {(app_id, "local"): set()}
    subscriber = _BackgroundSubscriber()
    plugin._background_subscribers[app_id, "local"].add(subscriber)
    run_id = "background-run"
    plugin._background_runs[run_id] = {
        "app_id": app_id,
        "user": "local",
        "owner": "local",
        "status": "running",
        "result": None,
    }

    await plugin._background_run(
        run_id,
        app_id,
        "refresh",
        {},
        confirmed=False,
        user="local",
        draft=None,
        turn=None,
    )

    event = await asyncio.wait_for(subscriber.queue.get(), 1)
    if event["type"] == "progress":
        event = subscriber.critical.pop("background-run")
    assert event["type"] == "run"
    assert event["status"] == "success"
    assert event["result"]["ok"] is True
    assert len(event["data"]) == 1


@pytest.mark.asyncio
async def test_background_run_hides_unexpected_error_details(plugin, monkeypatch):
    app_id = json.loads(await save(plugin))["app_id"]
    plugin._background_runs = {
        "background-run": {
            "app_id": app_id,
            "user": "local",
            "owner": "local",
            "status": "running",
            "result": None,
        }
    }
    plugin._background_tasks = {}
    plugin._background_subscribers = {(app_id, "local"): set()}
    monkeypatch.setattr(
        plugin,
        "press_button",
        AsyncMock(side_effect=RuntimeError("/private/path/secret")),
    )

    await plugin._background_run(
        "background-run",
        app_id,
        "refresh",
        {},
        confirmed=False,
        user="local",
        draft=None,
        turn=None,
    )

    result = plugin._background_runs["background-run"]["result"]
    assert result["error"] == "后台运行失败，请稍后重试。"
    assert "/private/path" not in result["error"]


@pytest.mark.asyncio
async def test_background_event_queue_keeps_terminal_events(plugin):
    plugin._background_runs = {"a": {}, "b": {}}
    subscriber = _BackgroundSubscriber()
    terminal = {"type": "run", "run_id": "a", "status": "success", "data": []}
    subscriber.critical["a"] = terminal

    plugin._queue_background_event(
        subscriber,
        {"type": "progress", "run_id": "b", "status": "running", "data": []},
    )

    assert subscriber.queue.get_nowait()["run_id"] == "b"
    assert subscriber.critical["a"] is terminal
    plugin._queue_background_event(
        subscriber,
        {"type": "run", "run_id": "b", "status": "success", "data": []},
    )
    assert subscriber.critical["b"]["run_id"] == "b"
    assert subscriber.queue.get_nowait() is None

    subscriber.queue.put_nowait(
        {"type": "progress", "run_id": "old", "status": "running"}
    )
    plugin._queue_background_event(
        subscriber,
        {"type": "progress", "run_id": "new", "status": "running"},
    )
    assert subscriber.queue.get_nowait()["run_id"] == "old"
    assert subscriber.queue.get_nowait()["run_id"] == "new"

    plugin._background_runs = {str(index): {} for index in range(500)}
    for index in range(500):
        plugin._queue_background_event(
            subscriber,
            {"type": "run", "run_id": str(index), "status": "success"},
        )
    assert len(subscriber.critical) == 500


@pytest.mark.asyncio
async def test_background_action_returns_before_work_and_sse_snapshot_keeps_result(
    plugin, monkeypatch
):
    from starlette.requests import Request

    from astrbot.api.web import PluginRequest, bind_request_context

    monkeypatch.setattr(
        "astrbot.dashboard.api.chat._feishu_turn", AsyncMock(return_value=None)
    )
    app_id = json.loads(await save(plugin))["app_id"]

    async def receive():
        return {
            "type": "http.request",
            "body": b'{"button":"refresh","background":true}',
        }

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
        username="local",
        auth_via="jwt",
    )
    with bind_request_context(req):
        response = await plugin.run_action(app_id)
    payload = json.loads(response.body)
    assert payload["data"]["accepted"] is True
    run_id = payload["data"]["run_id"]
    await asyncio.wait_for(plugin._background_tasks[run_id], 5)
    assert plugin._background_runs[run_id]["status"] == "success"

    stream_request = PluginRequest(
        Request(
            {
                "type": "http",
                "method": "GET",
                "path": "/test",
                "headers": [],
                "query_string": b"",
            },
            receive,
        ),
        username="local",
        auth_via="jwt",
    )
    with bind_request_context(stream_request):
        stream = await plugin.events(app_id)
    assert (
        next(iter(plugin._background_subscribers[app_id, "local"])).queue.maxsize == 0
    )
    chunk = await anext(stream.body_iterator)
    snapshot = json.loads(chunk.removeprefix("data: ").strip())
    assert snapshot["type"] == "snapshot"
    assert snapshot["data"] and snapshot["runs"][0]["run_id"] == run_id
    await stream.body_iterator.aclose()
