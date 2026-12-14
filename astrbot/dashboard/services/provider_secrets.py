"""Mask provider credentials in dashboard responses and restore them on save."""

from __future__ import annotations

import copy
from functools import cache

from astrbot.core.config.default import CONFIG_METADATA_2


@cache
def provider_secret_fields() -> frozenset[str]:
    items = CONFIG_METADATA_2["provider_group"]["metadata"]["provider"]["items"]
    return frozenset(
        name
        for name, item in items.items()
        if isinstance(item, dict) and item.get("secret") is True
    )


def mask_secret(value: str) -> str:
    if not value:
        return value
    if len(value) <= 8:
        return "****"
    return f"{value[:4]}****{value[-4:]}"


def _mask_value(value: object) -> object:
    if isinstance(value, str):
        return mask_secret(value)
    if isinstance(value, list):
        return [mask_secret(item) if isinstance(item, str) else item for item in value]
    return value


def mask_provider_config(config: dict) -> dict:
    """Return a copy of one provider or provider-source config with secrets masked."""
    masked = copy.deepcopy(config)
    for name in provider_secret_fields() & masked.keys():
        masked[name] = _mask_value(masked[name])
    return masked


def mask_provider_configs(configs: list) -> list:
    return [mask_provider_config(c) if isinstance(c, dict) else c for c in configs]


def mask_config_providers(config: dict) -> dict:
    """Shallow-copy a whole config with its provider lists masked."""
    return {
        **config,
        "provider": mask_provider_configs(config.get("provider") or []),
        "provider_sources": mask_provider_configs(config.get("provider_sources") or []),
    }


def _restore_value(submitted: object, original: object) -> object:
    originals = original if isinstance(original, list) else [original]

    def restore(item: str) -> str:
        return next(
            (
                old
                for old in originals
                if isinstance(old, str) and old and item == mask_secret(old)
            ),
            item,
        )

    if isinstance(submitted, str):
        return restore(submitted) if submitted.strip() else original
    if isinstance(submitted, list):
        kept = [
            restore(item) if isinstance(item, str) else item
            for item in submitted
            if not (isinstance(item, str) and not item.strip())
        ]
        return kept or original
    return submitted


def restore_provider_secrets(submitted: dict, original: dict | None) -> dict:
    """Keep stored secrets where the dashboard sent back a masked or empty value.

    Args:
        submitted: Config received from the dashboard; modified in place.
        original: Stored config the submission edits, if any.

    Returns:
        The submitted config with original secrets restored.
    """
    if not original:
        return submitted
    for name in provider_secret_fields() & submitted.keys() & original.keys():
        submitted[name] = _restore_value(submitted[name], original[name])
    return submitted
