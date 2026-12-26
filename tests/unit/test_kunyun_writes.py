"""Offline wire samples. No remote host, login or live business writes."""

import json
from dataclasses import replace
from unittest.mock import AsyncMock

import httpx
import pytest

from astrbot.builtin_stars.haulbot_kunyun.catalog import READS
from scripts.kunyun_writes import COMMANDS, Check, execute, prepare

OK = Check(True, True, True, "v1", frozenset({"8"}))
WAREHOUSE = {"warehouseId": "8", "warehouseName": "North"}
ORDER = {
    **WAREHOUSE,
    "containerNo": "C1",
    "deliveryPlanList": [{"orderNumber": "SO1", "deliveryType": 1}],
}
FOLLOW = {
    "idList": ["1"],
    "remark": "example",
    "creatorPostName": "agent",
    "creatorDepartmentName": "team",
}
BATCH = {"ids": ["1"], "estPickUpTime": 2000}
ROUTE = {"routeCode": "R", "estAvailableCycle": 2}
TYPE = {"workCategory": "仓库指令", "workCategoryId": 1, "title": "new", "status": 1}
BOOK = {"destPlatformId": "P", "appointmentNumber": "AP", "appointmentTime": 1000}
CHUTE = {"deviceId": "D", "chuteNo": "C", "lineCode": "A"}
DOCK = {"warehouseId": "8", "dockName": "dock", "parkingPosition": 1}
VAS = dict(
    instructionType=1, instructionCategory=2, createChannel=3, submit=False, **WAREHOUSE
)
ALLOCATE = {
    "startWarehouseId": "8",
    "startWarehouseName": "North",
    "startWarehouseCode": "N",
    "destWarehouseCode": "S",
}
DISPATCH = {
    **WAREHOUSE,
    "planIdList": [{"planId": "1", "sourceType": 1, "cartonNoList": ["P1"]}],
}
ID = {"id": "1"}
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
    ("O01.create", "PUT", "oms/work-order/create", {**TYPE, "workTypeId": "1"}),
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
        {
            "data": {
                "taskType": 1,
                "sourceId": "1",
                "sourceType": 1,
                "orderNumber": "SO1",
            }
        },
    ),
    (
        "O10.area",
        "POST",
        "/chat-api/ai_mail_parser/delivery_area/batch-save",
        {
            "updates": [{"appointment_ids": ["1"], "new_delivery_area": "A"}],
            "operator_id": "1",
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
            "emails": [{"to_emails": ["fixture@example.invalid"], "content": "test"}],
            "operator_id": "12",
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
        "oms/amazons3/amazon-s3-step1/1000",
        {"time": 1000, "file": b"test"},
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
        {**ID, "deliveryWindowOptionId": "OPT1"},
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
        {
            **ID,
            "checkInTime": 123,
            "driverPhone": "test",
            "driverLicense": "test",
            "carNo": "test",
        },
    ),
    ("V02.edit", "PUT", "wms/delivery-truck/update", {**ID, "tag": "test"}),
    (
        "V04.set",
        "POST",
        "wms/delivery-truck-appointment-setting/set",
        {
            "appointmentDateList": ["2026-1-01"],
            "maxAppointmentEarlyNums": 3,
            "isOpen": 1,
            "maxAppointmentEarlyUnit": 1,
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
        {
            **WAREHOUSE,
            "detailList": [
                {"inventoryBatchId": "1", "sourceNumber": "SO1", "cartonNo": "P1"}
            ],
        },
    ),
    ("W02.claim", "POST", "wms/lvas-instruction-order/claimOperation", IDS),
    (
        "W02.print",
        "POST",
        "/public-api/report/export/download-report",
        {**IDS, "repGroupInfoId": "3"},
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
            "destPlatformName": "North",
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
        {**ID, "deliveryPlanList": [{"id": "1"}]},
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
    ("W22.chute", "POST", "wms/wave-info/updateChuteNo", {**IDS, "chuteId": "2"}),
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
            (f"{menu}.{action}", "POST", "wms/outbound-batch/create-v2", DISPATCH)
        )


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
        assert "Authorization" not in request.headers
        assert request.url.host == "api.kunyun.link-trans.com"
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
            if form is DISPATCH:
                assert data == {
                    **form,
                    "batchType": 2 if name.endswith(".transfer") else 1,
                    "createDeliveryTruck": name.endswith(".truck"),
                }
            elif name == "O02.delete":
                assert data == ["1"]
            elif name == "W04.schedule":
                assert data == [{**form["items"][0], "dispatchType": 1}]
            elif name == "W02.print":
                assert data["params"] == [{"vasId": "1"}] and data["realTime"]
            elif name == "V01.check_in":
                assert set(data["editFields"]) == set(form) - {"id"} | {"loadStatus"}
                assert data["loadStatus"] == 2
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

    check = AsyncMock(return_value=OK)
    assert (await execute(name, form, "v1", check, httpx.MockTransport(inspect)))[
        "state"
    ] == "accepted"
    check.assert_awaited_once_with(name, form)
    assert len(sent) == 1
    with pytest.raises(ValueError):
        prepare(name, {**form, "endpoint": "/arbitrary"})


@pytest.mark.asyncio
async def test_only_mock_transport_current_permitted_selection_may_send():
    with pytest.raises(PermissionError):
        await execute("O02.delete", IDS, "v1", AsyncMock(), None)

    def fail(_):
        pytest.fail("Request escaped validation")

    mock = httpx.MockTransport(fail)
    for change, reason in [
        ({"authorized": False}, "denied"),
        ({"same_owner": False}, "denied"),
        ({"warehouse_ids": frozenset()}, "denied"),
        ({"editable": False}, "conflict"),
        ({"revision": "v2"}, "conflict"),
    ]:
        check = AsyncMock(return_value=replace(OK, **change))
        assert await execute("W05.delivery", DISPATCH, "v1", check, mock) == {
            "state": reason
        }
    for action, form in [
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
        assert await execute(action, form, "v1", AsyncMock(), mock) == {
            "state": "invalid"
        }


@pytest.mark.asyncio
async def test_no_automatic_replay_or_unsafe_success_for_ambiguous_writes():
    calls = []

    async def send(_):
        calls.append(1)
        raise httpx.ReadTimeout("private")

    check = AsyncMock(return_value=OK)
    assert await execute("O02.void", IDS, "v1", check, httpx.MockTransport(send)) == {
        "state": "unknown"
    }
    assert len(calls) == 1
    for code, state in [
        (403, "denied"),
        (409, "conflict"),
        (500, "unknown"),
        (307, "unknown"),
    ]:
        result = await execute(
            "W02.claim",
            IDS,
            "v1",
            check,
            httpx.MockTransport(lambda _, status=code: httpx.Response(status)),
        )
        assert result == {"state": state}
    items = [
        {"orderNumber": "S1", "status": True},
        {"orderNumber": "S2", "status": False, "msg": "private"},
    ]
    result = await execute(
        "O06.pick",
        {"idList": [1, 2]},
        "v1",
        check,
        httpx.MockTransport(
            lambda _: httpx.Response(200, json={"code": 0, "data": items})
        ),
    )
    assert result == {"state": "partial", "items": {"S1": "accepted", "S2": "rejected"}}
    result = await execute(
        "W02.claim",
        {"ids": [1, 2]},
        "v1",
        check,
        httpx.MockTransport(lambda _: httpx.Response(200, json={"code": 0})),
    )
    assert result == {
        "state": "accepted",
        "items": {"1": "unconfirmed", "2": "unconfirmed"},
    }


def test_po_addition_keeps_per_po_identity_in_one_container():
    first = {"soNumber": "S1", "containerNo": "C1", "fbaNo": "F1", "poNo": "P1"}
    second = {**first, "poNo": "P2"}
    req, _ = prepare("O05.add", {"items": [first, second]})
    assert json.loads(req.content) == [first, second]
    for row in [first, {**second, "soNumber": "S2"}, {**second, "containerNo": "C2"}]:
        with pytest.raises(ValueError):
            prepare("O05.add", {"items": [first, row]})


@pytest.mark.asyncio
async def test_pending_check_cannot_replace_batch_or_warehouse():
    payload = {**DISPATCH, "warehouseId": "9"}

    async def change(_name, submitted):
        payload["warehouseId"] = submitted["warehouseId"] = "8"
        return OK

    def reject(_):
        pytest.fail(
            "A change during permission checks must not authorize a different warehouse"
        )

    assert await execute(
        "W05.delivery", payload, "v1", change, httpx.MockTransport(reject)
    ) == {"state": "denied"}
