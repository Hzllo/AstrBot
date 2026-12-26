"""Unreleased Kunyun commands. Only exercised through an injected mock transport.

This file is outside the packaged astrbot tree. It has no login, CLI, tool or API.
Forms follow the console's request builders. No live writes or credentials.
"""

from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx


@dataclass(frozen=True)
class Command:
    method: str
    path: str
    required: str
    optional: str = ""
    target: str = ""


ORDER = Command(
    "POST",
    "/oms/oversea-order/create",
    "warehouseId containerNo deliveryPlanList",
    "warehouseName customerId customerName orderCreateType orderType productId productType productName fileList billOfLadingNo eta etd returnCabinetTime companyId companyName vessel voyage shippingCompanyId shippingCompanyName warehouseCode supplierId supplierName cabinetPickUpType deliveryAddress remark",
)
FOLLOW = Command(
    "POST",
    "/oms/order-follow-up/add-batch",
    "idList remark creatorPostName creatorDepartmentName",
    target="idList",
)
BATCH = Command(
    "PUT",
    "/oms/oversea-order/update/batch",
    "ids",
    "warehouseId warehouseName carContainerYardId carContainerYard deliverySupplierId deliverySupplierName estPickUpTime availableTime estDismantlingTime returnCabinetTime containerPickUpTime estArriveWarehouseTime estDismantlingOutputTime parkingAvailableTime cabinetDismantlingTime overseaStatus checkStatus dismantlingType",
    "ids",
)
VAS = Command(
    "POST",
    "/oms/lvas-instruction-order/create-or-update-order",
    "instructionType instructionCategory createChannel submit",
    "customerId customerName companyId companyName trunkCompanyId trunkCompanyName warehouseId warehouseName supplierId supplierName isInternalSupplier instructionReason finishHandleType remark lines destAddresses instructionExt extraServices holdDeadline",
)
ROUTE = Command(
    "PUT",
    "/oms/aireline-character/add",
    "routeCode estAvailableCycle",
    "shippingSupplierCode pod voyage shippingSupplier",
)
DOCK = Command(
    "POST",
    "/wms/domestic-dock/create",
    "warehouseId dockName parkingPosition",
    "carType equipmentId equipmentName equipmentExtraId chuteId chuteNo",
)
BOOK = Command(
    "PUT",
    "/wms/platform-appointment/add",
    "destPlatformId appointmentNumber appointmentTime",
    "destPlatformCode destPlatformName appointmentAccount appointmentType batchNumber crdd status errorStatus firstAppointmentTime followUp memo",
)
CHUTE = Command(
    "PUT",
    "/wms/chute-config/add",
    "deviceId chuteNo lineCode",
    "deviceName lineName chuteGroup chuteFunctionalType sortableChuteGroup",
)
ALLOCATE = Command(
    "PUT",
    "/wms/allocate-config/create",
    "startWarehouseId startWarehouseName startWarehouseCode destWarehouseCode",
    "destWarehouseId destWarehouseName",
)
PUSH = Command(
    "POST",
    "/oms/oversea-order-delivery-plan-appointment/push-tms",
    "idList",
    target="idList",
)
DISPATCH = Command(
    "POST",
    "/wms/outbound-batch/create-v2",
    "warehouseId warehouseName planIdList",
    "deliveryType deliveryDate loadType supplierId supplierName transportType deliveryCost appt appointmentNo destAddress remark deviceId chuteNo chuteGroup isTransferWarehouse transferWarehouseAddress batchTag cartonQty truckSize carNo loadDock memo edd dwStartTime dwEndTime",
    "planIdList.planId",
)
TYPE = Command(
    "PUT", "/oms/work-order-type/create", "workCategoryId workCategory title status"
)
ROUTE_EDIT = Command("POST", "/route/node-info/route/batch/update", "items")


def edit(command: Command, path: str = "update") -> Command:
    return Command(
        "PUT",
        command.path.rsplit("/", 1)[0] + "/" + path,
        "id " + command.required,
        command.optional,
        "id",
    )


COMMANDS = {
    "O01.create": Command(
        "PUT",
        "/oms/work-order/create",
        "title workTypeId workCategoryId status",
        "workType workCategory associatedList associatedTrackingNoType content warehouseId warehouseName latestCompletionTime fileList companyId companyName customerId customerName",
    ),
    "O01.type_create": TYPE,
    "O01.type_edit": edit(TYPE),
    "O01.type_status": Command(
        "POST", "/oms/work-order-type/update-status", "id status", target="id"
    ),
    "O02.create": VAS,
    "O02.edit": Command("POST", VAS.path, "id " + VAS.required, VAS.optional, "id"),
    "O02.void": Command(
        "POST", "/oms/lvas-instruction-order/void-order", "ids", target="ids"
    ),
    "O02.delete": Command(
        "POST", "/oms/lvas-instruction-order/delete", "ids", target="ids"
    ),
    "O03.create": ALLOCATE,
    "O03.edit": edit(ALLOCATE),
    "O03.delete": Command("DELETE", "/wms/allocate-config/delete", "id", target="id"),
    "O04.unpack": Command(
        "PUT",
        "/oms/inbound-transfer/batch-update-estimated-unpack-time",
        "ids estimatedUnpackTime",
        target="ids",
    ),
    "O05.add": Command("POST", "/oms/oversea-po-check/add/batch", "items"),
    "O05.save": Command(
        "POST", "/oms/oversea-po-check/update/batch", "items", target="items.id"
    ),
    "O05.screen": Command(
        "POST", "/oms/oversea-po-check/batch-sync", "idList", target="idList"
    ),
    "O06.pick": Command(
        "POST", "/wms/order-picking-list/batch/create", "idList", target="idList"
    ),
    "O06.repair": Command(
        "POST", "/oms/transfer-order/repair-order", "idList", target="idList"
    ),
    "O06.reassign": Command(
        "POST",
        "/oms/transfer-order/batch-update-user",
        "transferOrderIds salesUserId salesUserName",
        "salesUserServicePoint salesUserDepartmentName salesUserDepartmentId",
        "transferOrderIds",
    ),
    "O06.void_labels": Command(
        "POST", "/oms/transfer-order/order/batch-void", "items", target="items.poNumber"
    ),
    "O06.follow": FOLLOW,
    "O07.create": ORDER,
    "O07.follow": FOLLOW,
    "O07.batch": BATCH,
    "O08.route_add": Command(
        "POST",
        "/route/node-info/route/batch/create",
        "trackingList detailReqVOList",
        target="trackingList.orderId",
    ),
    "O08.route_edit": ROUTE_EDIT,
    "O09.create": Command("POST", "/wms/task/create", "data"),
    "O09.follow": FOLLOW,
    "O10.area": Command(
        "POST",
        "/chat-api/ai_mail_parser/delivery_area/batch-save",
        "updates operator_id",
    ),
    "O10.edit_area": Command(
        "POST",
        "/oms/oversea-order-delivery-plan-appointment/update-batch",
        "ids deliveryArea",
        target="ids",
    ),
    "O10.push_tms": PUSH,
    "O10.email": Command(
        "POST",
        "/chat-api/ai_mail_parser/email_template/send",
        "template_id emails operator_id",
    ),
    "O11.create": ORDER,
    "O11.progress": Command(
        "PUT", "/oms/oversea-order/update-status", "ids status", "dateTime file", "ids"
    ),
    "O11.arrival": Command(
        "POST",
        "/oms/oversea-order/batch-update-arrive-warehouse-time",
        "ids arriveWarehouseTime",
        target="ids",
    ),
    "O11.batch": BATCH,
    "O13.create": ROUTE,
    "O13.edit": edit(ROUTE),
    "O13.delete": Command(
        "DELETE", "/oms/aireline-character/delete", "id", target="id"
    ),
    "O14.upload": Command("POST", "/oms/amazons3/amazon-s3-step1/{time}", "time file"),
    "O14.generate": Command("POST", "/oms/amazons3/batch/amazon-s3-step2-step4", ""),
    "O14.confirm": Command(
        "POST", "/oms/amazons3/amazon-s3-step3/{id}", "id file", target="id"
    ),
    "O15.add": Command(
        "PUT", "/oms/amazon-delivery-window-confirm-record/add", "orderNumber fbaNo"
    ),
    "O15.window": Command(
        "PUT",
        "/oms/amazon-delivery-window-confirm-record/update-delivery-window",
        "id deliveryWindowOptionId",
        target="id",
    ),
    "O15.batch": Command(
        "POST",
        "/oms/amazon-delivery-window-confirm-record/update-oversea-order-delivery-plan-dw",
        "soList edd",
        "outboundBatchNo customerDeadlineTime",
        "soList",
    ),
    "V01.check_in": Command(
        "POST",
        "/wms/delivery-truck/update-time",
        "id checkInTime driverPhone driverLicense carNo",
        "outboundLatestEndTime",
        "id",
    ),
    "V02.edit": Command(
        "PUT",
        "/wms/delivery-truck/update",
        "id",
        "carNo loadDock supplierId supplierName loadType transportType deliveryCost deliveryType remark memo truckSize tag driverPhone driverLicense",
        "id",
    ),
    "V02.follow": FOLLOW,
    "V04.set": Command(
        "POST",
        "/wms/delivery-truck-appointment-setting/set",
        "appointmentDateList maxAppointmentEarlyNums isOpen maxAppointmentEarlyUnit detailReqVOList",
        target="appointmentDateList",
    ),
    "V05.save": Command(
        "PUT",
        "/wms/delivery-reject-work-order/update",
        "id processType processContent",
        "processSupplierId processSupplierName processWarehouseId processWarehouseName processWarehouseCompanyId processWarehouseCompanyName status",
        "id",
    ),
    "W01.delivery": Command(
        "POST",
        "/wms/outbound-batch/create",
        "warehouseId warehouseName detailList",
        DISPATCH.optional,
        "detailList.inventoryBatchId",
    ),
    "W02.claim": Command(
        "POST", "/wms/lvas-instruction-order/claimOperation", "ids", target="ids"
    ),
    "W02.print": Command(
        "POST",
        "/public-api/report/export/download-report",
        "ids repGroupInfoId",
        target="ids",
    ),
    "W04.schedule": Command(
        "POST",
        "/wms/oversea-parking-dispatch/save",
        "items",
        target="items.outboundBatchId",
    ),
    "W05.transfer_fba": Command(
        "PUT",
        "/oms/oversea-order-delivery-plan/batch/fba-transfer",
        "ids destPlatformId destPlatformCode destPlatformName postalCode address1",
        "address2 stateCode city countryCode contactName phoneNumber email",
        "ids",
    ),
    "W05.follow": FOLLOW,
    "W05.push_tms": PUSH,
    "W13.stock": Command(
        "PUT", "/wms/warehouse-location/stock-batch", "items", target="items.locationId"
    ),
    "W15.truck": Command(
        "PUT",
        "/wms/delivery-truck/add",
        "deliveryType loadType transportType outboundBatchDOList",
        "supplierId supplierName deliveryCost remark carNo loadDock memo truckSize",
        "outboundBatchDOList.id",
    ),
    "W15.save": Command(
        "POST", "/wms/outbound-batch/save", "id deliveryPlanList", target="id"
    ),
    "W15.follow": FOLLOW,
    "W15.route_add": Command(
        "POST",
        "/route/node-info/route/batch/create",
        "idList detailReqVOList",
        target="idList",
    ),
    "W15.route_edit": ROUTE_EDIT,
    "W15.payment": Command(
        "PUT",
        "/bill/order-fee/set-payment-status",
        "orderIds paymentStatus",
        target="orderIds",
    ),
    "W15.allocate": Command(
        "POST",
        "/wms/outbound-batch/batchAllocationChuteInfo",
        "ids deviceId",
        "chuteNo chuteGroup",
        "ids",
    ),
    "W15.submit": Command(
        "POST", "/wms/outbound-batch/pre/commit/batch", "idList", target="idList"
    ),
    "W15.cancel": Command(
        "POST", "/wms/outbound-batch/pre/delete/batch", "idList", target="idList"
    ),
    "W16.add": DOCK,
    "W16.edit": edit(DOCK),
    "W16.delete": Command("DELETE", "/wms/domestic-dock/delete", "id", target="id"),
    "W20.add": BOOK,
    "W20.edit": edit(BOOK),
    "W21.add": CHUTE,
    "W21.edit": edit(CHUTE),
    "W21.import": Command("POST", "/wms/chute-config/import", "file"),
    "W21.batch": Command(
        "PUT", "/wms/chute-config/batchUpdate", "items", target="items.id"
    ),
    "W22.wave": Command(
        "POST",
        "/wms/wave-info/generateWaveInfo",
        "planTime warehouseId deviceId deviceName",
    ),
    "W22.append": Command(
        "POST",
        "/wms/wave-info/addWorkOrderNo",
        "waveNo workOrderNos",
        target="workOrderNos",
    ),
    "W22.chute": Command(
        "POST", "/wms/wave-info/updateChuteNo", "ids chuteId", target="ids"
    ),
}
# Joining a selection and moving leftovers to W05 are local UI operations.
for menu in ("O10", "W05", "W24"):
    for mode in ("delivery", "transfer", "truck"):
        if menu != "W24" or mode != "truck":
            COMMANDS[f"{menu}.{mode}"] = DISPATCH


def require(condition: object) -> None:
    if not condition:
        raise ValueError("Invalid Kunyun command data")


def fields(row: dict, required: str, optional: str = "") -> None:
    require(isinstance(row, dict))
    require(row.keys() <= set((required + " " + optional).split()))
    for name in required.split():
        value = row.get(name)
        require(value is not None and (not isinstance(value, str) or value.strip()))


def identifier(value: object) -> str:
    require(type(value) in (str, int) and 0 < len(str(value)) <= 128)
    require(
        all(c.isalnum() or c in "_-." for c in str(value))
        and str(value) not in (".", "..")
    )
    return str(value)


def many(value: object, limit: int = 100) -> list:
    if not isinstance(value, list) or not 0 < len(value) <= limit:
        raise ValueError("Invalid Kunyun batch size")
    return value


def subjects(command: Command, form: dict) -> tuple[str, ...]:
    if command is ROUTE_EDIT:
        keys = tuple(
            identifier(node)
            for row in many(form["items"])
            for node in many(row.get("nodeIdList") if isinstance(row, dict) else None)
        )
        require(len(set(keys)) == len(keys))
        return keys
    if not command.target:
        return ()
    key, _, part = command.target.partition(".")
    value = form[key]
    if part:
        value = [
            row.get(part) if isinstance(row, dict) else None for row in many(value)
        ]
    elif key == "id":
        value = [value]
    keys = tuple(identifier(x) for x in many(value, 20 if command is PUSH else 100))
    require(len(set(keys)) == len(keys))
    return keys


def validate(action: str, command: Command, data: dict) -> None:
    for key in (
        "warehouseId",
        "startWarehouseId",
        "destWarehouseId",
        "operator_id",
        "deviceId",
    ):
        if key in data:
            identifier(data[key])
    for start, end in (
        ("etd", "eta"),
        ("dwStartTime", "dwEndTime"),
        ("containerPickUpTime", "cabinetDismantlingTime"),
    ):
        if data.get(start) is not None and data.get(end) is not None:
            require(
                type(data[start]) is int
                and type(data[end]) is int
                and data[start] <= data[end]
            )
    if command is BATCH or action == "V02.edit":
        require(len(data) > 1)
    if action.startswith("O03."):
        require(
            not data.get("destWarehouseId")
            or str(data["destWarehouseId"]) != str(data["startWarehouseId"])
        )
    if action in ("O02.create", "O02.edit"):
        require(isinstance(data["submit"], bool))
    if command is ORDER or action == "W15.save":
        require(all(isinstance(r, dict) and r for r in many(data["deliveryPlanList"])))
    if command is DISPATCH:
        if data.get("deviceId"):
            require(bool(data.get("chuteNo")) != bool(data.get("chuteGroup")))
        for plan in data["planIdList"]:
            fields(plan, "planId sourceType cartonNoList")
            require(type(plan["sourceType"]) is int and plan["sourceType"] in (1, 2))
            cartons = plan["cartonNoList"]
            require(
                isinstance(cartons, list)
                and len(cartons) == len(set(map(identifier, cartons)))
            )
            if action.startswith("W24."):
                require(cartons)
    if action == "W01.delivery":
        require(
            all(
                row.get("sourceNumber") and row.get("cartonNo")
                for row in data["detailList"]
            )
        )
    if action.startswith("W16.") and data.get("equipmentId"):
        require(data.get("chuteId"))
    if action == "O09.create":
        task = data["data"]
        require(
            isinstance(task, dict)
            and all(
                task.get(k) is not None
                for k in ("taskType", "sourceId", "sourceType", "orderNumber")
            )
        )
    if action == "O10.email":
        for mail in many(data["emails"]):
            require(isinstance(mail, dict) and mail.get("content"))
            for address in many(mail.get("to_emails")):
                require(
                    isinstance(address, str)
                    and "@" in address
                    and address.isprintable()
                )
    if action == "O10.area":
        for update in many(data["updates"]):
            fields(update, "appointment_ids new_delivery_area")
            for item in many(update["appointment_ids"]):
                identifier(item)
    if action == "O08.route_add":
        for group in data["trackingList"]:
            fields(
                group,
                "orderId deliveryType",
                "carrierCode addressType destPlatformId destPlatformCode mark",
            )
    if action in ("O08.route_add", "W15.route_add") or command is ROUTE_EDIT:
        adding = command is not ROUTE_EDIT
        for row in many(data["detailReqVOList" if adding else "items"]):
            fields(
                row,
                ("routeDetailId" if adding else "nodeIdList")
                + " routeTime routeDate customerVisible nodeCompletionStatus synType",
                "remark fileList updateTime",
            )
            if adding:
                identifier(row["routeDetailId"])
            require(type(row["routeTime"]) is int and row["routeTime"] > 0)
            datetime.strptime(row["routeDate"], "%Y/%m/%d %H:%M:%S")
            for flag in ("customerVisible", "nodeCompletionStatus", "synType"):
                require(type(row[flag]) is int and row[flag] in (0, 1))
            require(row["synType"] == 0)
    if action in ("W15.submit", "W15.cancel"):
        many(data["idList"], 50)
    if action == "W15.payment":
        require(type(data["paymentStatus"]) is int and data["paymentStatus"] in (0, 1))
    if action == "W15.allocate":
        require(bool(data.get("chuteNo")) != bool(data.get("chuteGroup")))
        identifier(data.get("chuteNo") or data["chuteGroup"])
    if action == "O11.progress":
        require(
            len(data["ids"]) == 1
            and data["status"] in (202, 203, 204, 205, 206, 207, 208, 210)
        )
        if data["status"] not in (202, 208):
            require(type(data.get("dateTime")) is int)
    if action == "O15.batch":
        datetime.strptime(data["edd"], "%Y-%m-%d %H:%M:%S")
    if action == "V04.set":
        for day in data["appointmentDateList"]:
            datetime.strptime(day, "%Y-%m-%d")
        slots = data["detailReqVOList"]
        require(isinstance(slots, list) and len(slots) <= 24)
        hours = set()
        for slot in slots:
            fields(slot, "hour", "cartonMaxNum floorMaxNum")
            hour = slot["hour"]
            require(type(hour) is int and 0 <= hour < 24 and hour not in hours)
            hours.add(hour)
            require(
                len(slot) > 1 and all(type(v) is int and v >= 0 for v in slot.values())
            )
    if "items" in data and command is not ROUTE_EDIT:
        pairs = set()
        for row in many(data["items"]):
            require(isinstance(row, dict) and row)
            if action == "O05.add":
                fields(
                    row,
                    "soNumber containerNo fbaNo poNo",
                    "orderId platformId deliveryPlanId",
                )
                first = data["items"][0]
                require(all(row[k] == first[k] for k in ("soNumber", "containerNo")))
                pair = (identifier(row["fbaNo"]), identifier(row["poNo"]))
                require(pair not in pairs)
                pairs.add(pair)
            elif action == "O05.save":
                fields(row, "id fbaNo poNo")
            elif action == "O06.void_labels":
                fields(row, "poNumber productId transferSupplierProductId warehouseId")
            elif action == "W04.schedule":
                fields(row, "dock warehouseId checkInId outboundBatchId refOrderNumber")
                require(row["warehouseId"] == data["items"][0]["warehouseId"])
            elif action == "W13.stock":
                fields(row, "locationId stockLocation")
            elif action == "W21.batch":
                fields(row, "id", CHUTE.required + " " + CHUTE.optional)


def prepare(action: str, form: dict) -> tuple[httpx.Request, tuple[str, ...]]:
    """Encode only the captured method, path and form for this action."""
    if not isinstance(form, dict) or action not in COMMANDS:
        raise ValueError("Unknown operation")
    cmd = COMMANDS[action]
    data = form.copy()
    fields(data, cmd.required, cmd.optional)
    keys = subjects(cmd, data)
    validate(action, cmd, data)
    path = cmd.path
    if not path.startswith(("/chat-api/", "/public-api/")):
        path = "/admin-api" + path
    url = "https://api.kunyun.link-trans.com" + path
    headers = {"tenant-id": "1", "source": "5"}
    if cmd.method == "DELETE":
        return httpx.Request(
            "DELETE", url, params={"id": keys[0]}, headers=headers
        ), keys
    if action in ("O14.upload", "O14.confirm", "W21.import"):
        upload = data["file"]
        require(isinstance(upload, bytes) and 0 < len(upload) <= 10 * 1024**2)
        if action == "O14.upload":
            require(type(data["time"]) is int and data["time"] > 0)
            url = url.replace("{time}", str(data["time"]))
        elif action == "O14.confirm":
            url = url.replace("{id}", keys[0])
        file_name = "transfer.csv"
        if action == "W21.import":
            if upload.startswith(b"PK\x03\x04"):
                file_name = "import.xlsx"
            else:
                require(upload.startswith(bytes.fromhex("D0CF11E0A1B11AE1")))
                file_name = "import.xls"
        return httpx.Request(
            "POST", url, files={"file": (file_name, upload)}, headers=headers
        ), keys

    body: Any = data
    if cmd is DISPATCH:
        data.update(
            batchType=2 if action.endswith(".transfer") else 1,
            createDeliveryTruck=action.endswith(".truck"),
        )
    elif action == "W01.delivery":
        data["batchType"] = 1
    elif action == "O02.void":
        data["peerSync"] = True
    elif action == "O02.delete":
        body = data["ids"]
    elif action in ("O03.create", "O03.edit"):
        data["status"] = 1
    elif action in ("O08.route_add", "W15.route_add"):
        data["operationType"] = 3 if action == "O08.route_add" else 2
    elif action == "W15.payment":
        data.update(orderType=14, paymentType=2)
    elif action == "W15.allocate":
        body = [
            {
                "id": key,
                "deviceId": data["deviceId"],
                "chuteNo": data.get("chuteNo") or None,
                "chuteGroup": data.get("chuteGroup") or None,
            }
            for key in data["ids"]
        ]
    elif action == "O09.create":
        data["taskType"] = data["data"]["taskType"]
    elif action == "O10.edit_area":
        data["editFields"] = ["deliveryArea"]
    elif action == "O11.progress":
        data["statusType"] = "overseaStatus"
    elif action == "O14.generate":
        body = None
    elif action == "O15.batch":
        data["async"] = True
    elif action == "V01.check_in":
        data["loadStatus"] = 2
        data["editFields"] = [
            "checkInTime",
            "loadStatus",
            "driverPhone",
            "driverLicense",
            "carNo",
        ]
        if "outboundLatestEndTime" in data:
            data["editFields"].append("outboundLatestEndTime")
    elif action == "V02.edit":
        data["editFields"] = [k for k in data if k != "id"]
    elif action == "W02.print":
        body = {
            "repGroupInfoId": identifier(data["repGroupInfoId"]),
            "exportName": "增值拣货单",
            "exportType": "pdf",
            "compressed": False,
            "params": [{"vasId": key} for key in keys],
            "realTime": True,
            "dataCombine": True,
            "downloadLocation": "尾程仓管->增值服务-盈仓",
            "multipleSheet": False,
        }
    elif action == "O06.void_labels":
        body = [dict(row, token="") for row in data["items"]]
    elif action == "W04.schedule":
        body = [dict(row, dispatchType=1) for row in data["items"]]
    elif "items" in data:
        body = data["items"]
    return httpx.Request(cmd.method, url, json=body, headers=headers), keys


@dataclass(frozen=True)
class Check:
    """A fresh check by the caller against current business state and ACLs."""

    authorized: bool
    same_owner: bool
    editable: bool
    revision: str
    warehouse_ids: frozenset[str] = frozenset()


def outcome(action: str, reply: httpx.Response, keys: tuple[str, ...]) -> dict:
    if reply.status_code in (401, 403):
        return {"state": "denied"}
    if reply.status_code in (409, 412):
        return {"state": "conflict"}
    if reply.status_code != 200:
        return {"state": "unknown"}
    try:
        raw = reply.json()
    except ValueError:
        return {"state": "unknown"}
    if not isinstance(raw, dict) or type(raw.get("code")) is not int:
        return {"state": "unknown"}
    if raw["code"] in (401, 403):
        return {"state": "denied"}
    if raw["code"] in (409, 412):
        return {"state": "conflict"}
    if raw["code"] != (200 if action in ("O10.area", "O10.email") else 0):
        return {"state": "rejected"}
    detail = raw.get("data")
    if isinstance(detail, list) and detail:
        results = {}
        for item in detail:
            if not isinstance(item, dict) or type(item.get("status")) is not bool:
                return {"state": "unknown"}
            try:
                key = identifier(
                    item.get("orderNumber") if action == "O06.pick" else item.get("id")
                )
            except ValueError:
                return {"state": "unknown"}
            if key in results or (action != "O06.pick" and key not in keys):
                return {"state": "unknown"}
            results[key] = "accepted" if item["status"] else "rejected"
        if action != "O06.pick":
            for key in keys:
                results.setdefault(key, "unknown")
        state = (
            "partial"
            if len(set(results.values())) > 1 or len(results) != len(keys)
            else next(iter(results.values()))
        )
        return {"state": state, "items": results}
    # The console often acknowledges a batch without per-record outcomes.
    return {
        "state": "accepted",
        "items": dict.fromkeys(keys, "unconfirmed") if len(keys) > 1 else {},
    }


async def execute(
    action: str,
    form: dict,
    revision: str,
    check: Callable[[str, dict], Awaitable[Check]],
    transport: httpx.MockTransport,
) -> dict:
    """Isolated executor. Single attempt only, including on ambiguous failures."""
    if type(transport) is not httpx.MockTransport:
        raise PermissionError("Offline contracts only")
    try:
        form = deepcopy(form)
        req, keys = prepare(action, form)
        await req.aread()
        if not isinstance(revision, str) or not revision.strip():
            raise ValueError
    except (KeyError, ValueError, TypeError, OverflowError, RecursionError):
        return {"state": "invalid"}
    proof = await check(action, deepcopy(form))
    if (
        not isinstance(proof, Check)
        or proof.authorized is not True
        or proof.same_owner is not True
    ):
        return {"state": "denied"}
    for row in [form, *form.get("items", [])]:
        for key in (
            "warehouseId",
            "startWarehouseId",
            "destWarehouseId",
            "processWarehouseId",
        ):
            if row.get(key) is not None and str(row[key]) not in proof.warehouse_ids:
                return {"state": "denied"}
    if proof.editable is not True or proof.revision != revision:
        return {"state": "conflict"}
    try:
        async with httpx.AsyncClient(
            transport=transport, trust_env=False, follow_redirects=False
        ) as http:
            return outcome(action, await http.send(req), keys)
    except (httpx.HTTPError, TimeoutError):
        return {"state": "unknown"}
