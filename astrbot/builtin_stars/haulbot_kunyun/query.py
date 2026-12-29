"""Build Kunyun screen requests and project their results."""

import re
from collections import Counter
from typing import Any

from .catalog import (
    ARRIVAL_FIELDS,
    MAX_PAGE,
    ORDER_DATES,
    ORDER_PAGES,
    PAGES,
    READS,
    REMARK_FIELDS,
    check_page,
    identifier,
    invalid,
    is_arrival_detail,
    malformed,
    parse_value,
    project,
    rows,
    timestamp,
)
from .client import Client


def matches(row: dict, number: str, *keys: str) -> bool:
    return any(
        number == part.strip()
        for k in keys
        for part in str(row.get(k) or "").split(",")
    )


async def _order_routes(
    client: Client, filters: dict, page: int, size: int
) -> tuple[list[dict], int | None]:
    # The screen sends overseas IDs, but the route belongs to the freight ID when present.
    orders, total = await _read(client, "O11", filters, page, size)
    if not orders:
        return [], total
    ids = [identifier(row.get("id")) for row in orders]
    if len(ids) > size:
        raise malformed()
    keys = [identifier(row.get("freightOrderId") or row["id"]) for row in orders]
    routes, _ = rows(
        await client.fetch("O11.routes", {"ids": ids, **READS["O11.routes"].defaults}),
        "list",
    )
    owners = Counter(keys)
    matching = {}
    for route in routes:
        key = identifier(route.get("orderId"))
        if key not in owners or str(route.get("orderType", 4)) != "4":
            raise malformed()
        matching.setdefault(key, []).append(route)
    result = []
    for row, key in zip(orders, keys, strict=True):
        item = {k: row[k] for k in ("id", "freightOrderId", "orderNumber") if k in row}
        candidates = matching.get(key, [])
        if owners[key] != 1 or len(candidates) > 1:
            item["match"] = "归属不唯一"
        elif not candidates:
            item["match"] = "未返回路由"
        else:
            route = candidates[0]
            item.update(
                {
                    k: route[k]
                    for k in ("orderId", "routeTitleCn", "orderType", "routeTime")
                    if k in route
                }
            )
            item["match"] = (
                "货运订单 ID" if row.get("freightOrderId") else "海外订单 ID"
            )
        result.append(item)
    return result, total


async def _read(
    client: Client, action: str, filters: dict, page: int, size: int
) -> tuple[list[dict], int | None]:
    spec = READS[action]
    params: dict[str, Any] = spec.parameters(filters, page, size)
    parent, _, operation = action.partition(".")
    order_tab = operation if parent in ORDER_PAGES else ""
    if action == "O11.routes":
        return await _order_routes(client, filters, page, size)
    if action == "O06":
        if params["orderStatus"] == 15:
            del params["orderStatus"]
            params["notInOrderStatus"] = [0]
        elif params["orderStatus"] == -1:
            del params["orderStatus"]
            params["orderStatusList"] = [-1, 16]
    if action == "O07" and "tabStatus" in params and "viewStatusId" in params:
        raise invalid("固定页签和自定义页签只能选择一种。")
    if action == "O08" and params.get("orderStatusTab") in (6, 20):
        params["holdStatus"] = int(params["orderStatusTab"] == 20)
        params["orderStatusTab"] = 6
    if action == "O08.group":
        if params["deliveryType"] == 2:
            if not params.get("carrierCode"):
                raise invalid("请用货物跟踪分组的快递商代码展开明细。")
            params.update(addressType=None, destPlatformCode=None, destPlatformId=None)
        else:
            params["carrierCode"] = ""
    if action == "O11" and "dateTimes" in params:
        if params.setdefault("dateType", "1") == "selfCompleteTime":
            del params["dateType"]
            params["selfCompleteTime"] = params.pop("dateTimes")
    if action in {"W15", "W15.counts"}:
        if params.get("status") == 5:
            del params["status"]
            params["rejectStatus"] = 1
        elif params.get("status") == 7:
            del params["status"]
            params["ifPayFinish"] = False
    if action == "W24":
        params["isClosed"] = int(params["statisticsStatus"] == 6)
        if params["isClosed"]:
            del params["statisticsStatus"]
    if order_tab in {"receivables", "payables"}:
        fees, _ = await _read(client, parent + ".fees", {"id": params.pop("id")}, 1, 1)
        if not fees:
            return [], 0
        params["feeId"] = identifier(fees[0].get("id"))
    if action == "W05.fba":
        requested = set(params["planIds"])
        selected, _ = await _read(
            client,
            "W05",
            {
                **{k: v for k, v in params.items() if k in PAGES["W05"].filters},
                "orderNumbers": params["orderNumber"],
            },
            1,
            MAX_PAGE,
        )
        relevant = [r for r in selected if str(r.get("id")) in requested]
        if {str(r["id"]) for r in relevant} != requested or not all(
            str(r.get("orderNumber")) == params["orderNumber"] for r in relevant
        ):
            raise invalid("计划、系统 SO 与预约出库仓库不一致，请先查询 W05 核对。")
        packages, _ = await _read(
            client, "W05.packages", {"planIds": params["planIds"]}, 1, size
        )
        fb = {
            parse_value("key", code)
            for item in packages
            for code in re.split(r"[,，\s]+", str(item.get("fbaNo") or ""))
            if code
        }
        if not fb:
            return [], 0
        params = {
            "orderList": [
                {"orderNumber": params["orderNumber"], "fbaNoList": sorted(fb)}
            ]
        }
    body = (
        params["ids"]
        if action == "O08.quantities"
        else (params["planIds"] if action == "W05.pallets" else params)
    )
    batch, total = rows(await client.fetch(action, body), spec.shape, action)
    for row in batch:
        if action == "O08.group" and str(row.get("orderId")) != params["orderId"]:
            raise malformed()
        if (order_tab in {"fees", "plans"} or action == "W15.fees") and str(
            row.get("orderId")
        ) != params["id"]:
            raise malformed()
        if (
            action in {"V02.detail", "V05.detail", "W15.detail"}
            or order_tab in {"detail", "logs"}
        ) and str(row.get("id")) != params["id"]:
            raise malformed()
        if order_tab == "logs":
            if str(row.get("orderStatus")) == "101":
                raise invalid("该订单当前状态不提供操作日志。")
            if "logList" not in row:
                raise malformed()
            logs = row["logList"]
            return rows([] if logs is None else logs, "list")
        if order_tab in {"sorting", "scans", "pallets", "abnormal"}:
            if row.get("containerNo") != params["containerNo"]:
                raise malformed()
            if (
                "orderNumber" in params
                and row.get("orderNumber") != params["orderNumber"]
            ):
                raise malformed()
        if (
            order_tab == "files"
            and row.get("orderId") is not None
            and not matches(row, params["orderId"], "orderId")
        ):
            raise malformed()
        if action in {"V05.replies", "O11.exceptions", "O08.po"}:
            key, field = {
                "V05.replies": ("workOrderId", "workOrderId"),
                "O11.exceptions": ("overseaOrderId", "overseaOrderId"),
                "O08.po": ("orderNumber", "soNumber"),
            }[action]
            if row.get(field) is not None and not matches(row, params[key], field):
                raise malformed()
        if action == "W05.packages" and str(row.get("planId")) not in params["planIds"]:
            raise malformed()
        if action == "W05.fba" and row.get("orderNumber") != filters["orderNumber"]:
            raise malformed()
        if (
            action == "W05.pallets"
            and row.get("planId")
            and str(row["planId"]) not in params["planIds"]
        ):
            raise malformed()
        if (
            action == "O08.packages"
            and str(row.get("deliveryPlanOrderId")) != params["id"]
        ):
            raise malformed()
        if (
            order_tab in {"receivables", "payables"}
            and "feeId" in row
            and str(row["feeId"]) != params["feeId"]
        ):
            raise malformed()
        if action.endswith("routes"):
            owner = (
                "bindId"
                if action in {"O06.routes", "W15.routes"} or order_tab == "plan_routes"
                else "orderId"
            )
            if str(row.get(owner)) not in params["ids"] or (
                row.get("orderType") is not None
                and str(row["orderType"]) != str(params["orderType"])
            ):
                raise malformed()
        if action == "V01" and str(row.get("truckNumber")) != params["truckNumber"]:
            raise malformed()
        for key in ("warehouseId", "startWarehouseId"):
            if (
                key in params
                and row.get(key) is not None
                and str(row[key]) != client.session.warehouse(params[key])
            ):
                raise malformed()
    return batch, total


def source(action: str) -> dict:
    page = PAGES[action.split(".")[0]]
    spec = READS[action]
    return {
        "system": "鲲运实时",
        "menu": page.menu,
        "page": page.title,
        "operation": spec.title,
        "action": action,
        "endpoint": spec.endpoint,
        "queriedAt": timestamp(),
    }


async def view(
    client: Client, action: str, filters: dict, page: int, size: int, fields: list[str]
) -> dict:
    check_page(page, size)
    if action not in READS:
        raise invalid("仅支持三个指定菜单内的查询。")
    spec = READS[action]
    if any(k not in spec.fields for k in fields):
        raise invalid("存在未开放字段，请用 describe 查看可选字段。")
    batch, total = await _read(client, action, filters, page, size)
    offset = (page - 1) * size
    start = 0 if spec.shape == "page" or spec.paged else offset
    window = batch[start : start + size]
    labels = spec.fields
    if window and is_arrival_detail(action, window[0]):
        labels = labels | ARRIVAL_FIELDS
    selected = (
        {k: labels[k] for k in fields}
        if fields
        else {
            k: v
            for k, v in labels.items()
            if k not in REMARK_FIELDS and not k.startswith("deliveryPlanList[].")
        }
    )
    result = []
    partial = False
    for row in window:
        record, clipped = project(action, row, selected)
        result.append(record)
        partial |= clipped
    metadata = source(action)
    if total is None and action + ".counts" in READS:
        metadata["countAction"] = action + ".counts"
    if action == "O11.routes" and any(row["match"] == "归属不唯一" for row in window):
        partial = True
    if action in {"O11", "O11.routes"} and "dateTimes" in filters:
        metadata["dateType"] = ORDER_DATES[str(filters.get("dateType", "1"))]
    if any(
        spec.filters[key][0] == "period" and isinstance(value[0], str)
        for key, value in filters.items()
    ):
        metadata["dateZone"] = "Asia/Shanghai (UTC+08:00)"
    filters = {
        k: v for k, v in spec.defaults.items() if k in spec.filters and v != []
    } | filters
    return {
        "source": metadata,
        "filters": filters,
        "filterLabels": {key: spec.filters[key][1] for key in filters},
        "fields": {
            k: v
            for k, v in selected.items()
            if any(k.split(".")[0].removesuffix("[]") in r for r in result)
        },
        "page": page,
        "pageSize": size,
        "returned": len(result),
        "total": total,
        "partial": partial or page > 1 or total is None or len(result) < total,
        "rows": result,
    }
