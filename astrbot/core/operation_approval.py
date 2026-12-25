"""Classify the registered implementation and the final arguments, never model risk labels."""

from __future__ import annotations

import asyncio
import copy
import json
import re
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from mcp.types import CallToolResult, TextContent

from astrbot.core.attention import ActionDenied, ActionScope, Attention, fingerprint

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from astrbot.core.agent.run_context import ContextWrapper
    from astrbot.core.agent.tool import FunctionTool
    from astrbot.core.db.po import InboxItem

_PRIVATE = re.compile(
    r"password|secret|authorization|cookie|api[_-]?key|token|credential|密码|密钥", re.I
)
_VALUE = re.compile(
    r"(?i)(bearer\s+|(?:password|secret|token|api[_-]?key|cookie)\s*[=:]\s*)\S+"
)


def preview(value: object) -> str:
    """Only a bounded, transient preview is sent to the owner's browser."""

    def public(data: object) -> object:
        if isinstance(data, dict):
            return {
                k: "•••" if _PRIVATE.search(k) else public(v) for k, v in data.items()
            }
        if isinstance(data, list):
            return [public(v) for v in data[:20]]
        if isinstance(data, str):
            return _VALUE.sub(r"\1•••", data[:2000])
        return data

    text = json.dumps(public(value), ensure_ascii=False, indent=2)
    return text if len(text) <= 3000 else text[:3000] + "…"


def _registered_module(tool: FunctionTool) -> str | None:
    module = getattr(tool, "handler_module_path", None)
    handler = getattr(getattr(tool, "_wrapped", tool), "handler", None)
    if isinstance(handler, partial):
        handler = handler.func
    return module if module and getattr(handler, "__module__", None) == module else None


def plugin_level(tool: FunctionTool) -> str:
    module = _registered_module(tool)
    if module == "astrbot.builtin_stars.haulbot_attention.main" and tool.name in {
        "add_today_reminder",
        "report_bot_item",
    }:
        return "ask"
    if module == "astrbot.builtin_stars.haulbot_feishu_employee.main" and tool.name in {
        "feishu_search_targets",
        "feishu_read_messages",
    }:
        return "auto"
    if (
        module == "astrbot.builtin_stars.haulbot_workbench.main"
        and tool.name == "workbench_list_apps"
    ):
        return "ask"
    return "full"


def _employee_send(tool: FunctionTool) -> bool:
    return (
        getattr(tool, "name", None) == "feishu_send_message"
        and _registered_module(tool)
        == "astrbot.builtin_stars.haulbot_feishu_employee.main"
    )


def operation_label(tool: FunctionTool) -> str | None:
    """Use a tool's declared display title, never its prompt or the model's risk assessment."""
    spec = getattr(getattr(tool, "_wrapped", tool), "mcp_tool", None)
    title = getattr(spec, "title", None) or getattr(
        getattr(spec, "annotations", None), "title", None
    )
    if not isinstance(title, str) or not 0 < len(title.strip()) <= 100:
        return None
    if (
        any(char in title for char in "\r\n{}")
        or _PRIVATE.search(title)
        or _VALUE.search(title)
        or title.strip() in {getattr(tool, "name", ""), getattr(spec, "name", "")}
    ):
        return None
    return title.strip()


def tool_preview(
    tool: FunctionTool, arguments: dict, umo: str
) -> tuple[str, str | None]:
    """Show the actual recipient separately from outgoing text."""
    from astrbot.core.astr_agent_runtime.tools.message_tools import (
        SendMessageToUserTool,
    )

    if _employee_send(tool):
        recipients = [
            str(arguments[k]) for k in ("chat_id", "user_id") if arguments.get(k)
        ]
        if not recipients and umo.count("/") >= 3:
            recipients.append(umo)
        if len(recipients) != 1 or not isinstance(arguments.get("text"), str):
            raise ActionDenied("A message requires exactly one recipient and text.")
        mention = "@所有人 " if arguments.get("mention_all") is True else ""
        return mention + _VALUE.sub(r"\1•••", arguments["text"]), recipients[0]
    if type(tool) is SendMessageToUserTool:
        target = str(arguments.get("session") or umo)
        messages = arguments.get("messages")
        if not isinstance(messages, list) or not messages:
            raise ActionDenied("A message requires content.")
        lines = []
        for part in messages:
            kind = str(part.get("type", "")).lower() if isinstance(part, dict) else ""
            if kind in ("plain", "file") and part.get("text"):
                lines.append(str(part["text"]))
            if kind == "mention_user":
                lines.append("@" + str(part.get("mention_user_id", "")))
            elif kind in ("image", "record", "video", "file"):
                lines.append("📎 " + str(part.get("path") or part.get("url") or ""))
            elif kind != "plain":
                raise ActionDenied("Unsupported message component.")
        return _VALUE.sub(r"\1•••", "\n".join(lines)), target
    return preview(arguments), None


def unconfirmed_delivery(message: str) -> CallToolResult:
    return CallToolResult(
        isError=True,
        structuredContent={"delivery": "unknown"},
        content=[TextContent(type="text", text=message)],
    )


def approval_result(tool: FunctionTool, texts: list[str]) -> str:
    """An unconfirmed delivery differs from an explicit tool rejection."""
    if any(text.lstrip().lower().startswith(("error:", "error ")) for text in texts):
        return "failed"
    if _employee_send(tool):
        if len(texts) != 1:
            return "unknown"
        try:
            receipt = json.loads(texts[0])
        except ValueError:
            return "unknown"
        if (
            not isinstance(receipt, dict)
            or not isinstance(receipt.get("message_id"), str)
            or not receipt["message_id"].strip()
        ):
            return "unknown"
    return "done"


def interrupted_outcome(error: BaseException) -> str:
    """After dispatch, losing the result must never imply that a retry is safe."""
    if isinstance(
        error, (TimeoutError, ConnectionError, asyncio.CancelledError, GeneratorExit)
    ):
        return "unknown"
    return "failed"


def _workspace_level(root: Path, path: str, write: bool) -> str:
    target = (root / Path(path.strip()).expanduser()).resolve()
    if not target.is_relative_to(root.resolve()):
        return "full"
    if not write:
        return "ask"
    # Only new, non-executable drafts may be created without a prompt.
    if target.suffix.lower() in {".md", ".txt", ".csv"} and not target.exists():
        return "auto"
    return "full"


async def tool_level(context: ContextWrapper, tool: FunctionTool, args: dict) -> str:
    from astrbot.core.agent.runtime import get_agent_permissions
    from astrbot.core.astr_agent_runtime.tools import web_search_tools
    from astrbot.core.astr_agent_runtime.tools.computer_tools import (
        fs,
        python,
        shell,
        util,
    )
    from astrbot.core.astr_agent_runtime.tools.cron_tools import FutureTaskTool
    from astrbot.core.astr_agent_runtime.tools.message_tools import (
        GetGroupMessageHistoryTool,
        SendMessageToUserTool,
    )
    from astrbot.core.provider.func_tool_manager import _PermissionGuardedTool

    if isinstance(tool, _PermissionGuardedTool):
        if (
            not tool._wrapped.active
            or not any(candidate is tool._wrapped for candidate in tool._mgr.func_list)
            or await tool._mgr._check_tool_permission(
                tool.name, context, tool.resource_ref.key
            )
            is not None
        ):
            raise ActionDenied("Tool is unavailable or not permitted.")
    if isinstance(
        tool, (shell.ExecuteShellTool, shell.ShellSessionTool, python.LocalPythonTool)
    ):
        _, error = util.check_local_execution_permission(context, tool.name)
        if error and not (
            isinstance(tool, shell.ShellSessionTool)
            and args.get("action") == "terminate"
        ):
            raise ActionDenied("Code execution is not permitted.")
    if type(tool) in (python.PythonTool, fs.FileUploadTool, fs.FileDownloadTool):
        if util.check_admin_permission(context, tool.name):
            raise ActionDenied("This computer tool is not permitted.")
    if type(tool) in (fs.FileReadTool, fs.FileWriteTool, fs.FileEditTool, fs.GrepTool):
        if fs.check_local_file_permission(context):
            raise ActionDenied("File access is not permitted.")
        path = args.get("path")
        if (
            not isinstance(path, str)
            or not path.strip()
            or not fs.is_local_runtime(context)
        ):
            return "full"
        root = await fs.workspace_root_for_context(context)
        write = type(tool) in (fs.FileWriteTool, fs.FileEditTool)
        if fs._is_restricted_env(context):
            umo = context.context.event.unified_msg_origin
            roots = (
                fs._write_allowed_roots(
                    umo,
                    root,
                    include_installed_skills=get_agent_permissions(context).is_admin,
                )
                if write
                else fs._read_allowed_roots(umo, root)
            )
            if not await asyncio.to_thread(
                fs._is_path_within_allowed_roots,
                path,
                umo=umo,
                allowed_roots=roots,
                current_workspace_root=root,
            ):
                raise ActionDenied("The target is outside the permitted roots.")
        if type(tool) is fs.FileEditTool:
            return "full"
        level = await asyncio.to_thread(_workspace_level, root, path, write)
        if level != "full":
            tool.workspace_limit = root
        return level
    if (
        type(tool) is FutureTaskTool
        and str(args.get("action")).strip().lower() == "list"
    ):
        return "ask"
    if (
        type(tool) is GetGroupMessageHistoryTool
        or type(tool).__module__ == web_search_tools.__name__
    ):
        return "auto"
    if type(tool) is SendMessageToUserTool:
        target = context.context.event.unified_msg_origin
        if (args.get("session") or target) != target and not get_agent_permissions(
            context
        ).is_admin:
            raise ActionDenied(
                "Sending to another session requires administrator access."
            )
    return plugin_level(tool)


async def authorize_tool(
    attention: Attention,
    scope: ActionScope,
    context: ContextWrapper,
    tool: FunctionTool,
    call_id: str,
    arguments: dict,
) -> tuple[FunctionTool, InboxItem | None, str]:
    event = context.context.event
    if event.unified_msg_origin != scope.umo:
        raise ActionDenied("Conversation changed.")
    if not await attention.restricted(scope):
        return tool, None, "full"
    from astrbot.core.astr_agent_runtime.tools.computer_tools import fs

    if type(tool) in (fs.FileWriteTool, fs.FileReadTool, fs.GrepTool):
        tool = copy.copy(tool)
    level = await tool_level(context, tool, arguments)
    summary, target = tool_preview(tool, arguments, scope.umo)
    turn_id = event.get_extra("turn_id") or event.message_obj.message_id
    approved = await attention.authorize(
        scope,
        name=tool.name,
        preview=summary,
        target=target,
        key=fingerprint(scope.umo, turn_id, call_id, tool.name, arguments),
        safe=level,
        in_tool=True,
        label=operation_label(tool),
    )
    return tool, approved, level


@asynccontextmanager
async def guarded_operation(
    attention: Attention,
    scope: ActionScope | None,
    *,
    name: str,
    preview: str,
    key: str,
    target: str | None = None,
    label: str | None = None,
    safe: str = "full",
) -> AsyncIterator[None]:
    """Check one host operation and record its actual invocation outcome."""
    if not scope:
        yield
        return
    item = await attention.authorize(
        scope,
        name=name,
        preview=preview,
        target=target,
        key=key,
        label=label,
        safe=safe,
    )
    started = False
    try:
        await attention.check_dispatch(scope, item, safe)
        started = True
        yield
    except BaseException as exc:
        await attention.finish(item, interrupted_outcome(exc) if started else "expired")
        raise
    else:
        await attention.finish(item, "done")


def outbound(
    attention: Attention,
    scope: ActionScope | None,
    target: str,
    message: str,
    source: str,
):
    """Hold the actual external send, including the first byte of a streamed reply."""
    return guarded_operation(
        attention,
        scope,
        name="send_message",
        preview=_VALUE.sub(r"\1•••", message),
        target=target,
        key=fingerprint(source, target, message),
    )
