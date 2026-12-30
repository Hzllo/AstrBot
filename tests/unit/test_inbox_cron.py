"""Owner scheduling through ChatUI and actual inbox answer events."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from astrbot.core.agent_wakeup import wake_main_agent
from astrbot.core.astr_agent_runtime.inbox import prepare_inbox
from astrbot.core.astr_agent_runtime.tools.cron_tools import FutureTaskTool
from astrbot.core.cron.manager import CronJobManager
from astrbot.core.platform.message_session import build_webchat_unified_msg_origin
from astrbot.dashboard.schemas import InboxDecisionRequest
from astrbot.dashboard.services.attention_service import AttentionService
from tests.test_feishu_employee import adapter as adapter
from tests.test_feishu_employee import employee_chat, inbound
from tests.test_feishu_employee import reply_context as reply_context

pytestmark = pytest.mark.asyncio
REQUEST = "请每天九点检查 Group 群有没有人 @我。"
SCHEDULE = {
    "action": "create",
    "note": "检查指定群的新提及",
    "cron_expression": "0 9 * * *",
}


@pytest_asyncio.fixture
async def task_chat(database, adapter, reply_context, request):
    ctx = reply_context
    ctx.get_event_queue = lambda: adapter._event_queue
    ctx.get_config = lambda **_: {"timezone": "Asia/Shanghai"}
    ctx.cron_manager = CronJobManager(database)
    ctx.cron_manager.ctx = ctx
    ctx.cron_manager._schedule_job = AsyncMock()
    ctx.llm_generate.return_value = SimpleNamespace(
        completion_text='{"kind":"mentions","group":"Group"}'
    )
    session = await database.create_platform_session(
        "owner", getattr(request, "param", "employee"), "cid"
    )
    service = AttentionService(
        SimpleNamespace(
            core_lifecycle=SimpleNamespace(star_context=ctx),
            db=database,
            resolve_bot_session_umo=AsyncMock(return_value=None),
            _bot_configs=lambda: [adapter.config],
        ),
        "owner",
        ctx.attention.login,
    )

    async def turn(prompt: str, answer: str | None = None) -> SimpleNamespace:
        event = employee_chat(
            adapter,
            ctx,
            prompt,
            _bot_umo=build_webchat_unified_msg_origin(session),
            _employee_chat=False,
        )
        scope = await ctx.attention.bind(event)
        if answer:
            prepare_inbox(event)
            item = await ctx.attention.report(
                scope,
                title="任务",
                content="确认这项安排吗？",
                status="needs_you",
                task_context=event.get_extra("inbox_turn").task_context,
            )
            await service.decide(
                item.id,
                InboxDecisionRequest(
                    action="answer", version=item.version, answer=answer
                ),
            )
            event = await asyncio.wait_for(ctx.get_event_queue().get(), 2)
        return SimpleNamespace(context=SimpleNamespace(context=ctx, event=event))

    yield turn
    await ctx.attention.drain()


@pytest.mark.parametrize(
    ("instruction", "answer"),
    [(REQUEST, "是"), ("请每天九点检查指定群有没有人 @我。", "Group 群")],
)
async def test_inbox_answer_schedules_original_request(
    task_chat, reply_context, instruction, answer
):
    context = await task_chat(instruction, answer)
    receipt = await FutureTaskTool().call(context, **SCHEDULE)
    assert receipt.startswith("Scheduled future task"), receipt
    (job,) = await reply_context.cron_manager.list_jobs()
    decision = json.loads(reply_context.llm_generate.await_args.kwargs["prompt"])
    saved = job.payload["_owner_instruction"]
    assert decision["owner"] == saved
    assert saved.splitlines() == [instruction, answer]
    assert job.payload["sender_id"] == "owner"
    assert (
        job.payload["_source_scope"]["umo"] == context.context.event.unified_msg_origin
    )
    assert job.payload["session"] == "employee:GroupMessage:tenant/self/oc_chat/"


async def test_schedule_cannot_take_the_target_from_the_model_note(
    task_chat, reply_context
):
    context = await task_chat("请每天九点检查指定群有没有人 @我。", "是")
    result = await FutureTaskTool().call(
        context, **{**SCHEDULE, "note": "检查 Group 群的新提及"}
    )
    assert "CRON_UNIQUE_TARGET_REQUIRED" in result
    assert not await reply_context.cron_manager.list_jobs()


@pytest.mark.parametrize("task_chat", ["webchat"], indirect=True)
async def test_plain_chat_answer_preserves_task_creator_without_saving_private_input(
    task_chat,
    reply_context,
):
    tool = FutureTaskTool()
    prompt = "请每天九点提醒我休息。"
    original = await task_chat(prompt)
    receipt = await tool.call(
        original, action="create", note="休息", cron_expression="0 9 * * *"
    )
    (job,) = await reply_context.cron_manager.list_jobs()
    assert job.job_id in receipt and "_owner_instruction" not in job.payload
    answer = await task_chat("修改休息任务的名称。", "上午休息")
    assert job.job_id in await tool.call(answer, action="list")
    result = await tool.call(answer, action="edit", job_id=job.job_id, name="上午休息")
    assert result.startswith("Updated future task"), result
    (edited,) = await reply_context.cron_manager.list_jobs()
    assert edited.name == "上午休息" and edited.payload == job.payload
    reply_context.llm_generate.assert_not_awaited()


async def test_empty_chat_input_allows_listing_but_cannot_delete_a_bound_job(
    task_chat, reply_context
):
    tool = FutureTaskTool()
    original = await task_chat(REQUEST)
    await tool.call(original, **SCHEDULE)
    (job,) = await reply_context.cron_manager.list_jobs()
    context = await task_chat("")
    assert job.job_id in await tool.call(context, action="list")
    result = await tool.call(context, action="delete", job_id=job.job_id)
    assert result.startswith("error:")
    assert await reply_context.cron_manager.db.get_cron_job(job.job_id)


async def test_inbox_answer_lists_and_edits_original_task(task_chat, reply_context):
    tool = FutureTaskTool()
    original = await task_chat(REQUEST)
    assert (await tool.call(original, **SCHEDULE)).startswith("Scheduled future task")
    (job,) = await reply_context.cron_manager.list_jobs()
    assert job.payload["_owner_instruction"] == REQUEST
    change = "把刚才的巡查改到每天十点。"
    answer = await task_chat(change, "是")
    assert job.job_id in await tool.call(answer, action="list")
    reply_context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"kind":"mentions"}'
    )
    receipt = await tool.call(
        answer, action="edit", job_id=job.job_id, cron_expression="0 10 * * *"
    )
    assert receipt.startswith("Updated future task"), receipt
    decision = json.loads(reply_context.llm_generate.await_args.kwargs["prompt"])
    assert decision["owner"] == REQUEST
    assert change in decision["schedule"]["change_request"]
    (edited,) = await reply_context.cron_manager.list_jobs()
    assert edited.cron_expression == "0 10 * * *"
    assert edited.payload == job.payload


@pytest.mark.parametrize("source", ["external", "cron", "inbox"])
async def test_only_owner_input_can_schedule_employee_tasks(
    task_chat, reply_context, adapter, source
):
    ctx = reply_context
    context = await task_chat(REQUEST)
    if source == "external":
        event = adapter.create_inbound_event(inbound())
        await ctx.attention.bind(event)
    else:
        # A reply to a canceled approval has no claimed task.
        scope = context.context.event.get_extra("action_scope")
        await wake_main_agent(
            ctx,
            umo=scope.umo,
            source=source,
            source_id="job",
            action_scope=scope,
            role="admin",
            owner_username="owner" if source == "inbox" else None,
            user_prompt=REQUEST,
        )
        event = await asyncio.wait_for(ctx.get_event_queue().get(), 2)
    context.context.event = event
    receipt = await FutureTaskTool().call(context, **SCHEDULE)
    assert "CRON_OWNER_INSTRUCTION_REQUIRED" in receipt
    assert not await ctx.cron_manager.list_jobs()
    ctx.llm_generate.assert_not_awaited()
    adapter.worker.request.assert_not_awaited()
