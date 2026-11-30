from __future__ import annotations

import uuid
from decimal import Decimal
from unittest.mock import MagicMock, patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import get_session_factory
from app.modules.canonical_model.models import (
    Customer,
    GoodsReceipt,
    InventoryBalance,
    InventoryLocation,
    Product,
    PurchaseOrderReference,
    Reservation,
    SalesOrder,
    SalesOrderLine,
    Vendor,
)
from app.modules.integration_engine.adapters import get_provider_adapter
from app.modules.workflow_engine.models import WorkflowExecution
from tests.conftest import auth_headers, register_tenant
from tests.test_telegram_byob import _mock_tg_httpx, _setup_tenant_bot


def _demo_connection(client: TestClient, headers: dict[str, str], manifest_id: str, base_url: str, name: str) -> str:
    created = client.post(
        "/api/v1/connections",
        headers=headers,
        json={
            "connector_manifest_id": manifest_id,
            "name": name,
            "auth_method": "api_key",
            "base_url": base_url,
        },
    )
    assert created.status_code == 201, created.text
    connection_id = created.json()["id"]
    credential = client.post(
        f"/api/v1/connections/{connection_id}/credentials",
        headers=headers,
        json={"api_key": "test-api-key-valid"},
    )
    assert credential.status_code == 201, credential.text

    adapter = get_provider_adapter("generic-local-test-provider")
    assert adapter is not None
    definition_body = adapter.build_default_definition_payload(base_url)
    definition = client.post(
        f"/api/v1/connections/{connection_id}/definitions",
        headers=headers,
        json=definition_body,
    )
    assert definition.status_code == 201, definition.text
    activated = client.post(
        f"/api/v1/connections/{connection_id}/definitions/{definition.json()['id']}/activate",
        headers=headers,
    )
    assert activated.status_code == 200, activated.text
    return connection_id


def _demo_mapping(
    client: TestClient,
    headers: dict[str, str],
    connection_id: str,
    resource: str,
    canonical: str,
    rules: list[dict[str, str]],
    sample: dict,
) -> None:
    created = client.post(
        "/api/v1/mappings",
        headers=headers,
        json={
            "connection_id": connection_id,
            "external_resource": resource,
            "canonical_entity_type": canonical,
            "rules": rules,
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    mapping_id = body["id"]
    if body.get("requires_review"):
        reviewed = client.post(
            f"/api/v1/mappings/{mapping_id}/review",
            headers=headers,
            json={"notes": "Reviewed against the Local Test Provider demo schema."},
        )
        assert reviewed.status_code == 200, reviewed.text
    dry_run = client.post(
        f"/api/v1/mappings/{mapping_id}/test",
        headers=headers,
        json={"sample_payload": sample},
    )
    assert dry_run.status_code == 200 and dry_run.json()["valid"], dry_run.text
    active = client.post(f"/api/v1/mappings/{mapping_id}/activate", headers=headers)
    assert active.status_code == 200, active.text


def _sync(
    client: TestClient,
    headers: dict[str, str],
    connection_id: str,
    resource: str,
    canonical: str,
) -> dict:
    response = client.post(
        "/api/v1/sync/runs",
        headers=headers,
        json={
            "connection_id": connection_id,
            "mode": "manual",
            "resource_operation_name": f"list_{resource}",
            "external_resource": resource,
            "canonical_entity_type": canonical,
            "process_immediately": True,
        },
    )
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["status"] == "completed", result.get("error_message") or result
    assert result["events_failed"] == 0, result
    return result


def _rule(source: str, target: str, transform: str = "none") -> dict[str, str]:
    return {"source_field": source, "target_field": target, "transform": transform}


def test_so_rch_001_crm_ims_vms_approval_receipt_and_admin_monitoring(
    client: TestClient, test_provider_url: str
) -> None:
    """Exercise the persisted cross-system path on the non-production Local Test Provider."""
    # This server is the explicitly labeled test harness; each run starts from clean fixture state.
    httpx.post(f"{test_provider_url}/__test__/reset", timeout=5)
    tenant = register_tenant(
        client,
        email="rch-demo-so-rch-001@example.com",
        password="RchDemoOnly#2026",
        org_name="RCH Demo Acme Tenant",
        org_slug="rch-demo-so-rch-001",
    )
    headers = auth_headers(tenant["access_token"], tenant["active_organization"]["id"])

    adapter = get_provider_adapter("generic-local-test-provider")
    assert adapter is not None
    registered = client.post("/api/v1/connectors", headers=headers, json=adapter.build_manifest_template())
    assert registered.status_code == 201, registered.text
    manifest_id = registered.json()["id"]
    crm = _demo_connection(client, headers, manifest_id, test_provider_url, "Demo CRM")
    ims = _demo_connection(client, headers, manifest_id, test_provider_url, "Demo IMS")
    vms = _demo_connection(client, headers, manifest_id, test_provider_url, "Demo VMS")

    telegram_id, telegram_secret = _setup_tenant_bot(
        client,
        headers,
        bot_token="777777:RCH_DEMO_TEST_ONLY_TOKEN",
        bot_id="777777",
        bot_username="rch_demo_bot",
        chat_id="-100777",
    )
    link_code = client.post("/api/v1/telegram/account-link", headers=headers).json()["verification_code"]
    telegram_ok = MagicMock(status_code=200)
    telegram_ok.json.return_value = {"ok": True, "result": True}
    with patch("app.modules.telegram.service.httpx.Client", _mock_tg_httpx(post_resp=telegram_ok)):
        linked = client.post(
            f"/api/v1/telegram/webhook/{telegram_id}",
            headers={"X-Telegram-Bot-Api-Secret-Token": telegram_secret},
            json={"update_id": 7001, "message": {"chat": {"id": 70001, "type": "private"}, "from": {"id": 70001, "username": "rch_demo_approver"}, "text": f"/link {link_code}"}},
        )
    assert linked.status_code == 200 and linked.json()["handled"] == "account_linked"

    # CRM customer, confirmed order, and its separate line are seeded as provider data.
    provider_records = {
        "customers": [{"ext_id": "CRM-C-001", "company_name": "Acme Industrial Ltd.", "contact_email": "buyer@acme.example", "currency_code": "USD", "status": "active"}],
        "orders": [{"ext_id": "CRM-SO-RCH-001", "order_number": "SO-RCH-001", "customer_ext_id": "CRM-C-001", "status": "confirmed", "total_amount": 1255, "currency": "USD"}],
        "order_lines": [{"ext_id": "CRM-SO-RCH-001-L1", "order_ext_id": "CRM-SO-RCH-001", "order_number": "SO-RCH-001", "line_number": 1, "product_ext_id": "IMS-P-VALVE-42", "sku_code": "VALVE-42", "quantity": 10, "unit_price": 125.5}],
        "products": [{"ext_id": "IMS-P-VALVE-42", "sku_code": "VALVE-42", "title": "High-Pressure Control Valve", "unit_cost": 125.5, "currency": "USD", "status": "active"}],
        "inventory": [{"ext_id": "IMS-INV-001", "product_ext_id": "IMS-P-VALVE-42", "sku_code": "VALVE-42", "location_code": "WH-MAIN", "on_hand_qty": 3, "reserved_qty": 0, "available_qty": 3}],
        "vendors": [{"ext_id": "VMS-V-001", "vendor_code": "VMS-V-001", "name": "Acme Industrial Supply", "contact_email": "sales@acme-supply.example", "currency": "USD", "status": "active"}],
        "reservations": [],
        "purchase_orders": [],
        "goods_receipts": [],
        "goods_receipt_lines": [],
    }
    for resource, items in provider_records.items():
        seeded = httpx.post(f"{test_provider_url}/__test__/seed/{resource}", json={"items": items}, timeout=5)
        assert seeded.status_code == 200, seeded.text

    # Customer must be synchronized before its order so the CRM relationship resolves safely.
    _demo_mapping(client, headers, crm, "customers", "customer", [
        _rule("ext_id", "customer_code"), _rule("company_name", "name"), _rule("contact_email", "email"),
        _rule("currency_code", "currency"), _rule("status", "status"),
    ], provider_records["customers"][0])
    _demo_mapping(client, headers, crm, "orders", "sales_order", [
        _rule("order_number", "order_number"), _rule("customer_ext_id", "customer_ext_id"),
        _rule("status", "status"), _rule("total_amount", "total_amount", "to_number"), _rule("currency", "currency"),
    ], provider_records["orders"][0])
    _demo_mapping(client, headers, crm, "order_lines", "sales_order_line", [
        _rule("order_ext_id", "sales_order_ext_id"), _rule("order_number", "order_number"),
        _rule("line_number", "line_number", "to_int"), _rule("sku_code", "sku"),
        _rule("quantity", "quantity", "to_number"), _rule("unit_price", "unit_price", "to_number"),
    ], provider_records["order_lines"][0])
    _sync(client, headers, crm, "customers", "customer")
    _sync(client, headers, crm, "orders", "sales_order")
    _sync(client, headers, crm, "order_lines", "sales_order_line")

    _demo_mapping(client, headers, ims, "products", "product", [
        _rule("sku_code", "sku"), _rule("title", "name"), _rule("unit_cost", "unit_cost", "to_number"),
        _rule("currency", "currency"), _rule("status", "status"),
    ], provider_records["products"][0])
    _demo_mapping(client, headers, ims, "inventory", "inventory_balance", [
        _rule("product_ext_id", "product_ext_id"), _rule("location_code", "location_code"),
        _rule("on_hand_qty", "on_hand_qty", "to_number"), _rule("reserved_qty", "reserved_qty", "to_number"),
        _rule("available_qty", "available_qty", "to_number"),
    ], provider_records["inventory"][0])
    _sync(client, headers, ims, "products", "product")
    _sync(client, headers, ims, "inventory", "inventory_balance")

    _demo_mapping(client, headers, vms, "vendors", "vendor", [
        _rule("vendor_code", "vendor_code"), _rule("name", "name"), _rule("contact_email", "contact_email"),
        _rule("currency", "currency"), _rule("status", "status"),
    ], provider_records["vendors"][0])
    _demo_mapping(client, headers, vms, "goods_receipts", "goods_receipt", [
        _rule("receipt_number", "receipt_number"), _rule("po_number", "po_number"),
        _rule("location_code", "location_code"), _rule("status", "status"), _rule("received_at", "received_at"),
    ], {"receipt_number": "GR-RCH-001", "po_number": "PO-RCH-001", "location_code": "WH-MAIN", "status": "received"})
    _demo_mapping(client, headers, vms, "goods_receipt_lines", "goods_receipt_line", [
        _rule("goods_receipt_ext_id", "goods_receipt_ext_id"), _rule("sku_code", "sku"),
        _rule("received_quantity", "received_quantity", "to_number"), _rule("accepted_quantity", "accepted_quantity", "to_number"),
        _rule("rejected_quantity", "rejected_quantity", "to_number"), _rule("damaged_quantity", "damaged_quantity", "to_number"),
    ], {"goods_receipt_ext_id": "GR-RCH-001", "sku_code": "VALVE-42", "received_quantity": 7, "accepted_quantity": 7, "rejected_quantity": 0, "damaged_quantity": 0})
    _sync(client, headers, vms, "vendors", "vendor")

    sf = get_session_factory()
    with sf() as db:
        customer = db.execute(select(Customer).where(Customer.organization_id == uuid.UUID(headers["X-Organization-ID"]), Customer.name == "Acme Industrial Ltd.")).scalar_one()
        order = db.execute(select(SalesOrder).where(SalesOrder.organization_id == customer.organization_id, SalesOrder.order_number == "SO-RCH-001")).scalar_one()
        line = db.execute(select(SalesOrderLine).where(SalesOrderLine.sales_order_id == order.id)).scalar_one()
        product = db.execute(select(Product).where(Product.organization_id == customer.organization_id, Product.sku == "VALVE-42")).scalar_one()
        balance = db.execute(select(InventoryBalance).where(InventoryBalance.organization_id == customer.organization_id, InventoryBalance.product_id == product.id)).scalar_one()
        vendor = db.execute(select(Vendor).where(Vendor.organization_id == customer.organization_id, Vendor.vendor_code == "VMS-V-001")).scalar_one()
        assert order.customer_id == customer.id
        assert line.quantity == Decimal("10")
        assert line.product_id == product.id, "late IMS product sync must resolve the earlier CRM line by SKU"
        assert balance.on_hand_qty == Decimal("3") and balance.available_qty == Decimal("3")

    telegram_calls: list[dict] = []

    def _capture_telegram_call(token, method, payload, **kwargs):
        telegram_calls.append({"method": method, "json": payload or {}})
        return {"ok": True, "result": {"message_id": 11}}

    with patch("app.modules.telegram.service._telegram_api_call", side_effect=_capture_telegram_call):
        started = client.post("/api/v1/workflows/order-to-procurement", headers=headers, json={
            "sales_order_id": str(order.id), "inventory_connection_id": ims, "procurement_connection_id": vms,
            "vendor_id": str(vendor.id), "idempotency_key": "SO-RCH-001-demo-workflow",
        })
    assert started.status_code == 201, started.text
    workflow_id = started.json()["id"]
    assert started.json()["status"] == "awaiting_approval"
    approval_message = next((call["json"] for call in telegram_calls if call["json"].get("reply_markup")), None)
    assert approval_message is not None
    assert approval_message["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"wf_approve:{workflow_id}"
    with sf() as db:
        balance = db.execute(select(InventoryBalance).where(InventoryBalance.organization_id == customer.organization_id, InventoryBalance.product_id == product.id)).scalar_one()
        assert balance.reserved_qty == Decimal("3") and balance.available_qty == Decimal("0")
        reserved = db.execute(select(Reservation).where(Reservation.sales_order_id == order.id, Reservation.status == "confirmed")).scalars().all()
        assert sum((r.quantity for r in reserved), Decimal("0")) == Decimal("3")

    # An unlinked Telegram account cannot approve, while the linked approver can.
    with patch("app.modules.telegram.service._telegram_api_call", side_effect=_capture_telegram_call):
        unauthorized = client.post(
            f"/api/v1/telegram/webhook/{telegram_id}",
            headers={"X-Telegram-Bot-Api-Secret-Token": telegram_secret},
            json={"update_id": 7002, "callback_query": {"id": "cb-unlinked-demo", "from": {"id": 70002}, "data": f"wf_approve:{workflow_id}"}},
        )
    assert unauthorized.status_code == 403
    with patch("app.modules.telegram.service._telegram_api_call", side_effect=_capture_telegram_call):
        approve = client.post(
            f"/api/v1/telegram/webhook/{telegram_id}",
            headers={"X-Telegram-Bot-Api-Secret-Token": telegram_secret},
            json={"update_id": 7003, "callback_query": {"id": "cb-approved-demo", "from": {"id": 70001, "username": "rch_demo_approver"}, "data": f"wf_approve:{workflow_id}"}},
        )
    assert approve.status_code == 200 and approve.json()["decision"] == "approve", approve.text
    assert approve.json()["workflow_status"] == "awaiting_receipt"
    external_po = httpx.get(f"{test_provider_url}/api/purchase-orders", headers={"X-API-Key": "test-api-key-valid"}, timeout=5).json()["items"]
    assert len(external_po) == 1
    assert external_po[0]["vendor_ext_id"] == "VMS-V-001"
    with sf() as db:
        po_number = db.execute(
            select(PurchaseOrderReference.po_number).where(
                PurchaseOrderReference.organization_id == customer.organization_id
            )
        ).scalar_one()

    # Receive the seven-unit shortage and synchronize header + detail before lifecycle closure.
    receipt = {"ext_id": "GR-RCH-001", "receipt_number": "GR-RCH-001", "po_number": po_number, "location_code": "WH-MAIN", "status": "received", "received_at": "2026-11-30T00:00:00Z"}
    receipt_line = {"ext_id": "GR-RCH-001-L1", "goods_receipt_ext_id": "GR-RCH-001", "sku_code": "VALVE-42", "received_quantity": 7, "accepted_quantity": 7, "rejected_quantity": 0, "damaged_quantity": 0}
    httpx.post(f"{test_provider_url}/__test__/seed/goods_receipts", json={"items": [receipt]}, timeout=5).raise_for_status()
    httpx.post(f"{test_provider_url}/__test__/seed/goods_receipt_lines", json={"items": [receipt_line]}, timeout=5).raise_for_status()
    _sync(client, headers, vms, "goods_receipts", "goods_receipt")
    _sync(client, headers, vms, "goods_receipt_lines", "goods_receipt_line")

    with sf() as db:
        db.expire_all()
        order = db.get(SalesOrder, order.id)
        workflow = db.get(WorkflowExecution, uuid.UUID(workflow_id))
        balances = db.execute(select(InventoryBalance).where(InventoryBalance.organization_id == customer.organization_id, InventoryBalance.product_id == product.id)).scalar_one()
        receipts = db.execute(select(GoodsReceipt).where(GoodsReceipt.organization_id == customer.organization_id)).scalars().all()
        po = db.execute(select(PurchaseOrderReference).where(PurchaseOrderReference.organization_id == customer.organization_id)).scalar_one()
        assert order is not None and order.status == "inventory_reserved"
        assert workflow is not None and workflow.status == "completed"
        assert balances.on_hand_qty == Decimal("10") and balances.reserved_qty == Decimal("10") and balances.available_qty == Decimal("0")
        assert len(receipts) == 1 and po.status == "received"

    # Verify persisted sync/audit/workflow telemetry is visible to Super Admin.
    from scripts.provision_platform_admin import provision_platform_admin

    admin_email = "rch-demo-monitor@example.com"
    admin_password = "RchDemoMonitor#2026"
    provision_platform_admin(email=admin_email, password=admin_password, full_name="RCH Demo Monitor")
    admin_login = client.post("/api/v1/super-admin/auth/login", json={"email": admin_email, "password": admin_password})
    assert admin_login.status_code == 200, admin_login.text
    admin_headers = auth_headers(admin_login.json()["access_token"])
    for path in ("overview", "integrations", "synchronization", "workflows", "activity"):
        monitored = client.get(f"/api/v1/super-admin/{path}", headers=admin_headers)
        assert monitored.status_code == 200, monitored.text
        assert "RCH Demo Acme Tenant" in monitored.text or path == "overview"
