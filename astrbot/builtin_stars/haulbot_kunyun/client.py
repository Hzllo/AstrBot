"""HTTPS access to the Kunyun service console. No general-purpose request tool."""

import asyncio
import json
import math
import time
from collections.abc import Awaitable, Callable
from datetime import datetime

import httpx

from .catalog import (
    CST,
    ORDER_PAGES,
    PAGES,
    READS,
    QueryError,
    identifier,
    invalid,
    malformed,
    parse_value,
    safe_value,
)

CONSOLE = "https://admin.kunyun.link-trans.com"
API = "https://api.kunyun.link-trans.com"
HEADERS = {"tenant-id": "1", "source": "5"}
MENU = "/pp-api/system/auth/list-menus/service"
OBJECTS = "/pp-api/system/auth/list-objects/service"
EXPENSE = {
    f"{page}.{operation}": "oversea-overseas-order:expense"
    for page in ORDER_PAGES
    for operation in ("fees", "receivables", "payables")
} | {"W15.fees": "outgoing-batch:expense"}
WAREHOUSES = "/admin-api/system/warehouse/get-warehouses-list"
MAX_BYTES = 4 * 1024 * 1024
TRANSIENT = {408, 429, 500, 502, 503, 504}


def http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(15, connect=5), follow_redirects=False, trust_env=False
    )


def _expiry(value: object) -> float:
    try:
        expiry = float(str(value))
    except ValueError:
        try:
            parsed = datetime.fromisoformat(str(value))
            expiry = (
                parsed if parsed.tzinfo else parsed.replace(tzinfo=CST)
            ).timestamp()
        except (ValueError, OverflowError, OSError):
            raise malformed() from None
    if expiry > 10_000_000_000:
        expiry /= 1000
    if not math.isfinite(expiry) or expiry <= time.time():
        raise malformed()
    return expiry


async def read_json(response: httpx.Response) -> object:
    content = bytearray()
    async for part in response.aiter_bytes(65536):
        if len(content) + len(part) > MAX_BYTES:
            raise QueryError("too_large", "返回内容过多，请缩小查询范围。")
        content.extend(part)
    return json.loads(content, parse_float=str)


async def request_json(
    http: httpx.AsyncClient,
    check: Callable[[], None],
    method: str,
    url: str,
    *,
    login: bool = False,
    config: bool = False,
    headers: dict | None = None,
    payload: dict | list | None = None,
):
    """Retry only reads. Never include upstream messages, headers or URLs in errors."""
    if method not in ("GET", "POST") or (method == "GET" and isinstance(payload, list)):
        raise invalid()
    params = payload if method == "GET" and isinstance(payload, dict) else None
    body_json = payload if method == "POST" else None
    attempts = 1 if login else 3
    for attempt in range(attempts):
        if attempt:
            await asyncio.sleep(0.25 * 2 ** (attempt - 1))
        check()
        try:
            async with http.stream(
                method, url, headers=headers, params=params, json=body_json
            ) as response:
                status = response.status_code
                if status in TRANSIENT:
                    continue
                if status in (401, 403):
                    body = {}
                else:
                    if status != 200:
                        raise QueryError("unavailable", "服务请求失败，请稍后重试。")
                    body = await read_json(response)
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
            continue
        except (httpx.HTTPError, ValueError, RecursionError):
            raise malformed() from None
        check()
        if not isinstance(body, dict):
            raise malformed()
        if config and status == 200:
            return body
        code = body.get("code") if status == 200 else status
        if type(code) is int and code == 0:
            return body.get("data")
        reason = str(body.get("msg") or body.get("message") or "")
        if login:
            if "验证码" in reason or "captcha" in reason.lower():
                raise QueryError("challenge", "鲲运要求额外验证，请先在鲲运处理。")
            raise QueryError("credentials", "鲲运登录失败，请检查账号和密码。")
        if code == 401:
            raise QueryError("expired", "登录已失效，请重新验证。")
        if code == 403:
            raise QueryError("denied", "当前账号无此查询权限。")
        if code == 500 and "繁忙" in reason:
            continue
        raise QueryError("rejected", "查询未成功，请检查筛选条件和业务权限。")
    raise QueryError("unavailable", "服务暂时不可用，请稍后重试。")


def _resources(data: object) -> dict[str, str]:
    if not isinstance(data, list):
        raise malformed()
    result = {}
    by_path = {spec.view: key for key, spec in PAGES.items()}
    stack = [(node, "") for node in data]
    while stack:
        node, parent = stack.pop()
        if not isinstance(node, dict):
            raise malformed()
        if node.get("isVisable", 1) not in (1, "1"):
            continue
        path = node.get("path") or node.get("linkUrl") or ""
        if not isinstance(path, str):
            raise malformed()
        route = path if path.startswith("/") else parent + "/" + path
        route = route.replace("//", "/").rstrip("/")
        if (code := by_path.get(route)) and node.get("id"):
            result[code] = identifier(node["id"])
        if isinstance(node.get("children"), list):
            stack.extend((child, route) for child in node["children"])
    return result


class Session:
    """One bound login. Short-lived upstream grants are never persisted."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.generation = 0
        self.blocked = ""
        self.token = ""
        self.expires = 0.0
        self.resources: dict[str, str] = {}
        self.warehouses: dict[str, str] = {}

    def reset(self) -> None:
        self.token = ""
        self.expires = 0.0
        self.resources.clear()
        self.warehouses.clear()

    def expire(self, generation: int) -> None:
        # A late rejection must not invalidate a newer login.
        if self.generation == generation:
            self.expires = 0

    async def login(
        self,
        http: httpx.AsyncClient,
        check: Callable[[], None],
        username: str,
        password: str,
    ) -> None:
        config = await request_json(
            http, check, "GET", CONSOLE + "/config.json", config=True
        )
        if not isinstance(config, dict) or config.get("ApiUrl") not in (API, API + "/"):
            raise QueryError("origin", "鲲运服务地址发生变化，已停止连接。")
        grant = await request_json(
            http,
            check,
            "POST",
            API + "/pp-api/system/auth/login",
            headers=HEADERS,
            login=True,
            payload={
                "username": username,
                "password": password,
                "userType": 2,
                "captchaVerification": "",
                "rememberMe": False,
                "tenantName": "联宇物流",
                "type": True,
            },
        )
        if not isinstance(grant, dict):
            raise malformed()
        token = grant.get("accessToken")
        if (
            not isinstance(token, str)
            or not token.isascii()
            or not token.isprintable()
            or not token.strip()
        ):
            raise malformed()
        expiry = _expiry(grant.get("expiresTime"))
        headers = {**HEADERS, "Authorization": "Bearer " + token}
        resources = _resources(
            await request_json(http, check, "GET", API + MENU, headers=headers)
        )
        if not resources:
            raise QueryError("no_menu", "当前鲲运账号无对应菜单权限。")
        try:
            raw = await request_json(
                http,
                check,
                "GET",
                API + WAREHOUSES,
                headers=headers,
                payload={"warehouseType": 1},
            )
        except QueryError as exc:
            if exc.code != "denied":
                raise
            raw = []
        if not isinstance(raw, list):
            raise malformed()
        self.warehouses = {
            identifier(row["id"]): name
            for row in raw
            if isinstance(row, dict)
            and row.get("id")
            and isinstance(row.get("warehouseName"), str)
            and (name := safe_value(row["warehouseName"], "warehouseName"))
            and row.get("status", 1) in (1, "1")
        }
        check()
        self.generation += 1
        self.resources, self.token, self.expires = resources, token, expiry

    def warehouse(self, value: str) -> str:
        if value in self.warehouses:
            return value
        matches = [key for key, name in self.warehouses.items() if name == value]
        if len(matches) > 1:
            raise invalid("有多个同名仓库，请按已授权的仓库 ID 查询。")
        if not matches:
            raise QueryError("denied", "没有匹配的可用仓库，请核实名称及仓库权限。")
        return matches[0]


class Client:
    def __init__(
        self,
        session: Session,
        http: httpx.AsyncClient,
        credentials: Callable[[], Awaitable[tuple[str, str]]],
        check: Callable[[], None],
    ) -> None:
        self.session = session
        self.http = http
        self.credentials = credentials
        self.check = check
        self.write_started = False
        self.grants: dict[tuple[int, str], set[str]] = {}

    async def authenticate(self, rejected: int | None = None) -> None:
        async with self.session.lock:
            self.check()
            session = self.session
            if session.blocked:
                raise QueryError(
                    session.blocked,
                    "请在「外部系统连接器」的「插件配置」中重新填写鲲运账号和密码。",
                )
            if (
                session.token
                and session.generation != rejected
                and session.expires > time.time() + 30
            ):
                return
            session.reset()
            try:
                await session.login(self.http, self.check, *await self.credentials())
            except QueryError as exc:
                if exc.code in {"credentials", "challenge", "no_menu"}:
                    session.blocked = exc.code
                raise

    def headers(self, page: str) -> dict[str, str]:
        self.check()
        resource = self.session.resources.get(page)
        if not resource or not self.session.token:
            raise QueryError("denied", "当前鲲运账号无对应菜单权限。")
        return {
            **HEADERS,
            "Authorization": "Bearer " + self.session.token,
            "resource-id": resource,
        }

    async def permissions(self, headers: dict[str, str]) -> set[str]:
        key = (self.session.generation, headers["resource-id"])
        if key not in self.grants:
            data = await request_json(
                self.http, self.check, "GET", API + OBJECTS, headers=headers
            )
            if not isinstance(data, list):
                raise malformed()
            self.grants[key] = {
                item["permission"]
                for item in data
                if isinstance(item, dict)
                and isinstance(item.get("permission"), str)
                and item.get("isVisable") in (1, "1")
            }
        return self.grants[key]

    async def fetch(self, action: str, params: dict | list) -> object:
        """Only the registered business method and template can reach the wire."""
        if action not in READS:
            raise invalid("查询工具仅开放已登记的查询。")
        spec = READS[action]
        parent = action.partition(".")[0]
        for attempt in range(2):
            self.check()
            if not self.session.token:
                await self.authenticate()
            headers = self.headers(parent)
            path = spec.path
            payload = params.copy()
            if isinstance(payload, dict):
                if "{id}" in path:
                    path = path.replace("{id}", identifier(payload.pop("id")))
                if "{truckNumber}" in path:
                    path = path.replace(
                        "{truckNumber}", parse_value("key", payload.pop("truckNumber"))
                    )
                for key in ("warehouseId", "startWarehouseId"):
                    if key in payload:
                        payload[key] = self.session.warehouse(payload[key])
            generation = self.session.generation
            try:
                if action in EXPENSE and EXPENSE[action] not in await self.permissions(
                    headers
                ):
                    raise QueryError("denied", "当前鲲运账号无此费用权限。")
                return await request_json(
                    self.http,
                    self.check,
                    spec.method,
                    API + "/admin-api" + path,
                    headers=headers,
                    payload=payload,
                )
            except QueryError as exc:
                if exc.code != "expired":
                    raise
                self.session.expire(generation)
                if attempt:
                    raise
                await self.authenticate(generation)
        raise malformed()
