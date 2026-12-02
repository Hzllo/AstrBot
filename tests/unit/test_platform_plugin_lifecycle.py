"""Plugin-owned adapters pause without deleting their persisted configuration."""

import asyncio
from types import SimpleNamespace

import pytest

from astrbot.core.event_bus import EventBus
from astrbot.core.message.components import Plain
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.manager import PlatformManager
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform import Platform
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.register import platform_cls_map


@pytest.mark.asyncio
async def test_platform_readiness_tracks_startup_and_shutdown():
    manager = PlatformManager(
        {"platform": [], "platform_settings": {}}, asyncio.Queue()
    )
    assert manager.initialized is False
    assert manager.stopping is False
    try:
        await manager.initialize()
        assert manager.initialized is True
        assert manager.stopping is False
    finally:
        await manager.terminate()
    assert manager.initialized is False
    assert manager.stopping is True


class EmployeeTransport(Platform):
    def __init__(self, config, _settings, queue):
        super().__init__(config, queue)
        self.started = asyncio.Event()
        self.stopped = asyncio.Event()

    async def run(self):
        self.started.set()
        await asyncio.Event().wait()

    async def terminate(self):
        self.stopped.set()

    def meta(self):
        return PlatformMetadata(
            self.config.get("type", "test_employee"), "Employee", self.config["id"]
        )


@pytest.mark.parametrize("platform_type", ["feishu_employee", "webchat"])
def test_platform_stats_only_expose_employee_bot_name(platform_type):
    config = {
        "id": "immutable-owner",
        "type": platform_type,
        "name": "Group A",
        "enable": True,
    }
    platform = EmployeeTransport(config, {}, asyncio.Queue())
    original = platform.get_stats()
    assert original["id"] == "immutable-owner"
    assert original["type"] == platform_type
    assert original["meta"]["name"] == platform_type
    config["name"] = "Group B"
    renamed = platform.get_stats()
    if platform_type == "feishu_employee":
        assert original["name"] == "Group A"
        assert renamed["name"] == "Group B"
    else:
        assert "name" not in original
        assert "name" not in renamed
        assert set(original) == {
            "id",
            "type",
            "display_name",
            "status",
            "started_at",
            "error_count",
            "last_error",
            "unified_webhook",
            "meta",
        }
    assert renamed["id"] == original["id"]
    assert renamed["type"] == original["type"]
    assert renamed["meta"] == original["meta"]


@pytest.mark.asyncio
async def test_suspending_and_resuming_keeps_config_and_cancels_waiting_work(
    monkeypatch,
):
    config = {"type": "test_employee", "id": "employee", "enable": True}
    queue = asyncio.Queue()
    manager = PlatformManager({"platform": [config], "platform_settings": {}}, queue)
    bus = EventBus(queue, {}, SimpleNamespace())
    manager.event_bus = bus
    monkeypatch.setitem(platform_cls_map, "test_employee", EmployeeTransport)
    await manager.load_platform(config)
    instance = manager.get_insts()[0]
    await asyncio.wait_for(instance.started.wait(), 1)

    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.self_id = "owner"
    message.sender = MessageMember(user_id="colleague")
    message.message = [Plain("hello")]
    event = AstrMessageEvent("hello", message, instance.meta(), "chat")
    receipt = event.request_processing_receipt()
    await queue.put(event)
    try:
        await manager.suspend_platform("employee")
        assert instance.stopped.is_set()
        assert receipt.cancelled()
        assert manager.get_insts() == []
        assert manager.platforms_config == [config]
        assert config["enable"] is True

        await manager.resume_platform(config)
        resumed = manager.get_insts()[0]
        await asyncio.wait_for(resumed.started.wait(), 1)
        assert resumed is not instance
        assert "employee" not in bus.stopped_platforms
        assert manager.platforms_config == [config]
    finally:
        await manager.terminate()
