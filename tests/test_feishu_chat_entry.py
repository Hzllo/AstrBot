"""Exercise employee identity at the HTTP and unified WebSocket chat boundaries."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import Request, WebSocketDisconnect

from astrbot.builtin_stars.haulbot_feishu_employee.connection import EmployeeConnection
from astrbot.builtin_stars.haulbot_feishu_employee.main import SESSION_REQUIRED, Main
from astrbot.core.agent.runtime import AgentInput, AgentPermissions, AgentTurn
from astrbot.core.pipeline.waking_check import stage
from astrbot.core.platform import MessageType
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.sources.webchat.webchat_adapter import WebChatAdapter
from astrbot.core.provider import func_tool_manager
from astrbot.dashboard.api import open_api
from astrbot.dashboard.api.auth import AuthContext
from astrbot.dashboard.responses import ApiError
from astrbot.dashboard.schemas import OpenApiChatRequest
from astrbot.dashboard.services import auth_service, chat_service, live_chat_service


@pytest.fixture
def chat(monkeypatch, tmp_path):
    auth = auth_service.AuthService(
        None,
        {"dashboard": {"username": "owner", "jwt_secret": "x" * 32}},
    )
    auth._session = auth_service.TmsSession("test", {"userId": "owner"}, "", "", int(time.time()) + 600)
    auth._session.snapshot()
    auth._refresh = AsyncMock()
    token = auth._session_jwt(auth._session)
    auth._activate_feishu_session(token)
    monkeypatch.setattr(auth_service.sp, "global_remove", AsyncMock())
    monkeypatch.setattr(live_chat_service, "get_astrbot_data_path", lambda: str(tmp_path))

    async def empty_stream(*args, **kwargs):
        if False:
            yield ""

    service = object.__new__(chat_service.ChatService)
    service.core_lifecycle = Mock()
    service.core_lifecycle.star_context.attention.store.permission = AsyncMock(
        return_value=("ask", 1)
    )
    service.db = SimpleNamespace(
        get_attachment_by_id=AsyncMock(),
        get_platform_session_by_id=AsyncMock(
            return_value=SimpleNamespace(creator="owner", platform_id="webchat")
        ),
    )
    service.platform_history_mgr = SimpleNamespace(insert=AsyncMock(return_value=None))
    service.chat_runs = {}
    service.chat_runs_by_session = {}
    service._subscribe_chat_run = empty_stream
    service._consume_chat_run = AsyncMock()
    queue = asyncio.Queue()
    queues = Mock()
    queues.get_or_create_queue.return_value = queue
    monkeypatch.setattr(chat_service, "webchat_queue_mgr", queues)
    monkeypatch.setattr(live_chat_service, "webchat_queue_mgr", queues)
    queues.get_or_create_back_queue.side_effect = lambda mid, cid: SimpleNamespace(
        get=AsyncMock(return_value={"message_id": mid, "type": "end"})
    )
    monkeypatch.setattr(stage, "star_handlers_registry", Mock(
        get_handlers_by_event_type=Mock(return_value=[])
    ))
    monkeypatch.setattr(func_tool_manager, "legacy_setting", AsyncMock(
        return_value={"_default": {"feishu_cli": "admin"}}
    ))
    manager = object.__new__(func_tool_manager.FunctionToolManager)
    wake = object.__new__(stage.WakingCheckStage)
    wake.ctx = Mock()
    wake.ctx.astrbot_config = {"admins_id": ["listed"]}
    wake.ctx.plugin_manager.context.get_config.return_value = {"wake_prefix": []}
    wake.ignore_bot_self_message = wake.friend_message_needs_wake_prefix = False
    wake._umo_auto_name_recorder = Mock()
    adapter = object.__new__(WebChatAdapter)
    adapter.metadata = PlatformMetadata(name="webchat", description="", id="webchat")
    conn = object.__new__(EmployeeConnection)
    conn._closed = False
    conn.ensure_started = AsyncMock()
    account = {"open_id": "employee", "tenant_key": "tenant"}
    status = {
        "account": account,
        "app_id": "app",
        "binding": {**account, "app_id": "app", "version": "1"},
    }
    result = {"data": {"stdout": "fixture", "stderr": "", "exit_code": 0}}
    conn.worker = SimpleNamespace(request=AsyncMock(
        side_effect=lambda method, *args, **kwargs: status if method == "auth.status" else result
    ))
    plugin = object.__new__(Main)
    plugin.connection = conn

    async def dispatch(external=None):
        if external:
            queued = (external, "conversation", {
                "message": [{"type": "plain", "text": "Read"}],
                "message_id": "external",
            })
        else:
            queued = queue.get_nowait()
        message = await adapter.convert_message(queued)
        event = AstrMessageEvent(
            message.message_str, message,
            PlatformMetadata(name="lark", description="", id="lark"),
            "external",
        ) if external else adapter.create_event(message)
        turn = queued[2].get("_feishu_turn")
        if queued[2].get("_bot_umo"):
            assert event.unified_msg_origin == queued[2]["_bot_umo"]
        await wake.process(event)
        allowed = external == "listed" or turn is not None
        permissions = AgentPermissions.from_event(event)
        assert permissions.is_admin is allowed
        context = SimpleNamespace(context=SimpleNamespace(event=event, permissions=permissions))
        denied = await manager._check_tool_permission("feishu_cli", context)
        assert (denied is None) is allowed
        if not external:
            assert event.get_extra("feishu_turn") is turn
        conn.worker.request.reset_mock()
        reply = await plugin.feishu_cli(event, ["--help"])
        if not allowed:
            assert reply == SESSION_REQUIRED
            conn.worker.request.assert_not_awaited()
        else:
            assert json.loads(reply) == result
            assert [c.args[0] for c in conn.worker.request.await_args_list] == [
                "auth.status", "feishu.cli", "auth.status"
            ]
        return AgentInput(event, permissions)

    return auth, token, service, dispatch


@pytest.mark.asyncio
async def test_external_admin_and_member_use_server_role(chat):
    dispatch = chat[-1]
    await dispatch("listed")
    await dispatch("member")


def steer(original, followup):
    session = SimpleNamespace(umo=original.event.unified_msg_origin, steer_turn=Mock())
    session.active_turn = AgentTurn(session, original)
    return session.active_turn.steer(followup)


@pytest.mark.asyncio
async def test_http_chat_and_followup_use_verified_jwt_only(chat):
    auth, token, service, dispatch = chat
    request = Request({
        "type": "http",
        "method": "POST",
        "path": "/api/v1/chat",
        "headers": [(b"authorization", f"Bearer {token}".encode())],
        "app": SimpleNamespace(state=SimpleNamespace(
            services=SimpleNamespace(auth=auth),
            jwt_secret=auth.config["dashboard"]["jwt_secret"],
        )),
    })
    api = SimpleNamespace(
        get_chat_config_list=lambda: [],
        prepare_chat_send=AsyncMock(return_value=("owner", "conversation", None)),
        update_session_config_route=AsyncMock(return_value=None),
    )

    async def send(text, via="jwt"):
        await open_api.chat(
            payload=OpenApiChatRequest(
                session_id="conversation", message=text, _feishu_turn={"owner": True}
            ),
            request=request,
            auth=AuthContext("owner", ["*"], via=via),
            service=api,
            chat_service=service,
        )
        return await dispatch()

    first = await send("Read the view")
    second = await send("Check again")
    assert first.event.get_extra("feishu_turn") is not second.event.get_extra("feishu_turn")
    assert steer(first, second) is not None
    await send("Check again", via="api_key")
    service.resolve_bot_session_umo = AsyncMock(
        return_value=f"bot:{MessageType.FRIEND_MESSAGE.value}:owner"
    )
    service.core_lifecycle.astrbot_config = {
        "platform": [{"id": "bot", "type": "lark", "enable": True}],
    }
    await send("Bot session")
    relay = next(run.relay_scope for run in service.chat_runs.values() if run.relay_umo)
    assert relay.limit == "ask" and relay.owner == first.event.get_extra("feishu_turn").owner
    service.resolve_bot_session_umo = AsyncMock(return_value=None)
    await auth.logout()
    assert not first.event.get_extra("feishu_turn").current()
    assert steer(first, second) is None
    assert steer(second, first) is None
    with pytest.raises(ApiError):
        await send("Old token")
    auth._session = auth_service.TmsSession("second", {"userId": "owner"}, "", "", int(time.time()) + 600)
    auth._session.snapshot()
    token = auth._session_jwt(auth._session)
    auth._activate_feishu_session(token)
    request = Request({**request.scope, "headers": [(b"authorization", f"Bearer {token}".encode())]})
    other = await send("Another login")
    assert first.permissions == other.permissions
    assert steer(first, other) is None
    assert steer(other, first) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("voice", [False, True])
async def test_websocket_chat_rechecks_each_send_after_account_switch(chat, monkeypatch, voice):
    auth, token, service, dispatch = chat
    lifecycle = SimpleNamespace(
        astrbot_config=auth.config, plugin_manager=None,
        platform_message_history_manager=service.platform_history_mgr,
    )
    live = live_chat_service.LiveChatService(
        service.db, lifecycle, service, auth_service=auth
    )
    live.ensure_chat_subscription = AsyncMock()
    if voice:
        monkeypatch.setattr(
            live_chat_service.LiveChatSession, "end_speaking",
            AsyncMock(return_value=("fake-audio", 0)),
        )
        live.plugin_manager = Mock()
        live.plugin_manager.context.provider_manager.stt_provider_insts = [
            Mock(get_text=AsyncMock(return_value="Read the view"))
        ]
    messages = iter(["Read the view", "Check again", "Old socket"])
    turns = []

    async def receive():
        session = next(iter(live.sessions.values()))
        if session.chat_request_tasks or (voice and sent):
            await asyncio.gather(*session.chat_request_tasks.values())
            turns.append(await dispatch())
            if len(turns) == 2:
                assert all(item.event.get_extra("feishu_turn").current() for item in turns)
                await auth.logout()
                auth._activate_feishu_session(auth.generate_jwt("other"))
        text = next(messages, None)
        if text is None:
            raise WebSocketDisconnect()
        if voice:
            sent.append(text)
            return {"ct": "live", "t": "end_speaking", "stamp": text}
        return {
            "ct": "chat", "t": "send", "session_id": "conversation",
            "message": [{"type": "plain", "text": text}],
        }

    sent = []
    close = AsyncMock()
    await live.run_websocket_session(
        token=token, force_ct=None, receive_json=receive, send_json=AsyncMock(), close=close
    )
    close.assert_awaited_once_with(1008, "Session expired")
    assert auth._refresh.await_count == 2
    first, second = turns
    a, b = (item.event.get_extra("feishu_turn") for item in (first, second))
    assert a is not b and not a.current() and not b.current()
