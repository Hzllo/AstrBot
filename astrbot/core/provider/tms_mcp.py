"""Account-bound access to the official TMS MCP server."""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable, Generator
from datetime import timedelta
from typing import TYPE_CHECKING

import httpx
from mcp.types import CallToolResult

from astrbot.core.agent.mcp_client import MCPClient, MCPTool
from astrbot.core.resource_settings import ResourceRef

if TYPE_CHECKING:
    from astrbot.core.provider.func_tool_manager import FunctionToolManager

TMS_MCP_NAME = "haulbot_tms"
_UNAVAILABLE = "Official TMS MCP is unavailable. Sign in again."
_OUTCOME_UNKNOWN = (
    "Official TMS MCP request was dispatched, but its outcome is unknown. "
    "Check the business state first. Do not resend the request."
)


class _McpAuth(httpx.Auth):
    # The SDK closes its background stream on 401, hiding the HTTP error from call_tool.
    rejected = False

    def auth_flow(
        self, request: httpx.Request
    ) -> Generator[httpx.Request, httpx.Response, None]:
        response = yield request
        if request.method == "POST" and response.status_code == 401:
            self.rejected = True


class _TmsMCPClient(MCPClient):
    def __init__(self, owner: TmsMCPManager) -> None:
        self.auth = _McpAuth()
        super().__init__(sensitive=True, http_auth=self.auth)
        self.owner = owner
        self.generation = owner.generation
        self.revoked = False
        self.calls: set[asyncio.Task] = set()

    async def _do_connect(self, config: dict, name: str) -> None:
        try:
            await super()._do_connect(config, name)
        except Exception as exc:
            # The initial connectivity probe runs outside the SDK's HTTP client.
            if str(exc).startswith("HTTP 401:"):
                self.auth.rejected = True
            # Connection-owner failures must also be safe if asyncio reports them.
            raise RuntimeError(_UNAVAILABLE) from None

    def revoke(self) -> None:
        self.revoked = True
        if self._mcp_server_config is not None:
            self._mcp_server_config.clear()
        self.session = None
        self.tools = []
        self.server_errlogs.clear()
        for task in self.calls:
            task.cancel()

    async def call_tool_with_reconnect(
        self, tool_name: str, arguments: dict, read_timeout_seconds: timedelta
    ) -> CallToolResult:
        if (
            self.generation != self.owner.generation
            or not await self.owner.ensure_ready()
        ):
            raise ValueError(_UNAVAILABLE)
        for attempt in range(2):
            client = self.owner._client
            if client is None or client.generation != self.generation:
                raise ValueError(_UNAVAILABLE)
            tool = next((t for t in client.tools if t.name == tool_name), None)
            if tool is None:
                raise ValueError(_UNAVAILABLE)
            read_only = (
                tool.annotations is not None and tool.annotations.readOnlyHint is True
            )
            if attempt and not read_only:
                raise ValueError(_UNAVAILABLE)
            try:
                return await client._send(tool_name, arguments, read_timeout_seconds)
            except ValueError:
                if (
                    not client.auth.rejected
                    or attempt
                    or self.generation != self.owner.generation
                ):
                    raise
                if not await self.owner.ensure_ready() or not read_only:
                    raise
        raise ValueError(_UNAVAILABLE)

    async def _send(
        self, tool_name: str, arguments: dict, read_timeout_seconds: timedelta
    ) -> CallToolResult:
        # Retrying a write after a lost response could execute it twice.
        dispatched = False

        async def send() -> CallToolResult:
            nonlocal dispatched
            if not self.owner.is_current(self):
                raise ValueError(_UNAVAILABLE)
            dispatched = True
            return await self.session.call_tool(
                name=tool_name,
                arguments=arguments,
                read_timeout_seconds=read_timeout_seconds,
            )

        task = asyncio.create_task(send())
        self.calls.add(task)
        try:
            result = await task
            if not self.owner.is_current(self):
                raise ValueError(_UNAVAILABLE)
            return result
        except asyncio.CancelledError:
            if self.revoked:
                raise ValueError(
                    _OUTCOME_UNKNOWN if dispatched else _UNAVAILABLE
                ) from None
            if dispatched:
                raise asyncio.CancelledError(_OUTCOME_UNKNOWN) from None
            raise
        except Exception as exc:
            if (
                isinstance(exc, httpx.HTTPStatusError)
                and exc.response.status_code == 401
            ):
                self.auth.rejected = True
            if not self.auth.rejected:
                await self.owner.clear("unavailable", client=self)
            raise ValueError(_OUTCOME_UNKNOWN if dispatched else _UNAVAILABLE) from None
        finally:
            self.calls.discard(task)

    async def cleanup(self) -> None:
        self.revoke()
        try:
            await super().cleanup()
            if self.calls:
                await asyncio.gather(*self.calls, return_exceptions=True)
        except Exception:
            raise RuntimeError(_UNAVAILABLE) from None


class TmsMCPManager:
    def __init__(self, tools: FunctionToolManager) -> None:
        self.tools = tools
        self.generation = 0
        self._client: _TmsMCPClient | None = None
        self._connect_task: asyncio.Task | None = None
        self._expiry_task: asyncio.Task | None = None
        self._refresh: Callable[[], Awaitable[tuple[str, float]]] | None = None
        self._session_valid: Callable[[], bool] | None = None
        self._base_url = ""
        self._deadline = 0.0
        self._state = "signed_out"

    def is_current(self, client: _TmsMCPClient) -> bool:
        return (
            self._client is client
            and not client.revoked
            and not client.auth.rejected
            and (self._session_valid is None or self._session_valid())
            and self._state == "ready"
            and time.monotonic() < self._deadline
            and client.session is not None
            and client._connection_task is not None
            and not client._connection_task.done()
        )

    def status(self) -> dict:
        client = self._client
        connected = client is not None and self.is_current(client)
        state = self._state
        if client is not None and time.monotonic() >= self._deadline:
            state = "expired"
        elif state == "ready" and not connected:
            state = "unavailable"
        return {
            "name": TMS_MCP_NAME,
            "display_name": "Official TMS",
            "builtin": True,
            "managed_by": "tms",
            "active": True,
            "connected": connected,
            "state": state,
            "tools": [tool.name for tool in client.tools] if connected else [],
            "errlogs": "",
        }

    def _other_tools(self) -> list:
        return [
            tool
            for tool in self.tools.func_list
            if not (
                isinstance(tool, MCPTool)
                and isinstance(tool.mcp_client, _TmsMCPClient)
                and tool.mcp_client.owner is self
            )
        ]

    async def clear(
        self, state: str = "signed_out", *, client: _TmsMCPClient | None = None
    ) -> int:
        if client is not None and self._client is not client:
            return self.generation
        renewable = client is not None and self._refresh is not None
        if not renewable:
            self.generation += 1
            self._refresh = self._session_valid = None
        generation = self.generation
        self._state = state
        self._deadline = 0.0
        previous, self._client = self._client, None
        tasks = [self._connect_task, self._expiry_task]
        if not renewable or self._connect_task is not asyncio.current_task():
            self._connect_task = None
        self._expiry_task = None
        if previous is not None:
            previous.revoke()
        if not renewable:
            self.tools.func_list = self._other_tools()
        pending = [
            task
            for task in tasks
            if task is not None and task is not asyncio.current_task()
        ]
        for task in pending:
            task.cancel()
        try:
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        finally:
            if previous is not None:
                try:
                    await previous.cleanup()
                except Exception:
                    pass  # Revocation already removed credentials and callable tools.
        return generation

    @staticmethod
    def valid_grant(token: object, expires_in: object) -> bool:
        return (
            isinstance(token, str)
            and bool(token)
            and all(32 < ord(char) < 127 for char in token)
            and not isinstance(expires_in, bool)
            and isinstance(expires_in, (int, float))
            and 0 < expires_in <= 2**53
            and math.isfinite(expires_in)
        )

    def start(
        self,
        generation: int,
        token: object,
        expires_in: object,
        received_at: float,
        base_url: str,
        *,
        refresh: Callable[[], Awaitable[tuple[str, float]]] | None = None,
        session_valid: Callable[[], bool] | None = None,
    ) -> None:
        if generation != self.generation:
            return
        self._refresh = refresh
        self._session_valid = session_valid
        self._base_url = base_url
        self._state = "unavailable"
        if not self.valid_grant(token, expires_in):
            return
        self._state = "connecting"
        self._connect_task = asyncio.create_task(
            self._connect(token, expires_in, received_at), name="tms-mcp:connect"
        )

    async def _connect(
        self,
        token: str,
        expires_in: float,
        received_at: float,
        *,
        renewed: bool = False,
    ) -> None:
        self._deadline = received_at + expires_in
        if time.monotonic() >= self._deadline:
            self._state = "expired"
            return
        client = self._client = _TmsMCPClient(self)
        self._state = "connecting"
        config = {
            "url": f"{self._base_url.rstrip('/')}/admin/mcp",
            "transport": "streamable_http",
            "headers": {"Authorization": f"Bearer {token}"},
        }
        self._expiry_task = asyncio.create_task(
            self._expire(client), name="tms-mcp:expiry"
        )
        await self._register(client, config)
        if (
            not renewed
            and client.auth.rejected
            and client.generation == self.generation
        ):
            await self._renew(client.generation)

    async def ensure_ready(self) -> bool:
        if self._session_valid is not None and not self._session_valid():
            return False
        if self._client is not None and self.is_current(self._client):
            return True
        generation = self.generation
        task = self._connect_task
        if task is None or task.done():
            if self._refresh is None:
                return False
            task = self._connect_task = asyncio.create_task(
                self._renew(generation), name="tms-mcp:renew"
            )
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.cancelled() or asyncio.current_task().cancelling():
                raise
            return False
        return (
            generation == self.generation
            and self._client is not None
            and self.is_current(self._client)
        )

    async def _renew(self, generation: int) -> None:
        refresh = self._refresh
        if self._client is not None:
            await self.clear("expired", client=self._client)
        if (
            generation != self.generation
            or refresh is None
            or (self._session_valid and not self._session_valid())
        ):
            return
        try:
            token, lifetime = await refresh()
        except Exception:
            if generation == self.generation:
                self._state = "unavailable"
            return
        if generation != self.generation or (
            self._session_valid and not self._session_valid()
        ):
            return
        if not self.valid_grant(token, lifetime):
            self._state = "unavailable"
            return
        await self._connect(token, lifetime, time.monotonic(), renewed=True)

    async def _register(self, client: _TmsMCPClient, config: dict) -> None:
        try:
            async with asyncio.timeout(30):
                await client.connect_to_server(config, TMS_MCP_NAME)
                await client.list_tools_and_save()
            registered = [
                MCPTool(tool, client, TMS_MCP_NAME, builtin=True)
                for tool in client.tools
            ]
            for tool in registered:
                tool.resource_ref = ResourceRef("tool", "astrbot", None, tool.name)
            names = [tool.name for tool in registered]
            existing = self._other_tools()
            if len(set(names)) != len(names) or set(names).intersection(
                tool.name for tool in existing
            ):
                raise ValueError(_UNAVAILABLE)
            if (
                client.generation != self.generation
                or self._client is not client
                or client.revoked
                or time.monotonic() >= self._deadline
            ):
                return
            self._state = "ready"
            if not self.is_current(client):
                raise ValueError(_UNAVAILABLE)
            self.tools.func_list = existing + registered
            return
        except asyncio.CancelledError:
            raise
        except Exception:
            await self.clear("unavailable", client=client)
        finally:
            config.clear()
            if self._client is not client or self._state != "ready":
                try:
                    await client.cleanup()
                except Exception:
                    pass

    async def _expire(self, client: _TmsMCPClient) -> None:
        await asyncio.sleep(max(0, self._deadline - time.monotonic()))
        await self.clear("expired", client=client)
