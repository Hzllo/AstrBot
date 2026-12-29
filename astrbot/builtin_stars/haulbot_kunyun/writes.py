"""Authorize and submit a single console operation using the configured account."""

import httpx

from .catalog import (
    MAX_PAGE,
    PAGES,
    READS,
    QueryError,
    identifier,
    invalid,
    is_claimed,
    rows,
)
from .client import API, Client, read_json, request_json
from .commands import (
    COMMANDS,
    DELIVERY,
    FOLLOW,
    MAX_UPLOAD,
    ORDER,
    PARTS,
    TRANSFER,
    UPLOADS,
    build_request,
    outcome,
    target_limit,
    validate,
)

BUTTONS = {
    "O01.type_edit": "oversea-work-order-configuration:edit",
    "O02.create": "oversea:value-added-service-hw:add",
    "O02.edit": "oversea:value-added-service-hw:edit",
    "O02.void": "oversea:value-added-service-hw:Invalid",
    "O02.delete": "oversea:value-added-service-hw:delete",
    "O05.add": "po:add",
    "O05.save": "po:update",
    "O05.screen": "po:submitforscreening",
    "O06.pick": "shipping_order-transfer-order:createTaskOrder",
    "O06.repair": "shipping_order-transfer-order:createRepairOrder",
    "O06.reassign": "shipping_order-transfer-order:batchSalesUser",
    "O06.follow": "oversea:log",
    "O07.create": "oversea:createOrder",
    "O07.follow": "oversea:log",
    "O08.route_add": "oversea-cargo-tracking:batch-add-route",
    "O08.route_edit": "oversea-cargo-tracking:batch-edit-route",
    "O09.follow": "oversea:log",
    "O11.create": "oversea:createOrder",
    "O14.upload": "oversea:amazon-transfer:upload-apply",
    "O14.generate": "oversea:amazon-transfer:transfer-file",
    "O14.confirm": "oversea:amazon-transfer:transfer-confirm",
    "O15.add": "oversea:amazon-dw:add",
    "O15.batch": "oversea:amazon-dw:batchAdd",
    "W02.claim": "oversea_wms:value-added-service-yc:claim",
    "W02.print": "oversea_wms:value-added-service-yc:print",
    "W04.schedule": "wms:oversea-parking-dispatch:save",
    "W05.follow": "overseaWMS:log",
    "W15.follow": "overseaWMS:log",
    "W15.save": "outgoing:batch:detail-delete",
    "W15.payment": "wms:outbound-batch:update_status",
    "W15.allocate": "outgoing-batch:batch-slot",
    "W15.route_add": "outgoing-batch:route outgoing-batch:add-route",
    "W15.route_edit": "outgoing-batch:route outgoing-batch:edit-route",
    "W15.submit": "wms:outbound-batch:submit_outgoing_batch",
    "W15.cancel": "wms:outbound-batch:cancel_outgoing_batch",
    "W16.add": "oversea_wms:park-management:add",
    "W16.edit": "oversea_wms:park-management:update",
    "W16.delete": "oversea_wms:park-management:delete",
    "W21.add": "oversea-wms-auto-slot-add",
    "W21.import": "oversea-wms-auto-slot-import",
    "W22.wave": "oversea-wms-auto-unstuff-plan-wave-create",
    "W22.append": "oversea-wms-auto-unstuff-plan-add-container",
    "W22.chute": "oversea-wms-auto-unstuff-plan-batch-change",
}
for page in ("O10", "W05"):
    for index, mode in enumerate(("delivery", "transfer", "truck"), 1):
        BUTTONS[f"{page}.{mode}"] = f"booking-out:create{index}"


TITLES = {
    "create": "创建",
    "edit": "编辑",
    "add": "新增",
    "save": "保存",
    "delete": "删除",
    "type_create": "创建工单类型",
    "type_edit": "编辑工单类型",
    "type_status": "启用或停用工单类型",
    "void": "作废",
    "unpack": "更新预计拆柜时间",
    "screen": "提交筛查",
    "pick": "创建作业单",
    "repair": "创建补单",
    "reassign": "批量修改销售人员",
    "void_labels": "批量作废面单",
    "follow": "添加跟进记录",
    "batch": "批量修改",
    "route_add": "批量新增路由",
    "route_edit": "批量修改路由",
    "area": "保存派送区域",
    "edit_area": "批量修改派送区域",
    "push_tms": "推送至 TMS",
    "email": "发送邮件",
    "progress": "推进海外订单状态",
    "arrival": "更新实际抵仓时间",
    "upload": "上传转仓申请",
    "generate": "批量生成转仓文件",
    "confirm": "上传转仓确认文件",
    "window": "修改送货窗口",
    "check_in": "登记提货",
    "set": "设置提货预约",
    "delivery": "创建派送批次",
    "transfer": "创建调拨批次",
    "truck": "创建车次",
    "claim": "认领作业",
    "print": "生成增值拣货单",
    "schedule": "保存出库调度",
    "transfer_fba": "批量转 FBA",
    "stock": "设置库位库存标记",
    "payment": "修改付款状态",
    "allocate": "分配格口",
    "submit": "提交预出库批次",
    "cancel": "取消预出库批次",
    "import": "导入格口配置",
    "wave": "生成波次",
    "append": "追加工作单",
    "chute": "批量修改格口",
}


def _hint(action: str) -> str:
    cmd = COMMANDS[action]
    if action in UPLOADS:
        formats = "、".join(UPLOADS[action])
        limit = "申请文件需表头及 1 到 20 行数据。" if action == "O14.upload" else ""
        return f"file 填本条消息中唯一的 {formats} 附件名，最大 {MAX_UPLOAD // 1024**2} MiB。{limit}"
    if cmd is ORDER:
        return "productType 为 1、2 时需 orderType、deliveryType、countryCode，1 另需 cocType、isHasBracket。1、5 需 cabinetPickUpType，5 上门提货需 deliveryAddress。计划行 deliveryType 为 2 时需 carrierCode。"
    if cmd in (DELIVERY, TRANSFER):
        return "sourceType 为 1 或 2，尾货需非空 cartonNoList。有 deviceId 时 chuteNo 和 chuteGroup 二选一。"
    if action in {"O02.create", "O02.edit"}:
        return "海外 createChannel 为 4，submit 是布尔值。类型 1–6、7–10、11–14、15–16、17–20、21 依次对应类别 1–6。类型 21 需 instructionExt.operationDesc，其余需 lines。类型 1、2、7–20 需 finishHandleType。1、2 必须填写 destAddresses，1 要填 lineExt.redirectQty，2 需给每个地址填写 qty。"
    if action.endswith((".route_add", ".route_edit")):
        return "routeTime 用毫秒，routeDate 用 YYYY/MM/DD HH:mm:ss。customerVisible、nodeCompletionStatus 为 0 或 1，synType 为 0。"
    return {
        "O01.create": "status 为 1 保存草稿或 2 提交，priority 为 1、2、3。仓库指令 workCategoryId 为 1，需 latestCompletionTime，格式 YYYY-MM-DD HH:mm:ss。",
        "O01.type_status": "status 为 0 或 1。",
        "O05.add": "仅同一 SO、同一柜，FBA 和 PO 组合不能重复。",
        "O07.batch": "时间用毫秒。仓库、提柜供应商和派送供应商名称须与相应 ID 一起提交。",
        "O11.batch": "时间用毫秒，estDismantlingOutputTime 取所选日期的零时。仓库、提柜供应商和派送供应商名称须与相应 ID 一起提交。",
        "O09.create": "仅创建指令。taskType 为 1、2、3 时需 additionalServicesList，5 为暂扣。",
        "O10.email": "to_emails、cc_emails 用地址数组。核实模板、收件人、抄送和正文后发送。",
        "O11.progress": "先查当前状态。目标 status 可为 202、203、204、205、206、207、208、210。除 202、208 外需毫秒 dateTime。仅 205、208 可带已上传的单个 PDF、JPG 或 PNG 文件记录。",
        "O13.create": "estAvailableCycle 是 1 到 9999 的整数。",
        "O13.edit": "estAvailableCycle 是 1 到 9999 的整数。",
        "O15.batch": "edd 用 YYYY-MM-DD HH:mm:ss。异步处理，受理后需回查。",
        "O15.window": "用 O15 查同一货件，卖家同意修改时才可从 deliveryWindowOptions 选取时间段 ID。",
        "V01.check_in": "先用 truckNumber 查 V01 核实 id。登记时间取提交时间，outboundLatestEndTime 用毫秒。",
        "V04.set": "日期数组用 YYYY-MM-DD，isOpen 为布尔值，maxAppointmentEarlyUnit 用 hours 或 days，hour 为 0 到 23。",
        "V05.save": "processType 为 1、2、3。类型 3 必填 processContent，最多 250 字。",
        "W02.print": "仅为已有拣货单请求生成 PDF，不下载、回传链接或调用本机打印机。",
        "W02.claim": "须为待作业且未被领取的记录。",
        "W05.transfer_fba": "仅限 Amazon 平台，先核对目标仓代码和地址。",
        "W15.save": "用 W15.detail 核对计划 ID。仅提交要修改的计划行，inboundPlanList 如提供则替换该行的完整非空仓位列表。",
        "W15.payment": "orderIds 填出库批次 ID，paymentStatus 为 0 或 1。",
        "W15.allocate": "chuteNo 和 chuteGroup 二选一。",
        "W20.edit": "只编辑预约资料，保留当前预约状态和关联批次。",
        "W21.add": "chuteNo 仅限数字。功能类型 2 需 sortableChuteGroup，分组用逗号分隔。",
        "W21.edit": "chuteNo 仅限数字。功能类型 2 需 sortableChuteGroup，分组用逗号分隔。",
        "W22.chute": "waveNos 传所选波次号数组，ids 用 W22 返回的 items[].id，所选柜号须属于同一设备。不可填波次主键。",
    }.get(action, "")


def describe(action: str, resources: dict[str, str]) -> dict:
    if not action:
        return {
            code: PAGES[page].title + " · " + TITLES[operation]
            for code in COMMANDS
            for page, operation in [code.split(".")]
            if page in resources
        }
    page, _, operation = action.partition(".")
    if action not in COMMANDS or page not in resources:
        raise QueryError("denied", "未登记此写操作或当前鲲运账号没有对应菜单权限。")
    cmd = COMMANDS[action]
    spec = {
        "action": action,
        "title": TITLES[operation],
        "page": PAGES[page].title,
        "required": cmd.required.split(),
        "optional": cmd.optional.split(),
    }
    if cmd.target:
        spec.update(target=cmd.target, maxTargets=target_limit(action))
    if action in PARTS:
        spec["parts"] = {
            key: {"required": req.split(), "optional": opt.split()}
            for key, (req, opt) in PARTS[action].items()
        }
    if hint := _hint(action):
        spec["hint"] = hint
    return spec


def _editable(action: str, form: dict, row: dict) -> bool:
    status = str(row.get("status"))
    if action in {"O07.batch", "O11.batch"}:
        return (
            row.get("orderStatus") is not None
            and str(row["orderStatus"]) != "101"
            and not row.get("isLock")
        )
    if action == "O11.progress":
        # A pickup goes to the warehouse for stripping, or directly to appointment.
        current = str(row.get("overseaStatus"))
        if current == "202":
            return form["status"] == {"1": 203, "2": 206}.get(
                str(row.get("deliveryType"))
            )
        return form["status"] == {
            "201": 208,
            "208": 202,
            "203": 204,
            "205": 210,
            "206": 207,
            "207": 205,
        }.get(current)
    if action == "O02.edit":
        return status in {"1", "2"} or (
            status == "9" and str(row.get("peerOrderNumber") or "").strip() in {"", "-"}
        )
    if action == "O02.delete":
        return status == "1"
    if action == "O02.void":
        return status in {"2", "4"}
    if action == "O06.pick":
        return str(row.get("orderStatus")) == "2"
    if action == "W02.claim":
        return status == "5" and not is_claimed(row)
    if action in {"W20.edit", "O01.type_edit"}:
        return status in {"0", "1"}
    if action == "O15.window":
        options = row.get("deliveryWindowOptions")
        return (
            row.get("fbaNo") == form["fbaNo"]
            and row.get("sellerAllowCarrierUpdateDw") == 1
            and isinstance(options, list)
            and any(
                isinstance(option, dict)
                and option.get("deliveryWindowOptionId") is not None
                and str(option["deliveryWindowOptionId"])
                == str(form["deliveryWindowOptionId"])
                for option in options
            )
        )
    if action == "W02.print":
        return str(row.get("pickOrderNo") or "").strip() not in ("", "-")
    if action == "V01.check_in":
        return row.get("truckNumber") == form["truckNumber"] and str(
            row.get("loadStatus")
        ) in {"0", "1"}
    if action == "W15.submit":
        return status == "11"
    if action in {"W15.cancel", "W15.save"}:
        return status in {"10", "11"}
    if action == "W15.truck":
        return not row.get("truckNumber")
    return True


def _update_plans(current: object, changes: list[dict]) -> list[dict]:
    # The console saves the entire batch. Preserve rows the caller did not edit.
    if not isinstance(current, list) or not all(
        isinstance(p, dict) and p.get("id") for p in current
    ):
        raise QueryError("conflict", "未能核实该批次的入库计划。")
    by_id = {str(plan["id"]): plan for plan in current}
    if len(by_id) != len(current):
        raise QueryError("conflict", "入库计划 ID 不唯一。")
    for change in changes:
        key = str(change["id"])
        if key not in by_id:
            raise QueryError("conflict", "计划不属于该出库批次，请重新查询。")
        plan = by_id[key]
        if "inboundPlanList" in change:
            locations = {
                str(loc["locationId"]): loc["id"]
                for loc in plan.get("inboundPlanList") or []
                if isinstance(loc, dict) and loc.get("locationId") and loc.get("id")
            }
            slots = []
            for loc in change["inboundPlanList"]:
                existing = locations.get(str(loc["locationId"]))
                if "id" in loc and (
                    existing is None or str(loc["id"]) != str(existing)
                ):
                    raise QueryError("conflict", "入库仓位与该计划不符，请重新查询。")
                slots.append({**loc, "id": existing} if existing is not None else loc)
            change = {**change, "inboundPlanList": slots}
        by_id[key] = {**plan, **change, "id": plan["id"]}
    return list(by_id.values())


async def _selected(
    client: Client, code: str, filters: dict, field: str, key: str
) -> dict:
    spec = READS[code]
    data = await client.fetch(code, spec.parameters(filters, 1, MAX_PAGE))
    matches = [
        item for item in rows(data, spec.shape)[0] if str(item.get(field)) == key
    ]
    if len(matches) != 1:
        raise QueryError("conflict", "无法在当前查询结果中唯一定位目标，请重新查询。")
    return matches[0]


async def _check_chutes(
    client: Client, waves: list[str], keys: tuple[str, ...]
) -> None:
    selected = {}
    for wave in waves:
        group = await _selected(client, "W22", {"waveNo": wave}, "waveNo", wave)
        for item in group.get("items") or []:
            if isinstance(item, dict) and (key := str(item.get("id"))) in keys:
                if key in selected or not item.get("deviceName"):
                    raise QueryError("conflict", "无法核实所选柜号对应的设备。")
                selected[key] = item["deviceName"]
    if set(selected) != set(keys) or len(set(selected.values())) != 1:
        raise QueryError("conflict", "所选柜号必须属于指定波次和同一设备。")


async def _check_targets(
    client: Client,
    action: str,
    form: dict,
    keys: tuple[str, ...],
    headers: dict[str, str],
) -> None:
    page = action.partition(".")[0]
    group = set()
    if action == "W22.chute":
        return await _check_chutes(client, form["waveNos"], keys)
    for key in keys:
        if page in {"O07", "O11", "V02", "V05", "W15"} and action != "W15.route_edit":
            row = await client.fetch(page + ".detail", {"id": key})
        elif page in {"O02", "W02"}:
            module = "oms" if page == "O02" else "wms"
            row = await request_json(
                client.http,
                client.check,
                "GET",
                API + f"/admin-api/{module}/lvas-instruction-order/getDetails",
                headers=headers,
                payload={"id": key},
            )
        elif action == "O06.pick":
            row = await request_json(
                client.http,
                client.check,
                "GET",
                API + "/admin-api/oms/transfer-order/details/" + identifier(key),
                headers=headers,
            )
        elif action == "V01.check_in":
            row = await client.fetch(page, {"truckNumber": form["truckNumber"]})
        elif action == "W20.edit":
            row = await request_json(
                client.http,
                client.check,
                "GET",
                API + "/admin-api/wms/platform-appointment/get/" + identifier(key),
                headers=headers,
            )
        elif action in {"O01.type_edit", "O15.window"}:
            code = "O01.types" if page == "O01" else "O15"
            filters = {} if page == "O01" else {"fbaNoList": [form["fbaNo"]]}
            row = await _selected(client, code, filters, "id", key)
        else:
            return
        if (
            not isinstance(row, dict)
            or str(row.get("id")) != key
            or not _editable(action, form, row)
        ):
            raise QueryError(
                "conflict",
                "目标记录不存在、归属不符或当前状态不允许此操作，请重新查询。",
            )
        if (
            row.get("warehouseId")
            and str(row["warehouseId"]) not in client.session.warehouses
        ):
            raise QueryError("denied", "当前鲲运账号无目标仓库权限。")
        if action == "W15.save":
            form["deliveryPlanList"] = _update_plans(
                row.get("deliveryPlanList"), form["deliveryPlanList"]
            )
        if action in {"W20.edit", "O01.type_edit"}:
            form["status"] = row["status"]
            if action == "W20.edit" and "batchNumber" in row:
                form["batchNumber"] = row["batchNumber"]
        if action == "V05.save":
            for field in ("rejectType", "rejectTime", "rejectReason", "fileList"):
                if field not in row:
                    raise QueryError("conflict", "无法核实原拒收信息，请重新查询。")
                form[field] = row[field]
        if action == "W15.truck":
            group.add((row.get("supplierId"), row.get("carNo"), row.get("loadDock")))
            if len(group) > 1:
                raise QueryError(
                    "conflict", "创建车次的批次需具有相同的供应商、车牌和装车口。"
                )


async def execute(client: Client, action: str, form: dict) -> dict:
    page = action.partition(".")[0]
    generation = client.session.generation
    form = form.copy()
    try:
        keys = validate(action, form)
    except (KeyError, ValueError, TypeError, OverflowError, RecursionError):
        raise invalid("写入参数无效，请用 describe 核对该操作的表单。") from None
    for row in [form, *form.get("items", []), *form.get("detailList", [])]:
        for key in (
            "warehouseId",
            "startWarehouseId",
            "destWarehouseId",
            "processWarehouseId",
        ):
            if (
                row.get(key) is not None
                and str(row[key]) not in client.session.warehouses
            ):
                raise QueryError("denied", "当前鲲运账号无对应仓库权限。")
    if action == "W01.delivery" and any(
        str(row.get("warehouseId", form["warehouseId"])) != str(form["warehouseId"])
        for row in form["detailList"]
    ):
        raise QueryError("conflict", "待出库明细需属于同一仓库。")
    if action in {"O07.batch", "O11.batch"} and "warehouseId" in form:
        name = client.session.warehouses[str(form["warehouseId"])]
        if form.get("warehouseName", name) != name:
            raise QueryError("conflict", "仓库名称和 ID 不一致。")
        form["warehouseName"] = name
    headers = client.headers(page)
    button = BUTTONS.get(action)
    if action == "O01.type_status":
        button = "oversea-work-order-configuration:" + (
            "update1" if form["status"] == 1 else "update2"
        )
    if button:
        if not set(button.split()) <= await client.permissions(headers):
            raise QueryError("denied", "当前鲲运账号无此操作权限。")
    await _check_targets(client, action, form, keys, headers)

    actor = None
    if COMMANDS[action] is FOLLOW or action in {"O10.email", "O10.area"}:
        actor = await request_json(
            client.http,
            client.check,
            "GET",
            API + "/pp-api/system/oauth2/user/get",
            headers=headers,
        )
        if not isinstance(actor, dict) or not actor.get("id"):
            raise QueryError("denied", "无法核实鲲运操作人。")
    try:
        request = build_request(action, form, keys, actor)
        await request.aread()
    except (KeyError, ValueError, TypeError, OverflowError, RecursionError):
        raise invalid("写入参数无效，请用 describe 核对该操作的表单。") from None
    client.check()
    if generation != client.session.generation or headers != client.headers(page):
        return {"state": "conflict"}
    request.headers.update(headers)
    client.write_started = True
    try:
        response = await client.http.send(request, stream=True, follow_redirects=False)
        try:
            body = await read_json(response) if response.status_code == 200 else None
            if response.status_code == 401 or (
                isinstance(body, dict) and body.get("code") == 401
            ):
                # Reauthenticate on the next operation, never replay this one.
                client.session.expire(generation)
            return outcome(action, response.status_code, body, keys)
        finally:
            await response.aclose()
    except (httpx.HTTPError, TimeoutError, QueryError, ValueError, RecursionError):
        return {"state": "unknown"}
