"""Exercise the product loader, native configuration dialog and a signed-in chat turn."""

import asyncio
import importlib
import json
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
from astrbot.dashboard import server

pytest_plugins = ("test_plugin_manager", "test_fastapi_v1_dashboard")

NAME = "haulbot_kunyun"
MODULE = "astrbot.builtin_stars." + NAME
CONFIG = "/api/v1/plugins/config"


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
    tmp_path,
    fake_core_lifecycle,
    fake_db,
    monkeypatch,
):
    pm = plugin_manager_pm
    monkeypatch.setattr(pm, "plugin_config_path", str(tmp_path / "config"))
    monkeypatch.setattr(pm, "context", mock_context)
    monkeypatch.setattr(mock_context, "registered_web_apis", [])
    monkeypatch.setattr(star_manager, "sync_command_configs", AsyncMock())
    monkeypatch.setattr(skill_manager, "sp", resource_preferences)
    monkeypatch.setattr(func_tool_manager, "sp", resource_preferences)
    monkeypatch.setattr(llm_tools, "func_list", [])
    monkeypatch.delitem(sys.modules, MODULE + ".main", raising=False)
    _clear_star_runtime_state()
    try:
        assert await pm.load(specified_dir_name=NAME) == (True, None)
        meta = mock_context.get_registered_star(NAME)
        assert meta.reserved and meta.activated
        assert meta.display_name == "外部系统连接器"
        assert not meta.views and not mock_context.registered_web_apis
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
        fake_core_lifecycle.plugin_manager = pm
        fake_db.add_api_key("abk_offline", scopes=["chat"])
        params = {"plugin_id": NAME}
        assert (await asgi_client.get(CONFIG, params=params)).status_code == 401
        response = await asgi_client.get(
            CONFIG, params=params, headers={"X-API-Key": "abk_offline"}
        )
        assert response.status_code == 403
        exp = int(time.time()) + 600
        claims = {"exp": exp, "username": "tester", "auth_source": "password"}
        headers = {
            "Authorization": "Bearer "
            + jwt.encode(claims, JWT_SECRET, algorithm="HS256")
        }

        async def form():
            response = await asgi_client.get(CONFIG, params=params, headers=headers)
            assert response.status_code == 200
            assert "offline-input" not in response.text
            return response.json()["data"]

        async def save(config, auth=headers):
            response = await asgi_client.put(
                CONFIG, json={**params, "config": config}, headers=auth
            )
            assert "offline-input" not in response.text
            return response

        initial = await form()
        schema = initial["metadata"][NAME]["items"]
        visible = [
            key for key, setting in schema.items() if not setting.get("invisible")
        ]
        assert visible == ["kunyun_account", "kunyun_password"]
        assert all(initial["config"][key] == "" for key in visible)
        assert schema["kunyun_password"]["secret"] is True
        assert initial["i18n"]["zh-CN"]["metadata"]["display_name"] == "外部系统连接器"
        for lang in ("zh-CN", "en-US", "ja-JP", "ru-RU"):
            labels = initial["i18n"][lang]
            assert "views" not in labels
            assert (
                labels["config"][NAME]["description"]
                == labels["metadata"]["display_name"]
            )
            for key in visible:
                assert labels["config"][key]["description"]
                assert labels["config"][key]["hint"]

        adapter = WebChatAdapter({"id": "webchat"}, {}, asyncio.Queue())

        async def chat_event(**extra):
            payload = {"message_id": "msg-1", "_chatui_origin": True, **extra}
            return adapter.create_event(
                await adapter.convert_message((claims["username"], "session", payload))
            )

        event = await chat_event()
        plugin = meta.star_cls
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

        def mock_services():
            module = importlib.import_module(MODULE + ".accounts")
            monkeypatch.setattr(module, "_vault", store)
            monkeypatch.setattr(module, "http_client", factory)

        mock_services()
        body = {
            **initial["config"],
            "kunyun_account": "example",
            "kunyun_password": "offline-input",
        }
        assert (await save(body, {"X-API-Key": "abk_offline"})).status_code == 403
        denied = await save({**body, "user": "other"})
        assert denied.json()["status"] == "error" and not calls and not vault
        configured = await save(body)
        assert configured.json()["status"] == "ok", configured.text
        assert plugin.accounts.closed and not mock_context.registered_web_apis
        assert len(vault) == 1 and not calls
        mock_services()
        current = (await form())["config"]
        assert current["kunyun_account"] == "e***le" and not current["kunyun_password"]
        config_file = Path(pm.plugin_config_path) / f"{NAME}_config.json"
        assert json.loads(config_file.read_text(encoding="utf-8-sig")) == current
        assert "example" not in str(current) and "offline-input" not in str(current)
        assert (await save(initial["config"])).json()["status"] == "error"
        assert len(vault) == 1 and not calls
        tool = llm_tools.get_func("kunyun_query")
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
        assert not calls
        event.role = "admin"
        assert json.loads(await run(event))["rows"] == [{"orderNumber": "WORK"}]
        await update_setting(ref, permission="member")
        assert json.loads(await run(other))["source"]["system"] == "鲲运实时"
        assert len(calls) == 6
        assert await pm.reload(NAME) == (True, None)
        assert not mock_context.registered_web_apis
        assert len(llm_tools.func_list) == 1 and llm_tools.get_func("kunyun_query")
        assert len(calls) == 6
        mock_services()
        assert json.loads(await run(other))["rows"] == [{"orderNumber": "WORK"}]
        assert len(calls) == 11
        refreshed = (await form())["config"]
        assert refreshed == current
        gone = await save({**refreshed, "kunyun_account": "", "kunyun_password": ""})
        assert gone.json()["status"] == "ok" and not vault
        assert (await form())["config"] == initial["config"]
        assert "插件配置" in json.loads(await run(other))["error"]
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
    monkeypatch.setattr(pm, "plugin_config_path", str(tmp_path / "config"))
    monkeypatch.setattr(pm, "context", mock_context)
    monkeypatch.setattr(pm, "reserved_plugin_path", str(tmp_path / "empty"))
    monkeypatch.setattr(mock_context, "registered_web_apis", [])
    monkeypatch.setattr(star_manager, "sync_command_configs", AsyncMock())
    monkeypatch.setattr(skill_manager, "sp", resource_preferences)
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
        reloaded = mock_context.get_registered_star(NAME)
        assert not reloaded.views and not mock_context.registered_web_apis
        assert reloaded.display_name == "外部系统连接器"
        assert reloaded.config.schema["kunyun_password"]["secret"]
    finally:
        if meta := mock_context.get_registered_star(NAME):
            await meta.star_cls.terminate()
        _clear_star_runtime_state()
        for key in list(sys.modules):
            if key.startswith("data.plugins." + NAME):
                sys.modules.pop(key)
