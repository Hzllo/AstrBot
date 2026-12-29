from __future__ import annotations

import asyncio
import datetime
import hashlib
import os
import time
import uuid
from dataclasses import dataclass

import httpx
import jwt
import pyotp

from astrbot import logger
from astrbot.core import DEMO_MODE, sp
from astrbot.core.attention import Attention, fingerprint
from astrbot.core.config.astrbot_config import AstrBotConfig
from astrbot.core.db import BaseDatabase
from astrbot.core.memory.identity import MemoryIdentityStore, parse_memory_identity
from astrbot.core.platform.astr_message_event import _FeishuTurn
from astrbot.core.provider.tms_managed import TmsProviderStore, parse_model_provider
from astrbot.core.provider.tms_mcp import TmsMCPManager
from astrbot.core.utils.auth_password import (
    DEFAULT_DASHBOARD_PASSWORD,
    is_default_dashboard_password,
    is_md5_dashboard_password,
    validate_dashboard_password,
    verify_dashboard_password,
)
from astrbot.core.utils.runtime_env import is_frozen_runtime
from astrbot.core.utils.totp import (
    TOTP_TRUSTED_DEVICE_COOKIE_NAME as _TOTP_TRUSTED_DEVICE_COOKIE_NAME,
)
from astrbot.core.utils.totp import (
    TOTP_TRUSTED_DEVICE_MAX_AGE as _TOTP_TRUSTED_DEVICE_MAX_AGE,
)
from astrbot.core.utils.totp import (
    TwoFactorCodeType,
    consume_configured_totp_code,
    consume_rotation_verified,
    consume_totp_code,
    generate_recovery_code,
    is_totp_enabled,
    is_totp_trusted_device_valid,
    issue_totp_trusted_device,
    revoke_user_trusted_devices,
    set_pending_totp_secret,
    set_rotation_verified,
    verify_configured_2fa_code,
)
from astrbot.dashboard.password_state import (
    get_dashboard_password_hash,
    is_password_change_required,
    is_password_storage_upgraded,
    set_dashboard_password_hashes,
    set_password_change_required,
    set_password_storage_upgraded,
)
from astrbot.dashboard.services.tms_session import (
    TmsSession,
    credential,
    session_expiry,
)
from astrbot.utils.local_account import managed_root, select_local_account
from astrbot.utils.managed_credentials import (
    TMS_ACCOUNT_SNAPSHOT_KEY,
    TMS_PENDING_REMOVAL,
)

CHAT_ADMIN_SCOPE = "chat:admin"
CONFIG_EDIT_ADMIN_SCOPE = "config:edit_admin"

DEFAULT_OPEN_API_SCOPES = (
    "bot",
    "provider",
    "persona",
    "im",
    "config",
    "chat",
    "data",
    "file",
    "plugin",
    "mcp",
    "skill",
)

ALL_OPEN_API_SCOPES = (
    *DEFAULT_OPEN_API_SCOPES,
    CHAT_ADMIN_SCOPE,
    CONFIG_EDIT_ADMIN_SCOPE,
)

OPEN_API_SCOPE_INCLUDES = {
    "config": ("bot", "provider"),
}

DASHBOARD_JWT_COOKIE_NAME = "astrbot_dashboard_jwt"
DASHBOARD_SESSION_DAYS = 3
DASHBOARD_JWT_COOKIE_MAX_AGE = DASHBOARD_SESSION_DAYS * 24 * 60 * 60
TMS_API_BASE_URL = "https://tms.haulgonb.com/api"
DATA_API_BASE_URL = "https://data.haulgonb.com"
TMS_MCP_BASE_URL = ""
TMS_BASE_URL_ENV = "HAULBOT_TMS_BASE_URL"
DATA_BASE_URL_ENV = "HAULBOT_DATA_BASE_URL"
HAULBOT_USE_PERMISSION = "haulbot:use"
TMS_REQUEST_TIMEOUT_SECONDS = 15.0
TMS_ACCOUNT_MAX_LENGTH = 256
TMS_PASSWORD_MAX_LENGTH = 1024
TMS_INVALID_INPUT_MESSAGE = "请输入正确的 TMS 账号和密码"
TMS_UNREACHABLE_MESSAGE = "暂时无法连接 TMS，请检查网络后重试"
# password-token business code -> (HaulBot HTTP status, user message)
TMS_PASSWORD_TOKEN_ERRORS = {
    401: (401, "TMS 账号或密码错误"),
    422: (400, TMS_INVALID_INPUT_MESSAGE),
    503: (503, "TMS 暂未开放账号密码登录，请联系管理员"),
    502: (502, "TMS 登录服务暂时不可用，请稍后重试"),
}
SKIP_DEFAULT_PASSWORD_AUTH_ENV = "ASTRBOT_DASHBOARD_SKIP_DEFAULT_PASSWORD_AUTH"
SKIP_DEFAULT_PASSWORD_AUTH_ENV_OLD = "DASHBOARD_SKIP_DEFAULT_PASSWORD_AUTH"
LOCAL_DASHBOARD_HOSTS = {"127.0.0.1", "localhost", "::1"}
DEFAULT_PASSWORD_LOGIN_FAILURE_MESSAGE = (
    "Login failed. If this is your first time using HaulBot, the old default "
    "astrbot password has been replaced by a random strong password printed in "
    "the startup logs. Check the initial password in the logs and try again.\n\n"
    "登录失败。如果您是初次使用，旧版默认 astrbot 密码已改为启动日志中输出的"
    "随机强密码。请使用日志中提供的的初始密码来登录。"
)
MD5_PASSWORD_LOGIN_FAILURE_MESSAGE = (
    "Incorrect username or password. If you cannot log in after upgrading "
    "HaulBot even though the password is correct, reset the password and try "
    "again.\n\n"
    "用户名或密码错误。如果你在升级 HaulBot 后遇到了密码正确但无法登录的情况，"
    "请重置密码后再试。"
)
TOTP_TRUSTED_DEVICE_COOKIE_NAME = _TOTP_TRUSTED_DEVICE_COOKIE_NAME
TOTP_TRUSTED_DEVICE_MAX_AGE = _TOTP_TRUSTED_DEVICE_MAX_AGE


def _source_run_override(name: str) -> str | None:
    """Read a base-URL override; packaged desktop builds always use production."""
    if os.environ.get("ASTRBOT_DESKTOP_CLIENT") or is_frozen_runtime():
        return None
    return os.environ.get(name, "").strip().rstrip("/") or None


def tms_base_url() -> str:
    return _source_run_override(TMS_BASE_URL_ENV) or TMS_API_BASE_URL


def data_base_url() -> str:
    return _source_run_override(DATA_BASE_URL_ENV) or DATA_API_BASE_URL


def _tms_owner(user_id: str) -> str:
    return fingerprint("tms", tms_base_url(), data_base_url(), user_id)


def is_environment_overridden() -> bool:
    return any(
        _source_run_override(name) for name in (TMS_BASE_URL_ENV, DATA_BASE_URL_ENV)
    )


def is_local_login_enabled(config) -> bool:
    return config.get("dashboard", {}).get("local_login_enable") is True


def is_dashboard_session_allowed(payload: dict, config) -> bool:
    """Admit TMS sessions, and local sessions only while the emergency switch is on."""
    auth_source = payload.get("auth_source", "password")
    if auth_source == "tms":
        return True
    return auth_source == "password" and is_local_login_enabled(config)


def _mask_account(account: str) -> str:
    return f"{account[:2]}***"


def _json_dict(response: httpx.Response) -> dict | None:
    try:
        body = response.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


@dataclass
class AuthServiceResult:
    status: str = "ok"
    data: dict | None = None
    message: str | None = None
    status_code: int = 200
    jwt_token: str | None = None
    trusted_device_token: str | None = None


class AuthService:
    def __init__(
        self,
        db: BaseDatabase,
        config: AstrBotConfig,
        *,
        demo_mode: bool = DEMO_MODE,
        tms_provider_store: TmsProviderStore | None = None,
        memory_identity: MemoryIdentityStore | None = None,
        tms_mcp: TmsMCPManager | None = None,
    ) -> None:
        self.db = db
        self.config = config
        self.demo_mode = demo_mode
        self.tms_provider_store = tms_provider_store
        self.memory_identity = memory_identity
        self.tms_mcp = tms_mcp
        self._identity_lock = asyncio.Lock()
        self._identity_generation = 0
        self._session: TmsSession | None = None
        self._feishu_session: tuple | None = None
        self.attention: Attention | None = None

    def _owner_turn(self, claims: dict, session: tuple, generation: int) -> _FeishuTurn:
        if claims.get("auth_source") == "tms":
            owner = _tms_owner(claims["tms_user_id"])
        else:
            owner = fingerprint("local", claims["username"])
        turn = _FeishuTurn(self, session, generation, owner=owner)
        if self.attention and turn.current():
            self.attention.login = turn
        return turn

    async def feishu_turn(self, verified_claims: dict):
        """Capture a route-verified JWT without passing claims to the Agent."""
        generation = self._identity_generation
        session = (
            verified_claims.get("sid"),
            verified_claims.get("username"),
            verified_claims.get("exp"),
        )
        if (
            not session[0]
            or not isinstance(session[2], (int, float))
            or session[2] <= time.time()
        ):
            return None
        if self._feishu_session is None:
            # A restarted Core has no in-memory login. Never revive a revoked one.
            if generation or session[1] != self.config["dashboard"]["username"]:
                return None
            snapshot = await sp.global_get(TMS_ACCOUNT_SNAPSHOT_KEY, None)
            if verified_claims.get("auth_source") == "tms":
                user_id = verified_claims.get("tms_user_id")
                if (
                    not user_id
                    or not isinstance(snapshot, dict)
                    or snapshot.get("userId") != user_id
                ):
                    return None
            elif snapshot is not None or not is_local_login_enabled(self.config):
                return None
        turn = self._owner_turn(verified_claims, session, generation)
        return turn if turn.current() else None

    def _activate_feishu_session(self, token: str) -> None:
        claims = jwt.decode(
            token, self.config["dashboard"]["jwt_secret"], algorithms=["HS256"]
        )
        self._feishu_session = (claims["sid"], claims["username"], claims["exp"])
        self._owner_turn(claims, self._feishu_session, self._identity_generation)

    async def setup_status(self) -> AuthServiceResult:
        return AuthServiceResult(
            data={
                "setup_required": await self.is_setup_required(),
                "skip_default_password_auth": self.can_skip_default_password_auth(),
                "password_upgrade_required": not await is_password_storage_upgraded(
                    self.db,
                    self.config,
                ),
                "local_login_enabled": is_local_login_enabled(self.config),
                "environment_overridden": is_environment_overridden(),
            }
        )

    async def totp_setup(self, post_data: object) -> AuthServiceResult:
        if isinstance(post_data, dict) and post_data.get("secret"):
            secret = post_data["secret"]
            code = post_data.get("code")
            if not isinstance(secret, str) or not secret.strip():
                return self.error("Invalid request payload")

            if not isinstance(code, str) or not code.strip():
                return self.error("TOTP 验证码是必需的")
            if not await consume_totp_code(secret, code):
                return self.error("TOTP 验证码无效")

            if is_totp_enabled(self.config) and not consume_rotation_verified():
                return self.error("需要先验证当前 TOTP")

            set_pending_totp_secret(secret)
            recovery_code, recovery_code_hash = generate_recovery_code()
            return AuthServiceResult(
                data={
                    "recovery_code": recovery_code,
                    "recovery_code_hash": recovery_code_hash,
                },
                message="TOTP verified",
            )

        if is_totp_enabled(self.config):
            if not isinstance(post_data, dict):
                return self.error("Invalid request payload")

            set_rotation_verified(False)

            code = post_data.get("code")
            if isinstance(code, str) and code.strip():
                if await consume_configured_totp_code(self.config, code):
                    set_rotation_verified(True)
                    return AuthServiceResult(data={"secret": pyotp.random_base32()})
                return self.error("当前 TOTP 验证码无效")

            return self.error("需要提供 TOTP 验证码或新密钥")

        return AuthServiceResult(data={"secret": pyotp.random_base32()})

    async def totp_recovery(self) -> AuthServiceResult:
        recovery_code, recovery_code_hash = generate_recovery_code()
        return AuthServiceResult(
            data={
                "recovery_code": recovery_code,
                "recovery_code_hash": recovery_code_hash,
            }
        )

    async def setup(self, post_data: object) -> AuthServiceResult:
        if not self.can_skip_default_password_auth():
            return self.error("Setup without password is not enabled")
        if not await self.is_setup_required():
            return self.error("Setup is not required")

        return await self.complete_setup(post_data)

    async def setup_authenticated(
        self,
        post_data: object,
        authenticated_username,
    ) -> AuthServiceResult:
        if not await self.is_setup_required():
            return self.error("Setup is not required")
        if not isinstance(authenticated_username, str):
            return self.error("未授权")

        return await self.complete_setup(post_data)

    async def complete_setup(self, post_data: object) -> AuthServiceResult:
        if not isinstance(post_data, dict):
            return self.error("Invalid request payload")

        new_username = post_data.get("username")
        new_password = post_data.get("password")
        confirm_password = post_data.get("confirm_password")
        if not isinstance(new_username, str) or len(new_username.strip()) < 3:
            return self.error("用户名长度至少3位")
        if not isinstance(new_password, str):
            return self.error("新密码无效")
        if not isinstance(confirm_password, str) or confirm_password != new_password:
            return self.error("两次输入的新密码不一致")

        try:
            validate_dashboard_password(new_password)
        except ValueError as exc:
            return self.error(str(exc))

        # Only a newly created configuration opts in; upgrades default to false.
        onboarding_required = self.config["dashboard"].get("onboarding_pending") is True
        onboarding_required = onboarding_required and not any(
            self.config.get(key) for key in ("platform", "provider", "provider_sources")
        )
        username = new_username.strip()
        self.config["dashboard"]["username"] = username
        set_dashboard_password_hashes(self.config, new_password)
        await set_password_storage_upgraded(self.db, self.config, True)
        await set_password_change_required(self.db, self.config, False)
        self.config["dashboard"]["onboarding_pending"] = False
        self.config.save_config()

        token = self.generate_jwt(username)
        return AuthServiceResult(
            data={
                "token": token,
                "username": username,
                "change_pwd_hint": False,
                "md5_pwd_hint": False,
                "password_upgrade_required": False,
                "onboarding_required": onboarding_required,
            },
            message="Setup completed successfully",
            jwt_token=token,
        )

    async def login(
        self,
        post_data: object,
        *,
        trusted_device_cookie_token: str,
    ) -> AuthServiceResult:
        self._feishu_session = None
        self._identity_generation += 1
        generation = self._identity_generation
        async with self._identity_lock:
            if generation != self._identity_generation:
                return self.error("登录已失效，请重新登录", status_code=401)
            await self._clear_session(revoke=True)
            if generation != self._identity_generation:
                return self.error("登录已失效，请重新登录", status_code=401)
        source = (
            (post_data.get("source") or "tms") if isinstance(post_data, dict) else "tms"
        )
        if source == "tms":
            result = await self._login_tms(post_data, generation=generation)
            if generation != self._identity_generation:
                return self.error("登录已失效，请重新登录", status_code=401)
            if result.jwt_token:
                self._activate_feishu_session(result.jwt_token)
            return result
        if source != "local":
            return self.error("Invalid request payload")
        if not is_local_login_enabled(self.config):
            return self.error("本地账号登录未开启", status_code=403)

        username = self.config["dashboard"]["username"]
        storage_upgraded = await is_password_storage_upgraded(self.db, self.config)
        password = get_dashboard_password_hash(self.config, upgraded=storage_upgraded)

        req_username = (
            post_data.get("username") if isinstance(post_data, dict) else None
        )
        req_password = (
            post_data.get("password") if isinstance(post_data, dict) else None
        )
        totp_code = post_data.get("code") if isinstance(post_data, dict) else None
        trust_device_flag = (
            post_data.get("trust_device_flag") is True
            if isinstance(post_data, dict)
            else False
        )
        if not isinstance(req_username, str) or not isinstance(req_password, str):
            return self.error("Invalid request payload")

        login_verified = req_username == username and verify_dashboard_password(
            password,
            req_password,
        )

        if not login_verified:
            await asyncio.sleep(3)
            if req_password == DEFAULT_DASHBOARD_PASSWORD:
                return self.error(DEFAULT_PASSWORD_LOGIN_FAILURE_MESSAGE)
            if is_md5_dashboard_password(password):
                return self.error(MD5_PASSWORD_LOGIN_FAILURE_MESSAGE)
            return self.error("用户名或密码错误", status_code=401)

        totp_verified = False

        if is_totp_enabled(self.config):
            if not await is_totp_trusted_device_valid(
                self.config,
                self.db,
                trusted_device_cookie_token,
            ):
                if not isinstance(totp_code, str) or not totp_code.strip():
                    return self.error(
                        "需要 TOTP 验证",
                        data={"totp_required": True},
                        status_code=401,
                    )
                verified_type = await verify_configured_2fa_code(
                    self.config,
                    totp_code,
                    allow_recovery=True,
                )
                if verified_type is TwoFactorCodeType.TOTP:
                    totp_verified = True
                elif verified_type is TwoFactorCodeType.RECOVERY:
                    self.config["dashboard"]["totp"] = {
                        "enable": False,
                        "secret": "",
                        "recovery_code_hash": "",
                    }
                    await revoke_user_trusted_devices(self.db)
                    self.config.save_config()
                elif len(totp_code) == 6 and totp_code.isdigit():
                    return self.error("TOTP 验证码无效", status_code=401)
                else:
                    return self.error("恢复码无效", status_code=401)

        change_pwd_hint = False
        md5_pwd_hint = is_md5_dashboard_password(password)
        password_change_required = await is_password_change_required(
            self.db,
            self.config,
        )
        if (
            storage_upgraded
            and is_default_dashboard_password(password)
            and not self.demo_mode
        ):
            change_pwd_hint = True
            md5_pwd_hint = True
            logger.warning("为了保证安全，请尽快修改默认密码。")
        if password_change_required and not self.demo_mode:
            change_pwd_hint = True
        token = self.generate_jwt(username)
        result = AuthServiceResult(
            data={
                "token": token,
                "username": username,
                "change_pwd_hint": change_pwd_hint,
                "md5_pwd_hint": md5_pwd_hint,
                "password_upgrade_required": not storage_upgraded,
            },
            jwt_token=token,
        )

        if totp_verified and trust_device_flag:
            result.trusted_device_token = await issue_totp_trusted_device(
                self.config,
                self.db,
            )
        if generation != self._identity_generation:
            return self.error("登录已失效，请重新登录", status_code=401)
        self._activate_feishu_session(token)
        return result

    async def _login_tms(
        self, post_data: object, *, generation: int
    ) -> AuthServiceResult:
        account = post_data.get("username") if isinstance(post_data, dict) else None
        password = post_data.get("password") if isinstance(post_data, dict) else None
        if (
            not isinstance(account, str)
            or not isinstance(password, str)
            or not account.strip()
            or not password
            or len(account.strip()) > TMS_ACCOUNT_MAX_LENGTH
            or len(password) > TMS_PASSWORD_MAX_LENGTH
        ):
            return self.error(TMS_INVALID_INPUT_MESSAGE, status_code=400)
        account = account.strip()
        started_at = time.monotonic()

        def fail(
            message: str,
            status_code: int,
            *,
            http_status: int | None = None,
            body: dict | None = None,
            error_type: str | None = None,
        ) -> AuthServiceResult:
            # Upstream bodies may contain credentials, including on failures.
            logger.warning(
                "TMS login failed: account=%s http_status=%s error=%s elapsed_ms=%d",
                _mask_account(account),
                http_status,
                error_type,
                int((time.monotonic() - started_at) * 1000),
            )
            return self.error(message, status_code=status_code)

        try:
            async with httpx.AsyncClient(timeout=TMS_REQUEST_TIMEOUT_SECONDS) as client:
                token_response = await client.post(
                    f"{tms_base_url()}/admin/auth/password-token",
                    json={
                        "account": account,
                        "password": password,
                        "includeMcpToken": True,
                    },
                )
                token_received_at = time.monotonic()
                token_body = _json_dict(token_response)
                if token_response.status_code != 200 or token_body is None:
                    return fail(
                        TMS_UNREACHABLE_MESSAGE,
                        502,
                        http_status=token_response.status_code,
                    )
                access_token = token_body.get("accessToken")
                if not isinstance(access_token, str) or not access_token:
                    status_code, message = TMS_PASSWORD_TOKEN_ERRORS.get(
                        token_body.get("code"),
                        (502, TMS_UNREACHABLE_MESSAGE),
                    )
                    if status_code == 401:
                        await asyncio.sleep(3)
                    return fail(message, status_code, http_status=200, body=token_body)

                secret = token_body.get("sessionToken")
                try:
                    expires = session_expiry(token_body)
                except ValueError:
                    return fail(TMS_UNREACHABLE_MESSAGE, 502)
                if not isinstance(secret, str) or not secret.strip():
                    return fail(TMS_UNREACHABLE_MESSAGE, 502)
                user_response = await client.get(
                    f"{tms_base_url()}/internal/auth/current-user",
                    headers={"Authorization": f"Bearer {access_token}"},
                )
                user = self._current_user(user_response)
                bootstrap = None
                if (
                    isinstance(user, dict)
                    and HAULBOT_USE_PERMISSION in user["permissions"]
                    and (
                        self.tms_provider_store is not None
                        or self.memory_identity is not None
                    )
                ):
                    bootstrap = await self._fetch_bootstrap(
                        client, access_token, user["userId"]
                    )
        except httpx.HTTPError as exc:
            return fail(TMS_UNREACHABLE_MESSAGE, 502, error_type=type(exc).__name__)

        if user_response.status_code == 401:
            return fail("该账号已在 TMS 停用，请联系管理员", 403, http_status=401)
        user_body = _json_dict(user_response)
        if user is None:
            return fail(
                TMS_UNREACHABLE_MESSAGE,
                502,
                http_status=user_response.status_code,
                body=user_body,
            )
        if HAULBOT_USE_PERMISSION not in user["permissions"]:
            return fail(
                "该 TMS 账号未开通 HaulBot 使用权限",
                403,
                http_status=200,
                body=user_body,
            )

        login_at = datetime.datetime.now(datetime.UTC)
        tms_user = {
            "account": account,
            "userId": user["userId"],
            "userType": user.get("userType"),
            "username": user.get("username"),
            "permissions": user["permissions"],
            "login_at": login_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        async with self._identity_lock:
            if generation != self._identity_generation:
                return self.error("登录已失效，请重新登录", status_code=401)
            local_data = {}
            if root := managed_root():
                try:
                    local_data = await asyncio.to_thread(
                        select_local_account, root / "data", _tms_owner(user["userId"])
                    )
                except (OSError, ValueError):
                    await self._revoke_session(secret)
                    return self.error(
                        "无法核对本机数据归属，请联系管理员检查本机数据目录。",
                        status_code=503,
                    )
                if "account_switch_id" in local_data:
                    await self._revoke_session(secret)
                    return self.error(
                        "本机已有其他账号数据，请在 HaulBot 桌面端确认切换。",
                        data=local_data,
                        status_code=409,
                    )
            provider_notice = await self._apply_bootstrap(user["userId"], bootstrap)
            await self._apply_memory(user["userId"], bootstrap)
            username = self.config["dashboard"]["username"]
            sid = uuid.uuid4().hex
            session = TmsSession(
                sid,
                tms_user,
                self._credential_key(user["userId"], sid),
                secret,
                expires,
            )
            if TmsMCPManager.valid_grant(access_token, token_body.get("expiresIn")):
                session.access_token = access_token
                session.access_deadline = token_received_at + token_body["expiresIn"]
            await asyncio.to_thread(credential, session.key, "save", secret)
            await sp.global_put(TMS_ACCOUNT_SNAPSHOT_KEY, session.snapshot())
            if generation != self._identity_generation:
                return self.error("登录已失效，请重新登录", status_code=401)
            self._activate(session, token_body, token_received_at)
            token = self._session_jwt(session)
        return AuthServiceResult(
            data={
                "token": token,
                "username": username,
                "tms_user": tms_user,
                **local_data,
                **provider_notice,
                "change_pwd_hint": False,
                "md5_pwd_hint": False,
                "password_upgrade_required": False,
            },
            jwt_token=token,
        )

    @staticmethod
    def _current_user(response: httpx.Response) -> dict | None:
        body = _json_dict(response)
        user = body.get("data") if body else None
        if (
            response.status_code != 200
            or body is None
            or body.get("code") != 0
            or not isinstance(user, dict)
            or not isinstance(user.get("userId"), str)
            or not user["userId"]
            or not isinstance(user.get("permissions"), list)
        ):
            return None
        return user

    @staticmethod
    async def _fetch_bootstrap(
        client: httpx.AsyncClient, access_token: str, user_id: str
    ) -> dict | None:
        """Fetch this account's bootstrap; None means it could not be trusted."""
        started_at = time.monotonic()
        error_type = None
        status_code = None
        body = None
        try:
            response = await client.get(
                f"{data_base_url()}/haulbot/bootstrap",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            status_code = response.status_code
            body = _json_dict(response) if status_code == 200 else None
        except httpx.HTTPError as exc:
            error_type = type(exc).__name__
        # A bootstrap issued for another account must never be applied.
        valid = (
            body is not None
            and body.get("userId") == user_id
            and isinstance(body.get("modelProvider"), dict)
        )
        logger.info(
            "HaulBot bootstrap: http_status=%s valid=%s error=%s elapsed_ms=%d",
            status_code,
            valid,
            error_type,
            int((time.monotonic() - started_at) * 1000),
        )
        return body if valid else None

    async def _apply_bootstrap(self, user_id: str, bootstrap: dict | None) -> dict:
        """Install or remove the TMS provider and describe the outcome for the UI."""
        store = self.tms_provider_store
        if store is None:
            return {}
        section = bootstrap["modelProvider"] if bootstrap else None
        if section is not None and section.get("available") is False:
            await store.unload()
            return {
                "provider_notice": "no_config",
                "provider_reason": section.get("reason"),
            }
        record = (
            parse_model_provider(user_id, section)
            if section is not None and section.get("available") is True
            else None
        )
        if record is not None:
            await store.apply(record)
            return {"provider_notice": None}
        saved = await store.saved()
        if saved is not None and saved.get("userId") == user_id:
            return {"provider_notice": "stale"}
        await store.unload()
        return {"provider_notice": "fetch_failed"}

    async def _apply_memory(self, user_id: str, bootstrap: dict | None) -> None:
        """Store the account's memory identity; its failure never blocks login."""
        store = self.memory_identity
        if store is None:
            return
        section = bootstrap.get("memory") if bootstrap else None
        if isinstance(section, dict) and section.get("available") is False:
            logger.info("HaulBot memory unavailable: reason=%s", section.get("reason"))
            await store.clear()
            return
        record = parse_memory_identity(user_id, section)
        if record is not None:
            await store.apply(record)
            return
        saved = await store.saved()
        if saved is None or saved.get("userId") != user_id:
            await store.clear()

    def _provider_status(self) -> dict:
        store = self.tms_provider_store
        return {"tms_provider": store.status()} if store is not None else {}

    @staticmethod
    def _credential_scope(user_id: str) -> str:
        scope = (tms_base_url(), data_base_url(), TMS_MCP_BASE_URL, user_id)
        return hashlib.sha256(repr(scope).encode()).hexdigest() + "-"

    def _credential_key(self, user_id: str, sid: str) -> str:
        return (
            self._credential_scope(user_id) + hashlib.sha256(sid.encode()).hexdigest()
        )

    def _session_jwt(self, session: TmsSession) -> str:
        return self.generate_jwt(
            self.config["dashboard"]["username"],
            extra_claims={
                "auth_source": "tms",
                "tms_user_id": session.user["userId"],
                "sid": session.sid,
                "exp": session.expires,
            },
        )

    def _schedule_expiry(self, session: TmsSession) -> None:
        async def expire() -> None:
            await asyncio.sleep(session.expires - time.time())
            if self._session is session:
                await self.logout(revoke=False)

        if session.expiry_task:
            session.expiry_task.cancel()
        session.expiry_task = asyncio.create_task(expire(), name="tms-session:expiry")

    def _activate(self, session: TmsSession, grants: dict, received_at: float) -> None:
        self._session = session
        generation = self._identity_generation

        def valid() -> bool:
            return (
                generation == self._identity_generation
                and self._session is session
                and time.time() < session.expires
            )

        async def refresh_mcp() -> tuple[str, float]:
            body = await self._refresh(session, "MCP")
            return body["mcpAccessToken"], body["mcpExpiresIn"]

        self._schedule_expiry(session)
        if self.tms_mcp is not None:
            self.tms_mcp.start(
                self.tms_mcp.generation,
                grants.get("mcpAccessToken"),
                grants.get("mcpExpiresIn"),
                received_at,
                TMS_MCP_BASE_URL or data_base_url(),
                refresh=refresh_mcp,
                session_valid=valid,
            )

    def is_current_session(self, payload: dict) -> bool:
        session = self._session
        return (
            session is not None
            and payload.get("sid") == session.sid
            and payload.get("tms_user_id") == session.user["userId"]
            and time.time() < session.expires
        )

    async def validate_session(self, payload: dict) -> bool:
        if payload.get("auth_source") != "tms":
            return is_dashboard_session_allowed(payload, self.config)
        if self._session or self._identity_generation:
            return self.is_current_session(payload)
        sid, user_id = payload.get("sid"), payload.get("tms_user_id")
        if not sid or not user_id:
            return False
        key = self._credential_key(user_id, sid)
        snapshot = await sp.global_get(TMS_ACCOUNT_SNAPSHOT_KEY, None)
        if (
            not isinstance(snapshot, dict)
            or snapshot.get("_credential") != key
            or snapshot.get("userId") != user_id
        ):
            return False
        async with self._identity_lock:
            if self._session or self._identity_generation:
                return self.is_current_session(payload)
            user = dict(snapshot)
            del user["_credential"]
            try:
                expires = int(
                    datetime.datetime.fromisoformat(user["expires_at"]).timestamp()
                )
            except (KeyError, TypeError, ValueError):
                return False
            if expires <= time.time():
                return False
            secret = await asyncio.to_thread(credential, key, "load")
            if not secret or self._identity_generation:
                return False
            self._activate(
                TmsSession(sid, user, key, secret, expires), {}, time.monotonic()
            )
            if self.tms_mcp is not None:
                await self.tms_mcp.ensure_ready()
            return True

    async def _refresh(self, session: TmsSession, target: str) -> dict:
        if self._session is not session or session.expires <= time.time():
            raise PermissionError
        if target not in session.pending:
            task = asyncio.create_task(self._request_refresh(session, target))
            session.pending[target] = task

            def finished(done: asyncio.Task) -> None:
                session.pending.pop(target, None)
                if not done.cancelled():
                    done.exception()  # The last waiter may have disconnected.

            task.add_done_callback(finished)
        try:
            return await asyncio.shield(session.pending[target])
        except asyncio.CancelledError:
            if self._session is not session:
                raise PermissionError from None
            raise

    async def _request_refresh(self, session: TmsSession, target: str) -> dict:
        request = {"sessionToken": session.secret}
        if target:
            request["target"] = target
        async with httpx.AsyncClient(timeout=TMS_REQUEST_TIMEOUT_SECONDS) as client:
            response = await client.post(
                f"{tms_base_url()}/admin/auth/session/refresh", json=request
            )
        if self._session is not session or time.time() >= session.expires:
            raise PermissionError
        body = _json_dict(response) or {}
        if response.status_code in (401, 403) or body.get("code") in (401, 403):
            await self.logout(revoke=False)
            raise PermissionError
        if response.status_code != 200 or body.get("code", 0) != 0:
            raise ValueError("TMS refresh unavailable")
        if target:
            token, seconds = (
                (body.get("mcpAccessToken"), body.get("mcpExpiresIn"))
                if target == "MCP"
                else (body.get("accessToken"), body.get("expiresIn"))
            )
            if not TmsMCPManager.valid_grant(token, seconds):
                raise ValueError("Invalid TMS grant")
            if target == "TMS":
                session.access_token = token
                session.access_deadline = time.monotonic() + seconds
        else:
            expires = session_expiry(body)
            async with self._identity_lock:
                if self._session is not session:
                    raise PermissionError
                session.expires = expires
                self._schedule_expiry(session)
                await sp.global_put(TMS_ACCOUNT_SNAPSHOT_KEY, session.snapshot())
        return body

    async def tms_access_token(self, payload: dict) -> str:
        session = self._session
        if not session or not self.is_current_session(payload):
            raise PermissionError
        if session.access_deadline <= time.monotonic():
            await self._refresh(session, "TMS")
        if not self.is_current_session(payload):
            raise PermissionError
        return session.access_token

    async def renew_session(self, payload: dict) -> AuthServiceResult:
        session = self._session
        if session and self.is_current_session(payload):
            try:
                await self._refresh(session, "")
            except PermissionError:
                pass
            except (ValueError, httpx.HTTPError):
                if self.is_current_session(payload):
                    return self.error(TMS_UNREACHABLE_MESSAGE, status_code=502)
            else:
                if self.tms_mcp and self.is_current_session(payload):
                    await self.tms_mcp.ensure_ready()
                if self.is_current_session(payload):
                    payload["exp"] = session.expires
                    token = self._session_jwt(session)
                    self._activate_feishu_session(token)
                    return AuthServiceResult(
                        jwt_token=token, data={"expires_at": session.user["expires_at"]}
                    )
        return self.error("登录已失效，请重新登录", status_code=401)

    async def account_info(self, payload: dict) -> AuthServiceResult:
        if payload.get("auth_source") != "tms":
            return AuthServiceResult(
                data={
                    "source": "local",
                    "username": payload.get("username"),
                    **self._provider_status(),
                }
            )
        if not await self.validate_session(payload):
            return self.error("登录已失效，请重新登录", status_code=401)
        return AuthServiceResult(
            data={
                "source": "tms",
                "tms_user": dict(self._session.user),
                **self._provider_status(),
            }
        )

    async def _clear_session(self, *, revoke: bool) -> None:
        session, self._session = self._session, None
        if session:
            key, secret = session.key, session.secret
            session.stop()
        else:
            snapshot = await sp.global_get(TMS_ACCOUNT_SNAPSHOT_KEY, None)
            key = snapshot.get("_credential") if isinstance(snapshot, dict) else None
            if not isinstance(key, str) or not key.startswith(
                self._credential_scope(snapshot.get("userId"))
            ):
                key = None
            secret = None
        if self.tms_mcp is not None:
            await self.tms_mcp.clear()
        await sp.global_remove(TMS_ACCOUNT_SNAPSHOT_KEY)
        if not key:
            return
        if not session and revoke:
            secret = await asyncio.to_thread(credential, key, "load")
        try:
            await asyncio.to_thread(credential, key, "delete")
        except RuntimeError:
            logger.warning("TMS credential removal unavailable")
            if managed_root():
                # Keep only the opaque reference for reset, never a restorable session.
                pending = await sp.global_get(TMS_PENDING_REMOVAL, [])
                await sp.global_put(TMS_PENDING_REMOVAL, [*pending, key])
        if revoke and secret:
            await self._revoke_session(secret)

    @staticmethod
    async def _revoke_session(secret: str) -> None:
        try:
            async with httpx.AsyncClient(timeout=TMS_REQUEST_TIMEOUT_SECONDS) as client:
                response = await client.post(
                    f"{tms_base_url()}/admin/auth/session/logout",
                    json={"sessionToken": secret},
                )
            if response.status_code == 204:
                return
        except httpx.HTTPError:
            pass
        logger.warning("Local logout completed, TMS revocation unconfirmed")

    async def logout(self, payload: dict | None = None, *, revoke: bool = True) -> bool:
        if (
            payload
            and (self._session or payload.get("auth_source") == "tms")
            and not self.is_current_session(payload)
        ):
            return False
        self._feishu_session = None
        self._identity_generation += 1
        generation = self._identity_generation
        async with self._identity_lock:
            await self._clear_session(revoke=revoke)
            if self.tms_provider_store is not None:
                await self.tms_provider_store.unload()
            if self.memory_identity is not None:
                await self.memory_identity.clear()
        return generation == self._identity_generation

    async def edit_account(self, post_data: object) -> AuthServiceResult:
        if self.demo_mode:
            return self.error("You are not permitted to do this operation in demo mode")
        if not is_local_login_enabled(self.config):
            return self.error("本地账号登录未开启", status_code=403)

        storage_upgraded = await is_password_storage_upgraded(self.db, self.config)
        password = get_dashboard_password_hash(self.config, upgraded=storage_upgraded)
        if not isinstance(post_data, dict):
            return self.error("Invalid request payload")

        req_password = post_data.get("password")
        if not isinstance(req_password, str):
            return self.error("Invalid request payload")

        if not verify_dashboard_password(password, req_password):
            return self.error("原密码错误")

        new_pwd = post_data.get("new_password", None)
        new_username = post_data.get("new_username", None)
        password_change_required = await is_password_change_required(
            self.db,
            self.config,
        )
        if (not storage_upgraded or password_change_required) and not new_pwd:
            return self.error("请设置新密码以完成安全升级")
        if not new_pwd and not new_username:
            return self.error("新用户名和新密码不能同时为空")

        username_to_save = None
        if new_username is not None and new_username != "":
            if not isinstance(new_username, str) or len(new_username.strip()) < 3:
                return self.error("用户名长度至少3位")
            username_to_save = new_username.strip()

        if new_pwd:
            if not isinstance(new_pwd, str):
                return self.error("新密码无效")
            confirm_pwd = post_data.get("confirm_password", None)
            if not isinstance(confirm_pwd, str) or confirm_pwd != new_pwd:
                return self.error("两次输入的新密码不一致")
            try:
                validate_dashboard_password(new_pwd)
            except ValueError as exc:
                return self.error(str(exc))
            set_dashboard_password_hashes(self.config, new_pwd)
            await set_password_storage_upgraded(self.db, self.config, True)
            await set_password_change_required(self.db, self.config, False)
            if is_totp_enabled(self.config):
                await revoke_user_trusted_devices(self.db)
        if username_to_save:
            self.config["dashboard"]["username"] = username_to_save

        self.config.save_config()

        return AuthServiceResult(message="Updated account successfully")

    def generate_jwt(self, username: str, *, extra_claims: dict | None = None):
        payload = {
            "sid": uuid.uuid4().hex,
            "username": username,
            "exp": datetime.datetime.now(datetime.UTC)
            + datetime.timedelta(days=DASHBOARD_SESSION_DAYS),
            **(extra_claims or {}),
        }
        jwt_token = self.config["dashboard"].get("jwt_secret", None)
        if not jwt_token:
            raise ValueError("JWT secret is not set in the cmd_config.")
        return jwt.encode(payload, jwt_token, algorithm="HS256")

    async def is_setup_required(self) -> bool:
        if self.demo_mode or not is_local_login_enabled(self.config):
            return False

        dashboard_config = self.config["dashboard"]
        password_change_required = await is_password_change_required(
            self.db,
            self.config,
        )
        if password_change_required:
            return True

        storage_upgraded = await is_password_storage_upgraded(self.db, self.config)
        if not storage_upgraded:
            return False

        return is_default_dashboard_password(
            dashboard_config.get("pbkdf2_password", "")
        )

    def can_skip_default_password_auth(self) -> bool:
        if not self.env_flag_enabled(SKIP_DEFAULT_PASSWORD_AUTH_ENV):
            return False
        host = (
            os.environ.get("DASHBOARD_HOST")
            or os.environ.get("ASTRBOT_DASHBOARD_HOST")
            or self.config["dashboard"].get("host", "")
        )
        return str(host).strip().lower() in LOCAL_DASHBOARD_HOSTS

    @staticmethod
    def env_flag_enabled(name: str) -> bool:
        value = os.environ.get(name)
        if value is None and name == SKIP_DEFAULT_PASSWORD_AUTH_ENV:
            value = os.environ.get(SKIP_DEFAULT_PASSWORD_AUTH_ENV_OLD)
        return str(value or "").strip().lower() in {"1", "true", "yes", "on"}

    @staticmethod
    def error(
        message: str,
        *,
        data: dict | None = None,
        status_code: int = 200,
    ) -> AuthServiceResult:
        return AuthServiceResult(
            status="error",
            data=data,
            message=message,
            status_code=status_code,
        )
