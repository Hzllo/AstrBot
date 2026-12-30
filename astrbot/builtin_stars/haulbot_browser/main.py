"""Browser tools and workbench for the current local ChatUI conversation."""

import asyncio
import json
import os
import shutil
from collections.abc import AsyncIterator
from hashlib import sha256
from pathlib import Path
from typing import Any

from mcp.types import CallToolResult, ImageContent

from astrbot.api import star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.interactive_ui import ViewResult
from astrbot.api.util import get_astrbot_plugin_data_path
from astrbot.api.web import error_response, json_response, request, stream_response
from astrbot.builtin_stars.haulbot_feishu_employee.worker_client import (
    WorkerClient,
    WorkerError,
)
from astrbot.core.platform.astr_message_event import is_local_chat_event
from astrbot.core.utils.runtime_env import is_packaged_desktop_runtime
from astrbot.core.workspace import API_KEY_USERNAME_PREFIX

PLUGIN = "haulbot_browser"
DIRECTORY = Path(__file__).resolve().parent
LOCAL_ONLY = "浏览器仅供当前登录用户在本机聊天中使用。"
UNAVAILABLE = {"available": False, "installed": False, "error": "RUNTIME_MISSING"}


def _node() -> Path:
    if is_packaged_desktop_runtime():
        name = "node.exe" if os.name == "nt" else "node"
        return DIRECTORY.parent / "haulbot_feishu_employee" / "runtime" / name
    return Path(shutil.which("node") or "node")


class Main(star.Star):
    async def initialize(self) -> None:
        self._worker: WorkerClient | None = None
        self._start = asyncio.Lock()
        self._viewers: dict[str, dict[asyncio.Event, dict[str, str]]] = {}
        self.context.register_web_api(
            f"/{PLUGIN}/stream", self.stream, ["GET"], "Watch the current browser page"
        )
        self.context.register_web_api(
            f"/{PLUGIN}/action", self.action, ["POST"], "Use the current browser page"
        )

    async def terminate(self) -> None:
        for viewers in self._viewers.values():
            for ready in viewers:
                ready.set()
            viewers.clear()
        self._viewers.clear()
        if self._worker:
            await self._worker.close()
            self._worker = None

    async def _page(self, owner: str | None, session: str) -> str:
        if (
            not owner
            or owner.startswith(API_KEY_USERNAME_PREFIX)
            or not isinstance(session, str)
        ):
            raise PermissionError(LOCAL_ONLY)
        if session:
            record = await self.context.get_db().get_platform_session_by_id(session)
            if not record or record.creator != owner:
                raise PermissionError(LOCAL_ONLY)
        # The standalone workbench has no chat. It cannot be selected by a tool.
        return sha256(json.dumps([owner, session]).encode()).hexdigest()

    async def _request(
        self, page: str, source: str, action: str, **params: Any
    ) -> dict:
        async with self._start:
            worker = self._worker
            if worker is None or worker.process.returncode is not None:
                if worker:
                    await worker.close()
                    self._worker = None
                worker = WorkerClient(self._notify)
                try:
                    await worker.open(_node(), DIRECTORY / "worker.mjs")
                    await worker.request(
                        "configure",
                        {
                            "root": str(Path(get_astrbot_plugin_data_path()) / PLUGIN),
                        },
                    )
                except (OSError, WorkerError):
                    await worker.close()
                    return UNAVAILABLE
                self._worker = worker
        try:
            return await worker.request(
                source,
                {
                    "page": page,
                    "action": action,
                    "input": params,
                },
            )
        except WorkerError:
            return {"error": "ACTION_FAILED"}

    def _notify(self, kind: str, data: dict) -> None:
        viewers = self._viewers.get(data.pop("page", None))
        if not viewers:
            return
        message = self._encode(kind, data)
        for ready, pending in viewers.items():
            # Coalesce frames independently so a slow client never loses control state.
            pending[kind] = message
            ready.set()

    @staticmethod
    def _encode(kind: str, data: dict) -> str:
        return "data: " + json.dumps({"type": kind, **data}) + "\n\n"

    async def _events(self, page: str) -> AsyncIterator[str]:
        ready = asyncio.Event()
        pending: dict[str, str] = {}
        viewers = self._viewers.setdefault(page, {})
        viewers[ready] = pending
        try:
            initial = await self._request(page, "watch", "start")
            yield self._encode("state", initial)
            while ready in viewers:
                await ready.wait()
                ready.clear()
                for kind in ("state", "frame"):
                    if message := pending.pop(kind, None):
                        yield message
        finally:
            viewers.pop(ready, None)
            if not viewers and self._viewers.pop(page, None) is not None:
                await self._request(page, "watch", "stop")

    async def _dashboard_page(self, session: str) -> str:
        if request.auth_via != "jwt":
            raise PermissionError(LOCAL_ONLY)
        return await self._page(request.username, session)

    async def stream(self):
        try:
            page = await self._dashboard_page(request.query.get("session_id", ""))
        except PermissionError as exc:
            return error_response(str(exc), status_code=403)
        return stream_response(
            self._events(page), headers={"Cache-Control": "no-store"}
        )

    async def action(self):
        body = await request.json(default={})
        if not isinstance(body, dict) or not isinstance(body.get("action"), str):
            return error_response("Invalid browser action", status_code=400)
        try:
            page = await self._dashboard_page(body.get("session_id", ""))
        except PermissionError as exc:
            return error_response(str(exc), status_code=403)
        args = {
            k: v
            for k, v in body.items()
            if k in {"url", "x", "y", "dx", "dy", "text", "key"}
        }
        result = await self._request(page, "user", body["action"], **args)
        return json_response(result)

    async def _agent(self, event: AstrMessageEvent, action: str, **params: str) -> dict:
        session = event.get_extra("view_session_id")
        if not is_local_chat_event(event) or not session:
            return {"message": LOCAL_ONLY}
        try:
            page = await self._page(event.get_sender_id(), session)
        except PermissionError:
            return {"message": LOCAL_ONLY}
        result = await self._request(page, "agent", action, **params)
        if result.get("manual"):
            result["message"] = "员工已接管。停止浏览器操作，等待员工交还 AI。"
        elif result.get("error") == "RUNTIME_MISSING":
            result["message"] = "浏览器运行组件不可用，请检查 HaulBot 安装包。"
        elif result.get("error"):
            result["message"] = "网页操作失败。请核对当前网页，不要重复提交。"
        elif not result.get("installed"):
            result["message"] = "请在浏览器工作台安装 Chromium，安装后会打开目标网页。"
        return result

    @filter.llm_tool(name="browser_open")
    async def browser_open(self, event: AstrMessageEvent, url: str) -> str | ViewResult:
        """Open a website in this conversation's HaulBot browser workbench.

        Args:
            url(string): The HTTP or HTTPS address to visit.
        """
        result = await self._agent(event, "goto", url=url)
        if result.get("message") == LOCAL_ONLY:
            return LOCAL_ONLY
        return event.view_result(
            name="browser",
            data={},
            text=result.get(
                "message", "已打开浏览器工作台。使用 browser_snapshot 读取当前页面。"
            ),
        )

    async def _operate(
        self, event: AstrMessageEvent, action: str, **params: str
    ) -> str:
        result = await self._agent(event, action, **params)
        return result.get("message") or result.get("snapshot") or "操作已完成。"

    @filter.llm_tool(name="browser_snapshot")
    async def browser_snapshot(self, event: AstrMessageEvent) -> str:
        """Read the current in-app page and its element refs for the next action."""
        return await self._operate(event, "snapshot")

    @filter.llm_tool(name="browser_click")
    async def browser_click(self, event: AstrMessageEvent, ref: str) -> str:
        """Click a control on the in-app page.

        Args:
            ref(string): Element ref from browser_snapshot, e.g. e12.
        """
        return await self._operate(event, "click", ref=ref)

    @filter.llm_tool(name="browser_fill")
    async def browser_fill(self, event: AstrMessageEvent, ref: str, value: str) -> str:
        """Fill a field on the in-app page.

        Args:
            ref(string): Field ref from browser_snapshot.
            value(string): Text to fill.
        """
        return await self._operate(event, "fill", ref=ref, value=value)

    @filter.llm_tool(name="browser_select")
    async def browser_select(
        self, event: AstrMessageEvent, ref: str, value: str
    ) -> str:
        """Choose an option on the in-app page.

        Args:
            ref(string): Select element ref from browser_snapshot.
            value(string): Option label or value.
        """
        return await self._operate(event, "select", ref=ref, value=value)

    @filter.llm_tool(name="browser_press")
    async def browser_press(self, event: AstrMessageEvent, key: str) -> str:
        """Press a key within the current in-app page.

        Args:
            key(string): Enter, Tab, Escape or an arrow key.
        """
        return await self._operate(event, "press", key=key)

    @filter.llm_tool(name="browser_scroll")
    async def browser_scroll(self, event: AstrMessageEvent, direction: str) -> str:
        """Scroll the current in-app page by one screen.

        Args:
            direction(string): up or down.
        """
        return await self._operate(event, "scroll", direction=direction)

    @filter.llm_tool(name="browser_screenshot")
    async def browser_screenshot(self, event: AstrMessageEvent) -> CallToolResult | str:
        """See the current in-app page when its text snapshot is insufficient."""
        result = await self._agent(event, "screenshot")
        if "message" in result:
            return result["message"]
        return CallToolResult(
            content=[
                ImageContent(type="image", data=result["image"], mimeType="image/jpeg")
            ]
        )
