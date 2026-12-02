"""Behavior checks for HaulBot's additions, using the source-built native runtime."""

import hashlib
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from openviking_cli.exceptions import (
    ConflictError,
    NotFoundError,
    OpenVikingError,
    PermissionDeniedError,
)


@pytest.fixture
def managed(monkeypatch):
    path = Path(__file__).parents[2] / "openviking/server/haulbot_memory.py"
    spec = importlib.util.spec_from_file_location("haulbot_native_management", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("HAULBOT_MANAGED_MEMORY", "1")
    return module


@pytest.fixture
def owner():
    return SimpleNamespace(
        account_id="haulbot", role="admin", user=SimpleNamespace(user_id="owner")
    )


@pytest.mark.parametrize(
    "uri",
    [
        "viking://~/privacy/key",
        "viking://user/other/memories/a.md",
        "viking://~/memories/.hidden",
        "viking://~/memories/%2e%2e/secret",
    ],
)
def test_scope_rejects_private_or_encoded_paths(managed, owner, uri):
    with pytest.raises(OpenVikingError):
        managed.scoped_uri(uri, owner)


@pytest.mark.asyncio
async def test_read_returns_complete_body_and_revision(managed, owner):
    body = "line\n" * 300
    fs = SimpleNamespace(
        _read_content=AsyncMock(return_value=("viking://resources/long.md", body)),
        make_visible=AsyncMock(return_value=body),
    )
    mcps = SimpleNamespace(read_live_context=AsyncMock(return_value=None))
    result = await managed.dispatch(
        SimpleNamespace(fs=fs, mcps=mcps),
        owner,
        "files.read",
        {"uri": "viking://resources/long.md"},
    )
    assert result["content"] == body
    assert result["revision"] == hashlib.sha256(body.encode()).hexdigest()
    assert result["editable"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["stale", "deleted", "private", "valid"])
async def test_save_checks_revision_and_visibility_within_native_commit(
    managed, owner, case
):
    uri = "viking://resources/a.md"
    fs = SimpleNamespace(
        _read_content=AsyncMock(return_value=(uri, "original")),
        make_visible=AsyncMock(
            return_value="[redacted]" if case == "private" else "original"
        ),
    )
    if case == "deleted":
        fs._read_content.side_effect = NotFoundError(uri)
    persist = AsyncMock(return_value={"uri": uri})

    async def native_write(target, content, *, ctx, mode, wait, commit_content):
        assert target == uri and content == "edited" and mode == "replace" and wait
        return await commit_content([uri], lease_ref=object(), write=persist)

    fs.write = native_write
    payload = {
        "uri": uri,
        "content": "edited",
        "expected_revision": hashlib.sha256(b"original").hexdigest(),
    }
    if case == "stale":
        payload["expected_revision"] = "0" * 64
    service = SimpleNamespace(
        fs=fs, mcps=SimpleNamespace(_parse_live_context_node=lambda raw: None)
    )
    if case == "valid":
        await managed.dispatch(service, owner, "files.write", payload)
        persist.assert_awaited_once()
    else:
        with pytest.raises(
            PermissionDeniedError if case == "private" else ConflictError
        ):
            await managed.dispatch(service, owner, "files.write", payload)
        persist.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "annotations",
    [{}, {"readOnlyHint": False}, {"readOnlyHint": True, "destructiveHint": True}],
)
async def test_automatic_context_requires_explicit_read_only_annotation(
    managed, owner, annotations
):
    mcps = SimpleNamespace(
        _tool=AsyncMock(return_value={"tool": {"annotations": annotations}}),
        mount=AsyncMock(),
    )
    with pytest.raises(PermissionDeniedError):
        await managed.dispatch(
            SimpleNamespace(mcps=mcps),
            owner,
            "mounts.mount",
            {
                "tool_uri": "viking://tools/unsafe",
                "node_uri": "viking://resources/live",
                "title": "Live",
            },
        )
    mcps.mount.assert_not_awaited()


@pytest.mark.asyncio
async def test_live_node_returns_native_evaluated_output_as_read_only(managed, owner):
    fs = SimpleNamespace(
        _read_content=AsyncMock(
            return_value=("viking://resources/live.md", "definition")
        ),
        make_visible=AsyncMock(return_value="definition"),
    )
    mcps = SimpleNamespace(read_live_context=AsyncMock(return_value="Warehouse result"))
    result = await managed.dispatch(
        SimpleNamespace(fs=fs, mcps=mcps),
        owner,
        "files.read",
        {"uri": "viking://resources/live.md"},
    )
    assert result["content"] == "Warehouse result" and result["editable"] is False


@pytest.mark.asyncio
async def test_managed_source_catalog_uses_the_same_owner_root_as_updates(
    managed, owner
):
    mcps = SimpleNamespace(list=AsyncMock(return_value={"servers": []}))
    service = SimpleNamespace(mcps=mcps)
    await managed.dispatch(service, owner, "sources.list", {})
    await managed.dispatch(service, owner, "mounts.list", {})
    assert mcps.list.await_count == 2
    for call in mcps.list.await_args_list:
        assert call.kwargs["target_uri"] == "viking://user/owner/tools"
