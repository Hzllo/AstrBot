import asyncio
import copy
import json
import stat
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from starlette.requests import Request

import astrbot.builtin_stars.haulbot_feishu_employee.connection as connection_module
from astrbot.api.web import PluginRequest, bind_request_context
from astrbot.builtin_stars.haulbot_feishu_employee.adapter import FeishuEmployeeAdapter
from astrbot.builtin_stars.haulbot_feishu_employee.connection import (
    EmployeeConnection,
    bot_route,
    safe_status,
)
from astrbot.builtin_stars.haulbot_feishu_employee.main import Main
from astrbot.builtin_stars.haulbot_feishu_employee.worker_client import WorkerError
from astrbot.core.message.components import Plain
from astrbot.core.message.message_event_result import MessageChain


def bot_config(bot_id, *, group=None, person=None, **changes):
    return {
        "type": "feishu_employee",
        "id": bot_id,
        "name": f"Bot {bot_id}",
        "enable": True,
        "group_targets": [{"id": group, "name": "Group"}] if group else [],
        "private_targets": [{"id": person, "name": "Person"}] if person else [],
        **changes,
    }


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    plugin = tmp_path / "plugin"
    (plugin / "runtime").mkdir(parents=True)
    (plugin / "worker").mkdir()
    suffix = ".exe" if connection_module.os.name == "nt" else ""
    for name in (f"node{suffix}", f"lark-cli{suffix}"):
        (plugin / "runtime" / name).touch()
    (plugin / "worker" / "main.mjs").touch()
    monkeypatch.setattr(connection_module, "__file__", str(plugin / "connection.py"))
    monkeypatch.setattr(
        connection_module,
        "get_astrbot_plugin_data_path",
        lambda: str(tmp_path / "data"),
    )
    registration = AsyncMock(side_effect=AssertionError("No live app registration"))
    monkeypatch.setattr(connection_module, "request_app_registration", registration)
    state = {
        "status": "authorized",
        "app_ready": True,
        "account": {
            "open_id": "ou_employee",
            "tenant_key": "test-tenant",
            "name": "Employee",
            "verified": True,
        },
    }
    workers = []
    calls = []
    started = asyncio.Event()

    class FakeWorker:
        def __init__(self, notification):
            self.notification = notification
            self.secrets = ()
            self.closed = asyncio.Event()
            self.open = AsyncMock()
            self.request = AsyncMock(side_effect=self.respond)
            self.close = AsyncMock(side_effect=self.closed.set)
            workers.append(self)

        async def respond(self, method, params=None, **kwargs):
            calls.append((method, copy.deepcopy(params)))
            if method in {"configure", "routes.configure", "auth.status"}:
                return copy.deepcopy(state)
            if method == "start":
                state["status"] = "running"
                started.set()
                return copy.deepcopy(state)
            if method == "complete":
                return {}
            raise AssertionError(f"Unexpected fake worker request: {method}")

        async def wait(self):
            await self.closed.wait()

    monkeypatch.setattr(connection_module, "WorkerClient", FakeWorker)
    monkeypatch.setattr(FeishuEmployeeAdapter, "shared_account", None)
    return SimpleNamespace(
        plugin=plugin,
        data=tmp_path / "data",
        workers=workers,
        calls=calls,
        state=state,
        started=started,
        registration=registration,
    )


def test_bot_routes_are_independent_of_names_and_config_mutation():
    config = bot_config("A", group="oc_group1")
    route = bot_route(config)
    config["name"] = "Renamed employee"
    config["group_targets"][0]["id"] = "oc_group2"
    assert route == {
        "bot_id": "A",
        "reply_mode": "smart",
        "reply_delay_seconds": 60,
        "group_chat_ids": ["oc_group1"],
        "private_user_ids": [],
    }
    assert bot_route(config)["bot_id"] == "A"


@pytest.mark.parametrize(
    "changes",
    [
        {"id": ""},
        {"id": "bot:other"},
        {"id": "bot\nother"},
        {"name": {}},
        {"reply_mode": False},
        {"reply_mode": "unknown"},
        {"reply_delay_seconds": -1},
        {"reply_delay_seconds": 1.5},
        {"group_targets": []},
        {"group_targets": "oc_group1"},
        {"group_targets": [{"id": "ou_person", "name": "Person"}]},
        {"group_targets": [{"id": "oc_群聊", "name": "Group"}]},
        {"group_targets": [{"id": "oc_group1", "name": ""}]},
        {"group_targets": [{"id": "oc_group1", "name": "Group"}] * 2},
        {"private_targets": [{"id": "oc_group1", "name": "Group"}]},
        {"private_targets": [{"id": "ou_同事", "name": "Person"}]},
    ],
)
def test_invalid_enabled_routes_fail_closed(changes):
    with pytest.raises(ValueError):
        bot_route(bot_config("A", group="oc_group1", **changes))


def test_disabled_bot_can_keep_or_clear_selections():
    assert bot_route(bot_config("A", enable=False)) == {
        "bot_id": "A",
        "reply_mode": "smart",
        "reply_delay_seconds": 60,
        "group_chat_ids": [],
        "private_user_ids": [],
    }
    assert bot_route(bot_config("A", person="ou_person", enable=False))[
        "private_user_ids"
    ] == ["ou_person"]


@pytest.mark.parametrize(
    "target_key,target_id",
    [("group_targets", "oc_group1"), ("private_targets", "ou_person1")],
)
def test_config_validation_enforces_exclusive_enabled_ownership(target_key, target_id):
    target = {"id": target_id, "name": "Selected target"}
    existing = bot_config("A", **{target_key: [target]})
    candidate = bot_config("B", **{target_key: [target]})
    with pytest.raises(ValueError, match="already assigned"):
        connection_module.normalize_bot_config(candidate, [existing])
    assert (
        connection_module.normalize_bot_config(
            {**candidate, "enable": False}, [existing]
        )["enable"]
        is False
    )
    assert (
        connection_module.normalize_bot_config(
            candidate, [{**existing, "enable": False}]
        )["enable"]
        is True
    )
    assert connection_module.normalize_bot_config(existing, [existing])["id"] == "A"


def test_employee_reply_modes_belong_to_the_bot():
    for mode in ("smart", "off", "auto"):
        config = bot_config("A", group="oc_group1", reply_mode=mode)
        other = bot_config("B", group="oc_group2", reply_mode="off")
        assert (
            connection_module.normalize_bot_config(config, [other])["reply_mode"]
            == mode
        )
        assert other["reply_mode"] == "off"


def test_config_validation_bounds_total_enabled_bots():
    saved = [
        bot_config(f"bot-{index}", group=f"oc_group{index}") for index in range(100)
    ]
    candidate = bot_config("new-bot", group="oc_added")
    assert (
        connection_module.normalize_bot_config(candidate, saved[:99])["id"] == "new-bot"
    )
    with pytest.raises(ValueError, match="100 active bots"):
        connection_module.normalize_bot_config(candidate, saved)
    assert (
        connection_module.normalize_bot_config(
            candidate, [{**config, "enable": False} for config in saved]
        )["id"]
        == "new-bot"
    )


def test_config_validation_bounds_total_enabled_reply_targets():
    saved = [
        bot_config(f"bot-{index}", group=f"oc_group{index}") for index in range(99)
    ]
    candidate = bot_config(
        "new-bot",
        group_targets=[
            {"id": f"oc_added{index}", "name": f"Group {index}"} for index in range(101)
        ],
    )
    assert (
        len(connection_module.normalize_bot_config(candidate, saved)["group_targets"])
        == 101
    )
    candidate["group_targets"].append({"id": "oc_one_too_many", "name": "Extra group"})
    with pytest.raises(ValueError, match="200 reply targets"):
        connection_module.normalize_bot_config(candidate, saved)


@pytest.mark.parametrize("enable", ["true", 1, None, []])
def test_config_validation_rejects_non_boolean_enable(enable):
    with pytest.raises(ValueError, match="boolean"):
        connection_module.normalize_bot_config(
            bot_config("A", group="oc_group1", enable=enable), []
        )


@pytest.mark.asyncio
async def test_one_worker_has_all_saved_routes_before_starting_after_last_attach(
    runtime, monkeypatch
):
    configs = [
        bot_config("A", group="oc_group1"),
        bot_config("B", group="oc_group2"),
        bot_config("C", person="ou_person1"),
    ]
    connection = EmployeeConnection(SimpleNamespace(platforms_config=configs))
    monkeypatch.setattr(FeishuEmployeeAdapter, "shared_account", connection)
    adapters = [
        FeishuEmployeeAdapter(config, {}, asyncio.Queue()) for config in configs
    ]
    try:
        await connection.ensure_started()
        assert len(runtime.workers) == 1
        suffix = ".exe" if connection_module.os.name == "nt" else ""
        runtime.workers[0].open.assert_awaited_once_with(
            runtime.plugin / "runtime" / f"node{suffix}",
            runtime.plugin / "worker" / "main.mjs",
        )
        configure = runtime.calls[0]
        assert configure[0] == "configure"
        assert configure[1]["routes"] == [bot_route(config) for config in configs]
        assert configure[1]["profile"] == "haulbot-employee"
        assert configure[1]["data_dir"] == str(connection.data_dir.resolve())
        assert configure[1]["cli_path"] == str(
            runtime.plugin / "runtime" / f"lark-cli{suffix}"
        )
        assert set(configure[1]) == {
            "cli_path",
            "data_dir",
            "profile",
            "routes",
            "poll_interval_ms",
        }
        for adapter in adapters[:2]:
            await connection.attach(adapter)
            assert not runtime.started.is_set()
        await connection.attach(adapters[2])
        assert runtime.started.is_set()
        assert len(runtime.workers) == 1
        assert sum(method == "configure" for method, _ in runtime.calls) == 1
        assert sum(method == "start" for method, _ in runtime.calls) == 1
        assert all(adapter.worker is connection.worker for adapter in adapters)
        assert all(adapter.data_dir == connection.data_dir for adapter in adapters)
        runtime.registration.assert_not_awaited()
    finally:
        await connection.close()


@pytest.mark.asyncio
async def test_one_saved_official_profile_reuses_credentials_without_registration(
    runtime,
):
    root = runtime.data / "haulbot_feishu_employee"
    saved = root / "saved-employee" / "cli" / "config.json"
    saved.parent.mkdir(parents=True)
    original = json.dumps(
        {
            "apps": [
                {
                    "name": "haulbot-saved-account",
                    "appId": "fixture-app-id",
                    "appSecret": "fixture-app-secret",
                }
            ]
        }
    )
    saved.write_text(original)
    saved.chmod(0o600)
    connection = EmployeeConnection()
    try:
        status = await connection.auth_status()
        assert status["account"]["name"] == "Employee"
        assert status["status"] == "authorized"
        assert connection.data_dir == saved.parent.parent
        assert connection.profile == "haulbot-saved-account"
        assert not (root / "account").exists()
        assert saved.read_text() == original
        descriptor = root / "account.json"
        assert json.loads(descriptor.read_text()) == {
            "directory": "saved-employee",
            "profile": "haulbot-saved-account",
        }
        if connection_module.os.name != "nt":
            assert stat.S_IMODE(descriptor.stat().st_mode) == 0o600
        assert "fixture-app-secret" not in json.dumps(runtime.calls)
        assert "fixture-app-secret" not in descriptor.read_text()
        assert [method for method, _ in runtime.calls] == ["configure", "auth.status"]
        runtime.registration.assert_not_awaited()
    finally:
        await connection.close()


@pytest.mark.asyncio
async def test_multiple_saved_employee_identities_are_never_guessed(runtime):
    root = runtime.data / "haulbot_feishu_employee"
    for name in ("first", "second"):
        saved = root / name / "cli" / "config.json"
        saved.parent.mkdir(parents=True)
        saved.write_text(
            json.dumps(
                {
                    "apps": [
                        {
                            "name": f"haulbot-{name}",
                            "appId": "fixture-app",
                            "appSecret": "fixture-secret",
                        }
                    ]
                }
            )
        )
    connection = EmployeeConnection()
    try:
        with pytest.raises(WorkerError, match="Several saved Feishu connections"):
            await connection.ensure_started()
        assert not runtime.workers
        assert not (root / "account.json").exists()
        runtime.registration.assert_not_awaited()
    finally:
        await connection.close()


@pytest.mark.asyncio
async def test_attaching_another_bot_or_renaming_never_reinitializes_account(
    runtime, monkeypatch
):
    connection = EmployeeConnection()
    monkeypatch.setattr(FeishuEmployeeAdapter, "shared_account", connection)
    first = FeishuEmployeeAdapter(
        bot_config("A", group="oc_group1"), {}, asyncio.Queue()
    )
    second = FeishuEmployeeAdapter(
        bot_config("B", group="oc_group2"), {}, asyncio.Queue()
    )
    try:
        await connection.attach(first)
        task, directory, profile = (
            connection._worker_task,
            connection.data_dir,
            connection.profile,
        )
        first.config["name"] = "Renamed bot A"
        await connection.attach(second)
        await first.terminate()
        renamed = FeishuEmployeeAdapter(first.config, {}, asyncio.Queue())
        await connection.attach(renamed)
        assert connection._worker_task is task
        assert (connection.data_dir, connection.profile) == (directory, profile)
        assert len(runtime.workers) == 1
        assert sum(method == "configure" for method, _ in runtime.calls) == 1
        assert all(method != "app.configure" for method, _ in runtime.calls)
        assert (
            json.loads((connection.root / "account.json").read_text())["directory"]
            == "account"
        )
        assert set(connection.adapters) == {"A", "B"}
        runtime.registration.assert_not_awaited()
    finally:
        await connection.close()


@pytest.mark.asyncio
async def test_route_rejection_does_not_block_other_registered_bots(
    runtime, monkeypatch
):
    configs = [bot_config("A", group="oc_group1"), bot_config("B", group="oc_group2")]
    connection = EmployeeConnection(SimpleNamespace(platforms_config=configs))
    monkeypatch.setattr(FeishuEmployeeAdapter, "shared_account", connection)
    first = FeishuEmployeeAdapter(configs[0], {}, asyncio.Queue())
    rejected = FeishuEmployeeAdapter(configs[1], {}, asyncio.Queue())
    try:
        await connection.attach(first)
        assert not runtime.started.is_set()
        worker = connection.worker
        request = worker.request.side_effect

        async def reject_route(method, params=None, **kwargs):
            if method == "routes.configure":
                raise WorkerError("Route update was rejected")
            return await request(method, params, **kwargs)

        worker.request.side_effect = reject_route
        with pytest.raises(WorkerError, match="was rejected"):
            await connection.attach(rejected)
        assert connection.adapters == {"A": first}
        assert connection._active_routes() == [bot_route(first.config)]
        await connection.auth_status()
        assert runtime.started.is_set()
        assert not connection._worker_task.done()
    finally:
        await connection.close()


@pytest.mark.asyncio
async def test_canceling_a_keeps_shared_worker_and_b_pending_receipt_alive(
    runtime, monkeypatch
):
    configs = [bot_config("A", group="oc_group1"), bot_config("B", group="oc_group2")]
    connection = EmployeeConnection(
        SimpleNamespace(platforms_config=configs, stopping=False)
    )
    monkeypatch.setattr(FeishuEmployeeAdapter, "shared_account", connection)
    adapters = [
        FeishuEmployeeAdapter(config, {}, asyncio.Queue()) for config in configs
    ]
    tasks = [asyncio.create_task(adapter.run()) for adapter in adapters]
    try:
        await asyncio.wait_for(runtime.started.wait(), 1)
        for adapter, config in zip(adapters, configs):
            connection._notification(
                "inbound",
                {
                    "bot_id": config["id"],
                    "message_id": f"incoming-{config['id']}",
                    "chat_id": config["group_targets"][0]["id"],
                    "chat_type": "group",
                    "sender_id": "ou_colleague",
                    "self_id": "ou_employee",
                    "tenant_key": "test-tenant",
                    "content": json.dumps({"text": "hello"}),
                    "mentions": [{"id": "ou_employee"}],
                },
            )
        events = [
            await asyncio.wait_for(adapter._event_queue.get(), 1)
            for adapter in adapters
        ]
        tasks[0].cancel()
        await asyncio.gather(tasks[0], return_exceptions=True)
        assert set(connection.adapters) == {"B"}
        assert not connection._worker_task.done()
        assert not tasks[1].done()
        assert not events[1].request_processing_receipt().done()
        assert runtime.workers[0].close.await_count == 0
        route_updates = [
            params["routes"]
            for method, params in runtime.calls
            if method == "routes.configure"
        ]
        assert route_updates[-1] == [bot_route(configs[1])]
        assert all(method not in {"stop", "shutdown"} for method, _ in runtime.calls)
        events[1].request_processing_receipt().set_result(None)
        await asyncio.gather(*tuple(adapters[1]._inbound_tasks))
        assert (
            "complete",
            {"bot_id": "A", "message_id": "incoming-A", "outcome": "cancelled"},
        ) in runtime.calls
        assert (
            "complete",
            {"bot_id": "B", "message_id": "incoming-B", "outcome": "completed"},
        ) in runtime.calls
    finally:
        connection._shutting_down = True
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await connection.close()


@pytest.mark.asyncio
async def test_global_shutdown_keeps_saved_routes_for_durable_delivery_restart(
    runtime, monkeypatch
):
    configs = [bot_config("A", group="oc_group1"), bot_config("B", group="oc_group2")]
    manager = SimpleNamespace(platforms_config=configs)
    connection = EmployeeConnection(manager)
    monkeypatch.setattr(FeishuEmployeeAdapter, "shared_account", connection)
    adapters = [
        FeishuEmployeeAdapter(config, {}, asyncio.Queue()) for config in configs
    ]
    for adapter in adapters:
        await connection.attach(adapter)
    route_updates = [call for call in runtime.calls if call[0] == "routes.configure"]
    connection._shutting_down = True
    for adapter in adapters:
        await adapter.terminate()
    await connection.close()
    assert [
        call for call in runtime.calls if call[0] == "routes.configure"
    ] == route_updates
    assert not connection._detached
    resumed = EmployeeConnection(manager)
    try:
        await resumed.ensure_started()
        assert [params for method, params in runtime.calls if method == "configure"][
            -1
        ]["routes"] == [bot_route(config) for config in configs]
        assert resumed.data_dir == connection.data_dir
        assert resumed.profile == connection.profile
    finally:
        await resumed.close()


@pytest.mark.asyncio
async def test_core_stopping_closes_all_bot_tasks_but_keeps_routes_and_account(
    runtime, monkeypatch
):
    configs = [bot_config("A", group="oc_group1"), bot_config("B", group="oc_group2")]
    manager = SimpleNamespace(platforms_config=configs, stopping=False)
    connection = EmployeeConnection(manager)
    monkeypatch.setattr(FeishuEmployeeAdapter, "shared_account", connection)
    adapters = [
        FeishuEmployeeAdapter(config, {}, asyncio.Queue()) for config in configs
    ]
    tasks = [asyncio.create_task(adapter.run()) for adapter in adapters]
    try:
        await asyncio.wait_for(runtime.started.wait(), 1)
        updates_before = [
            call for call in runtime.calls if call[0] == "routes.configure"
        ]
        account_before = copy.deepcopy(connection.employee_status)
        descriptor_before = (connection.root / "account.json").read_text()
        manager.stopping = True
        await adapters[0].terminate()
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 1)
        assert not connection.adapters
        assert all(adapter._closed for adapter in adapters)
        assert not connection._shutting_down
        assert [
            call for call in runtime.calls if call[0] == "routes.configure"
        ] == updates_before
        assert connection._active_routes() == [bot_route(config) for config in configs]
        assert not connection._detached
        assert connection._worker_task.done()
        assert connection._closed
        assert runtime.workers[0].close.await_count >= 1
        assert connection.employee_status == account_before
        assert (connection.root / "account.json").read_text() == descriptor_before
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await connection.close()


@pytest.mark.asyncio
async def test_private_c_never_accepts_the_same_person_in_a_group(runtime, monkeypatch):
    connection = EmployeeConnection()
    monkeypatch.setattr(FeishuEmployeeAdapter, "shared_account", connection)
    adapter = FeishuEmployeeAdapter(
        bot_config("C", person="ou_person1"), {}, asyncio.Queue()
    )
    await connection.ensure_started()
    data = {
        "bot_id": "C",
        "message_id": "incoming",
        "chat_id": "oc_private",
        "chat_type": "p2p",
        "peer_id": "ou_person1",
        "sender_id": "ou_person1",
        "self_id": "ou_employee",
        "tenant_key": "test-tenant",
        "content": json.dumps({"text": "hello"}),
    }
    try:
        event = adapter.create_inbound_event(data)
        assert not event.get_group_id()
        assert event.target["bot_id"] == "C"
        assert event.target["peer_id"] == "ou_person1"
        for changes in (
            {"chat_type": "group"},
            {"peer_id": "ou_other"},
            {"bot_id": "A"},
        ):
            with pytest.raises(ValueError):
                adapter.create_inbound_event({**data, **changes})
        with pytest.raises(ValueError, match="another bot"):
            await adapter.send_chain(
                MessageChain([Plain("reply")]), {**event.target, "bot_id": "A"}
            )
    finally:
        await connection.close()


@pytest.mark.asyncio
async def test_account_and_authorization_work_before_any_bot_is_saved(
    runtime, monkeypatch
):
    runtime.state.update(status="unauthorized", app_ready=True, account=None)
    connection = EmployeeConnection(SimpleNamespace(platforms_config=[]))
    plugin = Main(SimpleNamespace())
    plugin.connection = connection
    try:
        with bind_request_context(SimpleNamespace(username="dashboard-user")):
            response = await plugin.status()
            assert json.loads(response.body)["data"]["status"] == "unauthorized"
        worker = connection.worker
        request = worker.request.side_effect

        async def authorize(method, params=None, **kwargs):
            if method == "auth.start":
                return {
                    "verification_url": "https://accounts.feishu.cn/verify?code=fixture-code",
                    "user_code": "fixture-code",
                    "expires_in": 300,
                    "device_code": "fixture-private-code",
                }
            return await request(method, params, **kwargs)

        worker.request.side_effect = authorize
        with bind_request_context(
            SimpleNamespace(
                username="dashboard-user",
                auth_via=None,
                json=AsyncMock(return_value={}),
            )
        ):
            response = await plugin.authorize()
        result = json.loads(response.body)
        assert result["status"] == "ok"
        assert result["data"]["authorization"]["stage"] == "employee"
        assert "fixture-private-code" not in response.body.decode()
        assert not connection.adapters
        assert len(runtime.workers) == 1
        assert not runtime.started.is_set()
        runtime.registration.assert_not_awaited()
    finally:
        await connection.close()


@pytest.mark.asyncio
async def test_authorize_route_forwards_restart_request(runtime):
    connection = EmployeeConnection(SimpleNamespace(platforms_config=[]))
    plugin = Main(SimpleNamespace())
    plugin.connection = connection
    try:
        await connection.ensure_started()
        connection.auth_start = AsyncMock(
            return_value={
                "status": "authorizing",
                "authorization": {"stage": "application"},
            }
        )
        with bind_request_context(
            SimpleNamespace(
                username="dashboard-user",
                auth_via=None,
                json=AsyncMock(return_value={"restart": True}),
            )
        ):
            response = await plugin.authorize()
        assert json.loads(response.body)["status"] == "ok"
        connection.auth_start.assert_awaited_once_with(owner=None, restart=True)
    finally:
        await connection.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,missing_scopes",
    [("running", []), ("unauthorized", ["im:message.send_as_user"])],
)
async def test_restart_authorization_always_starts_with_application_qr(
    monkeypatch, status, missing_scopes
):
    from astrbot.core.platform.sources.lark.app_registration import LarkAppRegistration

    state = {
        "status": status,
        "app_ready": True,
        "account": {"open_id": "self", "tenant_key": "tenant", "name": "Employee"},
        "missing_scopes": missing_scopes,
    }
    calls = []

    async def worker_request(method, params=None, **kwargs):
        calls.append(method)
        return dict(state)

    worker = SimpleNamespace(
        request=worker_request,
        secrets=(),
        close=AsyncMock(),
    )
    connection = EmployeeConnection()
    connection.worker = worker
    connection.employee_status = safe_status(state)
    connection.ensure_started = AsyncMock()
    registration = LarkAppRegistration(
        device_code="private-device-code",
        user_code="application-code",
        verification_uri="https://open.feishu.cn/page/cli",
        verification_uri_complete="https://open.feishu.cn/page/cli?user_code=application-code",
        expires_in=300,
        interval=5,
    )
    begin = AsyncMock(return_value=registration)
    monkeypatch.setattr(connection_module, "request_app_registration", begin)
    try:
        result = await connection.auth_start(restart=True)
        assert result["status"] == "authorizing"
        assert result["app_ready"] is False
        assert result["authorization"]["stage"] == "application"
        assert result["missing_scopes"] == []
        begin.assert_awaited_once()
        assert "auth.start" not in calls
        if status == "running":
            assert "stop" in calls
    finally:
        await connection.close()


@pytest.mark.asyncio
async def test_restart_application_registration_replaces_the_saved_app(
    monkeypatch, tmp_path
):
    from astrbot.core.platform.sources.lark.app_registration import LarkAppRegistration

    clock = SimpleNamespace(now=1000.0)
    clock.monotonic = lambda: clock.now
    monkeypatch.setattr(connection_module, "time", clock)
    monkeypatch.setattr(
        connection_module,
        "get_astrbot_plugin_data_path",
        lambda: str(tmp_path),
    )
    state = {
        "status": "unauthorized",
        "app_ready": True,
        "account": {"open_id": "self", "tenant_key": "tenant", "name": "Employee"},
    }
    calls = []

    async def worker_request(method, params=None, **kwargs):
        calls.append((method, copy.deepcopy(params)))
        return {**state, "app_id": "cli_0000000000000000"}

    worker = SimpleNamespace(
        request=worker_request,
        secrets=(),
        close=AsyncMock(),
    )
    connection = EmployeeConnection()
    connection.worker = worker
    connection.employee_status = safe_status(state)
    connection.ensure_started = AsyncMock()
    registration = LarkAppRegistration(
        device_code="private-device-code",
        user_code="application-code",
        verification_uri="https://open.feishu.cn/page/cli",
        verification_uri_complete="https://open.feishu.cn/page/cli?user_code=application-code",
        expires_in=300,
        interval=5,
    )
    monkeypatch.setattr(
        connection_module,
        "request_app_registration",
        AsyncMock(return_value=registration),
    )
    monkeypatch.setattr(
        connection_module,
        "poll_app_registration_once",
        AsyncMock(
            return_value={
                "status": "created",
                "app_id": "cli_0000000000000000",
                "app_secret": "new-secret",
                "tenant_brand": "feishu",
            }
        ),
    )
    try:
        await connection.auth_start(restart=True)
        clock.now += 5
        await connection.auth_status()
        configure = next(params for method, params in calls if method == "app.configure")
        assert configure == {
            "app_id": "cli_0000000000000000",
            "app_secret": "new-secret",
            "replace": True,
        }
    finally:
        await connection.close()


@pytest.mark.asyncio
async def test_failed_restart_does_not_accept_the_previous_application(
    monkeypatch, tmp_path
):
    state = {
        "status": "unauthorized",
        "app_ready": True,
        "account": {"open_id": "self", "tenant_key": "tenant", "name": "Employee"},
        "app_id": "cli_abcdefabcdefabcd",
    }

    async def worker_request(method, params=None, **kwargs):
        if method == "app.configure":
            raise WorkerError("application replacement failed")
        return dict(state)

    monkeypatch.setattr(
        connection_module,
        "get_astrbot_plugin_data_path",
        lambda: str(tmp_path),
    )
    connection = EmployeeConnection()
    connection.worker = SimpleNamespace(
        request=worker_request,
        secrets=(),
        close=AsyncMock(),
    )
    connection.employee_status = safe_status(state)
    connection.ensure_started = AsyncMock()
    connection._pending_app = {
        "app_id": "cli_1234567890abcdef",
        "app_secret": "new-secret",
        "replace": True,
    }
    try:
        result = await connection.auth_status()
        assert result["status"] == "error"
        assert result["app_ready"] is False
        assert connection._pending_app is not None
    finally:
        await connection.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["status", "authorize", "targets", "validate"])
async def test_all_global_routes_require_dashboard_identity(method):
    plugin = Main(SimpleNamespace())
    with bind_request_context(SimpleNamespace(username=None, auth_via=None)):
        with pytest.raises(PermissionError, match="Dashboard authentication"):
            await getattr(plugin, method)()


@pytest.mark.asyncio
async def test_targets_forwards_name_search_and_pagination_without_bot_id(runtime):
    connection = EmployeeConnection()
    plugin = Main(SimpleNamespace())
    plugin.connection = connection
    try:
        await connection.ensure_started()
        expected = {
            "items": [
                {"id": "oc_group1", "name": "Operations", "description": "Joined group"}
            ],
            "has_more": True,
            "page_token": "next-page",
        }
        connection.worker.request.return_value = expected
        connection.worker.request.side_effect = None
        connection.worker.request.reset_mock()
        request = PluginRequest(
            Request(
                {
                    "type": "http",
                    "method": "GET",
                    "path": "/haulbot_feishu_employee/targets",
                    "headers": [],
                    "query_string": b"kind=group&query=Operations&page_token=previous-page",
                }
            ),
            username="dashboard-user",
        )
        with bind_request_context(request):
            response = await plugin.targets()
        assert json.loads(response.body) == {"status": "ok", "data": expected}
        connection.worker.request.assert_awaited_once_with(
            "targets.search",
            {"kind": "group", "query": "Operations", "page_token": "previous-page"},
        )
    finally:
        await connection.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,target_id", [("group", "oc_group1"), ("private", "ou_person1")]
)
async def test_preflight_rejects_enabled_overlap_and_excludes_current_id(
    kind, target_id
):
    key = "group_targets" if kind == "group" else "private_targets"
    target = {"id": target_id, "name": "Selected target"}
    existing = bot_config("A", **{key: [target]})
    manager = SimpleNamespace(platforms_config=[existing])
    plugin = Main(SimpleNamespace(platform_manager=manager))
    plugin.connection = object()
    incoming = bot_config("B", **{key: [target]})
    with bind_request_context(
        SimpleNamespace(
            username="dashboard-user", json=AsyncMock(return_value=incoming)
        )
    ):
        response = await plugin.validate()
    assert response.status_code == 400
    assert "Bot A" in json.loads(response.body)["message"]
    incoming["id"] = "A"
    with bind_request_context(
        SimpleNamespace(
            username="dashboard-user", json=AsyncMock(return_value=incoming)
        )
    ):
        response = await plugin.validate()
    assert response.status_code == 200
    incoming.update(id="B", enable=False)
    with bind_request_context(
        SimpleNamespace(
            username="dashboard-user", json=AsyncMock(return_value=incoming)
        )
    ):
        response = await plugin.validate()
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_preflight_returns_only_canonical_bot_config():
    plugin = Main(
        SimpleNamespace(platform_manager=SimpleNamespace(platforms_config=[]))
    )
    plugin.connection = object()
    incoming = bot_config(
        "A",
        group_targets=[
            {
                "id": "oc_group1",
                "name": "Operations",
                "access_token": "fixture-private-token",
            }
        ],
        name="  Renamed bot  ",
        app_secret="fixture-private-secret",
        employeeinfo={"profile": "other"},
    )
    with bind_request_context(
        SimpleNamespace(
            username="dashboard-user", json=AsyncMock(return_value=incoming)
        )
    ):
        response = await plugin.validate()
    assert response.status_code == 200
    assert json.loads(response.body) == {
        "status": "ok",
        "data": {
            "config": {
                "type": "feishu_employee",
                "id": "A",
                "name": "Renamed bot",
                "enable": True,
                "reply_mode": "smart",
                "reply_delay_seconds": 60,
                "group_targets": [{"id": "oc_group1", "name": "Operations"}],
                "private_targets": [],
            }
        },
    }
    assert "fixture-private" not in response.body.decode()


def test_partial_grant_metadata_keeps_employee_name_and_strips_private_state():
    result = safe_status(
        {
            "status": "unauthorized",
            "app_ready": True,
            "account": {
                "open_id": "ou_employee",
                "tenant_key": "tenant",
                "name": "Employee",
                "verified": True,
                "app_secret": "fixture-private-secret",
            },
            "scope": ["contact:user:search"],
            "missing_scopes": ["im:message.send_as_user"],
            "device_code": "fixture-private-code",
            "profile": "fixture-private-profile",
        }
    )
    assert result["account"]["name"] == "Employee"
    assert result["scope"] == ["contact:user:search"]
    assert result["missing_scopes"] == ["im:message.send_as_user"]
    assert "fixture-private" not in json.dumps(result)


@pytest.mark.asyncio
async def test_initialization_boundary_uses_fixed_readonly_rpc_and_preserves_cursor(
    runtime,
):
    connection = EmployeeConnection()
    try:
        await connection.ensure_started()

        async def respond(method, params=None, **kwargs):
            if method == "initialization.identity":
                return {
                    "authorized": True,
                    "tenant_key": "test-tenant",
                    "open_id": "ou_employee",
                    "name": "Employee",
                    "token": "fake-secret",
                }
            if method == "initialization.collect":
                return {
                    "items": [],
                    "next_cursor": {"page_token": "opaque-next"},
                    "issues": [{"code": "SOURCE_UNAVAILABLE", "count": 1}],
                    "discovered": 0,
                    "skipped": 0,
                    "failed": 1,
                }
            raise AssertionError(f"Unexpected initializer RPC: {method}")

        worker = runtime.workers[0]
        worker.request.side_effect = respond
        before = copy.deepcopy(connection.employee_status)
        identity = await connection.initialization_identity()
        assert identity == {
            "authorized": True,
            "tenant_key": "test-tenant",
            "open_id": "ou_employee",
            "name": "Employee",
        }
        cursor = {"stage": "reading", "page_token": "opaque-saved"}
        start_time = "2025-12-03T01:00:00+00:00"
        end_time = "2026-12-03T01:00:00+00:00"
        result = await connection.collect_initialization_page(
            "documents", cursor, start_time=start_time, end_time=end_time
        )
        assert result["next_cursor"] == {"page_token": "opaque-next"}
        assert result["issues"] == [{"code": "SOURCE_UNAVAILABLE", "count": 1}]
        assert cursor == {"stage": "reading", "page_token": "opaque-saved"}
        worker.request.assert_awaited_with(
            "initialization.collect",
            {
                "source": "documents",
                "cursor": cursor,
                "start_time": start_time,
                "end_time": end_time,
            },
            timeout=45,
        )
        assert connection.employee_status == before
        assert runtime.registration.await_count == 0
    finally:
        await connection.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("start_time", "end_time"),
    [
        ("2025-12-03T01:00:00+00:00", None),
        ("2025-12-03T01:00:00+00:00", ""),
        ("2025-12-03T01:00:00+00:00", "not-a-date"),
        ("2025-12-03T01:00:00+00:00", "2026-12-03T01:00:00"),
        (None, "2026-12-03T01:00:00+00:00"),
        ("2025-12-03T01:00:00", "2026-12-03T01:00:00+00:00"),
        ("2026-12-03T01:00:00+00:00", "2026-12-03T01:00:00+00:00"),
    ],
)
async def test_initialization_page_requires_a_fixed_timezone_aware_window(
    start_time, end_time
):
    connection = EmployeeConnection()
    with pytest.raises(ValueError, match="fixed timezone-aware"):
        await connection.collect_initialization_page(
            "messages", start_time=start_time, end_time=end_time
        )
    assert connection.worker is None


@pytest.mark.asyncio
async def test_initialization_identity_reports_unavailable_without_reauthorizing(
    runtime,
):
    connection = EmployeeConnection()
    try:
        await connection.ensure_started()
        runtime.workers[0].request.side_effect = WorkerError(
            "Employee identity is unavailable"
        )
        assert await connection.initialization_identity() == {
            "authorized": False,
            "tenant_key": "",
            "open_id": "",
            "name": "",
        }
        assert runtime.registration.await_count == 0
    finally:
        await connection.close()
