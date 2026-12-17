import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from astrbot.core.provider import tms_managed
from astrbot.core.provider.provider import Provider
from astrbot.core.provider.tms_managed import (
    TmsProviderStore,
    build_provider_configs,
    parse_model_provider,
)
from astrbot.dashboard.services.provider_secrets import (
    mask_provider_config,
    restore_provider_secrets,
)

KEY = "test-provider-key-abcdef"


def _section(models, **extra) -> dict:
    return {
        "available": True,
        "configId": "cfg",
        "configName": "Gateway",
        "apiBase": "https://gateway.example.test/v1",
        "apiKey": KEY,
        "keySource": "SHARED",
        "models": models,
        "defaultModel": models[0]["name"] if models else "",
        "configVersion": "cfg.1.1",
        **extra,
    }


def test_parse_groups_models_by_protocol():
    record = parse_model_provider(
        "u1",
        _section(
            [
                {"name": "chat", "protocol": "openai_chat_completion"},
                {"name": "resp", "protocol": "openai_responses"},
            ]
        ),
    )
    sources, providers = build_provider_configs(record)

    assert [(s["id"], s["type"]) for s in sources] == [
        ("tms_managed_chat", "openai_chat_completion"),
        ("tms_managed_responses", "openai_responses"),
    ]
    assert all(s["builtin"] and s["managed_by"] == "tms" for s in sources)
    assert [(p["id"], p["provider_source_id"]) for p in providers] == [
        ("tms_managed/chat", "tms_managed_chat"),
        ("tms_managed/resp", "tms_managed_responses"),
    ]


def test_parse_single_protocol_builds_one_source():
    record = parse_model_provider(
        "u1", _section([{"name": "resp", "protocol": "openai_responses"}])
    )
    sources, providers = build_provider_configs(record)

    assert [s["id"] for s in sources] == ["tms_managed_responses"]
    assert len(providers) == 1


def test_parse_skips_unknown_protocol_and_rejects_broken_contract():
    record = parse_model_provider(
        "u1",
        _section(
            [
                {"name": "chat", "protocol": "openai_chat_completion"},
                {"name": "other", "protocol": "anthropic_messages"},
            ]
        ),
    )
    assert [m["name"] for m in record["models"]] == ["chat"]

    only_unknown = [{"name": "other", "protocol": "anthropic_messages"}]
    assert parse_model_provider("u1", _section(only_unknown)) is None
    chat = [{"name": "chat", "protocol": "openai_chat_completion"}]
    assert parse_model_provider("u1", _section(chat, apiKey="")) is None
    assert parse_model_provider("u1", {**_section(chat), "models": ["chat"]}) is None


class _FakeConfig(dict):
    saves = 0

    def save_config(self):
        self.saves += 1


def _FakeProvider():
    return MagicMock(spec=Provider)


def _profile(provider_id: str) -> _FakeConfig:
    return _FakeConfig(
        agent={"runtime": "astrbot", "config": {"model": {"provider_id": provider_id}}}
    )


def _fake_pm(provider_id: str = "", **profiles: str):
    default = _profile(provider_id)
    pm = SimpleNamespace(
        resource_lock=asyncio.Lock(),
        inst_map={},
        provider_insts=[],
        tms_sources=[],
        tms_providers=[],
        curr_provider_inst=None,
        default_chat_provider_id=provider_id,
        acm=SimpleNamespace(
            default_conf=default,
            confs={
                "default": default,
                **{name: _profile(value) for name, value in profiles.items()},
            },
        ),
    )

    async def load_provider(config):
        inst = _FakeProvider()
        pm.inst_map[config["id"]] = inst
        pm.provider_insts.append(inst)

    async def terminate_provider(provider_id):
        inst = pm.inst_map.pop(provider_id, None)
        if inst in pm.provider_insts:
            pm.provider_insts.remove(inst)
        if inst is pm.curr_provider_inst:
            pm.curr_provider_inst = None

    pm.load_provider = load_provider
    pm.terminate_provider = terminate_provider
    return pm


@pytest.fixture
def fake_sp(monkeypatch):
    store: dict = {}

    async def global_get(key, default=None):
        return store.get(key, default)

    async def global_put(key, value):
        store[key] = value

    async def global_remove(key):
        store.pop(key, None)

    monkeypatch.setattr(
        tms_managed,
        "sp",
        SimpleNamespace(
            global_get=global_get, global_put=global_put, global_remove=global_remove
        ),
    )
    return store


def _record(user_id="u1", version="v1", default="chat"):
    return parse_model_provider(
        user_id,
        _section(
            [
                {"name": "chat", "protocol": "openai_chat_completion"},
                {"name": "resp", "protocol": "openai_responses"},
            ],
            configVersion=version,
            defaultModel=default,
        ),
    )


def _default(pm, conf_id: str = "default") -> str:
    return pm.acm.confs[conf_id]["agent"]["config"]["model"]["provider_id"]


@pytest.mark.asyncio
async def test_apply_sets_default_and_unload_clears_it(fake_sp):
    pm = _fake_pm()
    store = TmsProviderStore(pm)

    await store.apply(_record())
    assert _default(pm) == "tms_managed/chat"
    assert pm.curr_provider_inst is pm.inst_map["tms_managed/chat"]
    assert fake_sp[tms_managed.TMS_PROVIDER_PREF_KEY]["apiKey"] == KEY

    await store.unload()
    assert _default(pm) == ""
    assert pm.inst_map == {}
    assert pm.tms_sources == []
    assert tms_managed.TMS_PROVIDER_PREF_KEY not in fake_sp


@pytest.mark.asyncio
async def test_apply_keeps_user_choice_and_skips_same_version(fake_sp):
    pm = _fake_pm("user-provider")
    pm.inst_map["user-provider"] = _FakeProvider()
    store = TmsProviderStore(pm)

    await store.apply(_record())
    assert _default(pm) == "user-provider"
    first_instance = pm.inst_map["tms_managed/chat"]

    await store.apply(_record())
    assert pm.inst_map["tms_managed/chat"] is first_instance

    await store.apply(_record(version="v2"))
    assert pm.inst_map["tms_managed/chat"] is not first_instance
    assert _default(pm) == "user-provider"


@pytest.mark.asyncio
async def test_apply_moves_tms_default_and_replaces_other_account(fake_sp):
    pm = _fake_pm()
    store = TmsProviderStore(pm)
    await store.apply(_record())
    pm.acm.default_conf["agent"]["config"]["model"]["provider_id"] = "tms_managed/resp"

    await store.apply(_record(user_id="u2", default="chat"))

    assert fake_sp[tms_managed.TMS_PROVIDER_PREF_KEY]["userId"] == "u2"
    assert _default(pm) == "tms_managed/chat"


@pytest.mark.asyncio
async def test_employee_profiles_follow_the_tms_default_unless_user_chosen(fake_sp):
    pm = _fake_pm(
        "",
        offline="openai/retired-free-model",
        other_tms="tms_managed/resp",
        empty="",
        user="user-provider",
    )
    pm.inst_map["user-provider"] = _FakeProvider()
    store = TmsProviderStore(pm)

    await store.apply(_record())

    for conf_id in ("default", "offline", "other_tms", "empty"):
        assert _default(pm, conf_id) == "tms_managed/chat", conf_id
    assert _default(pm, "user") == "user-provider"
    assert pm.acm.confs["user"].saves == 0

    await store.unload()
    for conf_id in ("default", "offline", "other_tms", "empty"):
        assert _default(pm, conf_id) == ""
    assert _default(pm, "user") == "user-provider"


@pytest.mark.asyncio
async def test_startup_reconcile_repairs_profiles_without_a_version_change(fake_sp):
    pm = _fake_pm("openai/retired-free-model", employee="openai/retired-free-model")
    store = TmsProviderStore(pm)
    fake_sp[tms_managed.TMS_PROVIDER_PREF_KEY] = _record()
    await store.load()
    # Loading only installs instances; profiles change once all providers loaded.
    assert _default(pm) == "openai/retired-free-model"

    await store.reconcile()

    assert _default(pm) == _default(pm, "employee") == "tms_managed/chat"
    assert pm.default_chat_provider_id == "tms_managed/chat"
    saves = pm.acm.confs["employee"].saves
    await store.reconcile()
    assert pm.acm.confs["employee"].saves == saves


@pytest.mark.asyncio
async def test_startup_reconcile_keeps_a_loaded_tms_model_the_user_picked(fake_sp):
    pm = _fake_pm("tms_managed/resp", employee="tms_managed/resp")
    store = TmsProviderStore(pm)
    fake_sp[tms_managed.TMS_PROVIDER_PREF_KEY] = _record(default="chat")
    await store.load()

    await store.reconcile()

    assert _default(pm) == _default(pm, "employee") == "tms_managed/resp"
    assert pm.acm.default_conf.saves == pm.acm.confs["employee"].saves == 0


@pytest.mark.asyncio
async def test_reconcile_without_tms_configuration_changes_nothing(fake_sp):
    pm = _fake_pm("openai/retired-free-model")
    await TmsProviderStore(pm).reconcile()
    assert _default(pm) == "openai/retired-free-model"
    assert pm.acm.default_conf.saves == 0


def test_mask_and_restore_provider_secrets():
    stored = {"id": "p", "key": [KEY, "short"], "api_base": "https://x"}
    masked = mask_provider_config(stored)
    assert masked["key"] == ["test****cdef", "****"]
    assert stored["key"][0] == KEY

    assert restore_provider_secrets(dict(masked), stored)["key"] == [KEY, "short"]
    assert restore_provider_secrets({"key": []}, stored)["key"] == stored["key"]
    assert restore_provider_secrets({"key": ["test****cdef", "new-key"]}, stored)[
        "key"
    ] == [KEY, "new-key"]
    assert restore_provider_secrets({"api_key": ""}, {"api_key": "abc"}) == {
        "api_key": "abc"
    }


def _provider_service(pm):
    from astrbot.dashboard.services.config_service import ProviderConfigService

    pm.create_provider = AsyncMock()
    pm.builtin_provider_sources = pm.tms_sources
    pm.provider_sources_config = []
    pm.is_builtin_provider_source_id = lambda value: value in tms_managed.TMS_SOURCE_IDS
    return ProviderConfigService(
        SimpleNamespace(
            astrbot_config={
                "provider": [],
                "provider_sources": [
                    {
                        "id": "own",
                        "provider_type": "chat_completion",
                        "key": ["own-key"],
                    }
                ],
            },
            provider_manager=pm,
        )
    )


@pytest.mark.asyncio
async def test_dashboard_rejects_new_chat_models_but_not_tms(fake_sp, monkeypatch):
    from astrbot.dashboard.services import config_service

    monkeypatch.setattr(config_service, "save_config", lambda *args, **kwargs: None)
    pm = _fake_pm()
    service = _provider_service(pm)
    for config, source_id in (
        ({"id": "m", "model": "gpt"}, "own"),
        ({"id": "m", "provider_source_id": "own", "model": "gpt"}, None),
        ({"id": "m", "type": "openai_chat_completion"}, None),
        ({"id": "m", "model": "chat2"}, "tms_managed_chat"),
    ):
        with pytest.raises(ValueError, match="TMS 统一下发"):
            await service.create_provider(config, source_id)
    with pytest.raises(ValueError, match="TMS 统一下发"):
        await service.upsert_provider_source("new", {"id": "new", "key": ["k"]})
    pm.create_provider.assert_not_awaited()

    # Speech and other non-chat providers and edits to an own source still work,
    # including when only the adapter type says what the provider is.
    await service.create_provider(
        {"id": "tts", "type": "edge_tts", "provider_type": "text_to_speech"}
    )
    await service.create_provider({"id": "tts2", "type": "edge_tts"})
    await service.create_provider({"id": "rerank", "type": "vllm_rerank"})
    assert pm.create_provider.await_count == 3
    await service.upsert_provider_source("own", {"id": "own", "key": ["****"]})
    assert service.config["provider_sources"][0]["key"] == ["own-key"]

    # TMS installs its sources and models through its own store, unaffected.
    await TmsProviderStore(pm).apply(_record())
    assert "tms_managed/chat" in pm.inst_map
    pm.builtin_provider_sources = pm.tms_sources

    # Its ID, key and base URL cannot be changed and the key is never sent in clear.
    with pytest.raises(ValueError, match="managed by HaulBot"):
        await service.upsert_provider_source(
            "tms_managed_chat",
            {"id": "tms_managed_chat", "key": ["x"], "api_base": "https://x"},
        )
    with pytest.raises(ValueError, match="managed by HaulBot"):
        await service.upsert_provider_source("tms_managed_chat", {"id": "renamed"})
    (source, *_) = service.list_provider_sources()["provider_sources"]
    assert source["id"] == "tms_managed_chat" and KEY not in str(source)
    assert KEY not in str(service.get_provider_source("tms_managed_chat"))


@pytest.mark.asyncio
async def test_core_rejects_edits_to_tms_models():
    from astrbot.core.provider.manager import ProviderManager

    pm = object.__new__(ProviderManager)
    for call in (
        pm.update_provider("tms_managed/chat", {"id": "tms_managed/chat"}),
        pm.update_provider(
            "own", {"id": "x", "provider_source_id": "tms_managed_chat"}
        ),
        pm.create_provider({"id": "tms_managed/new"}),
        pm.delete_provider(provider_source_id="tms_managed_chat"),
    ):
        with pytest.raises(ValueError, match="managed by HaulBot"):
            await call
