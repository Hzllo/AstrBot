"""One local employee account shared by independently routed bots."""

import asyncio
import json
import math
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlsplit

from astrbot.api import logger
from astrbot.core.platform.sources.lark.app_registration import (
    DEFAULT_FEISHU_OPEN_DOMAIN,
    LarkAppRegistration,
    poll_app_registration_once,
    request_app_registration,
)
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

from .worker_client import WorkerClient, WorkerError

if TYPE_CHECKING:
    from astrbot.core.attention import Attention
    from astrbot.core.pipeline.waking_check.stage import _ExternalAdminTurn
    from astrbot.core.platform.astr_message_event import AstrMessageEvent, _FeishuTurn

REPLY_MODES = ("smart", "off", "auto")
DEFAULT_REPLY_DELAY_SECONDS = 60


def bot_route(config: dict, *, require_targets: bool = True) -> dict:
    """Validate the transport targets owned by one logical bot.

    Args:
        config: Bot configuration without account credentials.
        require_targets: Whether an enabled bot must select a target.

    Returns:
        The worker's immutable bot ID and selected target IDs.

    Raises:
        ValueError: A bot identifier or selected target is invalid.
    """
    bot_id = config.get("id")
    if (
        not isinstance(bot_id, str)
        or not bot_id.strip()
        or len(bot_id) > 128
        or re.search(r"[:!\x00-\x1f\x7f]", bot_id)
    ):
        raise ValueError("A valid internal bot identifier is required.")
    name = config.get("name", "")
    if not isinstance(name, str):
        raise ValueError("Bot name must be a string.")
    if config.get("reply_mode", "smart") not in REPLY_MODES:
        raise ValueError("Invalid employee reply mode.")
    reply_delay_seconds = config.get(
        "reply_delay_seconds", DEFAULT_REPLY_DELAY_SECONDS
    )
    if (
        type(reply_delay_seconds) is not int
        or reply_delay_seconds < 0
    ):
        raise ValueError("Reply delay must be a non-negative number of seconds.")
    route = {
        "bot_id": bot_id,
        "reply_mode": config.get("reply_mode", "smart"),
        "reply_delay_seconds": reply_delay_seconds,
    }
    for key, pattern, output in (
        ("group_targets", r"oc_[\w-]+", "group_chat_ids"),
        ("private_targets", r"ou_[\w-]+", "private_user_ids"),
    ):
        targets = config.get(key, [])
        if not isinstance(targets, list) or len(targets) > 200:
            raise ValueError("Select at most 200 groups and private contacts.")
        ids = []
        for target in targets:
            if (
                not isinstance(target, dict)
                or not isinstance(target.get("id"), str)
                or not re.fullmatch(pattern, target["id"], flags=re.ASCII)
                or not isinstance(target.get("name"), str)
                or not target["name"].strip()
            ):
                raise ValueError("Select a group or contact from the search results.")
            if target["id"] in ids:
                raise ValueError("A group or contact cannot be selected twice.")
            ids.append(target["id"])
        route[output] = ids
    count = len(route["group_chat_ids"]) + len(route["private_user_ids"])
    if count > 200:
        raise ValueError("Select at most 200 groups and private contacts.")
    if require_targets and config.get("enable") is not False and not count:
        raise ValueError("Choose a group or private contact before enabling this bot.")
    return route


def normalize_bot_config(config: dict, saved_configs: list[dict]) -> dict:
    """Validate exclusive reply scopes before saving a logical employee bot.

    Args:
        config: Submitted bot configuration.
        saved_configs: All saved platform configurations, including this bot.

    Returns:
        The canonical bot configuration, containing only names and reply targets.

    Raises:
        ValueError: The configuration is malformed, overlapping or too large.
    """
    if not isinstance(config, dict) or config.get("type") != "feishu_employee":
        raise ValueError("A Feishu employee bot configuration is required.")
    if not isinstance(config.get("enable", True), bool):
        raise ValueError("The bot enable switch must be a boolean.")
    route = bot_route(config)
    enabled = config.get("enable") is not False
    target_count = len(route["group_chat_ids"]) + len(route["private_user_ids"])
    bot_count = int(enabled)
    for other in saved_configs:
        if (
            other.get("type") != "feishu_employee"
            or not other.get("enable")
            or other.get("id") == route["bot_id"]
        ):
            continue
        existing = bot_route(other, require_targets=False)
        bot_count += 1
        if enabled:
            for key in ("group_chat_ids", "private_user_ids"):
                if set(existing[key]).intersection(route[key]):
                    raise ValueError(
                        "This target is already assigned to bot "
                        f"{other.get('name') or other['id']}. "
                        "Choose a different group or private contact."
                    )
            target_count += len(existing["group_chat_ids"]) + len(
                existing["private_user_ids"]
            )
    if enabled and (bot_count > 100 or target_count > 200):
        raise ValueError("Use at most 100 active bots and 200 reply targets.")
    return {
        "type": "feishu_employee",
        "id": route["bot_id"],
        "name": config.get("name", "").strip(),
        "enable": enabled,
        "reply_mode": config.get("reply_mode", "smart"),
        "reply_delay_seconds": route["reply_delay_seconds"],
        **{
            key: [
                {"id": target["id"], "name": target["name"].strip()}
                for target in config.get(key, [])
            ]
            for key in ("group_targets", "private_targets")
        },
    }


def safe_status(value: dict) -> dict:
    """Expose account and authorization state, never CLI credential objects.

    Args:
        value: Internal employee state and optional public QR information.

    Returns:
        Whitelisted fields with only valid Feishu verification URLs.
    """
    account = value.get("account")
    authorization = value.get("authorization")
    safe_authorization = None
    if isinstance(authorization, dict):
        url = str(authorization.get("verification_url") or "")
        try:
            parsed = urlsplit(url)
            valid_url = (
                parsed.scheme == "https"
                and parsed.hostname in {"accounts.feishu.cn", "open.feishu.cn"}
                and not parsed.username
                and not parsed.password
                and parsed.port in {None, 443}
                and not parsed.fragment
            )
        except ValueError:
            valid_url = False
        expires = authorization.get("expires_in")
        if (
            valid_url
            and authorization.get("stage") in {"application", "employee"}
            and isinstance(expires, int)
            and not isinstance(expires, bool)
            and 0 < expires <= 3600
        ):
            safe_authorization = {
                "stage": authorization["stage"],
                "verification_url": url,
                "user_code": str(authorization.get("user_code") or "")[:256],
                "expires_in": expires,
            }
    return {
        "status": str(value.get("status", "unauthorized")),
        "app_ready": value.get("app_ready") is True,
        "account": {
            key: str(account.get(key, "")) for key in ("open_id", "tenant_key", "name")
        }
        if isinstance(account, dict)
        else None,
        "scope": [str(item) for item in value.get("scope", [])]
        if isinstance(value.get("scope"), list)
        else [],
        "missing_scopes": [
            item for item in value.get("missing_scopes", []) if isinstance(item, str)
        ]
        if isinstance(value.get("missing_scopes"), list)
        else [],
        "last_error": str(value.get("last_error") or "")[:500],
        "authorization": safe_authorization,
    }


class EmployeeConnection:
    """Own authorization and transport independently of logical bot names."""

    def __init__(self, platform_manager=None):
        self.platform_manager = platform_manager
        self.root = Path(get_astrbot_plugin_data_path()) / "haulbot_feishu_employee"
        self.data_dir = self.root / "account"
        self.profile = "haulbot-employee"
        self.employee_status = safe_status({})
        self.worker: WorkerClient | None = None
        self.adapters: dict[str, object] = {}
        self._attention: Attention | None = None
        self.unmentioned_groups: dict[tuple[str, str], set[str]] = {}
        self._detached: set[str] = set()
        self._shutting_down = False
        self._worker_task: asyncio.Task | None = None
        self._failure: WorkerError | None = None
        self._ready = asyncio.Event()
        self._start_lock = asyncio.Lock()
        self._routes_lock = asyncio.Lock()
        self._authorization_lock = asyncio.Lock()
        self._authorization: dict | None = None
        self._authorization_deadline = 0.0
        self._registration: LarkAppRegistration | None = None
        self._registration_poll_at = 0.0
        self._registration_interval = 0
        self._pending_app: dict | None = None
        self._replace_pending_app = False
        self._notifications: set[asyncio.Task] = set()
        self._closed = False

    @property
    def native_app_path(self) -> Path:
        return self.root / "native_app.json"

    def _save_native_app(self, app: dict) -> None:
        """Keep the scanned app for native Feishu bots; owner-only, never logged."""
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.native_app_path
        temporary = path.with_suffix(".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump({"app_id": app["app_id"], "app_secret": app["app_secret"]}, file)
        os.replace(temporary, path)

    def native_app_credentials(self) -> dict | None:
        """Return the connected app's credentials for native Feishu bots.

        The saved copy is cleared once the connection no longer uses that app
        (disconnected or bound to another app).

        Returns:
            ``{"app_id", "app_secret"}``, or None without a usable connection.
        """
        try:
            saved = json.loads(self.native_app_path.read_text(encoding="utf-8"))
            apps = json.loads(
                (self.data_dir / "cli" / "config.json").read_text(encoding="utf-8")
            ).get("apps")
        except FileNotFoundError:
            apps, saved = [], None
        except (OSError, ValueError, AttributeError):
            return None
        current = next(
            (
                app.get("appId")
                for app in apps or []
                if isinstance(app, dict) and app.get("name") == self.profile
            ),
            None,
        )
        if isinstance(saved, dict) and saved.get("app_id") == current:
            return {"app_id": saved["app_id"], "app_secret": saved.get("app_secret")}
        self.native_app_path.unlink(missing_ok=True)
        return None

    async def _reload_native_bots(self) -> None:
        """Restart native Feishu bots of the connection so they check the new app."""
        manager = self.platform_manager
        for config in tuple(getattr(manager, "platforms_config", ()) or ()):
            if config.get("type") == "lark" and config.get("feishu_connection"):
                try:
                    await manager.reload(config)
                except Exception as exc:
                    logger.warning(
                        "Feishu connection bot reload failed: bot=%s error=%s",
                        config.get("id"),
                        type(exc).__name__,
                    )

    async def ensure_started(self):
        """Start one owned worker, including before the first bot is saved.

        Raises:
            WorkerError: The connection is closed or could not start.
        """
        if self._closed:
            raise WorkerError("The employee connection is closed. Reload the plugin.")
        async with self._start_lock:
            if self._worker_task is None:
                self._worker_task = asyncio.create_task(self._run())
                self._worker_task.add_done_callback(
                    lambda task: task.exception() if not task.cancelled() else None
                )
        await asyncio.wait_for(self._ready.wait(), 15)
        if self._failure:
            raise self._failure
        if self.worker is None or self._closed:
            raise WorkerError(
                "The employee connection is unavailable. Reload the plugin."
            )

    async def refresh_rule_routes(self, attention: "Attention") -> None:
        """Derive the worker's intake groups from persisted rules before login."""
        from .reply_policy import RULE_SCOPE

        async with self._routes_lock:
            self._attention = attention
            rows = await attention.store.db.get_preferences(scope=RULE_SCOPE)
            groups: dict[tuple[str, str], set[str]] = {}
            for row in rows:
                if group := row.value.get("unmentioned_group"):
                    key = group["bot_id"], group["chat_id"]
                    groups.setdefault(key, set()).add(row.scope_id)
            self.unmentioned_groups = groups
            if self.worker:
                await self.worker.request(
                    "routes.configure", {"routes": self._active_routes()}
                )

    def accepts_unmentioned(self, bot_id: str, chat_id: str) -> bool:
        """Keep other logins' candidates out of Core, including its event log."""
        from .reply_policy import rule_scope

        if not self._attention or not (login := self._attention.current_login()):
            return False
        scope = rule_scope(
            login.owner, bot_id, self.employee_status["account"], chat_id
        )
        return scope in self.unmentioned_groups.get((bot_id, chat_id), ())

    def _active_routes(self):
        """Keep saved route ownership until its adapters finish startup.

        Returns:
            The configured active route snapshot, excluding explicitly stopped bots.
        """
        configs = {
            config["id"]: config
            for config in getattr(self.platform_manager, "platforms_config", [])
            if config.get("type") == "feishu_employee" and config.get("enable")
        }
        configs.update(
            {bot_id: adapter.config for bot_id, adapter in self.adapters.items()}
        )
        routes = []
        for bot_id, config in configs.items():
            if bot_id in self._detached:
                continue
            route = bot_route(config, require_targets=False)
            if route["reply_mode"] == "smart":
                groups = [
                    chat
                    for chat in route["group_chat_ids"]
                    if (bot_id, chat) in self.unmentioned_groups
                ]
                if groups:
                    route["unmentioned_group_ids"] = groups
            if route["group_chat_ids"] or route["private_user_ids"]:
                routes.append(route)
        return routes

    def _routes_ready(self):
        return bool(self.adapters) and all(
            route["bot_id"] in self.adapters for route in self._active_routes()
        )

    async def _run(self):
        """Run the worker using one saved account, never a bot-derived profile."""
        try:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            root = self.root.resolve()
            descriptor = self.root / "account.json"
            if descriptor.exists():
                saved = json.loads(descriptor.read_text())
            else:
                candidates = []
                for folder in self.root.iterdir():
                    config_path = folder / "cli" / "config.json"
                    if (
                        not folder.is_dir()
                        or folder.is_symlink()
                        or not config_path.is_file()
                        or not config_path.resolve().is_relative_to(root)
                    ):
                        continue
                    config = json.loads(config_path.read_text())
                    for app in config.get("apps", []):
                        if (
                            isinstance(app, dict)
                            and isinstance(app.get("name"), str)
                            and re.fullmatch(r"haulbot-[\w-]{1,56}", app["name"])
                            and app.get("appId")
                            and app.get("appSecret")
                        ):
                            candidates.append(
                                {"directory": folder.name, "profile": app["name"]}
                            )
                if len(candidates) > 1:
                    raise WorkerError(
                        "Several saved Feishu connections exist. Select the intended "
                        "local account before starting the shared connection."
                    )
                # Preserve the employee's saved authorization without copying secrets.
                saved = (
                    candidates[0]
                    if candidates
                    else {"directory": "account", "profile": "haulbot-employee"}
                )
            directory, profile = saved.get("directory"), saved.get("profile")
            if (
                not isinstance(directory, str)
                or directory in {"", ".", ".."}
                or Path(directory).name != directory
                or not isinstance(profile, str)
                or not re.fullmatch(r"haulbot-[\w-]{1,56}", profile)
            ):
                raise WorkerError("The saved employee account reference is invalid.")
            self.data_dir = self.root / directory
            self.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            if self.data_dir.is_symlink() or not self.data_dir.resolve().is_relative_to(
                root
            ):
                raise WorkerError("The employee account directory is not private.")
            self.profile = profile
            if not descriptor.exists():
                temporary = descriptor.with_suffix(".tmp")
                temporary.write_text(json.dumps(saved) + "\n")
                temporary.chmod(0o600)
                temporary.replace(descriptor)
            plugin = Path(__file__).resolve().parent
            suffix = ".exe" if os.name == "nt" else ""
            node, cli = (
                plugin / "runtime" / f"node{suffix}",
                plugin / "runtime" / f"lark-cli{suffix}",
            )
            if not node.is_file() or not cli.is_file():
                raise WorkerError(
                    "Bundled Feishu runtime is missing. Install a complete HaulBot package."
                )
            self.worker = WorkerClient(self._notification)
            await self.worker.open(node, plugin / "worker" / "main.mjs")
            self.employee_status = safe_status(
                await self.worker.request(
                    "configure",
                    {
                        "cli_path": str(cli),
                        "data_dir": str(self.data_dir.resolve()),
                        "profile": self.profile,
                        "routes": self._active_routes(),
                        "poll_interval_ms": 30000,
                    },
                )
            )
            self._ready.set()
            await self.worker.wait()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._failure = (
                exc
                if isinstance(exc, WorkerError)
                else WorkerError(
                    "The shared employee connection could not start. Reload the plugin."
                )
            )
            raise self._failure from None
        finally:
            self._ready.set()
            if self.worker:
                await self.worker.close()

    def _notification(self, event, data):
        if self._closed or not isinstance(data, dict):
            return
        if event == "status":
            self.employee_status = safe_status(data)
        elif event == "warning":
            logger.warning(str(data.get("message", "")))
        elif event == "intake":
            log = logger.info if data.get("queued") else logger.debug
            log(
                "Feishu intake source=%s scanned=%s queued=%s window_ms=%s "
                "duplicate=%s unmentioned=%s manual=%s merged=%s",
                data.get("source"),
                data.get("scanned"),
                data.get("queued"),
                data.get("window_ms"),
                data.get("duplicate"),
                data.get("unmentioned"),
                data.get("manual"),
                data.get("merged"),
            )
        elif event == "inbound":
            adapter = self.adapters.get(data.get("bot_id"))
            if adapter is not None:
                adapter.receive(data)
            else:

                async def discard():
                    try:
                        await self.worker.request(
                            "complete",
                            {
                                "bot_id": data.get("bot_id"),
                                "message_id": data.get("message_id"),
                                "outcome": "cancelled",
                            },
                            timeout=5,
                        )
                    except (WorkerError, OSError):
                        pass

                task = asyncio.create_task(discard())
                self._notifications.add(task)
                task.add_done_callback(self._notifications.discard)

    async def attach(self, adapter):
        """Register one logical bot without starting another account worker.

        Args:
            adapter: Logical platform adapter owning its selected targets.
        """
        await self.ensure_started()
        async with self._routes_lock:
            bot_id = str(adapter.config["id"])
            previous = self.adapters.get(bot_id)
            if previous is not None and previous is not adapter:
                raise WorkerError("This employee bot is already running.")
            self.adapters[bot_id] = adapter
            self._detached.discard(bot_id)
            try:
                await self.worker.request(
                    "routes.configure",
                    {"routes": self._active_routes()},
                )
            except Exception:
                if previous is None:
                    self.adapters.pop(bot_id, None)
                    self._detached.add(bot_id)
                else:
                    self.adapters[bot_id] = previous
                raise
        await self.auth_status()

    async def detach(self, adapter):
        """Remove only this adapter's active routes and pending work.

        Args:
            adapter: Exact registered adapter to remove.
        """
        manager_stopping = getattr(self.platform_manager, "stopping", False)
        stopping = self._shutting_down or manager_stopping
        async with self._routes_lock:
            bot_id = str(adapter.config["id"])
            if self.adapters.get(bot_id) is not adapter:
                return
            self.adapters.pop(bot_id)
            if not stopping:
                self._detached.add(bot_id)
            if self.worker and not self._closed and not stopping:
                try:
                    self.employee_status = safe_status(
                        await self.worker.request(
                            "routes.configure",
                            {"routes": self._active_routes()},
                        )
                    )
                except (WorkerError, OSError):
                    pass
        if manager_stopping:
            await self.close()

    async def initialization_identity(self) -> dict:
        """Verify the bound employee without starting authorization or live polling.

        Returns:
            The internal account identity used to bind initialization checkpoints.
        """
        try:
            await self.ensure_started()
            value = await self.worker.request("initialization.identity", timeout=30)
        except WorkerError:
            return {"authorized": False, "tenant_key": "", "open_id": "", "name": ""}
        return {
            "authorized": value.get("authorized") is True,
            **{
                key: str(value.get(key) or "")
                for key in ("tenant_key", "open_id", "name")
            },
        }

    async def collect_initialization_page(
        self,
        source: str,
        cursor: dict | None = None,
        *,
        start_time: str,
        end_time: str,
    ) -> dict:
        """Read one bounded source page independently of live reply state.

        Args:
            source: Messages, documents or meetings.
            cursor: The previous worker-owned checkpoint, persisted verbatim.
            start_time: Fixed window start as a timezone-aware ISO timestamp.
            end_time: Fixed task creation time as a timezone-aware ISO timestamp.

        Returns:
            Source items, safe coverage issues and an optional next checkpoint.

        Raises:
            ValueError: The source, checkpoint or time window is invalid.
            WorkerError: The worker or the bound employee identity is unavailable.
        """
        if source not in {"messages", "documents", "meetings"} or (
            cursor is not None and not isinstance(cursor, dict)
        ):
            raise ValueError("A valid initialization source and cursor are required.")
        try:
            window = [
                datetime.fromisoformat(value.replace("Z", "+00:00"))
                for value in (start_time, end_time)
            ]
            valid = all(value.tzinfo is not None for value in window) and (
                window[0] < window[1]
            )
        except (AttributeError, TypeError, ValueError) as exc:
            raise ValueError(
                "A fixed timezone-aware initialization time window is required."
            ) from exc
        if not valid:
            raise ValueError(
                "A fixed timezone-aware initialization time window is required."
            )
        await self.ensure_started()
        return await self.worker.request(
            "initialization.collect",
            {
                "source": source,
                "cursor": cursor,
                "start_time": start_time,
                "end_time": end_time,
            },
            timeout=45,
        )

    async def target_name(self, kind: str, target_id: str) -> str:
        """Read one person's or group's name through the authorized employee.

        Args:
            kind: ``user`` for an open_id, ``group`` for a chat_id.
            target_id: The Feishu ID.

        Returns:
            The name, or an empty string when Feishu has none.

        Raises:
            WorkerError: Not authorized, or the lookup failed.
        """
        if (
            self.worker is None
            or self._closed
            or not (self.employee_status.get("account") or {}).get("open_id")
        ):
            raise WorkerError(
                "Feishu employee is not authorized.", code="AUTH_REQUIRED"
            )
        result = await self.worker.request(
            "targets.name", {"kind": kind, "id": target_id}, timeout=10
        )
        return str(result.get("name") or "") if isinstance(result, dict) else ""

    async def targets(self, kind: str, query: str, page_token: str):
        """Search authorized groups or people by name.

        Args:
            kind: Group or user discovery.
            query: Human-readable search text.
            page_token: Group discovery continuation token.

        Returns:
            Safe target metadata from the fixed worker discovery methods.
        """
        await self.ensure_started()
        return await self.worker.request(
            "targets.search",
            {
                "kind": kind,
                "query": query,
                "page_token": page_token,
            },
        )

    async def tool(self, method: str, params: dict) -> dict:
        """Read or send in any chat visible to the employee, outside bot routes.

        Args:
            method: ``messages`` or ``send``.
            params: One ``chat_id`` or ``user_id`` plus the method's fields.

        Returns:
            Safe message metadata from the fixed worker method.
        """
        await self.ensure_started()
        return await self.worker.request(f"tool.{method}", params)

    async def cli_identity(
        self,
        turn: "_FeishuTurn | _ExternalAdminTurn",
        *,
        scheduled_event: "AstrMessageEvent | None" = None,
    ) -> dict[str, str]:
        """Check the owner session and freeze this turn's actual employee binding."""
        if self._closed or not turn.current():
            raise WorkerError("Owner session expired.", code="AUTH_REQUIRED")
        await self.ensure_started()
        status = await self.worker.request("auth.status")
        if self._closed or not turn.current():
            raise WorkerError("Owner session expired.", code="AUTH_REQUIRED")
        binding, account = status.get("binding"), status.get("account") or {}
        if (
            not isinstance(binding, dict)
            or any(
                not isinstance(binding.get(key), str) or not binding[key]
                for key in ("open_id", "tenant_key", "app_id", "version")
            )
            or binding["open_id"] != account.get("open_id")
            or binding["tenant_key"] != account.get("tenant_key")
            or binding["app_id"] != status.get("app_id")
        ):
            raise WorkerError("Employee binding unavailable.", code="AUTH_REQUIRED")
        identity = {
            key: binding[key] for key in ("open_id", "tenant_key", "app_id", "version")
        }
        # Recurring runs share a login, but each run must pin its own live worker.
        holder = scheduled_event if scheduled_event is not None else turn
        snapshot = (self.worker, identity)
        if getattr(holder, "_employee_binding", None) is None:
            holder._employee_binding = snapshot
        if holder._employee_binding != snapshot:
            raise WorkerError("Employee binding changed.", code="ACCOUNT_CHANGED")
        return identity

    async def close(self):
        """Stop the plugin-owned connection, retaining official CLI credentials."""
        if self._closed:
            return
        self._closed = True
        self._registration = None
        self._pending_app = None
        self._replace_pending_app = False
        self._authorization = None
        for task in tuple(self._notifications):
            task.cancel()
        await asyncio.gather(*self._notifications, return_exceptions=True)
        if self.worker:
            await self.worker.close()
            self.worker.secrets = ()
        if self._worker_task:
            self._worker_task.cancel()
            await asyncio.gather(self._worker_task, return_exceptions=True)

    def _authorization_status(self):
        """Return the public QR step with its remaining lifetime.

        Returns:
            Whitelisted employee state and the active public verification URL.
        """
        authorization = self._authorization
        if authorization:
            authorization = {
                **authorization,
                "expires_in": math.ceil(
                    self._authorization_deadline - time.monotonic()
                ),
            }
        return safe_status({**self.employee_status, "authorization": authorization})

    async def _stop_employee_processing(self) -> None:
        """Stop the shared worker and cancel inbound tasks before reauthorization."""
        if self.employee_status["status"] != "running":
            return
        self.employee_status = safe_status(await self.worker.request("stop"))
        tasks = [
            task
            for adapter in self.adapters.values()
            for task in tuple(adapter._inbound_tasks)
        ]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def auth_status(self):
        """Advance the active QR step and report the employee connection.

        Returns:
            Safe connection state, including the current QR step if pending.

        Raises:
            WorkerError: The instance is closed or its worker is unavailable.
        """
        await self.ensure_started()
        if self.worker is None or self._closed:
            raise WorkerError("Feishu worker is unavailable. Enable or reload the bot.")
        begin_employee_auth = False
        async with self._authorization_lock:
            if self._closed:
                raise WorkerError("Feishu employee connection was closed.")
            if self._pending_app and self.employee_status["status"] == "error":
                return self._authorization_status()
            if self._registration:
                now = time.monotonic()
                if now >= self._authorization_deadline:
                    self._registration = None
                    self._authorization = None
                    self.employee_status.update(
                        status="unauthorized",
                        last_error="The QR code expired. Scan a new code to connect.",
                    )
                    return self._authorization_status()
                if now < self._registration_poll_at:
                    return self._authorization_status()
                self._registration_poll_at = now + self._registration_interval
                try:
                    result = await poll_app_registration_once(
                        domain=DEFAULT_FEISHU_OPEN_DOMAIN,
                        device_code=self._registration.device_code,
                    )
                except Exception:
                    self.employee_status["last_error"] = (
                        "Unable to check the QR code. Retrying while the code is valid."
                    )
                    return self._authorization_status()
                if self._closed:
                    raise WorkerError("Feishu employee connection was closed.")
                status = result.get("status")
                if status in {"pending", "slow_down"}:
                    if status == "slow_down":
                        self._registration_interval = min(
                            self._registration_interval + 5, 60
                        )
                        self._registration_poll_at = (
                            time.monotonic() + self._registration_interval
                        )
                    self.employee_status["last_error"] = ""
                    return self._authorization_status()
                self._registration = None
                self._authorization = None
                if status != "created":
                    self.employee_status.update(
                        status="unauthorized",
                        last_error={
                            "denied": "QR connection was cancelled. Scan again to retry.",
                            "expired": "The QR code expired. Scan a new code to connect.",
                        }.get(status, "QR connection failed. Scan again to retry."),
                    )
                    return self._authorization_status()
                if (
                    result.get("tenant_brand") not in {None, "", "feishu"}
                    or not isinstance(result.get("app_id"), str)
                    or not result["app_id"].strip()
                    or not isinstance(result.get("app_secret"), str)
                    or not result["app_secret"].strip()
                ):
                    self.employee_status.update(
                        status="error",
                        last_error="Feishu did not return usable application credentials.",
                    )
                    return self._authorization_status()
                self._pending_app = {
                    "app_id": result["app_id"],
                    "app_secret": result["app_secret"],
                }
                if self._replace_pending_app:
                    self._pending_app["replace"] = True
                self.worker.secrets = (*self.worker.secrets, result["app_secret"])
            if self._pending_app:
                pending_app = self._pending_app
                try:
                    self.employee_status = safe_status(
                        await self.worker.request("app.configure", pending_app)
                    )
                except WorkerError:
                    try:
                        status = await self.worker.request("auth.status")
                        self.employee_status = safe_status(status)
                        if pending_app.get("replace") and status.get(
                            "app_id"
                        ) != pending_app.get("app_id"):
                            self.employee_status.update(
                                app_ready=False,
                                status="error",
                                last_error="Unable to finish the connection. Retry to continue.",
                            )
                    except WorkerError:
                        pass
                if not self.employee_status["app_ready"]:
                    self.employee_status.update(
                        status="error",
                        last_error="Unable to finish the connection. Retry to continue.",
                    )
                    return self._authorization_status()
                await asyncio.to_thread(self._save_native_app, self._pending_app)
                self._pending_app = None
                self._replace_pending_app = False
                begin_employee_auth = True
            else:
                worker_status = safe_status(await self.worker.request("auth.status"))
                if (
                    not worker_status["app_ready"]
                    and not self.employee_status["app_ready"]
                    and self.employee_status["status"] in {"unauthorized", "error"}
                    and self.employee_status["last_error"]
                ):
                    worker_status.update(
                        status=self.employee_status["status"],
                        last_error=self.employee_status["last_error"],
                    )
                self.employee_status = worker_status
                status = self.employee_status["status"]
                if status != "authorizing":
                    self._authorization = None
                elif time.monotonic() >= self._authorization_deadline:
                    self._authorization = None
                    self.employee_status.update(
                        status="unauthorized",
                        last_error="The QR code expired. Scan a new code to connect.",
                    )
                if status == "authorized" and self._routes_ready():
                    self.employee_status = safe_status(
                        await self.worker.request("start", timeout=180)
                    )
            result = self._authorization_status()
        if begin_employee_auth:
            await self._reload_native_bots()
            return await self.auth_start()
        return result

    async def auth_start(
        self,
        *,
        owner: "_FeishuTurn | _ExternalAdminTurn | None" = None,
        restart: bool = False,
    ) -> dict:
        """Start or reuse QR onboarding for this installation's employee.

        Args:
            owner: Optional dashboard owner turn used for employee identity checks.
            restart: Whether to discard unfinished authorization and start at application registration.

        Returns:
            Safe connection state and a public QR code, or a safe error state.

        Raises:
            WorkerError: The instance is closed or its worker is unavailable.
        """
        await self.ensure_started()
        if self.worker is None or self._closed:
            raise WorkerError("Feishu worker is unavailable. Enable or reload the bot.")
        async with self._authorization_lock:
            if self._closed:
                raise WorkerError("Feishu employee connection was closed.")
            restart = restart is True
            extra_scopes = None
            now = time.monotonic()
            if (
                self._registration
                and now < self._authorization_deadline
                and not restart
            ):
                return self._authorization_status()
            self.employee_status = safe_status(await self.worker.request("auth.status"))
            if (
                owner is not None
                and owner.current()
                and self.employee_status["app_ready"]
                and (self.employee_status.get("account") or {}).get("open_id")
                and not self._pending_app
            ):
                await self.cli_identity(owner)
                if not restart:
                    extra_scopes = ["docx:document:readonly", "wiki:node:retrieve"]
            if (
                self._authorization
                and now < self._authorization_deadline
                and self.employee_status["status"] == "authorizing"
                and not restart
            ):
                return self._authorization_status()
            self._registration = None
            self._authorization = None
            self._authorization_deadline = 0.0
            self._registration_poll_at = 0.0
            if restart:
                self._pending_app = None
                self._replace_pending_app = True
                await self._stop_employee_processing()
                self.employee_status = safe_status(
                    {
                        **self.employee_status,
                        "status": "unauthorized",
                        "app_ready": False,
                        "scope": [],
                        "missing_scopes": [],
                    }
                )
            if (
                restart or not self.employee_status["app_ready"]
            ) and not self._pending_app:
                try:
                    registration = await request_app_registration(
                        DEFAULT_FEISHU_OPEN_DOMAIN
                    )
                    if self._closed:
                        raise WorkerError("Feishu employee connection was closed.")
                    authorization = safe_status(
                        {
                            "authorization": {
                                "stage": "application",
                                "verification_url": registration.verification_uri_complete
                                or registration.verification_uri,
                                "user_code": registration.user_code,
                                "expires_in": registration.expires_in,
                            }
                        }
                    )["authorization"]
                    if (
                        not authorization
                        or not isinstance(registration.device_code, str)
                        or not registration.device_code
                        or not isinstance(registration.interval, int)
                        or isinstance(registration.interval, bool)
                        or not 1 <= registration.interval <= 60
                        or registration.device_code
                        in unquote(authorization["verification_url"])
                        or registration.device_code in authorization["user_code"]
                    ):
                        raise WorkerError("Feishu returned an invalid QR registration.")
                except Exception:
                    self.employee_status.update(
                        status="error",
                        last_error="Unable to obtain a QR code. Retry to connect.",
                    )
                    return self._authorization_status()
                self._registration = registration
                self._authorization = authorization
                self._authorization_deadline = (
                    time.monotonic() + registration.expires_in
                )
                self._registration_interval = registration.interval
                self._registration_poll_at = (
                    time.monotonic() + self._registration_interval
                )
                self.employee_status.update(status="authorizing", last_error="")
                return self._authorization_status()
            if not self._pending_app:
                await self._stop_employee_processing()
                try:
                    if owner is not None and not owner.current():
                        raise WorkerError(
                            "Owner session expired.", code="AUTH_REQUIRED"
                        )
                    result = (
                        await self.worker.request(
                            "auth.start", {"scopes": extra_scopes}
                        )
                        if extra_scopes
                        else await self.worker.request("auth.start")
                    )
                    if owner is not None and not owner.current():
                        raise WorkerError(
                            "Owner session expired.", code="AUTH_REQUIRED"
                        )
                    if self._closed:
                        raise WorkerError("Feishu employee connection was closed.")
                    authorization = safe_status(
                        {
                            "authorization": {**result, "stage": "employee"},
                        }
                    )["authorization"]
                    if not authorization:
                        raise WorkerError(
                            "Feishu returned an invalid employee QR code."
                        )
                except WorkerError:
                    self.employee_status.update(
                        status="error",
                        last_error="Unable to obtain the employee QR code. Retry to continue.",
                    )
                    return self._authorization_status()
                self._authorization = authorization
                self._authorization_deadline = (
                    time.monotonic() + authorization["expires_in"]
                )
                self.employee_status.update(status="authorizing", last_error="")
                return self._authorization_status()
        return await self.auth_status()
