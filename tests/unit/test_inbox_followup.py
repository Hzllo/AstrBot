"""Owner questions through real native turns and a temporary inbox."""

import asyncio
import copy
import json
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from astrbot.builtin_stars.haulbot_attention.main import Main
from astrbot.core.agent.runtime import AgentPermissions, TurnStatus
from astrbot.core.agent.tool import FunctionTool
from astrbot.core.agent_output_content import chain_from_content
from astrbot.core.agent_wakeup import wake_main_agent
from astrbot.core.astr_agent_runtime import AstrAgentRuntime
from astrbot.core.astr_agent_runtime.main_session import (
    MainAgentInput,
    MainAgentSession,
)
from astrbot.core.attention import ActionScope, Attention, owner_chat_instruction
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.conversation_mgr import ConversationManager
from astrbot.core.core_lifecycle import AstrBotCoreLifecycle
from astrbot.core.cron.execution import CronExecution
from astrbot.core.db.attention import ItemConflict
from astrbot.core.db.po import CronRun
from astrbot.core.message.components import Plain
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.operation_approval import unconfirmed_delivery
from astrbot.core.pipeline.context import PipelineContext
from astrbot.core.pipeline.waking_check.stage import WakingCheckStage
from astrbot.core.platform.astr_message_event import (
    CHATUI_ORIGIN_EXTRA,
    AstrMessageEvent,
    _FeishuTurn,
)
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.provider.entities import LLMResponse
from astrbot.core.provider.func_tool_manager import FunctionToolManager
from astrbot.core.provider.provider import Provider
from astrbot.core.star.context import Context
from astrbot.dashboard.schemas import InboxDecisionRequest
from astrbot.dashboard.services.attention_service import AttentionService

pytestmark = pytest.mark.asyncio


def reply(text):
    return LLMResponse(role="assistant", completion_text=text)


def report_call(call_id="report", **fields):
    return LLMResponse(
        role="assistant",
        tools_call_name=["report_bot_item"],
        tools_call_args=[fields],
        tools_call_ids=[call_id],
    )


@pytest_asyncio.fixture
async def chat(database, monkeypatch):
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["agent"]["config"]["model"]["provider_id"] = "offline"
    provider = MagicMock(spec=Provider)
    provider.provider_config = {"id": "offline", "modalities": ["text", "tool_use"]}
    provider.get_model.return_value = "offline"
    provider.meta.return_value = SimpleNamespace(type="test")
    context = MagicMock(spec=Context)
    context.kb_manager = None
    context.get_config.side_effect = lambda **_: config
    context.get_provider_by_id.return_value = provider
    context.get_using_provider_async = AsyncMock(return_value=provider)
    context.conversation_manager = ConversationManager(database)
    context.persona_manager = SimpleNamespace(
        resolve_selected_persona=AsyncMock(return_value=(None, None, False))
    )
    context.attention = Attention(database, config)
    plugin = object.__new__(Main)
    plugin.context = context
    tools = FunctionToolManager()
    tool = FunctionTool(
        name="report_bot_item",
        parameters={"type": "object", "properties": {}},
        description=Main.report_bot_item.__doc__,
        handler=plugin.report_bot_item,
        handler_module_path=Main.__module__,
    )
    tools.func_list = [tool]
    context.get_llm_tool_manager.return_value = tools
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.session.Metric.upload", AsyncMock()
    )
    login = _FeishuTurn(
        SimpleNamespace(_identity_generation=1, _feishu_session=None),
        ("user", "test", time.time() + 600),
        1,
        owner="owner",
    )
    context.attention.login = login
    umo = "webchat:FriendMessage:webchat!user!room"
    conv = await database.conversation_store.create(umo=umo, platform_id="webchat")
    await database.create_platform_session("user", session_id="room")
    cid = conv.conversation_id
    runtime = AstrAgentRuntime(context, agent_configs=MagicMock(), subagents=None)
    session = MainAgentSession(runtime, cid, umo)

    def source(text):
        message = AstrBotMessage()
        message.type = MessageType.FRIEND_MESSAGE
        message.self_id = "webchat"
        message.message_id = "test"
        message.sender = MessageMember("user", "Owner")
        message.message = [Plain(text)]
        message.message_str = text
        event = AstrMessageEvent(
            text,
            message,
            PlatformMetadata(id="webchat", name="webchat", description="Web"),
            "webchat!user!room",
        )
        event.set_extra(CHATUI_ORIGIN_EXTRA, True)
        event.set_extra("feishu_turn", login)
        event.set_extra("view_session_id", "room")
        return event

    queue = asyncio.Queue()
    context.get_event_queue.return_value = queue
    context.get_platform_inst.return_value.meta.return_value = source("").platform_meta
    service = AttentionService(
        SimpleNamespace(
            core_lifecycle=SimpleNamespace(star_context=context),
            db=database,
            resolve_bot_session_umo=AsyncMock(return_value=None),
        ),
        "user",
        login,
    )

    async def answer(item, text=None, attachments=()):
        await service.decide(
            item.id,
            InboxDecisionRequest(
                action="answer",
                version=item.version,
                answer=text,
                attachments=list(attachments),
            ),
        )
        return await asyncio.wait_for(queue.get(), 2)

    async def send(
        text,
        *responses,
        respond=None,
        event=None,
        failure=None,
        streaming=False,
        run_session=session,
    ):
        event = event or source(text)
        await context.attention.bind(event)
        provider.text_chat = AsyncMock(side_effect=respond or responses)
        turn = await run_session.run_turn(
            MainAgentInput(
                event, AgentPermissions.from_event(event), streaming=streaming
            )
        )
        result = await asyncio.wait_for(turn.result(), 5)
        if result.status == TurnStatus.FAILED:
            event.set_extra("agent_failed", True)
        elif event.get_extra("inbox_exchange"):
            await context.attention.capture_reply(
                event, chain_from_content(result.content)
            )
        event.resolve_processing_receipt()
        await asyncio.gather(*context.attention.running)
        if failure:
            assert result.status == TurnStatus.FAILED and result.error.code == failure
        else:
            assert result.status == TurnStatus.COMPLETED, result.error
        return result.text

    yield SimpleNamespace(
        send=send,
        source=source,
        context=context,
        provider=provider,
        tool=tool,
        service=service,
        answer=answer,
        queue=queue,
        session=session,
        scope=ActionScope("owner", umo, "room", login),
    )
    await session.close()


@pytest_asyncio.fixture
async def waking(chat, database):
    stage = WakingCheckStage()
    await stage.initialize(
        PipelineContext(
            chat.context.get_config(),
            SimpleNamespace(context=chat.context),
            "test",
            database,
        )
    )
    return stage


@pytest.mark.parametrize("role", ["admin", "member"])
@pytest.mark.parametrize("second_task", [False, True])
async def test_chat_and_card_use_the_same_login_for_tool_permissions(
    chat, waking, monkeypatch, role, second_task
):
    handler = AsyncMock(return_value="Reviewed.")
    manager = chat.context.get_llm_tool_manager.return_value
    manager.func_list.append(
        FunctionTool(
            name="read_report",
            description="Check report.",
            parameters={"type": "object", "properties": {}},
            handler=handler,
            handler_module_path=__name__,
        )
    )
    monkeypatch.setattr(
        "astrbot.core.provider.func_tool_manager.legacy_setting",
        AsyncMock(return_value={"_default": {"read_report": "admin"}}),
    )
    chat.scope.login.chat_role = role
    source = chat.source("Review the report")
    await waking.process(source)
    assert source.role == role
    question = {"title": "Check", "status": "needs_you", "content": "Which month?"}
    await chat.send("", report_call(**question), reply("Which month?"), event=source)
    (item,) = await chat.context.attention.store.inbox("owner")
    answer = await chat.answer(
        item, "June. Also check the budget." if second_task else "June"
    )
    if second_task:
        await chat.send(
            "",
            report_call(
                item_id="", title="Budget", status="needs_you", content="What year?"
            ),
            reply("June reviewed. What year for the budget?"),
            reply(
                '{"status":"done","title":"Check","content":"Reviewed.","requires_delivery":false}'
            ),
            event=answer,
        )
        tasks = await chat.context.attention.store.inbox("owner")
        (budget,) = [task for task in tasks if task.title == "Budget"]
        assert budget.task_context is None
        answer = await chat.answer(budget, "2026")
    await waking.process(answer)
    assert answer.role == source.role
    assert answer.get_sender_id() == source.get_sender_id()
    assert answer.get_extra("view_session_id") == source.get_extra("view_session_id")
    assert answer.get_extra("feishu_turn") is None
    assert not answer.get_extra(CHATUI_ORIGIN_EXTRA)
    await chat.send(
        "",
        LLMResponse(
            role="assistant",
            tools_call_name=["read_report"],
            tools_call_args=[{}],
            tools_call_ids=["review"],
        ),
        reply("Finished."),
        reply('{"status":"done","title":"Check","content":"Finished."}'),
        event=answer,
    )
    if role == "admin":
        handler.assert_awaited_once_with(answer)
    else:
        handler.assert_not_awaited()
        assert "Permission denied" in str(chat.provider.text_chat.await_args_list[1])


@pytest.mark.parametrize("explicit", [False, True])
async def test_file_only_chat_can_finish_the_report_after_a_card_answer(
    chat, waking, tmp_path, explicit
):
    from astrbot.core.message.components import File

    chat.context.get_config()["provider_settings"]["computer_use_runtime"] = "local"
    doc = tmp_path / "amounts.csv"
    doc.write_text("13\n26\n39\n52\n", encoding="utf-8")
    source = chat.source("")
    source.message_obj.message = [File(name=doc.name, file=str(doc))]
    await waking.process(source)
    question = {"title": "Report", "status": "needs_you", "content": "Sum or average?"}
    if explicit:
        await chat.send(
            "", report_call(**question), reply(question["content"]), event=source
        )
    else:
        await chat.send(
            "", reply(question["content"]), reply(json.dumps(question)), event=source
        )
    (item,) = await chat.context.attention.store.inbox("owner")
    assert item.task_context is None
    answer = await chat.answer(item, "Sum the amounts.")
    await waking.process(answer)
    assert answer.role == source.role
    code = f"with open({str(doc)!r}) as f: print('Total', sum(map(int, f)))"
    await chat.send(
        "",
        LLMResponse(
            role="assistant",
            tools_call_name=["astrbot_execute_python"],
            tools_call_args=[{"code": code}],
            tools_call_ids=["sum"],
        ),
        report_call(title="Report", content="Total 130", status="done"),
        reply("Total 130"),
        event=answer,
    )
    assert any(
        m["role"] == "tool" and "Total 130" in str(m["content"])
        for call in chat.provider.text_chat.await_args_list
        for m in call.kwargs.get("contexts", [])
    )
    (saved,) = await chat.context.attention.store.inbox("owner")
    assert (saved.id, saved.status) == (item.id, "done")


@pytest.mark.parametrize("delivery", [False, True])
async def test_bot_chat_history_displays_only_the_card_answer_and_result(
    chat, database, delivery
):
    from astrbot.core.platform_message_history_mgr import PlatformMessageHistoryManager
    from astrbot.dashboard.services.chat_service import (
        ChatService,
        encode_bot_session_id,
    )

    context = chat.context
    umo = "team:GroupMessage:group"
    session_id = encode_bot_session_id(umo)
    config = context.get_config()
    config["platform"] = [{"type": "test", "id": "team"}]
    context.get_platform_inst.return_value.meta.return_value = PlatformMetadata(
        id="team", name="test", description="Group"
    )
    service = ChatService(
        database,
        SimpleNamespace(
            star_context=context,
            conversation_manager=context.conversation_manager,
            platform_message_history_manager=PlatformMessageHistoryManager(database),
            umop_config_router=None,
            astrbot_config=config,
        ),
    )
    chat.service.chat = service
    cid = await context.conversation_manager.new_conversation(umo)
    session = MainAgentSession(chat.session.runtime, cid, umo)
    scope = await chat.service.session_scope(session_id)
    item = await context.attention.report(
        scope,
        title="Audit",
        content="Which month?",
        status="needs_you",
        task_context={
            "instruction": "Send the report" if delivery else "Review the report",
            "requires_delivery": delivery,
        },
    )
    try:
        answer = await chat.answer(item, "June")
        claim = "Already sent!" if delivery else "Reviewed."
        reported = {"status": "done", "title": "Audit", "content": claim}
        result = await chat.send(
            "",
            report_call(**reported),
            reply(claim),
            reply(json.dumps({**reported, "requires_delivery": delivery})),
            event=answer,
            run_session=session,
        )
        (saved,) = await context.attention.store.inbox("owner")
        assert saved.status == ("unknown" if delivery else "done")
        if delivery:
            assert result and claim not in result
        else:
            assert result == claim
        page = await service.get_session("user", session_id)
        assert [row["content"] for row in page["history"]] == [
            {"type": "user", "message": [{"type": "plain", "text": "June"}]},
            {"type": "bot", "message": [{"type": "plain", "text": result}]},
        ]
        assert item.id in str(chat.provider.text_chat.await_args_list[0].kwargs)
        context.send_message.assert_not_awaited()
    finally:
        await session.close()


async def test_plain_blocker_persists_without_holding_the_conversation(chat):
    question = "Which date should the audit use?"
    decision = {
        "status": "needs_you",
        "title": "Audit dates",
        "content": question,
        "suggestions": ["Created", "Delivered"],
    }
    assert (
        await chat.send("Audit this week", reply(question), reply(json.dumps(decision)))
        == question
    )
    inbox = chat.context.attention.store
    (item,) = await inbox.inbox("owner")
    assert item.status == "needs_you" and item.content == question
    assert item.suggestions == decision["suggestions"]
    assert chat.session.active_turn is None
    await inbox.recover()
    assert (await inbox.get("owner", item.id, item.version)).status == "needs_you"
    assert await inbox.reminders("owner", chat.context.attention.today()) == []


@pytest.mark.parametrize("explicit", [False, True])
async def test_owner_request_survives_a_restart_and_another_card_question(
    chat, explicit
):
    instruction = "Ask the team member if they need help."
    question = {"status": "needs_you", "title": "Contact", "content": "Which member?"}
    if explicit:
        await chat.send(
            instruction, report_call(**question), reply(question["content"])
        )
    else:
        await chat.send(
            instruction,
            reply(question["content"]),
            reply(json.dumps({**question, "requires_delivery": True})),
        )
    store = chat.context.attention.store
    await store.recover()
    (item,) = await store.inbox("owner")
    assert item.task_context["instruction"] == instruction
    assert "task_context" not in (await chat.service.inbox())[0]
    event = await chat.answer(item, "Lin")
    assert event.inbox_item.id == item.id
    await chat.send(
        "",
        report_call(title="Contact", content="Which Lin?", status="needs_you"),
        reply("Which Lin?"),
        event=event,
    )
    (updated,) = await store.inbox("owner")
    assert updated.id == item.id and updated.status == "needs_you"
    assert updated.task_context == {**item.task_context, "clarifications": ["Lin"]}
    assert event.inbox_item is None


async def test_failed_resume_does_not_authorize_the_next_answer(chat, monkeypatch):
    from astrbot.dashboard.responses import ApiError

    attention = chat.context.attention
    item = await attention.report(
        chat.scope,
        title="Rule",
        content="Which group?",
        status="needs_you",
        task_context={"instruction": "Save a reply rule.", "requires_delivery": False},
    )
    with monkeypatch.context() as patch:
        patch.setattr(chat.queue, "put", AsyncMock(side_effect=RuntimeError("Offline")))
        with pytest.raises(ApiError):
            await chat.answer(item, "North warehouse, even without a mention.")
    (restored,) = await attention.store.inbox("owner")
    assert restored.task_context == item.task_context
    event = await chat.answer(restored, "South warehouse")
    try:
        assert owner_chat_instruction(event).splitlines() == [
            "Save a reply rule.",
            "South warehouse",
        ]
    finally:
        event.resolve_processing_receipt()
        await asyncio.gather(*attention.running)


async def test_waiting_task_keeps_owner_clarifications_for_its_next_question(chat):
    attention = chat.context.attention
    item = await attention.report(
        chat.scope,
        title="Rule",
        content="Which group?",
        status="needs_you",
        task_context={"instruction": "Save a reply rule.", "requires_delivery": False},
    )
    answer = await chat.answer(item, "North warehouse")
    await chat.send(
        "",
        report_call(
            title="Rule",
            content="Awaiting confirmation.",
            status="waiting",
            follow_up=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        ),
        reply("Awaiting confirmation."),
        event=answer,
    )
    (waiting,) = await attention.store.inbox("owner")
    assert waiting.id == item.id and waiting.status == "waiting"
    await attention.store.change(waiting, follow_up=time.time() - 1)
    (due,) = await attention.store.inbox("owner")
    event = await chat.answer(due, "Yes")
    try:
        assert owner_chat_instruction(event).splitlines() == [
            "Save a reply rule.",
            "North warehouse",
            "Yes",
        ]
    finally:
        event.resolve_processing_receipt()
        await asyncio.gather(*attention.running)


@pytest.mark.parametrize(
    ("creation", "status", "assessed", "expected"),
    [
        ("automatic", "done", True, "unknown"),
        ("automatic", "waiting", True, "unknown"),
        ("automatic", "canceled", True, "canceled"),
        ("explicit", "done", True, "unknown"),
        ("explicit", "done", None, "unknown"),
        ("explicit", "done", False, "done"),
        ("automatic", "done", False, "done"),
    ],
)
async def test_card_requires_evidence_for_an_outbound_task(
    chat, creation, status, assessed, expected
):
    question = {"status": "needs_you", "title": "Report", "content": "Which month?"}
    instruction = "Summarize the report." if assessed is False else "Send the report."
    if creation == "automatic":
        await chat.send(
            instruction,
            reply(question["content"]),
            reply(json.dumps({**question, "requires_delivery": assessed})),
        )
    else:
        await chat.send(
            instruction, report_call(**question), reply(question["content"])
        )
    store = chat.context.attention.store
    (item,) = await store.inbox("owner")
    outcome = {"status": status, "title": "Report", "content": "June report ready."}
    review = (
        {**outcome, "requires_delivery": assessed} if assessed is not None else outcome
    )
    await chat.send(
        "",
        report_call(**outcome),
        reply(outcome["content"]),
        reply(json.dumps(review)),
        event=await chat.answer(item, "June"),
    )
    (saved,) = await store.inbox("owner")
    assert saved.id == item.id and saved.status == expected
    if creation == "explicit":
        review_input = json.loads(chat.provider.text_chat.await_args.kwargs["prompt"])
        assert review_input["task"]["instruction"] == instruction
    assert chat.provider.text_chat.await_count <= 3
    chat.context.send_message.assert_not_awaited()


@pytest.mark.parametrize("review", [reply('{"status":"none"}'), TimeoutError()])
async def test_unverified_card_reply_cannot_claim_success_without_a_tool(chat, review):
    question = {"status": "needs_you", "title": "Report", "content": "Which month?"}
    await chat.send(
        "Send the report.", report_call(**question), reply(question["content"])
    )
    (item,) = await chat.context.attention.store.inbox("owner")
    result = await chat.send(
        "", reply("Already sent!"), review, event=await chat.answer(item, "June")
    )
    assert result and "Already sent!" not in result
    assert chat.provider.text_chat.await_count == 2
    (saved,) = await chat.context.attention.store.inbox("owner")
    assert saved.status == "unknown"
    chat.context.send_message.assert_not_awaited()


async def test_local_failure_keeps_the_specific_reason_in_the_reply(chat):
    question = {"status": "needs_you", "title": "Audit", "content": "Which month?"}
    await chat.send(
        "Review the report.", report_call(**question), reply(question["content"])
    )
    (item,) = await chat.context.attention.store.inbox("owner")
    reason = "The June report is missing."
    result = await chat.send(
        "",
        LLMResponse(
            role="assistant",
            tools_call_name=["read_report"],
            tools_call_args=[{}],
            tools_call_ids=["read"],
        ),
        reply(reason),
        reply('{"status":"none","requires_delivery":false}'),
        event=await chat.answer(item, "June"),
    )
    assert result == reason
    assert chat.provider.text_chat.await_count == 3


async def test_card_answer_keeps_the_task_id_and_attachment_only_answer_finishes_it(
    chat, database, tmp_path
):
    attention = chat.context.attention
    item = await attention.report(
        chat.scope,
        title="Audit",
        content="Which dates?",
        status="needs_you",
        suggestions=["Created", "Delivered"],
    )
    await attention.store.recover()
    event = await chat.answer(item, "Created")
    with pytest.raises(ItemConflict):
        await chat.answer(item, "Delivered")
    assert chat.queue.empty()
    (claimed,) = await attention.store.inbox("owner")
    assert (claimed.id, claimed.status, claimed.answer, claimed.suggestions) == (
        item.id,
        "working",
        "Created",
        [],
    )
    question = "Please attach the report."
    report = report_call(title="Audit", content=question, status="needs_you")
    assert await chat.send("", report, reply(question), event=event) == question
    (updated,) = await attention.store.inbox("owner")
    assert updated.id == item.id and updated.content == question
    assert updated.status == "needs_you" and chat.provider.text_chat.await_count == 2

    doc = tmp_path / "report.csv"
    doc.write_text("Created", encoding="utf-8")
    upload = await database.insert_attachment(str(doc), "file", "text/csv")
    event = await chat.answer(
        updated,
        attachments=[{"attachment_id": upload.attachment_id, "filename": doc.name}],
    )
    assert not owner_chat_instruction(event)
    text = "Audit finished. All 12 records match."
    assert (
        await chat.send(
            "",
            reply(text),
            reply(json.dumps({"status": "done", "title": "Audit", "content": text})),
            event=event,
        )
        == text
    )
    (finished,) = await attention.store.inbox("owner")
    assert finished.id == item.id and finished.status == "done"
    assert chat.provider.text_chat.await_count == 2
    rows = await database.get_platform_message_history("webchat", "room")
    assert len(rows) == 4


@pytest.mark.parametrize("mode", ["timeout", "malformed", "logout", "revoked"])
async def test_assessment_failure_does_not_replay_or_publish_the_reply(chat, mode):
    answer = "Which dates?"

    async def respond(**kwargs):
        if kwargs.get("func_tool"):
            return reply(answer)
        if mode == "timeout":
            raise TimeoutError
        if mode == "malformed":
            return reply("I cannot decide")
        if mode == "logout":
            chat.scope.login._service._identity_generation += 1
        if mode == "revoked":
            chat.tool.active = False
        return reply('{"status":"needs_you","title":"Dates","content":"Which dates?"}')

    assert await chat.send("Review sales", respond=respond) == answer
    assert await chat.context.attention.store.inbox("owner") == []
    assert chat.provider.text_chat.await_count == 2
    audit = chat.provider.text_chat.await_args.kwargs
    assert not audit.get("func_tool") and not audit.get("contexts")
    assert audit["request_max_retries"] == 1
    assert audit["single_text_request"] is True
    assert (
        "single_text_request" not in chat.provider.text_chat.await_args_list[0].kwargs
    )


async def test_follow_up_blocks_immediately_while_the_first_reply_is_being_saved(
    chat, database
):
    attention = chat.context.attention
    item = await attention.report(
        chat.scope, title="Audit", content="When?", status="needs_you"
    )
    first = await chat.answer(item, "Monday")
    question = await attention.report(
        chat.scope,
        item_id=item.id,
        version=item.version + 1,
        title="Audit",
        content="Which report?",
        status="needs_you",
    )
    attention.track_work(first, question)
    await attention.capture_reply(first, MessageChain().message(question.content))
    second = None
    try:
        (pending,) = await chat.service.inbox("room")
        assert pending["status"] == "needs_you" and pending["history_pending"]
        assert pending["content"] == question.content
        assert await chat.service.inbox() == [pending]
        second = await chat.answer(question, "Sales")
        await attention.capture_reply(second, MessageChain().message("Checked."))
    finally:
        first.resolve_processing_receipt()
        if second:
            second.resolve_processing_receipt()
        await asyncio.gather(*attention.running)
    assert not (await chat.service.inbox())[0]["history_pending"]
    rows = await database.get_platform_message_history("webchat", "room")
    assert [r.content["message"][0]["text"] for r in reversed(rows)] == [
        "Monday",
        question.content,
        "Sales",
        "Checked.",
    ]


async def test_card_exchange_precedes_a_later_chat_sent_before_settlement(
    chat, database
):
    item = await chat.context.attention.report(
        chat.scope, title="Audit", content="Which month?", status="needs_you"
    )
    event = await chat.answer(item, "June")
    await database.insert_platform_message_history(
        "webchat",
        "room",
        {"type": "user", "message": [{"type": "plain", "text": "Next task"}]},
    )
    await chat.send(
        "",
        reply("Checked."),
        reply('{"status":"done","title":"Audit","content":"Checked."}'),
        event=event,
    )
    rows = await database.get_platform_message_history("webchat", "room")
    assert [r.content["message"][0]["text"] for r in reversed(rows)] == [
        "June",
        "Checked.",
        "Next task",
    ]


@pytest.mark.parametrize("shutdown", ["stop", "restart"])
async def test_webchat_card_publishes_final_revision_only_when_history_is_visible(
    chat, database, shutdown, monkeypatch
):
    service = chat.service
    attention = chat.context.attention
    item = await attention.report(
        chat.scope, title="Audit", content="When?", status="needs_you"
    )
    event = await chat.answer(item, "Monday")
    claimed = event.get_extra("working_items")[item.id]
    finished = await attention.report(
        chat.scope,
        item_id=item.id,
        version=claimed.version,
        title="Audit",
        content="Checked.",
        status="done",
    )
    attention.track_work(event, finished)
    assert (await service.inbox())[0]["status"] == "working"
    await attention.capture_reply(
        event, MessageChain().message("I checked all 12 records.")
    )
    lifecycle = AstrBotCoreLifecycle(MagicMock(), MagicMock())
    lifecycle.db.chat_usage_writer.close = AsyncMock()
    lifecycle.db.engine.dispose = AsyncMock()
    lifecycle.star_context = chat.context
    lifecycle.star_context.agent = SimpleNamespace(close=AsyncMock())
    lifecycle.star_context.service = SimpleNamespace(_drain_components=AsyncMock())
    lifecycle.event_bus = SimpleNamespace(
        close=AsyncMock(side_effect=event.resolve_processing_receipt)
    )
    lifecycle.plugin_manager = MagicMock()
    lifecycle.curr_tasks = []
    lifecycle.dashboard_shutdown_event = asyncio.Event()
    lifecycle.platform_manager = SimpleNamespace(terminate=AsyncMock())
    lifecycle.kb_manager = SimpleNamespace(terminate=AsyncMock())

    async def stop_provider():
        assert not attention.running

    lifecycle.provider_manager = SimpleNamespace(terminate=stop_provider)
    monkeypatch.setattr("astrbot.core.core_lifecycle.threading", MagicMock())
    try:
        await asyncio.wait_for(getattr(lifecycle, shutdown)(), 3)
    finally:
        await asyncio.gather(*attention.running)
    assert (await service.inbox())[0]["status"] == "done"
    records = await database.get_platform_message_history("webchat", "room")
    assert [
        row.content["message"][0]["text"] for row in sorted(records, key=lambda r: r.id)
    ] == ["Monday", "I checked all 12 records."]


async def test_bad_media_keeps_the_final_text_and_never_displays_internal_parts(chat):
    from astrbot.core.message.components import Image, Json

    item = await chat.context.attention.report(
        chat.scope, title="Review", content="When?", status="needs_you"
    )
    event = await chat.answer(item, "June")
    await chat.context.attention.capture_reply(
        event,
        MessageChain([Json({"internal": "hidden"}), Image(file=""), Plain("Ready")]),
    )
    event.resolve_processing_receipt()
    await asyncio.gather(*chat.context.attention.running)
    assert event.get_extra("inbox_exchange").reply == [
        {"type": "plain", "text": "Ready"}
    ]


@pytest.mark.parametrize("failure", [None, "empty", "exception"])
async def test_card_completion_requires_the_reply_attachment(
    chat, database, tmp_path, monkeypatch, failure
):
    from astrbot.core.message.components import File

    item = await chat.context.attention.report(
        chat.scope, title="Export", content="Which month?", status="needs_you"
    )
    doc = tmp_path / "June.csv"
    doc.write_text("report", encoding="utf-8")
    monkeypatch.setattr(
        "astrbot.core.attention.get_astrbot_data_path", lambda: str(tmp_path)
    )
    if failure:
        monkeypatch.setattr(
            database,
            "insert_attachment",
            AsyncMock(
                return_value=None,
                side_effect=OSError() if failure == "exception" else None,
            ),
        )
    await chat.send(
        "",
        report_call(title=item.title, content="Ready.", status="done"),
        LLMResponse(
            role="assistant",
            result_chain=MessageChain(
                [Plain("Ready."), File(name=doc.name, file=str(doc))]
            ),
        ),
        event=await chat.answer(item, "June"),
    )
    (row,) = await chat.context.attention.store.inbox("owner")
    assert row.status == ("unknown" if failure else "done")
    assert row.answer == ("June" if failure else None)
    result, answer = await database.get_platform_message_history("webchat", "room")
    assert answer.content["message"] == [{"type": "plain", "text": "June"}]
    parts = result.content["message"]
    assert parts[0] == {"type": "plain", "text": "Ready."}
    assert [part["type"] for part in parts[1:]] == ([] if failure else ["file"])
    assert len(list((tmp_path / "attachments").iterdir())) == (0 if failure else 1)
    assert doc.read_text(encoding="utf-8") == "report"


@pytest.mark.parametrize("stop", ["cancel", "logout", "rollback"])
async def test_aborted_card_discards_only_its_own_output(
    chat, database, tmp_path, monkeypatch, stop
):
    from astrbot.core.message.components import File

    monkeypatch.setattr(
        "astrbot.core.attention.get_astrbot_data_path", lambda: str(tmp_path)
    )
    attention = chat.context.attention
    item = await attention.report(
        chat.scope, title="Export", content="Which report?", status="needs_you"
    )
    source = tmp_path / "orders.csv"
    source.write_text("orders", encoding="utf-8")
    upload = await database.insert_attachment(str(source), "file", "text/csv")
    event = await chat.answer(
        item, "June", [{"attachment_id": upload.attachment_id, "filename": source.name}]
    )
    copies = []
    insert = database.insert_attachment

    async def record_copy(*args):
        row = await insert(*args)
        copies.append(row.attachment_id)
        return row

    monkeypatch.setattr(database, "insert_attachment", record_copy)
    try:
        await event.send(MessageChain([File(name=source.name, file=str(source))]))
        assert len(copies) == 1
        if stop != "cancel":
            await attention.capture_reply(event, MessageChain().message("Done."))
            if stop == "logout":
                monkeypatch.setattr(chat.scope.login, "current", lambda: False)
            else:
                monkeypatch.setattr(
                    attention.store,
                    "append_exchange",
                    AsyncMock(side_effect=ItemConflict),
                )
    finally:
        event.resolve_processing_receipt(cancelled=stop == "cancel")
        await asyncio.gather(*attention.running)
    assert not await database.get_attachments(copies)
    assert not list((tmp_path / "attachments").iterdir())
    assert await database.get_attachment_by_id(upload.attachment_id)
    assert source.read_text(encoding="utf-8") == "orders"
    assert not await database.get_platform_message_history("webchat", "room")


@pytest.mark.parametrize("status", ["waiting", "done", "canceled"])
async def test_review_can_only_create_a_new_owner_question(chat, status):
    await chat.send(
        "How does shipment tracking work?",
        reply("The courier will update the ETA."),
        reply(
            json.dumps({"title": "Delivery", "status": status, "content": "Tracking"})
        ),
    )
    assert await chat.context.attention.store.inbox("owner") == []


@pytest.mark.parametrize("cancel", [False, True])
async def test_card_settles_an_inflight_plugin_attachment(
    chat, database, tmp_path, monkeypatch, cancel
):
    from astrbot.core.message.components import File

    monkeypatch.setattr(
        "astrbot.core.attention.get_astrbot_data_path", lambda: str(tmp_path)
    )
    attention = chat.context.attention
    item = await attention.report(
        chat.scope, title="Export", content="When?", status="needs_you"
    )
    event = await chat.answer(item, "June")
    started = asyncio.Event()
    resume = asyncio.Event()
    insert = database.insert_attachment
    copies = []

    async def paused_insert(*args):
        started.set()
        await resume.wait()
        row = await insert(*args)
        copies.append(row.attachment_id)
        return row

    monkeypatch.setattr(database, "insert_attachment", paused_insert)
    path = tmp_path / "report.csv"
    path.write_text("June", encoding="utf-8")
    output = MessageChain([File(name=path.name, file=str(path))])
    sending = asyncio.create_task(event.send(output))
    await asyncio.wait_for(started.wait(), 3)

    async def finish():
        if not cancel:
            await attention.capture_reply(event, MessageChain().message("Ready."))
        event.resolve_processing_receipt(cancelled=cancel)
        await asyncio.gather(*attention.running)

    settling = asyncio.create_task(finish())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    resume.set()
    await asyncio.wait_for(asyncio.gather(sending, settling), 5)
    rows = await database.get_platform_message_history("webchat", "room")
    if cancel:
        assert not rows
        assert not await database.get_attachments(copies)
        assert not list((tmp_path / "attachments").iterdir())
    else:
        result, _ = rows
        text, doc = result.content["message"]
        assert text["text"] == "Ready."
        assert doc["attachment_id"] == copies[0]
        assert await database.get_attachment_by_id(copies[0])
    assert path.read_text(encoding="utf-8") == "June"


async def test_cancelled_file_send_cannot_confirm_a_card(
    chat, database, tmp_path, monkeypatch
):
    from astrbot.core.message.components import File

    monkeypatch.setattr(
        "astrbot.core.attention.get_astrbot_data_path", lambda: str(tmp_path)
    )
    attention = chat.context.attention
    item = await attention.report(
        chat.scope, title="Export", content="When?", status="needs_you"
    )
    event = await chat.answer(item, "June")
    path = tmp_path / "report.csv"
    path.write_text("June", encoding="utf-8")
    insert = database.insert_attachment
    copies = []
    sending = None

    async def cancel_after_insert(*args):
        row = await insert(*args)
        copies.append(row.attachment_id)
        sending.cancel()
        await asyncio.sleep(0)
        return row

    async def respond(**kwargs):
        nonlocal sending
        if chat.provider.text_chat.await_count == 1:
            return report_call(title="Export", status="done", content="Ready.")
        sending = asyncio.create_task(
            event.send(MessageChain([File(name=path.name, file=str(path))]))
        )
        with pytest.raises(asyncio.CancelledError):
            await sending
        return reply("Ready.")

    monkeypatch.setattr(database, "insert_attachment", cancel_after_insert)
    await chat.send("", respond=respond, event=event)
    (card,) = await chat.service.inbox()
    assert card["status"] == "unknown"
    assert len(copies) == 1 and not await database.get_attachments(copies)
    assert not list((tmp_path / "attachments").iterdir())
    result, _ = await database.get_platform_message_history("webchat", "room")
    assert result.content["message"] == [{"type": "plain", "text": "Ready."}]


async def test_finished_card_rejects_late_plugin_sends_in_inherited_context(chat):
    from astrbot.core.platform.astr_message_event import event_context

    attention = chat.context.attention
    item = await attention.report(
        chat.scope, title="Export", content="When?", status="needs_you"
    )
    event = await chat.answer(item, "June")
    transport = SimpleNamespace(
        meta=lambda: event.platform_meta, send_by_session=AsyncMock()
    )
    chat.context.platform_manager = SimpleNamespace(platform_insts=[transport])
    finished = asyncio.Event()

    async def late():
        await finished.wait()
        return await Context.send_message(
            chat.context, event.unified_msg_origin, MessageChain().message("Late.")
        )

    with event_context(event):
        background = asyncio.create_task(late())
        await attention.capture_reply(event, MessageChain().message("Done."))
        event.resolve_processing_receipt()
    await asyncio.gather(*attention.running)
    finished.set()
    with pytest.raises(RuntimeError, match="already closed"):
        await background
    transport.send_by_session.assert_not_awaited()


async def test_review_failure_logs_a_stack_without_raw_model_or_db_data(
    chat, caplog, monkeypatch
):
    import linecache

    source_reads = []
    getlines = linecache.getlines

    def read_lines(filename, *args, **kwargs):
        if filename.endswith("test_inbox_followup.py"):
            source_reads.append(filename)
        return getlines(filename, *args, **kwargs)

    monkeypatch.setattr(linecache, "getlines", read_lines)

    async def broken_query(*_args, **_kwargs):
        raise RuntimeError("private contents from a failed query")

    chat.context.attention.store.create = broken_query
    await chat.send(
        "Review sales",
        reply("Which day?"),
        reply('{"status":"needs_you","title":"Audit","content":"Which day?"}'),
    )
    assert "broken_query" in caplog.text
    assert "private contents from a failed query" not in caplog.text
    assert not source_reads


@pytest.mark.parametrize("status", ["done", "waiting", "canceled"])
async def test_terminal_card_and_display_history_roll_back_together(
    chat, database, status
):
    from sqlalchemy import text

    attention = chat.context.attention
    item = await attention.report(
        chat.scope, title="Review", content="Which month?", status="needs_you"
    )
    event = await chat.answer(item, "June")
    async with database.engine.begin() as conn:
        await conn.execute(
            text("""
            CREATE TRIGGER fail_second_row BEFORE INSERT ON platform_message_history
            WHEN NEW.sender_id = 'bot'
            BEGIN SELECT RAISE(ABORT, 'display write failed'); END;
        """)
        )
    report = {"status": status, "title": "June review", "content": "Reviewed."}
    responses = (
        [reply("Reviewed."), reply(json.dumps(report))]
        if status == "done"
        else [report_call(**report), reply("Reviewed.")]
    )
    await chat.send("", *responses, event=event)
    (saved,) = await chat.service.inbox()
    assert saved["status"] == "unknown" and not saved["history_pending"]
    assert saved["answer"] == "June"
    assert not await database.get_platform_message_history("webchat", "room")
    assert chat.provider.text_chat.await_count == 2


async def test_review_uses_relevant_dialogue_without_tools_or_reasoning(chat):
    previous = reply("I'll compare the manifests.")
    previous.reasoning_content = "hidden chain of thought"
    await chat.send(
        "Review the shipping manifests", previous, reply('{"status":"none"}')
    )
    text = "Which date should I use?"
    await chat.send("Last week", reply(text), reply('{"status":"none"}'))
    audit = chat.provider.text_chat.await_args.kwargs
    assert "Review the shipping manifests" in audit["prompt"]
    assert "hidden chain of thought" not in audit["prompt"]
    assert "Last week" in audit["prompt"] and text in audit["prompt"]
    assert len(chat.provider.text_chat.await_args_list) == 2
    assert await chat.context.attention.store.inbox("owner") == []


async def test_history_commit_failure_never_publishes_a_question(chat, monkeypatch):
    finish = AsyncMock(side_effect=RuntimeError("Could not finish"))
    monkeypatch.setattr(
        "astrbot.core.agent.conversation_events.ConversationEventWriter.finish_turn",
        finish,
    )
    await chat.send(
        "Review sales",
        reply("Which date?"),
        reply('{"status":"needs_you","title":"Audit","content":"Which date?"}'),
        failure="history_save_failed",
    )
    assert not await chat.context.attention.store.inbox("owner")
    assert chat.provider.text_chat.await_count == 1


async def test_progress_preserves_the_answer_for_review_and_uses_latest_revision(chat):
    attention = chat.context.attention
    item = await attention.report(
        chat.scope, title="Review", content="Which report?", status="needs_you"
    )
    answer = "June, completed transactions only"
    question = "Which sales office?"
    await chat.send(
        "",
        report_call("early", title="Review", content="All checked.", status="done"),
        report_call(title="Sales", content="Work in progress.", status="working"),
        reply(question),
        reply(
            json.dumps({"status": "needs_you", "title": "Review", "content": question})
        ),
        event=await chat.answer(item, answer),
    )
    assessed = json.loads(chat.provider.text_chat.await_args.kwargs["prompt"])
    assert assessed["request"] == answer
    assert assessed["task"] == {
        "title": item.title,
        "question": item.content,
        "answer": answer,
    }
    (saved,) = await attention.store.inbox("owner")
    assert (saved.id, saved.status, saved.content) == (item.id, "needs_you", question)
    assert saved.version == item.version + 3


@pytest.mark.parametrize("status", ["done", "waiting", "canceled"])
@pytest.mark.parametrize(
    "report", ["assessed", "implicit_id", "explicit_id", "before_failure"]
)
async def test_failed_operation_cannot_be_treated_as_success_by_the_model(
    chat, status, report
):
    attention = chat.context.attention
    item = await attention.report(
        chat.scope, title="Review", content="Which report?", status="needs_you"
    )
    operation = LLMResponse(
        role="assistant",
        tools_call_name=["read_report"],
        tools_call_args=[{}],
        tools_call_ids=["review"],
    )
    event = await chat.answer(item, "The June report")
    outcome = {"status": status, "title": "Review", "content": "Reviewed."}
    responses = [operation]
    if report == "implicit_id":
        responses.append(report_call(**outcome))
    elif report == "before_failure":
        responses.insert(0, report_call(**outcome))
    elif report == "explicit_id":
        claimed = event.get_extra("working_items")[item.id]
        responses.append(
            report_call(**outcome, item_id=item.id, version=claimed.version)
        )
    await chat.send(
        "", *responses, reply("Reviewed."), reply(json.dumps(outcome)), event=event
    )
    (saved,) = await attention.store.inbox("owner")
    assert (saved.id, saved.status) == (item.id, "unknown")
    if report == "before_failure":
        assert chat.provider.text_chat.await_count == 3
        return
    assessed = json.loads(chat.provider.text_chat.await_args.kwargs["prompt"])
    assert assessed["steps"] == [{"name": "read_report", "status": "failed"}]


@pytest.mark.parametrize("status", ["done", "waiting", "canceled"])
@pytest.mark.parametrize("failure", [None, "provider_error", "history_save_failed"])
async def test_answer_report_waits_for_the_committed_turn(
    chat, monkeypatch, status, failure
):
    attention = chat.context.attention
    item = await attention.report(
        chat.scope, title="Audit", content="Which report?", status="needs_you"
    )
    event = await chat.answer(item, "June")
    claimed = event.get_extra("working_items")[item.id]
    when = datetime.now(UTC) + timedelta(hours=1) if status == "waiting" else None
    if failure == "history_save_failed":
        monkeypatch.setattr(
            "astrbot.core.agent.conversation_events.ConversationEventWriter.finish_turn",
            AsyncMock(side_effect=RuntimeError("Could not finish")),
        )
    observed = []

    async def respond(**kwargs):
        if chat.provider.text_chat.await_count == 1:
            return report_call(
                title="Audit",
                content="Checked June.",
                status=status,
                item_id=claimed.id,
                version=claimed.version,
                follow_up=when.isoformat() if when else "",
            )
        (current,) = await attention.store.inbox("owner")
        observed.append((current.status, current.version))
        if failure == "provider_error":
            return LLMResponse(role="err", completion_text="offline")
        return reply("Checked June.")

    await chat.send("", respond=respond, event=event, failure=failure)
    (saved,) = await attention.store.inbox("owner")
    assert (saved.id, saved.version) == (item.id, claimed.version + 1)
    assert saved.status == ("failed" if failure else status)
    assert saved.follow_up == (when.timestamp() if when and not failure else None)
    assert observed == [("working", claimed.version)]
    assert chat.provider.text_chat.await_count == 2


async def test_pending_outcome_never_overwrites_a_concurrent_revision(chat):
    attention = chat.context.attention
    item = await attention.report(
        chat.scope, title="Audit", content="Which month?", status="needs_you"
    )
    event = await chat.answer(item, "June")
    claimed = event.get_extra("working_items")[item.id]

    async def respond(**kwargs):
        if chat.provider.text_chat.await_count == 1:
            return report_call(status="done", title="Audit", content="Checked June.")
        await attention.store.change(claimed, status="canceled")
        return reply("Checked June.")

    await chat.send("", respond=respond, event=event)
    (saved,) = await attention.store.inbox("owner")
    assert (saved.id, saved.status, saved.version) == (
        item.id,
        "canceled",
        claimed.version + 1,
    )
    assert chat.provider.text_chat.await_count == 2


@pytest.mark.parametrize("confirmed", [True, False])
@pytest.mark.parametrize("report_first", [True, False])
@pytest.mark.parametrize("outcome", ["done", "canceled"])
async def test_receipt_only_constrains_the_answered_task_report(
    chat, confirmed, report_first, outcome
):
    async def deliver(event):
        return "Sent." if confirmed else unconfirmed_delivery("Check delivery.")

    chat.context.get_llm_tool_manager.return_value.func_list.append(
        FunctionTool(
            name="deliver",
            parameters={"type": "object", "properties": {}},
            description="Deliver the report.",
            handler=deliver,
            handler_module_path=__name__,
        )
    )
    attention = chat.context.attention
    item = await attention.report(
        chat.scope, title="Send report", content="Which month?", status="needs_you"
    )
    delivery = LLMResponse(
        role="assistant",
        tools_call_name=["deliver"],
        tools_call_args=[{}],
        tools_call_ids=["delivery"],
    )
    report = report_call(
        status=outcome,
        title=item.title,
        content="Stopped." if outcome == "canceled" else "Sent.",
    )
    await chat.send(
        "",
        report if report_first else delivery,
        report_call(
            "other", item_id="", status="done", title="Budget", content="Calculated."
        ),
        delivery if report_first else report,
        reply("Sent."),
        reply(
            json.dumps({"status": outcome, "title": item.title, "content": "Stopped."})
        ),
        event=await chat.answer(item, "June"),
    )
    states = {i.title: i.status for i in await attention.store.inbox("owner")}
    assert states == {"Budget": "done", item.title: outcome if confirmed else "unknown"}
    assert chat.provider.text_chat.await_count == (
        4 if confirmed or report_first else 5
    )


@pytest.mark.parametrize(
    ("separate_status", "outcome", "expected"),
    [("needs_you", "done", "needs_you"), ("working", "needs_you", "unknown")],
)
async def test_explicit_new_report_during_an_answer_keeps_both_tasks(
    chat, separate_status, outcome, expected
):
    attention = chat.context.attention
    item = await attention.report(
        chat.scope, title="Audit", content="Which dates?", status="needs_you"
    )
    separate = report_call(
        "budget",
        item_id="",
        title="Budget",
        status=separate_status,
        content="Which currency?" if separate_status == "needs_you" else "Started",
    )
    text = (
        "June audit complete. Which currency for the budget?"
        if outcome == "done"
        else "Please upload the June audit report."
    )
    await chat.send(
        "",
        separate,
        reply(text),
        reply(json.dumps({"status": outcome, "title": "Audit", "content": text})),
        event=await chat.answer(item, "Use June. Also prepare the budget."),
    )
    items = {i.title: i for i in await attention.store.inbox("owner")}
    assert set(items) == {"Audit", "Budget"}
    assert items["Audit"].id == item.id and items["Audit"].status == outcome
    assert items["Budget"].status == expected
    assert chat.provider.text_chat.await_count == 3
    assert (
        json.loads(chat.provider.text_chat.await_args.kwargs["prompt"])["task"]["title"]
        == "Audit"
    )


@pytest.mark.parametrize("distinct", [False, True])
async def test_answer_never_copies_a_separate_question_to_the_original_card(
    chat, distinct
):
    attention = chat.context.attention
    item = await attention.report(
        chat.scope, title="Audit", content="Which month?", status="needs_you"
    )
    budget = {"status": "needs_you", "title": "Budget", "content": "Which currency?"}
    audit = {"status": "needs_you", "title": "Audit", "content": "Which office?"}
    assessment = audit if distinct else budget
    await chat.send(
        "",
        report_call("budget", item_id="", **budget),
        reply("Which currency? Which office?" if distinct else "Which currency?"),
        reply(json.dumps(assessment)),
        event=await chat.answer(item, "June. Also prepare the budget."),
    )
    rows = await attention.store.inbox("owner")
    pending = {row.id: row.content for row in rows if row.status == "needs_you"}
    assert list(pending.values()).count(budget["content"]) == 1
    assert pending.get(item.id) == (audit["content"] if distinct else None)
    prompt = json.loads(chat.provider.text_chat.await_args.kwargs["prompt"])
    assert prompt["reported_questions"] == [budget["content"]]


async def test_revocation_during_main_reply_skips_the_review_request(chat):
    async def respond(**kwargs):
        chat.tool.active = False
        return reply("Which report?")

    await chat.send("Check a report.", respond=respond)
    assert chat.provider.text_chat.await_count == 1
    assert not await chat.context.attention.store.inbox("owner")


@pytest.mark.parametrize("source", ["api", "managed", "unregistered"])
async def test_only_owner_chat_with_the_registered_tool_is_reviewed(chat, source):
    event = chat.source("Which file?")
    if source == "api":
        event.set_extra("_api_key_allow_admin_role", False)
    elif source == "managed":
        event.set_extra("inbox_question", {})
    else:
        chat.tool.handler_module_path = "plugin.other"
    assert await chat.send("", reply("Which one?"), event=event) == "Which one?"
    assert chat.provider.text_chat.await_count == 1
    assert not await chat.context.attention.store.inbox("owner")


@pytest.mark.parametrize("tool_round", [False, True])
async def test_review_follows_the_provider_that_finished_the_turn(chat, tool_round):
    backup = MagicMock(spec=Provider)
    backup.provider_config = {"id": "backup", "modalities": ["text", "tool_use"]}
    backup.get_model.return_value = "backup-model"
    responses = [reply("Which date?"), reply('{"status":"none"}')]
    if tool_round:
        responses.insert(
            0, report_call(title="Review", status="working", content="Reading.")
        )
    backup.text_chat = AsyncMock(side_effect=responses)
    chat.context.get_config()["agent"]["config"]["model"]["fallback_provider_ids"] = [
        "backup"
    ]
    chat.context.get_provider_by_id.side_effect = lambda key: (
        backup if key == "backup" else chat.provider
    )
    event = chat.source("Review the list")
    event.set_extra("selected_model", "requested-model")
    assert (
        await chat.send(
            "", LLMResponse(role="err", completion_text="offline"), event=event
        )
        == "Which date?"
    )
    assert chat.provider.text_chat.await_count == 1
    assert backup.text_chat.await_count == len(responses)
    main, review = backup.text_chat.await_args_list[-2:]
    final_model = main.kwargs.get("model") or backup.get_model()
    assert (review.kwargs.get("model") or backup.get_model()) == final_model
    assert "func_tool" not in review.kwargs


async def test_explicit_question_is_not_copied_over_another_working_task(chat):
    title = "Sales"
    question = {"title": "Budget", "content": "Which currency?", "status": "needs_you"}
    await chat.send(
        "Prepare sales and budget reports.",
        report_call("sales", title=title, content="Reading.", status="working"),
        report_call("budget", **question),
        reply(question["content"]),
        reply(json.dumps(question)),
    )
    rows = await chat.context.attention.store.inbox("owner")
    assert sorted((row.title, row.status) for row in rows) == [
        ("Budget", "needs_you"),
        (title, "unknown"),
    ]
    assert chat.provider.text_chat.await_count == 3


@pytest.mark.parametrize("scheduled", [False, True])
@pytest.mark.parametrize("outcome", ["failed", "pending"])
async def test_failed_tool_cannot_auto_finish_an_open_progress_report(
    chat, scheduled, outcome
):
    async def check(event):
        if report := event.get_extra("report_tool_outcome"):
            report(outcome, "private-execution-identifier")
        return "The operation exited."

    chat.context.get_llm_tool_manager.return_value.func_list.append(
        FunctionTool(
            name="check",
            description="Check records.",
            parameters={"type": "object", "properties": {}},
            handler=check,
            handler_module_path=__name__,
        )
    )
    event = chat.source("Review")
    if scheduled:
        from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent

        event = AgentWakeupEvent(
            context=chat.context,
            session=event.session,
            platform_meta=event.platform_meta,
            prompt="Review",
            source="cron",
            source_id="review",
        )
        event.set_extra("action_scope", chat.scope)
        event.set_extra(
            "cron_execution",
            CronExecution(
                CronRun(
                    id=1,
                    job_id="review",
                    owner="owner",
                    session=chat.scope.umo,
                    name="Review",
                    started_at=time.time(),
                ),
                "Review",
            ),
        )
    await chat.send(
        "",
        report_call(title="Review", content="Reading.", status="working"),
        LLMResponse(
            role="assistant",
            tools_call_name=["check"],
            tools_call_args=[{}],
            tools_call_ids=["op"],
        ),
        reply("All done."),
        reply('{"title":"Review","content":"All done.","status":"done"}'),
        event=event,
    )
    (row,) = await chat.context.attention.store.inbox("owner")
    assert row.status == "unknown"
    assert chat.provider.text_chat.await_count == 4
    prompt = chat.provider.text_chat.await_args.kwargs["prompt"]
    assert json.loads(prompt)["operation_status"] == outcome
    assert "private-execution-identifier" not in prompt


async def test_stop_cancels_pending_review_and_leaves_the_chat_usable(chat):
    started = asyncio.Event()
    finished = asyncio.Event()

    async def respond(**kwargs):
        if kwargs.get("func_tool"):
            return reply("Which day?")
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            finished.set()

    event = chat.source("Check the report")
    await chat.context.attention.bind(event)
    chat.provider.text_chat = AsyncMock(side_effect=respond)
    turn = await chat.session.run_turn(
        MainAgentInput(event, AgentPermissions(), streaming=False)
    )
    async with asyncio.timeout(3):
        await started.wait()
        turn.request_stop()
        await finished.wait()
        await turn.result()
    assert not await chat.context.attention.store.inbox("owner")
    assert await chat.send("Hello", reply("Hi"), reply('{"status":"none"}')) == "Hi"


@pytest.mark.parametrize("source", ["inbox", "cron", "cron_progress"])
async def test_streaming_follow_up_question_keeps_the_task_and_skips_matching(
    chat, source
):
    attention = chat.context.attention
    item = await attention.report(
        chat.scope, title="Audit", content="Which date?", status="needs_you"
    )
    is_card = source == "inbox"
    if is_card:
        event = await chat.answer(item, "Monday")
    else:
        run = CronRun(
            id=1,
            job_id="weekly",
            owner="owner",
            session=chat.scope.umo,
            name="Audit",
            started_at=time.time(),
        )
        wake = asyncio.create_task(
            wake_main_agent(
                chat.context,
                umo=chat.scope.umo,
                source="cron",
                source_id=run.job_id,
                cron_execution=CronExecution(run, "Audit"),
                action_scope=chat.scope,
                user_prompt="internal instructions",
            )
        )
        event = await asyncio.wait_for(chat.queue.get(), 2)
    question = "Which report?"

    async def stream(**kwargs):
        if source == "cron_progress" and not event.get_extra("working_items"):
            yield report_call(title="Review", content="Reading.", status="working")
            return
        yield LLMResponse(role="assistant", completion_text=question, is_chunk=True)
        yield reply(question)

    chat.provider.text_chat_stream = stream
    decision = reply('{"status":"needs_you","title":"Audit","content":"Which report?"}')
    await chat.send("", decision, event=event, streaming=True)
    if not is_card:
        await asyncio.wait_for(wake, 2)
    assert chat.provider.text_chat.await_count == 1
    prompt = json.loads(chat.provider.text_chat.await_args.kwargs["prompt"])
    assert prompt["reply"] == question
    assert prompt["request"] == ("Monday" if is_card else "Audit")
    items = await attention.store.inbox("owner")
    if is_card:
        assert len(items) == 1 and items[0].id == item.id
    else:
        assert len(items) == 2 and run.status == "waiting"
        assert run.item_id == items[0].id != item.id
    assert items[0].content == question and items[0].status == "needs_you"


@pytest.mark.parametrize(
    ("runtime", "status", "exit_code", "poll", "expected"),
    [
        ("local", "failed", 1, None, "unknown"),
        ("local", "running", None, None, "unknown"),
        ("local", "running", None, "other", "unknown"),
        ("local", "running", None, "same", "done"),
        ("local", "running", None, "failed", "unknown"),
        ("local", "timed_out", 0, None, "unknown"),
        ("local", "completed", 0, None, "done"),
        ("sandbox", "background", 0, None, "unknown"),
        ("sandbox", "running", None, None, "unknown"),
        ("sandbox", "failed", 1, None, "unknown"),
        ("sandbox", "completed", 0, None, "done"),
    ],
)
async def test_card_follows_execution_receipts_not_command_text(
    chat, monkeypatch, runtime, status, exit_code, poll, expected
):
    from astrbot.core.astr_agent_runtime.tools.computer_tools import shell

    chat.context.get_config()["provider_settings"].update(
        computer_use_runtime=runtime,
        computer_use_require_admin=False,
        computer_use_local_permissions={
            "member": {
                "allow_execution": True,
                "allow_network": True,
                "filesystem_scope": "host",
            }
        },
    )
    component = shell.LocalShellComponent()
    component.exec_managed = AsyncMock(
        return_value={
            "session_id": "job",
            "status": status,
            "exit_code": exit_code,
            "session_closed": exit_code is not None,
            "stdout": "ok",
            "stderr": "",
        }
    )
    component.exec = AsyncMock(
        return_value={"exit_code": exit_code, "success": not exit_code}
    )
    target = "other" if poll == "other" else "job"
    component.poll_session = AsyncMock(
        return_value={
            "session_id": target,
            "status": "failed" if poll == "failed" else "completed",
            "exit_code": int(poll == "failed"),
        }
    )
    booter = SimpleNamespace(shell=component)
    monkeypatch.setattr(shell, "get_booter", AsyncMock(return_value=booter))
    monkeypatch.setattr(shell, "get_local_booter", lambda: booter)

    def call(name, **args):
        return LLMResponse(
            role="assistant",
            tools_call_name=[name],
            tools_call_args=[args],
            tools_call_ids=[name],
        )

    item = await chat.context.attention.report(
        chat.scope, title="Check", content="Which month?", status="needs_you"
    )
    task = {"title": "Check", "content": "Checked.", "status": "done"}
    steps = [
        call(
            "astrbot_execute_shell",
            command="check",
            **({"background": True} if status == "background" else {}),
        )
    ]
    if poll:
        steps.append(call("astrbot_shell_session", action="poll", session_id=target))
    await chat.send(
        "",
        report_call(**task),
        *steps,
        reply("Checked."),
        event=await chat.answer(item, "May"),
    )
    (
        component.exec_managed if runtime == "local" else component.exec
    ).assert_awaited_once()
    assert component.poll_session.await_count == bool(poll)
    (saved,) = await chat.context.attention.store.inbox("owner")
    assert saved.status == expected


@pytest.mark.parametrize("delivery", ["attached", "missing", "error", "local_only"])
async def test_card_download_is_part_of_the_reply_or_remains_unconfirmed(
    chat, database, monkeypatch, tmp_path, delivery, caplog
):
    from pathlib import Path

    from astrbot.core.astr_agent_runtime.tools.computer_tools import fs

    chat.context.get_config()["provider_settings"].update(
        computer_use_runtime="sandbox",
        computer_use_require_admin=False,
        sandbox={"booter": "shipyard_neo"},
    )

    async def download(remote_path, local_path):
        Path(local_path).write_text("report", encoding="utf-8")

    sandbox = SimpleNamespace(download_file=AsyncMock(side_effect=download))
    monkeypatch.setattr(fs, "get_booter", AsyncMock(return_value=sandbox))
    monkeypatch.setattr(fs, "get_astrbot_temp_path", lambda: str(tmp_path))
    item = await chat.context.attention.report(
        chat.scope, title="Export", content="Which file?", status="needs_you"
    )
    event = await chat.answer(item, "June.csv")
    chat.context.send_message = AsyncMock(return_value=True)
    monkeypatch.setattr(
        "astrbot.core.attention.get_astrbot_data_path", lambda: str(tmp_path)
    )
    failed = delivery in ("missing", "error")
    if failed:
        monkeypatch.setattr(
            database,
            "insert_attachment",
            AsyncMock(
                return_value=None,
                side_effect=OSError() if delivery == "error" else None,
            ),
        )
    operation = LLMResponse(
        role="assistant",
        tools_call_name=["astrbot_download_file"],
        tools_call_args=[
            {"remote_path": "June.csv", "also_send_to_user": delivery != "local_only"}
        ],
        tools_call_ids=["export"],
    )
    await chat.send(
        "",
        operation,
        reply("Saved."),
        reply('{"status":"done","title":"Export","content":"Saved."}'),
        event=event,
    )
    sandbox.download_file.assert_awaited_once()
    (saved,) = await chat.service.inbox()
    assert saved["status"] == ("unknown" if failed else "done")
    if failed:
        errors = [
            r
            for r in caplog.records
            if r.levelno >= 30
            and ("attachment" in r.message or "sending file" in r.message)
        ]
        assert len(errors) == 1
    result, answer = await database.get_platform_message_history("webchat", "room")
    assert answer.content["message"] == [{"type": "plain", "text": "June.csv"}]
    parts = result.content["message"]
    assert parts[0] == {"type": "plain", "text": "Saved."}
    if delivery == "attached":
        file = parts[1]
        assert len(parts) == 2 and file["type"] == "file"
        assert file["filename"] == "June.csv" and "path" not in file
        stored = await database.get_attachment_by_id(file["attachment_id"])
        assert Path(stored.path).read_text(encoding="utf-8") == "report"
    else:
        assert len(parts) == 1
    chat.context.send_message.assert_not_awaited()


@pytest.mark.parametrize("target", ["current", "mention", "other", "failed"])
async def test_card_message_tool_keeps_its_recipient_and_attaches_a_file_once(
    chat, database, monkeypatch, tmp_path, target
):
    from astrbot.core.astr_agent_runtime.tools import message_tools
    from astrbot.core.message.components import File

    monkeypatch.setattr(message_tools, "get_astrbot_temp_path", lambda: str(tmp_path))
    monkeypatch.setattr(
        "astrbot.core.attention.get_astrbot_data_path", lambda: str(tmp_path)
    )
    doc = tmp_path / "June.csv"
    doc.write_text("report", encoding="utf-8")
    item = await chat.context.attention.report(
        chat.scope, title="Export", content="Which month?", status="needs_you"
    )
    event = await chat.answer(item, "June")
    current = target != "other"
    if target == "failed":
        monkeypatch.setattr(database, "insert_attachment", AsyncMock(return_value=None))
    messages = [{"type": "file", "path": str(doc), "text": "Ready."}]
    if target == "mention":
        messages.insert(0, {"type": "mention_user", "mention_user_id": "user"})
    message = LLMResponse(
        role="assistant",
        tools_call_name=["send_message_to_user"],
        tools_call_args=[
            {
                "session": chat.scope.umo if current else "target:GroupMessage:room",
                "messages": messages,
            }
        ],
        tools_call_ids=["send"],
    )
    result = MessageChain().message("Ready.")
    if target == "current":
        result.chain.extend(File(name=doc.name, file=str(doc)) for _ in range(2))
    await chat.send(
        "",
        report_call(title=item.title, status="done", content="Exported."),
        message,
        LLMResponse(role="assistant", result_chain=result),
        event=event,
    )
    chat.context.send_message.assert_not_awaited()
    (card,) = await chat.service.inbox()
    delivered = target in ("current", "mention")
    assert card["status"] == ("done" if delivered else "unknown")
    row, _ = await database.get_platform_message_history("webchat", "room")
    parts = row.content["message"]
    assert parts[0] == {"type": "plain", "text": "Ready."}
    assert [part["type"] for part in parts[1:]] == (["file"] if delivered else [])
    assert len(list((tmp_path / "attachments").glob("*"))) == int(delivered)


@pytest.mark.parametrize(
    "delivery",
    ["context", "event", "direct", "mixed", "missing", "direct_missing", "lost"],
)
async def test_card_keeps_plugin_output_and_an_explicit_result_together(
    chat, database, monkeypatch, tmp_path, delivery, caplog
):
    from astrbot.core.message.components import File, Json
    from astrbot.core.platform.astr_message_event import event_context

    item = await chat.context.attention.report(
        chat.scope, title="Export", content="Which month?", status="needs_you"
    )
    event = await chat.answer(item, "June")
    transport = SimpleNamespace(
        meta=lambda: event.platform_meta, send_by_session=AsyncMock()
    )
    chat.context.platform_manager = SimpleNamespace(platform_insts=[transport])
    chat.context.send_message = Context.send_message.__get__(chat.context)
    doc = tmp_path / "June.csv"
    doc.write_text("report", encoding="utf-8")
    monkeypatch.setattr(
        "astrbot.core.attention.get_astrbot_data_path", lambda: str(tmp_path)
    )
    if delivery in ("missing", "direct_missing"):
        monkeypatch.setattr(database, "insert_attachment", AsyncMock(return_value=None))

    async def export(event):
        if delivery == "direct":
            return event.plain_result("Ready.")
        file = MessageChain([File(name=doc.name, file=str(doc))])
        if delivery in ("mixed", "direct_missing"):
            return event.chain_result(
                [Plain("Ready."), *file.chain, Json({"internal": True})]
            )
        if delivery == "event":
            await event.send(file)
        else:
            await chat.context.send_message(event.unified_msg_origin, file)
        if delivery == "lost":
            (copy,) = (tmp_path / "attachments").iterdir()
            copy.unlink()
        await event.send(MessageChain().message("Ready."))
        return "Saved"

    chat.context.get_llm_tool_manager.return_value.func_list.append(
        FunctionTool(
            name="export",
            description="Export orders.",
            parameters={"type": "object", "properties": {}},
            handler=export,
            handler_module_path=__name__,
        )
    )
    with event_context(event):
        await chat.send(
            "",
            report_call(title=item.title, status="done", content="Exported."),
            LLMResponse(
                role="assistant",
                tools_call_name=["export"],
                tools_call_args=[{}],
                tools_call_ids=["export"],
            ),
            reply("Ready."),
            event=event,
        )
    transport.send_by_session.assert_not_awaited()
    (card,) = await chat.service.inbox()
    failed = delivery in ("missing", "direct_missing", "lost")
    assert card["status"] == ("unknown" if failed else "done")
    if failed:
        errors = [
            r
            for r in caplog.records
            if r.levelno >= 30 and "attachment" in r.message.lower()
        ]
        assert len(errors) == 1
    row, answer = await database.get_platform_message_history("webchat", "room")
    assert answer.content["message"] == [{"type": "plain", "text": "June"}]
    parts = row.content["message"]
    assert parts[0] == {"type": "plain", "text": "Ready."}
    assert [p["type"] for p in parts[1:]] == (
        ["file"] if delivery in ("context", "event", "mixed") else []
    )


async def test_card_keeps_both_button_rows_when_final_text_repeats_tool_output(
    chat, database
):
    from astrbot.core.message.components import ActionRow, Button

    def message(label):
        button = Button(
            id=label, label=label, action=Button.UrlAction(url="https://example.org")
        )
        return MessageChain([Plain("Ready."), ActionRow(buttons=[button])])

    async def show_report(event):
        await event.send(message("Report"))
        return "Saved"

    chat.context.get_llm_tool_manager.return_value.func_list.append(
        FunctionTool(
            name="show_report",
            description="Show report.",
            parameters={"type": "object", "properties": {}},
            handler=show_report,
            handler_module_path=__name__,
        )
    )
    item = await chat.context.attention.report(
        chat.scope, title="Report", content="Which month?", status="needs_you"
    )
    await chat.send(
        "",
        report_call(title=item.title, status="done", content="Saved."),
        LLMResponse(
            role="assistant",
            tools_call_name=["show_report"],
            tools_call_args=[{}],
            tools_call_ids=["report-link"],
        ),
        LLMResponse(role="assistant", result_chain=message("Details")),
        event=await chat.answer(item, "June"),
    )
    chat.context.send_message.assert_not_awaited()
    result, _ = await database.get_platform_message_history("webchat", "room")
    text, first, second = result.content["message"]
    assert text == {"type": "plain", "text": "Ready."}
    assert first["type"] == second["type"] == "actionrow"
    assert first["buttons"][0]["label"] == "Report"
    assert second["buttons"][0]["label"] == "Details"


@pytest.mark.parametrize("last", ["tool", "final", "removed"])
async def test_card_keeps_latest_file_and_distinct_same_named_files(
    chat, database, tmp_path, monkeypatch, last
):
    from pathlib import Path

    from astrbot.core.message.components import File

    monkeypatch.setattr(
        "astrbot.core.attention.get_astrbot_data_path", lambda: str(tmp_path)
    )
    attention = chat.context.attention
    item = await attention.report(
        chat.scope, title="Export", content="When?", status="needs_you"
    )
    event = await chat.answer(item, "June")
    for filename, text in [("a.csv", "draft"), ("b.csv", "July")]:
        path = tmp_path / filename
        path.write_text(text, encoding="utf-8")
        await event.send(MessageChain([File(name="orders.csv", file=str(path))]))
    path = tmp_path / "a.csv"
    path.write_text("June", encoding="utf-8")
    doc = File(name="orders.csv", file=path.as_uri())
    final = MessageChain().message("Ready.")
    if last != "final":
        await event.send(MessageChain([doc]))
    if last == "removed":
        path.unlink()
    if last != "tool":
        final.chain.append(doc)
    await attention.capture_reply(event, final)
    event.resolve_processing_receipt()
    await asyncio.gather(*attention.running)
    result, _ = await database.get_platform_message_history("webchat", "room")
    _, first, second = result.content["message"]
    for part, expected in [(first, "June"), (second, "July")]:
        stored = await database.get_attachment_by_id(part["attachment_id"])
        assert Path(stored.path).read_text(encoding="utf-8") == expected
    assert len(list((tmp_path / "attachments").iterdir())) == 2


async def test_card_inline_chart_and_cached_chart_are_one_image(
    chat, database, tmp_path, monkeypatch
):
    import base64

    from astrbot.core.message.components import Image

    monkeypatch.setattr(
        "astrbot.core.attention.get_astrbot_data_path", lambda: str(tmp_path)
    )
    attention = chat.context.attention
    item = await attention.report(
        chat.scope, title="Chart", content="When?", status="needs_you"
    )
    event = await chat.answer(item, "June")
    data = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+A3aUAAAAASUVORK5CYII="
    path = tmp_path / "chart.png"
    path.write_bytes(base64.b64decode(data))
    await event.send(MessageChain([Image.fromBase64(data)]))
    await event.send(MessageChain([Image.fromFileSystem(str(path))]))
    await attention.capture_reply(event, MessageChain().message("Ready."))
    event.resolve_processing_receipt()
    await asyncio.gather(*attention.running)
    result, _ = await database.get_platform_message_history("webchat", "room")
    assert [part["type"] for part in result.content["message"]] == ["plain", "image"]
    assert len(list((tmp_path / "attachments").iterdir())) == 1


async def test_local_card_does_not_publish_pipeline_metadata(chat, database):
    item = await chat.context.attention.report(
        chat.scope, title="Export", content="When?", status="needs_you"
    )
    event = await chat.answer(item, "June")
    for kind in ("reasoning", "tool_call", "tool_call_result", "agent_stats"):
        await event.send(MessageChain(type=kind).message("internal"))
    await chat.context.attention.capture_reply(event, MessageChain().message("Done."))
    event.resolve_processing_receipt()
    await asyncio.gather(*chat.context.attention.running)
    chat.context.send_message.assert_not_awaited()
    result, _ = await database.get_platform_message_history("webchat", "room")
    assert result.content["message"] == [{"type": "plain", "text": "Done."}]


async def test_card_respects_plugin_error_receipts_without_reading_error_text(chat):
    async def check(event):
        if report := event.get_extra("report_tool_error"):
            report("private detail")
        return "No records available"

    chat.context.get_llm_tool_manager.return_value.func_list.append(
        FunctionTool(
            name="check",
            description="Check report.",
            parameters={"type": "object", "properties": {}},
            handler=check,
            handler_module_path=__name__,
        )
    )
    item = await chat.context.attention.report(
        chat.scope, title="Check", content="Which month?", status="needs_you"
    )
    task = {"title": "Check", "content": "Sent.", "status": "waiting"}
    operation = LLMResponse(
        role="assistant",
        tools_call_name=["check"],
        tools_call_args=[{}],
        tools_call_ids=["check"],
    )
    await chat.send(
        "",
        operation,
        report_call(**task),
        reply("Sent."),
        reply(json.dumps(task)),
        event=await chat.answer(item, "May"),
    )
    (saved,) = await chat.context.attention.store.inbox("owner")
    assert saved.status == "unknown"
    assert chat.provider.text_chat.await_count == 4
    assert "private detail" not in chat.provider.text_chat.await_args.kwargs["prompt"]


async def test_queued_delegation_cannot_close_the_answered_card(chat, database):
    from astrbot.core.astr_agent_runtime.subagents.service import SubAgentService
    from astrbot.core.astr_agent_runtime.subagents.store import (
        AgentState,
        SubAgentStore,
    )

    runtime = chat.session.runtime
    chat.context._db = database
    chat.context.persona_manager.get_persona_v3_by_id = lambda _: None
    chat.context.get_current_chat_provider_id = AsyncMock(return_value="offline")
    chat.context.get_all_providers.return_value = [chat.provider]
    chat.context.get_config()["agent"]["config"]["subagents"].update(
        enabled=True, config_ids=[], max_concurrent_agents=1
    )
    service = runtime.subagents = SubAgentService(
        SubAgentStore(database), {"astrbot": runtime}
    )
    item = await chat.context.attention.report(
        chat.scope, title="Audit", content="Which month?", status="needs_you"
    )
    delegate = LLMResponse(
        role="assistant",
        tools_call_name=["spawn_agent"],
        tools_call_args=[{"messages": [{"type": "plain", "text": "Audit May"}]}],
        tools_call_ids=["delegate"],
    )
    try:
        async with service._slot(chat.scope.umo, 1):
            await chat.send(
                "",
                delegate,
                reply("Audit finished."),
                reply('{"status":"done","title":"Audit","content":"Checked."}'),
                event=await chat.answer(item, "May"),
            )
            (worker,) = service.store.agents.values()
            assert worker.current.state == AgentState.PENDING
            (saved,) = await chat.context.attention.store.inbox("owner")
            assert saved.status == "unknown"
            prompt = json.loads(chat.provider.text_chat.await_args.kwargs["prompt"])
            assert prompt["operation_status"] == "pending"
    finally:
        await service.close()


@pytest.mark.parametrize("handoff", [False, True])
async def test_background_submission_does_not_settle_a_card(chat, monkeypatch, handoff):
    from astrbot.core.agent.agent import Agent
    from astrbot.core.agent.handoff import HandoffTool
    from astrbot.core.astr_agent_runtime.inbox import prepare_inbox
    from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor

    item = await chat.context.attention.report(
        chat.scope, title="Check", content="Which month?", status="needs_you"
    )
    event = await chat.answer(item, "May")
    prepare_inbox(event)
    context = SimpleNamespace(context=SimpleNamespace(event=event))
    tool = (
        HandoffTool(Agent(name="helper"))
        if handoff
        else FunctionTool(
            name="check",
            description="Check.",
            parameters={"type": "object"},
            is_background_task=True,
        )
    )
    worker = AsyncMock()
    monkeypatch.setattr(
        FunctionToolExecutor,
        "_do_handoff_background" if handoff else "_execute_background",
        worker,
    )
    try:
        [submitted] = [
            result
            async for result in FunctionToolExecutor.execute(
                tool, context, background_task=True
            )
        ]
        await asyncio.sleep(0)
        worker.assert_awaited_once()
        assert not submitted.isError
        state = event.get_extra("inbox_turn")
        assert not state.can_report("done") and not state.can_report("waiting")
    finally:
        event.resolve_processing_receipt()
        await asyncio.gather(*chat.context.attention.running)


@pytest.mark.parametrize("source", ["chat", "cron", "inbox"])
async def test_card_receipts_leave_other_consumers_untouched(chat, source):
    from astrbot.core.astr_agent_runtime.inbox import prepare_inbox
    from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent

    event = chat.source("Check")
    if source != "chat":
        event = AgentWakeupEvent(
            context=chat.context,
            session=event.session,
            platform_meta=event.platform_meta,
            prompt="Check",
            source=source,
            source_id="task",
        )
    event.set_extra("action_scope", chat.scope)
    callbacks = ("report_tool_error", "report_tool_outcome")
    if source == "cron":
        event.set_extra("cron_execution", object())
    if source == "inbox":
        event.set_extra("working_items", {"task": object()})
    for key in callbacks:
        event.set_extra(key, MagicMock())
    original = {key: event.get_extra(key) for key in callbacks}
    prepare_inbox(event)
    assert event.get_extra("inbox_turn") is not None
    for key, callback in original.items():
        assert event.get_extra(key) is callback


@pytest.mark.parametrize("booter", ["local", "shipyard_neo", "cua"])
@pytest.mark.parametrize("success", [False, True])
async def test_silent_python_receipt_prevents_false_completion(
    chat, monkeypatch, booter, success
):
    from astrbot.core.astr_agent_runtime.computer.booters.cua import CuaPythonComponent
    from astrbot.core.astr_agent_runtime.computer.booters.shipyard_neo import (
        NeoPythonComponent,
    )
    from astrbot.core.astr_agent_runtime.tools.computer_tools import python

    local = booter == "local"
    chat.context.get_config()["provider_settings"].update(
        computer_use_runtime="local" if local else "sandbox",
        computer_use_local_permissions={
            "member": {
                "allow_execution": True,
                "allow_network": True,
                "filesystem_scope": "host",
            }
        },
        computer_use_require_admin=False,
        sandbox={"booter": booter},
    )
    sdk = SimpleNamespace(
        python=SimpleNamespace(
            exec=AsyncMock(return_value={"success": success, "output": ""})
        )
    )
    if local:
        component = python.LocalPythonComponent()
    else:
        component = (
            CuaPythonComponent(sdk) if booter == "cua" else NeoPythonComponent(sdk)
        )
    component.exec = AsyncMock(wraps=component.exec)
    machine = SimpleNamespace(python=component)
    monkeypatch.setattr(python, "get_local_booter", lambda: machine)
    monkeypatch.setattr(python, "get_booter", AsyncMock(return_value=machine))
    item = await chat.context.attention.report(
        chat.scope, title="Check", content="Which month?", status="needs_you"
    )
    operation = LLMResponse(
        role="assistant",
        tools_call_name=[
            "astrbot_execute_python" if local else "astrbot_execute_ipython"
        ],
        tools_call_args=[
            {"code": "pass" if success else "raise SystemExit(1)", "silent": True}
        ],
        tools_call_ids=["python"],
    )
    await chat.send(
        "",
        report_call(title="Check", content="Checked.", status="done"),
        operation,
        reply("Checked."),
        event=await chat.answer(item, "May"),
    )
    component.exec.assert_awaited_once()
    (saved,) = await chat.context.attention.store.inbox("owner")
    assert saved.status == ("done" if success else "unknown")


@pytest.mark.parametrize(
    ("tool", "result", "expected"),
    [
        ("exec", {"success": False}, "failed"),
        ("exec", {"success": True, "exit_code": 1}, "failed"),
        (
            "exec",
            {"success": True, "exit_code": None, "output": '{"success":false}'},
            "completed",
        ),
        ("exec_batch", {"success": False}, "failed"),
        (
            "exec_batch",
            {"success": True, "results": [{"exit_code": 0}, {"exit_code": 1}]},
            "failed",
        ),
        ("run_skill", {"success": False}, "failed"),
        (
            "run_skill",
            {"success": True, "total_steps": 2, "completed_steps": 1},
            "pending",
        ),
        (
            "run_skill",
            {
                "success": True,
                "total_steps": 1,
                "completed_steps": 1,
                "results": [{"exit_code": 0}],
            },
            "completed",
        ),
        ("click", {"success": False}, "failed"),
        ("type_text", {"success": False}, "failed"),
        ("type_text", {"success": True, "status": "ok"}, "completed"),
        ("screenshot", {"success": False}, "failed"),
    ],
)
async def test_browser_and_desktop_report_sdk_results_without_changing_output(
    chat, monkeypatch, tool, result, expected
):
    from astrbot.core.agent.run_context import ContextWrapper
    from astrbot.core.astr_agent_runtime.tools.computer_tools import cua
    from astrbot.core.astr_agent_runtime.tools.computer_tools.shipyard_neo import (
        browser,
    )

    event = chat.source("Check")
    report = MagicMock()
    event.set_extra("report_tool_outcome", report)
    chat.context.get_config()["provider_settings"]["computer_use_require_admin"] = False
    context = ContextWrapper(context=SimpleNamespace(event=event, context=chat.context))
    component = SimpleNamespace(**{tool: AsyncMock(return_value=result)})
    monkeypatch.setattr(
        browser, "_get_browser_component", AsyncMock(return_value=component)
    )
    monkeypatch.setattr(cua, "_get_gui_component", AsyncMock(return_value=component))
    method, args = {
        "exec": (browser.BrowserExecTool, {"cmd": "snapshot"}),
        "exec_batch": (browser.BrowserBatchExecTool, {"commands": ["snapshot"]}),
        "run_skill": (browser.RunBrowserSkillTool, {"skill_key": "check"}),
        "click": (cua.CuaMouseClickTool, {"x": 1, "y": 2}),
        "type_text": (cua.CuaKeyboardTypeTool, {"text": "Check"}),
        "screenshot": (
            cua.CuaScreenshotTool,
            {"send_to_user": False, "return_image_to_llm": False},
        ),
    }[tool]
    output = await method().call(context, **args)
    if tool == "screenshot":
        assert json.loads(output.content[0].text)["success"] is False
    else:
        assert json.loads(output) == result
    assert [call.args[0] for call in report.call_args_list] == [expected]


async def test_silent_python_preserves_the_tool_output_with_or_without_a_receipt(chat):
    from astrbot.core.astr_agent_runtime.computer.booters.cua import CuaPythonComponent
    from astrbot.core.astr_agent_runtime.tools.computer_tools.python import (
        handle_result,
    )

    execute = AsyncMock(return_value={"success": True, "exit_code": 1})
    python = CuaPythonComponent(SimpleNamespace(python=SimpleNamespace(exec=execute)))
    result = await python.exec("raise SystemExit(1)", silent=True)
    context = SimpleNamespace(event=chat.source("Check"))
    original = await handle_result(result, context)
    report = MagicMock()
    context.event.set_extra("report_tool_outcome", report)
    assert await handle_result(result, context) == original
    assert original.content[0].text == "No output." and not original.isError
    report.assert_called_once_with("failed")
