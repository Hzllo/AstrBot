"""Offline identity-boundary tests for the unmodified-argv employee CLI bridge."""

import asyncio
import json
import pickle
from types import SimpleNamespace
from unittest.mock import AsyncMock

import jwt
import pytest
from starlette.requests import Request

from astrbot.api.web import PluginRequest, bind_request_context
from astrbot.builtin_stars.haulbot_feishu_employee.connection import EmployeeConnection
from astrbot.builtin_stars.haulbot_feishu_employee.main import Main, SESSION_REQUIRED
from astrbot.builtin_stars.haulbot_feishu_employee.worker_client import WorkerError
from astrbot.core.platform import AstrBotMessage, MessageMember, MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.sources.webchat.webchat_adapter import WebChatAdapter
from astrbot.dashboard.services.auth_service import AuthService, AuthServiceResult


@pytest.fixture(autouse=True)
def no_external_work(monkeypatch):
    monkeypatch.setattr(
        "asyncio.create_subprocess_exec",
        AsyncMock(side_effect=AssertionError("No process")),
    )
    monkeypatch.setattr(
        "httpx.AsyncClient.send", AsyncMock(side_effect=AssertionError("No network"))
    )
    monkeypatch.setattr(
        "requests.sessions.Session.request",
        lambda *args, **kwargs: pytest.fail("No network"),
    )


def auth():
    service = AuthService(
        None,
        {
            "dashboard": {
                "username": "fixture-owner",
                "jwt_secret": "fixture-only-signing-secret-32-chars",
            }
        },
    )
    token = service.generate_jwt("fixture-owner")
    service._activate_feishu_session(token)
    claims = jwt.decode(
        token, service.config["dashboard"]["jwt_secret"], algorithms=["HS256"]
    )
    return service, claims


async def chat(service, claims, text="请操作飞书", message_id="turn-1", source=True):
    turn = await service.feishu_turn(claims)
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.self_id = "webchat"
    message.sender = MessageMember("fixture-owner", "Fixture Owner")
    message.session_id = "webchat!fixture-owner!conversation-1"
    message.message_id = message_id
    message.message = []
    message.message_str = text
    message.raw_message = (
        "fixture-owner",
        "conversation-1",
        {"_chatui_origin": source, "_feishu_turn": turn},
    )
    adapter = SimpleNamespace(
        meta=lambda: PlatformMetadata(name="webchat", description="", id="webchat")
    )
    event = WebChatAdapter.create_event(adapter, message)
    event.send = AsyncMock()
    return event, turn


def status(version="version-1", **changes):
    return {
        "status": "authorized",
        "app_ready": True,
        "app_id": "cli_fixture",
        "account": {
            "open_id": "ou_fixture",
            "tenant_key": "fixture-tenant",
            "name": "Fixture Employee",
        },
        "binding": {
            "open_id": "ou_fixture",
            "tenant_key": "fixture-tenant",
            "app_id": "cli_fixture",
            "version": version,
        },
        **changes,
    }


def official(stdout="official output\n", **changes):
    return {
        "data": {
            "stdout": stdout,
            "stderr": "official warning\n",
            "exit_code": 0,
            **changes,
        }
    }


def connection(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "astrbot.builtin_stars.haulbot_feishu_employee.connection.get_astrbot_plugin_data_path",
        lambda: str(tmp_path),
    )
    value = EmployeeConnection()
    value.ensure_started = AsyncMock()
    value.worker = SimpleNamespace(request=AsyncMock())
    return value


def plugin(conn):
    value = Main(SimpleNamespace(platform_manager=SimpleNamespace(platforms_config=[])))
    value.connection = conn
    return value


async def call_old(value, event, kind):
    if kind == "targets":
        return await value.feishu_search_targets(event, "group", "Fixture", "page-1")
    return await value.feishu_read_messages(
        event, chat_id="oc_fixture", limit=5, page_token="page-1"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["targets", "messages"])
async def test_old_queries_keep_existing_shape_with_pre_and_post_identity_checks(
    monkeypatch, tmp_path, kind
):
    conn = connection(monkeypatch, tmp_path)
    service, claims = auth()
    event, _ = await chat(service, claims)
    data = {
        "items": [{"id": "fixture", "name": "Fixture"}],
        "has_more": True,
        "page_token": "page-2",
    }

    async def request(method, params=None, **kwargs):
        return status() if method == "auth.status" else data

    conn.worker.request.side_effect = request
    assert json.loads(await call_old(plugin(conn), event, kind)) == data
    calls = conn.worker.request.await_args_list
    assert [item.args[0] for item in calls] == [
        "auth.status",
        "targets.search" if kind == "targets" else "tool.messages",
        "auth.status",
    ]
    assert calls[1].args[1] == (
        {"kind": "group", "query": "Fixture", "page_token": "page-1"}
        if kind == "targets"
        else {
            "chat_id": "oc_fixture",
            "user_id": "",
            "limit": 5,
            "page_token": "page-1",
        }
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["targets", "messages", "cli"])
@pytest.mark.parametrize(
    "change", ["logout", "same_person_login", "rebind", "turn_replaced"]
)
async def test_inflight_identity_changes_discard_results(
    monkeypatch, tmp_path, kind, change
):
    conn = connection(monkeypatch, tmp_path)
    service, claims = auth()
    event, turn = await chat(service, claims)
    version = "version-1"
    entered, finish = asyncio.Event(), asyncio.Event()

    async def request(method, params=None, **kwargs):
        if method == "auth.status":
            return status(version)
        entered.set()
        await finish.wait()
        return (
            official("LATE_PRIVATE_BODY")
            if kind == "cli"
            else {"items": ["LATE_PRIVATE_BODY"]}
        )

    conn.worker.request.side_effect = request
    value = plugin(conn)
    task = asyncio.create_task(
        value.feishu_cli(event, ["docs", "+fetch", "--doc", "fixtureToken"])
        if kind == "cli"
        else call_old(value, event, kind)
    )
    await entered.wait()
    if change == "turn_replaced":
        event.set_extra("feishu_turn", await service.feishu_turn(claims))
    elif change == "rebind":
        version = "version-2"
    else:
        service._identity_generation += 1
        service._feishu_session = None
        if change == "same_person_login":
            service._activate_feishu_session(service.generate_jwt("fixture-owner"))
    finish.set()
    assert "LATE_PRIVATE_BODY" not in await task
    if change == "turn_replaced":
        return
    conn.worker.request.reset_mock()
    await (
        value.feishu_cli(event, ["--help"])
        if kind == "cli"
        else call_old(value, event, kind)
    )
    assert all(
        item.args[0] == "auth.status" for item in conn.worker.request.await_args_list
    )
    if change != "rebind":
        conn.worker.request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["targets", "messages", "cli"])
async def test_session_revoked_during_preflight_never_calls_business(
    monkeypatch, tmp_path, kind
):
    conn = connection(monkeypatch, tmp_path)
    service, claims = auth()
    event, _ = await chat(service, claims)

    async def request(method, params=None, **kwargs):
        assert method == "auth.status"
        service._identity_generation += 1
        return status()

    conn.worker.request.side_effect = request
    value = plugin(conn)
    await (
        value.feishu_cli(event, ["--help"])
        if kind == "cli"
        else call_old(value, event, kind)
    )
    assert conn.worker.request.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["targets", "messages", "cli"])
async def test_verified_turn_needs_no_message_or_view_ids(monkeypatch, tmp_path, kind):
    conn = connection(monkeypatch, tmp_path)
    service, claims = auth()
    event, _ = await chat(service, claims, source=False)
    event.message_obj.message_id = ""
    event.set_extra("view_session_id", None)
    result = official() if kind == "cli" else {"items": []}
    conn.worker.request.side_effect = [status(), result, status()]
    value = plugin(conn)
    response = await (
        value.feishu_cli(event, ["--help"])
        if kind == "cli"
        else call_old(value, event, kind)
    )
    assert json.loads(response) == result


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["targets", "messages", "cli"])
@pytest.mark.parametrize("change", ["expired", "external", "forged"])
async def test_invalid_turns_never_reach_worker(monkeypatch, tmp_path, kind, change):
    conn = connection(monkeypatch, tmp_path)
    service, claims = auth()
    event, _ = await chat(service, claims, source=change != "external")
    if change == "expired":
        monkeypatch.setattr("time.time", lambda: claims["exp"] + 1)
    elif change == "external":
        event.set_extra("feishu_turn", None)
    elif change == "forged":
        event.set_extra(
            "feishu_turn",
            SimpleNamespace(current=lambda: True),
        )
    value = plugin(conn)
    assert (
        await (
            value.feishu_cli(event, ["--help"])
            if kind == "cli"
            else call_old(value, event, kind)
        )
        == SESSION_REQUIRED
    )
    conn.worker.request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source",
    [
        "https://fixture.feishu.cn/docx/node",
        "https://fixture.feishu.cn/wiki/node",
        "fixtureToken",
    ],
)
async def test_document_uses_real_employee_tool_and_worker_without_host_confirmation(
    monkeypatch, tmp_path, source
):
    conn = connection(monkeypatch, tmp_path)
    service, claims = auth()
    event, _ = await chat(service, claims, "请整理文档")
    data = official('{"data":{"document":{"content":"# Fixture body"}}}')

    async def request(method, params=None, **kwargs):
        return status() if method == "auth.status" else data

    conn.worker.request.side_effect = request
    argv = [
        "docs",
        "+fetch",
        "--doc=" + source,
        "--scope",
        "full",
        "--doc-format",
        "markdown",
        "--format",
        "json",
    ]
    assert json.loads(await plugin(conn).feishu_cli(event, argv)) == data
    calls = conn.worker.request.await_args_list
    assert [item.args[0] for item in calls] == [
        "auth.status",
        "feishu.cli",
        "auth.status",
    ]
    assert calls[1].args[1] == {"argv": argv}
    event.send.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "argv,stdin",
    [
        (["im", "+messages-send", "--text", "--help"], ""),
        (["calendar", "+event-create", "--summary", "Fixture"], ""),
        (
            [
                "api",
                "POST",
                "/open-apis/bitable/v1/apps/fixture/tables/fixture/records",
                "--data",
                '{"fields":{"name":"Fixture"}}',
            ],
            "",
        ),
        (
            [
                "docs",
                "+fetch",
                "--doc",
                "https://fixture.feishu.cn/wiki/node",
                "--doc-format",
                "markdown",
                "--doc-format",
                "markdown",
            ],
            "",
        ),
        (
            ["im", "+messages-send", "--user-id", "ou_fixture", "--text", "-"],
            "中" * 33333,
        ),
    ],
)
async def test_official_argv_is_forwarded_without_business_rules_or_extra_protocol(
    monkeypatch, tmp_path, argv, stdin
):
    conn = connection(monkeypatch, tmp_path)
    service, claims = auth()
    event, _ = await chat(service, claims)

    async def request(method, params=None, **kwargs):
        return status() if method == "auth.status" else official()

    conn.worker.request.side_effect = request
    await plugin(conn).feishu_cli(event, argv, stdin)
    business = conn.worker.request.await_args_list[1]
    assert business.args == (
        "feishu.cli",
        {"argv": argv, **({"stdin": stdin} if stdin else {})},
    )
    assert business.kwargs == {"timeout": 180}
    event.send.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result",
    [
        official("official failure", exit_code=2),
        official(
            '{"ok":false,"data":{"message_id":"om_contradiction"},"error":{"type":"fixture"}}'
        ),
        official('{"error":{}}'),
    ],
)
async def test_official_worker_errors_are_preserved_without_claiming_success(
    monkeypatch, tmp_path, result
):
    conn = connection(monkeypatch, tmp_path)
    service, claims = auth()
    event, _ = await chat(service, claims)
    conn.worker.request.side_effect = [status(), result, status()]
    assert (
        json.loads(await plugin(conn).feishu_cli(event, ["im", "+messages-send"]))
        == result
    )
    assert conn.worker.request.await_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [TimeoutError, WorkerError, asyncio.CancelledError])
async def test_transport_failure_or_cancellation_is_never_retried(
    monkeypatch, tmp_path, failure
):
    conn = connection(monkeypatch, tmp_path)
    service, claims = auth()
    event, _ = await chat(service, claims)
    conn.worker.request.side_effect = [status(), failure("fixture transport failure")]
    if failure is asyncio.CancelledError:
        with pytest.raises(asyncio.CancelledError):
            await plugin(conn).feishu_cli(event, ["calendar", "+event-create"])
    else:
        assert "不要自动重试" in await plugin(conn).feishu_cli(
            event, ["calendar", "+event-create"]
        )
    assert conn.worker.request.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [{"app_id": "other"}, {"account": {"open_id": "ou_other"}}, {"binding": None}],
)
async def test_unverified_employee_identity_cannot_start_command(
    monkeypatch, tmp_path, changes
):
    conn = connection(monkeypatch, tmp_path)
    service, claims = auth()
    event, _ = await chat(service, claims)
    conn.worker.request.return_value = status(**changes)
    await plugin(conn).feishu_cli(event, ["--help"])
    assert conn.worker.request.await_count == 1


@pytest.mark.asyncio
async def test_old_send_keeps_original_method_key_and_message_receipt(
    monkeypatch, tmp_path
):
    conn = connection(monkeypatch, tmp_path)
    service, claims = auth()
    event, _ = await chat(service, claims)

    async def request(method, params=None, **kwargs):
        return (
            status()
            if method == "auth.status"
            else {"message_id": "om_fixture", "identity": "user"}
        )

    conn.worker.request.side_effect = request
    value = plugin(conn)
    assert (
        json.loads(
            await value.feishu_send_message(event, "hello", user_id="ou_fixture")
        )["message_id"]
        == "om_fixture"
    )
    first = conn.worker.request.await_args_list[1].args
    await value.feishu_send_message(event, "hello", user_id="ou_fixture")
    second = conn.worker.request.await_args_list[4].args
    assert first == second and first[0] == "tool.send"
    assert first[1]["text"] == "hello" and first[1]["idempotency_key"]


@pytest.mark.asyncio
async def test_private_turn_contains_no_business_text_and_is_not_serializable():
    service, claims = auth()
    _, turn = await chat(service, claims, "PRIVATE_BUSINESS_TEXT")
    assert not hasattr(turn, "original") and "PRIVATE_BUSINESS_TEXT" not in repr(turn)
    with pytest.raises(TypeError):
        json.dumps(turn)
    with pytest.raises(TypeError):
        pickle.dumps(turn)
    service._identity_generation += 1
    assert not turn.current()


@pytest.mark.asyncio
async def test_login_logout_and_late_success_do_not_revive_old_owner(monkeypatch):
    service, claims = auth()
    old = (await service.feishu_turn(claims))
    entered, finish = asyncio.Event(), asyncio.Event()

    async def login_tms(*args, **kwargs):
        entered.set()
        await finish.wait()
        return AuthServiceResult(jwt_token=service.generate_jwt("fixture-owner"))

    monkeypatch.setattr(service, "_login_tms", login_tms)
    monkeypatch.setattr(
        "astrbot.dashboard.services.auth_service.sp.global_get", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        "astrbot.dashboard.services.auth_service.sp.global_remove", AsyncMock()
    )
    task = asyncio.create_task(service.login({}, trusted_device_cookie_token=""))
    await entered.wait()
    assert not old.current()
    await service.logout()
    finish.set()
    assert not (await task).jwt_token and service._feishu_session is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "manual,has_employee,expected_scopes",
    [(True, True, True), (False, True, False), (True, False, False)],
)
async def test_only_manual_bound_employee_rescan_adds_document_scopes(
    monkeypatch, tmp_path, manual, has_employee, expected_scopes
):
    conn = connection(monkeypatch, tmp_path)
    service, claims = auth()
    owner = (await service.feishu_turn(claims))
    current = status() if has_employee else status(account=None, binding=None)

    async def request(method, params=None, **kwargs):
        if method == "auth.status":
            return current
        assert method == "auth.start"
        assert params == (
            {"scopes": ["docx:document:readonly", "wiki:node:retrieve"]}
            if expected_scopes
            else None
        )
        return {
            "verification_url": "https://accounts.feishu.cn/verify?fixture=1",
            "user_code": "fixture",
            "expires_in": 300,
        }

    conn.worker.request.side_effect = request
    result = await conn.auth_start(owner=owner) if manual else await conn.auth_start()
    assert result["authorization"]["stage"] == "employee"
    assert conn.worker.request.await_args.args[0] == "auth.start"
    assert all(
        item.args[0] in {"auth.status", "auth.start"}
        for item in conn.worker.request.await_args_list
    )
    if not expected_scopes:
        assert conn.worker.request.await_args.args == ("auth.start",)


@pytest.mark.asyncio
async def test_first_application_qr_stays_basic_and_automatic_employee_step_has_no_owner(
    monkeypatch, tmp_path
):
    conn = connection(monkeypatch, tmp_path)
    service, claims = auth()
    conn.worker.request.return_value = status(
        app_ready=False, account=None, binding=None
    )
    registration = SimpleNamespace(
        verification_uri_complete="https://open.feishu.cn/page/cli?fixture=1",
        verification_uri="https://open.feishu.cn/page/cli",
        user_code="fixture",
        expires_in=300,
        interval=5,
        device_code="private-device-fixture",
    )
    monkeypatch.setattr(
        "astrbot.builtin_stars.haulbot_feishu_employee.connection.request_app_registration",
        AsyncMock(return_value=registration),
    )
    assert (await conn.auth_start(owner=(await service.feishu_turn(claims))))["authorization"][
        "stage"
    ] == "application"
    assert conn.worker.request.await_count == 1


@pytest.mark.asyncio
async def test_application_initialization_automatically_enters_employee_auth_without_scopes(
    monkeypatch, tmp_path
):
    conn = connection(monkeypatch, tmp_path)
    conn._pending_app = {"app_id": "cli_fixture", "app_secret": "fake-unit-secret"}
    conn.worker.request.return_value = status()
    monkeypatch.setattr(conn, "_save_native_app", lambda app: None)
    conn._reload_native_bots = AsyncMock()
    conn.auth_start = AsyncMock(return_value={"status": "authorizing"})
    assert await conn.auth_status() == {"status": "authorizing"}
    conn.auth_start.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_authorize_route_ignores_page_scopes_and_passes_only_verified_owner(
    monkeypatch, tmp_path
):
    service, claims = auth()
    token = service.generate_jwt("fixture-owner", extra_claims={"auth_source": "tms", "tms_user_id": "A"})
    service._activate_feishu_session(token)
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/authorize",
        "scheme": "http",
        "headers": [(b"authorization", ("Bearer " + token).encode())],
        "client": ("127.0.0.1", 1234),
        "query_string": b"",
        "app": SimpleNamespace(
            state=SimpleNamespace(
                services=SimpleNamespace(auth=service),
                jwt_secret=service.config["dashboard"]["jwt_secret"],
            )
        ),
    }
    request = Request(scope)
    request._body = b'{"scopes":["fixture:page-supplied"]}'
    value = plugin(
        SimpleNamespace(auth_start=AsyncMock(return_value={"status": "authorizing"}))
    )
    with bind_request_context(
        PluginRequest(request, username="fixture-owner", auth_via="jwt")
    ):
        assert json.loads((await value.authorize()).body)["status"] == "ok"
    owner = value.connection.auth_start.await_args.kwargs["owner"]
    assert owner.current() and value.connection.auth_start.await_args.args == ()


@pytest.mark.asyncio
async def test_chat_route_passes_only_private_current_session_handle(monkeypatch):
    from astrbot.dashboard.api import chat as route

    service, claims = auth()
    monkeypatch.setattr(route, "_decode_dashboard_session", lambda request: claims)

    async def stream():
        if False:
            yield ""

    chat_service = SimpleNamespace(build_chat_stream=AsyncMock(return_value=stream()))
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/chat",
            "headers": [],
            "client": ("192.0.2.1", 1234),
            "scheme": "http",
            "query_string": b"",
            "app": SimpleNamespace(
                state=SimpleNamespace(services=SimpleNamespace(auth=service))
            ),
        }
    )
    await route._send_chat(
        request=request,
        username="fixture-owner",
        service=chat_service,
        chatui_origin=True,
        payload={"message": "fixture", "session_id": "fixture"},
    )
    handle = chat_service.build_chat_stream.await_args.kwargs["feishu_turn"]
    assert (
        handle.current()
        and not isinstance(handle, dict)
        and not hasattr(handle, "original")
    )
    await route._send_chat(
        request=request, username="fixture-owner", service=chat_service,
        chatui_origin=False, payload={"_feishu_turn": handle},
    )
    assert chat_service.build_chat_stream.await_args.kwargs["feishu_turn"] is None


@pytest.mark.asyncio
async def test_bound_agent_can_follow_up_after_core_restart(monkeypatch, tmp_path):
    service, _ = auth()
    restarted = AuthService(None, service.config)
    claims = jwt.decode(
        service.generate_jwt("fixture-owner", extra_claims={"auth_source": "tms", "tms_user_id": "A"}),
        service.config["dashboard"]["jwt_secret"], algorithms=["HS256"],
    )
    monkeypatch.setattr(
        "astrbot.dashboard.services.auth_service.sp.global_get",
        AsyncMock(return_value={"userId": "A"}),
    )
    assert await restarted.feishu_turn({**claims, "tms_user_id": "B"}) is None
    conn = connection(monkeypatch, tmp_path)
    conn.worker.request.side_effect = [status(), official(), status()] * 2
    for index, text in enumerate(["对比多维表", "好了，再看看"]):
        event, _ = await chat(restarted, claims, text, str(index), source=False)
        event.platform_meta = PlatformMetadata(
            name="haulbot_workbench", description="", id="haulbot_workbench"
        )
        argv = ["base", "+record-list", "--table-id", "fixture"]
        assert json.loads(await plugin(conn).feishu_cli(event, argv)) == official()
    assert conn.worker.request.await_count == 6
    monkeypatch.setattr("astrbot.dashboard.services.auth_service.sp.global_remove", AsyncMock())
    await restarted.logout()
    assert await restarted.feishu_turn(claims) is None


@pytest.mark.asyncio
async def test_cold_session_rejects_logout_while_reading_snapshot(monkeypatch):
    service, claims = auth()
    restarted = AuthService(None, service.config)
    async def read_snapshot(*args):
        monkeypatch.setattr("astrbot.dashboard.services.auth_service.sp.global_get", AsyncMock(return_value=None))
        await restarted.logout()
        return {"userId": "A"}

    monkeypatch.setattr("astrbot.dashboard.services.auth_service.sp.global_get", read_snapshot)
    monkeypatch.setattr("astrbot.dashboard.services.auth_service.sp.global_remove", AsyncMock())
    assert await restarted.feishu_turn(
        {**claims, "auth_source": "tms", "tms_user_id": "A"}
    ) is None
