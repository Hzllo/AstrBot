"""Run draft scripts against disposable sample data, without a host endpoint."""

import asyncio
import json
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from astrbot.core.astr_agent_runtime.computer.process_sandbox import (
    SandboxSpec,
    create_process_sandbox,
)

from .runner import CALL_JSON, KNOWN_WRITE_TOOLS, MAX_OUTPUT
from .store import SCRIPT_FILE, AppError

_HELPER = '''
import json
from datetime import UTC, datetime

with open("sample.json", encoding="utf-8") as file:
    sample = json.load(file)
records = []

def read_args():
    return sample["args"]

def read_data():
    return sample["data"] + records

def append_data(value, date=None):
    record = {"date": str(date or datetime.now().date())[:32],
              "at": datetime.now(UTC).isoformat(), "value": value}
    if len(json.dumps(record, ensure_ascii=False).encode()) > 256 * 1024:
        raise ValueError("单条数据超过 256 KB。")
    records.append(record)
    return record

def call_tool(name, **args):
    if name not in sample["allowed"] or name.startswith("workbench_"):
        raise ValueError(f"工具 {name} 不在可调用清单中。")
    if name in sample["writes"] and not sample["allowed"][name]:
        raise ValueError(f"工具 {name} 需登记为写操作。")
    if sample["allowed"][name] and not sample["write"]:
        raise ValueError(f"工具 {name} 需要写操作按钮。")
    if name in sample["tools"]:
        return sample["tools"][name]
    if sample["allowed"][name]:
        return {"ok": True, "simulated": True}
    raise ValueError(f"请为 {name} 提供 samples.tools 样例。")

def _post(path, body):
    return call_tool(body["name"], **body["args"])
''' + CALL_JSON

_ENTRY = '''
import contextlib, io, json, os, runpy, sys
def restrict(event, args):
    if event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
        raise PermissionError("试跑禁止文件写入")
    if event == "import" and args[0] in ("_posixsubprocess", "_winapi", "_ctypes"):
        raise PermissionError("试跑禁止加载进程控制模块")
    if event.startswith(("subprocess.", "socket.", "ctypes.", "os.fork",
                         "os.exec", "os.spawn", "os.posix_spawn", "os.startfile",
                         "os.system", "os.kill", "pty.", "_posixsubprocess.")):
        raise PermissionError("试跑禁止联网或启动其他进程")
sys.addaudithook(restrict)
sys.path.append(os.getcwd())
import haulbot_app
sys.path.append("scripts")
class Output(io.StringIO):
    def write(self, value):
        if self.tell() + len(value) > 1024 * 1024:
            raise ValueError("试跑输出超过 1 MB。")
        return super().write(value)

parse_errors = []
parse = haulbot_app.call_json
def call_json(name, **args):
    try:
        return parse(name, **args)
    except ValueError as exc:
        parse_errors.append(exc)
        raise
haulbot_app.call_json = call_json
with contextlib.redirect_stdout(Output()) as stream:
    runpy.run_path("scripts/" + sys.argv[1], run_name="__main__")
if parse_errors:
    raise parse_errors[0]
lines = stream.getvalue().strip().splitlines()
value = None
if lines:
    try:
        value = json.loads(lines[-1])
    except ValueError:
        if lines[-1].lstrip().startswith(("{", "[")):
            raise
        value = lines[-1]
if value is not None and not haulbot_app.records:
    haulbot_app.append_data(value)
print(json.dumps([value, haulbot_app.records], ensure_ascii=False, allow_nan=False))
'''


def _execute(scripts: dict, script: str, sample: dict) -> tuple[object, list]:
    if script not in scripts:
        raise AppError("脚本未登记。")
    with TemporaryDirectory(prefix="haulbot-trial-") as tmp:
        workspace = Path(tmp)
        (workspace / "scripts").mkdir()
        for filename, source in scripts.items():
            if not SCRIPT_FILE.fullmatch(filename):
                raise AppError("脚本名称不合法。")
            (workspace / "scripts" / filename).write_text(source, encoding="utf-8")
        (workspace / "haulbot_app.py").write_text(_HELPER, encoding="utf-8")
        (workspace / "sample.json").write_text(
            json.dumps(sample, allow_nan=False), encoding="utf-8"
        )
        result = create_process_sandbox().run(
            [sys.executable, "-I", "-B", "-S", "-X", "utf8", "-c", _ENTRY, script],
            SandboxSpec(workspace=workspace, workspace_writable=False),
            timeout=5,
            output_limit=MAX_OUTPUT,
        )
        if result.returncode:
            trace = result.stderr.decode("utf-8", "replace")
            locations = re.findall(
                r'File "(?:.*[/\\])?([A-Za-z0-9_-]+\.py)", line (\d{1,8})', trace
            )
            where = next(
                (f"{file} 第 {line} 行" for file, line in reversed(locations) if file in scripts),
                script,
            )
            reason = f"退出码 {result.returncode}"
            for line in reversed(trace.splitlines()):
                kind = line.partition(":")[0]
                if kind in {
                    "ValueError", "TypeError", "KeyError", "AttributeError",
                    "IndexError", "NameError", "PermissionError", "AssertionError",
                    "RuntimeError", "ZeroDivisionError", "ImportError",
                    "ModuleNotFoundError", "SyntaxError", "FileNotFoundError",
                    "json.decoder.JSONDecodeError", "TimeoutError",
                }:
                    reason = kind
                    break
            if "JSON" in trace:
                reason += "，请检查 JSON 格式与字段类型"
            elif "samples.tools" in trace:
                reason += "，请补充 samples.tools 样例"
            raise AppError(f"{where} {reason}")
        if result.stdout_limited:
            raise AppError("试跑输出超过 1 MB。")
        output, records = json.loads(result.stdout)
        if not isinstance(records, list) or any(
            not isinstance(row, dict) or not {"date", "at", "value"} <= row.keys()
            for row in records
        ):
            raise AppError("试跑记录格式错误。")
        return output, records


async def run_trial(
    manifest: dict,
    scripts: dict,
    samples: dict,
    *,
    button: str | None = None,
    args: dict | None = None,
    data: list | None = None,
) -> dict:
    """Run refresh first, then simulate actions, or replay one preview button."""
    history = list(data or [])
    steps = []
    error = ""
    buttons = list(manifest["buttons"])
    if button is not None:
        buttons = [item for item in buttons if item["id"] == button]
        if not buttons:
            error = "按钮不在草稿清单中。"
    else:
        schedule = manifest.get("schedule")
        if schedule:
            buttons.append({"id": "@schedule", "write": True, **schedule})
        if not buttons:
            buttons = [{"id": file, "script": file, "write": False} for file in scripts]
        buttons.sort(key=lambda b: (b["write"], b["id"] != "refresh"))
    for item in buttons:
        output = None
        try:
            if not isinstance(samples, dict) or not all(
                isinstance(samples.get(key, {}), dict) for key in ("args", "tools")
            ):
                raise AppError("samples.tools 和 samples.args 需是对象。")
            if item["id"] == "@schedule":
                inputs = item["args"]
            elif args is not None:
                inputs = args
            else:
                inputs = samples.get("args", {}).get(item["id"], {})
            if not isinstance(inputs, dict):
                raise AppError("按钮样例参数需是对象。")
            sample = {
                "args": inputs,
                "data": history,
                "tools": samples.get("tools", {}),
                "allowed": {tool["name"]: tool["write"] for tool in manifest["tools"]},
                "writes": sorted(KNOWN_WRITE_TOOLS),
                "write": item["write"],
            }
            output, records = await asyncio.to_thread(
                _execute, scripts, item["script"], sample
            )
            history.extend(records)
        except AppError as exc:
            error = f"{item['script']} 试跑失败：{exc}"
        except (OSError, RuntimeError, ValueError, TypeError) as exc:
            error = f"{item['script']} 试跑失败：{type(exc).__name__}"
        steps.append(
            {"button": item["id"], "ok": not error, "output": output, "error": error}
        )
        if error:
            break
    return {
        "ok": not error,
        "mode": "sample",
        "data": history,
        "steps": steps,
        "error": error,
    }
