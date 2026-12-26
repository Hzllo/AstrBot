"""Exercise the product loader, settings bridge and a signed-in chat turn."""

import asyncio
import importlib
import json
import re
import sys
import time
import zipfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import jwt
import pytest
from test_fastapi_v1_dashboard import JWT_SECRET
from test_plugin_manager import _clear_star_runtime_state

from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
from astrbot.core.platform.sources.webchat.webchat_adapter import WebChatAdapter
from astrbot.core.provider import func_tool_manager
from astrbot.core.provider.register import llm_tools
from astrbot.core.resource_settings import (
    resolve_tools,
    selected_members,
    tool_ref,
    update_setting,
)
from astrbot.core.skills import skill_manager
from astrbot.core.star import star_manager
from astrbot.core.utils import plugin_kv_store
from astrbot.dashboard import server

pytest_plugins = ("test_plugin_manager", "test_fastapi_v1_dashboard")

NAME = "haulbot_kunyun"
MODULE = "astrbot.builtin_stars." + NAME
BASE = "/api/v1/plugins/extensions/" + NAME + "/"


@pytest.fixture
def asgi_app(fake_core_lifecycle, fake_db, monkeypatch):
    fake_core_lifecycle.astrbot_config["dashboard"]["jwt_secret"] = JWT_SECRET
    monkeypatch.setattr(server, "APP", None, raising=False)
    return server.AstrBotDashboard(
        fake_core_lifecycle, fake_db, asyncio.Event()
    ).asgi_app


@pytest.fixture
def plugin_zip(tmp_path):
    path = tmp_path / "kunyun.zip"
    root = Path(__file__).parents[1] / "astrbot" / "builtin_stars" / NAME
    with zipfile.ZipFile(path, "w") as archive:
        for file in root.rglob("*"):
            if file.is_file() and "__pycache__" not in file.parts:
                archive.write(file, file.relative_to(root))
    return path


@pytest.mark.asyncio
async def test_builtin_settings_and_chat(
    plugin_zip,
    plugin_manager_pm,
    resource_preferences,
    mock_context,
    asgi_client,
    asgi_app,
    fake_core_lifecycle,
    fake_db,
    monkeypatch,
):
    pm = plugin_manager_pm
    monkeypatch.setattr(pm, "context", mock_context)
    monkeypatch.setattr(mock_context, "registered_web_apis", [])
    monkeypatch.setattr(star_manager, "sync_command_configs", AsyncMock())
    monkeypatch.setattr(skill_manager, "sp", resource_preferences)
    monkeypatch.setattr(plugin_kv_store, "sp", resource_preferences)
    monkeypatch.setattr(func_tool_manager, "sp", resource_preferences)
    monkeypatch.setattr(llm_tools, "func_list", [])
    monkeypatch.delitem(sys.modules, MODULE + ".main", raising=False)
    _clear_star_runtime_state()
    try:
        assert await pm.load(specified_dir_name=NAME) == (True, None)
        meta = mock_context.get_registered_star(NAME)
        assert meta.reserved and meta.activated
        assert [view.name for view in meta.views] == ["settings"]
        skills = skill_manager.SkillManager().list_skills(active_only=True)
        skill = next(s for s in skills if s.name == "kunyun")
        assert skill.preset and skill.readonly and skill.plugin_name == NAME
        with pytest.raises(ValueError):
            await pm.turn_off_plugin(NAME)
        with pytest.raises(Exception, match="保留插件"):
            await pm.uninstall_plugin(NAME)
        with pytest.raises(Exception, match="保留插件"):
            await pm.install_plugin_from_file(str(plugin_zip))
        assert not (Path(pm.plugin_store_path) / NAME).exists()
        tool = llm_tools.get_func("kunyun_query")
        assert tool and tool.active and len(llm_tools.func_list) == 1
        props = tool.parameters["properties"]
        assert set(props) == {"action", "filters", "page", "page_size", "fields"}
        assert props["filters"]["type"] == "object"
        assert props["fields"]["items"] == {"type": "string"}

        fake_core_lifecycle.star_context = mock_context
        asgi_app.state.services.plugin_pages.plugin_manager = pm
        assert len(mock_context.registered_web_apis) == 3
        fake_db.add_api_key("abk_offline", scopes=["plugin"])
        response = await asgi_client.get(
            BASE + "status", headers={"X-API-Key": "abk_offline"}
        )
        assert response.status_code == 403
        assert (await asgi_client.get(BASE + "status")).status_code == 401
        exp = int(time.time()) + 600
        claims = {"exp": exp, "username": "tester", "auth_source": "password"}
        headers = {
            "Authorization": "Bearer "
            + jwt.encode(claims, JWT_SECRET, algorithm="HS256")
        }
        view = await asgi_client.get(
            f"/api/v1/plugins/{NAME}/views/settings", headers=headers
        )
        assert view.status_code == 200
        assert view.json()["status"] == "ok", view.json().get("message")
        path = view.json()["data"]["content_path"]
        page = await asgi_client.get(path)
        assert page.status_code == 200
        assert 'type="password"' in page.text
        for asset in ("settings.css", "settings.js"):
            assert f"./{asset}" in page.text
            response = await asgi_client.get(path.split("?")[0] + asset)
            assert response.status_code == 200
            assert response.headers["access-control-allow-origin"] == "*"
        bridge = re.search(r'src="(/api/plugin/page/bridge-sdk.js[^"]*)"', page.text)
        assert bridge
        sdk = await asgi_client.get(bridge[1])
        assert sdk.status_code == 200
        initial = json.loads(
            sdk.text.rsplit("__setInitialContext(", 1)[1].split(");")[0]
        )
        for lang in ("zh-CN", "en-US", "ja-JP", "ru-RU"):
            texts = initial["i18n"][lang]["views"]["settings"]
            assert texts["account"] and texts["password"] and texts["save"]
        adapter = WebChatAdapter({"id": "webchat"}, {}, asyncio.Queue())

        async def chat_event(**extra):
            payload = {"message_id": "msg-1", "_chatui_origin": True, **extra}
            return adapter.create_event(
                await adapter.convert_message((claims["username"], "session", payload))
            )

        event = await chat_event()
        plugin = meta.star_cls
        credentials = importlib.import_module(MODULE + ".accounts")
        upstream = importlib.import_module(MODULE + ".client")
        vault = {}
        calls = []

        def store(name, op, value=""):
            if op == "save":
                vault[name] = value
            elif op == "delete":
                vault.pop(name, None)
            else:
                return vault.get(name)

        def handler(req):
            path = req.url.path
            calls.append(path)
            if path == "/config.json":
                return httpx.Response(200, json={"ApiUrl": upstream.API})
            if path == "/pp-api/system/auth/login":
                data = {"accessToken": "mock", "expiresTime": exp}
            elif path == upstream.MENU:
                data = [{"id": "1", "path": "oversea/overseas-order-manage"}]
            elif path == upstream.WAREHOUSES:
                data = []
            else:
                assert req.headers["Authorization"] == "Bearer mock"
                assert req.url.host == "api.kunyun.link-trans.com"
                assert path == "/admin-api/oms/oversea-order/page-list"
                assert json.loads(req.content)["containerNos"] == "BOX"
                data = {
                    "list": [{"containerNo": "BOX", "orderNumber": "WORK"}],
                    "total": 1,
                }
            return httpx.Response(200, json={"code": 0, "data": data})

        def factory():
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))

        monkeypatch.setattr(credentials, "_vault", store)
        monkeypatch.setattr(credentials, "http_client", factory)
        status = await asgi_client.get(BASE + "status", headers=headers)
        assert status.status_code == 200, status.text
        assert status.headers["cache-control"] == "no-store"
        assert not status.json()["account"] and not calls
        body = {
            "revision": status.json()["revision"],
            "account": "example",
            "password": "offline-input",
        }
        denied = await asgi_client.post(
            BASE + "configure", json={**body, "user": "other"}, headers=headers
        )
        assert denied.status_code == 400 and not calls
        configured = await asgi_client.post(
            BASE + "configure", json=body, headers=headers
        )
        assert configured.status_code == 200, configured.text
        assert (
            "offline-input" not in configured.text
            and configured.json()["account"] == "e***le"
        )
        assert len(vault) == 1 and len(calls) == 4
        current = {"revision": configured.json()["revision"]}
        for bad_headers in (
            {"X-API-Key": "abk_offline"},
            {
                "Authorization": "Bearer "
                + jwt.encode({**claims, "exp": 1}, JWT_SECRET, algorithm="HS256")
            },
        ):
            assert (
                await asgi_client.post(
                    BASE + "clear", json=current, headers=bad_headers
                )
            ).status_code in (401, 403)
        assert len(vault) == 1 and len(calls) == 4
        args = {
            "action": "O11",
            "filters": {"containerNos": "BOX"},
            "fields": ["orderNumber"],
        }
        other = await chat_event(_bot_umo="other:FriendMessage:private")
        ref = tool_ref(tool)
        assert ref.source == "plugin" and ref.source_id == meta.plugin_id
        selected = [
            {
                "kind": "tool",
                "source": "plugin",
                "source_id": meta.plugin_id,
                "items": [tool.name],
            }
        ]
        assert resolve_tools([], llm_tools.get_registered_tools()) == []
        assert (
            resolve_tools(
                [dict(selected[0], items=[])], llm_tools.get_registered_tools()
            )
            == []
        )
        skills_group = {
            "kind": "skill",
            "source": "plugin",
            "source_id": meta.plugin_id,
            "items": None,
        }
        assert list(
            selected_members([skills_group], "skill", [skill.resource_ref])
        ) == [skill.resource_ref]
        assert list(selected_members([], "skill", [skill.resource_ref])) == []

        async def run(event):
            run_context = SimpleNamespace(
                context=SimpleNamespace(event=event), tool_call_timeout=5
            )
            (chosen,) = resolve_tools(selected, llm_tools.get_registered_tools())
            replies = [
                r
                async for r in FunctionToolExecutor.execute(chosen, run_context, **args)
            ]
            assert len(replies) == 1
            return replies[0].content[0].text

        await update_setting(ref, permission="admin")
        assert "Permission denied" in await run(other)
        assert len(calls) == 4
        event.role = "admin"
        assert json.loads(await run(event))["rows"] == [{"orderNumber": "WORK"}]
        await update_setting(ref, permission="member")
        assert json.loads(await run(other))["source"]["system"] == "鲲运实时"
        assert len(calls) == 6
        assert (
            await asgi_client.post(
                BASE + "clear", json={"revision": body["revision"]}, headers=headers
            )
        ).status_code == 403
        assert len(vault) == 1
        assert await pm.reload(NAME) == (True, None)
        assert plugin.accounts.closed and len(mock_context.registered_web_apis) == 3
        assert len(llm_tools.func_list) == 1 and llm_tools.get_func("kunyun_query")
        assert len(calls) == 6
        credentials = importlib.import_module(MODULE + ".accounts")
        monkeypatch.setattr(credentials, "_vault", store)
        monkeypatch.setattr(credentials, "http_client", factory)
        assert json.loads(await run(other))["rows"] == [{"orderNumber": "WORK"}]
        assert len(calls) == 11
        refreshed = await asgi_client.get(BASE + "status", headers=headers)
        assert refreshed.json()["account"] == "e***le"
        gone = await asgi_client.post(
            BASE + "clear",
            json={"revision": refreshed.json()["revision"]},
            headers=headers,
        )
        assert gone.status_code == 200 and not vault and not gone.json()["account"]
        assert "账号配置" in json.loads(await run(other))["error"]
        assert len(calls) == 11
    finally:
        if meta := mock_context.get_registered_star(NAME):
            await meta.star_cls.terminate()
        _clear_star_runtime_state()


@pytest.mark.asyncio
async def test_standard_archive_install_and_reload_without_builtin(
    plugin_manager_pm,
    resource_preferences,
    mock_context,
    monkeypatch,
    plugin_zip,
    tmp_path,
):
    pm = plugin_manager_pm
    monkeypatch.setattr(pm, "context", mock_context)
    monkeypatch.setattr(pm, "reserved_plugin_path", str(tmp_path / "empty"))
    monkeypatch.setattr(mock_context, "registered_web_apis", [])
    monkeypatch.setattr(star_manager, "sync_command_configs", AsyncMock())
    monkeypatch.setattr(skill_manager, "sp", resource_preferences)
    monkeypatch.setattr(plugin_kv_store, "sp", resource_preferences)
    monkeypatch.setattr(func_tool_manager, "sp", resource_preferences)
    monkeypatch.setattr(llm_tools, "func_list", [])
    root = Path(pm.plugin_store_path)
    data, plugins = ModuleType("data"), ModuleType("data.plugins")
    data.__path__ = [str(root.parent)]
    plugins.__path__ = [str(root)]
    data.plugins = plugins
    monkeypatch.setitem(sys.modules, "data", data)
    monkeypatch.setitem(sys.modules, "data.plugins", plugins)
    _clear_star_runtime_state()
    try:
        await pm.install_plugin_from_file(str(plugin_zip))
        meta = mock_context.get_registered_star(NAME)
        assert not meta.reserved and meta.activated
        assert (root / NAME / ".astrbot-plugin/i18n/zh-CN.json").is_file()
        assert (root / NAME / "skills/kunyun/SKILL.md").is_file()
        assert await pm.reload(NAME) == (True, None)
        assert len(llm_tools.func_list) == 1
        assert len(mock_context.registered_web_apis) == 3
    finally:
        if meta := mock_context.get_registered_star(NAME):
            await meta.star_cls.terminate()
        _clear_star_runtime_state()
        for key in list(sys.modules):
            if key.startswith("data.plugins." + NAME):
                sys.modules.pop(key)
