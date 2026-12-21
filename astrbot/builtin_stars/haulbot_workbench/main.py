"""Custom workbench: small apps (page + scripts + data) written in local chat."""

import asyncio
import json
from pathlib import Path
from uuid import uuid4

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.interactive_ui import ViewResult
from astrbot.api.web import error_response, json_response, request
from astrbot.core.platform.astr_message_event import is_local_chat_event
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path
from astrbot.core.workspace import API_KEY_USERNAME_PREFIX

from .flow import FlowRunner, digest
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
        if hasattr(self, "_flow_runner"):
            self._flow_runner.runs.clear()
        await self.runner.close()

    def _flows(self) -> FlowRunner:
        if not hasattr(self, "_flow_runner"):
            self._flow_runner = FlowRunner(self.store, self.runner, self.context)
        return self._flow_runner

    async def workbench_instances(self, view_name: str) -> list[dict]:
        """Saved apps listed as entries of the workbench "+" launcher."""
        if view_name != "app":
            return []
        return [
            {"instance": app["id"], "title": app["name"]}
            for app in await asyncio.to_thread(self.store.all)
        ]

    # Chat model tools -----------------------------------------------------

    def _save_lock(self) -> asyncio.Lock:
        if not hasattr(self, "_app_save_lock"):
            self._app_save_lock = asyncio.Lock()
            self._flow_previews = {}
            self._flow_drafts = {}
        return self._app_save_lock

    @filter.llm_tool(name="workbench_preview_app")
    async def workbench_preview_app(
        self,
        event: AstrMessageEvent,
        title: str,
        html: str,
        instance_id: str = "",
        app_id: str = "",
    ) -> str | ViewResult:
        """在聊天工作台预览完整 HTML，可含内联 JS 和 CSS。需要真实数据时先用已有授权工具查询，将实际结果写入页面；本工具只显示 HTML，不取数、不试跑脚本。首版不传 instance_id，修改同一未保存页面时沿用返回的 instance_id。预览后在聊天里询问是否保存，用户确认最新内容后调用 workbench_save_app。预览按钮不运行应用脚本，保存后按钮和定时更新才生效。

        页面按钮必须显式绑定清单动作，普通 button 和按钮文案不会自动关联脚本。无参数动作使用 <button type="button" data-haulbot-action="清单按钮ID">按钮文案</button>，宿主只在用户点击后调用既有 run；不要再给同一按钮写另一套执行逻辑。带参数或已有自定义交互的按钮自行绑定事件并调用 window.haulbot.run(清单按钮ID, 参数对象)，不加声明绑定；自定义事件异步处理前用 event.preventDefault() 接管默认动作。不得按按钮文案猜清单 ID，预览和保存均不自动点击或执行动作。

        页面数据契约：window.haulbot.data 是全部历史记录（[{date, at, value}]），onData(cb) 会提供初始记录和后续历史更新；页面须用记录的 value 更新实际内容，不能只硬编码首版快照。有记录时按页面目标渲染，例如页面包含 id="result" 展示区时使用 window.haulbot.onData(records => { if (records.length) document.getElementById("result").textContent = JSON.stringify(records.at(-1).value); })。run(buttonId, args) 返回脚本 output 本身，不是带 ok/data 的接口包；历史数据由 onData 提供，执行失败会拒绝 Promise，应向用户显示实际失败且不自动重试。页面不能联网，实际取数由已授权脚本完成。

        Args:
            title(string): 标签标题，新建应用保存时使用同一名称。
            html(string): 完整页面 HTML，包含需要预览的实际查询结果。
            instance_id(string): 修改已有未保存预览时沿用工具返回的实例 ID，首次省略。
            app_id(string): 更新已保存应用时填写其 ID，首次创建省略。
        """
        if not is_local_chat_event(event):
            return LOCAL_ONLY
        if not isinstance(html, str) or not html.strip():
            return "页面 HTML 不能为空。"
        owner = getattr(event, "unified_msg_origin", "local")
        key = (owner, app_id or ("new", str(title).strip()))
        async with self._save_lock():
            previous = self._flow_previews.get(key)
            if previous and previous[0].get("renamed"):
                previous = None
            old_key = key
            if instance_id:
                match = next(
                    (
                        (k, v)
                        for k, v in self._flow_previews.items()
                        if k[0] == owner
                        and v[0]["instance_id"] == instance_id
                        and not v[0].get("renamed")
                    ),
                    None,
                )
                if match is None:
                    return "预览实例不属于当前会话，请重新预览。"
                old_key, previous = match
            page = {
                "instance_id": previous[0]["instance_id"] if previous else uuid4().hex,
                "html": html,
            }
            view = event.view_result(
                name="app",
                instance_id=page["instance_id"],
                title=title or "预览",
                data={"title": title, "html": html},
                text=json.dumps(
                    {
                        "instance_id": page["instance_id"],
                        "next": "已在工作台打开最新预览。请在聊天中询问用户是否保存。",
                    },
                    ensure_ascii=False,
                ),
            )
            if old_key != key:
                if old_key in self._flow_drafts:
                    self._flow_drafts[key] = self._flow_drafts.pop(old_key)
                # Retain the old identity so late confirmations cannot create a new app.
                previous[0]["renamed"] = True
            self._flow_previews[key] = (page, None)
            return view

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
        workflows=None,
    ) -> str | ViewResult:
        """把小应用保存到“自定义工作台”，或在传入 app_id 时更新已保存的应用（保留历史数据）。保存前必须先在聊天里把清单逐条列给用户：有哪些脚本、页面上哪个按钮调哪个脚本、哪些按钮是写操作（会对外产生影响）、脚本要调用哪些 HaulBot 工具（哪些是写类工具，如 feishu_send_message）、是否定时及频率，并附上每个脚本的完整源码（每个脚本用 <details><summary>文件名</summary> 包住代码块默认折叠，用户可展开查看）；用户明确同意后，才用 user_confirmed=true 调用。不要自行决定保存。先用 user_confirmed=false 调用，会校验清单并返回待确认的清单和脚本源码，照此列给用户。脚本以当前用户身份在本机运行，用户确认保存就是对脚本的授权。写类工具只能由页面上的写操作按钮经用户确认后执行，或由保存时确认过的定时任务执行。

        先预览过页面时，确认保存的 HTML 必须对应最新预览；改稿后请先向用户展示新效果。真实数据预览须先经已有授权工具实际查询，不能把样例当实测。

        HTML 按 workbench_preview_app 的契约绑定：无参数按钮用 data-haulbot-action="清单按钮ID"，需要参数时用显式事件调用 window.haulbot.run(id, args)，两者不重复绑定。只提供普通 button 不会触发脚本。用 window.haulbot.onData(records => ...) 将最新记录 value 渲染到页面；run 返回脚本 output，不要当成接口响应包。结构化工具查询使用 haulbot_app.call_json(name, **args)，它解析 JSON 文本或 MCP 结构化结果并返回原始对象或数组，不自动解包 data；先核对实际返回结构，失败不要转空数据或样例。

        脚本一律写 .py，不要写 .sh（Windows 运行不了），由 HaulBot 自带 Python 在本机运行（macOS 和 Windows 都要能跑）。只用 Python 标准库、haulbot_app 和 HaulBot 安装包里本来就有的包，不要 import 需要另装的第三方包；文件路径用 pathlib 拼接，不写死 / 或 \\ 分隔符，也不用 macOS 或 Windows 专用路径。保存时会检查每个脚本的语法和导入，不通过会返回文件、行号和原因，按提示改好再保存。脚本里 `import haulbot_app`：haulbot_app.call_tool(工具名, **参数) 调用清单里登记的 HaulBot 工具（如 feishu_read_messages、feishu_search_targets、已接的 MCP 工具），haulbot_app.read_data() 读本应用全部历史数据，haulbot_app.append_data(value, date=None) 按日期追加一条数据（不覆盖历史），haulbot_app.read_args() 读按钮或定时传入的参数。脚本也可以在最后一行打印一个 JSON，作为一条数据追加。脚本里不要写任何账号、令牌或密钥。

        跨应用流程通过 workflows 按按钮 id 声明。只引用 workbench_list_apps 中已保存的原动作，不复制目标源码。每步声明 alias、app_id、action_id、prepare_script、input_mapping（字段来源说明）、output_schema（JSON Schema）、join_key（本次输出关联键，或 input.字段）、rules、receipt_field（实际回执业务编号路径，可空）和可选 ai。prepare_script 是 D 自有 Python，read_args() 得到 {args, snapshots}，snapshots 为本次成功动作按步骤别名、业务项键索引的输出，不含历史。脚本打印 {"items":[{"item_key":"业务项键","input":{},"decision":"satisfied|unsatisfied|unknown","reason":"规则依据"}]}。同一步每项只能出现一次，按规则硬筛、排序且唯一选取后才标 satisfied，不能唯一确定则 unknown，不满足则 unsatisfied。首步可查询列表，宿主按 join_key 归并输出供后续脚本关联；后续不可新增或复活已停止的业务项。规则脚本不能调用工具或读写历史。ai={"enabled":true,"fields":["备注字段"],"criterion":"固定判据","chat_provider_id":"已配置模型ID"}，宿主只将每项 input 的声明字段交给 llm_generate，不给模型动作工具；未知、异常、缺依据均阻断。enabled=false 时零模型调用。下游每次写入仍须页面单独确认，启动 confirmed 不授权下游。流程不经聊天直跑或定时入口执行。

        保存流程必须先 user_confirmed=false；返回 manifest.workflows 含宿主解析的 write 和 definition_hash，和 script_sources 一同展示，用户明确同意后用完全相同内容保存。目标定义变化需重新预览确认。

        同一会话的新建草稿按应用名称区分，更新草稿按 app_id 区分；独立普通应用使用独立名称。流程草稿校验失败仍保留流程上下文，漏传或清空 workflows 必须重新预览，不能降为普通应用保存。

        同一业务项有多候选时，items 每项使用 {"item_key":"1","candidates":[{"candidate_key":"候选键","input":{"原动作参数":"仅显式映射"},"ai_input":{"备注":"仅用于判断"},"sort_values":{"quote":10},"decision":"satisfied|unsatisfied|unknown","reason":"硬筛依据"}]}。宿主先按每个候选的硬筛结论排除不满足者，再仅用 ai.fields 从 ai_input 取字段逐一判断；未知、异常、缺依据整项转人工。步骤 sort=[{"field":"quote","direction":"asc"}] 只从合格候选的 sort_values 排序，平局待处理，无排序且多候选也待处理。单候选仍可直接写 input/decision/reason，可另带 ai_input。AI 资料与排序值不注入实际动作参数，只有胜者 input 能进入确认框和 C；每项最多执行原动作一次。宿主保留 rule 和 ai 各自依据为 judgments，同时汇入 reason。

        Args:
            name(string): 应用名称。
            html(string): 页面 HTML（同 workbench_preview_app 的约定）。
            user_confirmed(boolean): 用户已在聊天中确认清单并同意保存时为 true。
            scripts(object): 脚本，{"文件名.py": "源码"}；只能是 .py，文件名只能含字母、数字、下划线、横线。
            buttons(array[object]): 页面按钮，[{"id": "refresh", "label": "刷新", "script": "collect.py", "write": false, "confirm": ""}]；write 为 true 的按钮必须写 confirm（如“预约 12 个订单”），执行前会弹框确认。
            tools(array[object]): 脚本可调用的 HaulBot 工具，[{"name": "feishu_read_messages", "write": false}]；会对外写入的工具 write 设为 true。
            schedule(object): 定时更新，{"script": "collect.py", "cron": "0 18 * * *", "args": {}}；不需要就不传。
            app_id(string): 更新已有应用时填写其 ID。
            workflows(object): 按按钮 id 索引的流程，如 {"run":{"steps":[{"alias":"A","app_id":"已保存应用ID","action_id":"query","prepare_script":"prepare.py","input_mapping":"args.filters -> input.filters","output_schema":{"type":"array","items":{"type":"object","properties":{"id":{"type":"string"}},"required":["id"]}},"join_key":"id","rules":"过滤无效项","receipt_field":"","ai":null}]}}。
        """
        if not is_local_chat_event(event):
            return LOCAL_ONLY
        lock = self._save_lock()
        owner = getattr(event, "unified_msg_origin", "local")
        preview_key = (owner, app_id or ("new", str(name).strip()))
        waiting_draft = self._flow_drafts.get(preview_key)
        visible_preview = self._flow_previews.get(preview_key)
        await lock.acquire()
        try:
            previous = self._flow_previews.get(preview_key)
            if previous and previous[0].get("renamed"):
                return json.dumps(
                    {
                        "saved": False,
                        "next": "预览已改名，请使用最新名称和页面，在聊天中确认后保存。",
                    },
                    ensure_ascii=False,
                )
            # A queued request cannot consume a preview published after it arrived.
            preview_matches = previous is visible_preview and (
                previous is None or previous[0]["html"] == html
            )
            if previous is visible_preview and previous is not None:
                self._flow_previews[preview_key] = (previous[0], None)
            else:
                previous = None
            draft = self._flow_drafts.get(preview_key) or waiting_draft
            if draft is not None:
                self._flow_drafts[preview_key] = draft
            flow_definitions = _json_arg(workflows, {})
            if not isinstance(flow_definitions, dict):
                raise AppError("workflows 需是以按钮 id 为键的对象。")
            if draft is None and flow_definitions:
                draft = {"manifest": {}, "script_sources": {}}
                self._flow_drafts[preview_key] = draft
            retained = draft["manifest"].get("workflows", {}) if draft else {}
            if not flow_definitions and app_id and not retained:
                retained = (await asyncio.to_thread(self.store.get, app_id)).get(
                    "workflows", {}
                )
            missing_flow = not flow_definitions and bool(retained)
            if not flow_definitions and draft is not None and not retained:
                raise AppError(
                    "此草稿已声明流程，请重新提供完整 workflows 并预览确认。"
                )
            if missing_flow:
                flow_definitions = retained
            script_sources = _json_arg(scripts, {})
            if missing_flow and scripts is None:
                if draft:
                    script_sources = draft["script_sources"]
                else:
                    saved = await asyncio.to_thread(self.store.get, app_id)
                    script_sources = {
                        name: await asyncio.to_thread(
                            self.store.script_path(app_id, name).read_text, "utf-8"
                        )
                        for name in saved["scripts"]
                    }
            if flow_definitions and (draft is None or not retained):
                draft = {
                    "manifest": {"workflows": flow_definitions},
                    "script_sources": script_sources,
                }
                self._flow_drafts[preview_key] = draft
            manifest = normalize_manifest(
                name=name,
                scripts=script_sources,
                buttons=_json_arg(buttons, []),
                tools=_json_arg(tools, []),
                schedule=_json_arg(schedule, None),
            )
            if flow_definitions:
                manifest["workflows"] = await asyncio.to_thread(
                    self._flows().normalize,
                    manifest,
                    script_sources,
                    flow_definitions,
                    app_id,
                )
                manifest["workflow_sources_hash"] = digest(script_sources)
                if manifest["schedule"] and manifest["schedule"]["script"] in {
                    step["prepare_script"]
                    for flow in manifest["workflows"].values()
                    for step in flow["steps"]
                }:
                    raise AppError("流程规则脚本不能作为定时任务运行。")
            if flow_definitions:
                approval = digest(
                    {"manifest": manifest, "html": html, "scripts": script_sources}
                )
                preview_matches = (
                    preview_matches
                    and not missing_flow
                    and previous is not None
                    and previous[1] == approval
                )
            if user_confirmed is not True or not preview_matches:
                # The user approves the scripts themselves, not only their names.
                pending = {
                    "saved": False,
                    "next": "把下面的清单和每个脚本的完整源码（默认折叠）列给用户，"
                    "用户明确同意后再以 user_confirmed=true 保存。",
                    "manifest": manifest,
                    "script_sources": script_sources,
                }
                if not flow_definitions and not preview_matches:
                    pending["next"] = (
                        "页面已更新，请使用最新预览的 HTML，在聊天中确认后保存。"
                    )
                if flow_definitions:
                    preview_data = {
                        "title": name,
                        "html": html,
                        "manifest": manifest,
                        "script_sources": script_sources,
                    }
                    if (
                        len(json.dumps(preview_data, ensure_ascii=False).encode())
                        > 1024 * 1024
                    ):
                        raise AppError(
                            "保存预览超过 1 MB，请减少页面或脚本内容后重试。"
                        )
                    instance_id = (
                        previous[0]["instance_id"] if previous else uuid4().hex
                    )
                    view = event.view_result(
                        name="app",
                        instance_id=instance_id,
                        title=name,
                        data=preview_data,
                        text=json.dumps(pending, ensure_ascii=False),
                    )
                    self._flow_previews[preview_key] = (
                        {"instance_id": instance_id, "html": html},
                        approval,
                    )
                    self._flow_drafts[preview_key] = {
                        "manifest": manifest,
                        "script_sources": script_sources,
                    }
                    return view
                return json.dumps(pending, ensure_ascii=False)
            record = await asyncio.to_thread(
                self.store.save,
                {**manifest, "origin": "chatui"},
                html,
                script_sources,
                app_id=app_id or None,
            )
            record = await self._apply_schedule(record)
            self._flow_drafts.pop(preview_key, None)
            self._flow_previews.pop(preview_key, None)
        except AppError as exc:
            return str(exc)
        finally:
            lock.release()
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
            if not isinstance(body, dict):
                raise AppError("请求体需是 JSON 对象。")
            if "run_id" in body or "cursor" in body:
                if set(body) - {"run_id", "cursor", "confirm"}:
                    raise AppError(
                        "续跑只能提交运行凭据和确认决定，不能替换动作或参数。"
                    )
                result = await self._flows().resume(
                    app_id,
                    body.get("run_id"),
                    body.get("cursor"),
                    request.username,
                    body.get("confirm"),
                )
                return {
                    **result,
                    "data": await asyncio.to_thread(self.store.read_data, app_id),
                }
            return await self.press_button(
                app_id,
                str(body.get("button") or ""),
                body.get("args") or {},
                confirmed=body.get("confirmed") is True,
                user=request.username,
            )

        return await self._respond(action)

    async def press_button(
        self,
        app_id: str,
        button_id: str,
        args: dict,
        *,
        confirmed: bool,
        user: str = "local",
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
        if not isinstance(args, dict):
            raise AppError("按钮参数需是对象。")
        if button_id in manifest.get("workflows", {}):
            result = await self._flows().start(app_id, button_id, args, user)
            return {
                **result,
                "data": await asyncio.to_thread(self.store.read_data, app_id),
            }
        if button["write"] and not confirmed:
            raise AppError(f"需要先确认：{button['confirm']}")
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
