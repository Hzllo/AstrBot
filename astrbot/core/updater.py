from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from astrbot.core.config.default import VERSION
from astrbot.core.dashboard_assets import _is_dist_compatible, resolve_dashboard_dist
from astrbot.core.zip_updater import ReleaseInfo

__all__ = ["AstrBotUpdater", "UpdateProgress", "UpdateProgressCallback"]

HAULBOT_DOWNLOAD_URL = "https://github.com/Hzllo/HaulBot-desktop/releases"
MANUAL_UPDATE_MESSAGE = (
    "HaulBot uses full installer updates. Download the HaulBot installer from "
    f"{HAULBOT_DOWNLOAD_URL}, quit HaulBot, and replace the installed app. "
    "For source deployments, update your own checkout and rebuild dashboard/dist."
)


@dataclass(frozen=True, slots=True)
class UpdateProgress:
    """Describe an update event accepted by the existing Core interface."""

    stage: Literal["dashboard", "core", "verify", "apply"]
    status: Literal["running", "done"]
    message: str
    overall_percent: int
    downloaded_bytes: int | None = None
    total_bytes: int | None = None
    speed_kib_per_second: float | None = None


UpdateProgressCallback = Callable[[UpdateProgress], Awaitable[None]]


class AstrBotUpdater:
    """Expose HaulBot's local assets and manual distribution policy."""

    async def check_update(
        self, consider_prerelease: bool = True
    ) -> ReleaseInfo | None:
        """Return no online update because HaulBot distributes full installers."""
        return None

    async def get_releases(self) -> list[ReleaseInfo]:
        """Return no online Core releases for the manual installer workflow."""
        return []

    async def update(
        self,
        version: str | None = None,
        proxy: str = "",
        progress_callback: UpdateProgressCallback | None = None,
    ) -> None:
        """Refuse an in-place Core update that would replace the branded bundle."""
        raise RuntimeError(MANUAL_UPDATE_MESSAGE)

    async def ensure_dashboard(self) -> Path:
        """Return complete local assets matching Core without downloading files.

        Returns:
            The matching locally built, bundled, or managed Dashboard directory.

        Raises:
            RuntimeError: If matching local assets are unavailable.
        """
        dist = resolve_dashboard_dist()
        if dist is not None and _is_dist_compatible(dist, VERSION):
            return dist
        raise RuntimeError(
            "HaulBot WebUI assets are missing or do not match Core. Reinstall "
            f"HaulBot from {HAULBOT_DOWNLOAD_URL}, or run pnpm build in dashboard/."
        )
