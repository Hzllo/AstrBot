"""Initialization owns persona persistence and its runtime cache together."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from astrbot.core.persona_mgr import PersonaManager
from astrbot.dashboard.services import virtual_person_service as module
from astrbot.dashboard.services.virtual_person_service import VirtualPersonService


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["create", "update"])
async def test_persona_cancellation_drains_database_ack_and_runtime_cache(
    database, tmp_path, monkeypatch, mutation
):
    monkeypatch.setattr(module, "get_astrbot_data_path", lambda: str(tmp_path))
    manager = PersonaManager(database, SimpleNamespace(default_conf={}))
    await manager.initialize()
    persona_id = "fixture-persona"
    previous = None
    if mutation == "update":
        previous = await manager.create_persona(persona_id, "Original prompt")
    service = VirtualPersonService(SimpleNamespace(persona_mgr=manager), database)
    service._save = AsyncMock()
    service._save_owner = AsyncMock()
    owner = {
        "persona_id": persona_id,
        "persona_hash": service._persona_hash(previous) if previous else None,
        "persona_pending": None,
    }
    record = {
        "status": "applying",
        "outputs": {"persona": module._output()},
        "_application": {"persona_prompt": "Updated fixture prompt"},
    }
    entered, release = asyncio.Event(), asyncio.Event()
    operation = "insert_persona" if mutation == "create" else "update_persona"
    original = getattr(database, operation)
    interrupted = False
    writing = None

    async def lose_ack(*args, **kwargs):
        nonlocal interrupted, writing
        writing = asyncio.current_task()
        result = await original(*args, **kwargs)
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            interrupted = True
            raise
        return result

    monkeypatch.setattr(database, operation, lose_ack)
    work = asyncio.create_task(service._write_persona(record, "fixture-owner", owner))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        for _ in range(2):
            work.cancel()
            await asyncio.sleep(0)
        assert not interrupted, (
            "Cancellation interrupted persona persistence/cache publication"
        )
        assert not work.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(work, 5)
        stored = await manager.get_persona(persona_id)
        assert stored.system_prompt == "Updated fixture prompt"
        assert (
            manager.get_persona_v3_by_id(persona_id)["prompt"] == stored.system_prompt
        )
        assert (
            sum(persona.persona_id == persona_id for persona in manager.personas) == 1
        )
        await service._write_persona(record, "fixture-owner", owner)
        assert record["outputs"]["persona"]["status"] == "completed"
        assert owner["persona_pending"] is None
        assert owner["persona_hash"] == service._persona_hash(stored)
    finally:
        release.set()
        await asyncio.gather(work, return_exceptions=True)
        if writing is not None:
            await asyncio.gather(writing, return_exceptions=True)
