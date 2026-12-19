"""Account-bound access to the official TMS MCP server."""

from __future__ import annotations

import asyncio
import math
import time
from datetime import timedelta
from typing import TYPE_CHECKING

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


class _TmsMCPClient(MCPClient):
    def __init__(self, owner: TmsMCPManager) -> None:
        super().__init__(sensitive=True)
        self.owner = owner
        self.revoked = False
        self.calls: set[asyncio.Task] = set()

    async def _do_connect(self, config: dict, name: str) -> None:
        try:
            await super()._do_connect(config, name)
        except Exception:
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
        if not self.owner.is_current(self):
            raise ValueError(_UNAVAILABLE)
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
        except Exception:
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
        self._deadline = 0.0
        self._state = "signed_out"

    def is_current(self, client: _TmsMCPClient) -> bool:
        return (
            self._client is client
            and not client.revoked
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

    async def clear(
        self, state: str = "signed_out", *, client: _TmsMCPClient | None = None
    ) -> int:
        if client is not None and self._client is not client:
            return self.generation
        self.generation += 1
        generation = self.generation
        self._state = state
        self._deadline = 0.0
        previous, self._client = self._client, None
        tasks = [self._connect_task, self._expiry_task]
        self._connect_task = self._expiry_task = None
        if previous is not None:
            previous.revoke()
            self.tools.func_list = [
                tool
                for tool in self.tools.func_list
                if not (isinstance(tool, MCPTool) and tool.mcp_client is previous)
            ]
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
    ) -> None:
        if generation != self.generation:
            return
        self._state = "unavailable"
        if not self.valid_grant(token, expires_in):
            return
        self._deadline = received_at + expires_in
        if time.monotonic() >= self._deadline:
            self._state = "expired"
            return
        client = self._client = _TmsMCPClient(self)
        self._state = "connecting"
        config = {
            "url": f"{base_url.rstrip('/')}/admin/mcp",
            "transport": "streamable_http",
            "headers": {"Authorization": f"Bearer {token}"},
        }
        self._connect_task = asyncio.create_task(
            self._connect(client, generation, config), name="tms-mcp:connect"
        )
        self._expiry_task = asyncio.create_task(
            self._expire(client), name="tms-mcp:expiry"
        )

    async def _connect(
        self, client: _TmsMCPClient, generation: int, config: dict
    ) -> None:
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
            if len(set(names)) != len(names) or set(names).intersection(
                tool.name for tool in self.tools.func_list
            ):
                raise ValueError(_UNAVAILABLE)
            if (
                generation != self.generation
                or self._client is not client
                or client.revoked
                or time.monotonic() >= self._deadline
            ):
                return
            self._state = "ready"
            if not self.is_current(client):
                raise ValueError(_UNAVAILABLE)
            self.tools.func_list.extend(registered)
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
