"""Official MCP lifecycle tests with in-memory HTTP and MCP peers only."""

import asyncio
import json
import time
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import jwt
import pytest
import pytest_asyncio
from mcp.types import (
    CallToolResult,
    ListToolsResult,
    TextContent,
    Tool,
    ToolAnnotations,
)

from astrbot.core.agent import mcp_client
from astrbot.core.agent.tool import ToolSet
from astrbot.core.provider import func_tool_manager as ftm
from astrbot.core.provider.func_tool_manager import FunctionToolManager
from astrbot.core.provider.tms_mcp import TMS_MCP_NAME, _TmsMCPClient
from astrbot.core.resource_settings import tool_ref
from astrbot.dashboard.services import auth_service
from astrbot.dashboard.services.auth_service import HAULBOT_USE_PERMISSION, AuthService
from astrbot.dashboard.services.tools_service import ToolsService, ToolsServiceError

TOKEN = "unit-mcp-credential"
ACCESS_TOKEN = "unit-tms-access"


def tool(name):
    return Tool(
        name=name, description=f"Official {name}", inputSchema={"type": "object"}
    )


@pytest_asyncio.fixture
async def runtime(monkeypatch):
    tools = FunctionToolManager()
    config = {"mcpServers": {}}
    monkeypatch.setattr(tools, "load_mcp_config", MagicMock(return_value=config))
    monkeypatch.setattr(tools, "save_mcp_config", MagicMock(return_value=True))
    monkeypatch.setattr(ftm, "legacy_setting", AsyncMock(return_value=[]))
    monkeypatch.setattr(ftm, "global_settings", AsyncMock(return_value={}))
    state = SimpleNamespace(
        tools=tools,
        manager=tools.tms_mcp,
        config=config,
        pages=[[tool("read_order")], [tool("write_order")]],
        sessions=[],
        connections=[],
    )

    async def connect(client, config, name):
        state.connections.append((name, json.loads(json.dumps(config))))
        pages = list(state.pages)

        async def list_tools(cursor=None):
            index = int(cursor or 0)
            return ListToolsResult(
                tools=pages[index],
                nextCursor=str(index + 1) if index + 1 < len(pages) else None,
            )

        session = SimpleNamespace(
            list_tools=AsyncMock(side_effect=list_tools),
            call_tool=AsyncMock(
                return_value=CallToolResult(
                    content=[TextContent(type="text", text="done")]
                )
            ),
            close=AsyncMock(),
        )
        client.session = session
        state.sessions.append(session)
        client.exit_stack.push_async_callback(session.close)

    monkeypatch.setattr(mcp_client.MCPClient, "_do_connect", connect)
    monkeypatch.setattr(mcp_client.importlib_metadata, "version", lambda _: "1.28.0")
    yield state
    await state.manager.clear()
    await tools.disable_mcp_server()


async def start(runtime, token=TOKEN, expires_in=3600, **kwargs):
    generation = await runtime.manager.clear()
    runtime.manager.start(
        generation,
        token,
        expires_in,
        time.monotonic(),
        "https://data.example.test/",
        **kwargs,
    )
    if task := runtime.manager._connect_task:
        await task
    return runtime.manager.status()


@pytest.mark.asyncio
async def test_ready_enumerates_every_page_and_calls_reads_and_writes_once(runtime):
    state = await start(runtime)
    assert state["builtin"] and state["name"] == TMS_MCP_NAME
    assert state["connected"] and state["state"] == "ready"
    assert state["tools"] == ["read_order", "write_order"]
    name, config = runtime.connections[0]
    assert name == TMS_MCP_NAME
    assert config == {
        "url": "https://data.example.test/admin/mcp",
        "transport": "streamable_http",
        "headers": {"Authorization": f"Bearer {TOKEN}"},
    }
    assert TOKEN not in json.dumps(state)
    assert TOKEN not in json.dumps(runtime.config)
    assert runtime.manager._client._mcp_server_config == {}
    context = SimpleNamespace(tool_call_timeout=15)
    for registered in runtime.tools.func_list:
        assert TOKEN not in json.dumps(ToolSet([registered]).openai_schema())
        assert (await registered.call(context, orderId="x")).content[0].text == "done"
    calls = runtime.sessions[0].call_tool.call_args_list
    assert [call.kwargs["name"] for call in calls] == ["read_order", "write_order"]
    assert all(
        call.kwargs["read_timeout_seconds"] == timedelta(seconds=15) for call in calls
    )
    runtime.tools.save_mcp_config.assert_not_called()


@pytest.mark.asyncio
async def test_renew_expired_mcp_once_for_concurrent_calls(runtime):
    refresh = AsyncMock(return_value=("unit-new", 600))
    await start(runtime, refresh=refresh)
    client = runtime.manager._client
    runtime.manager._deadline = time.monotonic() - 1
    await runtime.manager._expire(client)
    assert runtime.manager.status()["state"] == "expired"
    assert client.revoked
    read, write = runtime.tools.func_list
    context = SimpleNamespace(tool_call_timeout=5)
    await asyncio.gather(read.call(context), write.call(context))
    refresh.assert_awaited_once()
    assert len(runtime.connections) == 2
    runtime.sessions[0].call_tool.assert_not_called()
    assert runtime.sessions[1].call_tool.await_count == 2
    assert len(runtime.tools.func_list) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("read_only", [True, False, None])
async def test_http_401_refreshes_but_only_replays_explicit_reads(runtime, read_only):
    runtime.pages[0][0].annotations = ToolAnnotations(readOnlyHint=read_only)
    refresh = AsyncMock(return_value=("unit-new", 600))
    await start(runtime, refresh=refresh)
    client = runtime.manager._client

    async def rejected(**kwargs):
        async with httpx.AsyncClient(
            auth=client.auth,
            transport=httpx.MockTransport(lambda _: httpx.Response(401)),
        ) as transport:
            await transport.post("https://mcp.example.test/admin/mcp")
        raise RuntimeError("Connection closed")

    runtime.sessions[0].call_tool.side_effect = rejected
    call = runtime.tools.func_list[0].call(SimpleNamespace(tool_call_timeout=5))
    if read_only:
        await call
    else:
        with pytest.raises(ValueError, match="Do not resend"):
            await call
    refresh.assert_awaited_once()
    runtime.sessions[0].call_tool.assert_awaited_once()
    assert runtime.sessions[1].call_tool.await_count == int(bool(read_only))


@pytest.mark.asyncio
async def test_streamable_sdk_retries_only_once_after_401(monkeypatch):
    calls = []

    async def respond(transport, request):
        if request.method != "POST":
            return httpx.Response(405)
        message = json.loads(request.content)
        match message["method"]:
            case "initialize":
                result = {
                    "protocolVersion": message["params"]["protocolVersion"],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "fixture", "version": "1"},
                }
            case "notifications/initialized":
                return httpx.Response(202)
            case "tools/list":
                result = {
                    "tools": [
                        {
                            "name": "query",
                            "inputSchema": {"type": "object"},
                            "annotations": {"readOnlyHint": True},
                        }
                    ]
                }
            case "tools/call":
                calls.append(request.headers["Authorization"])
                return httpx.Response(401)
            case _:
                return httpx.Response(400)
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": message["id"], "result": result}
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    monkeypatch.setattr(
        mcp_client, "_quick_test_mcp_connection", AsyncMock(return_value=(True, ""))
    )
    tools = FunctionToolManager()
    refresh = AsyncMock(return_value=("unit-new", 600))
    manager = tools.tms_mcp
    try:
        manager.start(
            0,
            TOKEN,
            600,
            time.monotonic(),
            "https://data.example.test",
            refresh=refresh,
        )
        assert await manager.ensure_ready()
        with pytest.raises(ValueError):
            await tools.func_list[0].call(SimpleNamespace(tool_call_timeout=2))
        assert calls == [f"Bearer {TOKEN}", "Bearer unit-new"]
        refresh.assert_awaited_once()
    finally:
        await manager.clear()


@pytest.mark.asyncio
async def test_initial_unauthorized_probe_renews_only_once(runtime, monkeypatch):
    async def unauthorized(*args):
        raise RuntimeError("HTTP 401: Unauthorized")

    monkeypatch.setattr(mcp_client.MCPClient, "_do_connect", unauthorized)
    refresh = AsyncMock(return_value=("unit-new", 600))
    status = await start(runtime, refresh=refresh)
    refresh.assert_awaited_once()
    assert status["state"] == "unavailable"
    assert not runtime.tools.func_list


@pytest.mark.asyncio
async def test_first_use_restores_mcp_without_an_initial_grant(runtime):
    refresh = AsyncMock(return_value=("unit-new", 600))
    await start(runtime, token=None, refresh=refresh)
    refresh.assert_not_awaited()
    assert await runtime.manager.ensure_ready()
    assert runtime.manager.status()["tools"] == ["read_order", "write_order"]
    refresh.assert_awaited_once()


@pytest.mark.asyncio
async def test_refresh_can_sign_out_its_own_login(runtime):
    async def revoked():
        await runtime.manager.clear()
        raise ValueError("session revoked")

    await start(runtime, token=None, refresh=revoked)
    async with asyncio.timeout(1):
        assert not await runtime.manager.ensure_ready()
    assert runtime.manager.status()["state"] == "signed_out"
    assert not runtime.connections


@pytest.mark.asyncio
async def test_renew_cannot_restore_tools_after_logout(runtime):
    entered = asyncio.Event()

    async def delayed():
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return "unit-late", 600

    await start(runtime, token=None, refresh=delayed)
    pending = asyncio.create_task(runtime.manager.ensure_ready())
    await entered.wait()
    await runtime.manager.clear()
    assert not await pending
    assert not runtime.connections


@pytest.mark.asyncio
async def test_expired_login_blocks_calls_and_refresh(runtime):
    refresh = AsyncMock()
    valid = True
    await start(runtime, refresh=refresh, session_valid=lambda: valid)
    valid = False
    with pytest.raises(ValueError, match="Sign in again"):
        await runtime.tools.func_list[0].call(SimpleNamespace(tool_call_timeout=5))
    runtime.sessions[0].call_tool.assert_not_called()
    refresh.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_official_tool_set_is_ready(runtime):
    runtime.pages = [[]]
    assert (await start(runtime))["state"] == "ready"
    assert runtime.manager.status()["tools"] == []


@pytest.mark.asyncio
async def test_repeated_pagination_cursor_fails_without_partial_tool_registration():
    client = mcp_client.MCPClient()
    client.session = SimpleNamespace(
        list_tools=AsyncMock(
            return_value=ListToolsResult(tools=[tool("read_order")], nextCursor="same")
        )
    )
    with pytest.raises(ValueError, match="repeated a cursor"):
        await client.list_tools_and_save()
    assert client.tools == []
    assert client.session.list_tools.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "token,expires",
    [
        (None, 60),
        ("", 60),
        ("bad\r\nheader", 60),
        (TOKEN, None),
        (TOKEN, True),
        (TOKEN, "60"),
        (TOKEN, 0),
        (TOKEN, -1),
        (TOKEN, float("inf")),
        (TOKEN, float("nan")),
        (TOKEN, 10**400),
    ],
)
async def test_invalid_token_or_expiry_never_connects(runtime, token, expires):
    assert (await start(runtime, token, expires))["state"] == "unavailable"
    assert runtime.connections == []
    assert runtime.tools.func_list == []


@pytest.mark.asyncio
async def test_account_change_revokes_retained_tools_and_connections(runtime):
    await start(runtime)
    old = runtime.tools.func_list[0]
    previous = runtime.manager._client
    await start(runtime, token="unit-next-account")
    with pytest.raises(ValueError, match="Sign in again"):
        await old.call(SimpleNamespace(tool_call_timeout=10))
    runtime.sessions[0].call_tool.assert_not_called()
    runtime.sessions[0].close.assert_awaited_once()
    assert previous.revoked and previous.session is None and previous.tools == []
    assert all(
        item.mcp_client is runtime.manager._client for item in runtime.tools.func_list
    )


@pytest.mark.asyncio
async def test_expiry_clears_capabilities_and_does_not_restore_on_old_generation(
    runtime,
):
    await start(runtime)
    old_generation = runtime.manager.generation
    client = runtime.manager._client
    runtime.manager._expiry_task.cancel()
    await asyncio.gather(runtime.manager._expiry_task, return_exceptions=True)
    runtime.manager._deadline = time.monotonic() - 1
    assert runtime.manager.status()["tools"] == []
    assert not runtime.manager.status()["connected"]
    await runtime.manager._expire(client)
    assert runtime.manager.status()["state"] == "expired"
    assert runtime.tools.func_list == []
    runtime.manager.start(
        old_generation, TOKEN, 3600, time.monotonic(), "https://data.example.test"
    )
    assert runtime.manager.status()["state"] == "expired"
    assert len(runtime.connections) == 1


@pytest.mark.asyncio
async def test_late_enumeration_after_logout_cannot_publish_tools(runtime, monkeypatch):
    entered = asyncio.Event()
    cancelled = asyncio.Event()
    release = asyncio.Event()
    original = _TmsMCPClient.list_tools_and_save

    async def delayed(client):
        await original(client)
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            await release.wait()

    monkeypatch.setattr(_TmsMCPClient, "list_tools_and_save", delayed)
    runtime.manager.start(0, TOKEN, 3600, time.monotonic(), "https://data.example.test")
    await entered.wait()
    assert runtime.manager.status()["state"] == "connecting"
    assert runtime.manager.status()["tools"] == []
    clearing = asyncio.create_task(runtime.manager.clear())
    await cancelled.wait()
    assert runtime.tools.func_list == []
    release.set()
    await clearing
    assert runtime.manager.status()["state"] == "signed_out"
    assert runtime.tools.func_list == []


@pytest.mark.asyncio
async def test_late_tool_result_is_discarded_and_cancelled_on_logout(runtime):
    await start(runtime)
    entered = asyncio.Event()
    cancelled = asyncio.Event()
    release = asyncio.Event()

    async def delayed(**kwargs):
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            await release.wait()
        return CallToolResult(
            content=[TextContent(type="text", text="old account data")]
        )

    runtime.sessions[0].call_tool.side_effect = delayed
    calling = asyncio.create_task(
        runtime.tools.func_list[0].call(SimpleNamespace(tool_call_timeout=10))
    )
    await entered.wait()
    clearing = asyncio.create_task(runtime.manager.clear())
    await cancelled.wait()
    assert not runtime.manager.status()["connected"]
    release.set()
    await clearing
    with pytest.raises(
        ValueError, match="Check the business state first.*Do not resend"
    ):
        await calling
    assert runtime.manager.status()["state"] == "signed_out"


@pytest.mark.asyncio
async def test_tool_transport_failure_is_safe_and_is_not_retried(runtime):
    await start(runtime)
    runtime.sessions[0].call_tool.side_effect = RuntimeError(f"Bearer {TOKEN}")
    with pytest.raises(ValueError) as error:
        await runtime.tools.func_list[-1].call(SimpleNamespace(tool_call_timeout=10))
    assert TOKEN not in str(error.value)
    assert "outcome is unknown" in str(error.value)
    assert "Check the business state first" in str(error.value)
    assert "Do not resend" in str(error.value)
    assert error.value.__suppress_context__
    runtime.sessions[0].call_tool.assert_awaited_once()
    assert runtime.manager.status()["state"] == "unavailable"
    assert runtime.tools.func_list == []


@pytest.mark.asyncio
async def test_unavailable_before_dispatch_does_not_report_an_unknown_outcome(runtime):
    await start(runtime)
    current = runtime.tools.func_list[-1]
    runtime.manager._client.session = None
    with pytest.raises(ValueError, match="Sign in again") as error:
        await current.call(SimpleNamespace(tool_call_timeout=10))
    assert "outcome is unknown" not in str(error.value)
    runtime.sessions[0].call_tool.assert_not_called()


@pytest.mark.asyncio
async def test_revocation_before_scheduled_send_does_not_dispatch(runtime):
    await start(runtime)
    current = runtime.tools.func_list[-1]
    asyncio.get_running_loop().call_soon(runtime.manager._client.revoke)
    with pytest.raises(ValueError, match="Sign in again"):
        await current.call(SimpleNamespace(tool_call_timeout=10))
    runtime.sessions[0].call_tool.assert_not_called()


@pytest.mark.asyncio
async def test_connection_errors_and_server_logs_cannot_expose_credentials(
    runtime, monkeypatch
):
    async def fail(*args):
        raise RuntimeError(f"Bearer {TOKEN}")

    monkeypatch.setattr(mcp_client.MCPClient, "_do_connect", fail)
    logger = MagicMock()
    monkeypatch.setattr(mcp_client, "logger", logger)
    assert (await start(runtime))["state"] == "unavailable"
    assert TOKEN not in str(logger.mock_calls)
    assert runtime.manager._client is None


@pytest.mark.asyncio
@pytest.mark.parametrize("active", [True, False])
async def test_manual_same_name_is_preserved_and_cannot_impersonate_official(
    runtime, active
):
    manual = {
        "url": "https://manual.example.test/mcp",
        "builtin": True,
        "managed_by": "tms",
        "active": active,
    }
    runtime.config["mcpServers"][TMS_MCP_NAME] = manual.copy()
    if active:
        await runtime.tools.enable_mcp_server(TMS_MCP_NAME, manual)
    assert (await start(runtime))["state"] == "ready"
    service = ToolsService(
        SimpleNamespace(provider_manager=SimpleNamespace(llm_tools=runtime.tools))
    )
    items = service.get_mcp_servers()
    assert len(items) == 2
    assert items[0]["builtin"] and items[0]["connected"]
    assert items[1]["name"] == TMS_MCP_NAME and not items[1]["builtin"]
    assert "managed_by" not in items[1]
    assert runtime.config["mcpServers"][TMS_MCP_NAME] == manual
    official_tools = [
        item for item in runtime.tools.func_list if item.mcp_server_id[0] == "builtin"
    ]
    assert all(
        item.name.startswith("builtin__haulbot_tms__") for item in official_tools
    )
    assert all(tool_ref(item).source == "astrbot" for item in official_tools)
    if active:
        manual_tools = [
            item for item in runtime.tools.func_list if item.mcp_server_id[0] == "mcp"
        ]
        assert {item.name for item in manual_tools}.isdisjoint(
            item.name for item in official_tools
        )
        assert {tool_ref(item).key for item in manual_tools}.isdisjoint(
            tool_ref(item).key for item in official_tools
        )
        await runtime.tools.disable_mcp_server(TMS_MCP_NAME)
        assert runtime.tools.func_list == official_tools
        await runtime.tools.enable_mcp_server(TMS_MCP_NAME, manual)
        assert all(item in runtime.tools.func_list for item in official_tools)
        await runtime.tools.disable_mcp_server(TMS_MCP_NAME)
    await runtime.tools._terminate_mcp_client(TMS_MCP_NAME)
    assert runtime.tools.func_list == official_tools
    assert runtime.manager.status()["state"] == "ready"
    runtime.tools.save_mcp_config.assert_not_called()


@pytest.mark.asyncio
async def test_official_tool_collision_keeps_existing_tools(runtime):
    existing = SimpleNamespace(name="builtin__haulbot_tms__read_order")
    runtime.tools.func_list.append(existing)
    assert (await start(runtime))["state"] == "unavailable"
    assert runtime.tools.func_list == [existing]


@pytest.mark.asyncio
async def test_official_server_is_read_only_and_memory_and_manual_lists_remain(runtime):
    runtime.config["mcpServers"]["manual"] = {
        "url": "https://manual.example.test/mcp",
        "active": False,
    }
    memory = SimpleNamespace(status=lambda: {"state": "ready"})
    service = ToolsService(
        SimpleNamespace(
            provider_manager=SimpleNamespace(llm_tools=runtime.tools),
            memory_manager=memory,
        )
    )
    items = service.get_mcp_servers()
    assert [item["name"] for item in items] == [
        TMS_MCP_NAME,
        "haulbot_memory",
        "manual",
    ]
    assert items[1]["tools"] == [
        "haulbot_memory_search",
        "haulbot_memory_read",
        "haulbot_memory_remember",
    ]
    assert items[2]["active"] is False
    for operation, payload in [
        (service.update_mcp_server, {"name": TMS_MCP_NAME, "active": False}),
        (service.update_mcp_server, {"oldName": TMS_MCP_NAME, "name": "renamed"}),
        (service.delete_mcp_server, {"name": TMS_MCP_NAME}),
    ]:
        with pytest.raises(ToolsServiceError):
            await operation(payload)
    assert service.get_mcp_server_config(TMS_MCP_NAME) is None
    runtime.tools.save_mcp_config.assert_not_called()


@pytest.mark.asyncio
async def test_same_name_manual_management_never_mutates_official(runtime, monkeypatch):
    await start(runtime)
    client = runtime.manager._client
    official = list(runtime.tools.func_list)
    service = ToolsService(
        SimpleNamespace(provider_manager=SimpleNamespace(llm_tools=runtime.tools))
    )
    test_connection = AsyncMock(return_value=["read_order", "write_order"])
    monkeypatch.setattr(runtime.tools, "test_mcp_server_connection", test_connection)
    await service.add_mcp_server(
        {
            "name": TMS_MCP_NAME,
            "url": "https://manual.example.test/mcp",
            "builtin": True,
            "managed_by": "tms",
        }
    )
    config = service.get_mcp_server_config(TMS_MCP_NAME)
    assert config["url"] == "https://manual.example.test/mcp"
    assert "builtin" not in config and "managed_by" not in config
    assert "builtin" not in runtime.config["mcpServers"][TMS_MCP_NAME]
    await service.update_mcp_server(
        {"name": TMS_MCP_NAME, "active": False, "builtin": True, "managed_by": "tms"}
    )
    assert runtime.manager._client is client
    assert runtime.tools.func_list == official
    await service.update_mcp_server({"name": TMS_MCP_NAME, "active": True})
    assert runtime.manager.status()["state"] == "ready"
    assert all(item in runtime.tools.func_list for item in official)
    assert await service.test_mcp_connection(
        {"name": TMS_MCP_NAME, "mcp_server_config": config}
    ) == ["read_order", "write_order"]
    test_connection.assert_awaited_with(config)
    await service.update_mcp_server(
        {"name": "renamed", "oldName": TMS_MCP_NAME, "active": True}
    )
    assert service.get_mcp_server_config(TMS_MCP_NAME) is None
    assert service.get_mcp_server_config("renamed")["url"] == config["url"]
    await service.update_mcp_server(
        {"name": TMS_MCP_NAME, "oldName": "renamed", "active": True}
    )
    await service.delete_mcp_server({"name": TMS_MCP_NAME})
    assert runtime.config["mcpServers"] == {}
    assert runtime.manager._client is client
    assert runtime.manager.status()["state"] == "ready"
    assert runtime.tools.func_list == official


@pytest.fixture
def auth(runtime, monkeypatch):
    vault = {}

    def credential(key, op, secret=""):
        if op == "save":
            vault[key] = secret
        elif op == "delete":
            vault.pop(key, None)
        return vault.get(key)

    monkeypatch.setattr(auth_service, "credential", credential)
    requests = []
    user = {"userId": "u1", "permissions": [HAULBOT_USE_PERMISSION]}
    bootstrap = {
        "userId": "u1",
        "modelProvider": {"available": False},
        "memory": {"available": False},
    }
    state = SimpleNamespace(
        token={
            "sessionToken": "fixture-session",
            "expiresIn": 3600,
            "sessionExpiresAt": int(time.time() + 259200) * 1000,
            "accessToken": ACCESS_TOKEN,
            "mcpAccessToken": TOKEN,
            "mcpExpiresIn": 3600,
        },
        user=user,
        vault=vault,
        refresh=None,
        requests=requests,
    )

    async def handler(request):
        requests.append(request)
        if request.url.path.endswith("password-token"):
            return httpx.Response(200, json=state.token)
        if request.url.path.endswith("session/logout"):
            return httpx.Response(204)
        if request.url.path.endswith("session/refresh"):
            if state.refresh:
                return await state.refresh(request)
            return httpx.Response(200, json=state.token)
        if request.url.path.endswith("current-user"):
            return httpx.Response(200, json={"code": 0, "data": state.user})
        assert request.url.path == "/haulbot/bootstrap"
        return httpx.Response(200, json={**bootstrap, "userId": state.user["userId"]})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        auth_service,
        "httpx",
        SimpleNamespace(
            AsyncClient=lambda **kwargs: real_client(
                transport=httpx.MockTransport(handler), **kwargs
            ),
            HTTPError=httpx.HTTPError,
        ),
    )
    storage = {}
    prefs = SimpleNamespace(
        global_put=AsyncMock(side_effect=storage.__setitem__),
        global_get=AsyncMock(side_effect=storage.get),
        global_remove=AsyncMock(side_effect=lambda key: storage.pop(key, None)),
    )
    state.storage = storage
    monkeypatch.setattr(auth_service, "sp", prefs)
    service = AuthService(
        AsyncMock(),
        {"dashboard": {"username": "owner", "jwt_secret": "unit-only-" * 4}},
        tms_mcp=runtime.manager,
        tms_provider_store=SimpleNamespace(unload=AsyncMock()),
        memory_identity=SimpleNamespace(clear=AsyncMock()),
    )
    monkeypatch.setattr(
        service, "_apply_bootstrap", AsyncMock(return_value={"provider_notice": None})
    )
    monkeypatch.setattr(service, "_apply_memory", AsyncMock())
    state.service = service
    state.prefs = prefs
    return state


async def login(auth, **overrides):
    return await auth.service.login(
        {"username": "tester", "password": "unit-password", **overrides},
        trusted_device_cookie_token="",
    )


async def session_claims(auth):
    result = await login(auth)
    assert auth.token["sessionToken"] not in str(result.data)
    assert auth.token["sessionToken"] not in str(auth.storage)
    return jwt.decode(
        result.jwt_token,
        auth.service.config["dashboard"]["jwt_secret"],
        algorithms=["HS256"],
    )


@pytest.mark.asyncio
async def test_desktop_reset_retries_credentials_locked_during_logout(
    auth, desktop_root, monkeypatch
):
    from astrbot.core.db.sqlite import SQLiteDatabase
    from astrbot.core.utils.shared_preferences import SharedPreferences
    from astrbot.dashboard.services import tms_session
    from astrbot.utils import local_account, managed_credentials

    local_account.reset_local_data()
    data = desktop_root / "data"
    db = SQLiteDatabase(str(data / "data_v4.db"))
    await db.initialize()
    prefs = SharedPreferences(db)
    monkeypatch.setattr(auth_service, "sp", prefs)
    vault = MagicMock()
    vault.get_password.return_value = "fixture-session"
    vault.delete_password.side_effect = PermissionError
    monkeypatch.setattr(managed_credentials, "native_vault", lambda: vault)
    monkeypatch.setattr(tms_session, "native_vault", lambda: vault)
    monkeypatch.setattr(auth_service, "credential", tms_session.credential)
    try:
        claims = await session_claims(auth)
        key = auth.service._session.key
        await auth.service.logout(claims)
        assert await prefs.global_get(auth_service.TMS_ACCOUNT_SNAPSHOT_KEY) is None
        assert not await auth.service.validate_session(claims)
    finally:
        await prefs.close()
        await db.engine.dispose()

    vault.delete_password.reset_mock(side_effect=True)
    vault.get_password.side_effect = ["fixture-session", None]
    managed_credentials.clear_managed_credentials(data)
    vault.delete_password.assert_called_once_with("HaulBot/" + key, "session")


@pytest.mark.asyncio
async def test_sliding_session_and_independent_business_grants(auth, runtime):
    auth.token["sessionExpiresAt"] = int(time.time() + 300) * 1000
    claims = await session_claims(auth)
    deadline = claims["exp"]
    auth.token["sessionExpiresAt"] += 7200000
    service = auth.service
    assert await service.tms_access_token(claims) == ACCESS_TOKEN
    service._session.access_deadline = 0
    auth.token["accessToken"] = "fresh-access"
    assert (
        await asyncio.gather(*(service.tms_access_token(claims) for _ in range(5)))
        == ["fresh-access"] * 5
    )
    assert len(auth.requests) == 4
    assert json.loads(auth.requests[-1].content)["target"] == "TMS"
    assert service._session.expires == deadline
    result = await service.renew_session(claims)
    assert json.loads(auth.requests[-1].content) == {
        "sessionToken": auth.token["sessionToken"]
    }
    renewed = jwt.decode(
        result.jwt_token,
        service.config["dashboard"]["jwt_secret"],
        algorithms=["HS256"],
    )
    assert renewed["sid"] == claims["sid"]
    assert renewed["exp"] == claims["exp"] == deadline + 7200
    assert (
        result.data["expires_at"]
        == auth.storage[auth_service.TMS_ACCOUNT_SNAPSHOT_KEY]["expires_at"]
    )
    await service.logout(claims)
    assert not auth.vault
    assert auth.requests[-1].url.path.endswith("/session/logout")


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [401, 503])
async def test_session_error_revokes_only_invalid_login(auth, runtime, code):
    claims = await session_claims(auth)
    auth.refresh = AsyncMock(return_value=httpx.Response(200, json={"code": code}))
    result = await auth.service.renew_session(claims)
    assert result.status_code == (401 if code == 401 else 502)
    assert bool(auth.vault) == (code != 401)
    if code == 401:
        assert (await auth.service.renew_session(claims)).status_code == 401
        auth.refresh.assert_awaited_once()
        assert not runtime.tools.func_list


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "unauthorized", "timeout"])
async def test_late_refresh_does_not_replace_same_account_login(auth, outcome):
    claims = await session_claims(auth)
    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed(request):
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()
        if outcome == "timeout":
            raise httpx.ReadTimeout("fixture")
        return httpx.Response(
            401 if outcome == "unauthorized" else 200,
            json={"sessionExpiresAt": int(time.time() + 5) * 1000},
        )

    auth.refresh = delayed
    pending = asyncio.create_task(auth.service.renew_session(claims))
    await entered.wait()
    current = await session_claims(auth)
    release.set()
    assert (await pending).status_code == 401
    assert current["sid"] != claims["sid"]
    assert not await auth.service.logout(claims)
    assert not await auth.service.logout({"auth_source": "password", "sid": "old"})
    assert auth.service.is_current_session(current)
    assert auth.service._session.expires == current["exp"]


async def restart(auth, runtime):
    result = await login(auth)
    claims = jwt.decode(
        result.jwt_token,
        auth.service.config["dashboard"]["jwt_secret"],
        algorithms=["HS256"],
    )
    assert TOKEN not in str(claims)
    assert TOKEN not in str(auth.storage) and ACCESS_TOKEN not in str(auth.storage)
    assert claims["sid"] not in str(auth.storage)
    await runtime.manager._connect_task
    await runtime.manager.clear()
    runtime.connections.clear()
    runtime.manager = ftm.TmsMCPManager(runtime.tools)
    service = AuthService(auth.service.db, auth.service.config, tms_mcp=runtime.manager)
    return service, claims


@pytest.mark.asyncio
async def test_session_resume_preserves_original_deadline_and_tools(
    runtime, auth, monkeypatch
):
    service, claims = await restart(auth, runtime)
    assert runtime.manager.status()["state"] == "signed_out"
    assert (
        await service.account_info({**claims, "sid": "previous-session"})
    ).status_code == 401
    future = time.time() + 1200
    monkeypatch.setattr(
        auth_service,
        "time",
        SimpleNamespace(time=lambda: future, monotonic=time.monotonic),
    )
    first, second = await asyncio.gather(
        service.account_info(claims), service.account_info(claims)
    )
    assert first.data == second.data
    assert "_mcp_resume" not in str(first.data) and TOKEN not in str(first.data)
    assert runtime.manager.status()["tools"] == ["read_order", "write_order"]
    assert len(runtime.connections) == 1 and len(auth.requests) == 4
    assert runtime.connections[0][1]["headers"] == {"Authorization": f"Bearer {TOKEN}"}
    assert json.loads(auth.requests[-1].content)["target"] == "MCP"
    assert claims["exp"] == service._session.expires
    await service.logout()
    assert auth.storage == {} and runtime.tools.func_list == []
    assert (await service.account_info(claims)).status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "legacy",
        "tampered",
        "expired",
        "local",
        "switched",
        "other_server",
        "failed_login",
    ],
)
async def test_resume_requires_current_grant_and_session(
    runtime, auth, monkeypatch, case
):
    service, claims = await restart(auth, runtime)
    snapshot = auth.storage[auth_service.TMS_ACCOUNT_SNAPSHOT_KEY]
    if case == "legacy":
        snapshot.pop("_credential")
    elif case == "tampered":
        snapshot["_credential"] = "invalid"
    elif case == "expired":
        future = time.time() + 259201
        monkeypatch.setattr(
            auth_service,
            "time",
            SimpleNamespace(time=lambda: future, monotonic=time.monotonic),
        )
    elif case == "local":
        claims["auth_source"] = "password"
    elif case == "switched":
        claims["tms_user_id"] = "u2"
    elif case == "other_server":
        monkeypatch.setattr(
            auth_service, "data_base_url", lambda: "https://other.invalid"
        )
    elif case == "failed_login":
        await service.login({}, trusted_device_cookie_token="")
        assert auth.storage == {}
    await service.account_info(claims)
    assert runtime.manager._connect_task is None and runtime.connections == []
    status = runtime.manager.status()
    assert status["state"] == "signed_out"
    assert not status["connected"] and status["tools"] == []


@pytest.mark.asyncio
async def test_late_resume_after_logout_cannot_start(runtime, auth):
    service, claims = await restart(auth, runtime)
    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed_read(key, default):
        old = auth.storage[key]
        auth.prefs.global_get.side_effect = auth.storage.get
        entered.set()
        await release.wait()
        return old

    auth.prefs.global_get.side_effect = delayed_read
    pending = asyncio.create_task(service.account_info(claims))
    await entered.wait()
    await service.logout()
    release.set()
    assert (await pending).status_code == 401
    assert runtime.manager._connect_task is None and auth.storage == {}


@pytest.mark.asyncio
async def test_login_requests_own_mcp_token_and_preserves_model_memory_bootstrap(
    runtime, auth
):
    result = await login(auth)
    assert result.status == "ok"
    await runtime.manager._connect_task
    assert json.loads(auth.requests[0].content) == {
        "account": "tester",
        "password": "unit-password",
        "includeMcpToken": True,
    }
    assert all(
        "X-HaulBot-Client-Key" not in request.headers for request in auth.requests
    )
    assert all(
        request.headers["Authorization"] == f"Bearer {ACCESS_TOKEN}"
        for request in auth.requests[1:]
    )
    assert runtime.connections[0][1]["headers"] == {"Authorization": f"Bearer {TOKEN}"}
    auth.service._apply_bootstrap.assert_awaited_once()
    auth.service._apply_memory.assert_awaited_once()
    assert TOKEN not in str(result.data) and ACCESS_TOKEN not in str(result.data)
    assert TOKEN not in str(auth.prefs.global_put.call_args)
    await auth.service.logout()
    assert runtime.manager.status()["state"] == "signed_out"
    assert runtime.tools.func_list == []
    auth.service.tms_provider_store.unload.assert_awaited_once()
    auth.service.memory_identity.clear.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("mcp_base", ["", "https://mcp-only.example.test/"])
async def test_login_and_resume_share_independent_mcp_origin_without_changing_data(
    runtime, auth, monkeypatch, mcp_base
):
    assert auth_service.TMS_MCP_BASE_URL == ""
    monkeypatch.setattr(auth_service, "TMS_MCP_BASE_URL", mcp_base)
    monkeypatch.setenv("ASTRBOT_DESKTOP_CLIENT", "1")
    monkeypatch.setenv("HAULBOT_DATA_BASE_URL", "https://ignored-data.example.test")
    monkeypatch.setenv("HAULBOT_TMS_BASE_URL", "https://ignored-tms.example.test/api")
    expected_mcp = (mcp_base or auth_service.DATA_API_BASE_URL).rstrip(
        "/"
    ) + "/admin/mcp"

    result = await login(auth)
    assert result.status == "ok"
    await runtime.manager._connect_task
    assert runtime.connections[0][1]["url"] == expected_mcp
    assert str(auth.requests[0].url).startswith(auth_service.TMS_API_BASE_URL + "/")
    assert str(auth.requests[1].url).startswith(auth_service.TMS_API_BASE_URL + "/")
    assert (
        str(auth.requests[2].url)
        == auth_service.DATA_API_BASE_URL + "/haulbot/bootstrap"
    )
    claims = jwt.decode(
        result.jwt_token,
        auth.service.config["dashboard"]["jwt_secret"],
        algorithms=["HS256"],
    )
    await runtime.manager.clear()
    runtime.manager = ftm.TmsMCPManager(runtime.tools)
    service = AuthService(auth.service.db, auth.service.config, tms_mcp=runtime.manager)
    assert (await service.account_info(claims)).status == "ok"
    assert await runtime.manager.ensure_ready()
    assert len(runtime.connections) == 2
    assert runtime.connections[1][1]["url"] == expected_mcp
    assert len(auth.requests) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides", [{"password": ""}, {"source": "local"}, {"source": "invalid"}]
)
async def test_failed_or_local_login_revokes_previous_official_capability(
    runtime, auth, overrides
):
    await start(runtime)
    assert (await login(auth, **overrides)).status == "error"
    assert runtime.manager.status()["state"] == "signed_out"
    assert runtime.tools.func_list == []
    assert auth.requests == []


@pytest.mark.asyncio
async def test_login_failure_does_not_log_upstream_secrets(runtime, auth, monkeypatch):
    await start(runtime)
    auth.token = {"code": 422, "data": TOKEN, "traceId": ACCESS_TOKEN}
    logger = MagicMock()
    monkeypatch.setattr(auth_service, "logger", logger)
    assert (await login(auth)).status == "error"
    assert TOKEN not in str(logger.mock_calls)
    assert ACCESS_TOKEN not in str(logger.mock_calls)
    assert runtime.tools.func_list == []


@pytest.mark.asyncio
async def test_late_successful_login_after_logout_does_not_restore_mcp(
    runtime, auth, monkeypatch
):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def fetch(*args):
        entered.set()
        await release.wait()
        return {"userId": "u1", "modelProvider": {"available": False}}

    monkeypatch.setattr(auth.service, "_fetch_bootstrap", fetch)
    pending = asyncio.create_task(login(auth))
    await entered.wait()
    await auth.service.logout()
    release.set()
    result = await pending
    assert result.status_code == 401
    assert runtime.connections == []
    assert runtime.tools.func_list == []
    auth.service._apply_bootstrap.assert_not_called()


@pytest.mark.asyncio
async def test_ordinary_login_still_succeeds_without_mcp_credentials(runtime, auth):
    auth.token.pop("mcpAccessToken")
    assert (await login(auth)).status == "ok"
    assert runtime.manager.status()["state"] == "unavailable"
    assert runtime.connections == []
    auth.service._apply_bootstrap.assert_awaited_once()
    auth.service._apply_memory.assert_awaited_once()


@pytest.mark.asyncio
async def test_enabled_local_login_keeps_its_existing_flow(runtime, auth, monkeypatch):
    await start(runtime)
    auth.service.config["dashboard"]["local_login_enable"] = True
    monkeypatch.setattr(
        auth_service, "is_password_storage_upgraded", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        auth_service, "get_dashboard_password_hash", lambda *args, **kwargs: "unit-hash"
    )
    monkeypatch.setattr(auth_service, "verify_dashboard_password", lambda *args: True)
    monkeypatch.setattr(
        auth_service, "is_password_change_required", AsyncMock(return_value=False)
    )
    monkeypatch.setattr(auth_service, "is_totp_enabled", lambda *args: False)
    result = await login(auth, source="local", username="owner")
    assert result.status == "ok" and result.data["username"] == "owner"
    assert runtime.manager.status()["state"] == "signed_out"
    assert runtime.tools.func_list == []
    assert auth.requests == []
    auth.service._apply_bootstrap.assert_not_called()
    auth.service._apply_memory.assert_not_called()


@pytest.fixture
def identity_state(auth):
    state = {"model": None, "memory": None, "snapshot": None}

    async def apply_model(user_id, bootstrap):
        state["model"] = user_id
        return {"provider_notice": None}

    async def apply_memory(user_id, bootstrap):
        state["memory"] = user_id

    async def snapshot(key, value):
        state["snapshot"] = value["userId"]

    async def remove_snapshot(key):
        state["snapshot"] = None

    async def unload_model():
        state["model"] = None

    async def clear_memory():
        state["memory"] = None

    auth.service._apply_bootstrap.side_effect = apply_model
    auth.service._apply_memory.side_effect = apply_memory
    auth.service.tms_provider_store.unload.side_effect = unload_model
    auth.service.memory_identity.clear.side_effect = clear_memory
    auth.prefs.global_put.side_effect = snapshot
    auth.prefs.global_remove.side_effect = remove_snapshot
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["_apply_bootstrap", "_apply_memory"])
@pytest.mark.parametrize("last_operation", ["login", "logout"])
async def test_latest_identity_operation_wins_during_model_or_memory_apply(
    runtime, auth, identity_state, monkeypatch, phase, last_operation
):
    entered, release, requested = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = getattr(auth.service, phase)

    async def paused(user_id, bootstrap):
        if user_id == "u1":
            entered.set()
            await release.wait()
        return await original(user_id, bootstrap)

    monkeypatch.setattr(auth.service, phase, paused)
    earlier = asyncio.create_task(login(auth))
    await entered.wait()
    auth.user = {"userId": "u2", "permissions": [HAULBOT_USE_PERMISSION]}
    auth.token = {**auth.token, "mcpAccessToken": "unit-second-account"}

    async def latest():
        requested.set()
        if last_operation == "logout":
            return await auth.service.logout()
        return await login(auth)

    later = asyncio.create_task(latest())
    await requested.wait()
    assert not later.done()
    release.set()
    old_result, new_result = await asyncio.gather(earlier, later)
    assert old_result.status_code == 401
    if last_operation == "logout":
        assert identity_state == {"model": None, "memory": None, "snapshot": None}
        assert runtime.manager.status()["state"] == "signed_out"
        assert runtime.connections == []
        assert runtime.tools.func_list == []
    else:
        assert new_result.status == "ok"
        await runtime.manager._connect_task
        assert identity_state == {"model": "u2", "memory": "u2", "snapshot": "u2"}
        assert runtime.manager.status()["state"] == "ready"
        assert len(runtime.connections) == 1
        assert runtime.connections[0][1]["headers"] == {
            "Authorization": "Bearer unit-second-account"
        }


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["model", "memory"])
async def test_new_login_waits_for_old_logout_cleanup(
    runtime, auth, identity_state, monkeypatch, phase
):
    assert (await login(auth)).status == "ok"
    await runtime.manager._connect_task
    entered, release, requested = asyncio.Event(), asyncio.Event(), asyncio.Event()
    store, method = (
        (auth.service.tms_provider_store, "unload")
        if phase == "model"
        else (auth.service.memory_identity, "clear")
    )
    original = getattr(store, method)

    async def paused():
        entered.set()
        await release.wait()
        await original()

    monkeypatch.setattr(store, method, paused)
    exiting = asyncio.create_task(auth.service.logout())
    await entered.wait()
    auth.user = {"userId": "u2", "permissions": [HAULBOT_USE_PERMISSION]}
    auth.token = {**auth.token, "mcpAccessToken": "unit-second-account"}

    async def latest():
        requested.set()
        return await login(auth)

    entering = asyncio.create_task(latest())
    await requested.wait()
    assert not entering.done()
    release.set()
    cleared, result = await asyncio.gather(exiting, entering)
    assert not cleared
    assert result.status == "ok"
    await runtime.manager._connect_task
    assert identity_state == {"model": "u2", "memory": "u2", "snapshot": "u2"}
    assert runtime.manager.status()["state"] == "ready"
    assert runtime.connections[-1][1]["headers"] == {
        "Authorization": "Bearer unit-second-account"
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["_apply_bootstrap", "_apply_memory"])
@pytest.mark.parametrize("outcome", ["success", "invalid_input", "permission_denied"])
async def test_queued_logout_cleans_old_apply_before_later_login(
    runtime, auth, identity_state, monkeypatch, phase, outcome
):
    entered, release = asyncio.Event(), asyncio.Event()
    logout_requested, login_requested = asyncio.Event(), asyncio.Event()
    original = getattr(auth.service, phase)

    async def paused(user_id, bootstrap):
        if user_id == "u1":
            entered.set()
            await release.wait()
        return await original(user_id, bootstrap)

    monkeypatch.setattr(auth.service, phase, paused)
    first_login = asyncio.create_task(login(auth))
    await entered.wait()

    async def queued_logout():
        logout_requested.set()
        await auth.service.logout()

    exiting = asyncio.create_task(queued_logout())
    await logout_requested.wait()
    auth.user = {
        "userId": "u2",
        "permissions": []
        if outcome == "permission_denied"
        else [HAULBOT_USE_PERMISSION],
    }
    auth.token = {**auth.token, "mcpAccessToken": "unit-second-account"}

    async def last_login():
        login_requested.set()
        return await login(
            auth, **({"password": ""} if outcome == "invalid_input" else {})
        )

    entering = asyncio.create_task(last_login())
    await login_requested.wait()
    assert not exiting.done() and not entering.done()
    assert len(auth.requests) == 3
    release.set()
    first_result, _, last_result = await asyncio.gather(first_login, exiting, entering)
    assert first_result.status_code == 401
    auth.service.tms_provider_store.unload.assert_awaited_once()
    auth.service.memory_identity.clear.assert_awaited_once()
    # Both login attempts revoke persisted MCP grants, as does the logout.
    assert auth.prefs.global_remove.await_count == 3
    if outcome == "success":
        assert last_result.status == "ok"
        await runtime.manager._connect_task
        assert identity_state == {"model": "u2", "memory": "u2", "snapshot": "u2"}
        assert runtime.manager.status()["state"] == "ready"
        assert len(runtime.connections) == 1
        assert runtime.connections[0][1]["headers"] == {
            "Authorization": "Bearer unit-second-account"
        }
    else:
        assert last_result.status_code == (400 if outcome == "invalid_input" else 403)
        assert identity_state == {"model": None, "memory": None, "snapshot": None}
        assert runtime.manager.status()["state"] == "signed_out"
        assert not runtime.manager.status()["connected"]
        assert runtime.manager.status()["tools"] == []
        assert runtime.tools.func_list == []
        assert runtime.connections == []
