from astrbot.core.desktop_runtime import is_desktop_managed_backend


def test_desktop_managed_backend_follows_environment(monkeypatch):
    monkeypatch.delenv("ASTRBOT_DESKTOP_MANAGED", raising=False)
    assert is_desktop_managed_backend() is False

    monkeypatch.setenv("ASTRBOT_DESKTOP_MANAGED", "1")
    assert is_desktop_managed_backend() is True
