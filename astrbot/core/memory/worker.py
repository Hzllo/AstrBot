"""Start the bundled OpenViking source build in its isolated dependency path."""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from pathlib import Path

sys.dont_write_bytecode = True


def configure_windows_runtime(packages: Path) -> list:
    """Load the packaged Windows DLL paths and the existing safe CA policy."""
    if sys.platform != "win32":
        return []
    import ssl

    import certifi

    for relative in ("win32", "win32/lib", "Pythonwin"):
        candidate = packages / relative
        if candidate.is_dir():
            sys.path.append(str(candidate))
    handles = []
    dlls = packages / "pywin32_system32"
    if dlls.is_dir():
        handles.append(os.add_dll_directory(str(dlls)))
    original = ssl.create_default_context

    def create_default_context(
        purpose=ssl.Purpose.SERVER_AUTH, *, cafile=None, capath=None, cadata=None
    ):
        if (
            purpose == ssl.Purpose.SERVER_AUTH
            and cafile is None
            and capath is None
            and cadata is None
        ):
            cafile = certifi.where()
        return original(purpose, cafile=cafile, capath=capath, cadata=cadata)

    ssl.create_default_context = create_default_context
    return handles


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime", required=True)
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    packages = Path(args.runtime).resolve() / "site-packages"
    if not packages.is_dir():
        raise RuntimeError("The managed memory runtime is missing")
    sys.path.insert(0, str(packages))
    dll_handles = configure_windows_runtime(packages)
    os.environ["OPENVIKING_CONFIG_FILE"] = str(Path(args.config).resolve())
    os.environ["HAULBOT_MANAGED_MEMORY"] = "1"

    from importlib.metadata import version

    if version("openviking") != "0.5.7":
        raise RuntimeError("The bundled memory version does not match this Core")
    import uvicorn
    from openviking.server.app import create_app
    from openviking.server.config import load_server_config
    from openviking_cli.utils.config.open_viking_config import OpenVikingConfigSingleton

    OpenVikingConfigSingleton.initialize(config_path=args.config)
    config = load_server_config(args.config)
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(config, config_path=args.config),
            host="127.0.0.1",
            port=config.port,
            log_level="warning",
            access_log=False,
            timeout_graceful_shutdown=10,
        )
    )

    def monitor_parent() -> None:
        # EOF also closes the sidecar after a parent crash or forced desktop exit.
        sys.stdin.buffer.read(1)
        server.should_exit = True
        time.sleep(15)
        os._exit(1)

    threading.Thread(target=monitor_parent, daemon=True, name="haulbot-parent").start()
    try:
        server.run()
    finally:
        for handle in dll_handles:
            handle.close()


if __name__ == "__main__":
    main()
