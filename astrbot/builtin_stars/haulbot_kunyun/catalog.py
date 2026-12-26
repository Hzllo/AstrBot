"""Closed read catalog. API paths, request shapes and projections belong to the plugin."""

import json
import math
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

CST = timezone(timedelta(hours=8))
ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")
MAX_PAGE = 50
ORDER_LABELS = {
    "overseaStatus": {
        "201": "客户DO",
        "202": "待提柜",
        "203": "待抵仓",
        "204": "待拆柜",
        "205": "待还柜",
        "206": "待预约",
        "207": "待签收",
        "208": "供应商DO",
        "209": "已签收",
        "210": "已还柜",
        "901": "待放行",
    },
    "dismantlingStatus": {"1": "未拆柜", "2": "待拆柜", "3": "拆柜中", "4": "拆柜完成"},
    "supplierStatus": {"1": "未推单", "2": "待受理", "3": "已受理", "4": "已取消"},
    "cabinetPickUpType": {"1": "代理提柜", "2": "自理卡车"},
}
ORDER_DATES = {
    "1": "ETA",
    "2": "卸船",
    "3": "提柜",
    "4": "实际抵仓",
    "5": "计划拆柜",
    "6": "拆柜完成",
    "7": "计划回仓",
    "8": "ETD",
    "9": "ATA",
    "10": "客户后台 DW",
    "11": "预报 ETA",
    "selfCompleteTime": "入库完成",
}


class QueryError(Exception):
    """Only public, non-upstream text may reach the caller."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def invalid(message: str = "筛选条件无效，请先查看该查询的参数说明。") -> QueryError:
    return QueryError("invalid_input", message)


def malformed() -> QueryError:
    return QueryError("invalid_response", "上游返回格式异常，无法确认查询结果。")


def timestamp() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def identifier(value: object) -> str:
    if type(value) not in (str, int) or not ID.fullmatch(str(value)):
        raise invalid("请提供完整的业务 ID。")
    return str(value)


def _day(value: object) -> date:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise invalid("日期须为有效的 YYYY-MM-DD。")


def _period(value: object) -> list[int]:
    if not isinstance(value, list) or len(value) != 2:
        raise invalid("日期范围需要起止两个日期或两个毫秒时间戳。")
    if all(type(x) is int and 0 <= x <= 253402300799999 for x in value):
        start, end = value
    else:
        first, last = map(_day, value)
        start = (
            int(datetime.combine(first, datetime.min.time(), CST).timestamp()) * 1000
        )
        end = (
            int(datetime.combine(last, datetime.min.time(), CST).timestamp()) * 1000
            + 86_399_999
        )
    if end < start or end - start >= 366 * 86_400_000:
        raise invalid("请检查起止顺序，单次日期范围最多 366 天。")
    return [start, end]


def parse_value(kind: str, value: Any) -> Any:
    if kind == "order_date":
        if type(value) in (int, str) and str(value) in ORDER_DATES:
            return str(value)
        raise invalid("请从订单管理的日期类型中选择。")
    if kind == "period":
        return _period(value)
    if kind == "date":
        return _day(value).isoformat()
    if kind in ("ids", "texts", "ints"):
        if not isinstance(value, list) or not 1 <= len(value) <= MAX_PAGE:
            raise invalid("单次需要 1 到 50 项。")
        return [parse_value(kind[:-1], x) for x in value]
    if kind == "id":
        return identifier(value)
    if kind in ("int", "flag"):
        if type(value) is int and (
            value in (0, 1) if kind == "flag" else -100 <= value <= 100000
        ):
            return value
        raise invalid()
    if kind == "warehouse" and type(value) is int:
        return identifier(value)
    if kind in ("key", "warehouse", "text") and isinstance(value, str):
        v = value.strip()
        if kind == "key" and not re.fullmatch(r"[\w.-][\w.-]{0,63}", v):
            raise invalid("请提供单个完整业务单号。")
        if (
            v
            and len(v) <= 256
            and v not in (".", "..")
            and v.isprintable()
            and safe_value(v, key="filter") is not None
        ):
            return v
    raise invalid()


def parse_filters(raw: str | dict) -> dict:
    if isinstance(raw, str) and len(raw) <= 8192:
        try:
            raw = json.loads(raw)
        except (ValueError, RecursionError):
            raise invalid() from None
    if (
        not isinstance(raw, dict)
        or len(raw) > 20
        or any(not isinstance(k, str) for k in raw)
    ):
        raise invalid()
    return raw


@dataclass(frozen=True)
class Read:
    title: str
    method: str
    path: str
    shape: str
    filters: dict[str, tuple[str, str]]
    fields: dict[str, str]
    menu: str = ""
    view: str = ""
    required: tuple[str, ...] = ()
    defaults: dict = field(default_factory=dict)
    paged: bool = False

    @property
    def endpoint(self) -> str:
        return f"{self.method} /admin-api{self.path}"

    def parameters(self, filters: dict, page: int, size: int) -> dict:
        if filters.keys() - self.filters.keys() or not all(
            k in filters for k in self.required
        ):
            raise invalid(
                "支持的筛选项为 "
                + ("、".join(self.filters) or "无")
                + "。必填项为 "
                + ("、".join(self.required) or "无")
                + "。"
            )
        params = dict(self.defaults)
        for key, val in filters.items():
            params[key] = parse_value(self.filters[key][0], val)
        if "dateType" in filters and "dateTimes" not in filters:
            raise invalid("选择日期类型时需要同时填写起止范围。")
        if self.shape == "page" or self.paged:
            params.update(pageNo=page, pageSize=size)
        return params


def _read_catalog() -> dict[str, Read]:
    result: dict[str, Read] = {}
    for name in ("pages.json", "details.json"):
        data = json.loads(Path(__file__).with_name(name).read_text(encoding="utf-8"))
        for code, values in data.items():
            for key in ("filters", "fields"):
                if isinstance(ref := values[key], str):
                    values[key] = getattr(result[ref], key)
            result[code] = Read(**values)
    return result


READS = _read_catalog()
PAGES = {k: v for k, v in READS.items() if v.view}


def check_page(page: int, size: int) -> None:
    if (
        type(page) is not int
        or type(size) is not int
        or not (1 <= page <= 10000 and 1 <= size <= MAX_PAGE)
    ):
        raise invalid("页码从 1 开始，每页 1 至 50 条。")


def describe(action: str, visible: set[str]) -> dict:
    if not action:
        return {k: v.menu + " · " + v.title for k, v in PAGES.items() if k in visible}
    if action not in READS or action.split(".")[0] not in visible:
        raise QueryError("denied", "该操作未开放，或当前鲲运账号没有对应菜单权限。")
    spec = READS[action]
    return {
        "title": spec.title,
        "page": PAGES[action.partition(".")[0]].title,
        "endpoint": spec.endpoint,
        "filters": {
            key: {
                "type": kind,
                "label": label,
                **({"default": spec.defaults[key]} if key in spec.defaults else {}),
            }
            for key, (kind, label) in spec.filters.items()
        },
        "required": spec.required,
        **({"dateTypes": ORDER_DATES} if "dateType" in spec.filters else {}),
        **({"codes": ORDER_LABELS} if action in {"O11", "O11.detail"} else {}),
        "fields": spec.fields,
        "details": {k: v.title for k, v in READS.items() if k.startswith(action + ".")},
    }


def safe_value(value: Any, key: str) -> Any:
    """Project scalar leaves only. Never pass objects, arbitrary HTML or links through."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        if (
            key == "id"
            or key.endswith(("Id", "No", "Number"))
            or abs(value) > 2**53 - 1
        ):
            return str(value)
        return value
    if (
        isinstance(value, str)
        and len(value) <= 500
        and not re.search(
            r"https?://|<[^>]+>|bearer\s|(?:token|password|cookie|secret|authorization|密码|令牌)\s*[:=：]|[\x00-\x08\x0b\x0c\x0e-\x1f]",
            value,
            re.I,
        )
    ):
        if key in (
            "remark",
            "title",
            "processContent",
            "replyRecord",
            "content",
            "rejectReason",
            "followUp",
        ):
            value = re.sub(
                r"[\w.+-]+@[\w.-]+\.\w+|(?<!\d)\+?\d[\d() -]{7,}\d(?!\d)",
                "[已隐藏]",
                value,
            )
        return value
    return None


def _project(row: dict, fields: dict[str, str]) -> dict:
    result = {}
    for key, label in fields.items():
        root, sep, rest = key.partition(".")
        array = root.endswith("[]")
        root = root.removesuffix("[]")
        if root not in row:
            continue
        raw = row[root]
        if sep:
            if array and isinstance(raw, list):
                values = result.setdefault(root, [{} for _ in raw[:MAX_PAGE]])
                for out, item in zip(values, raw, strict=False):
                    if isinstance(item, dict):
                        out.update(_project(item, {rest: label}))
            elif isinstance(raw, dict):
                result.setdefault(root, {}).update(_project(raw, {rest: label}))
        elif isinstance(raw, list):
            result[key] = [
                safe_value(v, key)
                for v in raw[:MAX_PAGE]
                if not isinstance(v, (list, dict))
            ]
        elif not isinstance(raw, dict):
            result[key] = safe_value(raw, key)
    return result


def rows(data: object, shape: str, action: str = "") -> tuple[list[dict], int | None]:
    if shape == "page":
        if not isinstance(data, dict):
            raise malformed()
        items = data.get("list")
        total = data.get("total")
        if isinstance(total, str) and re.fullmatch("[0-9]{1,15}", total):
            total = int(total)
        if total is not None and (type(total) is not int or total < 0):
            raise malformed()
    elif shape == "board":
        if not isinstance(data, dict):
            raise malformed()
        items = []
        for key, section in data.items():
            if action == "W04":
                if not isinstance(section, dict) or not (
                    {"list1", "list2"} & section.keys()
                ):
                    raise malformed()
                groups = [
                    (section.get("list1"), "使用中"),
                    (section.get("list2"), "排队中"),
                ]
            else:
                groups = [(section, "")]
            for group, queue in groups:
                if group is None:
                    continue
                if not isinstance(group, list) or any(
                    not isinstance(x, dict) for x in group
                ):
                    raise malformed()
                extra = (
                    {"groupName": key}
                    if action == "W12.groups"
                    else {"dockCode": key.split(",")[0], "queue": queue}
                )
                items.extend({**row, **extra} for row in group)
        total = len(items)
    elif shape == "count":
        if not isinstance(data, (str, int)) or not re.fullmatch(
            r"[0-9]{1,18}", str(data)
        ):
            raise malformed()
        items, total = [{"count": int(data)}], 1
    elif shape == "one":
        if data is not None and not isinstance(data, dict):
            raise malformed()
        items = [] if data is None else [data]
        total = len(items)
    elif shape == "list" and isinstance(data, list):
        items, total = data, len(data)
    else:
        raise malformed()
    if not isinstance(items, list) or any(not isinstance(x, dict) for x in items):
        raise malformed()
    # Some screens obtain totals separately from the page of rows.
    if shape == "page" and items and total == 0 and action + ".counts" in READS:
        total = None
    if total is not None and total < len(items):
        raise malformed()
    return items, total


def project(action: str, item: dict, fields: dict[str, str]) -> dict:
    if action in {"O11", "O11.detail"}:
        item = item.copy()
        files = item.get("fileList")
        if isinstance(files, list):
            item["hasDOFile"] = any(
                isinstance(f, dict) and f.get("fileTypeName") == "DO" for f in files
            )
        for name, codes in ORDER_LABELS.items():
            if text := codes.get(str(item.get(name))):
                item[name + "Text"] = text
        quantities = [str(item.get(k)) for k in ("actInboundQty", "boxQtySum")]
        if all(re.fullmatch(r"\d+(?:\.\d+)?", q) for q in quantities):
            item["unpackingProgress"] = " / ".join(quantities)
    return _project(item, fields)
