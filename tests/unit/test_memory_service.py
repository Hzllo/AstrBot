import hashlib
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import jwt
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from astrbot.core.memory.manager import MemoryOperationError
from astrbot.dashboard.api.memory import get_service, memory_session, router
from astrbot.dashboard.responses import ApiError
from astrbot.dashboard.services.auth_service import AuthService
from astrbot.dashboard.services.memory_service import MemoryService
from astrbot.dashboard.services.tms_session import TmsSession
from astrbot.dashboard.services.tools_service import ToolsService, ToolsServiceError

ROOT = "viking://user/tms-7"
TEAM_ENTRY = "viking://resources/team/cases/id/entry.md"


def service_with(api=None):
    manager = SimpleNamespace(user_root=ROOT, api=api or AsyncMock())
    return MemoryService(SimpleNamespace(memory_manager=manager)), manager.api


@pytest.mark.parametrize(
    "uri",
    [
        "viking://user/tms-7/privacy/credential/key",
        "viking://user/owner/memories/a.md",
        "viking://user/tms-8/memories/a.md",
        "viking://~/memories/a.md",
        f"{ROOT}/memories/../privacy/key",
        f"{ROOT}/memories/%2e%2e/privacy/key",
        f"{ROOT}/memories/.hidden",
        "viking://resources//team/cases/id/entry.md",
        f"{ROOT}/memories//a.md",
        f"{ROOT}/sessions/hb-1/messages.jsonl",
        "file:///etc/passwd",
    ],
)
def test_memory_paths_are_limited_to_the_current_users_visible_roots(uri):
    with pytest.raises(ApiError):
        service_with()[0]._uri(uri)


def test_session_sources_are_readable_only_for_the_current_user():
    service = service_with()[0]
    uri = f"{ROOT}/sessions/hb-1/messages.jsonl"
    assert service._uri(uri, read_source=True) == uri


@pytest.mark.asyncio
async def test_memory_identity_absence_is_a_service_unavailable_response():
    class Missing:
        @property
        def user_root(self):
            raise ValueError("unavailable")

    service = MemoryService(SimpleNamespace(memory_manager=Missing()))
    with pytest.raises(ApiError) as error:
        await service.files(f"{ROOT}/memories")
    assert error.value.status_code == 503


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
@pytest.mark.parametrize("tms_user_id", ["7", "8", None])
@pytest.mark.parametrize(
    "method,path,parameters,operation",
    [
        ("GET", "/files", {}, "files"),
        ("GET", "/file", {"params": {"uri": f"{ROOT}/memories/a.md"}}, "file"),
        (
            "PUT",
            "/file",
            {"json": {"uri": f"{ROOT}/memories/a.md", "content": "x"}},
            "write",
        ),
        ("DELETE", "/file", {"params": {"uri": f"{ROOT}/memories/a.md"}}, "delete"),
        ("POST", "/search", {"json": {"query": "q"}}, "search"),
        ("POST", "/retrieval", {"json": {"query": "q"}}, "retrieve"),
        ("GET", "/experiences", {}, "experiences"),
        ("GET", "/experience", {"params": {"uri": f"{ROOT}/skills/x"}}, "experience"),
    ],
)
async def test_personal_memory_routes_require_the_jwt_accounts_memory_identity(
    tms_user_id, method, path, parameters, operation
):
    app = FastAPI()
    app.state.jwt_secret = "test-dashboard-memory-secret-key-32"
    service, api = service_with()
    service.manager.tms_user_id = "7"
    call = AsyncMock(return_value={})
    setattr(service, operation, call)
    service.status = AsyncMock(return_value={"state": "ready"})
    auth = AuthService(None, {"dashboard": {"local_login_enable": True}})
    app.state.services = SimpleNamespace(auth=auth)
    app.dependency_overrides[get_service] = lambda: service

    @app.exception_handler(ApiError)
    async def api_error(request, exc):
        return JSONResponse(
            {"status": "error", "message": exc.message}, status_code=exc.status_code
        )

    app.include_router(router, prefix="/api/v1")
    claims = {"username": "owner", "auth_source": "password"}
    if tms_user_id is not None:
        auth._session = TmsSession(
            "current", {"userId": tms_user_id}, "", "", int(time.time()) + 300
        )
        claims.update(auth_source="tms", tms_user_id=tms_user_id, sid=auth._session.sid)
    token = jwt.encode(claims, app.state.jwt_secret, algorithm="HS256")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
    ) as client:
        response = await client.request(method, "/api/v1/memory" + path, **parameters)
        if tms_user_id == "8":
            assert response.status_code == 503
            assert response.json() == {
                "status": "error",
                "message": "Long-term memory is unavailable.",
            }
            assert "set-cookie" not in response.headers
            call.assert_not_awaited()
            # The same JWT continues to authenticate after the unavailable reply.
            assert (await client.get("/api/v1/memory/status")).status_code == 200
        else:
            assert response.status_code == 200
            call.assert_awaited_once()
        if tms_user_id == "7":
            # The JWT remains signed while its server-side session changes or expires.
            call.reset_mock()
            auth._session.sid = "replacement"
            response = await client.request(
                method, "/api/v1/memory" + path, **parameters
            )
            assert response.status_code == 401
            auth._session.sid = claims["sid"]
            auth._session.expires = int(time.time()) - 1
            response = await client.request(
                method, "/api/v1/memory" + path, **parameters
            )
            assert response.status_code == 401
            call.assert_not_awaited()
    api.assert_not_awaited()


@pytest.mark.asyncio
async def test_status_reports_remote_service_without_credentials():
    manager = SimpleNamespace(
        status=lambda: {
            "state": "unreachable",
            "pending": 2,
            "failed": 1,
            "last_error": "Memory service is unreachable (ConnectError)",
            "endpoint": "https://memory.test",
            "account": "haulgo-test",
            "user_root": ROOT,
            "runtime_version": "0.5.8",
        }
    )
    result = await MemoryService(SimpleNamespace(memory_manager=manager)).status()
    assert result == {
        "state": "unreachable",
        "account": "haulgo-test",
        "user_root": ROOT,
        "pending_count": 2,
        "failed_count": 1,
        "error": "Memory service is unreachable (ConnectError)",
    }


@pytest.mark.asyncio
async def test_root_lists_the_current_users_roots():
    service = service_with()[0]
    page = await service.files("viking://")
    assert [item["uri"] for item in page["items"]] == [
        f"{ROOT}/memories",
        f"{ROOT}/resources",
        "viking://resources",
    ]


@pytest.mark.asyncio
async def test_files_use_official_listing_and_hide_private_paths():
    api = AsyncMock(
        return_value={
            "status": "ok",
            "result": [
                {"uri": f"{ROOT}/memories/folder", "isDir": True},
                {"uri": f"{ROOT}/privacy/key", "isDir": False},
            ],
            "has_more": True,
        }
    )
    service, api = service_with(api)
    result = await service.files(f"{ROOT}/memories", offset=50)
    assert len(result["items"]) == 1 and result["items"][0]["is_dir"]
    assert result["has_more"] is True
    api.assert_awaited_once_with(
        "GET",
        "/api/v1/fs/ls",
        params={
            "uri": f"{ROOT}/memories",
            "output": "original",
            "offset": 50,
            "node_limit": 50,
        },
        envelope=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("raw,editable", [("body", True), ("{{secret}}", False)])
async def test_file_reads_visible_content_and_raw_revision(raw, editable):
    async def api(method, path, params=None, **kwargs):
        return raw if params.get("raw") else "body"

    service, _ = service_with(AsyncMock(side_effect=api))
    value = await service.file(f"{ROOT}/memories/a.md")
    assert value["content"] == "body"
    assert value["revision"] == hashlib.sha256(raw.encode()).hexdigest()
    assert value["editable"] is editable


@pytest.mark.asyncio
async def test_write_checks_the_revision_and_delete_never_removes_a_root():
    uri = f"{ROOT}/resources/a.md"
    revision = hashlib.sha256(b"old").hexdigest()
    service, api = service_with(AsyncMock(return_value="old"))
    await service.write(uri, "new", expected_revision=revision)
    api.assert_awaited_with(
        "POST",
        "/api/v1/content/write",
        json={"uri": uri, "content": "new", "mode": "replace", "wait": True},
    )
    with pytest.raises(ApiError) as conflict:
        await service.write(uri, "new", expected_revision="b" * 64)
    assert conflict.value.status_code == 409

    api.side_effect = MemoryOperationError("NOT_FOUND")
    with pytest.raises(ApiError):
        await service.write(uri, "new", expected_revision=revision)
    api.side_effect = [MemoryOperationError("NOT_FOUND"), {"uri": uri}]
    await service.write(uri, "new")

    api.side_effect = None
    for root in (f"{ROOT}/memories", "viking://resources"):
        with pytest.raises(ApiError):
            await service.delete(root)
    await service.delete(uri)
    api.assert_awaited_with(
        "DELETE",
        "/api/v1/fs",
        params={"uri": uri, "recursive": True, "wait": True},
    )


@pytest.mark.asyncio
async def test_retrieval_uses_official_search_within_the_current_user():
    api = AsyncMock(
        return_value={
            "memories": [
                {"uri": f"{ROOT}/memories/a.md", "abstract": "concise", "score": 0.9},
                {"uri": "viking://user/tms-8/memories/b.md", "score": 1.0},
            ],
            "resources": [
                {"uri": TEAM_ENTRY, "score": 0.5},
                {"uri": "viking://resources/c.md", "score": 0.6},
            ],
        }
    )
    service, api = service_with(api)
    query = {"mode": "search", "query": "reports", "context_type": "all", "limit": 10}
    result = await service.retrieve(query)
    assert [item["uri"] for item in result["items"]] == [
        f"{ROOT}/memories/a.md",
        "viking://resources/c.md",
        TEAM_ENTRY,
    ]
    assert result["items"][0]["context_type"] == "memory"
    assert result["items"][1]["context_type"] == "resource"
    api.assert_awaited_once_with(
        "POST",
        "/api/v1/search/search",
        json={
            "query": "reports",
            "target_uri": [
                f"{ROOT}/memories",
                f"{ROOT}/resources",
                "viking://resources",
            ],
            "limit": 10,
        },
    )
    with pytest.raises(ApiError):
        await service.retrieve(
            {**query, "context_type": "memory", "uri": f"{ROOT}/resources"}
        )


@pytest.mark.asyncio
async def test_file_search_uses_official_find():
    api = AsyncMock(
        return_value={
            "resources": [{"uri": "viking://resources/c.md"}, {"uri": TEAM_ENTRY}]
        }
    )
    service, api = service_with(api)
    result = await service.search("delivery")
    assert result["items"] == [
        {"uri": "viking://resources/c.md", "name": "c.md", "is_dir": False},
        {"uri": TEAM_ENTRY, "name": "entry.md", "is_dir": False},
    ]
    assert "viking://resources" in api.await_args.kwargs["json"]["target_uri"]
    assert api.await_args.args[1] == "/api/v1/search/find"


@pytest.mark.asyncio
async def test_experience_displays_real_outcome_counts():
    uri = f"{ROOT}/memories/experiences/1.md"
    calls = []

    async def api(method, path, params=None, **kwargs):
        calls.append(path)
        if path == "/api/v1/content/read":
            return "experience"
        if path.endswith("/trajectories"):
            return {"items": [{"uri": f"{ROOT}/memories/trajectories/1.md"}]}
        return {"outcome_distribution": [{"outcome": "success", "count": 2}]}

    service, _ = service_with(AsyncMock(side_effect=api))
    value = await service.experience(uri)
    assert value["outcomes"] == {"success": 2}
    assert len(value["trajectories"]) == 1
    assert calls[-2:] == [
        "/api/v1/agent-evolution/experiences/trajectories",
        "/api/v1/agent-evolution/experiences/outcomes",
    ]

    service, api = service_with(
        AsyncMock(side_effect=MemoryOperationError("NOT_FOUND"))
    )
    assert await service.experiences() == {"items": [], "has_more": False}
    assert api.await_args.kwargs["params"]["uri"] == f"{ROOT}/memories/experiences"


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
    app.dependency_overrides[memory_session] = lambda: None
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
    "state,endpoint",
    [
        ("ready", "https://memory.test"),
        ("no_identity", None),
        ("unreachable", "https://memory.test"),
    ],
)
def test_default_mcp_hides_the_remote_address_and_shows_actual_state(state, endpoint):
    from unittest.mock import Mock

    tool_mgr = SimpleNamespace(load_mcp_config=Mock(return_value={"mcpServers": {}}))
    memory = SimpleNamespace(status=lambda: {"state": state, "endpoint": endpoint})
    core = SimpleNamespace(
        provider_manager=SimpleNamespace(llm_tools=tool_mgr), memory_manager=memory
    )
    item = ToolsService(core).get_mcp_servers()[0]
    assert item["builtin"] and item["display_name"] == "Memory Brain"
    assert item["active"] is True and item["connected"] is (state == "ready")
    assert "url" not in item
    assert len(item["tools"]) == 3
    assert not {"headers", "config", "apiKey"}.intersection(item)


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
@pytest.mark.parametrize(
    "path",
    [
        "/stats",
        "/import",
        "/sources",
        "/sources/validate",
        "/mounts",
        "/settings",
        "/team/entries",
        "/team/entries/00000000-0000-4000-8000-000000000001",
    ],
)
async def test_retired_memory_endpoints_are_gone(path):
    from astrbot.dashboard.api.auth import require_dashboard_user

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[require_dashboard_user] = lambda: {"username": "owner"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for method in ("GET", "POST", "PUT", "DELETE"):
            response = await client.request(method, "/api/v1/memory" + path)
            assert response.status_code in {404, 405}


@pytest.mark.asyncio
async def test_shared_files_use_native_write_delete_and_permission_errors():
    uri = "viking://resources/team/cases/id/entry.md"
    service, api = service_with(AsyncMock(return_value="body"))
    assert (await service.file(uri))["editable"] is True
    await service.write(
        uri, "new", expected_revision=hashlib.sha256(b"body").hexdigest()
    )
    assert api.await_args.args == ("POST", "/api/v1/content/write")
    assert api.await_args.kwargs["json"]["uri"] == uri
    await service.delete(uri)
    assert api.await_args.args == ("DELETE", "/api/v1/fs")
    assert api.await_args.kwargs["params"]["uri"] == uri

    api.side_effect = MemoryOperationError("PERMISSION_DENIED")
    for operation in (
        service.file(uri),
        service.write(uri, "new"),
        service.delete(uri),
    ):
        with pytest.raises(MemoryOperationError) as denied:
            await operation
        assert denied.value.code == "PERMISSION_DENIED"
