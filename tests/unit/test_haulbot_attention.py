"""Owner, timing and side-effect boundaries for HaulBot attention features."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from astrbot.builtin_stars.haulbot_attention.main import Main
from astrbot.core.attention import ActionDenied, ActionScope, Attention
from astrbot.core.cron.manager import CronJobManager
from astrbot.core.db.attention import ItemConflict
from astrbot.core.operation_approval import (
    operation_label,
    outbound,
    plugin_level,
    preview,
)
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
        monkeypatch.setattr(attention, "approval_deadline", lambda _, now: now + 0.15)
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


async def test_approval_uses_assistant_profile_and_keeps_original_deadline(
    database, monkeypatch
):
    from astrbot.core.config.default import CONFIG_METADATA_2
    from astrbot.dashboard.services.config_service import validate_config

    profiles = {
        SCOPE.umo: {
            "provider_settings": {
                "approval_time_limited": True,
                "approval_timeout_minutes": 45,
            }
        }
    }
    attention = Attention(database, {}, profiles.__getitem__)
    await attention.set_mode(SCOPE, "ask", 0)
    for limited in (True, False):
        task = asyncio.create_task(
            attention.authorize(SCOPE, name="op", preview="draft", key="hash")
        )
        item = await pending_approval(attention)
        if limited:
            assert item.expires == item.updated + 45 * 60
        else:
            assert item.expires is None
        profiles[SCOPE.umo]["provider_settings"]["approval_time_limited"] = not limited
        with monkeypatch.context() as patch:
            patch.setattr(
                "astrbot.core.attention.time",
                SimpleNamespace(
                    time=lambda: item.updated + (600 if limited else 86400)
                ),
            )
            await attention.decide("owner", item.id, 1, True)
            approved = await task
            await attention.check_dispatch(SCOPE, approved)
            await attention.finish(approved, "done")
    data = {"provider_settings": {"approval_timeout_minutes": "45"}}
    errors, saved = validate_config(data, CONFIG_METADATA_2, is_core=True)
    assert not errors and saved["provider_settings"]["approval_timeout_minutes"] == 45
    for value in (0, -2, False, True, 2.5, None, "soon", "1.5", 10**10):
        data = {"provider_settings": {"approval_timeout_minutes": value}}
        assert validate_config(data, CONFIG_METADATA_2, is_core=True)[0]


async def test_approval_at_the_deadline_and_delayed_dispatch_are_blocked(
    database, monkeypatch
):
    settings = {"approval_time_limited": True, "approval_timeout_minutes": 1}
    attention = Attention(database, {"provider_settings": settings})
    await attention.set_mode(SCOPE, "ask", 0)
    now = time.time()
    monkeypatch.setattr("astrbot.core.attention.time", SimpleNamespace(time=lambda: now))
    for already_approved in (False, True):
        task = asyncio.create_task(
            attention.authorize(SCOPE, name="op", preview="draft", key="hash")
        )
        item = await pending_approval(attention)
        assert item.expires == now + 60
        if already_approved:
            await attention.decide("owner", item.id, item.version, True)
            approved = await task
            now = item.expires
            with pytest.raises(ActionDenied):
                await attention.check_dispatch(SCOPE, approved)
            await attention.finish(approved, "expired")
        else:
            now = item.expires
            with pytest.raises(ItemConflict):
                await attention.decide("owner", item.id, item.version, True)
            with pytest.raises(ActionDenied):
                await task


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
    assert not await attention.store.inbox("owner", pending_umo="another")
    due = (await attention.store.inbox("owner", pending_umo=SCOPE.umo))[0]
    assert due.status == "needs_you" and due.version == waiting.version + 2
    assert (await attention.store.inbox("owner"))[0].version == due.version
    assert not await attention.store.reminders("owner", attention.today())


async def test_scheduled_agent_task_is_owner_scoped(database):
    attention = Attention(database, {})
    ctx = SimpleNamespace(attention=attention)
    manager = CronJobManager(database)
    service = CronService(SimpleNamespace(star_context=ctx, cron_manager=manager))
    await manager.start(ctx)
    try:
        job = await service.create_job(
            {
                "name": "午餐",
                "session": SCOPE.umo,
                "note": "今日记得吃饭",
                "cron_expression": "0 12 * * *",
                "timezone": "UTC",
            },
            owner="owner",
        )
        assert "_action_scope" not in job["payload"]
        assert not await service.list_jobs(owner="other")
        with pytest.raises(CronServiceError):
            await service.delete_job(job["job_id"], owner="other")
        assert not await attention.store.reminders("owner", attention.today())
    finally:
        await manager.shutdown()


async def test_no_model_supplied_risk_label_or_secret_in_preview():
    tool = SimpleNamespace(
        name="add_today_reminder", handler_module_path="external.plugin", safe="ask"
    )
    assert plugin_level(tool) == "full"
    assert operation_label(tool) is None
    spec = tool.mcp_tool = SimpleNamespace(
        annotations=SimpleNamespace(title="查询运单")
    )
    assert operation_label(SimpleNamespace(_wrapped=tool)) == "查询运单"
    spec.title = "  预约提货  "
    assert operation_label(tool) == "预约提货"
    for bad in (
        "cookie",
        "x" * 101,
        "first\nsecond",
        '{"name": "value"}',
        tool.name,
        "Bearer example",
    ):
        spec.title = bad
        assert operation_label(tool) is None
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
    login = SimpleNamespace(owner="owner", current=lambda: True, chat_role="admin")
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
    direct = await attention.report(
        SCOPE, title="Budget", content="Which currency?", status="needs_you"
    )
    tasks = {row["id"]: row for row in await service.inbox()}
    assert tasks[item.id]["session_id"] == tasks[direct.id]["session_id"] == "room"
    assert tasks[item.id]["thread_id"] == thread.thread_id
    assert tasks[direct.id]["thread_id"] is None
    delegated = await attention.report(
        SCOPE, title="Delegate", content="Review reply", status="needs_you"
    )
    await attention.store.change(
        delegated, delivery={"recipient": "team", "draft": "Review"}
    )
    # A composer check never queries a platform worker or a sibling conversation.
    assert await service.inbox(thread.thread_id) == [tasks[item.id]]
    assert await service.inbox("room") == [tasks[direct.id]]
    resume = AsyncMock()
    monkeypatch.setattr(
        "astrbot.dashboard.services.attention_service.wake_main_agent", resume
    )
    await service.decide(
        item.id, InboxDecisionRequest(action="answer", version=1, answer="下午")
    )
    resume.assert_awaited_once()
    assert resume.await_args.kwargs["role"] == login.chat_role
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


async def test_scheduled_chat_task_keeps_its_original_owner_and_session(database):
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
        stored = await database.get_cron_job(job.job_id)
        assert stored.payload["_action_scope"] == await attention.snapshot(scope)
        assert not await attention.store.reminders("owner", attention.today())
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
    from astrbot.core.operation_approval import approval_result, tool_preview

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
    assert approval_result(tool, []) == "unknown"
    assert approval_result(tool, ["发送结果未知"]) == "unknown"
    assert approval_result(tool, ['{"message_id":null}']) == "unknown"
    assert approval_result(tool, ['{"message_id":"test-receipt"}']) == "done"
    assert approval_result(tool, ["error: invalid recipient"]) == "failed"


async def test_message_preview_shows_text_mentions_and_attachments_in_send_order():
    from astrbot.core.astr_agent_runtime.tools.message_tools import (
        SendMessageToUserTool,
    )
    from astrbot.core.operation_approval import tool_preview

    tool = SendMessageToUserTool()
    outgoing = {
        "messages": [
            {"type": "mention_user", "mention_user_id": "dispatch"},
            {"type": "plain", "text": '{"messages":[]}'},
            {"type": "file", "text": "送货单", "path": "order.pdf"},
            {"type": "image", "url": "https://test.invalid/photo?token=example"},
        ]
    }
    summary, target = tool_preview(tool, outgoing, SCOPE.umo)
    assert target == SCOPE.umo
    assert summary.splitlines() == [
        "@dispatch",
        '{"messages":[]}',
        "送货单",
        "📎 order.pdf",
        "📎 https://test.invalid/photo?token=•••",
    ]
    with pytest.raises(ActionDenied):
        tool_preview(tool, {"messages": [None]}, SCOPE.umo)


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


async def test_upgrade_keeps_existing_inbox_questions_and_new_suggestions(database):
    from sqlalchemy import text

    attention = Attention(database, {})
    question = await attention.report(
        SCOPE, title="提货", content="哪个时段？", status="needs_you"
    )
    async with database.engine.begin() as conn:
        await conn.execute(text("ALTER TABLE inbox_items DROP COLUMN recommendation"))
        await conn.execute(text("ALTER TABLE inbox_items DROP COLUMN suggestions"))
        await conn.execute(text("ALTER TABLE inbox_items DROP COLUMN delivery"))
        await conn.execute(text("ALTER TABLE inbox_items DROP COLUMN task_context"))
    await database.initialize()
    restored = await attention.store.get("owner", question.id, question.version)
    assert restored.content == question.content and restored.suggestions == []
    assert restored.delivery is None and restored.recommendation is None
    assert restored.task_context is None
    await attention.store.change(
        restored, suggestions=["上午", "下午"], recommendation="上午有空档"
    )
    await database.initialize()
    (item,) = await attention.store.inbox("owner")
    assert item.suggestions == ["上午", "下午"] and item.recommendation == "上午有空档"


async def test_suggested_answers_are_bound_to_the_visible_question(database):
    attention = Attention(database, {})
    plugin = object.__new__(Main)
    plugin.context = SimpleNamespace(attention=attention)
    event = SimpleNamespace(get_extra={"action_scope": SCOPE}.get)
    await plugin.report_bot_item(
        event,
        "预约时段",
        "希望什么时候送到？",
        "needs_you",
        suggestions=[" 上午 9 点 ", "下午 3 点"],
        recommendation="上午有空档",
    )
    (question,) = await Attention(database, {}).store.inbox("owner")
    assert question.suggestions == ["上午 9 点", "下午 3 点"]
    assert question.recommendation == "上午有空档"
    with pytest.raises(ValueError):
        await attention.report(
            SCOPE,
            title="title",
            content="text",
            status="needs_you",
            recommendation="no choices",
        )
    for bad in ("yes", [""], ["a", " a "], [1], ["x" * 81], ["a", "b", "c", "d", "e"]):
        with pytest.raises(ValueError):
            await attention.report(
                SCOPE,
                title="title",
                content="text",
                status="needs_you",
                suggestions=bad,
            )
    with pytest.raises(ValueError):
        await attention.report(
            SCOPE, title="title", content="text", status="done", suggestions=["yes"]
        )
    updated = await attention.report(
        SCOPE,
        title="时间",
        content="换个时段？",
        status="needs_you",
        item_id=question.id,
        version=question.version,
    )
    assert not updated.suggestions and updated.recommendation is None


@pytest.mark.parametrize("queue_unavailable", [False, True])
async def test_approval_reply_cancels_host_send_and_only_wakes_source_once(
    database, monkeypatch, queue_unavailable
):
    from unittest.mock import AsyncMock

    from astrbot.dashboard.schemas import InboxDecisionRequest
    from astrbot.dashboard.services.attention_service import AttentionService

    await database.create_platform_session(
        creator="user", platform_id="webchat", session_id="room", is_group=0
    )
    login = SimpleNamespace(owner="owner", current=lambda: True, chat_role="member")
    attention = Attention(database, {})
    await attention.set_mode(SCOPE, "ask", 0)
    ctx = SimpleNamespace(attention=attention)
    service = AttentionService(
        SimpleNamespace(
            core_lifecycle=SimpleNamespace(star_context=ctx),
            db=database,
            resolve_bot_session_umo=AsyncMock(return_value=None),
        ),
        "user",
        login,
    )
    wake = AsyncMock()
    monkeypatch.setattr(
        "astrbot.dashboard.services.attention_service.wake_main_agent", wake
    )

    async def send():
        async with outbound(attention, SCOPE, "recipient", "draft", "run"):
            pytest.fail("custom replies never authorize a send")

    task = asyncio.create_task(send())
    item = await pending_approval(attention)
    decision = InboxDecisionRequest(action="answer", version=1, answer="改到下周")
    with pytest.raises(ItemConflict):
        await attention.decide("other", item.id, 1, False, answer="change")
    with pytest.raises(ItemConflict):
        await attention.decide("owner", item.id, 2, False, answer="change")
    assert not task.done()
    if queue_unavailable:
        from astrbot.dashboard.responses import ApiError

        wake.side_effect = ValueError("Platform unavailable.")
        with pytest.raises(ApiError):
            await service.decide(item.id, decision)
    else:
        await service.decide(item.id, decision)
    with pytest.raises(ActionDenied):
        await task
    with pytest.raises(ItemConflict):
        await service.decide(item.id, decision)
    with pytest.raises(ItemConflict):
        await attention.decide("owner", item.id, 1, True)
    wake.assert_awaited_once()
    args = wake.await_args.kwargs
    assert args["role"] == login.chat_role
    assert args["umo"] == SCOPE.umo
    assert args["action_scope"].limit == "ask"
    assert "改到下周" in args["user_prompt"]
    assert "draft" not in args["user_prompt"]
    (closed,) = await service.inbox()
    assert closed["status"] == "canceled" and closed["answer"] == "改到下周"
    assert not closed["content"] and not closed["target"]


async def test_unknown_can_only_be_archived_by_its_owner_without_dispatch(database):
    from unittest.mock import AsyncMock

    from astrbot.dashboard.schemas import InboxDecisionRequest
    from astrbot.dashboard.services.attention_service import AttentionService

    attention = Attention(database, {})
    context = SimpleNamespace(attention=attention, get_platform_inst=AsyncMock())
    chat = SimpleNamespace(core_lifecycle=SimpleNamespace(star_context=context))
    service = AttentionService(
        chat, "user", SimpleNamespace(owner=SCOPE.owner, current=lambda: True)
    )
    await attention.set_mode(SCOPE, "ask", 0)

    async def send():
        async with outbound(attention, SCOPE, "group", "draft", "one"):
            raise TimeoutError

    task = asyncio.create_task(send())
    approval = await pending_approval(attention)
    await attention.decide("owner", approval.id, 1, True)
    with pytest.raises(TimeoutError):
        await task
    (item,) = await attention.store.inbox("owner")
    assert item.status == "unknown"
    decision = InboxDecisionRequest(action="archive", version=item.version)
    other = AttentionService(
        chat, "other", SimpleNamespace(owner="other", current=lambda: True)
    )
    with pytest.raises(ItemConflict):
        await other.decide(item.id, decision)
    for action in ("approve", "send", "cancel"):
        with pytest.raises(ItemConflict):
            await service.decide(
                item.id, InboxDecisionRequest(action=action, version=item.version)
            )
    await service.decide(item.id, decision)
    with pytest.raises(ItemConflict):
        await service.decide(item.id, decision)
    (row,) = await attention.store.inbox("owner")
    assert row.status == "archived"
    assert not await attention.store.inbox("owner", closed_limit=0)
    context.get_platform_inst.assert_not_called()


@pytest.mark.parametrize(
    "exit_type,expected",
    [
        ("failed", "failed"),
        ("stopped", "unknown"),
        ("no_report", "unknown"),
        ("waiting", "waiting"),
        ("needs_you", "needs_you"),
        ("done", "done"),
    ],
)
async def test_only_unsettled_work_of_this_turn_is_reconciled(
    database, exit_type, expected
):
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.platform.astrbot_message import AstrBotMessage
    from astrbot.core.platform.platform_metadata import PlatformMetadata
    from astrbot.core.platform.message_type import MessageType

    attention = Attention(database, {})
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    event = AstrMessageEvent(
        "work",
        message,
        PlatformMetadata(id="webchat", name="webchat", description=""),
        "webchat!user!room",
    )
    event.set_extra("action_scope", SCOPE)
    plugin = object.__new__(Main)
    plugin.context = SimpleNamespace(attention=attention)
    other = await attention.report(
        SCOPE, title="Other", content="Still running", status="working"
    )
    await plugin.report_bot_item(event, "Test", "Start", "working")
    item = (await attention.store.inbox(SCOPE.owner))[0]
    assert item.status == "working"
    await plugin.report_bot_item(
        event, "Test", "Progress", "working", item.id, item.version
    )
    if exit_type in ("done", "waiting", "needs_you"):
        await plugin.report_bot_item(
            event, "Test", "Final", exit_type, item.id, item.version + 1
        )
    event.resolve_processing_receipt(
        error=RuntimeError("failed") if exit_type == "failed" else None,
        cancelled=exit_type == "stopped",
    )
    await asyncio.gather(*attention.running)
    states = {row.id: row.status for row in await attention.store.inbox(SCOPE.owner)}
    assert states == {other.id: "working", item.id: expected}
    await attention.store.recover()
    states = {row.id: row.status for row in await attention.store.inbox(SCOPE.owner)}
    assert states == {other.id: "unknown", item.id: expected}
