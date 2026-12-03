"""Initialization work drains before its live dependencies are terminated."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot.core.core_lifecycle import AstrBotCoreLifecycle


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["stop", "restart"])
async def test_core_drains_initialization_before_closing_dependencies(
    monkeypatch, operation
):
    entered, release = asyncio.Event(), asyncio.Event()
    closed = []

    async def drain():
        entered.set()
        await release.wait()
        closed.append("initialization")

    async def terminate_provider():
        assert closed == ["initialization"]
        closed.append("provider")

    lifecycle = SimpleNamespace(
        virtual_person_service=SimpleNamespace(close=drain),
        temp_dir_cleaner=None,
        curr_tasks=[],
        cron_manager=None,
        subagents=None,
        official_kb=None,
        memory_manager=None,
        plugin_manager=SimpleNamespace(
            context=SimpleNamespace(get_all_stars=lambda: [])
        ),
        provider_manager=SimpleNamespace(
            terminate=AsyncMock(side_effect=terminate_provider)
        ),
        platform_manager=SimpleNamespace(terminate=AsyncMock()),
        kb_manager=SimpleNamespace(terminate=AsyncMock()),
        db=SimpleNamespace(
            chat_usage_writer=SimpleNamespace(close=AsyncMock()),
            engine=SimpleNamespace(dispose=AsyncMock()),
        ),
        dashboard_shutdown_event=asyncio.Event(),
    )
    monkeypatch.setattr(
        "astrbot.core.utils.trace_store.close_trace_store", lambda: None
    )
    monkeypatch.setattr(
        "astrbot.core.core_lifecycle.threading",
        SimpleNamespace(Thread=lambda **kwargs: SimpleNamespace(start=Mock())),
    )
    pending = asyncio.create_task(getattr(AstrBotCoreLifecycle, operation)(lifecycle))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        lifecycle.provider_manager.terminate.assert_not_awaited()
        lifecycle.platform_manager.terminate.assert_not_awaited()
        release.set()
        await asyncio.wait_for(pending, timeout=2)
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
    assert closed == ["initialization", "provider"]
    assert lifecycle.dashboard_shutdown_event.is_set()
