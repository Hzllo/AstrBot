"""Custom workbench: small apps (page + scripts + data) written in local chat."""

import asyncio
import json
import uuid
from collections import Counter
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.interactive_ui import ViewResult
from astrbot.api.web import error_response, json_response, request
from astrbot.core.platform.astr_message_event import is_local_chat_event
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path
from astrbot.core.workspace import API_KEY_USERNAME_PREFIX

from .flow import FlowRunner, digest
from .runner import AppRunner
from .store import SCRIPT_FILE, AppError, AppStore, normalize_manifest
from .trial import run_trial

PLUGIN = "haulbot_workbench"
LOCAL_ONLY = "自定义工作台只能在本机用户聊天中创建和使用。"
GOAL_METHODS = ("sample", "live", "dry_run")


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


def _snapshot(data: dict) -> dict:
    """Detach mutable tool arguments and enforce the chat view size budget."""
    try:
        encoded = json.dumps(data, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise AppError("草稿或试跑结果不是合法的 JSON。") from exc
    if len(encoded.encode()) > 1024 * 1024 - 1024:
        raise AppError("保存预览超过 1 MB，请减少页面、样例或脚本内容后重试。")
    return json.loads(encoded)


def _goals(value: object, draft: dict) -> list[dict]:
    """Keep required checks across edits, including retries with omitted goals."""
    previous = draft.get("goals", [])
    entries = _json_arg(value, previous)
    if not isinstance(entries, list):
        raise AppError("goals 必须是步骤列表。")
    goals = []
    for index, entry in enumerate(entries):
        if isinstance(entry, dict) and entry.get("method") not in GOAL_METHODS:
            raise AppError(
                f"goals[{index}].method 只能是 sample（样例）、live（已授权实测）"
                "或 dry_run（工具官方试运行），不能用 tool。"
            )
        if (
            not isinstance(entry, dict)
            or set(entry) - {"goal", "button", "method", "required", "tool", "args", "expected"}
            or any(
                not isinstance(entry.get(key), str) or not entry[key].strip()
                for key in ("goal", "button")
            )
            or not isinstance(entry.get("required", True), bool)
            or not isinstance(entry.get("args", {}), dict)
            or not isinstance(entry.get("tool", ""), str)
            or entry.get("tool", "").startswith("workbench_")
        ):
            raise AppError("请核对目标、按钮、验证方式、工具、实参和预期结果。")
        goals.append({"required": True, "args": {}, "tool": "", **entry})

    def required_counts(items: list[dict]) -> Counter:
        return Counter(
            (item["goal"], item["button"], item["method"], item["tool"])
            for item in items
            if item["required"]
        )

    if required_counts(previous) - required_counts(goals):
        raise AppError("修稿不能删除或降级必验目标。")
    return goals


async def _trial(
    manifest: dict,
    draft: dict,
    button: str | None = None,
    args: dict | None = None,
    data: list | None = None,
) -> dict:
    samples = draft["samples"]
    goals, receipts = draft["goals"], draft["receipts"]
    if button is not None:
        selected = [i for i, goal in enumerate(goals) if goal["button"] == button]
        goals = [goals[i] for i in selected]
        receipts = [receipts[i] for i in selected]
    workflows = manifest.get("workflows", {})
    if workflows and (button is None or button in workflows):
        # Preview each rule on synthetic snapshots without starting a live flow.
        buttons = []
        inputs = dict(samples.get("args", {}))
        for item in manifest["buttons"]:
            key = item["id"]
            if button and key != button:
                continue
            if key not in workflows:
                buttons.append(item)
                continue
            previous = {}
            for step in workflows[key]["steps"]:
                alias = step["alias"]
                action = f"{key}:{alias}"
                buttons.append({**item, "id": action, "script": step["prepare_script"]})
                inputs[action] = {
                    "args": args if args is not None else inputs.get(key, {}),
                    "snapshots": dict(previous),
                }
                previous[alias] = samples.get("snapshots", {}).get(alias, {})
        manifest = {**manifest, "buttons": buttons}
        if button:
            manifest["schedule"] = None
        samples = {**samples, "args": inputs}
        button = args = None
    return await run_trial(
        manifest,
        draft["scripts"],
        samples,
        button=button,
        args=args,
        data=data,
        goals=goals,
        receipts=receipts,
    )


class Main(star.Star):
    async def initialize(self):
        self.store = AppStore(Path(get_astrbot_plugin_data_path()) / PLUGIN / "apps")
        self.runner = AppRunner(self.store, self.context.get_llm_tool_manager())
        # Decorator docstrings only describe array items as objects.
        goal_schema = {
            "type": "object",
            "properties": {
                "goal": {"type": "string"},
                "button": {"type": "string"},
                "method": {"type": "string", "enum": list(GOAL_METHODS)},
                "required": {"type": "boolean"},
                "tool": {"type": "string"},
                "args": {"type": "object"},
                "expected": {
                    "anyOf": [
                        *[
                            {"type": kind}
                            for kind in ("object", "string", "number", "boolean")
                        ],
                        {
                            "type": "array",
                            "items": {
                                "anyOf": [
                                    {"type": kind}
                                    for kind in (
                                        "object",
                                        "string",
                                        "number",
                                        "boolean",
                                        "null",
                                    )
                                ]
                            },
                        },
                    ],
                    "description": "可核对的结果字段或精确值，不是目标描述。",
                },
            },
            "required": ["goal", "button", "method", "expected"],
            "additionalProperties": False,
        }
        for name in ("workbench_preview_app", "workbench_save_app"):
            tool = self.context.get_llm_tool_manager().get_func(name)
            if tool is not None:
                tool.parameters["properties"]["goals"]["items"] = goal_schema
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

    @filter.on_using_llm_tool()
    async def begin_trial_tool(self, event: AstrMessageEvent, tool, tool_args):
        """Bind an existing host call to one declared step before it runs."""
        token = getattr(event, "_workbench_preview", None)
        if not token or not is_local_chat_event(event):
            return
        owner = getattr(event, "unified_msg_origin", "local")
        key = self._draft_key(owner, token)
        if key is None:
            return
        draft = self._drafts[key]
        for index, goal in enumerate(draft["goals"]):
            if (
                goal["method"] != "sample"
                and goal["tool"] == tool.name
                and draft["observations"][index] is None
            ):
                arguments = _snapshot(tool_args if tool_args is not None else {})
                draft["inflight"][id(asyncio.current_task()), tool.name] = index
                draft["observations"][index] = {
                    "tool": tool.name, "args": arguments, "result": None,
                    "error": "尚无工具回执，请核对结果，勿重发。", "pending": True,
                }
                break

    @filter.on_llm_tool_respond()
    async def observe_trial_tool(self, event: AstrMessageEvent, tool, tool_args, tool_result):
        """Keep the actual tool result private to this draft and declared call."""
        token = getattr(event, "_workbench_preview", None)
        if not token or not is_local_chat_event(event):
            return
        key = self._draft_key(getattr(event, "unified_msg_origin", "local"), token)
        if key is None:
            return
        draft = self._drafts[key]
        index = draft["inflight"].pop((id(asyncio.current_task()), tool.name), None)
        if index is None or tool_result is None:
            return
        receipt = draft["observations"][index]
        if digest(receipt["args"]) != digest(draft["goals"][index]["args"]):
            receipt["pending"] = False
            receipt["error"] = "工具实际参数与目标不一致。"
            return
        result = getattr(tool_result, "structuredContent", None)
        if result is None:
            result = "\n".join(
                getattr(part, "text", "") for part in getattr(tool_result, "content", []) or []
            )
        if getattr(tool_result, "isError", False):
            receipt["pending"] = False
            receipt["error"] = "工具返回失败。"
        elif result is not None and result != "":
            receipt.update(_snapshot({"result": result, "error": "", "pending": False}))

    @filter.llm_tool(name="workbench_preview_app")
    async def workbench_preview_app(
        self,
        event: AstrMessageEvent,
        title: str,
        html: str = "",
        scripts=None,
        buttons=None,
        tools=None,
        schedule=None,
        app_id: str = "",
        workflows=None,
        samples=None,
        goals=None,
    ) -> str | ViewResult:
        """创建或修改工作台草稿并自动试跑。首次传完整页面、脚本、按钮和样例。检查 trial 中的真实脚本输出及错误，失败立即修后重试，绝不先保存测试。只修脚本时传同名或原 app_id 和变化的脚本。通过后用户在预览中点一次确认保存，不再询问。页面用 window.haulbot.data 读取 [{date,at,value}]，onData(cb) 监听更新，run(buttonId,args) 执行按钮。刷新和操作回执要分别展示，不能把回执当刷新数据。页面不能直接联网。工具返回文本 JSON 时用 haulbot_app.call_json，解析失败报错，禁止转空列表。

        ok=false 或返回错误时未生成预览，必须修正参数并重试，禁止声称已展开或已设置定时任务。预览不是保存，schedule 仅为拟保存配置，只有用户确认保存成功后才可能创建定时任务。

        先按用户目标列出必验步骤和预期，分别选已获授权的测试环境实测 live、工具官方试运行 dry_run 或样例 sample。预览和保存不授予业务权限。先预览声明目标，再在同轮通过已授权的原工具按目标顺序调用，官方试运行须传官方实际参数，再用同名或同 app_id 重测草稿。需要核对实际效果时另列查回步骤。结果不明先查证，不得因修稿或重测重复提交。样例只验证样例，逐项报告通过、失败和未验证。

        交互页面必须注册 window.haulbot.onTrial(async () => { ... })，等待数据渲染，检查 DOM 中的字段和实际行数，执行筛选、勾选、点击预览按钮并等待异步结果回显后再返回。有按钮必须通过点击实际调用 haulbot.run，按钮 ID 与参数必须与本轮 trial.buttons 对应的 button、args 完全一致；断言失败 throw new Error("具体原因")。每次预览后必须用返回的 draft_id 调用 workbench_trial_result，pending 时继续查询，失败修复重试。取得页面和脚本全部通过的结果前，禁止声称成功或询问保存。

        Args:
            title(string): 应用名，新建后保持同名。
            html(string): 完整页面，可含内联 JS 和 CSS，省略保留。
            scripts(object): Python 文件名到源码的映射，保留未修改文件。
            buttons(array[object]): 按钮清单，含 id、label、script、write 和 confirm。
            tools(array[object]): 工具清单，含 name 和 write。
            schedule(object): 定时配置，含 script、cron 和 args。
            app_id(string): 更新已保存应用时的原 ID。
            workflows(object): 跨应用流程，格式见 workbench_save_app。
            samples(object): {"tools":{"工具名":"样例返回值"},"args":{"按钮id":{}}}，按实际返回结构提供合成数据和关键动作的有效参数。样例不作为真实证据。
            goals(array[object]): 每步含 goal、button、method（仅 sample/live/dry_run，不能用 tool）、required（默认 true）、tool、args（工具实际参数）、expected（可核对的结果字段或精确值，如 {"ok":true}，不能写自然语言目标）。样例预览用 sample，不代表真实调用成功。同一按钮的页面参数放 samples.args。
        """
        return await self.workbench_save_app(
            event,
            title,
            html,
            scripts=scripts,
            buttons=buttons,
            tools=tools,
            schedule=schedule,
            app_id=app_id,
            workflows=workflows,
            samples=samples,
            goals=goals,
        )

    @filter.llm_tool(name="workbench_save_app")
    async def workbench_save_app(
        self,
        event: AstrMessageEvent,
        name: str,
        html: str = "",
        user_confirmed: bool = False,
        scripts=None,
        buttons=None,
        tools=None,
        schedule=None,
        app_id: str = "",
        workflows=None,
        samples=None,
        goals=None,
    ) -> str | ViewResult:
        """准备工作台保存预览。行为与 workbench_preview_app 相同，修改后自动重试整份草稿，按用户目标核验。模型不能确认保存。出错按 trial 修复脚本再试，严禁先保存测试。通过后由用户在预览里检查清单和源码并点一次保存，不重复问。脚本将以当前用户身份在本机运行，明确标记写按钮、工具和定时影响。脚本用 haulbot_app.call_tool(name, **args) 或 call_json(name, **args) 解析文本 JSON，解析错误直接抛出。read_args() 读按钮参数，read_data() 读历史，append_data(value,date=None) 追加数据，或打印一行 JSON。不得在脚本内写凭据。

        ok=false 或返回错误时未生成预览，必须修正参数并重试，禁止声称已展开或已设置定时任务。预览不是保存，schedule 仅为拟保存配置，只有用户确认保存成功后才可能创建定时任务。

        先按用户目标列出必验步骤和预期，分别选已获授权的测试环境实测 live、工具官方试运行 dry_run 或样例 sample。预览和保存不授予业务权限。先预览声明目标，再在同轮通过已授权的原工具按目标顺序调用，官方试运行须传官方实际参数，再用同名或同 app_id 重测草稿。需要核对实际效果时另列查回步骤。结果不明先查证，不得因修稿或重测重复提交。样例只验证样例，逐项报告通过、失败和未验证。

        交互页面必须注册 window.haulbot.onTrial(async () => { ... })，等待数据渲染，检查 DOM 中的字段和实际行数，执行筛选、勾选、点击预览按钮并等待异步结果回显后再返回。有按钮必须通过点击实际调用 haulbot.run，按钮 ID 与参数必须与本轮 trial.buttons 对应的 button、args 完全一致；断言失败 throw new Error("具体原因")。每次预览后必须用返回的 draft_id 调用 workbench_trial_result，pending 时继续查询，失败修复重试。取得页面和脚本全部通过的结果前，禁止声称成功或询问保存。

        跨应用流程通过 workflows 按按钮 id 声明。只引用 workbench_list_apps 中已保存的原动作，不复制目标源码。每步声明 alias、app_id、action_id、prepare_script、input_mapping（字段来源说明）、output_schema（JSON Schema）、join_key（本次输出关联键，或 input.字段）、rules、receipt_field（实际回执业务编号路径，可空）和可选 ai。prepare_script 是 D 自有 Python，read_args() 得到 {args, snapshots}，snapshots 为本次成功动作按步骤别名、业务项键索引的输出，不含历史。脚本打印 {"items":[{"item_key":"业务项键","input":{},"decision":"satisfied|unsatisfied|unknown","reason":"规则依据"}]}。同一步每项只能出现一次，按规则硬筛、排序且唯一选取后才标 satisfied，不能唯一确定则 unknown，不满足则 unsatisfied。首步可查询列表，宿主按 join_key 归并输出供后续脚本关联；后续不可新增或复活已停止的业务项。规则脚本不能调用工具或读写历史。ai={"enabled":true,"fields":["备注字段"],"criterion":"固定判据","chat_provider_id":"已配置模型ID"}，宿主只将每项 input 的声明字段交给 llm_generate，不给模型动作工具；未知、异常、缺依据均阻断。enabled=false 时零模型调用。下游每次写入仍须页面单独确认，启动 confirmed 不授权下游。流程不经聊天直跑或定时入口执行。

        跨应用草稿用 samples.snapshots 按步骤别名提供模拟快照。仅试跑规则脚本，不执行目标及模型。保存前会核对所引用动作定义，定义变化需重新试跑。

        同一业务项有多候选时，items 每项使用 {"item_key":"1","candidates":[{"candidate_key":"候选键","input":{"原动作参数":"仅显式映射"},"ai_input":{"备注":"仅用于判断"},"sort_values":{"quote":10},"decision":"satisfied|unsatisfied|unknown","reason":"硬筛依据"}]}。宿主先按每个候选的硬筛结论排除不满足者，再仅用 ai.fields 从 ai_input 取字段逐一判断；未知、异常、缺依据整项转人工。步骤 sort=[{"field":"quote","direction":"asc"}] 只从合格候选的 sort_values 排序，平局待处理，无排序且多候选也待处理。单候选仍可直接写 input/decision/reason，可另带 ai_input。AI 资料与排序值不注入实际动作参数，只有胜者 input 能进入确认框和 C；每项最多执行原动作一次。宿主保留 rule 和 ai 各自依据为 judgments，同时汇入 reason。

        Args:
            name(string): 应用名称。
            html(string): 完整页面，省略保留，其他未传字段及未修改脚本也保留。
            samples(object): 样例工具结果 tools 和按按钮 id 组织的参数 args，格式见 workbench_preview_app。
            goals(array[object]): 每步含 goal、button、method（仅 sample/live/dry_run，不能用 tool）、required（默认 true）、tool、args（工具实际参数）、expected（可核对的结果字段或精确值，如 {"ok":true}，不能写自然语言目标）。样例预览用 sample，不代表真实调用成功。同一按钮的页面参数放 samples.args。
            user_confirmed(boolean): 保留参数，始终传 false，不会触发保存。
            scripts(object): 脚本，{"文件名.py": "源码"}；只能是 .py，文件名只能含字母、数字、下划线、横线。
            buttons(array[object]): 页面按钮，[{"id": "refresh", "label": "刷新", "script": "collect.py", "write": false, "confirm": ""}]；write 为 true 的按钮必须写 confirm，执行前会弹框确认。
            tools(array[object]): 脚本可调用的 HaulBot 工具，[{"name": "feishu_read_messages", "write": false}]；会对外写入的工具 write 设为 true。
            schedule(object): 定时更新，{"script": "collect.py", "cron": "0 18 * * *", "args": {}}；不需要就不传。
            app_id(string): 更新已有应用时填写其 ID。
            workflows(object): 按按钮 id 索引的流程，如 {"run":{"steps":[{"alias":"A","app_id":"已保存应用ID","action_id":"query","prepare_script":"prepare.py","input_mapping":"args.filters -> input.filters","output_schema":{"type":"array","items":{"type":"object","properties":{"id":{"type":"string"}},"required":["id"]}},"join_key":"id","rules":"过滤无效项","receipt_field":"","ai":null}]}}。
        """
        if not is_local_chat_event(event):
            return LOCAL_ONLY
        try:
            if not isinstance(app_id, str) or not isinstance(name, str):
                raise AppError("应用名称和 ID 必须是字符串。")
            key = (
                getattr(event, "unified_msg_origin", "local"),
                app_id,
                name.strip() if not app_id else "",
            )
            lock = self._draft_lock()
            waiting = self._drafts.get(key, {})
            async with lock:
                draft = self._drafts.get(key, waiting)
                draft.pop("draft_id", None)
                if "ready" in draft:
                    draft["ready"].set()
                saved_html = None
                if app_id:
                    saved = await asyncio.to_thread(self.store.get, app_id)
                    saved_html = await asyncio.to_thread(self.store.html, app_id)
                    if draft.get("version") != saved["updated_at"]:
                        draft = {
                            **saved,
                            "version": saved["updated_at"],
                            "html": saved_html,
                            "scripts": await asyncio.to_thread(
                                self._flows()._sources, saved
                            ),
                        }
                scripts = _json_arg(scripts, {})
                workflows = _json_arg(workflows, {})
                samples = _json_arg(samples, draft.get("samples", {}))
                if not all(
                    isinstance(item, dict) for item in (scripts, workflows, samples)
                ):
                    raise AppError("scripts、workflows、samples 必须是对象。")
                if any(
                    not isinstance(samples.get(field, {}), dict)
                    for field in ("args", "tools", "snapshots")
                ):
                    raise AppError("样例参数、工具结果和快照需为对象。")
                retained = draft.get("workflows")
                goals = _goals(goals, draft)
                previous = draft.get("goals", [])
                receipts = [
                    draft.get("observations", draft["receipts"])[i]
                    if i < len(previous) and digest(previous[i]) == digest(goal)
                    else None
                    for i, goal in enumerate(goals)
                ]
                draft = {
                    "version": draft.get("version"),
                    "name": name,
                    "html": html or draft.get("html", ""),
                    "scripts": {**draft.get("scripts", {}), **scripts},
                    "buttons": _json_arg(buttons, draft.get("buttons", [])),
                    "tools": _json_arg(tools, draft.get("tools", [])),
                    "schedule": _json_arg(schedule, draft.get("schedule")),
                    "workflows": workflows or draft.get("workflows", {}),
                    "samples": samples,
                    "goals": goals,
                    "receipts": receipts,
                }
                if not isinstance(draft["html"], str) or not draft["html"].strip():
                    raise AppError("页面 HTML 不能为空。")
                # A corrected filename cannot replace an invalid key by merging.
                invalid = [
                    file for file in draft["scripts"]
                    if not isinstance(file, str) or not SCRIPT_FILE.fullmatch(file)
                ]
                for file in invalid:
                    del draft["scripts"][file]
                # Keep the complete draft even on a script syntax error.
                self._drafts[key] = draft = _snapshot(draft)
                if invalid:
                    raise AppError("脚本文件名只能用字母、数字、下划线或横线，扩展名为 .py。")
                try:
                    manifest = await asyncio.to_thread(self._manifest, draft, app_id)
                except AppError:
                    if retained:
                        draft["workflows"] = retained
                    raise
                trial = await _trial(manifest, draft)
                # Collapse rule steps to the last result of each original button.
                terminal = {item["id"]: item["id"] for item in manifest["buttons"]}
                for button_id, flow in manifest.get("workflows", {}).items():
                    terminal[button_id] = f"{button_id}:{flow['steps'][-1]['alias']}"
                arguments = draft["samples"].get("args", {})
                results = {}
                for step in trial["steps"]:
                    button = step["button"].partition(":")[0]
                    if not step["ok"]:
                        terminal.pop(button, None)
                    elif step["button"] == terminal.get(button):
                        results[button] = {
                            "button": button,
                            "args": arguments.get(button, {}),
                            "ok": step["ok"],
                            "output": step["output"],
                        }
                available = {
                    item["button"] for item in trial["goals"] if item["status"] == "passed"
                } - {
                    item["button"] for item in trial["goals"]
                    if item["required"] and item["status"] != "passed"
                }
                trial["buttons"] = [
                    item for item in results.values()
                    if item["button"] in available
                ]
                data = {
                    "title": name,
                    "html": draft["html"],
                    "legacy_page": saved_html == draft["html"],
                    "manifest": manifest,
                    "script_sources": draft["scripts"],
                    "draft_id": uuid.uuid4().hex,
                    "trial": trial,
                    "page_trial": None,
                }
                pending = {
                    "saved": False,
                    "schedule_created": False,
                    "draft_id": data["draft_id"],
                    "manifest": manifest,
                    "trial": trial,
                    "next": "用 draft_id 调用 workbench_trial_result 查询页面试跑。"
                    "未验证的目标须按原授权补充证据并再次预览，已有调用不得重发。",
                }
                view = event.view_result(
                    name="app",
                    title=name,
                    data=_snapshot(data),
                    text=json.dumps(pending, ensure_ascii=False),
                )
                draft.update(
                    draft_id=data["draft_id"],
                    manifest=manifest,
                    error="" if trial["ok"] else trial["error"] or "脚本试跑失败。",
                    page_trial=None,
                    ready=asyncio.Event(),
                    inflight={},
                    observations=list(draft["receipts"]),
                    checks=trial["goals"],
                    status=trial["status"],
                )
                event._workbench_preview = data["draft_id"]
                return view
        except AppError as exc:
            return (
                f"工作台预览失败：{exc}\n"
                "ok=false; preview_created=false; saved=false; schedule_created=false。\n"
                "修正参数后重新调用 workbench_preview_app。"
                "此次未生成或展开预览、未保存、未设置定时任务，禁止声称已完成。"
            )

    def _draft_lock(self) -> asyncio.Lock:
        if not hasattr(self, "_app_save_lock"):
            self._app_save_lock = asyncio.Lock()
            self._drafts = {}
        return self._app_save_lock

    def _draft_key(self, owner: str, token: str) -> tuple | None:
        return next(
            (
                key
                for key, draft in self._drafts.items()
                if key[0] == owner and token and token == draft.get("draft_id")
            ),
            None,
        )

    @filter.llm_tool(name="workbench_trial_result")
    async def workbench_trial_result(
        self, event: AstrMessageEvent, draft_id: str
    ) -> str:
        """预览后必须查询本版脚本、按钮和页面试跑结果。pending 为 true 时稍后再查，出错修复重试。只有 ok 为 true 才能告知用户可在预览确认保存一次。

        Args:
            draft_id(string): 本次预览返回的草稿编号。
        """
        if not is_local_chat_event(event):
            return LOCAL_ONLY
        owner = getattr(event, "unified_msg_origin", "local")
        async with self._draft_lock():
            key = self._draft_key(owner, draft_id)
            draft = self._drafts.get(key)
        if draft and not draft["error"] and draft["page_trial"] is None:
            try:
                await asyncio.wait_for(draft["ready"].wait(), 2)
            except TimeoutError:
                pass
        async with self._draft_lock():
            if not draft or self._draft_key(owner, draft_id) != key:
                page, error = None, "草稿已过期或已保存，请重新预览。"
                checks, status = [], "unverified"
            else:
                page, error = draft["page_trial"], draft["error"]
                checks, status = draft["checks"], draft["status"]
                if status == "passed":
                    if error:
                        status = "failed"
                    elif not page:
                        status = "unverified"
            return json.dumps(
                {
                    "draft_id": draft_id,
                    "ok": not error and page is not None and page["ok"],
                    "pending": not error and page is None,
                    "goals": checks,
                    "status": status,
                    "page_trial": page,
                    "error": error,
                },
                ensure_ascii=False,
            )

    def _manifest(self, draft: dict, app_id: str) -> dict:
        manifest = normalize_manifest(
            name=draft["name"],
            scripts=draft["scripts"],
            buttons=draft["buttons"],
            tools=draft["tools"],
            schedule=draft["schedule"],
        )
        if draft["workflows"]:
            manifest["workflows"] = self._flows().normalize(
                manifest, draft["scripts"], draft["workflows"], app_id
            )
            manifest["workflow_sources_hash"] = digest(draft["scripts"])
            if manifest["schedule"] and manifest["schedule"]["script"] in {
                step["prepare_script"]
                for flow in manifest["workflows"].values()
                for step in flow["steps"]
            }:
                raise AppError("流程规则脚本不能作为定时任务运行。")
        return manifest

    @filter.ui_action()
    async def draft_action(self, event: AstrMessageEvent):
        """Use the authenticated view snapshot, never client-supplied app content."""
        interaction = event.get_ui_interaction()
        if interaction is None:
            return
        data = dict(interaction.view.data)
        payload = interaction.data
        save = interaction.action_id == "save"
        page = interaction.action_id == "page_trial"
        owner = getattr(event, "unified_msg_origin", "local")
        token = data.get("draft_id")
        if interaction.action_id == "sync":
            if is_local_chat_event(event) and token and payload == {"draft_id": token}:
                yield event.view_result(data=data)
            return
        draft = None
        try:
            if not is_local_chat_event(event):
                raise AppError(LOCAL_ONLY)
            if not isinstance(payload, dict):
                raise AppError("操作参数需为对象。")
            async with self._draft_lock():
                key = self._draft_key(owner, token)
                if key is None:
                    raise AppError("草稿已过期或已保存，请重新预览。")
                draft = self._drafts[key]
                if page:
                    if (
                        payload.get("draft_id") != token
                        or set(payload) != {"draft_id", "ok", "error"}
                        or not isinstance(payload["ok"], bool)
                        or not isinstance(payload["error"], str)
                        or (payload["ok"] and payload["error"])
                    ):
                        raise AppError("页面试跑回执与本版草稿不匹配。")
                    if not payload["ok"]:
                        error = payload["error"].strip()[:1500] or "页面试跑失败。"
                        draft["error"] = draft["error"] or error
                    data["page_trial"] = draft["page_trial"] = {
                        "ok": not draft["error"],
                        "error": draft["error"],
                    }
                    draft["ready"].set()
                elif save:
                    if (
                        set(payload) != {"confirmed"}
                        or payload["confirmed"] is not True
                    ):
                        raise AppError("请在预览中确认保存。")
                    if draft["error"]:
                        raise AppError("请修复试跑错误后重新预览。")
                    if not draft["page_trial"] or not draft["page_trial"]["ok"]:
                        raise AppError("页面试跑尚未通过，暂不能保存。")
                    app_id = key[1]
                    if app_id:
                        saved = await asyncio.to_thread(self.store.get, app_id)
                        if draft["version"] != saved["updated_at"]:
                            raise AppError("原应用已变化，请重新预览。")
                    manifest = await asyncio.to_thread(self._manifest, draft, app_id)
                    if manifest != draft["manifest"]:
                        raise AppError("引用动作已变化，请重新预览。")
                    del self._drafts[key]
                    record = await asyncio.to_thread(
                        self.store.save,
                        {**manifest, "origin": "chatui"},
                        draft["html"],
                        draft["scripts"],
                        app_id=app_id or None,
                    )
                    data["saved"] = {"id": record["id"], "name": record["name"]}
                    data.pop("save_error", None)
                    await self._apply_schedule(record)
                else:
                    button = payload.get("button")
                    args = payload.get("args", {})
                    if (
                        interaction.action_id != "simulate"
                        or set(payload) - {"button", "args"}
                        or not isinstance(args, dict)
                        or not any(
                            item["id"] == button
                            for item in draft["manifest"]["buttons"]
                        )
                    ):
                        raise AppError("请选择清单内的按钮并提供对象参数。")
                    history = data.get("last_action", data["trial"])["data"]
                    result = await _trial(
                        draft["manifest"], draft, button, args, history
                    )
                    if not result["ok"]:
                        draft["error"] = result["error"] or "按钮模拟失败。"
                        draft["ready"].set()
                    data["last_action"] = {
                        "button": button,
                        "ok": result["ok"],
                        "output": result["steps"][-1]["output"]
                        if result["steps"]
                        else None,
                        "error": result["error"],
                        "data": result["data"],
                    }
                    _snapshot(data)
        except AppError as exc:
            if save:
                data["save_error"] = str(exc)
            elif page:
                data["page_trial"] = {"ok": False, "error": str(exc)}
            else:
                if draft:
                    draft["error"] = str(exc)
                    draft["ready"].set()
                data["last_action"] = {
                    "button": payload.get("button")
                    if isinstance(payload, dict)
                    else "",
                    "ok": False,
                    "output": None,
                    "error": str(exc),
                    "data": interaction.view.data.get(
                        "last_action", data.get("trial", {})
                    ).get("data", []),
                }
        yield event.view_result(data=data)

    @filter.llm_tool(name="workbench_run_app_script")
    async def workbench_run_app_script(
        self, event: AstrMessageEvent, app_id: str, script: str, args=None
    ) -> str:
        """运行已保存应用清单里登记的一个脚本，仅用于用户要求的正式更新。测试和修复必须用 workbench_preview_app，禁止用此工具试跑；脚本输出会追加到应用数据区。这里运行的脚本不能调用写类工具（如发飞书消息），写操作只能由用户在页面上点写操作按钮并确认后执行。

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
