"""Saved workbench apps: page, scripts, manifest and append-only data."""

import ast
import asyncio
import hashlib
import importlib.util
import json
import re
import shutil
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from apscheduler.triggers.cron import CronTrigger

from astrbot.core.cron.manager import _normalize_crontab_day_of_week

APP_ID = re.compile(r"^[a-f0-9]{32}$")
SCRIPT_FILE = re.compile(r"^[A-Za-z0-9_-]{1,64}\.py$")
ITEM_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TOOL_NAME = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")


class AppError(ValueError):
    """A request about an app that is invalid or not allowed; safe to show."""


def merge_scripts(previous: dict[str, str], updates: object, deletions: object) -> dict:
    if not isinstance(updates, dict):
        raise AppError("scripts 需是文件名到源码的对象。")
    if not isinstance(deletions, list):
        raise AppError("delete_scripts 需是脚本文件名列表。")
    sources = previous | updates
    for name in deletions:
        if not isinstance(name, str) or not SCRIPT_FILE.fullmatch(name):
            raise AppError("delete_scripts 中的脚本文件名无效。")
        if name in updates:
            raise AppError(f"不能同时更新和删除 {name}。")
        if name not in sources:
            raise AppError(f"要删除的脚本 {name} 不在当前清单中。")
        del sources[name]
    return sources


def check_scripts(scripts: dict[str, str]) -> None:
    """Reject scripts with syntax errors or imports HaulBot's Python cannot resolve.

    Only parses the sources; no script code runs. ``haulbot_app``, relative
    imports and the app's own script modules count as available.

    Raises:
        AppError: Listing each file, line and reason.
    """
    local = {"haulbot_app", *(Path(file).stem for file in scripts)}
    problems = []
    for file, source in scripts.items():
        try:
            compile(source, file, "exec")  # also catches errors ast.parse allows
            tree = ast.parse(source, file)
        except SyntaxError as exc:
            problems.append(f"{file} 第 {exc.lineno or 0} 行：语法错误：{exc.msg}")
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module or ""]
            else:
                continue
            for name in names:
                top = name.partition(".")[0]
                if top in local:
                    continue
                try:
                    found = importlib.util.find_spec(top) is not None
                except (ImportError, ValueError):
                    found = False
                if not found:
                    problems.append(
                        f"{file} 第 {node.lineno} 行：导入的 {top} 不可用，"
                        "只能用 Python 标准库、haulbot_app 和 HaulBot 自带的包。"
                    )
    if problems:
        raise AppError("脚本检查未通过，请修改后再保存：\n" + "\n".join(problems))


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _name(value: object) -> str:
    name = str(value or "").strip()
    if not name:
        raise AppError("应用名称不能为空。")
    return name


def _icon(value: object) -> list[dict[str, str]]:
    """Keep only vector path data and solid colors for the card and sidebar."""
    paths = []
    if not isinstance(value, list):
        return paths
    for layer in value:
        if not isinstance(layer, dict):
            return []
        d, fill = layer.get("d"), layer.get("fill")
        if (
            not isinstance(d, str)
            or not re.fullmatch(
                r"[Mm]\s*[+-]?\.?[0-9][0-9MmLlHhVvCcSsQqTtAaZzEe,.\s+-]*", d.strip()
            )
            or not isinstance(fill, str)
            or not re.fullmatch(r"#[0-9a-fA-F]{6}", fill)
        ):
            return []
        paths.append({"d": d.strip(), "fill": fill})
    return paths


def normalize_manifest(
    *,
    name: object,
    scripts: object,
    buttons: object,
    tools: object,
    schedule: object,
    description: str | None = None,
    icon: object = None,
) -> dict:
    """Validate what an app may run: its scripts, buttons, tools and schedule.

    Args:
        name: Display name.
        description: Short plain-text description of the app.
        icon: Vector layers in a 100 by 100 view box.
        scripts: Mapping of script file name to source code.
        buttons: Page buttons, each naming one registered script.
        tools: HaulBot tools the scripts may call, each marked read or write.
        schedule: Optional ``{"script", "cron", "args"}`` for future tasks.

    Returns:
        The manifest without script sources.

    Raises:
        AppError: If any part is invalid.
    """
    if not isinstance(scripts, dict):
        raise AppError("脚本需是“文件名: 内容”的对象。")
    filenames = {}
    for file, source in scripts.items():
        if not isinstance(file, str) or not SCRIPT_FILE.fullmatch(file):
            raise AppError("脚本文件名只能用字母、数字、下划线或横线，扩展名为 .py。")
        if previous := filenames.get(file.lower()):
            raise AppError(
                f"脚本 {file} 和 {previous} 仅大小写不同，请改名或显式删除旧文件。"
            )
        filenames[file.lower()] = file
        if not isinstance(source, str):
            raise AppError(f"{file} 的源码需是字符串，删除脚本请用 delete_scripts。")
    check_scripts(scripts)
    if not isinstance(buttons, list):
        raise AppError("按钮需是列表。")
    normalized_buttons = []
    for button in buttons:
        if not isinstance(button, dict):
            raise AppError("每个按钮需包含 id、label、script。")
        button_id, script = str(button.get("id") or ""), str(button.get("script") or "")
        if not ITEM_ID.fullmatch(button_id):
            raise AppError(
                f"按钮 id {button_id or '?'} 只能用 1 到 64 位字母、数字、下划线或横线。"
            )
        if script not in scripts:
            raise AppError(
                f"按钮 {button_id} 引用的脚本 {script or '?'} 不在清单中。请补充脚本或更新 buttons。"
            )
        if not isinstance(button.get("strict_json", False), bool):
            raise AppError(f"按钮 {button_id} 的 strict_json 需是布尔值。")
        write = button.get("write") is True
        confirm = str(button.get("confirm") or "").strip()
        if write and not confirm:
            raise AppError(f"写操作按钮 {button_id} 需写明确认提示（要做什么）。")
        normalized_buttons.append(
            {
                "id": button_id,
                "label": str(button.get("label") or button_id),
                "script": script,
                "write": write,
                "confirm": confirm,
                **({"strict_json": True} if button.get("strict_json") else {}),
            }
        )
    if len({button["id"] for button in normalized_buttons}) != len(normalized_buttons):
        raise AppError("按钮 id 不能重复。")
    if not isinstance(tools, list):
        raise AppError("工具需是列表。")
    normalized_tools = {}
    for tool in tools:
        tool_name = str(tool.get("name") if isinstance(tool, dict) else tool or "")
        if not TOOL_NAME.match(tool_name):
            raise AppError(f"工具名 {tool_name or '?'} 不合法。")
        normalized_tools[tool_name] = {
            "name": tool_name,
            "write": isinstance(tool, dict) and tool.get("write") is True,
        }
    normalized_schedule = None
    if schedule is not None and not isinstance(schedule, dict):
        raise AppError("定时更新设置需是对象，取消定时请传空对象。")
    if schedule:
        script = str(schedule.get("script") or "")
        if script not in scripts:
            raise AppError(
                f"定时更新引用的脚本 {script or '?'} 不在清单中。请补充脚本或更新 schedule。"
            )
        cron = str(schedule.get("cron") or "").strip()
        if not cron or len(cron) > 100:
            raise AppError("定时更新需填写 cron 表达式，如 0 18 * * *。")
        try:
            minute, hour, day, month, weekday = cron.split()
            CronTrigger.from_crontab(
                " ".join(
                    (minute, hour, day, month, _normalize_crontab_day_of_week(weekday))
                )
            )
        except (TypeError, ValueError) as exc:
            raise AppError("定时更新的 cron 表达式无效。") from exc
        args = schedule.get("args", {})
        if not isinstance(args, dict):
            raise AppError("定时参数需是对象。")
        normalized_schedule = {"script": schedule["script"], "cron": cron, "args": args}
    manifest = {
        "name": _name(name),
        "scripts": sorted(scripts),
        "buttons": normalized_buttons,
        "tools": list(normalized_tools.values()),
        "schedule": normalized_schedule,
    }
    if isinstance(description, str) and description.strip():
        manifest["description"] = description.strip()
    if paths := _icon(icon):
        manifest["icon"] = paths
    return manifest


type ChatScope = tuple[str, str, str, str]


@dataclass
class Draft:
    manifest: dict
    html: str
    sources: dict[str, str]
    records: list[dict] = field(default_factory=list)
    scope: ChatScope | None = None
    schedule_binding: dict[str, str] | None = None
    draft_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    active: bool = True

    def changes_since(self, previous: "Draft | None") -> dict:
        sources = previous.sources if previous else {}
        manifest = previous.manifest if previous else {}
        fields = (
            "name",
            "description",
            "icon",
            "buttons",
            "tools",
            "schedule",
            "workflows",
        )
        return {
            "html": previous is None or previous.html != self.html,
            "updated_scripts": sorted(
                name
                for name, source in self.sources.items()
                if sources.get(name) != source
            ),
            "deleted_scripts": sorted(sources.keys() - self.sources.keys()),
            "fields": [
                key for key in fields if manifest.get(key) != self.manifest.get(key)
            ],
        }


class AppStore:
    """File-backed apps, one directory each; deleting it removes everything."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.lock = asyncio.Lock()
        self.drafts: dict[tuple[ChatScope, str], Draft] = {}
        self.pages: dict[tuple[str, str, str], dict] = {}

    def active_draft(self, scope: ChatScope, app_id: str) -> Draft | None:
        draft = self.drafts.get((scope, app_id))
        return draft if draft and draft.active else None

    def current(self, app_id: str, scope: ChatScope | None = None) -> Draft:
        if scope and (draft := self.active_draft(scope, app_id)):
            return draft
        record = self.get(app_id)
        directory = self._dir(app_id)
        sources = {}
        for name in record["scripts"]:
            try:
                sources[name] = (directory / "scripts" / name).read_text("utf-8")
            except FileNotFoundError:
                # A failed write may leave the manifest ahead of the files being repaired.
                continue
        return Draft(record, self.html(app_id), sources)

    @staticmethod
    def _select_records(
        records: list[dict],
        *,
        limit: int | None = None,
        before: str | None = None,
        after: str | None = None,
    ) -> list[dict]:
        if after:
            records = [record for record in records if record.get("at", "") > after]
        if before:
            records = [record for record in records if record.get("at", "") < before]
        if limit is not None:
            if limit <= 0:
                return []
            records = records[-limit:]
        return records

    def history(
        self,
        app_id: str,
        draft: Draft | None,
        *,
        limit: int | None = None,
        before: str | None = None,
        after: str | None = None,
    ) -> list[dict]:
        if not draft:
            return self.read_data(app_id, limit=limit, before=before, after=after)
        saved = (
            self.read_data(app_id, limit=limit, before=before, after=after)
            if "created_at" in draft.manifest
            else []
        )
        pending = self._select_records(
            draft.records,
            before=before,
            after=after,
        )
        return self._select_records(
            saved + pending,
            limit=limit,
        )

    def _dir(self, app_id: str) -> Path:
        if not APP_ID.match(str(app_id)):
            raise AppError("应用不存在。")
        path = self.root / app_id
        if not (path / "manifest.json").is_file():
            raise AppError("应用不存在。")
        return path

    def save(
        self,
        manifest: dict,
        html: str,
        scripts: dict[str, str],
        *,
        app_id: str | None = None,
    ) -> dict:
        """Create an app, or replace an existing app's page, scripts and manifest.

        Existing data records are kept.
        """
        if not isinstance(html, str) or not html.strip():
            raise AppError("页面 HTML 不能为空。")
        if app_id:
            path = self._dir(app_id)
            previous = self.get(app_id)
        else:
            app_id = manifest.get("id") or uuid.uuid4().hex
            if not APP_ID.fullmatch(app_id) or (self.root / app_id).exists():
                raise AppError("应用 ID 无效。")
            path = self.root / app_id
            previous = {"created_at": _now()}
        record = {
            **manifest,
            "id": app_id,
            "created_at": previous["created_at"],
            "updated_at": _now(),
            "cron_job_id": previous.get("cron_job_id"),
        }
        scripts_dir = path / "scripts"
        if scripts_dir.exists():
            shutil.rmtree(scripts_dir)
        scripts_dir.mkdir(parents=True)
        for file, source in scripts.items():
            (scripts_dir / file).write_text(source, encoding="utf-8")
        (path / "index.html").write_text(html, encoding="utf-8")
        self._write_manifest(path, record)
        return record

    def _write_manifest(self, path: Path, record: dict) -> None:
        temporary = path / "manifest.json.tmp"
        temporary.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path / "manifest.json")

    def get(self, app_id: str) -> dict:
        return json.loads((self._dir(app_id) / "manifest.json").read_text("utf-8"))

    def update(self, app_id: str, **fields) -> dict:
        record = {**self.get(app_id), **fields, "updated_at": _now()}
        self._write_manifest(self._dir(app_id), record)
        return record

    def rename(self, app_id: str, name: object) -> dict:
        return self.update(app_id, name=_name(name))

    def all(self) -> list[dict]:
        if not self.root.is_dir():
            return []
        apps = []
        for path in self.root.iterdir():
            if APP_ID.match(path.name) and (path / "manifest.json").is_file():
                apps.append(self.get(path.name))
        return sorted(apps, key=lambda app: app["created_at"])

    def html(self, app_id: str) -> str:
        return (self._dir(app_id) / "index.html").read_text("utf-8")

    def app_dir(self, app_id: str) -> Path:
        return self._dir(app_id)

    def script_path(self, app_id: str, file: str) -> Path:
        """Return a script registered in this app's manifest, and nothing else."""
        if file not in self.get(app_id)["scripts"]:
            raise AppError(f"脚本 {file} 不在应用清单中。")
        return self._dir(app_id) / "scripts" / file

    def read_data(
        self,
        app_id: str,
        *,
        limit: int | None = None,
        before: str | None = None,
        after: str | None = None,
    ) -> list[dict]:
        if limit is not None and limit <= 0:
            return []
        path = self._dir(app_id) / "data.jsonl"
        if not path.is_file():
            return []
        records = deque(maxlen=limit if limit and limit > 0 else None)
        with path.open(encoding="utf-8") as file:
            for line in file:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if after and record.get("at", "") <= after:
                    continue
                if before and record.get("at", "") >= before:
                    continue
                records.append(record)
        return list(records)

    def _storage_path(self, app_id: str, owner: str) -> Path:
        owner_id = hashlib.sha256(owner.encode("utf-8")).hexdigest()
        directory = self._dir(app_id) / "storage"
        directory.mkdir(exist_ok=True)
        return directory / f"{owner_id}.json"

    def read_storage(self, app_id: str, owner: str, key: str) -> dict:
        path = self._storage_path(app_id, owner)
        if not path.is_file():
            return {"found": False, "value": None}
        try:
            values = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError) as exc:
            raise AppError("工作台存储无法读取。") from exc
        if not isinstance(values, dict):
            raise AppError("工作台存储格式无效。")
        return {"found": key in values, "value": values.get(key)}

    def write_storage(self, app_id: str, owner: str, key: str, value: object) -> None:
        path = self._storage_path(app_id, owner)
        try:
            values = json.loads(path.read_text("utf-8")) if path.is_file() else {}
            if not isinstance(values, dict):
                raise ValueError("storage is not an object")
            values[key] = value
            encoded = json.dumps(values, allow_nan=False, ensure_ascii=False)
        except (OSError, TypeError, ValueError) as exc:
            raise AppError("工作台存储内容不是合法 JSON。") from exc
        temporary = path.with_suffix(".tmp")
        temporary.write_text(encoded, encoding="utf-8")
        temporary.replace(path)

    def remove_storage(self, app_id: str, owner: str, key: str) -> None:
        path = self._storage_path(app_id, owner)
        if not path.is_file():
            return
        try:
            values = json.loads(path.read_text("utf-8"))
            if not isinstance(values, dict):
                raise ValueError("storage is not an object")
            values.pop(key, None)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(
                json.dumps(values, allow_nan=False, ensure_ascii=False),
                encoding="utf-8",
            )
            temporary.replace(path)
        except (OSError, TypeError, ValueError) as exc:
            raise AppError("工作台存储无法更新。") from exc

    @staticmethod
    def data_record(value: object, date: str | None = None) -> dict:
        record = {
            "date": str(date or datetime.now().date().isoformat())[:32],
            "at": _now(),
            "value": value,
        }
        json.dumps(record, allow_nan=False, ensure_ascii=False)
        return record

    def append_records(self, app_id: str, records: list[dict]) -> None:
        with (self._dir(app_id) / "data.jsonl").open("a", encoding="utf-8") as file:
            for record in records:
                file.write(json.dumps(record, ensure_ascii=False) + "\n")

    def append_data(self, app_id: str, value: object, date: str | None = None) -> dict:
        """Append one dated record; earlier records are never rewritten."""
        record = self.data_record(value, date)
        self.append_records(app_id, [record])
        return record

    def delete(self, app_id: str) -> dict:
        record = self.get(app_id)
        for key in list(self.drafts):
            if key[1] == app_id:
                del self.drafts[key]
        shutil.rmtree(self._dir(app_id))
        return record
