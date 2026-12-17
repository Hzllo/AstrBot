"""Custom workbench: small apps (page + scripts + data) written in local chat."""

import asyncio
import json
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.web import error_response, json_response, request
from astrbot.core.platform.astr_message_event import is_local_chat_event
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path
from astrbot.core.workspace import API_KEY_USERNAME_PREFIX

from .runner import AppRunner
from .store import AppError, AppStore, normalize_manifest

PLUGIN = "haulbot_workbench"
LOCAL_ONLY = "自定义工作台只能在本机用户聊天中创建和使用。"


def _json_arg(value, default):
    """Accept tool arguments sent either as JSON values or JSON strings."""
    if value in (None, ""):
        return default
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError as exc:
            raise AppError("参数不是合法的 JSON。") from exc
    return value


class Main(star.Star):
    async def initialize(self):
        self.store = AppStore(Path(get_astrbot_plugin_data_path()) / PLUGIN / "apps")
        self.runner = AppRunner(self.store, self.context.get_llm_tool_manager())
        for route, handler, methods, desc in (
            ("apps", self.list_apps, ["GET"], "List custom workbench apps"),
            ("apps/<app_id>", self.get_app, ["GET"], "Get a custom workbench app"),
            ("apps/<app_id>/rename", self.rename_app, ["POST"], "Rename an app"),
            ("apps/<app_id>/delete", self.delete_app, ["POST"], "Delete an app"),
            ("apps/<app_id>/actions", self.run_action, ["POST"], "Run an app button"),
        ):
            self.context.register_web_api(f"/{PLUGIN}/{route}", handler, methods, desc)
        for app in await asyncio.to_thread(self.store.all):
            if app.get("cron_job_id"):
                await self.context.cron_manager.register_basic_handler(
                    app["cron_job_id"], self._run_scheduled
                )

    async def terminate(self):
        await self.runner.close()

    async def workbench_instances(self, view_name: str) -> list[dict]:
        """Saved apps listed as entries of the workbench "+" launcher."""
        if view_name != "app":
            return []
        return [
            {"instance": app["id"], "title": app["name"]}
            for app in await asyncio.to_thread(self.store.all)
        ]

    # Chat model tools -----------------------------------------------------

    @filter.llm_tool(name="workbench_preview_app")
    async def workbench_preview_app(
        self, event: AstrMessageEvent, title: str, html: str
    ):
        """在聊天右侧工作台预览你为用户写的自定义工作台页面（HTML，可含内联 JS 和 CSS）。页面在沙箱中显示，按钮在预览里不会执行脚本。预览后要问用户“要不要保存到自定义工作台”。页面通过 window.haulbot 读数据：haulbot.data 是全部历史记录（[{date, at, value}]，按时间先后），haulbot.onData(cb) 在数据更新时回调，haulbot.run(buttonId, args) 执行清单里登记的按钮。页面不能直接访问网络或本机接口，取数据要靠应用脚本。

        Args:
            title(string): 标签标题。
            html(string): 完整的页面 HTML。
        """
        if not is_local_chat_event(event):
            return LOCAL_ONLY
        if not isinstance(html, str) or not html.strip():
            return "页面 HTML 不能为空。"
        return event.view_result(
            name="app",
            title=title or "预览",
            data={"title": title, "html": html},
            text="已在工作台打开预览。请问用户是否要保存到自定义工作台。",
        )

    @filter.llm_tool(name="workbench_save_app")
    async def workbench_save_app(
        self,
        event: AstrMessageEvent,
        name: str,
        html: str,
        user_confirmed: bool,
        scripts=None,
        buttons=None,
        tools=None,
        schedule=None,
        app_id: str = "",
    ) -> str:
        """把小应用保存到“自定义工作台”，或在传入 app_id 时更新已保存的应用（保留历史数据）。保存前必须先在聊天里把清单逐条列给用户：有哪些脚本、页面上哪个按钮调哪个脚本、哪些按钮是写操作（会对外产生影响）、脚本要调用哪些 HaulBot 工具（哪些是写类工具，如 feishu_send_message）、是否定时及频率，并附上每个脚本的完整源码（每个脚本用 <details><summary>文件名</summary> 包住代码块默认折叠，用户可展开查看）；用户明确同意后，才用 user_confirmed=true 调用。不要自行决定保存。先用 user_confirmed=false 调用，会校验清单并返回待确认的清单和脚本源码，照此列给用户。脚本以当前用户身份在本机运行，用户确认保存就是对脚本的授权。写类工具只能由页面上的写操作按钮经用户确认后执行，或由保存时确认过的定时任务执行。

        脚本一律写 .py，不要写 .sh（Windows 运行不了），由 HaulBot 自带 Python 在本机运行（macOS 和 Windows 都要能跑）。只用 Python 标准库、haulbot_app 和 HaulBot 安装包里本来就有的包，不要 import 需要另装的第三方包；文件路径用 pathlib 拼接，不写死 / 或 \\ 分隔符，也不用 macOS 或 Windows 专用路径。保存时会检查每个脚本的语法和导入，不通过会返回文件、行号和原因，按提示改好再保存。脚本里 `import haulbot_app`：haulbot_app.call_tool(工具名, **参数) 调用清单里登记的 HaulBot 工具（如 feishu_read_messages、feishu_search_targets、已接的 MCP 工具），haulbot_app.read_data() 读本应用全部历史数据，haulbot_app.append_data(value, date=None) 按日期追加一条数据（不覆盖历史），haulbot_app.read_args() 读按钮或定时传入的参数。脚本也可以在最后一行打印一个 JSON，作为一条数据追加。脚本里不要写任何账号、令牌或密钥。

        Args:
            name(string): 应用名称。
            html(string): 页面 HTML（同 workbench_preview_app 的约定）。
            user_confirmed(boolean): 用户已在聊天中确认清单并同意保存时为 true。
            scripts(object): 脚本，{"文件名.py": "源码"}；只能是 .py，文件名只能含字母、数字、下划线、横线。
            buttons(array[object]): 页面按钮，[{"id": "refresh", "label": "刷新", "script": "collect.py", "write": false, "confirm": ""}]；write 为 true 的按钮必须写 confirm（如“预约 12 个订单”），执行前会弹框确认。
            tools(array[object]): 脚本可调用的 HaulBot 工具，[{"name": "feishu_read_messages", "write": false}]；会对外写入的工具 write 设为 true。
            schedule(object): 定时更新，{"script": "collect.py", "cron": "0 18 * * *", "args": {}}；不需要就不传。
            app_id(string): 更新已有应用时填写其 ID。
        """
        if not is_local_chat_event(event):
            return LOCAL_ONLY
        try:
            script_sources = _json_arg(scripts, {})
            manifest = normalize_manifest(
                name=name,
                scripts=script_sources,
                buttons=_json_arg(buttons, []),
                tools=_json_arg(tools, []),
                schedule=_json_arg(schedule, None),
            )
            if user_confirmed is not True:
                # The user approves the scripts themselves, not only their names.
                return json.dumps(
                    {
                        "saved": False,
                        "next": "把下面的清单和每个脚本的完整源码（默认折叠）列给用户，"
                        "用户明确同意后再以 user_confirmed=true 保存。",
                        "manifest": manifest,
                        "script_sources": script_sources,
                    },
                    ensure_ascii=False,
                )
            record = await asyncio.to_thread(
                self.store.save,
                {**manifest, "origin": "chatui"},
                html,
                script_sources,
                app_id=app_id or None,
            )
            record = await self._apply_schedule(record)
        except AppError as exc:
            return str(exc)
        return json.dumps(
            {"app_id": record["id"], "name": record["name"], "saved": True},
            ensure_ascii=False,
        )

    @filter.llm_tool(name="workbench_run_app_script")
    async def workbench_run_app_script(
        self, event: AstrMessageEvent, app_id: str, script: str, args=None
    ) -> str:
        """运行已保存应用清单里登记的一个脚本，用于测试或手动更新数据；脚本输出会追加到应用数据区。这里运行的脚本不能调用写类工具（如发飞书消息），写操作只能由用户在页面上点写操作按钮并确认后执行。

        Args:
            app_id(string): 应用 ID。
            script(string): 清单里登记的脚本文件名。
            args(object): 传给脚本的参数。
        """
        if not is_local_chat_event(event):
            return LOCAL_ONLY
        try:
            result = await self.runner.run_script(
                app_id, script, _json_arg(args, {}), allow_write=False
            )
        except AppError as exc:
            return str(exc)
        return json.dumps(result, ensure_ascii=False, default=str)

    @filter.llm_tool(name="workbench_list_apps")
    async def workbench_list_apps(self, event: AstrMessageEvent) -> str:
        """列出已保存的自定义工作台应用及其清单，便于更新已有应用。"""
        if not is_local_chat_event(event):
            return LOCAL_ONLY
        return json.dumps(await asyncio.to_thread(self.store.all), ensure_ascii=False)

    # Schedule -------------------------------------------------------------

    async def _apply_schedule(self, record: dict) -> dict:
        """Point the app's future task at its manifest schedule."""
        cron = self.context.cron_manager
        if record.get("cron_job_id"):
            await cron.delete_job(record["cron_job_id"])
            record = await asyncio.to_thread(
                self.store.update, record["id"], cron_job_id=None
            )
        schedule = record.get("schedule")
        if not schedule:
            return record
        try:
            job = await cron.add_basic_job(
                name=f"自定义工作台：{record['name']}",
                cron_expression=schedule["cron"],
                handler=self._run_scheduled,
                description=f"定时运行脚本 {schedule['script']}",
                payload={
                    "app_id": record["id"],
                    "script": schedule["script"],
                    "args": schedule["args"],
                },
                persistent=True,
            )
        except Exception as exc:
            raise AppError("定时设置无效，请检查 cron 表达式。") from exc
        return await asyncio.to_thread(
            self.store.update, record["id"], cron_job_id=job.job_id
        )

    async def _run_scheduled(self, app_id: str, script: str, args: dict | None = None):
        # The script runs directly; the chat model is not involved each time.
        # The schedule and its tools were confirmed by the user when saving.
        result = await self.runner.run_script(
            app_id, script, args or {}, allow_write=True
        )
        if not result["ok"]:
            raise RuntimeError(result["error"])

    # Dashboard API --------------------------------------------------------

    @staticmethod
    def _authenticated():
        # Only the dashboard user's login session, never an API key: these routes
        # run app scripts and expose app data.
        username = request.username or ""
        if request.auth_via != "jwt" or username.startswith(API_KEY_USERNAME_PREFIX):
            raise PermissionError("自定义工作台只接受本机登录用户的操作。")

    async def _respond(self, action):
        try:
            self._authenticated()
            return json_response({"status": "ok", "data": await action()})
        except PermissionError as exc:
            return error_response(str(exc), status_code=403)
        except AppError as exc:
            return error_response(str(exc), status_code=400)

    async def list_apps(self):
        async def action():
            return [
                {key: app[key] for key in ("id", "name", "schedule", "updated_at")}
                for app in await asyncio.to_thread(self.store.all)
            ]

        return await self._respond(action)

    async def get_app(self, app_id: str):
        async def action():
            manifest = await asyncio.to_thread(self.store.get, app_id)
            return {
                "app": manifest,
                "html": await asyncio.to_thread(self.store.html, app_id),
                "data": await asyncio.to_thread(self.store.read_data, app_id),
            }

        return await self._respond(action)

    async def rename_app(self, app_id: str):
        async def action():
            body = await request.json(default={})
            return await asyncio.to_thread(self.store.rename, app_id, body.get("name"))

        return await self._respond(action)

    async def delete_app(self, app_id: str):
        async def action():
            record = await self.delete(app_id)
            return {"id": record["id"]}

        return await self._respond(action)

    async def delete(self, app_id: str) -> dict:
        """Delete an app with its data, schedule and live script tokens."""
        record = await asyncio.to_thread(self.store.get, app_id)
        if record.get("cron_job_id"):
            await self.context.cron_manager.delete_job(record["cron_job_id"])
        self.runner.revoke_app(app_id)
        return await asyncio.to_thread(self.store.delete, app_id)

    async def run_action(self, app_id: str):
        async def action():
            body = await request.json(default={})
            return await self.press_button(
                app_id,
                str(body.get("button") or ""),
                body.get("args") or {},
                confirmed=body.get("confirmed") is True,
            )

        return await self._respond(action)

    async def press_button(
        self, app_id: str, button_id: str, args: dict, *, confirmed: bool
    ) -> dict:
        """Run the script of a page button registered in the app's manifest.

        Raises:
            AppError: Unknown app or button, an app not saved from local chat, or
                a write button pressed without confirmation.
        """
        manifest = await asyncio.to_thread(self.store.get, app_id)
        if manifest.get("origin") != "chatui":
            raise AppError(LOCAL_ONLY)
        button = next(
            (item for item in manifest["buttons"] if item["id"] == button_id), None
        )
        if button is None:
            raise AppError("按钮不在应用清单中。")
        if button["write"] and not confirmed:
            raise AppError(f"需要先确认：{button['confirm']}")
        if not isinstance(args, dict):
            raise AppError("按钮参数需是对象。")
        # Write tools run only after the user confirmed a write button.
        result = await self.runner.run_script(
            app_id, button["script"], args, allow_write=button["write"] and confirmed
        )
        if not result["ok"]:
            logger.info(
                "Workbench app button failed: app=%s button=%s", app_id, button_id
            )
        return {
            **result,
            "data": await asyncio.to_thread(self.store.read_data, app_id),
        }
