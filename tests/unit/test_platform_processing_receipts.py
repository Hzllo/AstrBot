"""Public processing receipts for adapters with a durable transport inbox."""

import asyncio
from contextlib import suppress
from types import SimpleNamespace

import pytest

from astrbot.core.event_bus import EventBus
from astrbot.core.message.components import Plain
from astrbot.core.pipeline.scheduler import PipelineScheduler
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata


def make_event(platform_id="employee", platform_type="feishu_employee"):
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.self_id = "employee-open-id"
    message.sender = MessageMember(user_id="colleague")
    message.message = [Plain("hello")]
    return AstrMessageEvent(
        "hello",
        message,
        PlatformMetadata(platform_type, "Employee", platform_id),
        "chat",
    )


def make_bus(process):
    config = {"platform_settings": {}}
    router = SimpleNamespace(
        get_conf_info=lambda _umo: {"id": "profile"},
        _create_message_config=lambda _umo: (config, frozenset()),
    )
    context = SimpleNamespace(
        astrbot_config=config,
        plugin_manager=SimpleNamespace(
            context=SimpleNamespace(astrbot_config_mgr=router)
        ),
    )
    scheduler = PipelineScheduler(context)
    scheduler.stages = [SimpleNamespace(process=process)]
    return EventBus(asyncio.Queue(), {"profile": scheduler}, router)


@pytest.mark.asyncio
async def test_receipt_waits_for_processing_to_finish():
    entered, release = asyncio.Event(), asyncio.Event()

    async def process(_event):
        entered.set()
        await release.wait()

    bus = make_bus(process)
    event = make_event()
    receipt = event.request_processing_receipt()
    await bus.event_queue.put(event)
    dispatch = asyncio.create_task(bus.dispatch())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assert not receipt.done()
        release.set()
        assert await asyncio.wait_for(receipt, 1) is None
    finally:
        release.set()
        await bus.close()
        dispatch.cancel()
        with suppress(asyncio.CancelledError):
            await dispatch


@pytest.mark.asyncio
async def test_receipt_reports_pipeline_failure():
    async def process(_event):
        raise ValueError("message processing failed")

    bus = make_bus(process)
    event = make_event()
    receipt = event.request_processing_receipt()
    await bus.event_queue.put(event)
    dispatch = asyncio.create_task(bus.dispatch())
    try:
        with pytest.raises(ValueError, match="message processing failed"):
            await asyncio.wait_for(receipt, 0.5)
    finally:
        await bus.close()
        dispatch.cancel()
        with suppress(asyncio.CancelledError):
            await dispatch


@pytest.mark.asyncio
async def test_stopping_platform_cancels_active_receipt():
    entered = asyncio.Event()

    async def process(_event):
        entered.set()
        await asyncio.Event().wait()

    bus = make_bus(process)
    event = make_event()
    receipt = event.request_processing_receipt()
    await bus.event_queue.put(event)
    dispatch = asyncio.create_task(bus.dispatch())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        await bus.stop_platform("employee")
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(receipt, 0.5)
        assert receipt.cancelled()
    finally:
        await bus.close()
        dispatch.cancel()
        with suppress(asyncio.CancelledError):
            await dispatch


@pytest.mark.asyncio
async def test_stopping_platform_cancels_queued_receipt_and_cleans_files(tmp_path):
    async def process(_event):
        raise AssertionError("A stopped platform must not execute queued messages")

    bus = make_bus(process)
    event = make_event()
    attachment = tmp_path / "attachment.txt"
    attachment.write_text("downloaded attachment")
    event.track_temporary_local_file(str(attachment))
    receipt = event.request_processing_receipt()
    await bus.event_queue.put(event)
    await bus.stop_platform("employee")

    assert receipt.cancelled()
    assert not attachment.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("discard", ["stopped", "missing_scheduler"])
async def test_undispatched_receipt_finishes(discard, tmp_path):
    async def process(_event):
        raise AssertionError("Discarded messages must not execute")

    bus = make_bus(process)
    if discard == "stopped":
        bus.stopped_platforms.add("employee")
    else:
        bus.pipeline_scheduler_mapping.clear()
    event = make_event()
    attachment = tmp_path / "attachment.txt"
    attachment.write_text("downloaded attachment")
    event.track_temporary_local_file(str(attachment))
    receipt = event.request_processing_receipt()
    await bus.event_queue.put(event)
    dispatch = asyncio.create_task(bus.dispatch())
    try:
        expected_error = (
            asyncio.CancelledError if discard == "stopped" else RuntimeError
        )
        with pytest.raises(expected_error):
            await asyncio.wait_for(receipt, 0.5)
        assert not attachment.exists()
    finally:
        await bus.close()
        dispatch.cancel()
        with suppress(asyncio.CancelledError):
            await dispatch


@pytest.mark.asyncio
async def test_bus_close_cancels_waiting_receipt():
    async def process(_event):
        raise AssertionError("Closed bus must not dispatch waiting messages")

    bus = make_bus(process)
    event = make_event()
    receipt = event.request_processing_receipt()
    await bus.event_queue.put(event)
    await bus.close()

    assert receipt.cancelled()


@pytest.mark.asyncio
@pytest.mark.parametrize("discard", ["stopped", "missing_scheduler", "stop_platform"])
async def test_discarding_without_receipt_keeps_original_attachment(discard, tmp_path):
    async def process(_event):
        raise AssertionError("Discarded messages must not execute")

    bus = make_bus(process)
    event = make_event("webchat-main", "webchat")
    attachment = tmp_path / "attachment.txt"
    attachment.write_text("original attachment")
    event.track_temporary_local_file(str(attachment))
    await bus.event_queue.put(event)
    dispatch = None
    try:
        if discard == "stop_platform":
            await bus.stop_platform("webchat-main")
        else:
            if discard == "stopped":
                bus.stopped_platforms.add("webchat-main")
            else:
                bus.pipeline_scheduler_mapping.clear()
            dispatch = asyncio.create_task(bus.dispatch())
            await asyncio.sleep(0)
        assert attachment.read_text() == "original attachment"
    finally:
        await bus.close()
        if dispatch is not None:
            dispatch.cancel()
            with suppress(asyncio.CancelledError):
                await dispatch


@pytest.mark.asyncio
async def test_bus_close_retains_nonreceipt_queue_order_and_cleans_only_receipt(
    tmp_path,
):
    async def process(_event):
        raise AssertionError("Closed bus must not dispatch waiting messages")

    bus = make_bus(process)
    first = make_event("webchat-first", "webchat")
    receipt_event = make_event()
    last = make_event("webchat-last", "webchat")
    attachments = []
    for index, event in enumerate([first, receipt_event, last]):
        attachment = tmp_path / f"attachment-{index}.txt"
        attachment.write_text("downloaded attachment")
        event.track_temporary_local_file(str(attachment))
        attachments.append(attachment)
        await bus.event_queue.put(event)
    receipt = receipt_event.request_processing_receipt()

    await bus.close()

    assert receipt.cancelled()
    assert bus.event_queue.qsize() == 2
    assert bus.event_queue.get_nowait() is first
    assert bus.event_queue.get_nowait() is last
    assert attachments[0].exists()
    assert not attachments[1].exists()
    assert attachments[2].exists()


@pytest.mark.asyncio
async def test_silently_filtered_message_is_completed():
    async def process(event):
        event.stop_event()

    bus = make_bus(process)
    event = make_event()
    receipt = event.request_processing_receipt()
    await bus.event_queue.put(event)
    dispatch = asyncio.create_task(bus.dispatch())
    try:
        assert await asyncio.wait_for(receipt, 1) is None
        assert event.is_stopped()
    finally:
        await bus.close()
        dispatch.cancel()
        with suppress(asyncio.CancelledError):
            await dispatch


@pytest.mark.asyncio
async def test_adapter_cancelling_receipt_stops_its_active_pipeline():
    entered, stopped = asyncio.Event(), asyncio.Event()

    async def process(_event):
        try:
            entered.set()
            await asyncio.Event().wait()
        finally:
            stopped.set()

    bus = make_bus(process)
    event = make_event()
    receipt = event.request_processing_receipt()
    await bus.event_queue.put(event)
    dispatch = asyncio.create_task(bus.dispatch())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        receipt.cancel()
        await asyncio.wait_for(stopped.wait(), 0.5)
    finally:
        await bus.close()
        dispatch.cancel()
        with suppress(asyncio.CancelledError):
            await dispatch


@pytest.mark.asyncio
async def test_cancelled_receipt_never_enters_the_pipeline():
    seen = []

    async def process(event):
        seen.append(event)

    bus = make_bus(process)
    cancelled = make_event()
    receipt = cancelled.request_processing_receipt()
    receipt.cancel()
    accepted = make_event()
    accepted_receipt = accepted.request_processing_receipt()
    await bus.event_queue.put(cancelled)
    await bus.event_queue.put(accepted)
    dispatch = asyncio.create_task(bus.dispatch())
    try:
        await asyncio.wait_for(accepted_receipt, 1)
        assert seen == [accepted]
    finally:
        await bus.close()
        dispatch.cancel()
        with suppress(asyncio.CancelledError):
            await dispatch
