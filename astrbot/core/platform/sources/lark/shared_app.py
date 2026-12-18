"""Feishu app shared with the "连接飞书" employee connection.

The connection plugin registers a provider returning the app it created by QR
scan. Native Feishu bots created from that connection store only the app ID and
read the secret from here at start, so the secret never reaches bot settings or
the WebUI.
"""

from collections.abc import Callable

CONNECTION_REQUIRED = "请先在「连接飞书」中扫码连接，然后再创建飞书机器人。"
CREDENTIALS_INVALID = (
    "飞书连接凭据已失效：「连接飞书」已断开或已换绑其他应用。"
    "请在「连接飞书」中重新扫码，然后重新保存此机器人。"
)

CONNECTION_BOT_EXISTS = "已用连接飞书创建过飞书机器人，一个飞书连接只能创建一个。"

_provider: Callable[[], dict | None] | None = None


def set_shared_app_provider(provider: Callable[[], dict | None] | None) -> None:
    """Register or clear the connection's credential provider."""
    global _provider
    _provider = provider


def shared_app() -> dict | None:
    """Return ``{"app_id", "app_secret"}`` of the connected app, if usable."""
    credentials = _provider() if _provider else None
    if (
        isinstance(credentials, dict)
        and isinstance(credentials.get("app_id"), str)
        and isinstance(credentials.get("app_secret"), str)
        and credentials["app_id"]
        and credentials["app_secret"]
    ):
        return credentials
    return None


def resolve_bot_credentials(config: dict) -> dict:
    """Return a runtime copy of a connection-backed bot config with its secret.

    Raises:
        ValueError: The connection is missing or now uses another app.
    """
    credentials = shared_app()
    if credentials is None or credentials["app_id"] != config.get("app_id"):
        raise ValueError(CREDENTIALS_INVALID)
    return {**config, "app_secret": credentials["app_secret"]}
