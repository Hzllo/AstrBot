"""Owner rule management from native chat turns and their resumed tasks."""

import asyncio
import json
from functools import partial
from unittest.mock import AsyncMock

import pytest

from astrbot.builtin_stars.haulbot_feishu_employee.main import Main
from astrbot.core.agent.tool import FunctionTool
from astrbot.core.astr_agent_runtime.main_session import MainAgentSession
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.provider.entities import LLMResponse
from astrbot.core.star.star_handler import star_handlers_registry
from astrbot.dashboard.schemas import InboxDecisionRequest
from tests.fixtures.helpers import pending_approval
from tests.test_feishu_employee import adapter as adapter
from tests.unit.test_inbox_followup import chat as chat
from tests.unit.test_inbox_followup import reply, report_call
from tests.unit.test_inbox_followup import waking as waking

pytestmark = pytest.mark.asyncio


def invoke(name, **kwargs):
    return LLMResponse(
        role="assistant",
        tools_call_name=[name],
        tools_call_args=[kwargs],
        tools_call_ids=[name],
    )


@pytest.mark.parametrize("platform", ["webchat", "employee"])
@pytest.mark.parametrize("mode", ["ask", "auto", "full"])
async def test_owner_confirms_a_group_rule_on_the_original_task(
    chat, waking, database, adapter, monkeypatch, platform, mode
):
    ctx = chat.context
    ctx.get_db.return_value = database
    ctx.get_config()["platform"] = [adapter.config]
    ctx.get_current_chat_provider_id = AsyncMock(return_value="offline")
    ctx.llm_generate = AsyncMock(return_value=reply('{"explicit":true}'))
    plugin = Main(ctx)
    plugin.connection = connection = adapter.connection
    connection.adapters["employee"] = adapter
    connection.cli_identity = AsyncMock(return_value=adapter.employee_status["account"])
    connection.targets = AsyncMock(
        return_value={"items": adapter.config["group_targets"]}
    )
    for entry in star_handlers_registry.get_handlers_by_module_name(Main.__module__):
        monkeypatch.setattr(entry, "handler", partial(entry.handler, plugin))
    for name in ("feishu_search_targets", "feishu_reply_rule"):
        handler = getattr(plugin, name)
        ctx.get_llm_tool_manager().func_list.append(
            FunctionTool(
                name=name,
                description=handler.__doc__,
                parameters={"type": "object", "properties": {}},
                handler=handler,
                handler_module_path=Main.__module__,
            )
        )
    session = chat.session
    scope = chat.scope
    if platform == "employee":
        await database.create_platform_session("user", platform, "local")
        chat.service.chat._bot_configs = lambda: [adapter.config]
        ctx.get_platform_inst.return_value.meta.return_value = adapter.meta()
        scope = await chat.service.session_scope("local")
        cid = await ctx.conversation_manager.new_conversation(scope.umo)
        session = MainAgentSession(chat.session.runtime, cid, scope.umo)
    instruction = "以后群里询问进度时，先查询再自动回复。"
    waiver = "不用 @我也回复。"
    if platform == "employee":
        if mode != "full":
            instruction += waiver
        ctx.llm_generate.return_value = reply(
            '{"explicit":true,"unmentioned":"不用 @我也回复"}'
        )
    source = chat.source(instruction)
    source.session = MessageSession.from_str(scope.umo)
    source.set_extra("view_session_id", scope.session_id)
    await waking.process(source)
    question = {
        "status": "needs_you",
        "title": "群回复规则",
        "content": "确认设置 Group 群吗？",
        "requires_delivery": False,
    }
    try:
        await chat.send(
            "",
            invoke("feishu_search_targets", kind="group"),
            reply(question["content"]),
            reply(json.dumps(question)),
            event=source,
            run_session=session,
        )
        assert "oc_chat" in str(chat.provider.text_chat.await_args_list[1].kwargs)
        (item,) = await ctx.attention.store.inbox("owner")
        assert item.task_context["instruction"] == instruction
        if platform == "employee" and mode == "full":
            first = await chat.answer(item, waiver)
            await waking.process(first)
            await chat.send(
                "",
                report_call(title="群回复规则", content="查找中", status="working"),
                report_call(
                    title="群回复规则", content="目标是 Group 吗？", status="needs_you"
                ),
                reply("目标是 Group 吗？"),
                event=first,
                run_session=session,
            )
            (updated,) = await ctx.attention.store.inbox("owner")
            assert updated.id == item.id and updated.status == "needs_you"
            item = updated
        await ctx.attention.set_mode(scope, mode, 0)
        event = await chat.answer(item, "是，就设置这个群")
        await waking.process(event)
        progress = (
            [report_call(title="群回复规则", content="正在核对", status="working")]
            if mode == "full"
            else []
        )
        turn = asyncio.create_task(
            chat.send(
                "",
                *progress,
                invoke(
                    "feishu_reply_rule",
                    operation="set",
                    target="oc_chat",
                    condition="询问进度",
                    action="auto",
                    include_unmentioned=platform == "employee",
                ),
                reply("已保存。"),
                reply(
                    '{"status":"done","title":"群规则","content":"已保存","requires_delivery":false}'
                ),
                event=event,
                run_session=session,
            )
        )
        if mode != "full":
            approval = await pending_approval(ctx.attention)
            assert approval.title == "feishu_reply_rule"
            ctx.llm_generate.assert_not_awaited()
            await chat.service.decide(
                approval.id,
                InboxDecisionRequest(action="approve", version=approval.version),
            )
        await turn
        tools = [
            m
            for m in chat.provider.text_chat.await_args_list[-2].kwargs["contexts"]
            if m["role"] == "tool"
        ]
        assert "rule_id" in str(tools), tools
        data = json.loads(ctx.llm_generate.await_args.kwargs["prompt"])
        assert instruction in data["owner"] and item.content not in data["owner"]
        assert data["question"] == item.content
        if platform == "employee":
            assert data["owner"].count(waiver) == 1
        assert "是，就设置这个群" in data["owner"]
        assert data["target"] == "Group"
        saved = json.loads(
            await plugin.feishu_reply_rule(source, "list", target="Group")
        )
        (rule,) = saved["rules"].values()
        assert rule["condition"] == "询问进度"
        assert rule["include_unmentioned"] == (platform == "employee")
        (resolved,) = [
            i for i in await ctx.attention.store.inbox("owner") if i.kind == "task"
        ]
        assert resolved.id == item.id and resolved.status == "done"
        if platform == "employee":
            adapter.worker.request.assert_awaited_once_with(
                "routes.configure",
                {"routes": [{**adapter.route, "unmentioned_group_ids": ["oc_chat"]}]},
            )
        else:
            adapter.worker.request.assert_not_awaited()
    finally:
        if session is not chat.session:
            await session.close()


@pytest.mark.parametrize("cause", ["closed", "logout"])
async def test_a_closed_or_signed_out_answer_cannot_save_a_rule(
    chat, database, adapter, cause
):
    ctx = chat.context
    ctx.get_db.return_value = database
    plugin = Main(ctx)
    plugin.connection = connection = adapter.connection
    connection.adapters["employee"] = adapter
    connection.cli_identity = AsyncMock(return_value=adapter.employee_status["account"])
    ctx.get_current_chat_provider_id = AsyncMock(return_value="offline")
    item = await ctx.attention.report(
        chat.scope, title="群规则", content="确认目标群吗？", status="needs_you"
    )
    event = await chat.answer(item, "以后 Group 群询问进度就自动回复。")

    async def classify(**kwargs):
        if cause == "logout":
            ctx.attention.login._service._identity_generation += 1
        return reply('{"explicit":true}')

    ctx.llm_generate = AsyncMock(side_effect=classify)
    if cause == "closed":
        event.resolve_processing_receipt()
        await asyncio.gather(*ctx.attention.running)
    try:
        result = await plugin.feishu_reply_rule(
            event, "set", target="Group", condition="询问进度", action="auto"
        )
        assert result.startswith("error:")
        assert ctx.llm_generate.await_count == int(cause == "logout")
        assert not await database.get_preferences(scope="feishu_reply")
    finally:
        event.resolve_processing_receipt()
        await asyncio.gather(*ctx.attention.running)
