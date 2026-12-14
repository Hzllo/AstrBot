"""Read-only chat providers whose configuration is issued by the TMS backend.

The data service's bootstrap returns one model configuration per account. It is
kept in shared preferences (never in cmd_config.json) and exposed to the
provider manager as one builtin provider source per protocol plus one provider
per model.
"""

from __future__ import annotations

import datetime
from typing import TYPE_CHECKING

from astrbot.core import logger, sp

from .provider import Provider

if TYPE_CHECKING:
    from .manager import ProviderManager

TMS_PROVIDER_PREF_KEY = "tms_model_provider"
TMS_PROVIDER_PREFIX = "tms_managed/"
TMS_MANAGED_BY = "tms"
# Bootstrap model protocol -> builtin provider source id; values are AstrBot adapter types.
TMS_PROTOCOL_SOURCES = {
    "openai_chat_completion": "tms_managed_chat",
    "openai_responses": "tms_managed_responses",
}
TMS_SOURCE_IDS = frozenset(TMS_PROTOCOL_SOURCES.values())
TMS_MODEL_MODALITIES = ["text", "image", "tool_use"]


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def parse_model_provider(user_id: str, payload: object) -> dict | None:
    """Validate an available bootstrap ``modelProvider`` section.

    Models with an unknown protocol are skipped so a new protocol on the data
    side does not break the models HaulBot can already serve.

    Args:
        user_id: TMS user the configuration belongs to.
        payload: ``modelProvider`` object with ``available=true``.

    Returns:
        The record to persist, or None when the section breaks the contract.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("models"), list):
        return None
    models: dict[str, str] = {}
    for item in payload["models"]:
        name = _text(item.get("name")) if isinstance(item, dict) else ""
        if not name:
            return None
        protocol = item.get("protocol")
        if protocol not in TMS_PROTOCOL_SOURCES:
            logger.warning(
                "TMS model skipped: model=%s unsupported_protocol=%s", name, protocol
            )
            continue
        models.setdefault(name, protocol)
    record = {
        "userId": user_id,
        "configId": payload.get("configId"),
        "configName": payload.get("configName"),
        "apiBase": _text(payload.get("apiBase")),
        "apiKey": _text(payload.get("apiKey")),
        "keySource": payload.get("keySource"),
        "models": [{"name": name, "protocol": p} for name, p in models.items()],
        "defaultModel": _text(payload.get("defaultModel")),
        "configVersion": _text(payload.get("configVersion")),
    }
    if not models or not all(
        record[name] for name in ("apiBase", "apiKey", "configVersion")
    ):
        return None
    return record


def build_provider_configs(record: dict) -> tuple[list[dict], list[dict]]:
    """Convert a stored record into builtin provider sources and their providers."""
    protocols = list(dict.fromkeys(model["protocol"] for model in record["models"]))
    sources = [
        {
            "id": TMS_PROTOCOL_SOURCES[protocol],
            "provider": "openai",
            "type": protocol,
            "provider_type": "chat_completion",
            "enable": True,
            "key": [record["apiKey"]],
            "api_base": record["apiBase"],
            "timeout": 120,
            "proxy": "",
            "custom_headers": {},
            "builtin": True,
            "managed_by": TMS_MANAGED_BY,
            "config_name": record.get("configName") or "",
            "fetched_at": record.get("fetched_at") or "",
        }
        for protocol in protocols
    ]
    providers = [
        {
            "id": f"{TMS_PROVIDER_PREFIX}{model['name']}",
            "enable": True,
            "provider_source_id": TMS_PROTOCOL_SOURCES[model["protocol"]],
            "model": model["name"],
            "modalities": list(TMS_MODEL_MODALITIES),
            "custom_extra_body": {},
            "builtin": True,
            "managed_by": TMS_MANAGED_BY,
        }
        for model in record["models"]
    ]
    return sources, providers


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class TmsProviderStore:
    """Own the persisted TMS configuration and its provider instances."""

    def __init__(self, provider_manager: ProviderManager) -> None:
        self.pm = provider_manager

    async def saved(self) -> dict | None:
        record = await sp.global_get(TMS_PROVIDER_PREF_KEY, None)
        return record if isinstance(record, dict) else None

    async def load(self) -> None:
        """Install the last saved configuration; used at startup."""
        record = await self.saved()
        if record is None:
            return
        try:
            await self._install(record)
        except (KeyError, TypeError):
            logger.warning("TMS provider record is invalid and was removed")
            await self.unload()

    async def apply(self, record: dict) -> None:
        """Install a freshly fetched configuration.

        Args:
            record: Output of :func:`parse_model_provider`.
        """
        async with self.pm.resource_lock:
            saved = await self.saved()
            record = {**record, "fetched_at": _now()}
            if (
                saved
                and saved.get("userId") == record["userId"]
                and saved.get("configVersion") == record["configVersion"]
                and any(p["id"] in self.pm.inst_map for p in self.pm.tms_providers)
            ):
                await sp.global_put(TMS_PROVIDER_PREF_KEY, record)
                for source in self.pm.tms_sources:
                    source["fetched_at"] = record["fetched_at"]
                return
            await sp.global_put(TMS_PROVIDER_PREF_KEY, record)
            await self._terminate_instances()
            await self._install(record)
            self._apply_default_model(f"{TMS_PROVIDER_PREFIX}{record['defaultModel']}")
            logger.info(
                "TMS provider applied: config_id=%s models=%d key_source=%s",
                record.get("configId"),
                len(record["models"]),
                record.get("keySource"),
            )

    async def unload(self) -> None:
        """Remove the configuration, its instances and any default pointing at it."""
        async with self.pm.resource_lock:
            await self._terminate_instances()
            await sp.global_remove(TMS_PROVIDER_PREF_KEY)
            self._apply_default_model("")

    def status(self) -> dict:
        source = next(iter(self.pm.tms_sources), None)
        return {
            "available": any(
                p["id"] in self.pm.inst_map for p in self.pm.tms_providers
            ),
            "config_name": source.get("config_name") if source else None,
            "fetched_at": source.get("fetched_at") if source else None,
            "has_chat_provider": bool(self.pm.provider_insts),
        }

    async def _install(self, record: dict) -> None:
        sources, providers = build_provider_configs(record)
        self.pm.tms_sources = sources
        self.pm.tms_providers = providers
        for provider in providers:
            try:
                await self.pm.load_provider(provider)
            except Exception as exc:
                logger.error("Failed to load TMS provider %s: %s", provider["id"], exc)

    async def _terminate_instances(self) -> None:
        for provider in self.pm.tms_providers:
            await self.pm.terminate_provider(provider["id"])
        self.pm.tms_sources = []
        self.pm.tms_providers = []

    async def reconcile(self) -> None:
        """Re-point profiles at the saved TMS default once all providers are loaded.

        Runs at startup, so profiles keep no offline model even when the TMS
        configuration version is unchanged. Only empty or unloaded models are
        replaced; a loaded TMS model the user picked stays.
        """
        record = await self.saved()
        if record and record.get("defaultModel"):
            self._apply_default_model(
                f"{TMS_PROVIDER_PREFIX}{record['defaultModel']}", repair_only=True
            )

    def _apply_default_model(
        self, target_id: str, *, repair_only: bool = False
    ) -> None:
        """Point every profile's chat model at ``target_id`` unless the user chose one.

        A profile is changed when its model is empty, no longer loaded or, for a
        newly issued default, another TMS model; a loaded model the user
        configured is kept. ``repair_only`` keeps loaded TMS models too. An empty
        ``target_id`` only clears models that point at TMS.
        """
        current = None
        for conf_id, config in self.pm.acm.confs.items():
            agent = config.get("agent", {})
            if agent.get("runtime") != "astrbot":
                continue
            model = agent.setdefault("config", {}).setdefault("model", {})
            selected = model.get("provider_id") or ""
            if target_id:
                replace = (
                    not selected
                    or selected not in self.pm.inst_map
                    or not repair_only
                    and selected.startswith(TMS_PROVIDER_PREFIX)
                ) and target_id in self.pm.inst_map
            else:
                replace = selected.startswith(TMS_PROVIDER_PREFIX)
            if replace and selected != target_id:
                model["provider_id"] = target_id
                config.save_config()
                selected = target_id
                if conf_id == "default":
                    self.pm.default_chat_provider_id = target_id
            if conf_id == "default":
                current = selected
        if current is not None and self.pm.curr_provider_inst is None:
            inst = self.pm.inst_map.get(current)
            self.pm.curr_provider_inst = (
                inst
                if isinstance(inst, Provider)
                else next(iter(self.pm.provider_insts), None)
            )
