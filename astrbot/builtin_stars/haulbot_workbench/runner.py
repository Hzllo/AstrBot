"""Run app scripts and give them a loopback entry to HaulBot tools.

Each run gets its own token, bound to one app and revoked when the run ends or
the app is deleted. Scripts call tools only through this entry, so they hold no
account secrets; the manifest lists the tools available for each run.
"""

import asyncio
import hmac
import inspect
import json
import os
import re
import secrets
import subprocess
import sys
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from aiohttp import web
from mcp.types import CallToolResult, TextContent

from astrbot import logger
from astrbot.core.attention import ActionScope, Attention, fingerprint
from astrbot.core.operation_approval import (
    guarded_operation,
    operation_label,
    plugin_level,
    tool_preview,
)
from astrbot.core.platform.astr_message_event import CHATUI_ORIGIN_EXTRA, _FeishuTurn
from astrbot.core.resource_settings import tool_ref
from astrbot.core.utils.error_redaction import redact_sensitive_text

from .store import SCRIPT_FILE, AppError, AppStore, Draft

TOOL_CALL_TIMEOUT = 600

# Tools with external side effects; a manifest must mark them as write tools.
KNOWN_WRITE_TOOLS = {"feishu_send_message"}
# Tools of this plugin are for the chat model, never for app scripts.
BLOCKED_TOOLS_PREFIX = "workbench_"

HELPER = '''"""HaulBot app helper: call registered HaulBot tools and this app's data."""

import json
import os
import urllib.error
import urllib.request


def _post(path, body):
    request = urllib.request.Request(
        os.environ["HAULBOT_APP_ENDPOINT"] + path,
        data=json.dumps(body).encode(),
        headers={
            "Authorization": "Bearer " + os.environ["HAULBOT_APP_TOKEN"],
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request) as response:
            result = json.loads(response.read().decode())
    except urllib.error.HTTPError as error:
        result = json.loads(error.read().decode() or "{}")
    if not result.get("ok"):
        raise RuntimeError(result.get("error") or "HaulBot call failed")
    return result.get("result")


def call_tool(name, **args):
    """Call a HaulBot tool listed in this app's manifest; returns its actual result."""
    return _post("/tool", {"name": name, "args": args})


def read_data(limit=None, before=None, after=None):
    """Return this app's data, optionally selecting a history window."""
    return _post("/data/read", {"limit": limit, "before": before, "after": after})


def append_data(value, date=None):
    """Append one dated record (today by default); history is kept."""
    return _post("/data/append", {"value": value, "date": date})


def read_args():
    """Return the JSON arguments of this run."""
    raw = os.environ.get("HAULBOT_APP_ARGS") or "{}"
    return json.loads(raw)


def call_json(name, **args):
    """Decode JSON text when present, preserving other tool results."""
    value = _post("/tool", {"name": name, "args": args, "structured": True})
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value
'''


ENV_KEYS = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR")
WINDOWS_ENV_KEYS = (
    "SYSTEMROOT",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "PATHEXT",
    "COMSPEC",
)


def diagnostic_text(message: str, limit: int = 1000) -> str:
    """Keep credentials and unbounded payloads out of the shell and model context."""
    message = re.sub(
        r"""(?<![\w:/])(?:[a-zA-Z]:[\\/]|\\\\|/)(?=[^\s/'"])[^'"\r\n]+""",
        "[已隐藏]",
        message,
    )
    message = re.sub(
        r"""(?is)(?:\bbearer\s+|(?:cookie|authorization|token|password|secret|api[_-]?key|credential|session[_-]?id|密码|密钥)["']?\s*[:=]).*""",
        "[已隐藏]",
        message,
    )
    return redact_sensitive_text(message)[:limit]


def _script_error(stderr: bytes, exit_code: int) -> str:
    """Extract the last user script location without echoing code or absolute paths."""
    text = stderr.decode("utf-8", "replace").strip()
    frames = list(
        re.finditer(r'File "[^"\n]*[/\\]scripts[/\\]([\w-]+\.py)", line (\d+)', text)
    )
    location = ""
    if frames:
        last = frames[-1]
        location = f"{last[1]} 第 {last[2]} 行："
        text = text[last.end() :].partition("\n")[2]
    detail = next(
        (line for line in text.splitlines() if line and not line[0].isspace()), ""
    )
    return location + (diagnostic_text(detail) or f"脚本退出码 {exit_code}")


def script_environment() -> dict[str, str]:
    """Pass scripts only what a runtime needs, never HaulBot's own settings."""
    keys = ENV_KEYS + (WINDOWS_ENV_KEYS if os.name == "nt" else ())
    return {key: os.environ[key] for key in keys if key in os.environ}


class AppToolEvent:
    """Bind a host-only login handle to this invocation, never to the subprocess."""

    def __init__(self, app_id: str, run_id: str, turn: _FeishuTurn | None) -> None:
        self.unified_msg_origin = f"haulbot_workbench:FriendMessage:{app_id}"
        self.message_obj = SimpleNamespace(message_id=run_id)
        self.role = (
            "admin" if isinstance(turn, _FeishuTurn) and turn.current() else "member"
        )
        self._extras = {
            CHATUI_ORIGIN_EXTRA: True,
            "feishu_turn": turn,
            "report_tool_error": self.report_error,
        }

    @staticmethod
    def report_error(message: str) -> None:
        raise AppError(message)

    def get_extra(self, key: str, default=None):
        return self._extras.get(key, default)

    def set_extra(self, key: str, value) -> None:
        self._extras[key] = value

    def get_platform_name(self) -> str:
        return "haulbot_workbench"

    def get_platform_id(self) -> str:
        return "haulbot_workbench"


async def call_tool(
    tool_manager,
    manifest: dict,
    name: str,
    args: dict,
    run_id: str,
    *,
    allow_write: bool = False,
    turn: _FeishuTurn | None = None,
    structured: bool = False,
    scope: ActionScope | None = None,
    attention: Attention | None = None,
):
    """Run one HaulBot tool for an app script, if its manifest and run allow it.

    Args:
        allow_write: Whether this run may call write tools: a confirmed write
            button or a schedule the user confirmed when saving.

    Raises:
        AppError: The tool is not in the manifest, is a write tool not marked
            as such or called by a run without write permission, or does not
            exist.
    """
    allowed = {tool["name"]: tool for tool in manifest.get("tools", [])}
    if name not in allowed or name.startswith(BLOCKED_TOOLS_PREFIX):
        raise AppError(f"工具 {name} 不在应用清单中，不能调用。")
    if name in KNOWN_WRITE_TOOLS and not allowed[name]["write"]:
        raise AppError(f"工具 {name} 会对外写入，需在保存时登记为写操作并经确认。")
    if allowed[name]["write"] and not allow_write:
        raise AppError(f"工具 {name} 会对外写入，需要从写操作按钮确认后执行。")
    tool = tool_manager.get_func(name)
    if tool is None or not getattr(tool, "active", True):
        raise AppError(f"工具 {name} 当前不可用。")
    if not isinstance(args, dict):
        raise AppError("工具参数需是对象。")
    event = AppToolEvent(manifest["id"], run_id, turn)
    if scope is None and getattr(turn, "owner", None):
        scope = ActionScope(turn.owner, event.unified_msg_origin, "", turn)
    if scope:
        if not attention:
            raise AppError("无法核实操作权限。")
        event.set_extra("action_scope", scope)
        context = SimpleNamespace(context=SimpleNamespace(event=event))

        async def check_permission() -> None:
            if (
                await tool_manager._check_tool_permission(
                    name, context, tool_ref(tool).key
                )
                is not None
            ):
                raise AppError(f"当前身份不能使用工具 {name}。")

        await check_permission()
        summary, target = tool_preview(tool, args, scope.umo)
        async with guarded_operation(
            attention,
            scope,
            name=name,
            label=operation_label(tool),
            preview=summary,
            target=target,
            key=fingerprint(run_id, name, args),
            safe=plugin_level(tool),
        ):
            await check_permission()
            scope.check()
            if tool_manager.get_func(name) is not tool or not getattr(
                tool, "active", True
            ):
                raise AppError("工具已变更。")
            return await _invoke_tool_with_timeout(tool, event, args, structured)
    return await _invoke_tool_with_timeout(tool, event, args, structured)


async def _invoke_tool_with_timeout(tool, event, args, structured):
    task = asyncio.create_task(_invoke_tool(tool, event, args, structured))
    try:
        return await asyncio.wait_for(asyncio.shield(task), TOOL_CALL_TIMEOUT)
    except TimeoutError as exc:
        if task.done():
            raise
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise AppError("工具调用超过 10 分钟仍未返回，已停止等待。") from exc


def _tool_output(result: object, structured: bool) -> object:
    if not isinstance(result, CallToolResult):
        return result
    texts = [part.text for part in result.content if isinstance(part, TextContent)]
    content = "\n".join(texts)
    if result.isError:
        raise AppError(content or "工具返回执行错误。")
    if result.structuredContent is not None and (structured or not texts):
        return result.structuredContent
    return content


async def _invoke_tool(
    tool, event: AppToolEvent, args: dict, structured: bool
) -> object:
    if getattr(tool, "mcp_client", None) is not None:
        result = await tool.call(SimpleNamespace(tool_call_timeout=None), **args)
        return _tool_output(result, structured)
    if not tool.handler:
        raise AppError(f"工具 {tool.name} 不能在脚本中调用。")
    result = tool.handler(event, **args)
    if inspect.isasyncgen(result):
        values = [
            _tool_output(value, structured)
            async for value in result
            if value is not None
        ]
        return values[0] if len(values) == 1 else values or None
    if inspect.isawaitable(result):
        result = await result
    return _tool_output(result, structured)


class AppRunner:
    """Owns the loopback tool entry and runs registered app scripts."""

    def __init__(
        self, store: AppStore, tool_manager, attention: Attention | None = None
    ) -> None:
        self.attention = attention
        self._scopes: dict[str, ActionScope] = {}
        self.store = store
        self.tool_manager = tool_manager
        self.tokens: dict[str, tuple[str, str]] = {}
        self._calls: dict[str, tuple[Draft | None, _FeishuTurn | None]] = {}
        self._pending_records: dict[str, list[dict]] = {}
        self._record_callbacks: dict[str, Callable[[dict], Awaitable[None]]] = {}
        self._run_errors: dict[str, str] = {}
        self._write_runs: set[str] = set()
        self._prepare_runs: set[str] = set()
        self._site: web.TCPSite | None = None
        self._runner: web.AppRunner | None = None
        self._lock = asyncio.Lock()
        self.endpoint = ""

    async def _ensure_server(self) -> None:
        async with self._lock:
            if self._site is not None:
                return
            app = web.Application(client_max_size=0)
            app.router.add_post("/tool", self._handle_tool)
            app.router.add_post("/data/read", self._handle_read)
            app.router.add_post("/data/append", self._handle_append)
            runner = web.AppRunner(app, access_log=None)
            await runner.setup()
            # Loopback only: the entry is never reachable from another machine.
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]
            self._runner, self._site = runner, site
            self.endpoint = f"http://127.0.0.1:{port}"

    def resolve_token(self, header: str) -> tuple[str, str]:
        """Return ``(app_id, run_id)`` for a live token, or raise AppError."""
        token = header.removeprefix("Bearer ").strip()
        for known, owner in self.tokens.items():
            if hmac.compare_digest(known, token):
                return owner
        raise AppError("令牌无效或已失效。")

    async def _respond(
        self, request: web.Request, action: Callable[[str, str, dict], Awaitable]
    ):
        try:
            app_id, run_id = self.resolve_token(
                request.headers.get("Authorization", "")
            )
            body = await request.json()
            if not isinstance(body, dict):
                raise AppError("请求体需是 JSON 对象。")
            return web.json_response(
                {"ok": True, "result": await action(app_id, run_id, body)},
                dumps=lambda value: json.dumps(value, ensure_ascii=False, default=str),
            )
        except AppError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=403)
        except Exception as exc:
            logger.warning("Workbench app tool call failed: %s", type(exc).__name__)
            return web.json_response(
                {"ok": False, "error": f"调用失败：{type(exc).__name__}"}, status=500
            )

    async def _handle_tool(self, request: web.Request):
        async def action(app_id, run_id, body):
            if run_id in self._prepare_runs:
                raise AppError("流程规则脚本不能调用工具，只能处理本次输入。")
            draft, turn = self._calls.get(run_id, (None, None))
            scope = self._scopes.get(run_id)
            name = str(body.get("name") or "")
            try:
                return await call_tool(
                    self.tool_manager,
                    draft.manifest
                    if draft
                    else await asyncio.to_thread(self.store.get, app_id),
                    name,
                    body.get("args", {}),
                    run_id,
                    allow_write=run_id in self._write_runs,
                    turn=turn,
                    structured=body.get("structured") is True,
                    scope=scope,
                    attention=self.attention,
                )
            except Exception as exc:
                reason = str(exc) if isinstance(exc, AppError) else type(exc).__name__
                message = f"调用工具 {name} 失败：{reason}"
                if run_id in self._pending_records:
                    self._run_errors.setdefault(run_id, message)
                raise AppError(message) from exc

        return await self._respond(request, action)

    async def _handle_read(self, request: web.Request):
        async def action(app_id, run_id, body):
            if run_id in self._prepare_runs:
                raise AppError("流程规则脚本不能读取历史，只能处理本次输入。")
            draft, _ = self._calls.get(run_id, (None, None))
            limit = body.get("limit")
            if limit is not None:
                try:
                    limit = int(limit)
                except (TypeError, ValueError) as exc:
                    raise AppError("limit 需是整数。") from exc
            history = await asyncio.to_thread(
                self.store.history,
                app_id,
                draft,
                limit=limit,
                before=body.get("before"),
                after=body.get("after"),
            )
            pending = AppStore._select_records(
                self._pending_records.get(run_id, []),
                before=body.get("before"),
                after=body.get("after"),
            )
            history += pending
            if limit is not None:
                return history[-limit:] if limit > 0 else []
            return history

        return await self._respond(
            request,
            action,
        )

    async def _handle_append(self, request: web.Request):
        async def action(app_id, run_id, body):
            if run_id in self._prepare_runs:
                raise AppError("流程规则脚本不能追加历史。")
            if run_id in self._pending_records:
                record = self.store.data_record(body.get("value"), body.get("date"))
                self._pending_records[run_id].append(record)
                if callback := self._record_callbacks.get(run_id):
                    await callback(record)
                return record
            return await asyncio.to_thread(
                self.store.append_data, app_id, body.get("value"), body.get("date")
            )

        return await self._respond(request, action)

    def revoke_app(self, app_id: str) -> None:
        """Invalidate every token of a deleted app."""
        for token, (owner, _run) in list(self.tokens.items()):
            if owner == app_id:
                self.tokens.pop(token, None)
                if bound := self._scopes.get(_run):
                    bound.run_ended.set()

    async def run_script(
        self,
        app_id: str,
        script: str,
        args: dict | None = None,
        *,
        allow_write: bool = False,
        strict_json: bool = False,
        prepare: bool = False,
        sources: dict[str, str] | None = None,
        draft: Draft | None = None,
        turn: _FeishuTurn | None = None,
        scope: ActionScope | None = None,
        on_record: Callable[[dict], Awaitable[None]] | None = None,
    ) -> dict:
        """Run one registered script of an app; its JSON output is appended as data.

        This is the single place a button or schedule runs an app action; change
        the execution strategy here.

        Args:
            allow_write: Whether the run may call write tools; only a confirmed
                write button or a confirmed schedule passes True.
            strict_json: Require a final line of valid, finite JSON from this run.
            prepare: Deny host tools/history and avoid recording rule output.
            sources: Verified sources of all registered scripts, pinned for a flow.

        Returns:
            ``{"ok", "output", "error"}`` with the parsed output when valid JSON.
        """
        if draft:
            sources = draft.sources
            if script not in sources:
                raise AppError(f"脚本 {script} 不在应用清单中。")
        else:
            path = await asyncio.to_thread(self.store.script_path, app_id, script)
            app_dir = path.parent.parent
        await self._ensure_server()
        temporary = (
            await asyncio.to_thread(TemporaryDirectory, prefix="haulbot-workbench-")
            if sources is not None
            else None
        )
        module_dir = Path(temporary.name) if temporary else app_dir
        if sources is not None:
            sources = dict(sources)
            path = module_dir / "scripts" / script
        command = [sys.executable, str(path)]
        token, run_id = secrets.token_urlsafe(32), secrets.token_hex(8)
        self.tokens[token] = (app_id, run_id)
        self._calls[run_id] = (draft, turn)
        if on_record:
            self._record_callbacks[run_id] = on_record
        if scope:
            self._scopes[run_id] = replace(scope, run_ended=asyncio.Event())
        if allow_write:
            self._write_runs.add(run_id)
        if prepare:
            self._prepare_runs.add(run_id)
        env = {
            **script_environment(),
            "HAULBOT_APP_ENDPOINT": self.endpoint,
            "HAULBOT_APP_TOKEN": token,
            "HAULBOT_APP_ID": app_id,
            "HAULBOT_APP_ARGS": json.dumps(args or {}, ensure_ascii=False),
            "PYTHONPATH": str(module_dir),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
            "PYTHONNOUSERSITE": "1",
        }
        try:
            self._pending_records[run_id] = []

            def prepare_files():
                if sources is not None:
                    if script not in sources or any(
                        not SCRIPT_FILE.fullmatch(name) for name in sources
                    ):
                        raise AppError("校验的脚本快照不完整，需重新确认。")
                    scripts_dir = module_dir / "scripts"
                    scripts_dir.mkdir()
                    for name, source in sources.items():
                        (scripts_dir / name).write_text(source, encoding="utf-8")
                (module_dir / "haulbot_app.py").write_text(HELPER, encoding="utf-8")

            # Imports resolve beside the entry script in the same verified snapshot.
            await asyncio.to_thread(prepare_files)
            if scope:
                self._scopes[run_id].check()
            process = await asyncio.create_subprocess_exec(
                *command,
                cwd=str(module_dir if draft else app_dir),
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                # No console window per run on Windows; 0 elsewhere.
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                stdout, stderr, _ = await asyncio.gather(
                    process.stdout.read(),
                    process.stderr.read(),
                    process.wait(),
                )
            except asyncio.CancelledError:
                if process.returncode is None:
                    process.kill()
                await process.wait()
                raise
        finally:
            self.tokens.pop(token, None)
            self._calls.pop(run_id, None)
            self._record_callbacks.pop(run_id, None)
            if bound := self._scopes.pop(run_id, None):
                bound.run_ended.set()
            self._write_runs.discard(run_id)
            self._prepare_runs.discard(run_id)
            records = self._pending_records.pop(run_id)
            run_error = self._run_errors.pop(run_id, None)
            if temporary is not None:
                await asyncio.to_thread(temporary.cleanup)
        if run_error:
            return {"ok": False, "output": None, "error": diagnostic_text(run_error)}
        text = stdout.decode("utf-8", "replace").strip()
        if process.returncode != 0:
            return {
                "ok": False,
                "output": None,
                "error": _script_error(stderr, process.returncode),
            }
        output = None
        last_line = text.splitlines()[-1] if text else ""
        try:
            output = json.loads(last_line) if last_line or strict_json else None
            json.dumps(output, allow_nan=False)
        except (ValueError, RecursionError):
            if strict_json:
                reason = "脚本最后一行需输出合法 JSON，请用 print(json.dumps(result, allow_nan=False))。"
                if allow_write:
                    reason = "写入回执未知，请核对后再操作。" + reason
                return {
                    "ok": False,
                    "output": None,
                    "error": reason,
                    "write_uncertain": allow_write,
                }
            output = last_line
        # A script that appended its own records is not recorded twice.
        if not records and output is not None and not prepare:
            records.append(self.store.data_record(output))
        if records:
            if not last_line and not strict_json:
                output = records[-1]["value"]
            if draft and (draft.scope, app_id) in self.store.drafts:
                draft.records.extend(records)
            else:
                await asyncio.to_thread(self.store.append_records, app_id, records)
        return {
            "ok": True,
            "output": output,
            "error": "",
            "has_new_data": bool(records),
        }

    async def close(self) -> None:
        self.tokens.clear()
        if self._runner is not None:
            await self._runner.cleanup()
        self._runner = self._site = None
