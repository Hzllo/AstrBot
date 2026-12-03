"""The managed memory client permits bounded RPCs and drains them before cleanup."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import pytest_asyncio
from mcp.types import CallToolResult, TextContent

from astrbot.core.memory.manager import MemoryManager


class SavedConfig(dict):
    async def save_config_async(self):
        return None


class BlockingClient:
    def __init__(self):
        self.entered = asyncio.Queue()
        self.release = asyncio.Event()
        self.active = 0
        self.peak = 0
        self.calls = []
        self.cleaned = False
        self.failure = None

    async def call_tool_with_reconnect(self, name, arguments, timeout):
        assert not self.cleaned
        self.active += 1
        self.peak = max(self.peak, self.active)
        self.calls.append((name, arguments, timeout))
        self.entered.put_nowait(name)
        try:
            await self.release.wait()
            if self.failure:
                raise self.failure
            return CallToolResult(
                content=[TextContent(type="text", text=json.dumps({"ok": True}))]
            )
        finally:
            self.active -= 1

    async def cleanup(self):
        assert self.active == 0, "The MCP connection closed with RPCs still in flight"
        self.cleaned = True


@pytest_asyncio.fixture
async def host(tmp_path):
    config = SavedConfig(long_term_memory={"enabled": True, "profile_id": "default"})
    memory = MemoryManager(
        MagicMock(),
        SimpleNamespace(default_conf=config, confs={"default": config}),
        SimpleNamespace(inst_map={}, provider_insts=[]),
        MagicMock(),
    )
    memory.root = tmp_path
    memory._state = "ready"
    client = BlockingClient()
    memory._client = client
    tasks = []

    def spawn(coro):
        task = asyncio.create_task(coro)
        tasks.append(task)
        return task

    yield SimpleNamespace(memory=memory, client=client, spawn=spawn)
    client.release.set()
    for task in tasks:
        if not task.done():
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await memory.close()


async def entered(client, count):
    async with asyncio.timeout(1):
        for _ in range(count):
            await client.entered.get()


@pytest.mark.asyncio
async def test_two_owned_memory_rpcs_reach_the_client_at_the_same_time(host):
    calls = [
        host.spawn(host.memory.call("ingest_turn", {"batch": index}))
        for index in range(2)
    ]
    await entered(host.client, 2)
    assert host.client.active == 2
    host.client.release.set()
    assert await asyncio.gather(*calls) == [{"ok": True}, {"ok": True}]


@pytest.mark.asyncio
async def test_management_and_raw_tools_share_a_four_call_capacity(host):
    calls = [
        host.spawn(
            host.memory.call("files.list", {})
            if index % 2
            else host.memory.raw_tool("search", {"query": "synthetic"})
        )
        for index in range(7)
    ]
    await entered(host.client, 4)
    await asyncio.sleep(0)
    assert host.client.active == 4 and len(host.client.calls) == 4
    host.client.release.set()
    await asyncio.gather(*calls)
    assert host.client.peak == 4 and len(host.client.calls) == 7


@pytest.mark.asyncio
async def test_stop_rejects_new_calls_and_waits_for_all_inflight_rpcs(host):
    calls = [host.spawn(host.memory.call("ingest_turn", {})) for _ in range(4)]
    await entered(host.client, 4)
    stopping = host.spawn(host.memory._stop())
    await asyncio.sleep(0)
    assert not stopping.done() and not host.client.cleaned
    for operation in ("files.list", "tasks.list"):
        with pytest.raises(ValueError):
            await host.memory.call(operation, {})
    with pytest.raises(ValueError):
        await host.memory.raw_tool(
            "read", {"uri": "viking://user/owner/memories/test.md"}
        )
    host.client.release.set()
    await asyncio.gather(*calls, stopping)
    assert host.client.cleaned and host.memory._client is None


@pytest.mark.asyncio
async def test_cancelling_a_queued_call_does_not_lose_rpc_capacity(host):
    calls = [host.spawn(host.memory.call("files.list", {})) for _ in range(4)]
    await entered(host.client, 4)
    queued = host.spawn(host.memory.call("files.list", {}))
    await asyncio.sleep(0)
    queued.cancel()
    with pytest.raises(asyncio.CancelledError):
        await queued
    host.client.release.set()
    await asyncio.gather(*calls)
    host.client.release.clear()
    next_calls = [host.spawn(host.memory.call("files.list", {})) for _ in range(4)]
    await entered(host.client, 4)
    assert host.client.active == 4 and host.client.peak == 4
    host.client.release.set()
    await asyncio.gather(*next_calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["disable", "close", "configure"])
async def test_queued_calls_recheck_configuration_and_closed_state(host, action):
    calls = [host.spawn(host.memory.call("files.list", {})) for _ in range(4)]
    await entered(host.client, 4)
    queued = host.spawn(host.memory.raw_tool("search", {}))
    await asyncio.sleep(0)
    if action == "close":
        changing = host.spawn(host.memory.close())
    else:
        changing = host.spawn(host.memory.configure(action == "configure", "default"))
    await asyncio.sleep(0)
    host.client.release.set()
    await asyncio.gather(*calls, changing)
    with pytest.raises(ValueError):
        await queued
    assert len(host.client.calls) == 4


@pytest.mark.asyncio
async def test_cancelling_a_stop_while_draining_can_be_retried_without_permit_leaks(
    host,
):
    calls = [host.spawn(host.memory.call("files.list", {})) for _ in range(2)]
    await entered(host.client, 2)
    stopping = host.spawn(host.memory._stop())
    await asyncio.sleep(0)
    stopping.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stopping
    assert not host.client.cleaned
    with pytest.raises(ValueError):
        await host.memory.call("tasks.list", {})
    retry = host.spawn(host.memory._stop())
    host.client.release.set()
    await asyncio.gather(*calls, retry)
    assert host.client.cleaned and host.memory._client is None


@pytest.mark.asyncio
async def test_a_queued_call_cannot_switch_to_a_replacement_client(host):
    calls = [host.spawn(host.memory.call("files.list", {})) for _ in range(4)]
    await entered(host.client, 4)
    queued = host.spawn(host.memory.raw_tool("search", {}))
    await asyncio.sleep(0)
    replacement = BlockingClient()
    host.memory._client = replacement
    host.client.release.set()
    try:
        await asyncio.gather(*calls)
        with pytest.raises(ValueError):
            await queued
        assert len(host.client.calls) == 4 and replacement.calls == []
    finally:
        host.memory._client = host.client


@pytest.mark.asyncio
async def test_cancelling_client_cleanup_retains_resources_for_a_stop_retry(host):
    cleaning, release = asyncio.Event(), asyncio.Event()

    async def cleanup():
        cleaning.set()
        await release.wait()
        assert host.client.active == 0
        host.client.cleaned = True

    host.client.cleanup = cleanup
    stopping = host.spawn(host.memory._stop())
    await asyncio.wait_for(cleaning.wait(), 1)
    stopping.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stopping
    assert host.memory._client is host.client
    with pytest.raises(ValueError):
        await host.memory.raw_tool("search", {})
    release.set()
    await host.memory._stop()
    assert host.client.cleaned and host.memory._client is None


@pytest.mark.asyncio
async def test_reconnect_failure_releases_capacity_and_stop_still_drains(host):
    host.client.failure = ConnectionError("Synthetic reconnect failure")
    calls = [host.spawn(host.memory.call("ingest_turn", {})) for _ in range(2)]
    await entered(host.client, 2)
    stopping = host.spawn(host.memory._stop())
    host.client.release.set()
    results = await asyncio.gather(*calls, return_exceptions=True)
    assert all(isinstance(result, ConnectionError) for result in results)
    await stopping
    assert host.client.cleaned and host.memory._client is None
