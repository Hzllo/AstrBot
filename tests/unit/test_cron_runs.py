"""Exercise the same task creation, trigger and receipt boundary as ChatUI."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from astrbot.builtin_stars.haulbot_attention.main import Main as AttentionPlugin
from astrbot.core.agent.events import ToolFinished, TurnStatus
from astrbot.core.astr_agent_runtime.tools.cron_tools import FutureTaskTool
from astrbot.core.attention import ActionScope, Attention
from astrbot.core.cron.manager import CronJobManager
from astrbot.core.db.po import CronRun
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.dashboard.services.cron_service import CronService, CronServiceError
from tests.fixtures.helpers import pending_approval

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def host(database):
    manager = CronJobManager(database)
    attention = Attention(database, {"timezone": "Asia/Shanghai"})
    attention.login = SimpleNamespace(owner="owner", current=lambda: True)
    scope = ActionScope("owner", "target:GroupMessage:room", "room", attention.login)
    queue = asyncio.Queue()
    ctx = SimpleNamespace(
        attention=attention,
        cron_manager=manager,
        get_config=lambda **_: {"timezone": "Asia/Shanghai"},
        get_event_queue=lambda: queue,
        get_platform_inst=lambda _: SimpleNamespace(
            meta=lambda: PlatformMetadata(id="target", name="test", description="")
        ),
    )
    service = CronService(SimpleNamespace(star_context=ctx, cron_manager=manager))
    event = SimpleNamespace(
        get_extra={"action_scope": scope}.get,
        unified_msg_origin=scope.umo,
        get_sender_id=lambda: "sender",
        role="member",
    )
    await manager.start(ctx)
    manager.scheduler.pause()
    try:
        yield SimpleNamespace(
            manager=manager,
            attention=attention,
            scope=scope,
            queue=queue,
            tool=SimpleNamespace(context=SimpleNamespace(context=ctx, event=event)),
            service=service,
            db=database,
        )
    finally:
        await manager.shutdown()


async def schedule(host, **changes):
    args = {
        "action": "create",
        "name": "群内早茶",
        "note": "在当前群里 @所有人，提醒大家吃早茶。",
        "run_once": True,
        "run_at": "2099-12-28T09:45:00+08:00",
    }
    args.update(changes)
    result = await FutureTaskTool().call(host.tool, **args)
    assert result.startswith("Scheduled future task")
    assert "this conversation" in result and host.scope.umo not in result
    (job,) = await host.manager.list_jobs()
    return job


async def test_standard_platform_keeps_original_session_and_does_not_save_chat_input(
    host,
):
    from pydantic import ValidationError

    from astrbot.dashboard.schemas import CronJobRequest

    host.scope.login.owns_chat_input = lambda _: True
    host.tool.context.event.message_obj = SimpleNamespace(
        message_str="Private chat input"
    )
    for field in ("operation", "group"):
        with pytest.raises(ValidationError):
            CronJobRequest.model_validate({field: "unused"})
    job = await schedule(host)
    assert job.payload["session"] == host.scope.umo
    assert not {"_owner_instruction", "_source_scope", "_platform"} & job.payload.keys()
    assert "Private chat input" not in str(job.payload)


async def test_scheduled_send_waits_for_real_result_and_survives_job_deletion(host):
    assert "reminder_title" not in FutureTaskTool().parameters["properties"]
    job = await schedule(host, expected_delivery="mention_all")
    await host.manager.shutdown()
    await host.manager.start(host.tool.context.context)
    host.manager.scheduler.pause()
    scheduled = host.manager.scheduler.get_job(job.job_id)
    task = asyncio.create_task(scheduled.func(*scheduled.args))
    event = await asyncio.wait_for(host.queue.get(), 2)
    assert event.source_id == job.job_id and event.unified_msg_origin == host.scope.umo
    assert job.payload["note"] in event.message_str
    assert not task.done()
    assert not await host.manager.list_jobs()
    assert not await host.service.list_runs(owner="other")
    assert not await host.service.list_runs(owner="")
    (running,) = await host.service.list_runs(owner="owner")
    assert running["status"] == "running"
    assert "owner" not in running
    assert not await host.attention.store.reminders("owner", host.attention.today())
    assert not await host.attention.store.inbox("owner")
    # An event that exits without doing anything is not proof of delivery.
    event.resolve_processing_receipt()
    await task
    (run,) = await host.service.list_runs(owner="owner")
    assert run["id"] == running["id"] and run["status"] == "failed"
    assert run["reason"] == "no_delivery"
    assert run["finished_at"] >= run["started_at"]
    assert not await host.manager.list_jobs()


async def test_agent_can_add_a_private_reminder_after_waking(host):
    job = await schedule(host, note="到点给我添加今日提醒，记得吃饭。")
    task = asyncio.create_task(host.manager._run_job(job.job_id))
    event = await asyncio.wait_for(host.queue.get(), 2)
    assert not await host.attention.store.reminders("owner", host.attention.today())
    plugin = object.__new__(AttentionPlugin)
    plugin.context = host.tool.context.context
    assert (
        await plugin.add_today_reminder(event, "吃饭", "记得吃饭")
        == "Added to today's reminders."
    )
    event.resolve_processing_receipt()
    await task
    (meal,) = await host.attention.store.reminders("owner", host.attention.today())
    await host.attention.store.acknowledge("owner", meal.id)
    assert not await host.attention.store.inbox("owner")
    assert host.queue.empty()
    (run,) = await host.service.list_runs(owner="owner")
    assert run["status"] == "completed"


async def test_restricted_job_shows_only_its_own_live_approval(host):
    await host.attention.set_mode(host.scope, "ask", 0)
    job = await schedule(host)
    task = asyncio.create_task(host.manager._run_job(job.job_id))
    event = await asyncio.wait_for(host.queue.get(), 2)
    auth = asyncio.create_task(
        host.attention.authorize(
            event.get_extra("action_scope"), name="send", preview="hello", key="test"
        )
    )
    item = await pending_approval(host.attention)
    (run,) = await host.service.list_runs(owner="owner")
    assert run["status"] == "waiting"
    await host.attention.decide("owner", item.id, item.version, True)
    approved = await auth
    await host.attention.finish(approved, "failed")
    event.set_extra("agent_failed", True)
    event.resolve_processing_receipt()
    await task
    (after,) = await host.service.list_runs(owner="owner")
    assert after["status"] == "failed"


async def test_previously_installed_private_job_never_becomes_an_outbound_job(host):
    await host.manager.shutdown()
    old = await host.db.create_cron_job(
        name="private",
        job_type="active_agent",
        cron_expression="0 12 * * *",
        payload={
            "reminder_title": "private",
            "note": "send this",
            "session": host.scope.umo,
            "_action_scope": await host.attention.snapshot(host.scope),
        },
    )
    await host.manager.start(host.tool.context.context)
    assert not host.manager.scheduler.get_job(old.job_id)
    assert not (await host.db.get_cron_job(old.job_id)).enabled
    with pytest.raises(CronServiceError):
        await host.service.run_job_now(old.job_id, owner="owner")
    with pytest.raises(CronServiceError):
        await host.service.update_job(old.job_id, {"enabled": True}, owner="owner")
    assert host.queue.empty()


async def test_recurrence_keeps_separate_results_and_redacts_errors(host):
    handler = AsyncMock(side_effect=[RuntimeError("personal data"), None])
    job = await host.manager.add_basic_job(
        name="workbench", cron_expression="0 12 * * *", handler=handler, persistent=True
    )
    for _ in range(2):
        await host.manager._run_job(job.job_id)
    assert handler.await_count == 2
    assert host.manager.scheduler.get_job(job.job_id)
    rows = await host.service.list_runs(owner="owner")
    assert [r["status"] for r in rows] == ["completed", "failed"]
    assert "personal data" not in str(rows)
    assert await host.service.list_runs(owner="owner", before=rows[0]["id"]) == rows[1:]


async def test_wrong_login_fails_closed_and_keeps_run(host):
    job = await schedule(host)
    host.attention.login = SimpleNamespace(owner="other", current=lambda: True)
    await host.manager._run_job(job.job_id)
    assert host.queue.empty()
    (run,) = await host.service.list_runs(owner="owner")
    assert run["status"] == "failed" and run["reason"] == "account"
    assert not await host.service.list_runs(owner="other")


async def test_decision_is_separate_from_send_evidence(host):
    job = await schedule(host, expected_delivery="message")
    task = asyncio.create_task(host.manager._run_job(job.job_id))
    event = await asyncio.wait_for(host.queue.get(), 2)
    plugin = object.__new__(AttentionPlugin)
    plugin.context = host.tool.context.context
    await plugin.report_bot_item(event, "群发", "请核对收件人", "needs_you")
    event.resolve_processing_receipt()
    await task
    (item,) = await host.attention.store.inbox("owner")
    (pending,) = await host.service.list_runs(owner="owner")
    assert pending["status"] == "waiting" and pending["finished_at"] is None
    await host.attention.store.change(item, status="done")
    (closed,) = await host.service.list_runs(owner="owner")
    assert closed["status"] == "unknown" and closed["finished_at"]
    assert not closed["message_id"]


@pytest.mark.parametrize("expected", [None, "message"])
async def test_adapter_can_require_delivery_evidence_even_if_another_tool_succeeds(
    host, expected
):
    job = await schedule(host, expected_delivery=expected)
    task = asyncio.create_task(host.manager._run_job(job.job_id))
    event = await asyncio.wait_for(host.queue.get(), 2)
    execution = event.get_extra("cron_execution")
    execution.require_message_id = True
    execution.send_tools.add("adapter_send")
    execution.observe_tool(
        "adapter_send",
        ToolFinished(execution_id="1", call_id="2", status=TurnStatus.COMPLETED),
        "ok",
    )
    event._has_send_oper = True
    event.get_extra("cron_execution").observe_tool(
        "add_today_reminder",
        ToolFinished(execution_id="1", call_id="1", status=TurnStatus.COMPLETED),
        "ok",
    )
    event.resolve_processing_receipt()
    await task
    (run,) = await host.service.list_runs(owner="owner")
    assert run["status"] == "failed" and run["reason"] == "no_delivery"


async def test_consumption_is_atomic_and_interrupted_execution_never_replays(host):
    job = await schedule(host)
    run = CronRun(
        job_id=job.job_id,
        name=job.name,
        owner="owner",
        session=host.scope.umo,
        started_at=datetime.now(UTC).timestamp(),
    )
    assert await host.manager.history.begin(run, consume=job)
    assert not await host.manager.history.begin(run, consume=job)
    await host.manager.shutdown()
    await host.manager.start(host.tool.context.context)
    (interrupted,) = await host.service.list_runs(owner="owner")
    assert interrupted["status"] == "unknown" and interrupted["reason"] == "interrupted"
    assert not await host.manager.list_jobs() and host.queue.empty()


async def test_real_scheduler_records_missed_and_manual_one_shot_runs(host):
    job = await schedule(host)
    task = asyncio.create_task(host.manager.run_job_now(job.job_id))
    event = await asyncio.wait_for(host.queue.get(), 2)
    event.resolve_processing_receipt()
    await task
    assert await host.db.get_cron_job(job.job_id)
    missed_time = datetime.now(UTC) - timedelta(minutes=8)
    await host.manager.update_job(
        job.job_id, payload={**job.payload, "run_at": missed_time.isoformat()}
    )
    host.manager.scheduler.resume()
    async with asyncio.timeout(3):
        while True:
            runs = await host.service.list_runs(owner="owner")
            if len(runs) == 2 and runs[0]["finished_at"]:
                break
            await asyncio.sleep(0.02)
    assert [r["reason"] for r in runs] == ["missed", "no_action"]
    assert not await host.manager.list_jobs() and host.queue.empty()


async def test_queued_date_trigger_cannot_claim_a_rescheduled_task(host):
    job = await schedule(host)
    old = host.manager.scheduler.get_job(job.job_id)
    later = "2099-12-28T11:45:00+08:00"
    await host.service.update_job(job.job_id, {"run_at": later}, owner="owner")
    await asyncio.wait_for(old.func(*old.args), 1)
    assert (await host.db.get_cron_job(job.job_id)).payload["run_at"] == later
    assert not await host.service.list_runs(owner="owner")
    assert host.queue.empty()


async def test_chat_task_cannot_move_or_rebind_an_inconsistent_session(host):
    job = await schedule(host)
    other = "target:GroupMessage:other"
    with pytest.raises(CronServiceError, match="source session"):
        await host.service.update_job(job.job_id, {"session": other}, owner="owner")
    saved = {**job.payload, "session": other}
    await host.db.update_cron_job(job.job_id, payload=saved)
    with pytest.raises(CronServiceError, match="source session"):
        await host.service.update_job(job.job_id, {"name": "rename"}, owner="owner")
    assert (await host.db.get_cron_job(job.job_id)).payload == saved
