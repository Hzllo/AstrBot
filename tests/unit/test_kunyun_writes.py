"""Offline wire samples. No remote host, login or live business writes."""

import json
import time
from unittest.mock import AsyncMock

import httpx
import pytest

from astrbot.builtin_stars.haulbot_kunyun.catalog import READS, QueryError
from astrbot.builtin_stars.haulbot_kunyun.client import (
    MAX_BYTES,
    OBJECTS,
    Client,
    Session,
)
from astrbot.builtin_stars.haulbot_kunyun.commands import (
    COMMANDS,
    build_request,
    validate,
)
from astrbot.builtin_stars.haulbot_kunyun.writes import BUTTONS, execute

WAREHOUSE = {"warehouseId": "8", "warehouseName": "North"}
ORDER = {
    **WAREHOUSE,
    "containerNo": "C1",
    "productType": 2,
    "customerName": "fixture",
    "eta": 2000,
    "countryCode": "US",
    "orderType": 1,
    "deliveryType": 1,
    "deliveryPlanList": [{"orderNumber": "SO1", "deliveryType": 1}],
}
FOLLOW = {
    "idList": ["1"],
    "remark": "example",
}
BATCH = {"ids": ["1"], "estPickUpTime": 2000}
ROUTE = {"routeCode": "R", "estAvailableCycle": 2}
TYPE = {"workCategory": "仓库指令", "workCategoryId": 1, "title": "new"}
BOOK = {
    "destPlatformId": "P",
    "destPlatformCode": "WH",
    "appointmentType": 1,
    "appointmentNumber": "AP",
    "appointmentTime": 1000,
}
CHUTE = {
    "deviceId": "D",
    "chuteNo": "001",
    "lineCode": "A",
    "chuteGroup": "G",
    "chuteFunctionalType": 1,
}
WINDOW = {"id": "1", "fbaNo": "F1", "deliveryWindowOptionId": "OPT1"}
DOCK = {"warehouseId": "8", "dockName": "dock", "parkingPosition": 1}
VAS = dict(
    instructionType=1,
    instructionCategory=1,
    createChannel=4,
    submit=False,
    customerId=3,
    instructionReason=3,
    finishHandleType=1,
    destAddresses=[{"deliveryType": 1, "platformId": "1", "address": "A"}],
    lines=[{"referenceId": "12", "soNo": "SO1", "lineExt": {"redirectQty": 2}}],
    **WAREHOUSE,
)
ALLOCATE = {
    "startWarehouseId": "8",
    "startWarehouseName": "North",
    "startWarehouseCode": "N",
    "destWarehouseCode": "S",
}
DISPATCH = {
    **WAREHOUSE,
    "appointmentParty": 1,
    "appointmentStatus": 1,
    "supplierId": "4",
    "loadType": 1,
    "transportType": 1,
    "truckSize": "40",
    "planIdList": [{"planId": "1", "sourceType": 1, "cartonNoList": ["P1"]}],
}
TRANSFER = {
    **DISPATCH,
    "destWarehouseId": "12",
    "destWarehouseName": "West",
    "destCompanyId": "23",
    "destCompanyName": "Test",
}
ID = {"id": "1"}
CHECK_IN = {
    **ID,
    "truckNumber": "T1",
    "outboundLatestEndTime": 3000,
    "driverPhone": "test",
    "driverLicense": "test",
    "carNo": "test",
}
PALLET = {"inventoryBatchId": "1", "sourceNumber": "SO1", "cartonNo": "P1"}
DELIVERY = {
    **WAREHOUSE,
    "supplierId": "4",
    "loadType": 1,
    "transportType": 1,
    "appointmentStatus": 1,
    "detailList": [PALLET],
}
TASK = {
    "taskType": 1,
    "sourceId": "1",
    "sourceType": 1,
    "orderNumber": "SO1",
    "additionalServicesList": [{"serviceId": 2, "operationCount": 1}],
}
MAIL = {
    "to_emails": ["fixture@example.invalid"],
    "cc_emails": ["cc@example.invalid"],
    "subject": "notice",
    "content": "test",
}
IDS = {"ids": ["1"]}
LIST = {"idList": ["1"]}
NODE = {
    "routeTime": 1780272000000,
    "routeDate": "2026/06/01 08:00:00",
    "customerVisible": 0,
    "nodeCompletionStatus": 1,
    "synType": 0,
}
ADD_NODES = {"detailReqVOList": [{**NODE, "routeDetailId": "3"}]}
EDIT_NODES = {"items": [{**NODE, "nodeIdList": ["1"]}]}
CASES = [
    (
        "O01.create",
        "PUT",
        "oms/work-order/create",
        {
            **TYPE,
            "workTypeId": "1",
            "status": 1,
            "warehouseId": "8",
            "priority": 1,
            "referenceNo": "Ref",
            "remark": "message",
            "fileList": [{"fileUrl": "files/a.pdf", "fileTypeName": "PDF"}],
            "latestCompletionTime": "2026-12-01 13:00:00",
        },
    ),
    ("O01.type_create", "PUT", "oms/work-order-type/create", TYPE),
    ("O01.type_edit", "PUT", "oms/work-order-type/update", {**ID, **TYPE}),
    (
        "O01.type_status",
        "POST",
        "oms/work-order-type/update-status",
        {**ID, "status": 0},
    ),
    ("O02.create", "POST", "oms/lvas-instruction-order/create-or-update-order", VAS),
    (
        "O02.edit",
        "POST",
        "oms/lvas-instruction-order/create-or-update-order",
        {**ID, **VAS},
    ),
    ("O02.void", "POST", "oms/lvas-instruction-order/void-order", IDS),
    ("O02.delete", "POST", "oms/lvas-instruction-order/delete", IDS),
    ("O03.create", "PUT", "wms/allocate-config/create", ALLOCATE),
    ("O03.edit", "PUT", "wms/allocate-config/update", {**ALLOCATE, **ID}),
    ("O03.delete", "DELETE", "wms/allocate-config/delete", ID),
    (
        "O04.unpack",
        "PUT",
        "oms/inbound-transfer/batch-update-estimated-unpack-time",
        {**IDS, "estimatedUnpackTime": 1000},
    ),
    (
        "O05.add",
        "POST",
        "oms/oversea-po-check/add/batch",
        {
            "items": [
                {"soNumber": "SO1", "containerNo": "C1", "poNo": "P1", "fbaNo": "F1"}
            ]
        },
    ),
    (
        "O05.save",
        "POST",
        "oms/oversea-po-check/update/batch",
        {"items": [{**ID, "poNo": "P1", "fbaNo": "F1"}]},
    ),
    ("O05.screen", "POST", "oms/oversea-po-check/batch-sync", LIST),
    ("O06.pick", "POST", "wms/order-picking-list/batch/create", LIST),
    ("O06.repair", "POST", "oms/transfer-order/repair-order", LIST),
    (
        "O06.reassign",
        "POST",
        "oms/transfer-order/batch-update-user",
        {"transferOrderIds": ["1"], "salesUserId": "1", "salesUserName": "user"},
    ),
    (
        "O06.void_labels",
        "POST",
        "oms/transfer-order/order/batch-void",
        {
            "items": [
                {
                    "poNumber": "P1",
                    "warehouseId": "8",
                    "productId": "12",
                    "transferSupplierProductId": "15",
                }
            ]
        },
    ),
    (
        "O08.route_add",
        "POST",
        "route/node-info/route/batch/create",
        {
            "trackingList": [{"orderId": "1", "deliveryType": 1}],
            **ADD_NODES,
        },
    ),
    (
        "O08.route_edit",
        "POST",
        "route/node-info/route/batch/update",
        EDIT_NODES,
    ),
    (
        "O09.create",
        "POST",
        "wms/task/create",
        {"data": TASK},
    ),
    (
        "O10.area",
        "POST",
        "/chat-api/ai_mail_parser/delivery_area/batch-save",
        {
            "updates": [{"appointment_ids": ["1"], "new_delivery_area": "A"}],
        },
    ),
    (
        "O10.edit_area",
        "POST",
        "oms/oversea-order-delivery-plan-appointment/update-batch",
        {**IDS, "deliveryArea": "A"},
    ),
    (
        "O10.email",
        "POST",
        "/chat-api/ai_mail_parser/email_template/send",
        {
            "template_id": "1",
            "emails": [MAIL],
        },
    ),
    (
        "O11.progress",
        "PUT",
        "oms/oversea-order/update-status",
        {**IDS, "status": 203, "dateTime": 1000},
    ),
    (
        "O11.arrival",
        "POST",
        "oms/oversea-order/batch-update-arrive-warehouse-time",
        {**IDS, "arriveWarehouseTime": 1000},
    ),
    ("O13.create", "PUT", "oms/aireline-character/add", ROUTE),
    ("O13.edit", "PUT", "oms/aireline-character/update", {**ID, **ROUTE}),
    ("O13.delete", "DELETE", "oms/aireline-character/delete", ID),
    (
        "O14.upload",
        "POST",
        "oms/amazons3/amazon-s3-step1/",
        {"file": b"header\ntest"},
    ),
    ("O14.generate", "POST", "oms/amazons3/batch/amazon-s3-step2-step4", {}),
    ("O14.confirm", "POST", "oms/amazons3/amazon-s3-step3/1", {**ID, "file": b"test"}),
    (
        "O15.add",
        "PUT",
        "oms/amazon-delivery-window-confirm-record/add",
        {"orderNumber": "SO1", "fbaNo": "F1"},
    ),
    (
        "O15.window",
        "PUT",
        "oms/amazon-delivery-window-confirm-record/update-delivery-window",
        WINDOW,
    ),
    (
        "O15.batch",
        "POST",
        "oms/amazon-delivery-window-confirm-record/update-oversea-order-delivery-plan-dw",
        {"soList": ["SO1"], "edd": "2026-12-01 13:00:00"},
    ),
    (
        "V01.check_in",
        "POST",
        "wms/delivery-truck/update-time",
        CHECK_IN,
    ),
    ("V02.edit", "PUT", "wms/delivery-truck/update", {**ID, "tag": "test"}),
    (
        "V04.set",
        "POST",
        "wms/delivery-truck-appointment-setting/set",
        {
            "appointmentDateList": ["2026-1-01"],
            "maxAppointmentEarlyNums": 3,
            "isOpen": True,
            "maxAppointmentEarlyUnit": "hours",
            "detailReqVOList": [{"hour": 4, "cartonMaxNum": 10}],
        },
    ),
    (
        "V05.save",
        "PUT",
        "wms/delivery-reject-work-order/update",
        {**ID, "processType": 1, "processContent": "test"},
    ),
    (
        "W01.delivery",
        "POST",
        "wms/outbound-batch/create",
        DELIVERY,
    ),
    ("W02.claim", "POST", "wms/lvas-instruction-order/claimOperation", IDS),
    (
        "W02.print",
        "POST",
        "/public-api/report/export/download-report",
        IDS,
    ),
    (
        "W04.schedule",
        "POST",
        "wms/oversea-parking-dispatch/save",
        {
            "items": [
                {
                    "dock": "A",
                    "warehouseId": "8",
                    "checkInId": "1",
                    "outboundBatchId": "2",
                    "refOrderNumber": "PC1",
                }
            ]
        },
    ),
    (
        "W05.transfer_fba",
        "PUT",
        "oms/oversea-order-delivery-plan/batch/fba-transfer",
        {
            **IDS,
            "destPlatformId": "1",
            "destPlatformCode": "N",
            "destPlatformName": "Amazon",
            "postalCode": "zip",
            "address1": "test",
        },
    ),
    (
        "W13.stock",
        "PUT",
        "wms/warehouse-location/stock-batch",
        {"items": [{"locationId": "1", "stockLocation": 0}]},
    ),
    (
        "W15.truck",
        "PUT",
        "wms/delivery-truck/add",
        {
            "deliveryType": 1,
            "loadType": 1,
            "transportType": 1,
            "outboundBatchDOList": [ID],
        },
    ),
    (
        "W15.save",
        "POST",
        "wms/outbound-batch/save",
        {**ID, "deliveryPlanList": [{"id": "1", "groupName": "A"}]},
    ),
    (
        "W15.route_add",
        "POST",
        "route/node-info/route/batch/create",
        {**LIST, **ADD_NODES},
    ),
    ("W15.route_edit", "POST", "route/node-info/route/batch/update", EDIT_NODES),
    (
        "W15.payment",
        "PUT",
        "bill/order-fee/set-payment-status",
        {"orderIds": ["1"], "paymentStatus": 1},
    ),
    (
        "W15.allocate",
        "POST",
        "wms/outbound-batch/batchAllocationChuteInfo",
        {**IDS, "deviceId": "D", "chuteNo": "C"},
    ),
    ("W15.submit", "POST", "wms/outbound-batch/pre/commit/batch", LIST),
    ("W15.cancel", "POST", "wms/outbound-batch/pre/delete/batch", LIST),
    ("W16.add", "POST", "wms/domestic-dock/create", DOCK),
    ("W16.edit", "PUT", "wms/domestic-dock/update", {**ID, **DOCK}),
    ("W16.delete", "DELETE", "wms/domestic-dock/delete", ID),
    ("W20.add", "PUT", "wms/platform-appointment/add", BOOK),
    ("W20.edit", "PUT", "wms/platform-appointment/update", {**ID, **BOOK}),
    ("W21.add", "PUT", "wms/chute-config/add", CHUTE),
    ("W21.edit", "PUT", "wms/chute-config/update", {**ID, **CHUTE}),
    ("W21.batch", "PUT", "wms/chute-config/batchUpdate", {"items": [{**ID, **CHUTE}]}),
    ("W21.import", "POST", "wms/chute-config/import", {"file": b"PK\x03\x04test"}),
    (
        "W22.wave",
        "POST",
        "wms/wave-info/generateWaveInfo",
        {
            "warehouseId": "8",
            "deviceId": "D",
            "deviceName": "example",
            "planTime": 1000,
        },
    ),
    (
        "W22.append",
        "POST",
        "wms/wave-info/addWorkOrderNo",
        {"waveNo": "W1", "workOrderNos": ["W01"]},
    ),
    (
        "W22.chute",
        "POST",
        "wms/wave-info/updateChuteNo",
        {**IDS, "waveNos": ["W1"], "chuteId": "2"},
    ),
]
for menu in ("O07", "O11"):
    CASES.extend(
        [
            (menu + ".create", "POST", "oms/oversea-order/create", ORDER),
            (menu + ".batch", "PUT", "oms/oversea-order/update/batch", BATCH),
        ]
    )
for menu in ("O06", "O07", "O09", "W05", "W15", "V02"):
    CASES.append((menu + ".follow", "POST", "oms/order-follow-up/add-batch", FOLLOW))
for menu in ("O10", "W05"):
    CASES.append(
        (
            menu + ".push_tms",
            "POST",
            "oms/oversea-order-delivery-plan-appointment/push-tms",
            LIST,
        )
    )
for menu in ("O10", "W05", "W24"):
    for action in ("delivery", "transfer", "truck"):
        if menu == "W24" and action == "truck":
            continue
        CASES.append(
            (
                f"{menu}.{action}",
                "POST",
                "wms/outbound-batch/create-v2",
                TRANSFER if action == "transfer" else DISPATCH,
            )
        )


async def submit(
    action,
    form,
    respond,
    *,
    permissions=None,
    resource="42",
    detail=None,
    check=lambda: None,
):
    page = action.split(".")[0]
    session = Session()
    session.token = "mock"
    session.resources = {page: resource}
    session.warehouses = {"8": "North", "12": "West"}

    async def handle(request):
        assert request.url.host == "api.kunyun.link-trans.com"
        assert request.url.scheme == "https"
        assert request.headers["Authorization"] == "Bearer mock"
        assert request.headers["resource-id"] == "42"
        assert request.headers["tenant-id"] == "1" and request.headers["source"] == "5"
        path = request.url.path
        if path == OBJECTS:
            assert request.method == "GET"
            granted = (
                permissions
                if permissions is not None
                else {grant for grants in BUTTONS.values() for grant in grants.split()}
                | {
                    "oversea-work-order-configuration:update1",
                    "oversea-work-order-configuration:update2",
                }
            )
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": [{"permission": p, "isVisable": 1} for p in granted],
                },
            )
        if path == "/pp-api/system/oauth2/user/get":
            assert request.method == "GET"
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {"id": "42", "name": "agent", "companyName": "team"},
                },
            )
        if path == "/admin-api/wms/wave-info/group-page":
            assert request.method == "POST"
            wave = json.loads(request.content)["waveNo"]
            group = {
                "id": "99",
                "waveNo": wave,
                "items": [{"id": "1", "deviceName": "A"}],
            }
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "list": [detail.get(wave) if detail else group],
                        "total": 1,
                    },
                },
            )
        if path == "/admin-api/oms/work-order-type/get-drop-list":
            assert request.method == "GET"
            return httpx.Response(
                200, json={"code": 0, "data": [detail or {"id": "1", "status": 0}]}
            )
        if path == "/admin-api/oms/amazon-delivery-window-confirm-record/page":
            assert request.method == "POST" and json.loads(request.content)[
                "fbaNoList"
            ] == ["F1"]
            item = detail or {
                "id": 1,
                "fbaNo": "F1",
                "sellerAllowCarrierUpdateDw": 1,
                "deliveryWindowOptions": [{"deliveryWindowOptionId": "OPT1"}],
            }
            return httpx.Response(
                200, json={"code": 0, "data": {"list": [item], "total": 1}}
            )
        if request.method == "GET":
            if action in {"W02.claim", "W02.print"}:
                assert (
                    path == "/admin-api/wms/lvas-instruction-order/getDetails"
                    and request.url.params.get("id")
                )
            if detail is not None:
                return httpx.Response(200, json={"code": 0, "data": detail})
            if action == "W20.edit":
                assert path == "/admin-api/wms/platform-appointment/get/1"
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {"id": 1, "status": 1, "batchNumber": "PC1"},
                    },
                )
            if action == "V01.check_in":
                assert path == "/admin-api/wms/delivery-truck/get-by-truck-number/T1"
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {"id": "1", "loadStatus": 1, "truckNumber": "T1"},
                    },
                )
            status = {
                "W15.cancel": 10,
                "O02.edit": 1,
                "O02.delete": 1,
                "O02.void": 2,
                "W02.claim": 5,
            }.get(action, 11)
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "id": request.url.params.get("id", path.split("/")[-1]),
                        "warehouseId": "8",
                        "status": status,
                        "orderStatus": 2 if action == "O06.pick" else 102,
                        "isLock": False,
                        "overseaStatus": 202,
                        "deliveryType": 1,
                        "deliveryPlanList": [{"id": "1", "groupName": "original"}],
                        "pickOrderNo": "pick-01",
                        "rejectType": 1,
                        "rejectTime": 2000,
                        "rejectReason": "return",
                        "fileList": [{"fileName": "doc.pdf"}],
                    },
                },
            )
        return respond(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        client = Client(session, http, AsyncMock(), check)
        try:
            return await execute(client, action, form)
        except QueryError as exc:
            return {"state": exc.code}


def test_write_contracts_are_completely_outside_read_catalog():
    assert {case[0] for case in CASES} == COMMANDS.keys()
    assert not READS.keys() & COMMANDS.keys()
    assert not {v.path for v in READS.values()} & {v.path for v in COMMANDS.values()}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "method", "path", "form"), CASES, ids=[case[0] for case in CASES]
)
async def test_captured_request(name, method, path, form):
    sent = []

    def inspect(request):
        sent.append(request)
        assert request.method == method
        assert request.url.host == "api.kunyun.link-trans.com"
        if name == "O14.upload":
            assert request.url.path.startswith("/admin-api/" + path)
            assert (
                abs(int(request.url.path.rsplit("/", 1)[-1]) - time.time() * 1000)
                < 3000
            )
        else:
            assert request.url.path == (
                path if path.startswith("/") else "/admin-api/" + path
            )
        if method == "DELETE":
            assert request.url.params["id"] == "1" and not request.content
        elif name in ("O14.upload", "O14.confirm", "W21.import"):
            assert b'name="file"' in request.content and b"test" in request.content
        elif name == "O14.generate":
            assert not request.content
        else:
            data = json.loads(request.content)
            if name.endswith(".follow"):
                assert data == {
                    **form,
                    "creatorPostName": "agent",
                    "creatorDepartmentName": "team",
                }
            elif name in ("O10.area", "O10.email"):
                assert data == {**form, "operator_id": "42"}
            elif form is DISPATCH or form is TRANSFER:
                assert data == {
                    **form,
                    "batchType": 2 if name.endswith(".transfer") else 1,
                    "createDeliveryTruck": name.endswith(".truck"),
                }
            elif name == "O02.delete":
                assert data == ["1"]
            elif name == "O01.type_create":
                assert data == {**form, "status": 1}
            elif name == "O01.type_edit":
                assert data == {**form, "status": 0}
            elif name == "O15.window":
                assert data == {**ID, "deliveryWindowOptionId": "OPT1"}
            elif name == "W22.chute":
                assert data == {**IDS, "chuteId": "2"}
            elif name == "W20.add":
                assert data == {**form, "status": 0}
            elif name == "W20.edit":
                assert data == {**form, "status": 1, "batchNumber": "PC1"}
            elif name == "W04.schedule":
                assert data == [{**form["items"][0], "dispatchType": 1}]
            elif name == "W02.print":
                assert data["params"] == [{"vasId": "1"}] and data["realTime"]
                assert data["repGroupInfoId"] == "2118257855771037698"
                return httpx.Response(
                    200, json={"code": 0, "data": "https://example.invalid/report.pdf"}
                )
            elif name == "O06.pick":
                assert data == LIST
                return httpx.Response(
                    200,
                    json={"code": 0, "data": [{"orderNumber": "TASK", "status": True}]},
                )
            elif name == "V01.check_in":
                assert set(data["editFields"]) == set(form) - {"id", "truckNumber"} | {
                    "loadStatus",
                    "checkInTime",
                }
                assert data["loadStatus"] == 2 and "truckNumber" not in data
                assert abs(data["checkInTime"] - time.time() * 1000) < 3000
            elif name == "V05.save":
                assert data == {
                    **form,
                    "rejectType": 1,
                    "rejectTime": 2000,
                    "rejectReason": "return",
                    "fileList": [{"fileName": "doc.pdf"}],
                }
            elif name == "O06.void_labels":
                assert data == [{**form["items"][0], "token": ""}]
            elif name == "W15.allocate":
                assert data == [
                    {**ID, "deviceId": "D", "chuteNo": "C", "chuteGroup": None}
                ]
            elif name == "W15.payment":
                assert data == {**form, "orderType": 14, "paymentType": 2}
            elif name.endswith(".route_add"):
                assert data == {
                    **form,
                    "operationType": 3 if name.startswith("O08") else 2,
                }
            elif "items" in form:
                assert data == form["items"]
            else:
                assert form.items() <= data.items()
        return httpx.Response(
            200, json={"code": 200 if path.startswith("/chat-api") else 0}
        )

    result = await submit(name, form, inspect)
    assert result["state"] == "accepted"
    assert "example.invalid" not in str(result)
    assert len(sent) == 1
    with pytest.raises(ValueError):
        validate(name, {**form, "endpoint": "/arbitrary"})


def fail(_):
    pytest.fail("Request escaped validation")


@pytest.mark.asyncio
async def test_only_current_permitted_selection_may_send():
    assert await submit("W16.add", DOCK, fail, permissions=set()) == {"state": "denied"}
    assert await submit("W16.add", DOCK, fail, resource="") == {"state": "denied"}
    assert await submit("W05.delivery", {**DISPATCH, "warehouseId": "9"}, fail) == {
        "state": "denied"
    }
    assert await submit("W05.transfer", {**TRANSFER, "destWarehouseId": "9"}, fail) == {
        "state": "denied"
    }
    for order in [
        {"id": "2", "orderStatus": 102},
        {"id": "1", "isLock": True, "orderStatus": 102},
        {"id": "1", "orderStatus": 101},
    ]:
        assert await submit("O11.batch", BATCH, fail, detail=order) == {
            "state": "conflict"
        }
    for action, form in [
        (
            "O10.email",
            {
                "template_id": "2",
                "operator_id": "1",
                "emails": [{"to_emails": ["a@example.invalid"], "content": "x"}],
            },
        ),
        (
            "O07.follow",
            {**FOLLOW, "creatorPostName": "forged", "creatorDepartmentName": "team"},
        ),
        ("W24.delivery", {**DISPATCH, "planIdList": []}),
        ("W05.push_tms", {"idList": list(range(21))}),
        ("O04.unpack", {"ids": [1, "1"], "estimatedUnpackTime": 900}),
        ("W16.add", {**DOCK, "equipmentId": "1"}),
        ("O11.batch", {"ids": [1]}),
        ("O11.create", {**ORDER, "eta": 1, "etd": 2}),
        ("O14.confirm", {"id": "../x", "file": b"mock"}),
        ("W13.stock", {"items": [{"locationId": "1"}]}),
        (
            "W05.delivery",
            {**DISPATCH, "deviceId": "1", "chuteNo": "1", "chuteGroup": "2"},
        ),
        ("O05.save", {"items": [{**ID, "fbaNo": "f", "poNo": ""}]}),
        ("W15.submit", {"idList": list(range(51))}),
        ("W15.payment", {"orderIds": ["1"], "paymentStatus": 2}),
        ("W15.allocate", {**IDS, "deviceId": "D", "chuteNo": "C", "chuteGroup": "G"}),
        ("W15.route_edit", {"items": EDIT_NODES["items"] * 2}),
        ("O08.route_edit", {"items": [{"nodeIdList": ["1"]}]}),
        ("W21.import", {"file": b"not an Excel sheet"}),
    ]:
        assert await submit(action, form, fail) == {"state": "invalid_input"}


@pytest.mark.asyncio
async def test_no_automatic_replay_or_unsafe_success_for_ambiguous_writes():
    calls = []

    def send(_):
        calls.append(1)
        raise httpx.ReadTimeout("private")

    assert await submit("O02.void", IDS, send) == {"state": "unknown"}
    assert len(calls) == 1
    for response, state in [
        (httpx.Response(403), "denied"),
        (httpx.Response(409), "conflict"),
        (httpx.Response(500), "unknown"),
        (
            httpx.Response(307, headers={"Location": "https://elsewhere.invalid"}),
            "unknown",
        ),
        (httpx.Response(200, json={"code": 0, "data": False}), "rejected"),
        (httpx.Response(200, json={"code": 500, "msg": "private"}), "rejected"),
        (httpx.Response(200, text="<html>private</html>"), "unknown"),
        (httpx.Response(200, json={"code": 0, "data": "a" * MAX_BYTES}), "unknown"),
        (
            httpx.Response(
                200, json={"code": 0, "data": [{"id": "1", "status": "true"}]}
            ),
            "unknown",
        ),
        (
            httpx.Response(
                200, json={"code": 0, "data": [{"id": "2", "status": True}]}
            ),
            "unknown",
        ),
    ]:
        assert await submit("W02.claim", IDS, lambda _: response) == {"state": state}
    items = [
        {"orderNumber": "S1", "status": True},
        {"orderNumber": "S2", "status": False, "msg": "private"},
    ]
    result = await submit(
        "O06.pick",
        {"idList": [1, 2]},
        lambda _: httpx.Response(200, json={"code": 0, "data": items}),
    )
    assert result == {"state": "partial", "items": {"S1": "accepted", "S2": "rejected"}}
    assert await submit(
        "O06.pick", LIST, lambda _: httpx.Response(200, json={"code": 0, "data": []})
    ) == {"state": "unknown"}
    assert await submit(
        "O06.pick", LIST, lambda _: httpx.Response(200, json={"code": 0, "data": items})
    ) == {"state": "unknown"}
    assert await submit(
        "W02.claim",
        {"ids": [1, 2]},
        lambda _: httpx.Response(
            200, json={"code": 0, "data": [{"id": 1, "status": True}]}
        ),
    ) == {"state": "partial", "items": {"1": "accepted", "2": "unknown"}}
    result = await submit(
        "W02.claim", {"ids": [1, 2]}, lambda _: httpx.Response(200, json={"code": 0})
    )
    assert result == {
        "state": "accepted",
        "items": {"1": "unconfirmed", "2": "unconfirmed"},
    }


def test_po_addition_keeps_per_po_identity_in_one_container():
    first = {"soNumber": "S1", "containerNo": "C1", "fbaNo": "F1", "poNo": "P1"}
    second = {**first, "poNo": "P2"}
    form = {"items": [first, second]}
    req = build_request("O05.add", form, validate("O05.add", form))
    assert json.loads(req.content) == [first, second]
    for row in [first, {**second, "soNumber": "S2"}, {**second, "containerNo": "C2"}]:
        with pytest.raises(ValueError):
            validate("O05.add", {"items": [first, row]})


@pytest.mark.asyncio
async def test_pending_check_cannot_replace_batch_or_warehouse():
    payload = {**DOCK}
    sent = []

    def change():
        payload["warehouseId"] = "9"
        payload["dockName"] = "unauthorized"

    def record(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"code": 0})

    assert (await submit("W16.add", payload, record, check=change))[
        "state"
    ] == "accepted"
    assert sent == [DOCK]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "form", "row", "state"),
    [
        ("O02.delete", IDS, {"id": 1, "status": 2}, "conflict"),
        ("O02.void", IDS, {"id": 1, "status": 1}, "conflict"),
        (
            "O02.edit",
            {**VAS, **ID},
            {"id": 1, "status": 9, "peerOrderNumber": "M1"},
            "conflict",
        ),
        ("O06.pick", LIST, {"id": 1, "orderStatus": 1}, "conflict"),
        (
            "O07.batch",
            BATCH,
            {"id": 1, "orderStatus": 102, "warehouseId": "10"},
            "denied",
        ),
        (
            "O11.progress",
            {**IDS, "status": 203, "dateTime": 6000},
            {"id": 1, "overseaStatus": 202, "deliveryType": 2},
            "conflict",
        ),
        (
            "O11.progress",
            {**IDS, "status": 205, "dateTime": 6000},
            {"id": 1, "overseaStatus": 206},
            "conflict",
        ),
        ("W15.submit", LIST, {"id": 1, "status": 10}, "conflict"),
        ("W15.cancel", LIST, {"id": 1, "status": 1}, "conflict"),
        (
            "W15.save",
            {**ID, "deliveryPlanList": [{"id": "3", "groupName": "G"}]},
            {"id": 1, "status": 1},
            "conflict",
        ),
        (
            "W15.save",
            {**ID, "deliveryPlanList": [{"id": "3", "groupName": "G"}]},
            {"id": 1, "status": 11, "deliveryPlanList": [{"id": "2"}]},
            "conflict",
        ),
        (
            "V01.check_in",
            CHECK_IN,
            {"id": 1, "loadStatus": 2, "truckNumber": "T1"},
            "conflict",
        ),
        (
            "V01.check_in",
            CHECK_IN,
            {"id": 1, "loadStatus": 1, "truckNumber": "T2"},
            "conflict",
        ),
        (
            "W15.truck",
            {
                "outboundBatchDOList": [ID],
                "deliveryType": 1,
                "loadType": 1,
                "transportType": 1,
            },
            {"id": 1, "truckNumber": "T"},
            "conflict",
        ),
        (
            "W15.payment",
            {"orderIds": ["1"], "paymentStatus": 1},
            {"id": 1, "warehouseId": "10"},
            "denied",
        ),
        ("V02.edit", {**ID, "tag": "new"}, {"id": 2}, "conflict"),
        (
            "V05.save",
            {**ID, "processType": 1, "processContent": "test"},
            {"id": 1, "warehouseId": 9},
            "denied",
        ),
    ],
)
async def test_target_must_still_be_editable_and_in_scope(action, form, row, state):
    assert await submit(action, form, fail, detail=row) == {"state": state}


@pytest.mark.asyncio
async def test_route_edit_requires_both_grants_and_status_permission_depends_on_target():
    assert await submit(
        "W15.route_edit", EDIT_NODES, fail, permissions={"outgoing-batch:route"}
    ) == {"state": "denied"}
    assert await submit(
        "O01.type_status",
        {**ID, "status": 0},
        fail,
        permissions={"oversea-work-order-configuration:update1"},
    ) == {"state": "denied"}
    assert await submit(
        "O06.pick", LIST, fail, permissions={"oversea-transfer-order:createPickList"}
    ) == {"state": "denied"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "form"),
    [
        ("O01.type_status", {**ID, "status": True}),
        ("O01.type_create", {**TYPE, "status": 0}),
        ("O01.type_edit", {**TYPE, **ID, "status": 1}),
        ("O02.create", {**VAS, "destAddresses": []}),
        (
            "O02.create",
            {
                **VAS,
                "destAddresses": [
                    {
                        "deliveryType": 2,
                        "platformId": "1",
                        "address": "A",
                        "customerLabel": 1,
                    }
                ],
            },
        ),
        (
            "O02.create",
            {**VAS, "instructionType": 2, "destAddresses": [{"deliveryType": 5}]},
        ),
        ("O07.batch", {**IDS, "overseaStatus": "999"}),
        ("O11.batch", {**IDS, "checkStatus": "2"}),
        ("W20.add", {**BOOK, "status": 2}),
        (
            "O11.create",
            {**ORDER, "productType": 5, "cabinetPickUpType": 2, "orderType": 1},
        ),
        ("W20.edit", {**ID, **BOOK, "batchNumber": "fake"}),
        ("W20.edit", {**ID, **BOOK, "status": 2}),
        ("W21.add", {**CHUTE, "chuteNo": "C"}),
        ("W21.edit", {**ID, **CHUTE, "chuteFunctionalType": 2}),
        (
            "O01.create",
            {
                **TYPE,
                "workTypeId": "1",
                "warehouseId": "8",
                "priority": 1,
                "workCategoryId": 2,
                "status": 3,
            },
        ),
        ("O01.type_status", {**ID, "status": 2}),
        ("O02.create", {**VAS, "createChannel": 3}),
        ("O02.edit", {**ID, **VAS, "instructionCategory": 5}),
        (
            "O02.create",
            {
                **VAS,
                "lines": [
                    {"referenceId": "10", "soNo": "SO1", "lineExt": {"redirectQty": 0}}
                ],
            },
        ),
        (
            "O02.create",
            {
                **VAS,
                "lines": [
                    {
                        "referenceId": "10",
                        "soNo": "SO1",
                        "lineExt": {"redirectQty": 1, "operator_id": 1},
                    }
                ],
            },
        ),
        ("O02.create", {**VAS, "instructionExt": {"headers": {"x": 1}}}),
        ("O07.batch", {**BATCH, "dismantlingType": 1}),
        ("O07.batch", {**IDS, "warehouseName": "North"}),
        ("O11.batch", {**IDS, "estPickUpTime": None}),
        ("O11.batch", {**IDS, "availableTime": "tomorrow"}),
        ("O11.batch", {**IDS, "deliverySupplierName": "example"}),
        ("O14.upload", {"time": 1000, "file": b"header\ntest"}),
        ("W05.delivery", {**DISPATCH, "isTransferWarehouse": True}),
        ("O10.transfer", DISPATCH),
        ("W24.transfer", {**TRANSFER, "destWarehouseId": "8"}),
        (
            "W05.transfer_fba",
            {
                **IDS,
                "destPlatformId": 1,
                "destPlatformName": "Example",
                "destPlatformCode": "P",
                "postalCode": "1",
                "address1": "A",
            },
        ),
        ("O07.batch", {**BATCH, "estDismantlingOutputTime": 123}),
        ("O07.create", {**ORDER, "deliveryPlanList": [{"deliveryType": 2}]}),
        (
            "O11.create",
            {
                **ORDER,
                "deliveryPlanList": [
                    {"deliveryType": 1, "url": "https://example.invalid"}
                ],
            },
        ),
        ("O11.create", {**ORDER, "productType": 5, "cabinetPickUpType": 1}),
        ("O11.create", {**ORDER, "customerName": ""}),
        ("O11.progress", {**IDS, "status": 203, "dateTime": 0}),
        (
            "O11.progress",
            {**IDS, "status": 203, "dateTime": 1000, "file": {"fileUrl": "link"}},
        ),
        (
            "O11.progress",
            {
                **IDS,
                "status": 208,
                "file": {
                    "fileName": "bad.pdf",
                    "fileUrl": "https://example.invalid/doc",
                },
            },
        ),
        ("O11.batch", {**IDS, "warehouseName": {"warehouseId": 9}}),
        ("O09.create", {"data": {**TASK, "creator": "other"}}),
        ("O09.create", {"data": {**TASK, "additionalServicesList": []}}),
        (
            "O10.email",
            {"template_id": "1", "emails": [{**MAIL, "cc_emails": ["invalid"]}]},
        ),
        (
            "O10.email",
            {
                "template_id": "1",
                "emails": [{**MAIL, "to_emails": ["a@b.invalid\nCc: other@b.invalid"]}],
            },
        ),
        (
            "O10.email",
            {"template_id": "1", "emails": [{**MAIL, "operator_id": "other"}]},
        ),
        (
            "O10.email",
            {"template_id": "1", "emails": [{**MAIL, "content": {"password": "test"}}]},
        ),
        (
            "O10.email",
            {
                "template_id": "1",
                "emails": [{**MAIL, "subject": "X\nCc: a@example.invalid"}],
            },
        ),
        ("O13.create", {**ROUTE, "estAvailableCycle": 0}),
        ("O13.edit", {**ID, **ROUTE, "estAvailableCycle": 10000}),
        ("V01.check_in", {**CHECK_IN, "checkInTime": 1000}),
        ("V05.save", {**ID, "processType": 3}),
        ("W01.delivery", {**DELIVERY, "detailList": [{**PALLET, "creator": "other"}]}),
        (
            "W15.truck",
            {
                "deliveryType": 1,
                "loadType": 1,
                "transportType": 1,
                "outboundBatchDOList": [{**ID, "warehouseId": 9}],
            },
        ),
        ("W15.save", {**ID, "deliveryPlanList": [{**ID, "orderId": 2}]}),
        ("W15.save", {**ID, "deliveryPlanList": [{**ID, "inboundPlanList": []}]}),
        ("W02.print", {**IDS, "repGroupInfoId": "7"}),
        ("W20.add", {k: v for k, v in BOOK.items() if k != "appointmentType"}),
    ],
)
async def test_write_rejects_out_of_scope_or_invalid_form(action, form):
    assert await submit(action, form, fail) == {"state": "invalid_input"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "form", "row"),
    [
        ("O01.type_edit", {**ID, **TYPE}, {"id": "2", "status": 1}),
        ("W20.edit", {**ID, **BOOK}, {"id": 1, "status": 2}),
        (
            "O15.window",
            WINDOW,
            {
                "id": 1,
                "fbaNo": "F1",
                "sellerAllowCarrierUpdateDw": 0,
                "deliveryWindowOptions": [{"deliveryWindowOptionId": "OPT1"}],
            },
        ),
        (
            "O15.window",
            WINDOW,
            {
                "id": 1,
                "fbaNo": "F1",
                "sellerAllowCarrierUpdateDw": 1,
                "deliveryWindowOptions": [{"deliveryWindowOptionId": "OPT2"}],
            },
        ),
        (
            "O15.window",
            WINDOW,
            {
                "id": 1,
                "fbaNo": "F2",
                "sellerAllowCarrierUpdateDw": 1,
                "deliveryWindowOptions": [{"deliveryWindowOptionId": "OPT1"}],
            },
        ),
    ],
)
async def test_edit_preserves_state_and_checks_current_options(action, form, row):
    assert await submit(action, form, fail, detail=row) == {"state": "conflict"}


@pytest.mark.asyncio
async def test_chute_selection_uses_inner_container_ids_and_a_single_device():
    form = {"waveNos": ["W1", "W2"], "ids": ["1", "2"], "chuteId": "3"}
    waves = {
        "W1": {"waveNo": "W1", "id": "10", "items": [{"id": "1", "deviceName": "A"}]},
        "W2": {"waveNo": "W2", "id": "20", "items": [{"id": "2", "deviceName": "B"}]},
    }
    assert await submit("W22.chute", form, fail, detail=waves) == {"state": "conflict"}
    waves["W2"]["items"][0]["deviceName"] = "A"
    assert await submit(
        "W22.chute", {**form, "ids": ["10", "20"]}, fail, detail=waves
    ) == {"state": "conflict"}
    assert (
        await submit(
            "W22.chute",
            form,
            lambda _: httpx.Response(200, json={"code": 0}),
            detail=waves,
        )
    )["state"] == "accepted"


@pytest.mark.asyncio
async def test_arrival_product_keeps_the_console_constants_and_requested_address():
    address = {
        "contactName": "example",
        "address1": "street",
        "city": "city",
        "stateCode": "CA",
        "postalCode": "90000",
        "phoneNumber": "fixture",
    }
    form = {k: v for k, v in ORDER.items() if k not in ("orderType", "deliveryType")}
    form.update(productType=5, cabinetPickUpType=1, deliveryAddress=address)

    def inspect(request):
        assert json.loads(request.content) == {
            **form,
            "orderType": 24,
            "deliveryType": 1,
            "cocType": 2,
            "shippingCompanyId": 0,
        }
        return httpx.Response(200, json={"code": 0})

    assert (await submit("O11.create", form, inspect))["state"] == "accepted"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "row"),
    [
        ("W02.claim", {"status": 4}),
        ("W02.claim", {"status": 5, "operatorId": 7}),
        ("W02.claim", {"status": 5, "assignedUserId": 7}),
        ("W02.claim", {"status": 5, "operateUserName": "assigned"}),
        ("W02.print", {"status": 5, "pickOrderNo": "-"}),
    ],
)
async def test_warehouse_service_requires_available_work_or_existing_picking_order(
    action, row
):
    assert await submit(action, IDS, fail, detail={**ID, **row}) == {
        "state": "conflict"
    }


@pytest.mark.asyncio
async def test_inbound_plan_save_preserves_other_rows_and_warehouse_scope():
    records = [
        {"id": "1", "groupName": "A", "orderNumber": "S1"},
        {"id": "2", "groupName": "B", "orderNumber": "S2"},
    ]
    detail = {**ID, "status": 10, "warehouseId": "8", "deliveryPlanList": records}

    def verify(request):
        assert json.loads(request.content) == {
            **ID,
            "deliveryPlanList": [records[0], {**records[1], "groupName": "C"}],
        }
        return httpx.Response(200, json={"code": 0})

    form = {**ID, "deliveryPlanList": [{"id": "2", "groupName": "C"}]}
    assert (await submit("W15.save", form, verify, detail=detail))[
        "state"
    ] == "accepted"
    assert await submit(
        "W01.delivery",
        {**DELIVERY, "detailList": [{**PALLET, "warehouseId": "9"}]},
        fail,
    ) == {"state": "denied"}
    assert records[1]["groupName"] == "B"
    assert form["deliveryPlanList"] == [{"id": "2", "groupName": "C"}]


@pytest.mark.asyncio
async def test_inbound_location_keeps_identity_only_within_its_own_plan():
    slot = {"locationId": 3, "locationCode": "A", "sortNo": 2}
    existing = {**slot, "sortNo": 1, "id": 17}
    plan = {**ID, "inboundPlanList": [existing]}
    detail = {**ID, "status": 11, "deliveryPlanList": [plan]}
    form = {**ID, "deliveryPlanList": [{**ID, "inboundPlanList": [slot]}]}

    def saved(request):
        (changed,) = json.loads(request.content)["deliveryPlanList"]
        assert changed["inboundPlanList"] == [{**slot, "id": 17}]
        return httpx.Response(200, json={"code": 0})

    assert (await submit("W15.save", form, saved, detail=detail))["state"] == "accepted"
    assert "id" not in slot
    slot["id"] = 99
    assert await submit("W15.save", form, fail, detail=detail) == {"state": "conflict"}


@pytest.mark.asyncio
@pytest.mark.parametrize(("action", "form"), [("W02.print", IDS), ("O06.pick", LIST)])
@pytest.mark.parametrize("data", [None, {}, []])
async def test_expected_report_or_per_order_results_cannot_be_omitted(
    action, form, data
):
    assert await submit(
        action, form, lambda _: httpx.Response(200, json={"code": 0, "data": data})
    ) == {"state": "unknown"}
