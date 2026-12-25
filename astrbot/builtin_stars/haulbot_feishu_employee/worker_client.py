"""Bounded, instance-owned NDJSON connection to the bundled Feishu worker."""

import asyncio
import json
import os
import re
import signal
from collections.abc import Callable
from pathlib import Path


def confirmed_delivery(result: object) -> bool:
    return (
        isinstance(result, dict)
        and result.get("identity") == "user"
        and isinstance(result.get("message_id"), str)
        and bool(result["message_id"].strip())
    )


class WorkerError(RuntimeError):
    """A worker operation failed without exposing CLI output or credentials."""

    def __init__(self, message: str, *, code: str = "WORKER_FAILED") -> None:
        super().__init__(message)
        self.code = (
            code
            if isinstance(code, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", code)
            else "WORKER_FAILED"
        )


class WorkerClient:
    def __init__(self, notify: Callable, *, secrets: tuple[str, ...] = ()) -> None:
        self.notify = notify
        self.secrets = secrets
        self.process = None
        self._pending: dict[str, asyncio.Future] = {}
        self._tasks: list[asyncio.Task] = []
        self._write_lock = asyncio.Lock()
        self._sequence = 0
        self._closing = False

    async def open(self, node: Path, entrypoint: Path) -> None:
        self.process = await asyncio.create_subprocess_exec(
            str(node),
            str(entrypoint),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # Initialization preserves documents within the CLI's 8 MiB output cap.
            limit=10 * 1024 * 1024,
            start_new_session=os.name != "nt",
        )
        self._tasks = [
            asyncio.create_task(self._read()),
            asyncio.create_task(self._drain_stderr()),
        ]

    async def _drain_stderr(self) -> None:
        # CLI diagnostics can contain credentials; only protocol errors reach the UI.
        while await self.process.stderr.read(8192):
            pass

    def _error(self, message: str, *, code: str = "WORKER_FAILED") -> WorkerError:
        for secret in self.secrets:
            if secret:
                message = message.replace(secret, "[redacted]")
        return WorkerError(message[:500], code=code)

    async def _read(self) -> None:
        error = self._error("Feishu worker disconnected. Reload the bot to reconnect.")
        try:
            while line := await self.process.stdout.readline():
                payload = json.loads(line)
                if not isinstance(payload, dict):
                    raise ValueError("Invalid worker frame")
                if "id" in payload:
                    future = self._pending.get(str(payload["id"]))
                    if future is None or future.done():
                        continue
                    if payload.get("ok") is True:
                        future.set_result(payload.get("result", {}))
                    else:
                        detail = payload.get("error") or {}
                        future.set_exception(
                            self._error(
                                str(detail.get("message", "Feishu operation failed")),
                                code=detail.get("code", "WORKER_FAILED"),
                            )
                        )
                elif isinstance(payload.get("event"), str):
                    self.notify(payload["event"], payload.get("data", {}))
                else:
                    raise ValueError("Invalid worker frame")
        except asyncio.CancelledError:
            raise
        except Exception:
            error = self._error("Feishu worker returned an invalid protocol frame.")
        finally:
            for future in tuple(self._pending.values()):
                if not future.done():
                    future.set_exception(error)

    async def request(
        self, method: str, params: dict | None = None, *, timeout: float = 60
    ) -> dict:
        if self.process is None or self.process.returncode is not None:
            raise self._error("Feishu worker is unavailable. Enable or reload the bot.")
        self._sequence += 1
        request_id = str(self._sequence)
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            frame = (
                json.dumps(
                    {"id": request_id, "method": method, "params": params or {}},
                    ensure_ascii=False,
                ).encode()
                + b"\n"
            )
            if len(frame) > 1024 * 1024:
                raise self._error("Feishu request exceeds the size limit.")
            async with self._write_lock:
                self.process.stdin.write(frame)
                await self.process.stdin.drain()
            return await asyncio.wait_for(future, timeout)
        except (BrokenPipeError, ConnectionError, TimeoutError) as exc:
            raise self._error(
                "Feishu worker request timed out or disconnected."
            ) from exc
        finally:
            self._pending.pop(request_id, None)

    async def wait(self) -> None:
        await self._tasks[0]
        if not self._closing:
            raise self._error("Feishu worker stopped. Reload the bot to reconnect.")

    async def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        process = self.process
        if process is not None and process.returncode is None:
            try:
                await self.request("shutdown", timeout=3)
            except (WorkerError, OSError):
                pass
            if process.stdin:
                process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), 3)
            except TimeoutError:
                if os.name != "nt":
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    taskkill = (
                        Path(os.environ.get("SystemRoot", r"C:\Windows"))
                        / "System32"
                        / "taskkill.exe"
                    )
                    if taskkill.is_file():
                        killer = await asyncio.create_subprocess_exec(
                            str(taskkill),
                            "/PID",
                            str(process.pid),
                            "/T",
                            "/F",
                            stdout=asyncio.subprocess.DEVNULL,
                            stderr=asyncio.subprocess.DEVNULL,
                        )
                        try:
                            await asyncio.wait_for(killer.wait(), 3)
                        except TimeoutError:
                            killer.kill()
                    elif process.returncode is None:
                        process.kill()
                try:
                    await asyncio.wait_for(process.wait(), 3)
                except TimeoutError:
                    if process.returncode is None:
                        process.kill()
                    await process.wait()
        if process is not None and os.name != "nt":
            # A crashed worker may leave its CLI child in the worker's process group.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        for task in self._tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
