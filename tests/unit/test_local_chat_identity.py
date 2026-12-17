"""The local ChatUI user is "haulbot" internally and "用户聊天" to people."""

from types import SimpleNamespace

import pytest

from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.umo_alias import (
    LOCAL_CHAT_NAME,
    get_event_auto_name,
    is_local_chat_umo,
    serialize_umo_alias,
)
from astrbot.core.utils.auth_password import (
    DEFAULT_DASHBOARD_PASSWORD,
    hash_dashboard_password,
)
from astrbot.dashboard.services import auth_service
from astrbot.dashboard.services.auth_service import AuthService


def test_new_installs_use_the_haulbot_account():
    assert DEFAULT_CONFIG["dashboard"]["username"] == "haulbot"
    assert DEFAULT_CONFIG["admins_id"] == ["haulbot"]


def event(umo, platform="webchat", sender="haulbot", group_id=""):
    return SimpleNamespace(
        unified_msg_origin=umo,
        get_platform_name=lambda: platform,
        get_group_id=lambda: group_id,
        get_sender_name=lambda: sender,
        get_sender_id=lambda: sender,
        message_obj=SimpleNamespace(group=SimpleNamespace(group_name="城配研发小组")),
    )


def test_local_chats_are_named_user_chat_and_bot_sessions_keep_their_names():
    local = "webchat:FriendMessage:webchat!astrbot!cid"
    main = "研发群:FriendMessage:研发群!haulbot!sid"
    group = "研发群:GroupMessage:tenant/ou_self/oc_group/"
    assert is_local_chat_umo(local) and is_local_chat_umo(main)
    assert not is_local_chat_umo(group) and not is_local_chat_umo("bad")
    assert get_event_auto_name(event(local)) == LOCAL_CHAT_NAME
    assert get_event_auto_name(event(main)) == LOCAL_CHAT_NAME
    # Typing in a bot's existing session must not rename the group after the user.
    assert get_event_auto_name(event(group)) == ""
    assert (
        get_event_auto_name(event(group, "feishu_employee", "张三", "oc_group"))
        == "城配研发小组"
    )
    old = SimpleNamespace(auto_name="astrbot", user_alias="", creator_sender_id="")
    assert serialize_umo_alias(old, local)["display_name"] == LOCAL_CHAT_NAME
    assert serialize_umo_alias(old, group)["auto_name"] == "astrbot"


@pytest.mark.asyncio
@pytest.mark.parametrize("username", ["haulbot", "astrbot", "owner"])
async def test_default_password_requires_setup_for_any_username(username, monkeypatch):
    async def upgraded(*_args):
        return True

    async def not_required(*_args):
        return False

    monkeypatch.setattr(auth_service, "is_password_storage_upgraded", upgraded)
    monkeypatch.setattr(auth_service, "is_password_change_required", not_required)
    monkeypatch.setattr(auth_service, "is_local_login_enabled", lambda _config: True)
    service = object.__new__(AuthService)
    service.demo_mode = False
    service.db = None
    service.config = {
        "dashboard": {
            "username": username,
            "pbkdf2_password": hash_dashboard_password(DEFAULT_DASHBOARD_PASSWORD),
        }
    }
    assert await service.is_setup_required() is True
    service.config["dashboard"]["pbkdf2_password"] = hash_dashboard_password(
        "Another-Secret-1"
    )
    assert await service.is_setup_required() is False
