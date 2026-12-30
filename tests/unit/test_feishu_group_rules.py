"""Only owner-selected rules can process unaddressed group messages."""

import asyncio
import json

import pytest

from astrbot.builtin_stars.haulbot_feishu_employee.connection import (
    EmployeeConnection,
    bot_route,
)
from astrbot.builtin_stars.haulbot_feishu_employee.main import Main
from astrbot.core.attention import ActionScope
from astrbot.core.conversation_mgr import ConversationManager
from astrbot.core.message.components import At
from tests.test_feishu_employee import adapter as adapter
from tests.test_feishu_employee import employee_chat, inbound, model_result
from tests.test_feishu_employee import reply_context as reply_context
from tests.unit.test_wakeup_pipeline import runtime as runtime

pytestmark = pytest.mark.asyncio


def plain(**fields):
    return inbound(
        **{
            "content": json.dumps({"text": "你好，今天周几？"}),
            "mentions": [],
            "parent_id": "",
            **fields,
        }
    )


@pytest.fixture
def employee(adapter, reply_context):
    adapter.config["group_targets"].append({"id": "oc_other", "name": "Other"})
    adapter.route = bot_route(adapter.config)
    plugin = Main(reply_context)
    plugin.connection = adapter.connection
    return plugin


async def set_group_rule(
    plugin, adapter, condition="问星期几", action="auto", waiver="即使没 @我"
):
    ctx = plugin.context
    event = employee_chat(
        adapter, ctx, f"以后这个群里{condition}时，{waiver}也按规则处理。"
    )
    ctx.llm_generate.return_value = model_result(explicit=True, unmentioned=waiver)
    result = await plugin.feishu_reply_rule(
        event, "set", condition=condition, action=action, include_unmentioned=True
    )
    assert not result.startswith("error:"), result
    saved = json.loads(result)
    assert saved["include_unmentioned"] is True
    return saved["rule_id"]


async def test_group_rule_reaches_only_its_messages_and_survives_restart(
    employee, adapter, reply_context, database, runtime
):
    ctx = reply_context
    owner = employee_chat(adapter, ctx, "以后打招呼先问我")
    ctx.llm_generate.return_value = model_result(explicit=True)
    direct = json.loads(
        await employee.feishu_reply_rule(owner, "set", condition="打招呼", action="ask")
    )
    adapter.worker.request.assert_not_awaited()
    with pytest.raises(ValueError):
        adapter.create_inbound_event(plain())

    key = await set_group_rule(employee, adapter)
    method, params = adapter.worker.request.await_args.args
    assert method == "routes.configure"
    assert params["routes"] == [{**adapter.route, "unmentioned_group_ids": ["oc_chat"]}]
    assert "问星期几" not in str(params)
    resumed = EmployeeConnection()
    resumed.adapters["employee"] = adapter
    await resumed.refresh_rule_routes(ctx.attention)
    assert resumed._active_routes() == params["routes"]
    for invalid in (
        {"chat_id": "oc_other"},
        {"mentions": [{"id": "other"}]},
        {"sender_id": "self"},
        {"message_type": "file"},
    ):
        with pytest.raises(ValueError):
            adapter.create_inbound_event(plain(**invalid))

    ctx.llm_generate.return_value = model_result(matches={key: "周几"}, uncertain=False)
    adapter._event_queue = runtime.context.get_event_queue()
    runtime.context.attention = ctx.attention
    runtime.context.get_config()["provider_settings"]["wake_prefix"] = ""
    runtime.context.conversations = runtime.context.conversation_manager = (
        ConversationManager(database)
    )
    runtime.context.llm_generate = ctx.llm_generate
    runtime.context.get_current_chat_provider_id = ctx.get_current_chat_provider_id
    runtime.context.get_platform_inst = ctx.get_platform_inst
    await asyncio.wait_for(adapter.handle_inbound(plain()), 5)
    (event,) = runtime.events
    assert not any(isinstance(p, At) for p in event.get_messages())
    assert json.loads(ctx.llm_generate.await_args.kwargs["prompt"])["conditions"] == {
        key: "问星期几"
    }
    assert event.get_extra("reply_instruction") == "问星期几"
    assert event.get_extra("final_reply") == "Reply 1"
    runtime.context.send_message.assert_not_awaited()
    sent, done = adapter.worker.request.await_args_list[-2:]
    assert sent.args[0] == "send" and sent.args[1]["reply_to"] == "incoming"
    assert (
        sent.args[1]["chat_id"] == "oc_chat" and sent.args[1]["thread_id"] == "thread"
    )
    assert done.args == (
        "complete",
        {"message_id": "incoming", "bot_id": "employee", "outcome": "completed"},
    )
    assert not await ctx.attention.store.inbox("owner")

    ctx.llm_generate.return_value = model_result(
        matches={direct["rule_id"]: "hello"}, uncertain=False
    )
    mentioned = adapter.create_inbound_event(inbound(parent_id=""))
    assert await mentioned.prepare_reply(ctx) and mentioned.policy.decision == "ask"
    assert set(
        json.loads(ctx.llm_generate.await_args.kwargs["prompt"])["conditions"]
    ) == {key, direct["rule_id"]}


@pytest.mark.parametrize(
    "classification, needs_review",
    [
        ({"matches": {}, "uncertain": False}, False),
        ({"matches": {"missing": "你好"}, "uncertain": False}, True),
        ({"matches": {}, "uncertain": True}, True),
        ({}, True),
    ],
)
async def test_unmentioned_uncertainty_goes_to_owner_but_no_match_stays_silent(
    employee, adapter, reply_context, classification, needs_review
):
    await set_group_rule(employee, adapter)
    reply_context.llm_generate.return_value = model_result(**classification)
    event = adapter.create_inbound_event(plain())
    assert await event.prepare_reply(reply_context) is needs_review
    if needs_review:
        assert event.policy.decision == "ask"
        event.set_extra("final_reply", "")
        assert await event.finish_reply() == "pending_reply"
        assert await reply_context.attention.store.inbox("owner")
    else:
        assert event.policy is None
        reply_context.conversations.append_message.assert_not_awaited()
        assert not await reply_context.attention.store.inbox("owner")


async def test_removing_last_exception_cancels_a_draft_and_restores_mentions(
    employee, adapter, reply_context
):
    ctx = reply_context
    key = await set_group_rule(employee, adapter)
    event = adapter.create_inbound_event(plain())
    ctx.llm_generate.return_value = model_result(matches={key: "周几"}, uncertain=False)
    assert await event.prepare_reply(ctx)
    event.set_extra("final_reply", "星期三。")
    owner = employee_chat(adapter, ctx, "删除询问星期的回复规则")
    ctx.llm_generate.return_value = model_result(explicit=True)
    assert "rule_id" in await employee.feishu_reply_rule(owner, "delete", rule_id=key)
    assert not json.loads(await employee.feishu_reply_rule(owner, "list"))["rules"]
    assert adapter.worker.request.await_args.args == (
        "routes.configure",
        {"routes": [adapter.route]},
    )
    assert await event.finish_reply() == "cancelled"
    with pytest.raises(ValueError):
        adapter.create_inbound_event(plain())
    assert await adapter.create_inbound_event(inbound(parent_id="")).prepare_reply(ctx)
    assert not await ctx.attention.store.inbox("owner")


@pytest.mark.parametrize("mode", ["off", "auto", "smart"])
async def test_no_expansion_from_a_tool_argument_or_non_smart_bot(
    employee, adapter, reply_context, mode
):
    adapter.route["reply_mode"] = mode
    text = "以后问星期几自动回复"
    owner = employee_chat(
        adapter, reply_context, text if mode == "smart" else text + "，即使没 @我"
    )
    reply_context.llm_generate.return_value = model_result(
        explicit=True, unmentioned="即使没 @我"
    )
    result = await employee.feishu_reply_rule(
        owner,
        "set",
        condition="即使没 @我，问星期几",
        action="auto",
        include_unmentioned=True,
    )
    assert result.startswith("error:")
    assert not json.loads(await employee.feishu_reply_rule(owner, "list"))["rules"]
    adapter.worker.request.assert_not_awaited()


@pytest.mark.parametrize("request_scope", [False, True])
async def test_neither_tool_nor_classifier_alone_can_widen_a_rule(
    employee, adapter, reply_context, request_scope
):
    owner = employee_chat(
        adapter, reply_context, "以后问星期几自动回复，问价格也按规则处理。"
    )
    reply_context.llm_generate.return_value = (
        model_result(explicit=True)
        if request_scope
        else model_result(explicit=True, unmentioned="问星期几")
    )
    result = await employee.feishu_reply_rule(
        owner,
        "set",
        condition="问星期几",
        action="auto",
        include_unmentioned=request_scope,
    )
    assert result.startswith("error:")
    assert not json.loads(await employee.feishu_reply_rule(owner, "list"))["rules"]


async def test_each_rule_owns_its_scope_when_another_is_changed_or_deleted(
    employee, adapter, reply_context
):
    key = await set_group_rule(employee, adapter, waiver="没有人提到我的名字")
    other = await set_group_rule(employee, adapter, condition="营业时间", action="ask")
    owner = employee_chat(adapter, reply_context, "以后问星期几只在 @ 我时回复")
    reply_context.llm_generate.return_value = model_result(explicit=True)
    result = await employee.feishu_reply_rule(
        owner, "set", condition="问星期几", action="auto", rule_id=key
    )
    assert json.loads(result)["include_unmentioned"] is False
    event = adapter.create_inbound_event(plain())
    reply_context.llm_generate.return_value = model_result(matches={}, uncertain=False)
    assert not await event.prepare_reply(reply_context)
    assert json.loads(reply_context.llm_generate.await_args.kwargs["prompt"])[
        "conditions"
    ] == {other: "营业时间"}
    owner = employee_chat(adapter, reply_context, "删除营业时间这条规则")
    reply_context.llm_generate.return_value = model_result(explicit=True)
    assert "rule_id" in await employee.feishu_reply_rule(owner, "delete", rule_id=other)
    with pytest.raises(ValueError):
        adapter.create_inbound_event(plain())
    saved = json.loads(await employee.feishu_reply_rule(owner, "list"))["rules"]
    assert list(saved) == [key] and saved[key]["include_unmentioned"] is False


async def test_unmentioned_history_can_be_read_with_the_existing_approval_gate(
    employee, adapter, reply_context
):
    from tests.fixtures.helpers import pending_approval

    await set_group_rule(employee, adapter)
    reply_context.llm_generate.side_effect = [
        model_result(read={"limit": 10}),
        model_result(matches={}, uncertain=False),
    ]
    adapter.worker.request.return_value = {"items": []}
    event = adapter.create_inbound_event(plain())
    scope = ActionScope(
        "owner", event.unified_msg_origin, "", reply_context.attention.login
    )
    await reply_context.attention.set_mode(scope, "ask", 0)
    task = asyncio.create_task(event.prepare_reply(reply_context))
    approval = await pending_approval(reply_context.attention)
    assert approval.umo == event.unified_msg_origin
    await reply_context.attention.decide("owner", approval.id, 1, True)
    assert await asyncio.wait_for(task, 2)
    assert event.policy.decision == "ask"
    assert [call.args[0] for call in adapter.worker.request.await_args_list] == [
        "routes.configure",
        "reply.context",
    ]


@pytest.mark.parametrize("other", [False, True])
async def test_unmentioned_candidates_stop_before_core_on_logout_or_account_change(
    employee, adapter, reply_context, other, monkeypatch
):
    from unittest.mock import Mock

    await set_group_rule(employee, adapter)
    if other:
        reply_context.attention.login.owner = "another-owner"
    else:
        reply_context.attention.login = None
    commit = Mock(side_effect=AssertionError("Unexpected delivery to Core"))
    monkeypatch.setattr(adapter, "commit_event", commit)
    await adapter.handle_inbound(plain())
    commit.assert_not_called()
    assert adapter.worker.request.await_args.args[1]["outcome"] == "completed"
    reply_context.conversations.append_message.assert_not_awaited()
