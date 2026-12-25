"""Owner, timing and side-effect boundaries for HaulBot attention features."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from astrbot.builtin_stars.haulbot_attention.main import Main
from astrbot.core.attention import ActionDenied, ActionScope, Attention
from astrbot.core.cron.manager import CronJobManager
from astrbot.core.db.attention import ItemConflict
from astrbot.core.operation_approval import outbound, plugin_level, preview
from astrbot.dashboard.services.cron_service import CronService, CronServiceError
from tests.fixtures.helpers import pending_approval

pytestmark = pytest.mark.asyncio
SCOPE = ActionScope("owner", "webchat:FriendMessage:webchat!user!room", "room")


async def test_reminder_ack_only_affects_one_notice_while_a_send_waits(database):
    attention = Attention(database, {})
    plugin = object.__new__(Main)
    plugin.context = SimpleNamespace(attention=attention)
    event = SimpleNamespace(
        get_extra={"action_scope": SCOPE}.get,
        message_obj=SimpleNamespace(message_id="chat-request"),
    )
    sent = []

    async def send():
        async with outbound(attention, SCOPE, "person", "draft", "turn"):
            sent.append("draft")

    await attention.set_mode(SCOPE, "ask", 0)
    task = asyncio.create_task(send())
    approval = await pending_approval(attention)
    assert approval.status == "needs_you"
    assert not sent
    with pytest.raises(ItemConflict):
        await attention.decide("someone_else", approval.id, 1, True)
    await plugin.add_today_reminder(event, "记得吃饭", "今日记得吃饭")
    await plugin.add_today_reminder(event, "散步", "起身走走")
    today = attention.today()
    walk, meal = await attention.store.reminders("owner", today)
    assert (meal.title, meal.content) == ("记得吃饭", "今日记得吃饭")
    assert not await attention.store.reminders("owner", "1999-12-31")
    assert not await attention.store.reminders("someone_else", today)
    await attention.store.acknowledge("someone_else", meal.id)
    assert len(await attention.store.reminders("owner", today)) == 2
    await asyncio.gather(
        *(attention.store.acknowledge("owner", meal.id) for _ in range(2))
    )
    await plugin.add_today_reminder(event, "记得吃饭", "今日记得吃饭")
    assert await attention.store.reminders("owner", today) == [walk]
    assert await attention.store.inbox("owner") == [approval]
    assert await attention.store.permission("owner", SCOPE.umo) == ("ask", 1)
    assert sent == []
    results = await asyncio.gather(
        *(attention.decide("owner", approval.id, 1, True) for _ in range(2)),
        return_exceptions=True,
    )
    assert sum(isinstance(r, ItemConflict) for r in results) == 1
    await task
    assert sent == ["draft"]
    assert (await attention.store.inbox("owner"))[0].status == "done"
    assert await attention.store.reminders("owner", today) == [walk]


@pytest.mark.parametrize(
    "reason", ["reject", "mode_change", "stop", "logout", "timeout"]
)
async def test_revocation_never_dispatches_or_replays(database, monkeypatch, reason):
    attention = Attention(database, {})
    await attention.set_mode(SCOPE, "auto", 0)
    if reason == "timeout":
        monkeypatch.setattr("astrbot.core.attention.APPROVAL_SECONDS", 0.15)
    stop = asyncio.Event()
    active = True
    scope = ActionScope(
        "owner",
        SCOPE.umo,
        "room",
        SimpleNamespace(owner="owner", current=lambda: active),
        stop=stop,
    )

    async def run():
        async with outbound(attention, scope, "person", "draft", "turn"):
            pytest.fail("the outgoing message was dispatched")

    task = asyncio.create_task(run())
    item = await pending_approval(attention)
    if reason == "reject":
        await attention.decide("owner", item.id, 1, False)
    elif reason == "mode_change":
        await attention.set_mode(scope, "full", 1)
    elif reason == "stop":
        stop.set()
    elif reason == "logout":
        active = False
    with pytest.raises(ActionDenied):
        await asyncio.wait_for(task, 3)
    with pytest.raises(ItemConflict):
        await attention.decide("owner", item.id, 1, True)
    status = (await attention.store.inbox("owner"))[0].status
    assert status == ("canceled" if reason == "reject" else "expired")


async def test_mode_cas_inheritance_and_restart(database):
    attention = Attention(database, {})
    assert await attention.store.permission(SCOPE.owner, SCOPE.umo) == ("full", 0)
    await attention.set_mode(SCOPE, "ask", 0)
    saved = await attention.snapshot(SCOPE)
    with pytest.raises(ItemConflict):
        await attention.set_mode(SCOPE, "full", 0)
    await attention.set_mode(SCOPE, "full", 1)
    assert await attention.store.permission("another", SCOPE.umo) == ("full", 0)
    assert await attention.store.permission("owner", "other") == ("full", 0)
    with pytest.raises(ActionDenied):
        attention.restore(saved)
    bound = attention.restore(saved, require_login=False)
    assert await attention.restricted(bound)
    task = asyncio.create_task(
        attention.authorize(bound, name="unknown", preview="draft", key="only-hash")
    )
    item = await pending_approval(attention)
    # Recreate the rows left behind by a process exit, without a live waiter.
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    expired = (await attention.store.inbox("owner"))[0]
    await attention.store.change(expired, status="needs_you")
    await attention.store.create(
        type(item)(**{**item.model_dump(), "id": "in-flight", "status": "working"})
    )
    restarted = Attention(database, {})
    await restarted.store.recover()
    assert {i.status for i in await restarted.store.inbox("owner")} == {
        "expired",
        "unknown",
    }
    with pytest.raises(ItemConflict):
        await restarted.decide("owner", item.id, 1, True)


async def test_question_is_not_a_tool_approval_or_a_completed_task(database):
    attention = Attention(database, {})
    item = await attention.report(
        SCOPE, title="联系承运商", content="请选择时段", status="needs_you"
    )
    with pytest.raises(ItemConflict):
        await attention.decide("owner", item.id, 1, True)
    with pytest.raises(ItemConflict):
        await attention.report(
            SCOPE,
            title="联系承运商",
            content="跳过",
            status="done",
            item_id=item.id,
            version=1,
        )
    revised = await attention.report(
        SCOPE,
        title="联系承运商",
        content="上午还是下午？",
        status="needs_you",
        item_id=item.id,
        version=1,
    )
    with pytest.raises(ItemConflict):
        await attention.store.change(item, status="working")
    updated = await attention.store.change(revised, status="working", answer="下午")
    waiting = await attention.report(
        SCOPE,
        title="联系承运商",
        content="等待回执",
        status="waiting",
        item_id=item.id,
        version=updated.version,
        follow_up=time.time() + 3600,
    )
    await attention.store.change(waiting, follow_up=time.time() - 1)
    due = (await attention.store.inbox("owner"))[0]
    assert due.status == "needs_you" and due.version == waiting.version + 2
    assert (await attention.store.inbox("owner"))[0].version == due.version
    assert not await attention.store.reminders("owner", attention.today())


async def test_direct_cron_reminder_has_no_chat_or_other_account_side_effects(database):
    attention = Attention(database, {})
    ctx = SimpleNamespace(attention=attention)
    manager = CronJobManager(database)
    service = CronService(SimpleNamespace(star_context=ctx, cron_manager=manager))
    await manager.start(ctx)
    try:
        payload = {
            "name": "吃饭",
            "reminder_title": "记得吃饭",
            "note": "今日记得吃饭",
            "cron_expression": "0 12 * * *",
            "timezone": "UTC",
        }
        with pytest.raises(CronServiceError):
            await service.create_job(payload)
        job = await service.create_job(payload, owner="owner")
        assert "_action_scope" not in job["payload"]
        job_id = job["job_id"]
        assert not await service.list_jobs(owner="other")
        with pytest.raises(CronServiceError):
            await service.delete_job(job_id, owner="other")
        await manager.run_job_now(job_id)
        before = await database.get_cron_job(job_id)
        assert before.status == "completed"
        (meal,) = await attention.store.reminders("owner", attention.today())
        await attention.store.acknowledge("owner", meal.id)
        after = await database.get_cron_job(job_id)
        assert before.next_run_time == after.next_run_time
        assert before.payload == after.payload
        await manager.run_job_now(job_id)
        (again,) = await attention.store.reminders("owner", attention.today())
        assert meal.id != again.id and meal.title == again.title
        assert not await attention.store.inbox("owner")
    finally:
        await manager.shutdown()


async def test_no_model_supplied_risk_label_or_secret_in_preview():
    tool = SimpleNamespace(
        name="add_today_reminder", handler_module_path="external.plugin", safe="ask"
    )
    assert plugin_level(tool) == "full"
    summary = preview(
        {
            "Authorization": "private",
            "cookie": "private",
            "nested": [{"api_key": "private"}],
            "command": "token=private",
            "value": "public",
        }
    )
    assert "private" not in summary and "public" in summary


async def test_thread_uses_parent_policy_and_preserves_thread_on_answer(
    database, monkeypatch
):
    from unittest.mock import AsyncMock

    from astrbot.core.platform.message_session import build_thread_unified_msg_origin
    from astrbot.dashboard.schemas import InboxDecisionRequest
    from astrbot.dashboard.services.attention_service import AttentionService

    await database.create_platform_session(
        creator="user", platform_id="webchat", session_id="room", is_group=0
    )
    thread = await database.create_webchat_thread(
        creator="user",
        parent_session_id="room",
        parent_message_id=1,
        base_event_id="base",
        selected_text="text",
    )
    attention = Attention(database, {})
    await attention.set_mode(SCOPE, "ask", 0)
    login = SimpleNamespace(owner="owner", current=lambda: True)
    extras = {
        "feishu_turn": login,
        "view_history_platform_id": "webchat_thread",
        "view_session_id": thread.thread_id,
    }
    event = SimpleNamespace(
        unified_msg_origin=build_thread_unified_msg_origin("user", thread.thread_id),
        get_extra=extras.get,
        set_extra=extras.__setitem__,
    )
    scope = await attention.bind(event)
    assert (
        scope.policy_key == SCOPE.umo
        and scope.umo == event.unified_msg_origin
        and scope.session_id == "room"
    )
    assert scope.limit == "ask" and await attention.restricted(scope)
    saved = await attention.snapshot(scope)
    assert attention.restore(saved, require_login=False).policy_key == SCOPE.umo
    approval = asyncio.create_task(
        attention.authorize(scope, name="send", preview="text", key="key")
    )
    await pending_approval(attention)
    await attention.set_mode(SCOPE, "full", 1)
    with pytest.raises(ActionDenied):
        await approval
    item = await attention.report(
        scope, title="时段", content="请确认", status="needs_you"
    )
    context = SimpleNamespace(attention=attention)
    chat = SimpleNamespace(
        core_lifecycle=SimpleNamespace(star_context=context),
        db=database,
        resolve_bot_session_umo=AsyncMock(return_value=None),
    )
    service = AttentionService(chat, "user", login)
    assert (await service.inbox())[0]["session_id"] == "room"
    resume = AsyncMock()
    monkeypatch.setattr(
        "astrbot.dashboard.services.attention_service.wake_main_agent", resume
    )
    await service.decide(
        item.id, InboxDecisionRequest(action="answer", version=1, answer="下午")
    )
    resume.assert_awaited_once()
    resumed = resume.await_args.kwargs["action_scope"]
    assert (
        resumed.umo == scope.umo
        and resumed.policy_key == SCOPE.umo
        and resumed.limit == "ask"
    )
    with pytest.raises(ActionDenied):
        await attention.thread_parent(
            build_thread_unified_msg_origin("other", thread.thread_id), thread.thread_id
        )
    with pytest.raises(ActionDenied):
        ActionScope("other", scope.umo, "room", login).check()


async def test_scheduled_chat_reminder_keeps_its_original_owner_and_session(database):
    from astrbot.core.astr_agent_runtime.tools.cron_tools import FutureTaskTool

    attention = Attention(database, {})
    manager = CronJobManager(database)
    ctx = SimpleNamespace(
        attention=attention,
        cron_manager=manager,
        get_config=lambda **_: {"timezone": "UTC"},
    )
    service = CronService(SimpleNamespace(star_context=ctx, cron_manager=manager))
    await manager.start(ctx)
    try:
        scope = ActionScope("owner", "bot:GroupMessage:room", "", limit="auto")
        event = SimpleNamespace(
            get_extra={"action_scope": scope}.get,
            unified_msg_origin=scope.umo,
            get_sender_id=lambda: "sender",
            role="member",
        )
        context = SimpleNamespace(context=SimpleNamespace(context=ctx, event=event))
        result = await FutureTaskTool().call(
            context,
            action="create",
            name="午休",
            cron_expression="0 12 * * *",
            note="今日记得吃饭",
            reminder_title="记得吃饭",
            _action_scope={"owner": "other"},
        )
        assert result.startswith("Scheduled future task")
        (job,) = await manager.list_jobs()
        assert job.payload["_action_scope"] == await attention.snapshot(scope)
        with pytest.raises(CronServiceError):
            await service.update_job(
                job.job_id,
                {"payload": {"session": "other", "origin": "api"}},
                owner="owner",
            )
        await service.update_job(
            job.job_id,
            {"payload": {"_action_scope": {"owner": "other"}}},
            owner="owner",
        )
        await manager.run_job_now(job.job_id)
        (meal,) = await attention.store.reminders("owner", attention.today())
        assert meal.title == "记得吃饭" and not await attention.store.inbox("owner")
        assert not await attention.store.reminders("other", attention.today())
        await attention.set_mode(SCOPE, "ask", 0)
        independent = await service.create_job(
            {
                "name": "review",
                "timezone": "UTC",
                "cron_expression": "0 12 * * *",
                "session": scope.umo,
            },
            owner="owner",
        )
        await service.update_job(
            independent["job_id"], {"session": SCOPE.umo}, owner="owner"
        )
        changed = await database.get_cron_job(independent["job_id"])
        assert changed.payload["_action_scope"]["limit"] == "ask"
    finally:
        await manager.shutdown()


async def test_employee_delivery_preview_requires_a_destination_and_receipt():
    from astrbot.builtin_stars.haulbot_feishu_employee.main import Main as Employee
    from astrbot.core.operation_approval import confirmed_result, tool_preview

    tool = SimpleNamespace(
        name="feishu_send_message",
        handler_module_path=Employee.__module__,
        handler=Employee.feishu_send_message,
    )
    args = {"user_id": "recipient", "text": "下午送达"}
    assert tool_preview(tool, args, SCOPE.umo) == ("下午送达", "recipient")
    assert plugin_level(tool) == "full"
    with pytest.raises(ActionDenied):
        tool_preview(tool, dict(args, chat_id="group"), SCOPE.umo)
    assert not confirmed_result(tool, "发送结果未知")
    assert not confirmed_result(tool, '{"message_id":null}')
    assert confirmed_result(tool, '{"message_id":"test-receipt"}')


async def test_restricting_a_previously_full_session_blocks_in_flight_dispatch(
    database,
):
    attention = Attention(database, {})
    assert not await attention.restricted(SCOPE)
    await attention.set_mode(SCOPE, "auto", 0)
    with pytest.raises(ActionDenied):
        await attention.check_dispatch(SCOPE, None)
    await attention.check_dispatch(SCOPE, None, "auto")
    await attention.set_mode(SCOPE, "ask", 1)
    with pytest.raises(ActionDenied):
        await attention.check_dispatch(SCOPE, None, "auto")
    await attention.check_dispatch(SCOPE, None, "ask")


async def test_tms_reminders_follow_verified_user_and_environment_not_dashboard_name(
    database, monkeypatch
):
    from astrbot.dashboard.services import auth_service

    auth = auth_service.AuthService(database, {})
    attention = auth.attention = Attention(database, {})
    monkeypatch.setattr(auth_service, "tms_base_url", lambda: "https://one.invalid")
    monkeypatch.setattr(auth_service, "data_base_url", lambda: "https://data.invalid")

    def sign_in(identity):
        auth._identity_generation += 1
        session = (
            f"session-{auth._identity_generation}",
            "dashboard",
            time.time() + 120,
        )
        return auth._owner_turn(
            {"auth_source": "tms", "tms_user_id": identity, "username": "dashboard"},
            session,
            auth._identity_generation,
        )

    first = sign_in("first")
    scope = ActionScope(first.owner, SCOPE.umo, SCOPE.session_id, first)
    await attention.add_reminder(scope, "备会", "整理材料", "origin")
    await attention.set_mode(scope, "ask", 0)
    second = sign_in("second")
    assert second.owner != first.owner
    assert not await attention.store.reminders(second.owner, attention.today())
    assert await attention.store.permission(second.owner, SCOPE.umo) == ("full", 0)
    with pytest.raises(ActionDenied):
        await attention.add_reminder(scope, "旧会话", "无效", "expired")
    again = sign_in("first")
    assert again.owner == first.owner
    assert len(await attention.store.reminders(again.owner, attention.today())) == 1
    monkeypatch.setattr(auth_service, "tms_base_url", lambda: "https://two.invalid")
    assert sign_in("first").owner != first.owner
