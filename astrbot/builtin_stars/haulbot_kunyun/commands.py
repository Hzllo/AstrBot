"""Kunyun console write contracts. Each command owns its method, path and form."""

import re
import time
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

import httpx

from .client import API

UPLOADS = {
    "O14.upload": (".csv",),
    "O14.confirm": (".csv",),
    "W21.import": (".xls", ".xlsx"),
}
MAX_UPLOAD = 10 * 1024**2
ARRIVAL_ORDER = {
    "orderType": 24,
    "deliveryType": 1,
    "cocType": 2,
    "shippingCompanyId": 0,
}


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
    "productType customerName eta warehouseId containerNo deliveryPlanList",
    "warehouseName customerId orderCreateType orderType deliveryType countryCode cocType isHasBracket productId productName fileList billOfLadingNo etd returnCabinetTime companyId companyName vessel voyage shippingCompanyId shippingCompanyName warehouseCode supplierId supplierName cabinetPickUpType deliveryAddress remark",
)
FOLLOW = Command(
    "POST",
    "/oms/order-follow-up/add-batch",
    "idList remark",
    target="idList",
)
BATCH = Command(
    "PUT",
    "/oms/oversea-order/update/batch",
    "ids",
    "warehouseId warehouseName carContainerYardId carContainerYard deliverySupplierId deliverySupplierName estPickUpTime availableTime estDismantlingTime returnCabinetTime containerPickUpTime estArriveWarehouseTime overseaStatus checkStatus",
    "ids",
)
VAS = Command(
    "POST",
    "/oms/lvas-instruction-order/create-or-update-order",
    "instructionType instructionCategory createChannel submit customerId warehouseId instructionReason",
    "customerName companyId companyName trunkCompanyId trunkCompanyName warehouseName supplierId supplierName isInternalSupplier finishHandleType remark lines destAddresses instructionExt extraServices holdDeadline",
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
    "destPlatformId destPlatformCode appointmentNumber appointmentTime appointmentType",
    "destPlatformName appointmentAccount crdd errorStatus firstAppointmentTime followUp memo",
)
CHUTE = Command(
    "PUT",
    "/wms/chute-config/add",
    "deviceId chuteNo lineCode chuteGroup chuteFunctionalType",
    "deviceName lineName sortableChuteGroup",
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
    "warehouseId warehouseName planIdList appointmentParty appointmentStatus supplierId loadType transportType truckSize",
    "deliveryType deliveryDate supplierName deliveryCost appt appointmentNo destAddress remark deviceId chuteNo chuteGroup batchTag cartonQty carNo loadDock memo edd dwStartTime dwEndTime days",
    "planIdList.planId",
)
TRANSFER = replace(
    DISPATCH,
    required=DISPATCH.required + " destWarehouseId",
    optional=DISPATCH.optional + " destWarehouseName destCompanyId destCompanyName",
)
DELIVERY = replace(
    DISPATCH,
    optional=DISPATCH.optional + " isTransferWarehouse transferWarehouseAddress",
)
TYPE = Command(
    "PUT", "/oms/work-order-type/create", "workCategoryId workCategory title"
)
ROUTE_EDIT = Command(
    "POST", "/route/node-info/route/batch/update", "items", target="items.nodeIdList"
)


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
        "title workTypeId workCategoryId status warehouseId priority",
        "workType workCategory associatedList associatedTrackingNoType referenceNo remark warehouseName latestCompletionTime fileList companyId companyName customerId customerName",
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
        "updates",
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
        "template_id emails",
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
    "O11.batch": replace(
        BATCH,
        optional=BATCH.optional
        + " estDismantlingOutputTime parkingAvailableTime cabinetDismantlingTime dismantlingType",
    ),
    "O13.create": ROUTE,
    "O13.edit": edit(ROUTE),
    "O13.delete": Command(
        "DELETE", "/oms/aireline-character/delete", "id", target="id"
    ),
    "O14.upload": Command("POST", "/oms/amazons3/amazon-s3-step1/{time}", "file"),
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
        "id fbaNo deliveryWindowOptionId",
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
        "id truckNumber outboundLatestEndTime driverPhone driverLicense carNo",
        target="id",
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
        "id processType",
        "processContent processSupplierId processSupplierName processWarehouseId processWarehouseName processWarehouseCompanyId processWarehouseCompanyName isSupplierVisible redeliveryTime redeliveryAppointmentNumber",
        "id",
    ),
    "W01.delivery": Command(
        "POST",
        "/wms/outbound-batch/create",
        "warehouseId warehouseName detailList supplierId loadType transportType appointmentStatus",
        "deliveryType deliveryDate supplierName deliveryCost appt appointmentNo destAddress remark batchTag cartonQty truckSize carNo loadDock memo days",
        "detailList.inventoryBatchId",
    ),
    "W02.claim": Command(
        "POST", "/wms/lvas-instruction-order/claimOperation", "ids", target="ids"
    ),
    "W02.print": Command(
        "POST",
        "/public-api/report/export/download-report",
        "ids",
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
        "POST", "/wms/wave-info/updateChuteNo", "waveNos ids chuteId", target="ids"
    ),
}
# Joining a selection and moving leftovers to W05 are local UI operations.
for menu in ("O10", "W05", "W24"):
    for mode in ("delivery", "transfer", "truck"):
        if menu != "W24" or mode != "truck":
            COMMANDS[f"{menu}.{mode}"] = TRANSFER if mode == "transfer" else DELIVERY


# The same field sets drive validation and on-demand tool descriptions.
FILE = ("fileName fileUrl", "fileSize fileType fileTypeName fileBusinessType")
PLAN = (
    "deliveryType",
    "ucn sku boxQty kgValue cbmValue length width height destPlatformId destPlatformCode addressType deliveryLfd orderNumber mark declareName contactName address1 address2 city stateCode countryCode postalCode phoneNumber email carrierCode trackingNumber remark dismantlingRemark deliveryRemark packingUnit destPlatformName deliveryTypeName deliveryLfdTime",
)
ADDRESS = (
    "contactName address1 city stateCode postalCode phoneNumber",
    "address2 email countryCode",
)
NODE = "routeTime routeDate customerVisible nodeCompletionStatus synType"
NODE_EXTRA = "remark fileList updateTime"
VAS_PARTS = {
    "lines[]": ("referenceId soNo", "containerNo fbaNo poNo sku lineExt"),
    "lineExt": (
        "",
        "referenceId soNo containerNo fbaNo poNo sku trackingNo stockQty redirectQty sortDesc oldDeliveryType oldDeliveryTypeName oldPlatform oldPlatformId oldPlatformCode oldAddrType oldAddrTypeName oldCountry oldCity oldZip oldContact oldPhone oldEmail oldCarrierName oldTrackingNo oldLabelFileUrl warehouseCode palletSeq cartonNo qty remark comboSeq partDesc labelType operateType goodsQty oldLabel newLabel labelFileUrl labelQty newFbaNo newTrackingCode labelUnit totalLabelQty labelTotalQty weighType measureType videoContents photoItems photoCount desc",
    ),
    "instructionExt": (
        "",
        "sortType sortTypeOther palletType palletSize sampleFileUrls guideFileUrls operationDesc countType countOtherDesc fileUrl",
    ),
    "destAddresses[]": (
        "",
        "id seq deliveryType qty platform platformId addressId address carrierCode carrierName customerLabel trackingNo labelFileUrl remark",
    ),
    "extraServices[]": ("extraType extraExt", "destAddressId destAddressSeq"),
    "extraExt": (
        "",
        "rows countType countTypeOther weighType measureType sortType sortTypeOther palletType palletSize photoItems photoTotal photoTypes videoContents otherDesc",
    ),
    "rows[]": (
        "soNo",
        "trackingNo shippingOrderId referenceId labelType containerNo labelOpType originLabelCode newLabelCode labelFileUrl goodsQty labelQty totalLabelQty labelUnit newFbaNo newTrackingCode removeOpType labelTotalQty",
    ),
    "photoItems[]": ("photoType qty", ""),
}
ORDER_PARTS = {
    "deliveryPlanList[]": PLAN,
    "deliveryAddress": ADDRESS,
    "fileList[]": FILE,
}
PARTS = {
    "O01.create": {
        "associatedList[]": (
            "",
            "id orderNumber associatedTrackingId associatedTrackingNo associatedTrackingNoType goodsSku associatedId associatedSku",
        ),
        "fileList[]": ("fileUrl fileTypeName", ""),
    },
    "O02.create": VAS_PARTS,
    "O02.edit": VAS_PARTS,
    "O05.add": {
        "items[]": (
            "soNumber containerNo fbaNo poNo",
            "orderId platformId deliveryPlanId",
        )
    },
    "O05.save": {"items[]": ("id fbaNo poNo", "")},
    "O06.void_labels": {
        "items[]": ("poNumber productId transferSupplierProductId warehouseId", "")
    },
    "O07.create": ORDER_PARTS,
    "O09.create": {
        "data": (
            "taskType sourceId sourceType orderNumber",
            "additionalServicesList taskFileList addressType deliveryType fbaShipmentId warehouseCode refNo contactPerson addressLine1 addressLine2 stateAbbreviation countryCode city postalCode tel email priority",
        ),
        "additionalServicesList[]": (
            "serviceId",
            "serviceName actionCount operationCount remark",
        ),
        "taskFileList[]": ("fileName fileBusinessType fileType fileUrl", ""),
    },
    "O10.area": {"updates[]": ("appointment_ids new_delivery_area", "")},
    "O10.email": {
        "emails[]": ("to_emails content", "cc_emails subject attachments"),
        "attachments[]": ("filename url content_type", ""),
    },
    "O11.create": ORDER_PARTS,
    "O11.progress": {"file": ("fileName fileSize fileType fileUrl", "")},
    "V04.set": {"detailReqVOList[]": ("hour", "cartonMaxNum floorMaxNum")},
    "W01.delivery": {
        "detailList[]": (
            "inventoryBatchId sourceNumber cartonNo",
            "sourceId orderId orderNumber trackingNumber warehouseId warehouseName location locationId deliveryType addressType destAddress boxQty outboundQty kgValue cbmValue",
        )
    },
    "W04.schedule": {
        "items[]": ("dock warehouseId checkInId outboundBatchId refOrderNumber", "")
    },
    "W13.stock": {"items[]": ("locationId stockLocation", "")},
    "W15.truck": {"outboundBatchDOList[]": ("id", "")},
    "W15.save": {
        "deliveryPlanList[]": ("id", "groupName inboundPlanList"),
        "inboundPlanList[]": ("sortNo locationCode locationId", "id"),
    },
    "W21.batch": {"items[]": ("id", CHUTE.required + " " + CHUTE.optional)},
}
for code, cmd in COMMANDS.items():
    if cmd in (DELIVERY, TRANSFER):
        PARTS[code] = {"planIdList[]": ("planId sourceType cartonNoList", "")}
    elif cmd is ROUTE_EDIT:
        PARTS[code] = {
            "items[]": ("nodeIdList " + NODE, NODE_EXTRA),
            "fileList[]": FILE,
        }
    elif code.endswith(".route_add"):
        PARTS[code] = {
            "detailReqVOList[]": ("routeDetailId " + NODE, NODE_EXTRA),
            "fileList[]": FILE,
        }
PARTS["O08.route_add"]["trackingList[]"] = (
    "orderId deliveryType",
    "carrierCode addressType destPlatformId destPlatformCode mark",
)


def require(condition: object) -> None:
    if not condition:
        raise ValueError("Invalid Kunyun command data")


def fields(
    row: dict, required: str, optional: str, parts: dict[str, tuple[str, str]]
) -> None:
    require(isinstance(row, dict))
    require(row.keys() <= set((required + " " + optional).split()))
    for name in required.split():
        value = row.get(name)
        require(value is not None and (not isinstance(value, str) or value.strip()))
    for key, value in row.items():
        if key in parts:
            fields(value, *parts[key], parts)
        elif (spec := parts.get(key + "[]")) is not None:
            require(isinstance(value, list) and len(value) <= 100)
            for item in value:
                fields(item, *spec, parts)
        elif isinstance(value, list):
            require(
                key
                in {
                    "ids",
                    "idList",
                    "orderIds",
                    "transferOrderIds",
                    "soList",
                    "workOrderNos",
                    "waveNos",
                    "appointmentDateList",
                    "nodeIdList",
                    "appointment_ids",
                    "cartonNoList",
                    "to_emails",
                    "cc_emails",
                    "videoContents",
                    "photoTypes",
                    "sampleFileUrls",
                    "guideFileUrls",
                    "fileUrl",
                    "labelFileUrl",
                }
            )
            require(all(type(item) in (str, int) for item in value))
        else:
            require(not isinstance(value, dict))
        if key.lower().endswith(("url", "urls")):
            # The console stores attachment keys. Do not accept external download targets.
            for ref in value if isinstance(value, list) else [value]:
                require(
                    isinstance(ref, str)
                    and ref.strip()
                    and ":" not in ref
                    and not ref.startswith(("/", "\\"))
                    and ".." not in ref.split("/")
                )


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


def target_limit(action: str) -> int:
    cmd = COMMANDS[action]
    if cmd.target == "id" or action == "O11.progress":
        return 1
    if cmd is PUSH:
        return 20
    if action in {"W15.submit", "W15.cancel"}:
        return 50
    return 100


def subjects(action: str, form: dict) -> tuple[str, ...]:
    command = COMMANDS[action]
    if command is ROUTE_EDIT:
        keys = tuple(
            identifier(node)
            for row in many(form["items"])
            for node in many(row["nodeIdList"])
        )
        require(len(set(keys)) == len(keys) <= target_limit(action))
        return keys
    if not command.target:
        return ()
    key, _, part = command.target.partition(".")
    value = form[key]
    if part:
        value = [row[part] for row in many(value)]
    elif key == "id":
        value = [value]
    keys = tuple(identifier(x) for x in many(value, target_limit(action)))
    require(len(set(keys)) == len(keys))
    return keys


def _validate_service(data: dict) -> None:
    kind = data["instructionType"]
    require(type(kind) is int and 1 <= kind <= 21)
    categories = (6, 10, 14, 16, 20, 21)
    category = next(i for i, last in enumerate(categories, 1) if kind <= last)
    require(data["createChannel"] == 4 and data["instructionCategory"] == category)
    require(isinstance(data["submit"], bool))
    if kind == 21:
        extra = data.get("instructionExt", {})
        require(not data.get("lines") and extra.get("operationDesc"))
        files = extra.get("fileUrl", [])
        require(isinstance(files, list) and len(files) <= 25)
        return
    if kind in (1, 2) or kind >= 7:
        require(data.get("finishHandleType") is not None)
    if kind in (1, 2):
        for address in many(data.get("destAddresses")):
            delivery = address.get("deliveryType")
            require(type(delivery) is int and delivery in (1, 2, 5, 11))
            if kind == 2:
                require(type(address.get("qty")) is int and address["qty"] > 0)
            if delivery in (1, 2):
                require(address.get("platformId") and address.get("address"))
            if delivery == 2:
                require(address.get("customerLabel") in (0, 1))
                if address["customerLabel"] == 1:
                    require(
                        address.get("carrierCode")
                        and address.get("trackingNo")
                        and address.get("labelFileUrl")
                    )
    for row in many(data.get("lines")):
        identifier(row["referenceId"])
        ext = row.get("lineExt", {})
        if kind == 1:
            require(type(ext.get("redirectQty")) is int and ext["redirectQty"] > 0)
        if kind == 6:
            require(row.get("fbaNo"))
        if 12 <= kind <= 14:
            require(type(ext.get("qty")) is int and ext["qty"] > 0)


def _validate_order(data: dict) -> None:
    product = data["productType"]
    require(type(product) is int and product in (1, 2, 5))
    if product in (1, 2):
        require(
            data.get("orderType")
            and data.get("deliveryType")
            and data.get("countryCode")
        )
    if product == 1:
        require(data.get("cocType") and type(data.get("isHasBracket")) is bool)
    if product in (1, 5):
        require(data.get("cabinetPickUpType") in (1, 2))
    if product == 5:
        require(
            all(data.get(name, fixed) == fixed for name, fixed in ARRIVAL_ORDER.items())
        )
        if data["cabinetPickUpType"] == 1:
            require(data.get("deliveryAddress"))
    for plan in many(data["deliveryPlanList"]):
        if str(plan["deliveryType"]) == "2":
            require(plan.get("carrierCode"))


def validate(action: str, data: dict) -> tuple[str, ...]:
    if action not in COMMANDS:
        raise ValueError("Unknown operation")
    command = COMMANDS[action]
    fields(data, command.required, command.optional, PARTS.get(action, {}))
    keys = subjects(action, data)
    if action in UPLOADS:
        upload = data["file"]
        require(isinstance(upload, bytes) and 0 < len(upload) <= MAX_UPLOAD)
        if action == "W21.import":
            require(
                upload.startswith((b"PK\x03\x04", bytes.fromhex("D0CF11E0A1B11AE1")))
            )
    for key in (
        "warehouseId",
        "startWarehouseId",
        "destWarehouseId",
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
    if action in {"O07.batch", "O11.batch", "V02.edit"}:
        require(len(data) > 1)
    if action in {"O07.batch", "O11.batch"}:
        if "overseaStatus" in data:
            require(str(data["overseaStatus"]) in {str(x) for x in range(201, 211)})
        if "checkStatus" in data:
            require(str(data["checkStatus"]) in ("0", "1", "3"))
        for key, value in data.items():
            if key.endswith("Time"):
                require(type(value) is int and value > 0)
        for name, key in (
            ("warehouseName", "warehouseId"),
            ("carContainerYard", "carContainerYardId"),
            ("deliverySupplierName", "deliverySupplierId"),
        ):
            if name in data:
                identifier(data.get(key))
    if action == "O01.create":
        require(type(data["status"]) is int and data["status"] in (1, 2))
        require(type(data["priority"]) is int and data["priority"] in (1, 2, 3))
        require(str(data["workCategoryId"]) in ("1", "2"))
        if str(data["workCategoryId"]) == "1":
            datetime.strptime(data["latestCompletionTime"], "%Y-%m-%d %H:%M:%S")
    if action == "O01.type_status":
        require(type(data["status"]) is int and data["status"] in (0, 1))
    if action.startswith("O03."):
        require(
            not data.get("destWarehouseId")
            or str(data["destWarehouseId"]) != str(data["startWarehouseId"])
        )
    if action in ("O02.create", "O02.edit"):
        _validate_service(data)
    if command is ORDER:
        _validate_order(data)
    if action == "W15.save":
        plans = many(data["deliveryPlanList"])
        require(all(len(plan) > 1 for plan in plans))
        require(len({identifier(plan["id"]) for plan in plans}) == len(plans))
        for plan in plans:
            if "inboundPlanList" in plan:
                slots = many(plan["inboundPlanList"])
                require(
                    len({identifier(slot["locationId"]) for slot in slots})
                    == len(slots)
                )
                require(
                    all(
                        type(slot["sortNo"]) is int and slot["sortNo"] > 0
                        for slot in slots
                    )
                )
    if command in (DELIVERY, TRANSFER):
        if command is TRANSFER:
            require(str(data["warehouseId"]) != str(data["destWarehouseId"]))
        if "isTransferWarehouse" in data:
            require(type(data["isTransferWarehouse"]) is bool)
            require(
                not data["isTransferWarehouse"] or data.get("transferWarehouseAddress")
            )
        if data.get("deviceId"):
            require(bool(data.get("chuteNo")) != bool(data.get("chuteGroup")))
        for plan in data["planIdList"]:
            require(type(plan["sourceType"]) is int and plan["sourceType"] in (1, 2))
            cartons = plan["cartonNoList"]
            require(
                isinstance(cartons, list)
                and len(cartons) == len(set(map(identifier, cartons)))
            )
            if action.startswith("W24."):
                require(cartons)
    if action == "W01.delivery":
        require(data["appointmentStatus"] in (1, 2, 3))
    if action == "W05.transfer_fba":
        require(data["destPlatformName"] == "Amazon")
    if action == "W22.chute":
        waves = many(data["waveNos"])
        require(len(set(waves)) == len(waves) <= len(keys))
        identifier(data["chuteId"])
    if action in {"W20.add", "W20.edit"}:
        require(
            type(data["appointmentType"]) is int
            and data["appointmentType"] in (0, 1, 2, 3)
        )
    if action in {"W21.add", "W21.edit"}:
        require(re.fullmatch("[0-9]+", str(data["chuteNo"])))
        if str(data["chuteFunctionalType"]) == "2":
            require(
                isinstance(data.get("sortableChuteGroup"), str)
                and data["sortableChuteGroup"].strip()
            )
    if action.startswith("W16.") and data.get("equipmentId"):
        require(data.get("chuteId"))
    if action == "O09.create":
        task = data["data"]
        identifier(task["sourceId"])
        require(type(task["taskType"]) is int and task["taskType"] in (1, 2, 3, 5))
        if task["taskType"] != 5:
            many(task.get("additionalServicesList"))
    if action == "O10.email":
        identifier(data["template_id"])
        for mail in many(data["emails"]):
            require(isinstance(mail["content"], str))
            subject = mail.get("subject", "")
            require(isinstance(subject, str) and (not subject or subject.isprintable()))
            cc = mail.get("cc_emails", [])
            require(isinstance(cc, list) and len(cc) <= 100)
            for address in [*many(mail["to_emails"]), *cc]:
                require(
                    isinstance(address, str)
                    and address.isprintable()
                    and re.fullmatch(r"[^\s@,;<>]+@[^\s@,;<>]+", address)
                )
    if action == "O10.area":
        for update in many(data["updates"]):
            for item in many(update["appointment_ids"]):
                identifier(item)
    if action in ("O08.route_add", "W15.route_add") or command is ROUTE_EDIT:
        adding = command is not ROUTE_EDIT
        for row in many(data["detailReqVOList" if adding else "items"]):
            if adding:
                identifier(row["routeDetailId"])
            require(type(row["routeTime"]) is int and row["routeTime"] > 0)
            datetime.strptime(row["routeDate"], "%Y/%m/%d %H:%M:%S")
            for flag in ("customerVisible", "nodeCompletionStatus", "synType"):
                require(type(row[flag]) is int and row[flag] in (0, 1))
            require(row["synType"] == 0)
    if action == "W15.payment":
        require(type(data["paymentStatus"]) is int and data["paymentStatus"] in (0, 1))
    if action == "W15.allocate":
        require(bool(data.get("chuteNo")) != bool(data.get("chuteGroup")))
        identifier(data.get("chuteNo") or data["chuteGroup"])
    if action == "O11.progress":
        require(
            type(data["status"]) is int
            and data["status"] in (202, 203, 204, 205, 206, 207, 208, 210)
        )
        if data["status"] not in (202, 208):
            require(type(data.get("dateTime")) is int and data["dateTime"] > 0)
        else:
            require("dateTime" not in data)
        if "file" in data:
            file = data["file"]
            require(
                data["status"] in (208, 205)
                and isinstance(file["fileName"], str)
                and file["fileName"].lower().endswith((".jpg", ".png", ".pdf"))
            )
            require(type(file["fileSize"]) is int and file["fileSize"] > 0)
    if action in {"O13.create", "O13.edit"}:
        cycle = data["estAvailableCycle"]
        require(type(cycle) is int and 1 <= cycle <= 9999)
    if action == "O15.batch":
        datetime.strptime(data["edd"], "%Y-%m-%d %H:%M:%S")
    if action == "V01.check_in":
        require(
            type(data["outboundLatestEndTime"]) is int
            and data["outboundLatestEndTime"] > 0
        )
    if action == "V05.save":
        require(type(data["processType"]) is int and data["processType"] in (1, 2, 3))
        content = data.get("processContent", "")
        require(isinstance(content, str) and len(content) <= 250)
        if data["processType"] == 3:
            require(content.strip())
    if action == "V04.set":
        require(
            type(data["isOpen"]) is bool
            and data["maxAppointmentEarlyUnit"] in ("hours", "days")
        )
        require(
            type(data["maxAppointmentEarlyNums"]) is int
            and data["maxAppointmentEarlyNums"] >= 0
        )
        for day in data["appointmentDateList"]:
            datetime.strptime(day, "%Y-%m-%d")
        slots = data["detailReqVOList"]
        require(isinstance(slots, list) and len(slots) <= 24)
        hours = set()
        for slot in slots:
            hour = slot["hour"]
            require(type(hour) is int and 0 <= hour < 24 and hour not in hours)
            hours.add(hour)
            require(
                len(slot) > 1 and all(type(v) is int and v >= 0 for v in slot.values())
            )
    if action == "O05.add":
        pairs = set()
        first = many(data["items"])[0]
        for row in many(data["items"]):
            require(all(row[k] == first[k] for k in ("soNumber", "containerNo")))
            pair = (identifier(row["fbaNo"]), identifier(row["poNo"]))
            require(pair not in pairs)
            pairs.add(pair)
    if action == "W04.schedule":
        require(len({str(row["warehouseId"]) for row in data["items"]}) == 1)
    return keys


def build_request(
    action: str, form: dict, keys: tuple[str, ...], actor: dict | None = None
) -> httpx.Request:
    """Encode only the captured method, path and form for this action."""
    cmd = COMMANDS[action]
    data = form.copy()
    path = cmd.path
    if not path.startswith(("/chat-api/", "/public-api/")):
        path = "/admin-api" + path
    url = API + path
    if cmd.method == "DELETE":
        return httpx.Request("DELETE", url, params={"id": keys[0]})
    if action in UPLOADS:
        upload = data["file"]
        if action == "O14.upload":
            url = url.replace("{time}", str(time.time_ns() // 1_000_000))
        elif action == "O14.confirm":
            url = url.replace("{id}", keys[0])
        file_name = "transfer.csv"
        if action == "W21.import":
            file_name = (
                "import.xlsx" if upload.startswith(b"PK\x03\x04") else "import.xls"
            )
        return httpx.Request("POST", url, files={"file": (file_name, upload)})

    body: Any = data
    if cmd is FOLLOW:
        if (
            not actor
            or not isinstance(actor.get("name"), str)
            or not actor["name"].strip()
        ):
            raise ValueError("Missing Kunyun user")
        data.update(
            creatorPostName=actor["name"],
            creatorDepartmentName=actor.get("companyName"),
        )
    elif action in {"O10.email", "O10.area"}:
        data["operator_id"] = identifier(actor.get("id") if actor else None)
    elif cmd in (DELIVERY, TRANSFER):
        data.update(
            batchType=2 if cmd is TRANSFER else 1,
            createDeliveryTruck=action.endswith(".truck"),
        )
    elif action == "W01.delivery":
        data["batchType"] = 1
    elif action == "O01.type_create":
        data["status"] = 1
    elif action == "W20.add":
        data["status"] = 0
    elif cmd is ORDER and data["productType"] == 5:
        data.update(ARRIVAL_ORDER)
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
    elif action == "O15.window":
        del data["fbaNo"]
    elif action == "W22.chute":
        del data["waveNos"]
    elif action == "O15.batch":
        data["async"] = True
    elif action == "V01.check_in":
        del data["truckNumber"]
        data["checkInTime"] = time.time_ns() // 1_000_000
        data["loadStatus"] = 2
        data["editFields"] = [
            "checkInTime",
            "loadStatus",
            "driverPhone",
            "driverLicense",
            "carNo",
            "outboundLatestEndTime",
        ]
    elif action == "V02.edit":
        data["editFields"] = [k for k in data if k != "id"]
    elif action == "W02.print":
        body = {
            "repGroupInfoId": "2118257855771037698",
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
    return httpx.Request(cmd.method, url, json=body)


def outcome(action: str, status: int, raw: object, keys: tuple[str, ...]) -> dict:
    if status in (401, 403):
        return {"state": "denied"}
    if status in (409, 412):
        return {"state": "conflict"}
    if status != 200:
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
    if detail is False:
        return {"state": "rejected"}
    if action == "O06.pick" and not isinstance(detail, list):
        return {"state": "unknown"}
    if action == "W02.print":
        links = (
            (detail.get(k) for k in ("url", "fileUrl", "downloadUrl", "pdfUrl"))
            if isinstance(detail, dict)
            else (detail,)
        )
        if not any(isinstance(link, str) and link.strip() for link in links):
            return {"state": "unknown"}
    if isinstance(detail, list):
        if not detail or len(detail) > len(keys):
            return {"state": "unknown"}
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
        if action == "O06.pick":
            # The reply uses order numbers, so missing rows cannot be keyed by ID.
            if len(results) < len(keys):
                return {
                    "state": "partial",
                    "items": results,
                    "missingCount": len(keys) - len(results),
                }
        else:
            for key in keys:
                results.setdefault(key, "unknown")
        state = (
            "partial"
            if len(set(results.values())) > 1
            else next(iter(results.values()))
        )
        return {"state": state, "items": results}
    # The console often acknowledges a batch without per-record outcomes.
    return {
        "state": "accepted",
        "items": dict.fromkeys(keys, "unconfirmed") if len(keys) > 1 else {},
    }
