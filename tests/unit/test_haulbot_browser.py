"""Local browser tools and the resident workbench share one authenticated page."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from astrbot.builtin_stars.haulbot_browser import main
from astrbot.core.message import interactive_ui
from astrbot.core.platform.sources.webchat.message_parts_helper import (
    serialize_webchat_view,
)
from astrbot.core.platform.sources.webchat.webchat_adapter import WebChatAdapter
from astrbot.core.star.star import star_map
from astrbot.core.star.star_manager import PluginManager


def chat(session="conversation", *, local=True, owner="employee"):
    extras = {"chatui_origin": local, "view_session_id": session}
    return SimpleNamespace(
        get_extra=extras.get,
        get_sender_id=lambda: owner,
        view_result=lambda **value: value,
    )


@pytest_asyncio.fixture
async def plugin(tmp_path, monkeypatch):
    db = SimpleNamespace(
        get_platform_session_by_id=AsyncMock(
            return_value=SimpleNamespace(creator="employee")
        )
    )
    star = object.__new__(main.Main)
    routes = {}
    star.context = SimpleNamespace(
        get_db=lambda: db,
        register_web_api=lambda path, handler, *_: routes.update({path: handler}),
    )
    monkeypatch.setattr(main, "get_astrbot_plugin_data_path", lambda: str(tmp_path))
    await star.initialize()
    yield star, routes
    await star.terminate()


def dashboard(monkeypatch, body, *, username="employee", via="jwt"):
    monkeypatch.setattr(
        main,
        "request",
        SimpleNamespace(
            username=username,
            auth_via=via,
            query=body,
            json=AsyncMock(return_value=body),
        ),
    )


@pytest.mark.asyncio
async def test_registered_browser_emits_a_launcher_for_the_current_chat(
    plugin, database, monkeypatch
):
    star, _ = plugin
    metadata = PluginManager._load_plugin_metadata(str(main.DIRECTORY))
    metadata.module = main
    metadata.star_cls = star
    monkeypatch.setitem(star_map, main.__name__, metadata)
    store = interactive_ui.ViewStore(Path(database.db_path))
    monkeypatch.setattr(interactive_ui, "view_store", store)
    monkeypatch.setattr(star, "_request", AsyncMock(return_value={"installed": False}))
    adapter = WebChatAdapter({"id": "webchat"}, {}, asyncio.Queue())
    event = adapter.create_event(
        await adapter.convert_message(
            ("employee", "conversation", {"message_id": "run", "_chatui_origin": True})
        )
    )
    event.send = AsyncMock()
    result = await star.browser_open(event, "https://carrier.example/orders")
    await interactive_ui.emit_view(event, main.__name__, result)
    message = event.send.await_args.args[0].chain[0]
    part = await serialize_webchat_view(message, "conversation", "webchat")
    assert part["target"] == "chat_workbench_with_launcher"
    assert part["name"] == "browser"
    assert store.get(part["id"])["data"] == {}


@pytest.mark.asyncio
async def test_open_uses_the_same_page_as_the_logged_in_workbench(plugin, monkeypatch):
    star, routes = plugin
    invoke = AsyncMock(return_value={"installed": True})
    monkeypatch.setattr(star, "_request", invoke)
    view = await star.browser_open(chat(), "https://carrier.example/orders")
    assert view["name"] == "browser"
    assert "carrier.example" not in json.dumps(view)
    page = invoke.await_args.args[0]
    dashboard(monkeypatch, {"action": "status", "session_id": "conversation"})
    response = await routes["/haulbot_browser/action"]()
    assert response.status_code == 200
    assert invoke.await_args.args[0] == page
    await star.browser_open(chat("second"), "https://carrier.example/")
    assert invoke.await_args.args[0] != page


@pytest.mark.asyncio
async def test_no_external_chat_or_foreign_conversation_can_drive_a_page(
    plugin, monkeypatch
):
    star, routes = plugin
    invoke = AsyncMock()
    monkeypatch.setattr(star, "_request", invoke)
    assert (
        await star.browser_open(chat(local=False), "https://example.com")
        == main.LOCAL_ONLY
    )
    assert (
        await star.browser_open(chat(owner="other"), "https://example.com")
        == main.LOCAL_ONLY
    )
    for via, username in (("api_key", "employee"), ("jwt", "other")):
        dashboard(
            monkeypatch,
            {"session_id": "conversation", "action": "release"},
            via=via,
            username=username,
        )
        for endpoint in ("stream", "action"):
            result = await routes[f"/haulbot_browser/{endpoint}"]()
            assert result.status_code == 403
    invoke.assert_not_awaited()


@pytest.mark.asyncio
async def test_workbench_stream_drops_stale_frames_and_releases_viewer(
    plugin, monkeypatch
):
    star, routes = plugin
    invoke = AsyncMock(return_value={"installed": True, "available": True})
    monkeypatch.setattr(star, "_request", invoke)
    dashboard(monkeypatch, {"session_id": "conversation"})
    stream = await routes["/haulbot_browser/stream"]()
    assert stream.media_type == "text/event-stream"
    it = stream.body_iterator
    assert "state" in await anext(it)
    page = invoke.await_args.args[0]
    star._notify("frame", {"page": "another", "data": "wrong"})
    star._notify("frame", {"page": page, "data": "old"})
    star._notify("state", {"page": page, "manual": True})
    star._notify("frame", {"page": page, "data": "current"})
    async with asyncio.timeout(1):
        values = [
            json.loads((await asyncio.wait_for(anext(it), 1)).removeprefix("data: "))
            for _ in range(2)
        ]
    assert {"type": "frame", "data": "current"} in values
    assert {"type": "state", "manual": True} in values
    await it.aclose()
    assert invoke.await_args.args == (page, "watch", "stop")


@pytest.mark.asyncio
async def test_termination_ends_waiting_viewers_without_restarting_worker(
    plugin, monkeypatch
):
    star, _ = plugin
    invoke = AsyncMock(return_value={"available": True, "installed": True})
    monkeypatch.setattr(star, "_request", invoke)
    stream = star._events("page")
    await anext(stream)
    waiting = asyncio.create_task(anext(stream, None))
    await asyncio.sleep(0)
    await star.terminate()
    assert await asyncio.wait_for(waiting, 1) is None
    invoke.assert_awaited_once_with("page", "watch", "start")


@pytest.mark.asyncio
async def test_tool_respects_takeover_and_does_not_claim_failed_navigation(
    plugin, monkeypatch
):
    star, _ = plugin
    invoke = AsyncMock(return_value={"installed": True, "manual": True})
    monkeypatch.setattr(star, "_request", invoke)
    assert "接管" in await star.browser_click(chat(), "e3")
    assert "接管" in await star.browser_snapshot(chat())
    invoke.return_value = {"error": "ACTION_FAILED"}
    assert "失败" in (await star.browser_open(chat(), "https://example.com"))["text"]
    invoke.return_value = {"installed": False}
    assert (
        "安装 Chromium"
        in (await star.browser_open(chat(), "https://example.com"))["text"]
    )
