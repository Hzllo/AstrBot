from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from astrbot.dashboard.api.memory import get_service, router
from astrbot.dashboard.responses import ApiError
from astrbot.dashboard.services.memory_service import MemoryService
from astrbot.dashboard.services.tools_service import ToolsService, ToolsServiceError


@pytest.mark.parametrize(
    "uri",
    [
        "viking://~/privacy/credential/key",
        "viking://user/other/memories/a.md",
        "viking://~/memories/../privacy/key",
        "viking://~/memories/%2e%2e/privacy/key",
        "viking://~/memories/.hidden",
        "file:///etc/passwd",
    ],
)
def test_memory_paths_cannot_escape_visible_owner_data(uri):
    with pytest.raises(ApiError):
        MemoryService._uri(uri)


@pytest.mark.asyncio
async def test_source_response_does_not_disclose_connection_headers():
    manager = SimpleNamespace(
        call=AsyncMock(
            side_effect=[
                [
                    {
                        "name": "source",
                        "url": "https://example.com/mcp",
                        "headers": {"Authorization": "secret"},
                    }
                ],
                {
                    "headers": {"Authorization": "secret"},
                    "tools": [
                        {
                            "uri": "viking://~/tools/source/read",
                            "tool": {"name": "read", "inputSchema": {}},
                        }
                    ],
                },
            ]
        )
    )
    service = MemoryService(SimpleNamespace(memory_manager=manager))
    value = await service.sources()
    assert "secret" not in str(value)
    assert value["items"][0]["tools"][0]["name"] == "read"


@pytest.mark.asyncio
async def test_file_import_uses_bounded_staging_and_removes_upload(
    monkeypatch, tmp_path
):
    import astrbot.dashboard.services.memory_service as module

    monkeypatch.setattr(module, "get_astrbot_data_path", lambda: str(tmp_path))
    calls = []

    async def call(operation, arguments):
        from pathlib import Path

        path = Path(arguments["path"])
        assert path.read_text() == "document"
        calls.append(path)
        return {"uri": "viking://resources/document"}

    async def save(path, *, max_bytes):
        assert max_bytes == 32 * 1024 * 1024
        path.write_text("document")

    service = MemoryService(SimpleNamespace(memory_manager=SimpleNamespace(call=call)))
    result = await service.import_file(
        SimpleNamespace(filename="../../a.md", save=save)
    )
    assert result["uri"].startswith("viking://resources/")
    assert not calls[0].exists()


@pytest.mark.asyncio
async def test_memory_management_requires_existing_dashboard_login():
    app = FastAPI()
    app.state.jwt_secret = "test-dashboard-secret"

    @app.exception_handler(ApiError)
    async def api_error(request, exc):
        return JSONResponse(
            {"status": "error", "message": exc.message}, status_code=exc.status_code
        )

    app.include_router(router, prefix="/api/v1")
    fake = SimpleNamespace(status=AsyncMock(return_value={"enabled": True}))
    app.dependency_overrides[get_service] = lambda: fake
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/api/v1/memory/status")
        assert response.status_code == 401
        fake.status.assert_not_awaited()


@pytest.mark.asyncio
async def test_unconfigured_status_has_no_model_and_keeps_shared_embedding_available():
    manager = SimpleNamespace(
        status=lambda: {
            "enabled": True,
            "profile_id": "default",
            "state": "pending_configuration",
            "model": None,
            "pending": 0,
            "failed": 0,
        }
    )
    core = SimpleNamespace(
        memory_manager=manager,
        provider_manager=SimpleNamespace(
            get_provider_by_id=AsyncMock(return_value=None)
        ),
    )
    result = await MemoryService(core).status()
    assert result["model"] == {"provider_id": None, "model": None, "ready": False}
    assert result["embedding"]["dimension"] == 512


@pytest.mark.asyncio
async def test_files_pagination_uses_raw_page_and_hides_private_paths():
    call = AsyncMock(
        return_value={
            "items": [
                {"uri": "viking://user/owner/memories/folder", "isDir": True},
                {"uri": "viking://user/owner/privacy/key", "isDir": False},
            ],
            "has_more": True,
        }
    )
    service = MemoryService(SimpleNamespace(memory_manager=SimpleNamespace(call=call)))
    result = await service.files("viking://~/memories", offset=50)
    assert len(result["items"]) == 1 and result["items"][0]["is_dir"]
    assert result["has_more"] is True
    call.assert_awaited_once_with(
        "files.list", {"uri": "viking://~/memories", "offset": 50, "limit": 50}
    )


@pytest.mark.asyncio
async def test_root_exposes_the_owner_resources_used_by_file_imports():
    service = MemoryService(SimpleNamespace())
    page = await service.files("viking://~")
    assert "viking://~/resources" in {item["uri"] for item in page["items"]}


@pytest.mark.asyncio
async def test_experience_displays_real_outcome_counts():
    call = AsyncMock(
        side_effect=[
            {"content": "experience", "revision": "a" * 64, "editable": True},
            {"items": [{"uri": "viking://user/owner/memories/trajectories/1.md"}]},
            {
                "experience_uri": "viking://~/memories/experiences/1.md",
                "outcome_distribution": [{"outcome": "success", "count": 2}],
            },
        ]
    )
    service = MemoryService(SimpleNamespace(memory_manager=SimpleNamespace(call=call)))
    value = await service.experience("viking://~/memories/experiences/1.md")
    assert value["outcomes"] == {"success": 2}
    assert value["revision"] == "a" * 64


@pytest.mark.asyncio
async def test_write_forwards_revision_and_delete_never_removes_a_root():
    call = AsyncMock()
    service = MemoryService(SimpleNamespace(memory_manager=SimpleNamespace(call=call)))
    await service.write("viking://resources/a.md", "body", expected_revision="b" * 64)
    call.assert_awaited_once_with(
        "files.write",
        {
            "uri": "viking://resources/a.md",
            "content": "body",
            "expected_revision": "b" * 64,
        },
    )
    with pytest.raises(ApiError):
        await service.delete("viking://~/memories")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code,status",
    [
        ("INVALID_ARGUMENT", 400),
        ("PERMISSION_DENIED", 403),
        ("NOT_FOUND", 404),
        ("CONFLICT", 409),
        ("FAILED_PRECONDITION", 409),
        ("RESOURCE_EXHAUSTED", 429),
        ("INTERNAL_SECRET_DETAIL", 502),
    ],
)
async def test_native_error_codes_preserve_http_semantics_without_raw_details(
    code, status
):
    from astrbot.core.memory.manager import MemoryOperationError
    from astrbot.dashboard.api.app import memory_operation_error_handler
    from astrbot.dashboard.api.auth import require_dashboard_user

    app = FastAPI()
    app.add_exception_handler(MemoryOperationError, memory_operation_error_handler)
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[require_dashboard_user] = lambda: {"username": "owner"}
    app.dependency_overrides[get_service] = lambda: SimpleNamespace(
        file=AsyncMock(side_effect=MemoryOperationError(code))
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/api/v1/memory/file", params={"uri": "viking://resources/a.md"}
        )
    assert response.status_code == status
    assert response.json()["status"] == "error"
    assert "INTERNAL_SECRET_DETAIL" not in response.text


@pytest.mark.parametrize(
    "state,enabled",
    [("ready", True), ("disabled", False), ("pending_configuration", True)],
)
def test_default_mcp_is_visible_with_actual_state_and_no_private_configuration(
    state, enabled
):
    from unittest.mock import Mock

    tool_mgr = SimpleNamespace(load_mcp_config=Mock(return_value={"mcpServers": {}}))
    memory = SimpleNamespace(
        status=lambda: {"enabled": enabled, "state": state, "profile_id": "default"}
    )
    core = SimpleNamespace(
        provider_manager=SimpleNamespace(llm_tools=tool_mgr), memory_manager=memory
    )
    item = ToolsService(core).get_mcp_servers()[0]
    assert item["builtin"] and item["display_name"] == "OpenViking"
    assert item["active"] is enabled and item["connected"] is (state == "ready")
    assert len(item["tools"]) == 3 and "haulbot_manage" not in item["tools"]
    assert not {"headers", "url", "config", "root_key"}.intersection(item)


@pytest.mark.asyncio
async def test_generic_mcp_mutations_cannot_modify_or_delete_the_managed_server():
    from unittest.mock import Mock

    tool_mgr = SimpleNamespace(load_mcp_config=Mock())
    service = ToolsService(
        SimpleNamespace(provider_manager=SimpleNamespace(llm_tools=tool_mgr))
    )
    for operation, payload in [
        (service.add_mcp_server, {"name": "haulbot_memory"}),
        (service.update_mcp_server, {"name": "haulbot_memory", "active": False}),
        (service.update_mcp_server, {"name": "other", "oldName": "haulbot_memory"}),
        (service.delete_mcp_server, {"name": "haulbot_memory"}),
    ]:
        with pytest.raises(ToolsServiceError):
            await operation(payload)
    tool_mgr.load_mcp_config.assert_not_called()


@pytest.mark.asyncio
async def test_retrieval_uses_native_mode_filters_and_owner_scope():
    call = AsyncMock(
        return_value={
            "items": [
                {
                    "uri": "viking://user/owner/memories/preferences/a.md",
                    "context_type": "memory",
                    "abstract": "concise",
                    "score": 0.9,
                },
                {
                    "uri": "viking://user/other/memories/private.md",
                    "context_type": "memory",
                },
            ]
        }
    )
    service = MemoryService(SimpleNamespace(memory_manager=SimpleNamespace(call=call)))
    query = {"mode": "find", "query": "reports", "context_type": "memory", "limit": 10}
    result = await service.retrieve(query)
    assert result["total"] == 1 and result["items"][0]["score"] == 0.9
    call.assert_awaited_once_with("retrieval.query", query)
    with pytest.raises(ApiError):
        await service.retrieve({**query, "uri": "viking://user/other/memories"})


@pytest.mark.asyncio
async def test_stats_returns_actual_native_audit_data():
    data = {
        "enabled": True,
        "summary": {"today_tokens": {"total": 42}},
        "daily_usage": {"items": []},
        "activity": {"items": []},
    }
    call = AsyncMock(return_value=data)
    service = MemoryService(SimpleNamespace(memory_manager=SimpleNamespace(call=call)))
    assert await service.stats() == data
    call.assert_awaited_once_with("stats.get", {})
