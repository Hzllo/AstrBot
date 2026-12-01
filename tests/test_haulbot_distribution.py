from unittest.mock import AsyncMock, Mock

import pytest

from astrbot.core.config.default import DEFAULT_CONFIG, VERSION
from astrbot.core.updater import AstrBotUpdater
from astrbot.core.zip_updater import _RepoZipUpdater
from astrbot.dashboard.services.update_service import UpdateService, UpdateServiceError


@pytest.mark.asyncio
async def test_product_update_check_does_not_fetch_upstream_releases(monkeypatch):
    fetch = AsyncMock(side_effect=AssertionError("Product updates must stay offline"))
    monkeypatch.setattr(_RepoZipUpdater, "_fetch_release_info", fetch)

    updater = AstrBotUpdater()

    assert await updater.check_update() is None
    assert await updater.get_releases() == []
    fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_product_update_never_downloads_or_applies_upstream_code(monkeypatch):
    fetch = AsyncMock(side_effect=AssertionError("No release lookup is allowed"))
    download = AsyncMock(side_effect=AssertionError("No product download is allowed"))
    monkeypatch.setattr(_RepoZipUpdater, "_fetch_release_info", fetch)
    monkeypatch.setattr(_RepoZipUpdater, "_download_file", download)

    with pytest.raises(RuntimeError, match="HaulBot-desktop/releases"):
        await AstrBotUpdater().update(version="v99.0.0")

    fetch.assert_not_awaited()
    download.assert_not_awaited()


@pytest.mark.asyncio
async def test_source_startup_serves_locally_built_matching_webui(
    monkeypatch, tmp_path
):
    from astrbot.core import dashboard_assets

    dist = tmp_path / "source" / "dashboard" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(
        '<script type="module" src="/assets/app.js"></script>', encoding="utf-8"
    )
    (dist / "assets" / "app.js").write_text("export {};", encoding="utf-8")
    (dist / "assets" / "version").write_text(f"v{VERSION}", encoding="utf-8")
    monkeypatch.setattr(
        dashboard_assets, "get_astrbot_path", lambda: str(tmp_path / "source")
    )
    monkeypatch.setattr(
        dashboard_assets, "get_astrbot_data_path", lambda: str(tmp_path / "data")
    )
    monkeypatch.delenv("ASTRBOT_DESKTOP_MANAGED", raising=False)

    assert dashboard_assets.resolve_dashboard_dist() == dist
    assert await AstrBotUpdater().ensure_dashboard() == dist
    assert not (tmp_path / "data").exists()


@pytest.mark.asyncio
async def test_missing_webui_reports_self_build_without_network(monkeypatch, tmp_path):
    from astrbot.core import dashboard_assets

    download = AsyncMock(
        side_effect=AssertionError("Missing assets must not be downloaded")
    )
    monkeypatch.setattr(
        dashboard_assets, "get_astrbot_path", lambda: str(tmp_path / "source")
    )
    monkeypatch.setattr(
        dashboard_assets, "get_astrbot_data_path", lambda: str(tmp_path / "data")
    )
    monkeypatch.setattr(dashboard_assets, "download_file", download, raising=False)

    with pytest.raises(RuntimeError, match="HaulBot"):
        await AstrBotUpdater().ensure_dashboard()

    download.assert_not_awaited()
    assert not (tmp_path / "data").exists()


@pytest.mark.asyncio
async def test_update_service_refuses_manual_update_before_starting_task(monkeypatch):
    updater = Mock()
    updater.update = AsyncMock()
    lifecycle = Mock()
    lifecycle.restart = AsyncMock()
    service = UpdateService(
        updater,
        lifecycle,
        get_dashboard_version_func=AsyncMock(),
        pip_install_func=AsyncMock(),
        demo_mode=False,
        clear_site_data_headers={},
    )
    monkeypatch.delenv("ASTRBOT_DESKTOP_MANAGED", raising=False)

    with pytest.raises(UpdateServiceError, match="HaulBot-desktop/releases"):
        await service.update_project({"version": "v99.0.0", "reboot": True})

    assert service.update_progress == {}
    updater.update.assert_not_awaited()
    lifecycle.restart.assert_not_awaited()


def test_new_installations_disable_upstream_usage_metrics():
    assert DEFAULT_CONFIG["disable_metrics"] is True
