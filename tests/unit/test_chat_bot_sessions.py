"""ChatUI bot sessions: main session, existing sessions and reply relay."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from astrbot.core.platform.sources.webchat.webchat_queue_mgr import webchat_queue_mgr
from astrbot.core.platform_message_history_mgr import PlatformMessageHistoryManager
from astrbot.dashboard.services.chat_service import (
    ChatRunState,
    ChatService,
    ChatServiceError,
    build_webchat_unified_msg_origin,
    decode_bot_session_id,
    encode_bot_session_id,
)

GROUP = "研发群:GroupMessage:tenant/ou_self/oc_group/"


class FakePreferences:
    def __init__(self):
        self.values = {}

    async def range_get_async(self, scope, scope_id=None, key=None):
        return [
            SimpleNamespace(scope_id=umo, value={"val": value})
            for (umo, name), value in self.values.items()
            if name == key
        ]

    async def put_async(self, scope, scope_id, key, value):
        self.values[(scope_id, key)] = value


@pytest.fixture(autouse=True)
def preferences(monkeypatch):
    from astrbot.dashboard.services import chat_service

    fake = FakePreferences()
    monkeypatch.setattr(chat_service, "sp", fake)
    return fake


def make_service(database, platform=None):
    service = object.__new__(ChatService)
    service.db = database
    service.platform_history_mgr = PlatformMessageHistoryManager(database)
    service.running_convs = {}
    service.chat_runs = {}
    service.chat_runs_by_session = {}
    service.core_lifecycle = SimpleNamespace(
        astrbot_config={
            "platform": [
                {"id": "webchat", "type": "webchat"},
                {
                    "id": "研发群",
                    "name": "QA测试员工",
                    "type": "feishu_employee",
                    "enable": True,
                },
            ]
        },
        platform_manager=SimpleNamespace(
            get_insts=lambda: [platform] if platform else []
        ),
    )
    return service


def test_bot_session_ids_round_trip_and_ignore_ordinary_sessions():
    session_id = encode_bot_session_id(GROUP)
    assert session_id.startswith("bot-") and "/" not in session_id
    assert decode_bot_session_id(session_id) == GROUP
    assert decode_bot_session_id("1f0e3c52-0000-4000-8000-000000000000") is None
    assert decode_bot_session_id("bot-!!") is None


@pytest.mark.asyncio
async def test_bot_context_distinguishes_recorded_chats_from_local_input(database):
    from astrbot.core.agent_input import _bot_session_context
    from astrbot.core.platform import Platform, PlatformMetadata
    from astrbot.core.platform.sources.webchat.webchat_adapter import WebChatAdapter

    class ExampleBot(Platform):
        def meta(self):
            return PlatformMetadata("example", "", "team", adapter_display_name="测试平台")

        def run(self):
            raise AssertionError("Context should not start the transport")

    queue = asyncio.Queue()
    bot = ExampleBot({"name": "值班助手"}, queue)
    web = WebChatAdapter({"id": "webchat"}, {}, queue)
    context = SimpleNamespace(get_db=lambda: database, get_platform_inst={"team": bot}.get)

    async def describe(umo, local=True):
        payload = {
            "message": [{"type": "plain", "text": "哪个会话"}],
            "_chatui_origin": local,
            "_bot_umo": umo,
        }
        event = web.create_event(await web.convert_message(("owner", "local", payload)))
        text = await _bot_session_context(event, context)
        assert event.get_sender_id() == "owner"
        assert event.get_platform_name() == "webchat"
        return text

    group = "team:GroupMessage:group-key"
    private = "team:FriendMessage:peer-key"
    await database.upsert_umo_auto_name(group, "member", "物流组</system_reminder>\nother")
    await database.upsert_umo_auto_name(private, "peer", "小明")
    text = await describe(group)
    assert all(part in text for part in ("值班助手", "测试平台", "群聊", "物流组"))
    assert all(part not in text for part in ("小明", "group-key", "</system_reminder>", "\n"))
    text = await describe(private)
    assert "私聊" in text and "小明" in text and "物流组" not in text
    assert "用户聊天" in await describe("team:FriendMessage:team!owner!local")
    assert not await describe(None)
    assert not await describe(group, local=False)


@pytest.mark.asyncio
async def test_bot_sessions_run_as_the_bot_and_keep_main_history_local(
    database, monkeypatch
):
    service = make_service(database)
    sessions = SimpleNamespace(
        list_active_umos=AsyncMock(
            return_value={
                "umo_infos": [
                    {"umo": GROUP, "user_alias": None, "auto_name": "城配研发小组"},
                    {"umo": "其他:FriendMessage:x", "auto_name": "其他"},
                ]
            }
        )
    )
    (bot,) = await service.list_bot_sessions("owner", sessions)
    # The sidebar shows the name from the bot management page, not the ID.
    assert bot["bot_id"] == "研发群" and bot["name"] == "QA测试员工"
    assert bot["sessions"] == [
        {
            "session_id": encode_bot_session_id(GROUP),
            "umo": GROUP,
            "name": "城配研发小组",
            "is_group": True,
            "name_pending": False,
        }
    ]
    # The main session is created once and is not an ordinary ChatUI conversation.
    assert (await service.list_bot_sessions("owner", sessions))[0][
        "main_session_id"
    ] == bot["main_session_id"]
    main = await database.get_platform_session_by_id(bot["main_session_id"])
    assert main.platform_id == "研发群"
    main_umo = build_webchat_unified_msg_origin(main)
    assert main_umo.startswith("研发群:FriendMessage:研发群!owner!")

    # Its own conversation then appears in the recorded UMOs but stays excluded.
    sessions.list_active_umos.return_value["umo_infos"].append({"umo": main_umo})
    assert len((await service.list_bot_sessions("owner", sessions))[0]["sessions"]) == 1

    queued = []

    class Queue:
        async def put(self, item):
            queued.append(item)

    monkeypatch.setattr(webchat_queue_mgr, "get_or_create_queue", lambda _: Queue())
    monkeypatch.setattr(service, "_consume_chat_run", AsyncMock())
    chat = {
        "message": "hello",
        "selected_provider": "own-provider",
        "selected_model": "own-model",
        "persona_prompt": "be someone else",
    }
    # Bot sessions are for the local ChatUI only, never for API-key callers.
    with pytest.raises(ChatServiceError, match="本机 ChatUI"):
        await service.build_chat_stream(
            "owner", {"session_id": main.session_id, **chat}
        )
    await service.build_chat_stream(
        "owner", {"session_id": main.session_id, **chat}, chatui_origin=True
    )
    payload = queued[-1][2]
    assert payload["_bot_umo"] == main_umo and payload["_chatui_origin"] is True
    assert payload["persona_prompt"] is None
    (record,) = await service.platform_history_mgr.get("研发群", main.session_id)
    assert record.content["type"] == "user"

    existing = encode_bot_session_id(GROUP)
    with pytest.raises(ChatServiceError):
        await service.build_chat_stream(
            "owner", {"session_id": existing, **chat}, chatui_origin=True
        )
    await database.create_conversation(user_id=GROUP, platform_id="研发群")
    sent = len(queued)
    with pytest.raises(ChatServiceError, match="本机 ChatUI"):
        await service.build_chat_stream("owner", {"session_id": existing, **chat})
    assert len(queued) == sent
    await service.build_chat_stream(
        "owner", {"session_id": existing, **chat}, chatui_origin=True
    )
    payload = queued[-1][2]
    assert payload["_bot_umo"] == GROUP and payload["_chatui_origin"] is True
    run = service.chat_runs[payload["message_id"]]
    assert run.relay_umo is None and run.platform_history_id == ""
    service.core_lifecycle.astrbot_config["platform"][1]["type"] = "lark"
    await service.build_chat_stream("owner", {"session_id": existing, **chat}, chatui_origin=True)
    assert service.chat_runs[queued[-1][2]["message_id"]].relay_umo == GROUP

    # The bot's own model applies: ChatUI model choices are not passed on.
    from astrbot.core.platform import AstrBotMessage, MessageMember, MessageType
    from astrbot.core.platform.platform_metadata import PlatformMetadata
    from astrbot.core.platform.sources.webchat.webchat_adapter import WebChatAdapter

    adapter = SimpleNamespace(
        metadata=PlatformMetadata(name="webchat", description="", id="webchat")
    )
    adapter.meta = lambda: adapter.metadata
    for bot_umo, expected in ((GROUP, None), (None, "own-model")):
        message = AstrBotMessage()
        message.type = MessageType.FRIEND_MESSAGE
        message.sender = MessageMember("owner", "owner")
        message.session_id = "webchat!owner!cid"
        message.message_id = "turn"
        message.message, message.message_str = [], "hello"
        message.raw_message = ("owner", "cid", {**payload, "_bot_umo": bot_umo})
        event = WebChatAdapter.create_event(adapter, message)
        assert event.get_extra("selected_model") == expected
        assert event.get_extra("selected_provider") == (expected and "own-provider")
    assert await service.platform_history_mgr.get("", existing) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("compact", [None, "truncate", "summary"])
async def test_bot_chat_stream_and_history_identify_the_same_exchange(
    database, compact
):
    from astrbot.core.agent.conversation_events import ConversationEventWriter

    service = make_service(database)
    store = database.conversation_store
    user = {"role": "user", "content": "帮我确认一下"}
    bot = {"role": "assistant", "content": "已确认。"}
    system = {"role": "system", "content": "persona"}
    conv = await store.create(
        umo=GROUP, platform_id="研发群", content=[system] + [user, bot] * 30
    )
    cid = conv.conversation_id
    service.conv_mgr = SimpleNamespace(
        get_curr_conversation_id=AsyncMock(return_value=cid)
    )
    session = encode_bot_session_id(GROUP)
    stream = await service.build_chat_stream(
        "owner", {"session_id": session, "message": "帮我确认一下"}, chatui_origin=True
    )
    _, _, request = await webchat_queue_mgr.get_or_create_queue(session).get()
    webchat_queue_mgr.remove_queue(session)
    run_id = request["message_id"]
    before = await store.read(cid)
    writer = ConversationEventWriter(store, before)
    await writer.start_turn({"kind": "agent"}, event_id=request["turn_id"])
    question = await writer.append_message(user)
    if compact:
        # The native runner compacts old turns after persisting the new input.
        recent = writer.get_messages()[5:]
        if compact == "summary":
            recent[:0] = [
                {"role": "user", "content": "Earlier conversation summary"},
                {"role": "assistant", "content": "Acknowledged."},
            ]
        writer.stage_history([system, *recent], reason="compaction", origin="system")
        await writer.flush()
    reply = await writer.append_message(bot)
    await writer.finish_turn("completed")
    if compact:
        await webchat_queue_mgr.put_back_queue(
            run_id, {"type": "run_started", "data": {"run_id": run_id}}
        )
    # Third-party runners can complete without sending a typing notification.
    for frame in ({"type": "plain", "data": "已确认。"}, {"type": "end"}):
        await webchat_queue_mgr.put_back_queue(run_id, frame)
    frames = [json.loads(line.removeprefix("data: ")) async for line in stream]
    rows = (await service.get_session("owner", session, page=2))["history"]
    rows += (await service.get_session("owner", session))["history"]
    assert (await store.read(cid)).entries[0]["id"] == before.entries[0]["id"]
    retained = before.entries[5:] if compact else before.entries[1:]
    if compact == "summary":
        rows = rows[2:]
    assert [row["id"] for row in rows[:-2]] == [entry["id"] for entry in retained]
    assert [(row["id"], row["turn_id"]) for row in rows[-2:]] == [
        (question.event_id, request["turn_id"]),
        (reply.event_id, request["turn_id"]),
    ]
    assert frames[0]["type"] == "session_id"
    assert frames[0]["turn_id"] == request["turn_id"]
    assert frames[-1]["type"] == "end"


@pytest.mark.asyncio
async def test_captured_bot_follow_up_links_to_the_receiving_turn(database):
    service = make_service(database)
    run = ChatRunState(
        run_id="follow-up",
        username="owner",
        session_id=encode_bot_session_id(GROUP),
        turn_id="follow-up-turn",
        platform_history_id="",
        back_queue=asyncio.Queue(),
    )
    stream = service._subscribe_chat_run(run, include_snapshot=False)
    run.back_queue.put_nowait(
        {
            "type": "follow_up_captured",
            "data": {"target_run_id": "original", "_target_turn_id": "original-turn"},
        }
    )
    run.back_queue.put_nowait({"type": "end"})
    await service._consume_chat_run(run)
    frames = [json.loads(line.removeprefix("data: ")) async for line in stream]
    assert frames[-2]["data"] == {"target_run_id": "original"}
    assert frames[-2]["turn_id"] == "original-turn"


@pytest.mark.asyncio
async def test_existing_session_history_comes_from_its_conversation(database):
    service = make_service(database)
    history = [
        {"role": "system", "content": "persona"},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "张三: 明天几点开会？"},
                {
                    "type": "text",
                    "text": "<system_reminder>群聊：城配</system_reminder>",
                },
            ],
        },
        {"role": "assistant", "content": None, "tool_calls": [{"id": "t"}]},
        {"role": "assistant", "content": "十点。"},
    ]
    conversation = await database.conversation_store.create(
        umo=GROUP, platform_id="研发群", content=history
    )
    service.conv_mgr = SimpleNamespace(
        get_curr_conversation_id=AsyncMock(return_value=conversation.conversation_id)
    )
    data = await service.get_session("owner", encode_bot_session_id(GROUP))
    assert [
        (row["content"]["type"], row["content"]["message"][0]["text"])
        for row in data["history"]
    ] == [("user", "张三: 明天几点开会？"), ("bot", "十点。")]
    assert data["session"]["is_group"] == 1 and not data["history"][0]["can_edit"]


@pytest.mark.asyncio
async def test_existing_session_reply_is_relayed_and_failure_is_shown(database):
    platform = SimpleNamespace(
        meta=lambda: SimpleNamespace(id="研发群"), send_by_session=AsyncMock()
    )
    service = make_service(database, platform)
    frames = []
    service._publish_chat_run = lambda run, payload: frames.append(payload)

    async def run_reply():
        run = ChatRunState(
            run_id="run",
            username="owner",
            session_id=encode_bot_session_id(GROUP),
            turn_id="turn",
            platform_history_id="",
            back_queue=asyncio.Queue(),
            relay_umo=GROUP,
        )
        for event in (
            {"type": "plain", "data": "thinking", "chain_type": "reasoning"},
            {"type": "plain", "data": "十点开会。"},
            {"type": "end"},
        ):
            run.back_queue.put_nowait(event)
        await asyncio.wait_for(service._consume_chat_run(run), timeout=5)
        return run

    run = await run_reply()
    session, chain = platform.send_by_session.await_args.args
    assert str(session) == GROUP
    assert chain.get_plain_text() == "十点开会。"
    assert run.status == "completed"
    assert await service.platform_history_mgr.get("", run.session_id) == []

    platform.send_by_session.side_effect = RuntimeError("offline")
    run = await run_reply()
    assert run.status == "failed"
    (error,) = [frame["data"] for frame in frames if frame["type"] == "error"]
    assert error["code"] == "bot_relay_failed"
    # The message names the bot's platform, or 外部平台 when it has no known name.
    assert "回复未能发到飞书" in error["message"]
    service.core_lifecycle.astrbot_config["platform"][1]["type"] = "matrix"
    frames.clear()
    await run_reply()
    (error,) = [frame["data"] for frame in frames if frame["type"] == "error"]
    assert "回复未能发到外部平台" in error["message"]


def test_bot_sessions_are_named_by_person_or_group_not_feishu_ids():
    from astrbot.dashboard.services.chat_service import bot_session_name

    bot = {
        "group_targets": [{"id": "oc_group", "name": "城配研发小组"}],
        "private_targets": [{"id": "ou_peer", "name": "胡泽林"}],
    }
    private = "研发群:FriendMessage:tenant/ou_self/oc_p2p/"
    group = "研发群:GroupMessage:tenant/ou_self/oc_group/"
    # A recorded name that is only an open_id is replaced by the reply target name.
    assert (
        bot_session_name(
            {"umo": private, "auto_name": "ou_8aba44ff"},
            bot,
            [("ou_self", "自己"), ("ou_peer", "")],
        )
        == "胡泽林"
    )
    # Without a configured target, the other person's recorded name is used.
    assert (
        bot_session_name(
            {"umo": private, "auto_name": "ou_x"}, {}, [("ou_peer", "张三")]
        )
        == "张三"
    )
    # Groups use the group target name, never a member's name.
    assert (
        bot_session_name({"umo": group, "auto_name": ""}, bot, [("ou_peer", "张三")])
        == "城配研发小组"
    )
    assert (
        bot_session_name({"umo": group, "auto_name": ""}, {}, [("ou_peer", "张三")])
        == ""
    )
    # Aliases win; with nothing readable the WebUI shows a generic label.
    assert bot_session_name({"umo": private, "user_alias": "老板"}, bot, []) == "老板"
    assert bot_session_name({"umo": private, "auto_name": "ou_x"}, {}, []) == ""


def test_bot_session_names_skip_the_local_users_own_records():
    from astrbot.dashboard.services.chat_service import bot_session_name

    lark_private = "lark:FriendMessage:ou_8aba44ff"
    # Replies typed in ChatUI were recorded as haulbot / 用户聊天; Feishu fell back
    # to the truncated open_id. Neither is the other person's name.
    senders = [
        ("haulbot", "用户聊天"),
        ("owner", "用户聊天"),
        ("ou_8aba44ff", "ou_8aba4"),
    ]
    info = {"umo": lark_private, "auto_name": "用户聊天"}
    assert bot_session_name(info, {}, senders, local_ids={"owner"}) == ""
    assert bot_session_name(info, {}, senders, "胡泽林", {"owner"}) == "胡泽林"


@pytest.mark.asyncio
async def test_missing_feishu_names_are_looked_up_once_and_cached(
    database, preferences, monkeypatch
):
    from astrbot.core.platform.register import platform_cls_map

    service = make_service(database)
    service.core_lifecycle.astrbot_config["platform"].append(
        {"id": "lark", "type": "lark", "name": "飞书机器人"}
    )
    private = "lark:FriendMessage:ou_peer"
    group = "lark:GroupMessage:oc_group"
    failed = "lark:FriendMessage:ou_gone"
    names = {("user", "ou_peer"): "胡泽林", ("group", "oc_group"): "城配研发小组"}
    calls = []

    async def target_name(kind, target):
        calls.append((kind, target))
        if (kind, target) not in names:
            raise RuntimeError("not found")
        return names[(kind, target)]

    monkeypatch.setitem(
        platform_cls_map,
        "feishu_employee",
        SimpleNamespace(shared_account=SimpleNamespace(target_name=target_name)),
    )
    sessions = SimpleNamespace(
        list_active_umos=AsyncMock(
            return_value={
                "umo_infos": [
                    {"umo": private, "auto_name": "ou_peer"},
                    {"umo": group},
                    {"umo": failed},
                ]
            }
        )
    )

    def lark_sessions(bots):
        return next(item for item in bots if item["bot_id"] == "lark")["sessions"]

    def names_of(bots):
        return [session["name"] for session in lark_sessions(bots)]

    # The list returns at once; unknown names are empty and marked pending
    # so the client lists again shortly.
    first = await service.list_bot_sessions("owner", sessions)
    assert names_of(first) == ["", "", ""]
    assert [session["name_pending"] for session in lark_sessions(first)] == [True] * 3
    await asyncio.gather(*service._name_lookup_tasks)
    second = await service.list_bot_sessions("owner", sessions)
    assert names_of(second) == ["胡泽林", "城配研发小组", ""]
    assert not any(session["name_pending"] for session in lark_sessions(second))
    await asyncio.gather(*service._name_lookup_tasks)
    # Each session was queried once, including the failed one.
    assert sorted(calls) == [
        ("group", "oc_group"),
        ("user", "ou_gone"),
        ("user", "ou_peer"),
    ]
    assert preferences.values[(failed, "feishu_display_name")] == {"name": ""}


@pytest.mark.asyncio
async def test_unauthorized_lookups_are_retried_later(
    database, preferences, monkeypatch
):
    from astrbot.core.platform.register import platform_cls_map

    service = make_service(database)
    service.core_lifecycle.astrbot_config["platform"].append(
        {"id": "lark", "type": "lark"}
    )

    async def target_name(kind, target):
        raise type("AuthRequired", (Exception,), {"code": "AUTH_REQUIRED"})()

    monkeypatch.setitem(
        platform_cls_map,
        "feishu_employee",
        SimpleNamespace(shared_account=SimpleNamespace(target_name=target_name)),
    )
    sessions = SimpleNamespace(
        list_active_umos=AsyncMock(
            return_value={"umo_infos": [{"umo": "lark:FriendMessage:ou_peer"}]}
        )
    )
    await service.list_bot_sessions("owner", sessions)
    await asyncio.gather(*service._name_lookup_tasks)
    assert preferences.values == {} and service._name_lookups == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["approve", "reject", "stop"])
async def test_bot_relay_waits_for_the_owner_before_sending(database, action):
    from astrbot.core.attention import ActionScope, Attention
    from tests.fixtures.helpers import pending_approval

    platform = SimpleNamespace(
        meta=lambda: SimpleNamespace(id="研发群"), send_by_session=AsyncMock()
    )
    service = make_service(database, platform)
    attention = Attention(database, {})
    service.core_lifecycle.star_context = SimpleNamespace(attention=attention)
    session_id = encode_bot_session_id(GROUP)
    scope = ActionScope("owner", GROUP, session_id, stop=asyncio.Event())
    await attention.set_mode(scope, "ask", 0)
    run = ChatRunState(
        run_id="run",
        username="owner",
        session_id=session_id,
        turn_id="turn",
        platform_history_id="",
        back_queue=asyncio.Queue(),
        relay_umo=GROUP,
        relay_scope=scope,
    )
    for frame in (
        {"type": "plain", "data": "internal", "chain_type": "reasoning"},
        {"type": "plain", "data": "十点开会。"},
        {"type": "end"},
    ):
        run.back_queue.put_nowait(frame)
    task = asyncio.create_task(service._consume_chat_run(run))
    item = await pending_approval(attention)
    platform.send_by_session.assert_not_awaited()
    assert attention.pending[item.id].preview == "十点开会。"
    assert attention.pending[item.id].target == GROUP
    if action == "stop":
        scope.stop.set()
    else:
        await attention.decide("owner", item.id, item.version, action == "approve")
    await asyncio.wait_for(task, 3)
    if action == "approve":
        platform.send_by_session.assert_awaited_once()
        assert (
            platform.send_by_session.await_args.args[1].get_plain_text() == "十点开会。"
        )
        assert run.status == "completed"
    else:
        platform.send_by_session.assert_not_awaited()
        assert run.status == "failed"


@pytest.mark.asyncio
async def test_employee_reviews_are_private_and_never_enter_model_messages(database):
    from astrbot.builtin_stars.haulbot_feishu_employee.adapter import (
        FeishuEmployeeAdapter,
    )
    from astrbot.core.attention import fingerprint
    from astrbot.core.conversation_mgr import ConversationManager

    service = make_service(database)
    manager = ConversationManager(database)
    context = SimpleNamespace(conversations=manager)
    cid = (
        await database.conversation_store.create(umo=GROUP, platform_id="研发群")
    ).conversation_id
    service.conv_mgr = SimpleNamespace(
        get_curr_conversation_id=AsyncMock(return_value=cid)
    )
    item = SimpleNamespace(
        owner="owner", delivery={"cid": cid, "source": "question"}, umo=GROUP
    )
    await manager.append_message(
        "Hello?", cid=cid, message_id="employee:" + fingerprint(GROUP, "question")
    )
    await FeishuEmployeeAdapter.record_review(
        context, item, "pending", note="No matching rule"
    )
    await manager.append_message("A later message", cid=cid)
    await FeishuEmployeeAdapter.record_review(
        context,
        item,
        "instruction",
        message=[
            {"type": "plain", "text": "Greet them and remember my preference"},
            {"type": "file", "filename": "brief.pdf", "attachment_id": "attachment"},
        ],
    )
    await FeishuEmployeeAdapter.record_reply(
        context, cid, GROUP, "Hello!", {"message_id": "receipt"}
    )
    await FeishuEmployeeAdapter.record_review(
        context,
        item,
        "done",
        reply_id="receipt",
        rule={"condition": "greetings", "action": "auto"},
        started=100,
    )
    login = SimpleNamespace(owner="owner", current=lambda: True)
    session = encode_bot_session_id(GROUP)
    data = await service.get_session("owner", session, feishu_turn=login)
    rows = [r["content"] for r in data["history"]]
    assert rows.pop(2)["message"][0]["text"] == "A later message"
    assert [r["type"] for r in rows] == ["user", "bot", "user", "bot"]
    assert rows[1]["review"]["status"] == "pending"
    assert rows[2]["message"][0]["text"] == "Greet them and remember my preference"
    assert rows[2]["message"][1]["filename"] == "brief.pdf" and rows[2]["local_only"]
    assert rows[3]["review"]["rule"]["action"] == "auto"
    assert rows[3]["message"] == [{"type": "plain", "text": "Hello!"}]
    assert rows[3]["agent_stats"]["start_time"] == 100
    assert "receipt" not in str(rows)
    assert "owner" not in str(rows)
    page = await service.get_session("owner", session, page_size=2, feishu_turn=login)
    assert page["total"] == 5 and page["has_more"]
    assert [r["content"] for r in page["history"]] == rows[2:]
    for other in (
        None,
        SimpleNamespace(owner="other", current=lambda: True),
        SimpleNamespace(owner="owner", current=lambda: False),
    ):
        data = await service.get_session("owner", session, feishu_turn=other)
        assert data["total"] == 3
        assert "preference" not in str(data) and "greetings" not in str(data)
        assert "brief.pdf" not in str(data)
    snapshot = await database.conversation_store.read(cid)
    assert len(snapshot.entries) == 3 and "preference" not in str(snapshot.messages)
