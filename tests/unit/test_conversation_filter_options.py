"""Conversation filter options show every bot by its configured name."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from astrbot.dashboard.services.conversation_service import ConversationService


@pytest.mark.asyncio
async def test_filter_options_name_every_bot_type():
    service = object.__new__(ConversationService)
    service.db_helper = SimpleNamespace(
        get_conversation_platform_ids=AsyncMock(
            return_value=["lark-1", "ding-1", "emp-1", "tg-1", "webchat"]
        )
    )
    service.core_lifecycle = SimpleNamespace(
        astrbot_config={
            "platform": [
                {"id": "lark-1", "type": "lark", "name": "研发群飞书"},
                {"id": "ding-1", "type": "dingtalk", "name": " 钉钉客服 "},
                {"id": "emp-1", "type": "feishu_employee", "name": "QA测试员工"},
                {"id": "tg-1", "type": "telegram"},
                {"id": "unused", "type": "lark", "name": "no history"},
            ]
        }
    )
    bots = (await service.get_filter_options())["bots"]
    assert [(bot["id"], bot.get("name")) for bot in bots] == [
        ("lark-1", "研发群飞书"),
        ("ding-1", "钉钉客服"),
        ("emp-1", "QA测试员工"),
        ("tg-1", "tg-1"),
        ("webchat", None),
    ]
    # Pickers can name every configured bot, also ones without conversations.
    assert (await service.get_filter_options())["bot_names"] == {
        "lark-1": "研发群飞书",
        "ding-1": "钉钉客服",
        "emp-1": "QA测试员工",
        "tg-1": "tg-1",
        "unused": "no history",
    }
