"""Replay draft scripts offline and verify goals against host-owned receipts."""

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

from .runner import CALL_JSON, MAX_OUTPUT
from .store import SCRIPT_FILE, AppError

_HELPER = '''
import json
from datetime import UTC, datetime

with open("sample.json", encoding="utf-8") as file:
    sample = json.load(file)
records = []
calls = []

class MissingReplay(Exception):
    pass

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
    key = json.dumps(args, sort_keys=True, allow_nan=False)
    call = [name, json.loads(key), "missing"]
    calls.append(call)
    if name not in sample["allowed"] or name.startswith("workbench_"):
        raise ValueError(f"工具 {name} 不在可调用清单中。")
    for index, receipt in enumerate(sample["receipts"]):
        if receipt["tool"] == name and json.dumps(receipt["args"], sort_keys=True) == key:
            sample["receipts"].pop(index)
            call[2] = receipt["index"]
            return receipt["result"]
    if sample["tools"].get(name) is not None:
        call[2] = "sample"
        return sample["tools"][name]
    raise MissingReplay()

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
try:
    with contextlib.redirect_stdout(Output()) as stream:
        runpy.run_path("scripts/" + sys.argv[1], run_name="__main__")
except haulbot_app.MissingReplay:
    print(json.dumps([None, [], haulbot_app.calls, True]))
    sys.exit(0)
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
print(json.dumps([value, haulbot_app.records, haulbot_app.calls, False], ensure_ascii=False, allow_nan=False))
'''


def _execute(scripts: dict, script: str, sample: dict) -> tuple[object, list, list, bool]:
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
            raise AppError(f"{where} {reason}")
        if result.stdout_limited:
            raise AppError("试跑输出超过 1 MB。")
        output, records, calls, interrupted = json.loads(result.stdout)
        if not isinstance(records, list) or any(
            not isinstance(row, dict) or not {"date", "at", "value"} <= row.keys()
            for row in records
        ):
            raise AppError("试跑记录格式错误。")
        if not isinstance(interrupted, bool) or not isinstance(calls, list) or any(
            not isinstance(call, list) or len(call) != 3
            or not isinstance(call[0], str) or not isinstance(call[1], dict)
            or (call[2] not in ("missing", "sample") and type(call[2]) is not int)
            for call in calls
        ):
            raise AppError("试跑调用记录格式错误。")
        return output, records, calls, interrupted


def _same(left: object, right: object) -> bool:
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def _matches(value: object, expected: object) -> bool:
    """Check selected result fields without relaxing array identity or order."""
    if isinstance(expected, dict):
        return isinstance(value, dict) and all(
            key in value and _matches(value[key], item) for key, item in expected.items()
        )
    if isinstance(expected, list):
        return isinstance(value, list) and len(value) == len(expected) and all(
            _matches(actual, item) for actual, item in zip(value, expected, strict=True)
        )
    return _same(value, expected)


def _verify(
    goal: dict, receipt: dict | None, calls: list, tools: dict, output: object,
    index: int,
) -> tuple[str, str]:
    name = goal.get("tool")
    value = output
    if name:
        args = goal.get("args", {})
        if goal["method"] == "sample":
            source = "sample"
            value = tools.get(name)
        else:
            if receipt is None or receipt.get("pending"):
                return "unverified", "缺少本次工具调用回执，样例不能证明实测。"
            if receipt["tool"] != name or not _same(receipt["args"], args):
                return "failed", "宿主实际工具或参数与目标不符。"
            if receipt.get("error"):
                return "failed", "工具调用失败。"
            source = index
            value = receipt.get("result")
        for i, (tool, params, used) in enumerate(calls):
            if tool == name and used == source and _same(params, args):
                calls.pop(i)
                break
        else:
            return "unverified", "脚本未使用本目标对应的回执或样例。"
    elif goal["method"] != "sample":
        return "unverified", "实测和官方试运行需要指定工具。"
    if value is None or value == "":
        return "unverified", "缺少目标结果或样例。"
    expected = goal.get("expected")
    if expected is None or expected == {} or expected == "":
        return "unverified", "缺少可核对的预期结果。"
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except ValueError:
            decoded = value
        if not isinstance(expected, str) or isinstance(decoded, (dict, list)):
            value = decoded
    if isinstance(value, dict) and (
        value.get("ok") is False or value.get("success") is False
        or value.get("isError") or value.get("error")
        or value.get("exit_code", 0) != 0
    ):
        return "failed", "工具或脚本返回失败。"
    if not _matches(value, expected):
        return "failed", "返回结果与目标预期不符。"
    if goal["method"] == "sample":
        return "passed", "样例核对通过，未验证真实操作。"
    return "passed", "宿主回执核对通过。"


async def run_trial(
    manifest: dict,
    scripts: dict,
    samples: dict,
    *,
    button: str | None = None,
    args: dict | None = None,
    data: list | None = None,
    goals: list[dict] | None = None,
    receipts: list[dict | None] | None = None,
) -> dict:
    """Run scripts without host access, matching each step to its own evidence."""
    goals = goals or []
    receipts = receipts or [None] * len(goals)
    plan = [
        (goal, receipt) for goal, receipt in zip(goals, receipts, strict=True)
        if button is None or goal["button"] == button
    ]
    checks = [
        {
            **{field: goal[field] for field in ("goal", "button", "method", "required")},
            "status": "unverified", "reason": "未执行此目标，请检查按钮和前置步骤。",
        }
        for goal, _ in plan
    ]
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
            buttons.append({"id": "@schedule", **schedule})
        if not buttons:
            buttons = [{"id": file, "script": file} for file in scripts]
        order = {}
        for goal in goals:
            order.setdefault(goal["button"], len(order))
        buttons.sort(key=lambda b: order.get(
            b["id"].partition(":")[0], len(order) + int(b["id"] != "refresh")
        ))
    for index, item in enumerate(buttons):
        output = None
        step_error = ""
        key = item["id"].partition(":")[0]
        targets = [
            (goal, receipt, checks[i]) for i, (goal, receipt) in enumerate(plan)
            if goal["button"] == key
        ]
        required = not targets or any(g["required"] for g, _, _ in targets)
        calls = []
        records = []
        interrupted = False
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
                "allowed": [tool["name"] for tool in manifest["tools"]],
                "receipts": [
                    {**receipt, "index": i}
                    for i, (goal, receipt, _) in enumerate(targets)
                    if receipt and not receipt.get("error") and not receipt.get("pending")
                    and goal["method"] != "sample"
                    and receipt["tool"] == goal.get("tool")
                    and _same(receipt["args"], goal.get("args", {}))
                ],
            }
            output, records, calls, interrupted = await asyncio.to_thread(
                _execute, scripts, item["script"], sample
            )
        except AppError as exc:
            step_error = f"{item['script']} 试跑失败：{exc}"
        except (OSError, RuntimeError, ValueError, TypeError) as exc:
            step_error = f"{item['script']} 试跑失败：{type(exc).__name__}"
        status = "failed" if step_error else "passed"
        if not step_error:
            remaining = [g for g, _, _ in targets if g.get("tool")]
            for name, params, source in calls:
                declared = [g for g, _, _ in targets if g.get("tool") == name]
                if name not in sample["allowed"] or name.startswith("workbench_"):
                    status, step_error = "failed", "脚本调用了清单外工具。"
                elif declared:
                    for i, goal in enumerate(remaining):
                        if goal["tool"] == name and _same(goal["args"], params):
                            remaining.pop(i)
                            break
                    else:
                        status, step_error = "failed", "脚本调用次数或参数与目标不符。"
                elif source == "missing":
                    status, step_error = "unverified", "缺少工具回执或 samples.tools 样例。"
                if step_error:
                    break
        # Flow buttons expand to several rule scripts; only the last is returned.
        last = index + 1 == len(buttons) or not buttons[index + 1]["id"].startswith(key + ":")
        if step_error or last:
            for i, (goal, receipt, check) in enumerate(targets):
                outcome, reason = status, step_error
                if not step_error:
                    outcome, reason = _verify(
                        goal, receipt, calls, sample["tools"], output, i
                    )
                check.update(status=outcome, reason=reason)
                if goal["required"] and outcome != "passed" and not error:
                    error = reason
        if interrupted and not step_error:
            status, step_error = "unverified", "缺少回执或样例，脚本试跑中断。"
        if not targets:
            checks.append({
                "goal": key, "button": key, "method": "sample", "required": True,
                "status": status, "reason": step_error or "仅验证样例脚本。",
            })
        if required and step_error and not error:
            error = step_error
        if not step_error:
            history.extend(records)
        steps.append(
            {"button": item["id"], "ok": not step_error, "output": output, "error": step_error}
        )
        if error:
            break
    if not checks and not error:
        checks.append({
            "goal": "页面草稿结构", "button": "@page", "method": "sample",
            "required": True, "status": "passed", "reason": "已生成页面，渲染待页面回执核对。",
        })
    for check in checks:
        if check["required"] and check["status"] != "passed":
            error = error or check["reason"]
    modes = {check["method"] for check in checks}
    return {
        "ok": not error,
        "mode": "mixed" if len(modes) > 1 else next(iter(modes), "sample"),
        "status": "passed" if not error else (
            "failed" if any(c["status"] == "failed" for c in checks) else "unverified"
        ),
        "goals": checks,
        "data": history,
        "steps": steps,
        "error": error,
    }
