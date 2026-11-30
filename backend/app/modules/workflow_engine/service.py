from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import utcnow
from app.core.errors import ForbiddenError, NotFoundError, RCHError
from app.core.security import APPROVER_ROLES, TenantContext
from app.core.telemetry import get_correlation_id
from app.modules.audit.service import record_audit_event
from app.modules.canonical_model.models import (
    CANONICAL_SCHEMA_VERSION,
    ExternalRecordLink,
    GoodsReceipt,
    GoodsReceiptLine,
    InventoryBalance,
    InventoryLocation,
    Product,
    PurchaseOrderLine,
    PurchaseOrderReference,
    PurchaseRequest,
    PurchaseRequestLine,
    Reservation,
    SalesOrder,
    SalesOrderLine,
    StockMovement,
    Vendor,
)
from app.modules.connector_registry.models import ConnectorManifest
from app.modules.identity.models import Membership, User
from app.modules.integration_engine.models import IntegrationConnection
from app.modules.integration_engine.schemas import ExecuteRequestInput
from app.modules.integration_engine.service import (
    execute_connection_request,
    get_active_definition_or_400,
)
from app.modules.workflow_engine.models import (
    WorkflowDefinition,
    WorkflowExecution,
    WorkflowStepExecution,
)
from app.modules.workflow_engine.schemas import (
    ApproveWorkflowRequest,
    StartOrderToProcurementRequest,
    WorkflowExecutionResponse,
    WorkflowStepResponse,
)

ORDER_TO_PROCUREMENT_KEY = "order_to_procurement"

ORDER_TO_PROCUREMENT_STEPS = [
    {"step_index": 0, "step_name": "validate_sales_order", "step_type": "compute"},
    {"step_index": 1, "step_name": "reserve_available_stock", "step_type": "external_write"},
    {"step_index": 2, "step_name": "create_purchase_request", "step_type": "compute"},
    {"step_index": 3, "step_name": "procurement_approval_gate", "step_type": "approval_gate"},
    {"step_index": 4, "step_name": "submit_purchase_order", "step_type": "external_write"},
]

UNCERTAIN_WRITE_CATEGORIES = frozenset({"timeout", "network_error", "upstream_server_error"})


def _ensure_order_to_procurement_definition(
    db: Session, organization_id: uuid.UUID
) -> WorkflowDefinition:
    defn = db.execute(
        select(WorkflowDefinition).where(
            WorkflowDefinition.organization_id == organization_id,
            WorkflowDefinition.workflow_key == ORDER_TO_PROCUREMENT_KEY,
            WorkflowDefinition.version == 1,
        )
    ).scalar_one_or_none()
    if defn is None:
        candidate = WorkflowDefinition(
            organization_id=organization_id,
            workflow_key=ORDER_TO_PROCUREMENT_KEY,
            version=1,
            name="Order-to-Procurement Coordination Workflow",
            status="active",
            default_timeout_seconds=300,
            steps_schema=ORDER_TO_PROCUREMENT_STEPS,
        )
        try:
            with db.begin_nested():
                db.add(candidate)
                db.flush()
            defn = candidate
        except IntegrityError:
            defn = db.execute(
                select(WorkflowDefinition).where(
                    WorkflowDefinition.organization_id == organization_id,
                    WorkflowDefinition.workflow_key == ORDER_TO_PROCUREMENT_KEY,
                    WorkflowDefinition.version == 1,
                )
            ).scalar_one_or_none()
            if defn is None:
                raise
    return defn


def _serialize_execution(db: Session, execution: WorkflowExecution) -> WorkflowExecutionResponse:
    steps = (
        db.execute(
            select(WorkflowStepExecution)
            .where(WorkflowStepExecution.workflow_execution_id == execution.id)
            .order_by(WorkflowStepExecution.step_index.asc())
        )
        .scalars()
        .all()
    )
    return WorkflowExecutionResponse(
        id=execution.id,
        organization_id=execution.organization_id,
        workflow_definition_id=execution.workflow_definition_id,
        workflow_key=execution.workflow_key,
        status=execution.status,
        idempotency_key=execution.idempotency_key,
        checkpoint_step_index=execution.checkpoint_step_index,
        context_payload=execution.context_payload,
        correlation_id=execution.correlation_id,
        started_at=execution.started_at,
        completed_at=execution.completed_at,
        error_message=execution.error_message,
        steps=[
            WorkflowStepResponse(
                id=s.id,
                step_index=s.step_index,
                step_name=s.step_name,
                step_type=s.step_type,
                status=s.status,
                attempt_count=s.attempt_count,
                max_attempts=s.max_attempts,
                idempotency_key=s.idempotency_key,
                external_connection_id=s.external_connection_id,
                external_operation_ref=s.external_operation_ref,
                output_payload=s.output_payload,
                error_category=s.error_category,
                error_message=s.error_message,
                approved_by_user_id=s.approved_by_user_id,
                approved_at=s.approved_at,
                started_at=s.started_at,
                completed_at=s.completed_at,
            )
            for s in steps
        ],
    )


def _get_step(db: Session, exec_id: uuid.UUID, idx: int) -> WorkflowStepExecution:
    step = db.execute(
        select(WorkflowStepExecution).where(
            WorkflowStepExecution.workflow_execution_id == exec_id,
            WorkflowStepExecution.step_index == idx,
        )
    ).scalar_one()
    return step


def _lock_inventory_balance_for_reservation(
    db: Session,
    *,
    organization_id: uuid.UUID,
    product: Product,
    location_id: uuid.UUID | None,
) -> InventoryBalance:
    """Lock and return the deterministic InventoryBalance row for reservation."""
    if location_id is not None:
        balance = db.execute(
            select(InventoryBalance)
            .where(
                InventoryBalance.organization_id == organization_id,
                InventoryBalance.product_id == product.id,
                InventoryBalance.location_id == location_id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if balance is None:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="inventory_balance_not_found",
                message=f"No inventory balance found for product '{product.sku}' at location '{location_id}'.",
            )
        return balance

    balances = (
        db.execute(
            select(InventoryBalance)
            .where(
                InventoryBalance.organization_id == organization_id,
                InventoryBalance.product_id == product.id,
            )
            .order_by(InventoryBalance.product_id.asc(), InventoryBalance.location_id.asc())
            .with_for_update()
        )
        .scalars()
        .all()
    )
    if len(balances) > 1:
        raise RCHError(
            status_code=422,
            error_category="validation_error",
            code="ambiguous_inventory_location",
            message=(
                f"Multiple inventory locations found for product '{product.sku}'. "
                "Specify 'location_id' to select a warehouse."
            ),
        )
    if not balances:
        raise RCHError(
            status_code=422,
            error_category="validation_error",
            code="inventory_balance_not_found",
            message=f"No inventory balance found for product '{product.sku}'.",
        )
    return balances[0]


def _resolve_order_line_product(
    db: Session, *, organization_id: uuid.UUID, line: SalesOrderLine
) -> Product:
    product = (
        db.execute(
            select(Product).where(
                Product.id == line.product_id,
                Product.organization_id == organization_id,
            )
        ).scalar_one_or_none()
        if line.product_id
        else db.execute(
            select(Product).where(
                Product.organization_id == organization_id,
                Product.sku == line.sku,
            )
        ).scalar_one_or_none()
    )
    if product is None:
        raise RCHError(
            status_code=422,
            error_category="validation_error",
            code="product_not_found",
            message=f"Product '{line.sku}' was not found for this organization.",
        )
    return product


def _run_reserve_stock_step(
    db: Session,
    ctx: TenantContext,
    execution: WorkflowExecution,
    step: WorkflowStepExecution,
    *,
    reconcile_first: bool = False,
) -> bool:
    """Execute multi-line stock reservation against the external IMS connection.

    1. Aggregates and locks all target InventoryBalance rows in deterministic sorted
       (product_id, location_id) order in one short PostgreSQL transaction.
    2. Places atomic local holds + pending Reservation rows per line, then commits.
    3. Executes per-line external reservation calls outside DB row locks with
       deterministic idempotency keys and independent outcome tracking.
    """
    cfg = dict(execution.context_payload or {})
    inv_conn_id = uuid.UUID(cfg["inventory_connection_id"])
    sales_order_id = uuid.UUID(cfg["sales_order_id"])
    order = db.get(SalesOrder, sales_order_id)
    assert order is not None

    lines = (
        db.execute(
            select(SalesOrderLine)
            .where(
                SalesOrderLine.organization_id == ctx.organization_id,
                SalesOrderLine.sales_order_id == order.id,
            )
            .order_by(SalesOrderLine.line_number.asc().nulls_last(), SalesOrderLine.created_at.asc(), SalesOrderLine.id.asc())
        )
        .scalars()
        .all()
    )
    if not lines:
        raise RCHError(
            status_code=422,
            error_category="validation_error",
            code="empty_sales_order",
            message=f"SalesOrder '{order.order_number}' has no order lines.",
        )

    requested_location_id = uuid.UUID(cfg["location_id"]) if cfg.get("location_id") else None
    step.status = "running"
    step.attempt_count += 1
    step.external_connection_id = inv_conn_id
    step.started_at = step.started_at or utcnow()
    step.timeout_at = utcnow() + timedelta(seconds=60)

    line_plans: list[dict[str, Any]] = list(cfg.get("line_reservations") or [])
    shortage_lines: list[dict[str, Any]] = list(cfg.get("shortage_lines") or [])

    if not line_plans and not reconcile_first:
        # Resolve products & target (product_id, location_id) pairs for every line
        resolved_lines: list[tuple[SalesOrderLine, Product, uuid.UUID]] = []
        unique_pairs: set[tuple[uuid.UUID, uuid.UUID]] = set()
        for line in lines:
            prod = _resolve_order_line_product(db, organization_id=ctx.organization_id, line=line)
            if requested_location_id is not None:
                target_loc_id = requested_location_id
            else:
                loc_ids = (
                    db.execute(
                        select(InventoryBalance.location_id).where(
                            InventoryBalance.organization_id == ctx.organization_id,
                            InventoryBalance.product_id == prod.id,
                        )
                    )
                    .scalars()
                    .all()
                )
                if len(loc_ids) > 1:
                    raise RCHError(
                        status_code=422,
                        error_category="validation_error",
                        code="ambiguous_inventory_location",
                        message=f"Multiple inventory locations found for product '{prod.sku}'. Specify 'location_id'.",
                    )
                if not loc_ids:
                    raise RCHError(
                        status_code=422,
                        error_category="validation_error",
                        code="inventory_balance_not_found",
                        message=f"No inventory balance found for product '{prod.sku}'.",
                    )
                target_loc_id = loc_ids[0]
            resolved_lines.append((line, prod, target_loc_id))
            unique_pairs.add((prod.id, target_loc_id))

        # Acquire all InventoryBalance row locks in deterministic sorted (product_id, location_id) order
        locked_balances: dict[tuple[uuid.UUID, uuid.UUID], InventoryBalance] = {}
        remaining_avail: dict[tuple[uuid.UUID, uuid.UUID], Decimal] = {}
        for prod_id, loc_id in sorted(unique_pairs, key=lambda pair: (str(pair[0]), str(pair[1]))):
            bal = db.execute(
                select(InventoryBalance)
                .where(
                    InventoryBalance.organization_id == ctx.organization_id,
                    InventoryBalance.product_id == prod_id,
                    InventoryBalance.location_id == loc_id,
                )
                .with_for_update()
            ).scalar_one_or_none()
            if bal is None:
                raise RCHError(
                    status_code=422,
                    error_category="validation_error",
                    code="inventory_balance_not_found",
                    message=f"No inventory balance found for product '{prod_id}' at location '{loc_id}'.",
                )
            locked_balances[(prod_id, loc_id)] = bal
            remaining_avail[(prod_id, loc_id)] = bal.available_qty

        line_plans = []
        shortage_lines = []
        for line, prod, loc_id in resolved_lines:
            key = (prod.id, loc_id)
            avail = remaining_avail[key]
            qty_to_reserve = min(avail, line.quantity)
            shortage_qty = max(line.quantity - qty_to_reserve, Decimal("0"))
            remaining_avail[key] = avail - qty_to_reserve

            res_id: str | None = None
            if qty_to_reserve > 0:
                reservation = Reservation(
                    organization_id=ctx.organization_id,
                    sales_order_id=order.id,
                    sales_order_line_id=line.id,
                    workflow_execution_id=execution.id,
                    product_id=prod.id,
                    location_id=loc_id,
                    quantity=qty_to_reserve,
                    status="pending",
                    schema_version=CANONICAL_SCHEMA_VERSION,
                )
                db.add(reservation)
                db.flush()
                res_id = str(reservation.id)

                bal = locked_balances[key]
                bal.reserved_qty = bal.reserved_qty + qty_to_reserve
                bal.available_qty = max(bal.on_hand_qty - bal.reserved_qty, Decimal("0"))

            line_plans.append(
                {
                    "sales_order_line_id": str(line.id),
                    "line_number": line.line_number,
                    "product_id": str(prod.id),
                    "sku": line.sku,
                    "uom": line.uom or prod.uom,
                    "location_id": str(loc_id),
                    "requested_qty": float(line.quantity),
                    "reserved_qty": float(qty_to_reserve),
                    "shortage_qty": float(shortage_qty),
                    "reservation_id": res_id,
                    "status": "pending" if qty_to_reserve > 0 else "no_stock",
                    "external_reservation_ref": None,
                }
            )
            if shortage_qty > 0:
                unit_cost = float(prod.unit_cost if prod and prod.unit_cost is not None else line.unit_price)
                shortage_lines.append(
                    {
                        "sales_order_line_id": str(line.id),
                        "line_number": line.line_number,
                        "product_id": str(prod.id),
                        "sku": line.sku,
                        "uom": line.uom or prod.uom,
                        "requested_qty": float(line.quantity),
                        "available_qty": float(avail),
                        "shortage_qty": float(shortage_qty),
                        "unit_cost": unit_cost,
                    }
                )

        total_reserved = sum((Decimal(str(p["reserved_qty"])) for p in line_plans), Decimal("0"))
        total_shortage = sum((Decimal(str(p["shortage_qty"])) for p in line_plans), Decimal("0"))
        cfg["line_reservations"] = line_plans
        cfg["shortage_lines"] = shortage_lines
        cfg["reserved_qty"] = float(total_reserved)
        cfg["shortage_qty"] = float(total_shortage)
        first_res = next((p for p in line_plans if p.get("reservation_id")), None)
        if first_res is not None:
            cfg["reservation_id"] = first_res["reservation_id"]
            cfg["location_id"] = first_res["location_id"]
        if shortage_lines:
            cfg["shortage_sku"] = shortage_lines[0]["sku"]
            cfg["shortage_unit_cost"] = shortage_lines[0]["unit_cost"]
        execution.context_payload = cfg
        # Commit atomic local holds BEFORE any external HTTP call
        db.commit()
    else:
        db.flush()

    active_reservations = [p for p in line_plans if Decimal(str(p["reserved_qty"])) > 0]
    if not active_reservations:
        step.status = "completed"
        step.completed_at = utcnow()
        step.output_payload = {
            "reserved_qty": 0.0,
            "shortage_qty": float(cfg.get("shortage_qty", 0.0)),
            "line_reservations": line_plans,
            "note": "No available stock to reserve; proceeding to procurement shortage.",
        }
        execution.checkpoint_step_index = 2
        db.commit()
        return True

    # Execute per-line external reservation calls outside DB row locks
    single_active = len(active_reservations) == 1
    any_reconciled = False
    for idx, plan in enumerate(active_reservations):
        if plan.get("status") == "confirmed" and plan.get("external_reservation_ref"):
            continue
        res_uuid = uuid.UUID(plan["reservation_id"])
        qty_to_reserve = Decimal(str(plan["reserved_qty"]))
        line_idem = step.idempotency_key if single_active else f"{step.idempotency_key}:{res_uuid}"
        line_plans = [dict(p) for p in line_plans]
        plan = next(p for p in line_plans if p.get("reservation_id") == str(res_uuid))
        plan["idempotency_key"] = line_idem

        ext_ref: str | None = None
        reconciled_existing = False
        if reconcile_first or plan.get("status") == "uncertain":
            try:
                probe = execute_connection_request(
                    db,
                    ctx,
                    inv_conn_id,
                    ExecuteRequestInput(
                        resource_name=cfg["reservation_reconcile_resource_name"],
                        path_params={"ext_id": line_idem},
                    ),
                )
                if isinstance(probe.data, dict) and probe.data.get("ext_id"):
                    ext_ref = str(probe.data["ext_id"])
                    reconciled_existing = True
                    any_reconciled = True
            except RCHError:
                reconciled_existing = False

        if not reconciled_existing:
            try:
                write_res = execute_connection_request(
                    db,
                    ctx,
                    inv_conn_id,
                    ExecuteRequestInput(
                        resource_name=cfg["reservation_resource_name"],
                        json_body={
                            "order_ext_id": order.order_number,
                            "product_ext_id": plan["sku"],
                            "quantity": float(qty_to_reserve),
                        },
                        idempotency_key=line_idem,
                    ),
                )
                if isinstance(write_res.data, dict) and write_res.data.get("ext_id"):
                    ext_ref = str(write_res.data["ext_id"])
                else:
                    raise RCHError(
                        status_code=502,
                        error_category="malformed_response",
                        code="missing_external_reservation_ref",
                        message="External provider did not return an external reservation reference.",
                    )
            except RCHError as exc:
                is_uncertain = exc.error_category in UNCERTAIN_WRITE_CATEGORIES and (
                    exc.details.get("upstream_status") in (504, 503, None)
                )
                locked_exec = db.execute(
                    select(WorkflowExecution).where(WorkflowExecution.id == execution.id).with_for_update()
                ).scalar_one()
                locked_step = _get_step(db, execution.id, 1)
                locked_res = db.execute(
                    select(Reservation).where(Reservation.id == res_uuid).with_for_update()
                ).scalar_one()
                locked_step.error_category = exc.error_category
                locked_step.error_message = exc.message

                if is_uncertain:
                    plan["status"] = "uncertain"
                    locked_res.status = "uncertain"
                    locked_step.status = "uncertain_outcome"
                    locked_exec.status = "uncertain_outcome"
                    locked_exec.error_message = (
                        "External reservation write ended with an uncertain outcome. "
                        "Run reconciliation before retrying to prevent duplicate stock reservation."
                    )
                else:
                    plan["status"] = "failed"
                    locked_res.status = "failed"
                    locked_step.status = "failed"
                    locked_exec.status = "failed"
                    locked_exec.error_message = f"External reservation failed: {exc.message}"
                    locked_bal = db.execute(
                        select(InventoryBalance)
                        .where(
                            InventoryBalance.organization_id == ctx.organization_id,
                            InventoryBalance.product_id == uuid.UUID(plan["product_id"]),
                            InventoryBalance.location_id == uuid.UUID(plan["location_id"]),
                        )
                        .with_for_update()
                    ).scalar_one_or_none()
                    if locked_bal is not None:
                        locked_bal.reserved_qty = max(locked_bal.reserved_qty - qty_to_reserve, Decimal("0"))
                        locked_bal.available_qty = max(
                            locked_bal.on_hand_qty - locked_bal.reserved_qty, Decimal("0")
                        )

                err_cfg = dict(locked_exec.context_payload or {})
                err_cfg["line_reservations"] = line_plans
                locked_exec.context_payload = err_cfg
                from app.modules.telegram.service import notify_tenant_event

                notify_tenant_event(
                    db,
                    organization_id=ctx.organization_id,
                    category="workflow_conflict",
                    title="Workflow Exception",
                    message=f"Workflow {locked_exec.id} entered '{locked_exec.status}': {locked_exec.error_message}",
                )
                record_audit_event(
                    db,
                    organization_id=ctx.organization_id,
                    actor_user_id=ctx.user_id,
                    connection_id=inv_conn_id,
                    workflow_execution_id=locked_exec.id,
                    correlation_id=locked_exec.correlation_id,
                    operation="workflow.step.reserve_stock",
                    result="failure",
                    error_category=exc.error_category,
                    message=locked_exec.error_message,
                    details={
                        "step_status": locked_step.status,
                        "reservation_id": str(res_uuid),
                        "idempotency_key": line_idem,
                    },
                )
                db.commit()
                return False

        # External reservation for this line confirmed -> persist Reservation + StockMovement
        locked_exec = db.execute(
            select(WorkflowExecution).where(WorkflowExecution.id == execution.id).with_for_update()
        ).scalar_one()
        locked_res = db.execute(
            select(Reservation).where(Reservation.id == res_uuid).with_for_update()
        ).scalar_one()
        locked_res.status = "confirmed"
        locked_res.external_reservation_ref = ext_ref
        plan["status"] = "confirmed"
        plan["external_reservation_ref"] = ext_ref

        db.add(
            StockMovement(
                organization_id=ctx.organization_id,
                product_id=uuid.UUID(plan["product_id"]),
                location_id=uuid.UUID(plan["location_id"]),
                movement_type="reservation",
                quantity_delta=-qty_to_reserve,
                reference_type="reservation",
                reference_id=str(res_uuid),
                schema_version=CANONICAL_SCHEMA_VERSION,
            )
        )
        upd_cfg = dict(locked_exec.context_payload or {})
        upd_cfg["line_reservations"] = line_plans
        if not upd_cfg.get("external_reservation_ref"):
            upd_cfg["external_reservation_ref"] = ext_ref
        locked_exec.context_payload = upd_cfg
        db.commit()

    # All active lines confirmed
    confirmed_reservations = [p for p in line_plans if Decimal(str(p["reserved_qty"])) > 0]
    locked_exec = db.execute(
        select(WorkflowExecution).where(WorkflowExecution.id == execution.id).with_for_update()
    ).scalar_one()
    locked_step = _get_step(db, execution.id, 1)
    first_ext_ref = confirmed_reservations[0].get("external_reservation_ref") if confirmed_reservations else None
    locked_step.status = "completed"
    locked_step.external_operation_ref = first_ext_ref
    locked_step.error_category = None
    locked_step.error_message = None
    locked_step.completed_at = utcnow()
    locked_step.output_payload = {
        "reserved_qty": float(cfg.get("reserved_qty", 0.0)),
        "shortage_qty": float(cfg.get("shortage_qty", 0.0)),
        "external_reservation_ref": first_ext_ref,
        "recovered_via_reconciliation": any_reconciled,
        "line_reservations": line_plans,
    }
    final_cfg = dict(locked_exec.context_payload or {})
    final_cfg["line_reservations"] = line_plans
    final_cfg["external_reservation_ref"] = first_ext_ref
    locked_exec.context_payload = final_cfg
    locked_exec.checkpoint_step_index = 2
    locked_exec.status = "running"
    locked_exec.error_message = None

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=inv_conn_id,
        workflow_execution_id=locked_exec.id,
        correlation_id=locked_exec.correlation_id,
        operation="workflow.step.reserve_stock",
        result="success",
        message=f"Confirmed external stock reservations ({len(active_reservations)} line(s), reconciled={any_reconciled}).",
        details=locked_step.output_payload,
    )
    db.commit()
    return True


def _run_shortage_and_approval_gate(
    db: Session, ctx: TenantContext, execution: WorkflowExecution
) -> None:
    cfg = dict(execution.context_payload or {})
    shortage_lines: list[dict[str, Any]] = list(cfg.get("shortage_lines") or [])
    shortage_qty = Decimal(str(cfg.get("shortage_qty", 0)))
    if not shortage_lines and shortage_qty > 0 and cfg.get("shortage_sku"):
        shortage_lines = [
            {
                "product_id": None,
                "sku": cfg["shortage_sku"],
                "shortage_qty": float(shortage_qty),
                "unit_cost": float(cfg.get("shortage_unit_cost", 0)),
            }
        ]

    step2 = _get_step(db, execution.id, 2)
    step3 = _get_step(db, execution.id, 3)

    if shortage_qty <= 0 and not shortage_lines:
        step2.status = "completed"
        step2.completed_at = utcnow()
        step2.output_payload = {"purchase_request_created": False, "reason": "Full stock reserved"}
        step3.status = "completed"
        step3.completed_at = utcnow()
        step3.output_payload = {"skipped": True, "reason": "No procurement shortage"}
        step4 = _get_step(db, execution.id, 4)
        step4.status = "completed"
        step4.completed_at = utcnow()
        step4.output_payload = {"skipped": True}
        execution.status = "completed"
        execution.checkpoint_step_index = 5
        execution.completed_at = utcnow()
        so_id_str = (execution.context_payload or {}).get("sales_order_id")
        order = (
            db.execute(
                select(SalesOrder)
                .where(SalesOrder.id == uuid.UUID(str(so_id_str)), SalesOrder.organization_id == ctx.organization_id)
                .with_for_update()
            ).scalar_one_or_none()
            if so_id_str
            else None
        )
        if order is not None and order.status not in ("cancelled", "failed"):
            order.status = "inventory_reserved"
        from app.modules.telegram.service import notify_tenant_event

        notify_tenant_event(
            db,
            organization_id=ctx.organization_id,
            category="workflow_completed",
            title="Workflow Completed",
            message=f"Workflow {execution.id} completed (inventory reserved).",
        )
        db.commit()
        return

    if cfg.get("purchase_request_id"):
        return

    procurement_connection_id = uuid.UUID(cfg["procurement_connection_id"])
    preferred_vendor_id = uuid.UUID(cfg["vendor_id"]) if cfg.get("vendor_id") else None
    order = db.get(SalesOrder, uuid.UUID(cfg["sales_order_id"]))
    order_currency = order.currency if order is not None else "USD"
    vendor_query = (
        select(Vendor)
        .join(ExternalRecordLink, ExternalRecordLink.canonical_entity_id == Vendor.id)
        .where(
            Vendor.organization_id == ctx.organization_id,
            Vendor.status == "active",
            ExternalRecordLink.organization_id == ctx.organization_id,
            ExternalRecordLink.connection_id == procurement_connection_id,
            ExternalRecordLink.canonical_entity_type == "vendor",
        )
        .order_by((Vendor.currency == order_currency).desc().nulls_last(), Vendor.vendor_code, Vendor.id)
        .limit(1)
    )
    if preferred_vendor_id:
        vendor = db.get(Vendor, preferred_vendor_id)
    else:
        vendor = db.scalars(vendor_query).first()
    if vendor is not None:
        cfg["vendor_id"] = str(vendor.id)

    # Create Purchase Request + N PurchaseRequestLines for all shortages
    total_est = sum(
        (Decimal(str(sl["shortage_qty"])) * Decimal(str(sl.get("unit_cost", 0))) for sl in shortage_lines),
        Decimal("0"),
    )
    pr_num = f"PR-{execution.id.hex[:8].upper()}"
    pr = PurchaseRequest(
        organization_id=ctx.organization_id,
        sales_order_id=uuid.UUID(cfg["sales_order_id"]),
        vendor_id=vendor.id if vendor is not None else None,
        request_number=pr_num,
        status="pending_approval",
        total_estimated_amount=total_est,
        currency=order_currency,
        schema_version=CANONICAL_SCHEMA_VERSION,
    )
    db.add(pr)
    db.flush()
    for sl in shortage_lines:
        db.add(
            PurchaseRequestLine(
                organization_id=ctx.organization_id,
                purchase_request_id=pr.id,
                product_id=uuid.UUID(sl["product_id"]) if sl.get("product_id") else None,
                sku=sl["sku"],
                quantity=Decimal(str(sl["shortage_qty"])),
                estimated_unit_cost=Decimal(str(sl.get("unit_cost", 0))),
                schema_version=CANONICAL_SCHEMA_VERSION,
            )
        )
    step2.status = "completed"
    step2.started_at = utcnow()
    step2.completed_at = utcnow()
    step2.output_payload = {
        "purchase_request_id": str(pr.id),
        "vendor_name": vendor.name if vendor is not None else None,
        "vendor_selection": "selected" if preferred_vendor_id else "recommended" if vendor else None,
        "request_number": pr_num,
        "shortage_qty": float(shortage_qty),
        "line_count": len(shortage_lines),
    }

    # Pause at Step 3: Approval Gate!
    step3.status = "awaiting_approval"
    step3.started_at = utcnow()
    step3.timeout_at = utcnow() + timedelta(hours=24)

    cfg["purchase_request_id"] = str(pr.id)
    cfg["purchase_request_number"] = pr_num
    execution.context_payload = cfg
    execution.checkpoint_step_index = 3
    execution.status = "awaiting_approval"

    so_id_str = (execution.context_payload or {}).get("sales_order_id")
    order = (
        db.execute(
            select(SalesOrder)
            .where(SalesOrder.id == uuid.UUID(str(so_id_str)), SalesOrder.organization_id == ctx.organization_id)
            .with_for_update()
        ).scalar_one_or_none()
        if so_id_str
        else None
    )
    if order is not None and order.status not in ("cancelled", "failed", "fulfilled"):
        order.status = "awaiting_procurement"

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        workflow_execution_id=execution.id,
        correlation_id=execution.correlation_id,
        operation="workflow.approval_gate.paused",
        result="pending",
        message=f"Purchase request {pr_num} created for {len(shortage_lines)} shortage line(s) ({shortage_qty} total units); awaiting approval.",
        details={"purchase_request_id": str(pr.id), "shortage_qty": float(shortage_qty), "line_count": len(shortage_lines)},
    )
    db.commit()

    from app.modules.telegram.service import notify_tenant_event

    notify_tenant_event(
        db,
        organization_id=ctx.organization_id,
        category="inventory_shortage",
        title="Inventory Shortage Detected",
        message=f"Purchase Request {pr_num} created for workflow {execution.id}.",
    )
    notify_tenant_event(
        db,
        organization_id=ctx.organization_id,
        category="procurement_approval",
        recipient_user_id=uuid.UUID(cfg["approver_user_id"]) if cfg.get("approver_user_id") else None,
        title="Procurement Approval Required",
        message=(
            f"PR {pr_num} awaits approval for {shortage_qty} units. "
            f"Supplier: {vendor.name if vendor else 'not selected'}. Workflow {execution.id}."
        ),
        inline_buttons=[
            [
                {"text": "Approve", "callback_data": f"wf_approve:{execution.id}"},
                {"text": "Reject", "callback_data": f"wf_reject:{execution.id}"},
            ]
        ],
    )

    db.commit()


def _run_submit_purchase_order_step(
    db: Session,
    ctx: TenantContext,
    execution: WorkflowExecution,
    *,
    reconcile_first: bool = False,
) -> None:
    # ------------------------------------------------------------------
    # Stage 1 — Claim PO submission in global lock order (PO -> PR -> SO -> WF)
    # ------------------------------------------------------------------
    cfg = dict(execution.context_payload or {})
    pr_id_str = cfg.get("purchase_request_id")
    so_id_str = cfg.get("sales_order_id")
    pr_uuid = uuid.UUID(str(pr_id_str)) if pr_id_str else None
    so_uuid = uuid.UUID(str(so_id_str)) if so_id_str else None

    existing_po: PurchaseOrderReference | None = None
    if pr_uuid is not None:
        existing_po = db.execute(
            select(PurchaseOrderReference)
            .where(
                PurchaseOrderReference.organization_id == ctx.organization_id,
                PurchaseOrderReference.purchase_request_id == pr_uuid,
            )
            .order_by(PurchaseOrderReference.created_at.asc())
            .with_for_update()
        ).scalar_one_or_none()

    pr = (
        db.execute(
            select(PurchaseRequest)
            .where(
                PurchaseRequest.id == pr_uuid,
                PurchaseRequest.organization_id == ctx.organization_id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if pr_uuid is not None
        else None
    )
    assert pr is not None

    pr_lines = list(
        db.execute(
            select(PurchaseRequestLine)
            .where(
                PurchaseRequestLine.organization_id == ctx.organization_id,
                PurchaseRequestLine.purchase_request_id == pr.id,
            )
            .order_by(PurchaseRequestLine.created_at.asc(), PurchaseRequestLine.id.asc())
            .with_for_update()
        )
        .scalars()
        .all()
    )

    order = (
        db.execute(
            select(SalesOrder)
            .where(
                SalesOrder.id == so_uuid,
                SalesOrder.organization_id == ctx.organization_id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if so_uuid is not None
        else None
    )

    execution = db.execute(
        select(WorkflowExecution)
        .where(
            WorkflowExecution.id == execution.id,
            WorkflowExecution.organization_id == ctx.organization_id,
        )
        .execution_options(populate_existing=True)
        .with_for_update()
    ).scalar_one()
    cfg = dict(execution.context_payload or {})
    step4 = _get_step(db, execution.id, 4)
    proc_conn_id = uuid.UUID(cfg["procurement_connection_id"])
    po_idem_key = cfg.get("po_creation_idempotency_key") or step4.idempotency_key

    # Reuse existing PurchaseOrderReference if already persisted (e.g. crash before WF status update)
    if existing_po is not None:
        existing_pols = list(
            db.execute(
                select(PurchaseOrderLine).where(
                    PurchaseOrderLine.organization_id == ctx.organization_id,
                    PurchaseOrderLine.purchase_order_id == existing_po.id,
                )
            )
            .scalars()
            .all()
        )
        if not existing_pols:
            for ln in pr_lines:
                db.add(
                    PurchaseOrderLine(
                        organization_id=ctx.organization_id,
                        purchase_order_id=existing_po.id,
                        product_id=ln.product_id,
                        sku=ln.sku,
                        quantity=ln.quantity,
                        unit_price=ln.estimated_unit_cost,
                        line_total=ln.quantity * ln.estimated_unit_cost,
                        schema_version=CANONICAL_SCHEMA_VERSION,
                    )
                )
        if pr.status not in ("partially_received", "fulfilled", "cancelled"):
            pr.status = "ordered"
        step4.status = "completed"
        step4.external_operation_ref = existing_po.external_po_id
        step4.error_category = None
        step4.error_message = None
        step4.completed_at = step4.completed_at or utcnow()
        step4.output_payload = {
            "purchase_order_reference_id": str(existing_po.id),
            "po_number": existing_po.po_number,
            "external_po_id": existing_po.external_po_id,
            "recovered_via_reconciliation": True,
        }
        cfg["purchase_order_id"] = str(existing_po.id)
        cfg["external_po_id"] = existing_po.external_po_id
        cfg["po_submission_state"] = "confirmed"
        cfg["po_creation_idempotency_key"] = po_idem_key
        execution.context_payload = cfg
        if execution.status not in ("partially_received", "completed", "compensated"):
            execution.status = "awaiting_receipt"
            execution.checkpoint_step_index = 5
            execution.completed_at = None
            execution.error_message = None
        if order is not None and order.status not in ("cancelled", "failed", "inventory_reserved", "partially_procured"):
            order.status = "awaiting_procurement"
        db.commit()
        return

    if cfg.get("po_submission_state") == "in_progress" and _is_fresh_pending(cfg.get("po_submission_started_at")):
        db.commit()
        raise RCHError(
            status_code=409,
            error_category="conflict",
            code="po_submission_in_progress",
            message="Purchase order submission is currently in progress for this workflow execution.",
        )

    conn = db.get(IntegrationConnection, proc_conn_id)
    manifest = db.get(ConnectorManifest, conn.connector_manifest_id) if conn is not None else None
    po_caps = (manifest.read_write_capabilities.get("purchase_orders") or {}) if manifest else {}

    if len(pr_lines) > 1 and po_caps.get("multi_line") is False:
        step4.status = "failed"
        step4.error_category = "unsupported_capability"
        step4.error_message = "Procurement connector manifest does not support multi-line purchase order submission."
        cfg["po_submission_state"] = "failed"
        execution.context_payload = cfg
        execution.status = "failed"
        execution.error_message = step4.error_message
        record_audit_event(
            db,
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            connection_id=proc_conn_id,
            workflow_execution_id=execution.id,
            correlation_id=execution.correlation_id,
            operation="workflow.step.submit_po",
            result="failure",
            error_category="unsupported_capability",
            message=step4.error_message,
        )
        db.commit()
        return

    # Check if external_po_id was already captured before a DB commit failure (Crash Point 4)
    known_ext_po_id = cfg.get("external_po_id")
    needs_lookup = bool(
        not known_ext_po_id
        and (
            reconcile_first
            or cfg.get("po_submission_state") in ("in_progress", "uncertain", "reconciliation_required")
        )
    )

    reconcile_res_name = cfg.get("purchase_order_reconcile_resource_name")
    defn = get_active_definition_or_400(db, ctx.organization_id, proc_conn_id) if conn is not None else None
    reconcile_resource = (
        next(
            (
                r
                for r in (defn.resources or [])
                if r.get("name") == reconcile_res_name and str(r.get("method", "")).upper() == "GET"
            ),
            None,
        )
        if defn is not None and reconcile_res_name
        else None
    )
    supports_po_read = bool(po_caps.get("read", False))
    if reconcile_resource is not None and "supports_client_ref_lookup" in reconcile_resource:
        supports_client_ref_lookup = bool(reconcile_resource["supports_client_ref_lookup"])
    elif "supports_client_ref_lookup" in po_caps:
        supports_client_ref_lookup = bool(po_caps["supports_client_ref_lookup"])
    else:
        supports_client_ref_lookup = bool(manifest.is_test_provider) if manifest else False

    if reconcile_resource is not None and "authoritative_404_absence" in reconcile_resource:
        authoritative_404_absence = bool(reconcile_resource["authoritative_404_absence"])
    elif "authoritative_404_absence" in po_caps:
        authoritative_404_absence = bool(po_caps["authoritative_404_absence"])
    else:
        authoritative_404_absence = bool(manifest.is_test_provider) if manifest else False

    po_lookup_supported = bool(reconcile_resource is not None and supports_po_read and supports_client_ref_lookup)

    if needs_lookup and not po_lookup_supported:
        cfg["po_submission_state"] = "needs_human_intervention"
        step4.status = "needs_human_intervention"
        step4.error_category = "reconciliation_required"
        step4.error_message = (
            "External PO creation outcome is uncertain and provider client-reference lookup is unavailable; "
            "human intervention required."
        )
        execution.context_payload = cfg
        execution.status = "needs_human_intervention"
        execution.error_message = step4.error_message
        record_audit_event(
            db,
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            connection_id=proc_conn_id,
            workflow_execution_id=execution.id,
            correlation_id=execution.correlation_id,
            operation="workflow.step.submit_po.reconcile",
            result="failure",
            error_category="reconciliation_required",
            message=step4.error_message,
        )
        db.commit()
        return

    # Persist durable in-progress claim and release all DB locks BEFORE external HTTP calls
    step4.status = "running"
    step4.attempt_count += 1
    step4.external_connection_id = proc_conn_id
    step4.started_at = step4.started_at or utcnow()
    cfg["po_submission_state"] = "confirmed" if known_ext_po_id else "in_progress"
    cfg["po_submission_started_at"] = utcnow().isoformat()
    cfg["po_creation_idempotency_key"] = po_idem_key
    execution.context_payload = cfg
    db.commit()

    # ------------------------------------------------------------------
    # Stage 1.5 & Stage 2 — External lookup & PO creation (outside DB locks)
    # ------------------------------------------------------------------
    ext_po_id: str | None = str(known_ext_po_id) if known_ext_po_id else None
    reconciled_existing = bool(known_ext_po_id)

    if ext_po_id is None and needs_lookup:
        allow_retry_create = False
        try:
            probe = execute_connection_request(
                db,
                ctx,
                proc_conn_id,
                ExecuteRequestInput(
                    resource_name=reconcile_res_name,
                    path_params={"ext_id": po_idem_key},
                ),
            )
            if isinstance(probe.data, dict) and probe.data.get("ext_id"):
                ext_po_id = str(probe.data["ext_id"])
                reconciled_existing = True
            else:
                # Malformed lookup response -> escalate to human intervention, do NOT blindly create
                locked_exec = db.execute(
                    select(WorkflowExecution)
                    .where(
                        WorkflowExecution.id == execution.id,
                        WorkflowExecution.organization_id == ctx.organization_id,
                    )
                    .with_for_update()
                ).scalar_one()
                locked_step4 = _get_step(db, execution.id, 4)
                err_cfg = dict(locked_exec.context_payload or {})
                err_cfg["po_submission_state"] = "needs_human_intervention"
                locked_exec.context_payload = err_cfg
                locked_step4.status = "needs_human_intervention"
                locked_step4.error_category = "malformed_response"
                locked_step4.error_message = "PO lookup returned no external PO identifier."
                locked_exec.status = "needs_human_intervention"
                locked_exec.error_message = locked_step4.error_message
                from app.modules.telegram.service import notify_tenant_event

                notify_tenant_event(
                    db,
                    organization_id=ctx.organization_id,
                    category="workflow_conflict",
                    title="Workflow Exception",
                    message=f"Workflow {locked_exec.id} entered '{locked_exec.status}': {locked_exec.error_message}",
                )
                db.commit()
                return
        except RCHError as exc:
            is_404 = exc.status_code == 404 or exc.details.get("upstream_status") == 404
            if is_404 and authoritative_404_absence:
                allow_retry_create = True
            else:
                locked_exec = db.execute(
                    select(WorkflowExecution)
                    .where(
                        WorkflowExecution.id == execution.id,
                        WorkflowExecution.organization_id == ctx.organization_id,
                    )
                    .with_for_update()
                ).scalar_one()
                locked_step4 = _get_step(db, execution.id, 4)
                err_cfg = dict(locked_exec.context_payload or {})
                err_cfg["po_submission_state"] = "uncertain"
                locked_exec.context_payload = err_cfg
                locked_step4.status = "uncertain_outcome"
                locked_step4.error_category = "reconciliation_required" if is_404 else exc.error_category
                locked_step4.error_message = (
                    "Provider returned 404 during PO lookup, but authoritative absence is not guaranteed; "
                    "retry blocked to prevent duplicate PO."
                    if is_404
                    else f"External PO lookup failed ({exc.code}); retry blocked."
                )
                locked_exec.status = "uncertain_outcome"
                locked_exec.error_message = locked_step4.error_message
                from app.modules.telegram.service import notify_tenant_event

                notify_tenant_event(
                    db,
                    organization_id=ctx.organization_id,
                    category="workflow_conflict",
                    title="Workflow Exception",
                    message=f"Workflow {locked_exec.id} entered '{locked_exec.status}': {locked_exec.error_message}",
                )
                record_audit_event(
                    db,
                    organization_id=ctx.organization_id,
                    actor_user_id=ctx.user_id,
                    connection_id=proc_conn_id,
                    workflow_execution_id=locked_exec.id,
                    correlation_id=locked_exec.correlation_id,
                    operation="workflow.step.submit_po.reconcile",
                    result="failure",
                    error_category=locked_step4.error_category,
                    message=locked_exec.error_message,
                )
                db.commit()
                return
        if not reconciled_existing and not allow_retry_create:
            return

    if ext_po_id is None:
        try:
            vendor_ext_id = None
            if pr.vendor_id:
                vendor_ext_id = db.scalar(
                    select(ExternalRecordLink.external_record_id)
                    .join(Vendor, Vendor.id == ExternalRecordLink.canonical_entity_id)
                    .where(
                        Vendor.id == pr.vendor_id,
                        Vendor.organization_id == ctx.organization_id,
                        Vendor.status == "active",
                        ExternalRecordLink.organization_id == ctx.organization_id,
                        ExternalRecordLink.connection_id == proc_conn_id,
                        ExternalRecordLink.canonical_entity_type == "vendor",
                    )
                    .order_by(ExternalRecordLink.last_synced_at.desc(), ExternalRecordLink.id)
                    .limit(1)
                )
            if not vendor_ext_id:
                if manifest is not None and manifest.is_test_provider:
                    vendor_ext_id = "VENDOR-DEFAULT"
                else:
                    raise RCHError(
                        status_code=409,
                        error_category="configuration_error",
                        code="procurement_vendor_not_linked",
                        message="Link an active supplier to this procurement provider before submitting a purchase order.",
                    )
            res = execute_connection_request(
                db,
                ctx,
                proc_conn_id,
                ExecuteRequestInput(
                    resource_name=cfg["purchase_order_resource_name"],
                    json_body={
                        "vendor_ext_id": vendor_ext_id,
                        "reference_number": pr.request_number,
                        "sku": pr_lines[0].sku if pr_lines else cfg.get("shortage_sku"),
                        "quantity": float(pr_lines[0].quantity) if pr_lines else cfg.get("shortage_qty", 0),
                        "lines": [
                            {
                                "sku": ln.sku,
                                "quantity": float(ln.quantity),
                                "unit_price": float(ln.estimated_unit_cost),
                            }
                            for ln in pr_lines
                        ],
                    },
                    idempotency_key=po_idem_key,
                ),
            )
            if isinstance(res.data, dict) and res.data.get("ext_id"):
                ext_po_id = str(res.data["ext_id"])
            else:
                raise RCHError(
                    status_code=502,
                    error_category="malformed_response",
                    code="missing_external_po_id",
                    message="Procurement provider did not return an external PO identifier.",
                )
        except RCHError as exc:
            is_uncertain = exc.error_category in UNCERTAIN_WRITE_CATEGORIES and (
                exc.details.get("upstream_status") in (504, 503, None)
            )
            locked_exec = db.execute(
                select(WorkflowExecution)
                .where(
                    WorkflowExecution.id == execution.id,
                    WorkflowExecution.organization_id == ctx.organization_id,
                )
                .with_for_update()
            ).scalar_one()
            locked_step4 = _get_step(db, execution.id, 4)
            err_cfg = dict(locked_exec.context_payload or {})
            locked_step4.error_category = exc.error_category
            locked_step4.error_message = exc.message
            if is_uncertain:
                err_cfg["po_submission_state"] = "uncertain"
                locked_step4.status = "uncertain_outcome"
                locked_exec.status = "uncertain_outcome"
                locked_exec.error_message = "External PO write outcome is uncertain; reconcile before retrying."
            else:
                err_cfg["po_submission_state"] = "failed"
                locked_step4.status = "failed"
                locked_exec.status = "failed"
                locked_exec.error_message = f"External PO submission failed: {exc.message}"
            locked_exec.context_payload = err_cfg
            from app.modules.telegram.service import notify_tenant_event

            notify_tenant_event(
                db,
                organization_id=ctx.organization_id,
                category="workflow_conflict",
                title="Workflow Exception",
                message=f"Workflow {locked_exec.id} entered '{locked_exec.status}': {locked_exec.error_message}",
            )
            record_audit_event(
                db,
                organization_id=ctx.organization_id,
                actor_user_id=ctx.user_id,
                connection_id=proc_conn_id,
                workflow_execution_id=locked_exec.id,
                correlation_id=locked_exec.correlation_id,
                operation="workflow.step.submit_po",
                result="failure",
                error_category=exc.error_category,
                message=locked_exec.error_message,
            )
            db.commit()
            return

    # ------------------------------------------------------------------
    # Stage 3 — Persist PurchaseOrderReference + Lines in global lock order
    # ------------------------------------------------------------------
    po_ref = (
        db.execute(
            select(PurchaseOrderReference)
            .where(
                PurchaseOrderReference.organization_id == ctx.organization_id,
                PurchaseOrderReference.purchase_request_id == pr.id,
            )
            .with_for_update()
        ).scalar_one_or_none()
    )
    pr = db.execute(
        select(PurchaseRequest)
        .where(
            PurchaseRequest.id == pr.id,
            PurchaseRequest.organization_id == ctx.organization_id,
        )
        .with_for_update()
    ).scalar_one()
    pr_lines = list(
        db.execute(
            select(PurchaseRequestLine)
            .where(
                PurchaseRequestLine.organization_id == ctx.organization_id,
                PurchaseRequestLine.purchase_request_id == pr.id,
            )
            .order_by(PurchaseRequestLine.id.asc())
            .with_for_update()
        )
        .scalars()
        .all()
    )
    order = (
        db.execute(
            select(SalesOrder)
            .where(
                SalesOrder.id == so_uuid,
                SalesOrder.organization_id == ctx.organization_id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if so_uuid is not None
        else None
    )
    execution = db.execute(
        select(WorkflowExecution)
        .where(
            WorkflowExecution.id == execution.id,
            WorkflowExecution.organization_id == ctx.organization_id,
        )
        .execution_options(populate_existing=True)
        .with_for_update()
    ).scalar_one()
    step4 = _get_step(db, execution.id, 4)

    if po_ref is None:
        po_ref = PurchaseOrderReference(
            organization_id=ctx.organization_id,
            purchase_request_id=pr.id,
            vendor_id=pr.vendor_id,
            po_number=f"PO-{execution.id.hex[:8].upper()}",
            external_po_id=ext_po_id,
            status="submitted",
            total_amount=pr.total_estimated_amount,
            currency=pr.currency,
            schema_version=CANONICAL_SCHEMA_VERSION,
        )
        db.add(po_ref)
        db.flush()
        for ln in pr_lines:
            db.add(
                PurchaseOrderLine(
                    organization_id=ctx.organization_id,
                    purchase_order_id=po_ref.id,
                    product_id=ln.product_id,
                    sku=ln.sku,
                    quantity=ln.quantity,
                    unit_price=ln.estimated_unit_cost,
                    line_total=ln.quantity * ln.estimated_unit_cost,
                    schema_version=CANONICAL_SCHEMA_VERSION,
                )
            )
    pr.status = "ordered"
    db.flush()

    step4.status = "completed"
    step4.external_operation_ref = ext_po_id
    step4.error_category = None
    step4.error_message = None
    step4.completed_at = utcnow()
    step4.output_payload = {
        "purchase_order_reference_id": str(po_ref.id),
        "po_number": po_ref.po_number,
        "external_po_id": ext_po_id,
        "recovered_via_reconciliation": reconciled_existing,
    }
    po_cfg = dict(execution.context_payload or {})
    po_cfg["purchase_order_id"] = str(po_ref.id)
    po_cfg["external_po_id"] = ext_po_id
    po_cfg["po_submission_state"] = "confirmed"
    po_cfg["po_creation_idempotency_key"] = po_idem_key
    execution.context_payload = po_cfg
    execution.status = "awaiting_receipt"
    execution.checkpoint_step_index = 5
    execution.completed_at = None
    execution.error_message = None

    if order is not None and order.status not in ("cancelled", "failed", "inventory_reserved", "partially_procured"):
        order.status = "awaiting_procurement"

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=proc_conn_id,
        workflow_execution_id=execution.id,
        correlation_id=execution.correlation_id,
        operation="workflow.step.submit_po",
        result="success",
        message=f"Submitted external PO '{ext_po_id}' for {pr.request_number}.",
        details=step4.output_payload,
    )
    db.commit()


_PERMITTED_ORDER_STATUSES = frozenset({"confirmed", "open", "pending", "approved"})
_ACTIVE_WORKFLOW_STATUSES = ("running", "awaiting_approval", "uncertain_outcome")


def _validate_sales_order_for_workflow(
    db: Session,
    *,
    ctx: TenantContext,
    order: SalesOrder,
    location_id: uuid.UUID | None,
) -> list[SalesOrderLine]:
    """Step 0 validation: verify order status, lines, products, quantities, prices, and locations."""
    if str(order.status or "").lower() not in _PERMITTED_ORDER_STATUSES:
        raise RCHError(
            status_code=422,
            error_category="validation_error",
            code="invalid_sales_order_status",
            message=f"SalesOrder '{order.order_number}' has status '{order.status}' which does not permit workflow execution.",
        )

    lines = (
        db.execute(
            select(SalesOrderLine)
            .where(
                SalesOrderLine.organization_id == ctx.organization_id,
                SalesOrderLine.sales_order_id == order.id,
            )
            .order_by(SalesOrderLine.line_number.asc().nulls_last(), SalesOrderLine.created_at.asc())
        )
        .scalars()
        .all()
    )
    if not lines:
        raise RCHError(
            status_code=422,
            error_category="validation_error",
            code="empty_sales_order",
            message=f"SalesOrder '{order.order_number}' has no order lines to process.",
        )

    seen_line_nums: set[int] = set()
    for line in lines:
        if line.line_number is not None:
            if line.line_number in seen_line_nums:
                raise RCHError(
                    status_code=422,
                    error_category="validation_error",
                    code="duplicate_line_number",
                    message=f"Duplicate line_number '{line.line_number}' on SalesOrder '{order.order_number}'.",
                )
            seen_line_nums.add(line.line_number)

        if line.quantity is None or line.quantity <= 0:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="invalid_line_quantity",
                message=f"Order line '{line.sku}' must have a positive quantity (got {line.quantity}).",
            )
        if line.unit_price is None or line.unit_price < 0:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="invalid_line_unit_price",
                message=f"Order line '{line.sku}' must have a non-negative unit_price (got {line.unit_price}).",
            )

        if line.product_id is not None:
            product = db.execute(
                select(Product).where(
                    Product.id == line.product_id,
                    Product.organization_id == ctx.organization_id,
                )
            ).scalar_one_or_none()
        elif line.sku:
            product = db.execute(
                select(Product).where(
                    Product.organization_id == ctx.organization_id,
                    Product.sku == line.sku,
                )
            ).scalar_one_or_none()
        else:
            product = None

        if product is None:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="product_not_found",
                message=f"Product '{line.sku}' on order line was not found for this organization.",
            )

        if location_id is not None:
            bal_exists = db.execute(
                select(InventoryBalance.id).where(
                    InventoryBalance.organization_id == ctx.organization_id,
                    InventoryBalance.product_id == product.id,
                    InventoryBalance.location_id == location_id,
                )
            ).scalar_one_or_none()
            if bal_exists is None:
                raise RCHError(
                    status_code=422,
                    error_category="validation_error",
                    code="inventory_balance_not_found",
                    message=f"No inventory balance found for product '{product.sku}' at location '{location_id}'.",
                )
        else:
            loc_ids = (
                db.execute(
                    select(InventoryBalance.location_id).where(
                        InventoryBalance.organization_id == ctx.organization_id,
                        InventoryBalance.product_id == product.id,
                    )
                )
                .scalars()
                .all()
            )
            if len(loc_ids) > 1:
                raise RCHError(
                    status_code=422,
                    error_category="validation_error",
                    code="ambiguous_inventory_location",
                    message=(
                        f"Multiple inventory locations found for product '{product.sku}'. "
                        "Specify 'location_id' to select a warehouse."
                    ),
                )
            if not loc_ids:
                raise RCHError(
                    status_code=422,
                    error_category="validation_error",
                    code="inventory_balance_not_found",
                    message=f"No inventory balance found for product '{product.sku}'.",
                )

    return list(lines)


def start_order_to_procurement(
    db: Session, ctx: TenantContext, payload: StartOrderToProcurementRequest
) -> WorkflowExecutionResponse:
    order = db.execute(
        select(SalesOrder)
        .where(
            SalesOrder.id == payload.sales_order_id,
            SalesOrder.organization_id == ctx.organization_id,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if order is None:
        raise NotFoundError("SalesOrder", payload.sales_order_id)

    for conn_id in (payload.inventory_connection_id, payload.procurement_connection_id):
        conn = db.execute(
            select(IntegrationConnection).where(
                IntegrationConnection.id == conn_id,
                IntegrationConnection.organization_id == ctx.organization_id,
            )
        ).scalar_one_or_none()
        if conn is None:
            raise NotFoundError("IntegrationConnection", conn_id)

    if payload.approver_user_id is not None:
        approver = db.scalar(
            select(User.id).join(Membership, Membership.user_id == User.id).where(
                User.id == payload.approver_user_id,
                User.is_active.is_(True),
                Membership.organization_id == ctx.organization_id,
                Membership.is_active.is_(True),
                Membership.role.in_(APPROVER_ROLES),
            )
        )
        if approver is None:
            raise NotFoundError("Eligible approver", payload.approver_user_id)

    if payload.vendor_id is not None:
        vendor = db.scalar(select(Vendor).where(
            Vendor.id == payload.vendor_id,
            Vendor.organization_id == ctx.organization_id,
            Vendor.status == "active",
        ))
        if vendor is None:
            raise NotFoundError("Active vendor", payload.vendor_id)

    if payload.location_id is not None:
        loc = db.execute(
            select(InventoryLocation).where(
                InventoryLocation.id == payload.location_id,
                InventoryLocation.organization_id == ctx.organization_id,
            )
        ).scalar_one_or_none()
        if loc is None:
            raise NotFoundError("InventoryLocation", payload.location_id)

    idem_key = payload.idempotency_key or f"o2p:{order.id}"
    existing = db.execute(
        select(WorkflowExecution).where(
            WorkflowExecution.organization_id == ctx.organization_id,
            WorkflowExecution.idempotency_key == idem_key,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return _serialize_execution(db, existing)

    active_other = db.execute(
        select(WorkflowExecution).where(
            WorkflowExecution.organization_id == ctx.organization_id,
            WorkflowExecution.workflow_key == ORDER_TO_PROCUREMENT_KEY,
            WorkflowExecution.status.in_(_ACTIVE_WORKFLOW_STATUSES),
            WorkflowExecution.context_payload["sales_order_id"].astext == str(order.id),
        )
    ).scalar_one_or_none()
    if active_other is not None:
        raise RCHError(
            status_code=409,
            error_category="conflict",
            code="order_workflow_already_active",
            message=(
                f"SalesOrder '{order.order_number}' already has an active workflow execution "
                f"('{active_other.id}', status='{active_other.status}')."
            ),
            details={"active_execution_id": str(active_other.id), "status": active_other.status},
        )

    validated_lines = _validate_sales_order_for_workflow(
        db, ctx=ctx, order=order, location_id=payload.location_id
    )

    defn = _ensure_order_to_procurement_definition(db, ctx.organization_id)
    corr = get_correlation_id()
    execution = WorkflowExecution(
        organization_id=ctx.organization_id,
        workflow_definition_id=defn.id,
        workflow_key=ORDER_TO_PROCUREMENT_KEY,
        status="running",
        idempotency_key=idem_key,
        checkpoint_step_index=0,
        correlation_id=corr,
        context_payload={
            "sales_order_id": str(order.id),
            "order_number": order.order_number,
            "inventory_connection_id": str(payload.inventory_connection_id),
            "procurement_connection_id": str(payload.procurement_connection_id),
            "location_id": str(payload.location_id) if payload.location_id else None,
            "vendor_id": str(payload.vendor_id) if payload.vendor_id else None,
            "approver_user_id": str(payload.approver_user_id) if payload.approver_user_id else None,
            "reservation_resource_name": payload.reservation_resource_name,
            "reservation_reconcile_resource_name": payload.reservation_reconcile_resource_name,
            "reservation_delete_resource_name": payload.reservation_delete_resource_name,
            "purchase_order_resource_name": payload.purchase_order_resource_name,
            "purchase_order_reconcile_resource_name": payload.purchase_order_reconcile_resource_name,
        },
    )
    try:
        db.add(execution)
        db.flush()
    except IntegrityError:
        db.rollback()
        existing = db.execute(
            select(WorkflowExecution).where(
                WorkflowExecution.organization_id == ctx.organization_id,
                WorkflowExecution.idempotency_key == idem_key,
            )
        ).scalar_one_or_none()
        if existing is not None:
            return _serialize_execution(db, existing)
        raise

    for spec in ORDER_TO_PROCUREMENT_STEPS:
        db.add(
            WorkflowStepExecution(
                organization_id=ctx.organization_id,
                workflow_execution_id=execution.id,
                step_index=spec["step_index"],
                step_name=spec["step_name"],
                step_type=spec["step_type"],
                status="pending",
                idempotency_key=f"wf-{execution.id.hex[:12]}-{spec['step_name']}",
            )
        )
    db.flush()

    # Step 0: Validate sales order
    step0 = _get_step(db, execution.id, 0)
    step0.status = "completed"
    step0.attempt_count = 1
    step0.started_at = utcnow()
    step0.completed_at = utcnow()
    step0.output_payload = {
        "sales_order_id": str(order.id),
        "order_number": order.order_number,
        "line_count": len(validated_lines),
        "validated": True,
    }
    execution.checkpoint_step_index = 1
    db.commit()

    # Step 1: Reserve available stock via external IMS
    step1 = _get_step(db, execution.id, 1)
    if _run_reserve_stock_step(db, ctx, execution, step1, reconcile_first=False):
        _run_shortage_and_approval_gate(db, ctx, execution)

    db.refresh(execution)
    return _serialize_execution(db, execution)



def approve_or_reject_workflow(
    db: Session,
    ctx: TenantContext,
    execution_id: uuid.UUID,
    payload: ApproveWorkflowRequest,
) -> WorkflowExecutionResponse:
    # Non-locking read to discover PR / SalesOrder IDs, then lock in global order (PR -> SO -> WF)
    exec_lookup = db.execute(
        select(WorkflowExecution).where(
            WorkflowExecution.id == execution_id,
            WorkflowExecution.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if exec_lookup is None:
        raise NotFoundError("WorkflowExecution", execution_id)

    lookup_cfg = dict(exec_lookup.context_payload or {})
    assigned = lookup_cfg.get("approver_user_id")
    if assigned and assigned != str(ctx.user_id):
        raise ForbiddenError("Only the assigned approver can approve or reject this procurement proposal.")
    pr_id_str = lookup_cfg.get("purchase_request_id")
    so_id_str = lookup_cfg.get("sales_order_id")

    pr = (
        db.execute(
            select(PurchaseRequest)
            .where(
                PurchaseRequest.id == uuid.UUID(str(pr_id_str)),
                PurchaseRequest.organization_id == ctx.organization_id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if pr_id_str
        else None
    )
    order = (
        db.execute(
            select(SalesOrder)
            .where(
                SalesOrder.id == uuid.UUID(str(so_id_str)),
                SalesOrder.organization_id == ctx.organization_id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if so_id_str
        else None
    )
    execution = db.execute(
        select(WorkflowExecution)
        .where(
            WorkflowExecution.id == execution_id,
            WorkflowExecution.organization_id == ctx.organization_id,
        )
        .execution_options(populate_existing=True)
        .with_for_update()
    ).scalar_one()

    cfg = dict(execution.context_payload or {})
    step3 = _get_step(db, execution.id, 3)

    # Idempotent repeated identical decision & conflicting decision guards (under lock!)
    if payload.decision == "reject" and execution.status == "rejected":
        db.commit()
        return _serialize_execution(db, execution)
    if payload.decision == "approve" and execution.status in ("awaiting_receipt", "partially_received", "completed"):
        db.commit()
        return _serialize_execution(db, execution)
    if payload.decision == "approve" and execution.status == "rejected":
        raise RCHError(
            status_code=409,
            error_category="conflict",
            code="approval_conflict",
            message="Workflow was already rejected; cannot approve.",
        )
    if payload.decision == "reject" and (
        step3.status == "completed"
        or execution.status in ("running", "awaiting_receipt", "partially_received", "completed", "uncertain_outcome", "needs_human_intervention")
    ):
        raise RCHError(
            status_code=409,
            error_category="conflict",
            code="approval_conflict",
            message=f"Workflow already progressed past approval ('{execution.status}'); cannot reject.",
        )
    if execution.status == "running" and cfg.get("po_submission_state") in ("pending", "in_progress"):
        if _is_fresh_pending(cfg.get("po_submission_started_at")):
            db.commit()
            raise RCHError(
                status_code=409,
                error_category="conflict",
                code="po_submission_in_progress",
                message="Approval and PO submission are already in progress for this workflow.",
            )
        # Stale in-progress submission -> recover via _run_submit_purchase_order_step
        db.commit()
        _run_submit_purchase_order_step(db, ctx, execution, reconcile_first=True)
        db.refresh(execution)
        return _serialize_execution(db, execution)

    if execution.status != "awaiting_approval":
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="workflow_not_awaiting_approval",
            message=f"Workflow is in state '{execution.status}', not 'awaiting_approval'.",
        )

    if payload.decision == "reject":
        step3.status = "failed"
        step3.approved_by_user_id = ctx.user_id
        step3.approved_at = utcnow()
        step3.error_message = payload.notes or "Procurement rejected by approver."
        if pr is not None:
            pr.status = "rejected"
        execution.status = "rejected"
        execution.completed_at = utcnow()
        if Decimal(str(cfg.get("reserved_qty", 0))) <= 0 and order is not None:
            order.status = "failed"
        record_audit_event(
            db,
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            workflow_execution_id=execution.id,
            correlation_id=execution.correlation_id,
            operation="workflow.approval_gate.rejected",
            result="success",
            message="Approver rejected procurement purchase request.",
        )
        db.commit()
        return _serialize_execution(db, execution)

    # Approved! Persist decision and durable PO submission intent before external HTTP call
    step4 = _get_step(db, execution.id, 4)
    step3.status = "completed"
    step3.approved_by_user_id = ctx.user_id
    step3.approved_at = utcnow()
    step3.completed_at = utcnow()
    step3.output_payload = {"decision": "approve", "notes": payload.notes}
    if pr is not None:
        pr.status = "approved"
        pr.approved_by_user_id = ctx.user_id
        pr.approved_at = utcnow()
    cfg["po_submission_state"] = "pending"
    cfg["po_submission_started_at"] = utcnow().isoformat()
    cfg["po_creation_idempotency_key"] = step4.idempotency_key
    execution.context_payload = cfg
    execution.checkpoint_step_index = 4
    execution.status = "running"

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        workflow_execution_id=execution.id,
        correlation_id=execution.correlation_id,
        operation="workflow.approval_gate.approved",
        result="success",
        message="Approver approved procurement purchase request; proceeding to external PO submission.",
    )
    db.commit()

    _run_submit_purchase_order_step(db, ctx, execution, reconcile_first=False)
    db.refresh(execution)
    return _serialize_execution(db, execution)



def reconcile_uncertain_workflow(
    db: Session, ctx: TenantContext, execution_id: uuid.UUID
) -> WorkflowExecutionResponse:
    """Reconcile an uncertain external write BEFORE retrying to prevent duplicate side effects."""
    # Non-locking read to discover PR / SalesOrder IDs, then lock in global order (PR -> SO -> WF)
    exec_lookup = db.execute(
        select(WorkflowExecution).where(
            WorkflowExecution.id == execution_id,
            WorkflowExecution.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if exec_lookup is None:
        raise NotFoundError("WorkflowExecution", execution_id)
    l_cfg = dict(exec_lookup.context_payload or {})
    if l_cfg.get("purchase_request_id"):
        db.execute(
            select(PurchaseRequest)
            .where(
                PurchaseRequest.id == uuid.UUID(str(l_cfg["purchase_request_id"])),
                PurchaseRequest.organization_id == ctx.organization_id,
            )
            .execution_options(populate_existing=True)
            .with_for_update()
        ).scalar_one_or_none()
    if l_cfg.get("sales_order_id"):
        db.execute(
            select(SalesOrder)
            .where(
                SalesOrder.id == uuid.UUID(str(l_cfg["sales_order_id"])),
                SalesOrder.organization_id == ctx.organization_id,
            )
            .execution_options(populate_existing=True)
            .with_for_update()
        ).scalar_one_or_none()
    execution = db.execute(
        select(WorkflowExecution)
        .where(
            WorkflowExecution.id == execution_id,
            WorkflowExecution.organization_id == ctx.organization_id,
        )
        .execution_options(populate_existing=True)
        .with_for_update()
    ).scalar_one()

    cfg = execution.context_payload or {}
    comp_state = cfg.get("compensation_state")
    res_comps = cfg.get("reservation_compensations") or {}
    has_incomplete_comp = comp_state in (
        "pending",
        "uncertain",
        "external_released",
        "needs_human_intervention",
    ) or any(
        isinstance(v, dict)
        and v.get("compensation_state")
        in ("pending", "uncertain", "external_released", "needs_human_intervention")
        for v in res_comps.values()
    )
    if execution.status == "compensated" and comp_state == "completed":
        return _serialize_execution(db, execution)

    if has_incomplete_comp and (
        execution.status
        in (
            "uncertain_outcome",
            "needs_human_intervention",
            "running",
            "awaiting_approval",
            "compensation_in_progress",
        )
    ):
        return compensate_workflow(db, ctx, execution_id)

    if execution.status in ("awaiting_receipt", "partially_received", "completed") and not has_incomplete_comp:
        return _serialize_execution(db, execution)

    if execution.status == "running" and cfg.get("po_submission_state") in ("pending", "in_progress"):
        if _is_fresh_pending(cfg.get("po_submission_started_at")):
            raise RCHError(
                status_code=409,
                error_category="conflict",
                code="po_submission_in_progress",
                message="Purchase order submission is currently in progress for this workflow execution.",
            )
        _run_submit_purchase_order_step(db, ctx, execution, reconcile_first=True)
        db.refresh(execution)
        return _serialize_execution(db, execution)

    if execution.status != "uncertain_outcome":
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="workflow_not_uncertain",
            message=f"Workflow status is '{execution.status}', not 'uncertain_outcome'.",
        )

    step1 = _get_step(db, execution.id, 1)
    if step1.status == "uncertain_outcome":
        if _run_reserve_stock_step(db, ctx, execution, step1, reconcile_first=True):
            _run_shortage_and_approval_gate(db, ctx, execution)
        db.refresh(execution)
        return _serialize_execution(db, execution)


    step4 = _get_step(db, execution.id, 4)
    if step4.status == "uncertain_outcome":
        _run_submit_purchase_order_step(db, ctx, execution, reconcile_first=True)
        db.refresh(execution)
        return _serialize_execution(db, execution)


    execution.status = "needs_human_intervention"
    db.commit()
    return _serialize_execution(db, execution)



def _sync_line_plans_from_comps(
    line_plans: list[dict[str, Any]], res_comps: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    updated: list[dict[str, Any]] = []
    for raw in line_plans:
        item = dict(raw)
        rid = item.get("reservation_id")
        if rid and rid in res_comps:
            comp = res_comps[rid]
            cstate = comp.get("compensation_state")
            if comp.get("external_reservation_ref"):
                item["external_reservation_ref"] = comp["external_reservation_ref"]
            if cstate == "completed":
                item["status"] = "released"
            elif cstate == "not_required" and comp.get("creation_outcome") == "failed":
                item["status"] = "failed"
            elif cstate == "uncertain":
                item["status"] = "uncertain"
            item["compensation_state"] = cstate
        updated.append(item)
    return updated


def _derive_workflow_comp_summary(res_comps: dict[str, dict[str, Any]]) -> tuple[str, str]:
    """Return (workflow_status, top_level_compensation_state) from per-reservation states.

    Precedence:
    1. Any needs_human_intervention (or failed) -> needs_human_intervention
    2. Otherwise, any uncertain -> uncertain_outcome
    3. Otherwise, any pending or external_released -> compensation_in_progress
    4. All reservations completed or not_required -> compensated
    """
    states = [str(v.get("compensation_state") or "") for v in res_comps.values()]
    if not states:
        return "compensated", "completed"
    if any(s in ("needs_human_intervention", "failed") for s in states):
        return "needs_human_intervention", "needs_human_intervention"
    if any(s == "uncertain" for s in states):
        return "uncertain_outcome", "uncertain"
    if any(s == "pending" for s in states):
        return "compensation_in_progress", "pending"
    if any(s in ("external_released", "needs_local_release") for s in states):
        return "compensation_in_progress", "external_released"
    if all(s in ("completed", "not_required") for s in states):
        return "compensated", "completed"
    return "compensation_in_progress", "pending"


def _is_fresh_pending(started_raw: str | None) -> bool:
    if not started_raw:
        return False
    try:
        started_dt = datetime.fromisoformat(started_raw)
        return (utcnow() - started_dt).total_seconds() < 30.0
    except ValueError:
        return False


def compensate_workflow(
    db: Session, ctx: TenantContext, execution_id: uuid.UUID
) -> WorkflowExecutionResponse:
    """Execute 3-stage idempotent per-reservation compensating release & crash recovery.

    Stage 1 (short TX): Lock WorkflowExecution & Reservations, resolve/claim eligible
                        reservations, and persist compensation intent before releasing DB locks.
    Stage 1.5 & 2 (no locks): Independently per reservation, resolve uncertain creation via
                        provider lookup, run recovery lookup when recovering stale/uncertain
                        release, or execute external DELETE outside DB row locks.
    Stage 3 (short TX): Lock WorkflowExecution, Reservations, and InventoryBalances in
                        deterministic sorted order; restore reserved_qty & available_qty
                        exactly once per reservation, insert one release StockMovement per
                        released reservation, and derive workflow-level status.
    """
    # ------------------------------------------------------------------
    # Stage 1 — Claim compensation (serialize concurrent in-flight callers)
    # ------------------------------------------------------------------
    target_reservations: list[Reservation] = []
    res_comps: dict[str, dict[str, Any]] = {}
    claim_plan: list[dict[str, Any]] = []
    is_multiline_mode = False
    inv_conn_id: uuid.UUID | None = None
    reconcile_res_name: str | None = None
    delete_res_name: str | None = None
    lookup_supported_for_conn = False

    for _ in range(40):
        execution = db.execute(
            select(WorkflowExecution)
            .where(
                WorkflowExecution.id == execution_id,
                WorkflowExecution.organization_id == ctx.organization_id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if execution is None:
            raise NotFoundError("WorkflowExecution", execution_id)

        cfg = dict(execution.context_payload or {})
        if execution.status == "compensated" and cfg.get("compensation_state") == "completed":
            db.commit()
            return _serialize_execution(db, execution)


        line_plans: list[dict[str, Any]] = list(cfg.get("line_reservations") or [])
        plan_by_res_id: dict[str, dict[str, Any]] = {
            str(p["reservation_id"]): p for p in line_plans if p.get("reservation_id")
        }
        candidate_res_ids: set[uuid.UUID] = set()
        for rid in plan_by_res_id:
            candidate_res_ids.add(uuid.UUID(rid))
        if cfg.get("reservation_id"):
            candidate_res_ids.add(uuid.UUID(str(cfg["reservation_id"])))

        res_stmt = (
            select(Reservation)
            .where(
                Reservation.organization_id == ctx.organization_id,
                Reservation.sales_order_id == uuid.UUID(cfg["sales_order_id"]),
                (
                    (Reservation.workflow_execution_id == execution.id)
                    | (Reservation.id.in_(candidate_res_ids) if candidate_res_ids else False)
                ),
            )
            .order_by(Reservation.id.asc())
            .with_for_update()
        )
        target_reservations = list(db.execute(res_stmt).scalars().all())

        if not target_reservations:
            res_id_str = cfg.get("reservation_id")
            ext_res_ref = cfg.get("external_reservation_ref")
            if not res_id_str and not ext_res_ref:
                raise RCHError(
                    status_code=400,
                    error_category="validation_error",
                    code="nothing_to_compensate",
                    message="No confirmed external reservation exists to compensate.",
                )
            raise RCHError(
                status_code=404,
                error_category="not_found",
                code="reservation_not_found",
                message=(
                    f"Reservation '{res_id_str}' was not found for this workflow execution."
                    if res_id_str
                    else "Reservation record reference is missing from workflow context."
                ),
            )

        is_multiline_mode = len(target_reservations) > 1 or len(line_plans) > 1
        step1 = _get_step(db, execution.id, 1)
        inv_conn_id = uuid.UUID(cfg["inventory_connection_id"])
        conn = db.get(IntegrationConnection, inv_conn_id)
        assert conn is not None
        manifest = db.get(ConnectorManifest, conn.connector_manifest_id)
        assert manifest is not None

        existing_comps = dict(cfg.get("reservation_compensations") or {})
        res_comps = {}
        any_fresh_pending = False

        for res in target_reservations:
            rid_str = str(res.id)
            lp = plan_by_res_id.get(rid_str) or {}
            prev = dict(existing_comps.get(rid_str) or {})

            # Sync single-line legacy context mutations (e.g. crash/timeout recovery tests)
            if not is_multiline_mode:
                if cfg.get("compensation_state") in (
                    "pending",
                    "uncertain",
                    "external_released",
                    "needs_human_intervention",
                    "completed",
                ):
                    prev["compensation_state"] = cfg["compensation_state"]
                if cfg.get("compensation_started_at"):
                    prev["compensation_started_at"] = cfg["compensation_started_at"]
                if cfg.get("external_released_at"):
                    prev["external_released_at"] = cfg["external_released_at"]
                if cfg.get("compensation_idempotency_key"):
                    prev["compensation_idempotency_key"] = cfg["compensation_idempotency_key"]

            ext_ref = (
                res.external_reservation_ref
                or prev.get("external_reservation_ref")
                or lp.get("external_reservation_ref")
                or (cfg.get("external_reservation_ref") if not is_multiline_mode else None)
            )
            creation_idem = (
                prev.get("creation_idempotency_key")
                or lp.get("idempotency_key")
                or (step1.idempotency_key if len(target_reservations) == 1 else f"{step1.idempotency_key}:{rid_str}")
            )
            comp_idem = (
                prev.get("compensation_idempotency_key")
                or (
                    cfg.get("compensation_idempotency_key")
                    if not is_multiline_mode and cfg.get("compensation_idempotency_key")
                    else None
                )
                or f"{execution.idempotency_key}:compensate:{rid_str}"
            )
            comp_state = prev.get("compensation_state")
            if not comp_state:
                if res.status == "released":
                    comp_state = "completed"
                elif res.status == "failed":
                    comp_state = "not_required"
                else:
                    comp_state = "not_started"

            if comp_state == "pending" and _is_fresh_pending(prev.get("compensation_started_at")):
                any_fresh_pending = True

            res_comps[rid_str] = {
                "reservation_id": rid_str,
                "sales_order_line_id": str(res.sales_order_line_id) if res.sales_order_line_id else lp.get("sales_order_line_id"),
                "workflow_execution_id": str(execution.id),
                "external_reservation_ref": ext_ref,
                "external_provider": manifest.provider_name,
                "inventory_connection_id": str(inv_conn_id),
                "creation_idempotency_key": creation_idem,
                "compensation_idempotency_key": comp_idem,
                "creation_outcome": prev.get("creation_outcome") or res.status,
                "compensation_state": comp_state,
                "last_reconciliation_result": prev.get("last_reconciliation_result"),
                "failure_reason": prev.get("failure_reason"),
                "compensation_started_at": prev.get("compensation_started_at"),
                "external_released_at": prev.get("external_released_at"),
                "compensation_completed_at": prev.get("compensation_completed_at"),
                "updated_at": utcnow().isoformat(),
            }

        if any_fresh_pending:
            db.commit()
            time.sleep(0.05)
            continue
        break
    else:
        raise RCHError(
            status_code=409,
            error_category="conflict",
            code="compensation_in_progress",
            message="Compensation is currently in progress for this workflow execution.",
        )

    # Single-line legacy pre-checks (preserve Phase 4E / 4E.2 exact HTTP codes)
    if not is_multiline_mode and len(target_reservations) == 1:
        sole_res = target_reservations[0]
        sole_comp = res_comps[str(sole_res.id)]
        sole_ext_ref = sole_comp.get("external_reservation_ref")
        if sole_res.status == "released":
            existing_rel = db.execute(
                select(StockMovement).where(
                    StockMovement.organization_id == ctx.organization_id,
                    StockMovement.movement_type == "release",
                    StockMovement.reference_type == "reservation",
                    StockMovement.reference_id == str(sole_res.id),
                )
            ).scalar_one_or_none()
            if existing_rel is not None or execution.status == "compensated":
                step1 = _get_step(db, execution.id, 1)
                step1.status = "compensated"
                execution.status = "compensated"
                execution.completed_at = execution.completed_at or utcnow()
                sole_comp["compensation_state"] = "completed"
                cfg["compensation_state"] = "completed"
                cfg["reservation_compensations"] = res_comps
                execution.context_payload = cfg
                db.commit()
                return _serialize_execution(db, execution)

            raise RCHError(
                status_code=409,
                error_category="validation_error",
                code="invalid_reservation_state",
                message="Reservation is already marked 'released' without a release StockMovement; investigation required.",
            )
        if sole_res.status == "failed":
            raise RCHError(
                status_code=409,
                error_category="validation_error",
                code="invalid_reservation_state",
                message="Cannot compensate a reservation in 'failed' state; local hold was already released.",
            )
        if sole_res.status == "pending":
            raise RCHError(
                status_code=409,
                error_category="validation_error",
                code="reconciliation_required",
                message=(
                    f"Cannot compensate reservation in '{sole_res.status}' state without a confirmed "
                    "external reservation reference. Reconcile the reservation step first."
                ),
            )
        if sole_res.status != "uncertain" and not sole_ext_ref:
            raise RCHError(
                status_code=400,
                error_category="validation_error",
                code="nothing_to_compensate",
                message="No confirmed external reservation exists to compensate.",
            )

    # Verify connector compensation capability
    supports_comp = bool(
        (manifest.read_write_capabilities.get("reservations") or {}).get("compensate", False)
    )
    if not supports_comp:
        for comp in res_comps.values():
            if comp["compensation_state"] not in ("completed", "not_required"):
                comp["compensation_state"] = "needs_human_intervention"
                comp["failure_reason"] = "Connector manifest does not support compensating release."
                comp["updated_at"] = utcnow().isoformat()
        cfg["compensation_state"] = "needs_human_intervention"
        cfg["reservation_compensations"] = res_comps
        if line_plans:
            cfg["line_reservations"] = _sync_line_plans_from_comps(line_plans, res_comps)
        execution.context_payload = cfg
        execution.status = "needs_human_intervention"
        execution.error_message = (
            "Connector manifest does not support compensating release for reservations; "
            "human intervention required."
        )
        record_audit_event(
            db,
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            connection_id=inv_conn_id,
            workflow_execution_id=execution.id,
            correlation_id=execution.correlation_id,
            operation="workflow.compensate",
            result="failure",
            error_category="unsupported_capability",
            message=execution.error_message,
        )
        db.commit()
        raise RCHError(
            status_code=400,
            error_category="unsupported_capability",
            code="compensation_not_supported",
            message=execution.error_message,
        )

    reconcile_res_name = cfg.get("reservation_reconcile_resource_name")
    delete_res_name = cfg.get("reservation_delete_resource_name")
    defn = get_active_definition_or_400(db, ctx.organization_id, conn.id)
    reconcile_resource = next(
        (
            r
            for r in (defn.resources or [])
            if r.get("name") == reconcile_res_name and str(r.get("method", "")).upper() == "GET"
        ),
        None,
    )
    res_caps = manifest.read_write_capabilities.get("reservations") or {}
    supports_read = bool(res_caps.get("read", False))
    lookup_supported_for_conn = bool(reconcile_resource is not None and supports_read)

    if reconcile_resource is not None and "supports_client_ref_lookup" in reconcile_resource:
        supports_client_ref_lookup = bool(reconcile_resource["supports_client_ref_lookup"])
    elif "supports_client_ref_lookup" in res_caps:
        supports_client_ref_lookup = bool(res_caps["supports_client_ref_lookup"])
    else:
        supports_client_ref_lookup = bool(manifest.is_test_provider)

    if reconcile_resource is not None and "authoritative_404_absence" in reconcile_resource:
        authoritative_404_absence = bool(reconcile_resource["authoritative_404_absence"])
    elif "authoritative_404_absence" in res_caps:
        authoritative_404_absence = bool(res_caps["authoritative_404_absence"])
    else:
        authoritative_404_absence = bool(manifest.is_test_provider)

    creation_lookup_supported = bool(lookup_supported_for_conn and supports_client_ref_lookup)

    # Determine per-reservation Stage 1 claim
    claim_plan = []
    for res in target_reservations:
        rid_str = str(res.id)
        comp = res_comps[rid_str]
        cstate = comp["compensation_state"]
        ext_ref = comp.get("external_reservation_ref")
        already_external_released = cstate == "external_released" or bool(comp.get("external_released_at"))

        if cstate in ("completed", "not_required"):
            continue
        if res.status == "released":
            existing_rel = db.execute(
                select(StockMovement).where(
                    StockMovement.organization_id == ctx.organization_id,
                    StockMovement.movement_type == "release",
                    StockMovement.reference_type == "reservation",
                    StockMovement.reference_id == rid_str,
                )
            ).scalar_one_or_none()
            if existing_rel is not None:
                comp["compensation_state"] = "completed"
                comp["compensation_completed_at"] = comp.get("compensation_completed_at") or utcnow().isoformat()
                continue
        if res.status == "failed" and is_multiline_mode:
            comp["compensation_state"] = "not_required"
            comp["creation_outcome"] = "failed"
            continue

        if already_external_released:
            comp["compensation_state"] = "external_released"
            continue

        if res.status == "uncertain" and not ext_ref:
            # Section 4 / 4G.2D.1: External creation outcome is uncertain -> requires client-ref lookup capability
            if not creation_lookup_supported or not comp.get("creation_idempotency_key"):
                comp["compensation_state"] = "needs_human_intervention"
                comp["last_reconciliation_result"] = "creation_lookup_unsupported"
                comp["failure_reason"] = (
                    "External reservation creation outcome is uncertain and provider lookup by client reference is unavailable."
                )
                comp["updated_at"] = utcnow().isoformat()
                if not is_multiline_mode:
                    cfg["compensation_state"] = "needs_human_intervention"
                    cfg["reservation_compensations"] = res_comps
                    execution.context_payload = cfg
                    execution.status = "needs_human_intervention"
                    execution.error_message = comp["failure_reason"]
                    db.commit()
                    raise RCHError(
                        status_code=409,
                        error_category="reconciliation_required",
                        code="reconciliation_required",
                        message=comp["failure_reason"],
                    )
                continue
            comp["compensation_state"] = "pending"
            comp["compensation_started_at"] = utcnow().isoformat()
            comp["updated_at"] = utcnow().isoformat()
            claim_plan.append(
                {
                    "reservation_id": rid_str,
                    "needs_creation_lookup": True,
                    "needs_recovery_lookup": False,
                }
            )
            continue

        needs_recovery_lookup = cstate in ("pending", "uncertain", "needs_human_intervention", "failed")
        if needs_recovery_lookup:
            if not (lookup_supported_for_conn and ext_ref):
                comp["compensation_state"] = "needs_human_intervention"
                comp["last_reconciliation_result"] = "lookup_unsupported"
                comp["failure_reason"] = (
                    "Stale or uncertain compensation requires provider reservation lookup, "
                    "which is unavailable for this connection; human intervention required."
                )
                comp["updated_at"] = utcnow().isoformat()
                if not is_multiline_mode:
                    cfg["compensation_state"] = "needs_human_intervention"
                    cfg["reservation_compensations"] = res_comps
                    execution.context_payload = cfg
                    execution.status = "needs_human_intervention"
                    execution.error_message = comp["failure_reason"]
                    record_audit_event(
                        db,
                        organization_id=ctx.organization_id,
                        actor_user_id=ctx.user_id,
                        connection_id=inv_conn_id,
                        workflow_execution_id=execution.id,
                        correlation_id=execution.correlation_id,
                        operation="workflow.compensate.recovery",
                        result="failure",
                        error_category="reconciliation_required",
                        message=execution.error_message,
                    )
                    db.commit()
                    raise RCHError(
                        status_code=409,
                        error_category="reconciliation_required",
                        code="reconciliation_required",
                        message=execution.error_message,
                    )
                continue
            record_audit_event(
                db,
                organization_id=ctx.organization_id,
                actor_user_id=ctx.user_id,
                connection_id=inv_conn_id,
                workflow_execution_id=execution.id,
                correlation_id=execution.correlation_id,
                operation="workflow.compensate.recovery",
                result="success",
                message=f"Starting provider lookup recovery for reservation '{ext_ref}'.",
                details={"reservation_id": rid_str},
            )

        comp["compensation_state"] = "pending"
        comp["compensation_started_at"] = utcnow().isoformat()
        comp["updated_at"] = utcnow().isoformat()
        claim_plan.append(
            {
                "reservation_id": rid_str,
                "needs_creation_lookup": False,
                "needs_recovery_lookup": needs_recovery_lookup,
            }
        )

    if not is_multiline_mode and len(target_reservations) == 1:
        sole_comp = res_comps[str(target_reservations[0].id)]
        cfg["compensation_state"] = sole_comp["compensation_state"]
        cfg["compensation_idempotency_key"] = sole_comp["compensation_idempotency_key"]
        if sole_comp.get("compensation_started_at"):
            cfg["compensation_started_at"] = sole_comp["compensation_started_at"]
    cfg["reservation_compensations"] = res_comps
    if line_plans:
        cfg["line_reservations"] = _sync_line_plans_from_comps(line_plans, res_comps)
    execution.context_payload = cfg
    # Commit Stage 1 so all DB row locks are released BEFORE any external HTTP call
    db.commit()

    # ------------------------------------------------------------------
    # Stage 1.5 & Stage 2 — Per-reservation external lookup & release (no DB locks)
    # ------------------------------------------------------------------
    for item in claim_plan:
        rid_str = item["reservation_id"]
        res_uuid = uuid.UUID(rid_str)
        comp = dict(res_comps[rid_str])
        ext_ref = comp.get("external_reservation_ref")
        comp_idem_key = comp["compensation_idempotency_key"]
        skip_delete = False

        # Step A: Resolve uncertain external creation first
        if item["needs_creation_lookup"]:
            creation_idem = comp["creation_idempotency_key"]
            try:
                probe = execute_connection_request(
                    db,
                    ctx,
                    inv_conn_id,
                    ExecuteRequestInput(
                        resource_name=reconcile_res_name,
                        path_params={"ext_id": creation_idem},
                    ),
                )
                if isinstance(probe.data, dict) and probe.data.get("ext_id"):
                    ext_ref = str(probe.data["ext_id"])
                    locked_exec = db.execute(
                        select(WorkflowExecution)
                        .where(
                            WorkflowExecution.id == execution_id,
                            WorkflowExecution.organization_id == ctx.organization_id,
                        )
                        .with_for_update()
                    ).scalar_one()
                    locked_res = db.execute(
                        select(Reservation)
                        .where(
                            Reservation.id == res_uuid,
                            Reservation.organization_id == ctx.organization_id,
                        )
                        .with_for_update()
                    ).scalar_one()
                    locked_res.external_reservation_ref = ext_ref
                    locked_res.status = "confirmed"
                    comp["external_reservation_ref"] = ext_ref
                    comp["creation_outcome"] = "confirmed"
                    comp["last_reconciliation_result"] = "creation_confirmed"
                    comp["updated_at"] = utcnow().isoformat()
                    u_cfg = dict(locked_exec.context_payload or {})
                    u_comps = dict(u_cfg.get("reservation_compensations") or {})
                    u_comps[rid_str] = comp
                    u_cfg["reservation_compensations"] = u_comps
                    if u_cfg.get("line_reservations"):
                        u_cfg["line_reservations"] = _sync_line_plans_from_comps(
                            list(u_cfg["line_reservations"]), u_comps
                        )
                    if not is_multiline_mode:
                        u_cfg["external_reservation_ref"] = ext_ref
                    locked_exec.context_payload = u_cfg
                    db.commit()
                    res_comps[rid_str] = comp
                else:
                    raise RCHError(
                        status_code=502,
                        error_category="malformed_response",
                        code="missing_external_reservation_ref",
                        message="Provider lookup returned no external reservation reference.",
                    )
            except RCHError as exc:
                if exc.status_code == 404 or exc.details.get("upstream_status") == 404:
                    locked_exec = db.execute(
                        select(WorkflowExecution)
                        .where(
                            WorkflowExecution.id == execution_id,
                            WorkflowExecution.organization_id == ctx.organization_id,
                        )
                        .with_for_update()
                    ).scalar_one()
                    if not authoritative_404_absence:
                        # 4G.2D.1: 404 cannot establish absence (e.g. eventual consistency) -> preserve local hold!
                        comp["compensation_state"] = "needs_human_intervention"
                        comp["last_reconciliation_result"] = "creation_404_ambiguous"
                        comp["failure_reason"] = (
                            "Provider returned 404 during creation lookup, but authoritative absence "
                            "is not guaranteed (possible eventual consistency); local hold preserved."
                        )
                        comp["updated_at"] = utcnow().isoformat()
                        u_cfg = dict(locked_exec.context_payload or {})
                        u_comps = dict(u_cfg.get("reservation_compensations") or {})
                        u_comps[rid_str] = comp
                        u_cfg["reservation_compensations"] = u_comps
                        if not is_multiline_mode:
                            u_cfg["compensation_state"] = "needs_human_intervention"
                            locked_exec.status = "needs_human_intervention"
                            locked_exec.error_message = comp["failure_reason"]
                        locked_exec.context_payload = u_cfg
                        record_audit_event(
                            db,
                            organization_id=ctx.organization_id,
                            actor_user_id=ctx.user_id,
                            connection_id=inv_conn_id,
                            workflow_execution_id=locked_exec.id,
                            correlation_id=locked_exec.correlation_id,
                            operation="workflow.compensate.recovery",
                            result="failure",
                            error_category="reconciliation_required",
                            message=comp["failure_reason"],
                            details={"reservation_id": rid_str},
                        )
                        db.commit()
                        res_comps[rid_str] = comp
                        if not is_multiline_mode:
                            raise RCHError(
                                status_code=409,
                                error_category="reconciliation_required",
                                code="reconciliation_required",
                                message=comp["failure_reason"],
                            )
                        continue

                    # Authoritative 404 confirmed absent -> release local hold in Stage 3
                    comp["creation_outcome"] = "failed"
                    comp["compensation_state"] = "needs_local_release"
                    comp["last_reconciliation_result"] = "creation_absent"
                    comp["updated_at"] = utcnow().isoformat()
                    u_cfg = dict(locked_exec.context_payload or {})
                    u_comps = dict(u_cfg.get("reservation_compensations") or {})
                    u_comps[rid_str] = comp
                    u_cfg["reservation_compensations"] = u_comps
                    locked_exec.context_payload = u_cfg
                    record_audit_event(
                        db,
                        organization_id=ctx.organization_id,
                        actor_user_id=ctx.user_id,
                        connection_id=inv_conn_id,
                        workflow_execution_id=locked_exec.id,
                        correlation_id=locked_exec.correlation_id,
                        operation="workflow.compensate.recovery",
                        result="success",
                        message=f"Provider lookup confirmed uncertain creation '{creation_idem}' was never created; scheduling local hold release.",
                        details={"reservation_id": rid_str},
                    )
                    db.commit()
                    res_comps[rid_str] = comp
                    continue

                # Creation lookup failed/timed out -> preserve local hold
                locked_exec = db.execute(
                    select(WorkflowExecution)
                    .where(
                        WorkflowExecution.id == execution_id,
                        WorkflowExecution.organization_id == ctx.organization_id,
                    )
                    .with_for_update()
                ).scalar_one()
                locked_res = db.execute(
                    select(Reservation)
                    .where(
                        Reservation.id == res_uuid,
                        Reservation.organization_id == ctx.organization_id,
                    )
                    .with_for_update()
                ).scalar_one()
                locked_res.status = "uncertain"
                comp["compensation_state"] = "uncertain"
                comp["last_reconciliation_result"] = "creation_lookup_failed"
                comp["failure_reason"] = exc.message
                comp["updated_at"] = utcnow().isoformat()
                u_cfg = dict(locked_exec.context_payload or {})
                u_comps = dict(u_cfg.get("reservation_compensations") or {})
                u_comps[rid_str] = comp
                u_cfg["reservation_compensations"] = u_comps
                if not is_multiline_mode:
                    u_cfg["compensation_state"] = "uncertain"
                    locked_exec.status = "uncertain_outcome"
                    locked_exec.error_message = (
                        f"Creation recovery lookup failed ({exc.code}); local inventory hold preserved."
                    )
                locked_exec.context_payload = u_cfg
                record_audit_event(
                    db,
                    organization_id=ctx.organization_id,
                    actor_user_id=ctx.user_id,
                    connection_id=inv_conn_id,
                    workflow_execution_id=locked_exec.id,
                    correlation_id=locked_exec.correlation_id,
                    operation="workflow.compensate.recovery",
                    result="failure",
                    error_category=exc.error_category,
                    message=f"Creation lookup failed for reservation '{rid_str}': {exc.message}",
                )
                db.commit()
                res_comps[rid_str] = comp
                if not is_multiline_mode:
                    raise
                continue

        # Step B: Provider Lookup Probe for stale/uncertain release
        if item["needs_recovery_lookup"]:
            lookup_confirmed_absent = False
            try:
                probe = execute_connection_request(
                    db,
                    ctx,
                    inv_conn_id,
                    ExecuteRequestInput(
                        resource_name=reconcile_res_name,
                        path_params={"ext_id": ext_ref},
                    ),
                )
                probe_status = (
                    str(probe.data.get("status", "")).lower() if isinstance(probe.data, dict) else ""
                )
                if probe_status in ("released", "cancelled", "canceled", "deleted"):
                    lookup_confirmed_absent = True
                else:
                    comp["last_reconciliation_result"] = "confirmed_active"
                    comp["updated_at"] = utcnow().isoformat()
                    record_audit_event(
                        db,
                        organization_id=ctx.organization_id,
                        actor_user_id=ctx.user_id,
                        connection_id=inv_conn_id,
                        workflow_execution_id=execution_id,
                        correlation_id=ctx.correlation_id,
                        operation="workflow.compensate.recovery",
                        result="success",
                        message=f"Provider lookup confirmed reservation '{ext_ref}' still exists; retrying DELETE.",
                        details={"reservation_id": rid_str},
                    )
                    db.commit()
            except RCHError as exc:
                if exc.status_code == 404 or exc.details.get("upstream_status") == 404:
                    lookup_confirmed_absent = True
                else:
                    locked_exec = db.execute(
                        select(WorkflowExecution)
                        .where(
                            WorkflowExecution.id == execution_id,
                            WorkflowExecution.organization_id == ctx.organization_id,
                        )
                        .with_for_update()
                    ).scalar_one()
                    locked_res = db.execute(
                        select(Reservation)
                        .where(
                            Reservation.id == res_uuid,
                            Reservation.organization_id == ctx.organization_id,
                        )
                        .with_for_update()
                    ).scalar_one()
                    locked_res.status = "uncertain"
                    comp["compensation_state"] = "uncertain"
                    comp["last_reconciliation_result"] = "lookup_failed"
                    comp["failure_reason"] = exc.message
                    comp["updated_at"] = utcnow().isoformat()
                    u_cfg = dict(locked_exec.context_payload or {})
                    u_comps = dict(u_cfg.get("reservation_compensations") or {})
                    u_comps[rid_str] = comp
                    u_cfg["reservation_compensations"] = u_comps
                    if not is_multiline_mode:
                        u_cfg["compensation_state"] = "uncertain"
                        locked_exec.status = "uncertain_outcome"
                        locked_exec.error_message = (
                            f"Compensation recovery lookup failed ({exc.code}); local inventory hold preserved."
                        )
                    locked_exec.context_payload = u_cfg
                    record_audit_event(
                        db,
                        organization_id=ctx.organization_id,
                        actor_user_id=ctx.user_id,
                        connection_id=inv_conn_id,
                        workflow_execution_id=locked_exec.id,
                        correlation_id=locked_exec.correlation_id,
                        operation="workflow.compensate.recovery",
                        result="failure",
                        error_category=exc.error_category,
                        message=f"Compensation recovery lookup failed ({exc.code}) for reservation '{rid_str}'.",
                    )
                    db.commit()
                    res_comps[rid_str] = comp
                    if not is_multiline_mode:
                        raise
                    continue

            if lookup_confirmed_absent:
                locked_exec = db.execute(
                    select(WorkflowExecution)
                    .where(
                        WorkflowExecution.id == execution_id,
                        WorkflowExecution.organization_id == ctx.organization_id,
                    )
                    .with_for_update()
                ).scalar_one()
                now_iso = utcnow().isoformat()
                comp["compensation_state"] = "external_released"
                comp["external_released_at"] = now_iso
                comp["last_reconciliation_result"] = "confirmed_absent"
                comp["failure_reason"] = None
                comp["updated_at"] = now_iso
                rec_cfg = dict(locked_exec.context_payload or {})
                u_comps = dict(rec_cfg.get("reservation_compensations") or {})
                u_comps[rid_str] = comp
                rec_cfg["reservation_compensations"] = u_comps
                if not is_multiline_mode:
                    rec_cfg["compensation_state"] = "external_released"
                    rec_cfg["external_released_at"] = now_iso
                locked_exec.context_payload = rec_cfg
                record_audit_event(
                    db,
                    organization_id=ctx.organization_id,
                    actor_user_id=ctx.user_id,
                    connection_id=inv_conn_id,
                    workflow_execution_id=locked_exec.id,
                    correlation_id=locked_exec.correlation_id,
                    operation="workflow.compensate.recovery",
                    result="success",
                    message=f"Provider lookup confirmed reservation '{ext_ref}' is absent/released; skipping duplicate DELETE.",
                    details={"reservation_id": rid_str},
                )
                db.commit()
                res_comps[rid_str] = comp
                skip_delete = True

        # Step C: Execute external DELETE outside DB row locks
        if not skip_delete and ext_ref:
            try:
                execute_connection_request(
                    db,
                    ctx,
                    inv_conn_id,
                    ExecuteRequestInput(
                        resource_name=delete_res_name,
                        path_params={"ext_id": ext_ref},
                        idempotency_key=comp_idem_key,
                    ),
                )
            except RCHError as exc:
                is_uncertain = exc.error_category in UNCERTAIN_WRITE_CATEGORIES and (
                    exc.details.get("upstream_status") in (504, 503, None)
                )
                locked_exec = db.execute(
                    select(WorkflowExecution)
                    .where(
                        WorkflowExecution.id == execution_id,
                        WorkflowExecution.organization_id == ctx.organization_id,
                    )
                    .with_for_update()
                ).scalar_one()
                locked_res = db.execute(
                    select(Reservation)
                    .where(
                        Reservation.id == res_uuid,
                        Reservation.organization_id == ctx.organization_id,
                    )
                    .with_for_update()
                ).scalar_one()
                err_cfg = dict(locked_exec.context_payload or {})
                if is_uncertain:
                    comp["compensation_state"] = "uncertain"
                    locked_res.status = "uncertain"
                    single_state = "uncertain"
                    single_exec_status = "uncertain_outcome"
                    single_msg = (
                        "External reservation release ended with an uncertain outcome; "
                        "local inventory hold preserved pending reconciliation."
                    )
                else:
                    comp["compensation_state"] = "needs_human_intervention" if is_multiline_mode else "failed"
                    single_state = "failed"
                    single_exec_status = "needs_human_intervention"
                    single_msg = f"External reservation release failed: {exc.message}"
                comp["failure_reason"] = exc.message
                comp["updated_at"] = utcnow().isoformat()
                u_comps = dict(err_cfg.get("reservation_compensations") or {})
                u_comps[rid_str] = comp
                err_cfg["reservation_compensations"] = u_comps
                if err_cfg.get("line_reservations"):
                    err_cfg["line_reservations"] = _sync_line_plans_from_comps(
                        list(err_cfg["line_reservations"]), u_comps
                    )
                if not is_multiline_mode:
                    err_cfg["compensation_state"] = single_state
                    locked_exec.status = single_exec_status
                    locked_exec.error_message = single_msg
                locked_exec.context_payload = err_cfg
                from app.modules.telegram.service import notify_tenant_event

                notify_tenant_event(
                    db,
                    organization_id=ctx.organization_id,
                    category="workflow_conflict",
                    title="Workflow Exception",
                    message=f"Workflow {locked_exec.id} entered '{locked_exec.status}': {locked_exec.error_message}",
                )
                record_audit_event(
                    db,
                    organization_id=ctx.organization_id,
                    actor_user_id=ctx.user_id,
                    connection_id=inv_conn_id,
                    workflow_execution_id=locked_exec.id,
                    correlation_id=locked_exec.correlation_id,
                    operation="workflow.compensate",
                    result="failure",
                    error_category=exc.error_category,
                    message=single_msg,
                    details={
                        "reservation_id": rid_str,
                        "compensation_state": comp["compensation_state"],
                        "idempotency_key": comp_idem_key,
                    },
                )
                db.commit()
                res_comps[rid_str] = comp
                if not is_multiline_mode:
                    raise
                continue

            # Persist external_released durably before Stage 3 so a Stage 3 failure never re-fires DELETE
            locked_exec = db.execute(
                select(WorkflowExecution)
                .where(
                    WorkflowExecution.id == execution_id,
                    WorkflowExecution.organization_id == ctx.organization_id,
                )
                .with_for_update()
            ).scalar_one()
            now_iso = utcnow().isoformat()
            comp["compensation_state"] = "external_released"
            comp["external_released_at"] = now_iso
            comp["failure_reason"] = None
            comp["updated_at"] = now_iso
            stage2_cfg = dict(locked_exec.context_payload or {})
            u_comps = dict(stage2_cfg.get("reservation_compensations") or {})
            u_comps[rid_str] = comp
            stage2_cfg["reservation_compensations"] = u_comps
            if not is_multiline_mode:
                stage2_cfg["compensation_state"] = "external_released"
                stage2_cfg["external_released_at"] = now_iso
            locked_exec.context_payload = stage2_cfg
            db.commit()
            res_comps[rid_str] = comp

    # ------------------------------------------------------------------
    # Stage 3 — Local finalization (atomic transaction, deterministic locks)
    # ------------------------------------------------------------------
    execution = db.execute(
        select(WorkflowExecution)
        .where(
            WorkflowExecution.id == execution_id,
            WorkflowExecution.organization_id == ctx.organization_id,
        )
        .execution_options(populate_existing=True)
        .with_for_update()
    ).scalar_one()
    final_cfg = dict(execution.context_payload or {})
    if execution.status == "compensated" and final_cfg.get("compensation_state") == "completed":
        db.commit()
        return _serialize_execution(db, execution)


    res_comps = dict(final_cfg.get("reservation_compensations") or res_comps)
    finalize_ids = [
        uuid.UUID(rid)
        for rid, comp in res_comps.items()
        if comp.get("compensation_state") in ("external_released", "needs_local_release")
    ]

    if finalize_ids:
        locked_res_rows = list(
            db.execute(
                select(Reservation)
                .where(
                    Reservation.id.in_(finalize_ids),
                    Reservation.organization_id == ctx.organization_id,
                )
                .order_by(Reservation.id.asc())
                .with_for_update()
            )
            .scalars()
            .all()
        )
        # Lock all needed InventoryBalance rows in deterministic (product_id, location_id) order
        balance_keys = sorted(
            {(r.product_id, r.location_id) for r in locked_res_rows},
            key=lambda k: (str(k[0]), str(k[1])),
        )
        locked_balances: dict[tuple[uuid.UUID, uuid.UUID], InventoryBalance | None] = {}
        for prod_id, loc_id in balance_keys:
            locked_balances[(prod_id, loc_id)] = db.execute(
                select(InventoryBalance)
                .where(
                    InventoryBalance.organization_id == ctx.organization_id,
                    InventoryBalance.product_id == prod_id,
                    InventoryBalance.location_id == loc_id,
                )
                .with_for_update()
            ).scalar_one_or_none()

        for res in locked_res_rows:
            rid_str = str(res.id)
            comp = dict(res_comps[rid_str])
            balance = locked_balances.get((res.product_id, res.location_id))
            if balance is None:
                comp["compensation_state"] = "needs_human_intervention"
                comp["failure_reason"] = (
                    f"InventoryBalance missing for product '{res.product_id}' at location '{res.location_id}'."
                )
                comp["updated_at"] = utcnow().isoformat()
                res_comps[rid_str] = comp
                record_audit_event(
                    db,
                    organization_id=ctx.organization_id,
                    actor_user_id=ctx.user_id,
                    connection_id=inv_conn_id,
                    workflow_execution_id=execution.id,
                    correlation_id=execution.correlation_id,
                    operation="workflow.compensate",
                    result="failure",
                    error_category="inventory_reconciliation_error",
                    message=comp["failure_reason"],
                    details={"reservation_id": rid_str},
                )
                if not is_multiline_mode:
                    final_cfg["compensation_state"] = "needs_human_intervention"
                    final_cfg["reservation_compensations"] = res_comps
                    execution.context_payload = final_cfg
                    execution.status = "needs_human_intervention"
                    execution.error_message = comp["failure_reason"]
                    db.commit()
                    raise RCHError(
                        status_code=409,
                        error_category="inventory_reconciliation_error",
                        code="inventory_balance_missing",
                        message=comp["failure_reason"],
                    )
                continue

            existing_movement = db.execute(
                select(StockMovement).where(
                    StockMovement.organization_id == ctx.organization_id,
                    StockMovement.movement_type == "release",
                    StockMovement.reference_type == "reservation",
                    StockMovement.reference_id == rid_str,
                )
            ).scalar_one_or_none()

            is_creation_absent_release = comp.get("compensation_state") == "needs_local_release"
            if existing_movement is None and res.status not in ("released", "failed"):
                if balance.reserved_qty < res.quantity:
                    comp["compensation_state"] = "needs_human_intervention"
                    comp["failure_reason"] = (
                        f"Inventory accounting inconsistency: cannot release {res.quantity} units "
                        f"when InventoryBalance.reserved_qty is {balance.reserved_qty}."
                    )
                    comp["updated_at"] = utcnow().isoformat()
                    res_comps[rid_str] = comp
                    record_audit_event(
                        db,
                        organization_id=ctx.organization_id,
                        actor_user_id=ctx.user_id,
                        connection_id=inv_conn_id,
                        workflow_execution_id=execution.id,
                        correlation_id=execution.correlation_id,
                        operation="workflow.compensate",
                        result="failure",
                        error_category="inventory_reconciliation_error",
                        message=comp["failure_reason"],
                        details={"reservation_id": rid_str},
                    )
                    if not is_multiline_mode:
                        final_cfg["compensation_state"] = "needs_human_intervention"
                        final_cfg["reservation_compensations"] = res_comps
                        execution.context_payload = final_cfg
                        execution.status = "needs_human_intervention"
                        execution.error_message = comp["failure_reason"]
                        db.commit()
                        raise RCHError(
                            status_code=409,
                            error_category="inventory_reconciliation_error",
                            code="inventory_reserved_qty_underflow",
                            message=comp["failure_reason"],
                        )
                    continue

                new_reserved = balance.reserved_qty - res.quantity
                new_available = balance.on_hand_qty - new_reserved
                if new_available < 0:
                    raise RCHError(
                        status_code=409,
                        error_category="inventory_reconciliation_error",
                        code="inventory_available_qty_negative",
                        message="Recalculated available_qty would be negative during compensation.",
                    )

                balance.reserved_qty = new_reserved
                balance.available_qty = new_available
                balance.as_of_timestamp = utcnow()
                if not is_creation_absent_release:
                    db.add(
                        StockMovement(
                            organization_id=ctx.organization_id,
                            product_id=balance.product_id,
                            location_id=balance.location_id,
                            movement_type="release",
                            quantity_delta=res.quantity,
                            reference_type="reservation",
                            reference_id=rid_str,
                            schema_version=CANONICAL_SCHEMA_VERSION,
                        )
                    )

            now_iso = utcnow().isoformat()
            if is_creation_absent_release:
                res.status = "failed"
                comp["compensation_state"] = "not_required"
            else:
                res.status = "released"
                comp["compensation_state"] = "completed"
            comp["compensation_completed_at"] = now_iso
            comp["failure_reason"] = None
            comp["updated_at"] = now_iso
            res_comps[rid_str] = comp

            record_audit_event(
                db,
                organization_id=ctx.organization_id,
                actor_user_id=ctx.user_id,
                connection_id=inv_conn_id,
                workflow_execution_id=execution.id,
                correlation_id=execution.correlation_id,
                operation="workflow.compensate",
                result="success",
                message=(
                    f"Compensated reservation '{comp.get('external_reservation_ref') or rid_str}' "
                    f"and restored {res.quantity} units."
                ),
                details={"reservation_id": rid_str, "released_qty": float(res.quantity)},
            )

    # Derive workflow-level status from all reservation outcomes
    wf_status, top_comp_state = _derive_workflow_comp_summary(res_comps)
    final_cfg["reservation_compensations"] = res_comps
    final_cfg["compensation_state"] = top_comp_state
    if final_cfg.get("line_reservations"):
        final_cfg["line_reservations"] = _sync_line_plans_from_comps(
            list(final_cfg["line_reservations"]), res_comps
        )

    if wf_status == "compensated":
        step1 = _get_step(db, execution.id, 1)
        step1.status = "compensated"
        execution.status = "compensated"
        execution.completed_at = execution.completed_at or utcnow()
        execution.error_message = None
        final_cfg["compensation_completed_at"] = utcnow().isoformat()
        comp_so_str = (execution.context_payload or {}).get("sales_order_id")
        comp_order = (
            db.execute(
                select(SalesOrder)
                .where(
                    SalesOrder.id == uuid.UUID(str(comp_so_str)),
                    SalesOrder.organization_id == ctx.organization_id,
                )
                .with_for_update()
            ).scalar_one_or_none()
            if comp_so_str
            else None
        )
        if comp_order is not None and comp_order.status not in ("fulfilled",):
            comp_order.status = "cancelled"
    elif wf_status == "uncertain_outcome":
        execution.status = "uncertain_outcome"
        execution.error_message = (
            "One or more reservations have an uncertain compensation outcome; "
            "local inventory holds preserved pending reconciliation."
        )
    elif wf_status == "needs_human_intervention":
        execution.status = "needs_human_intervention"
        execution.error_message = (
            "One or more reservations require human intervention during compensation."
        )
    else:
        execution.status = wf_status

    execution.context_payload = final_cfg
    db.commit()
    return _serialize_execution(db, execution)



def list_executions(db: Session, ctx: TenantContext) -> list[WorkflowExecutionResponse]:
    rows = (
        db.execute(
            select(WorkflowExecution)
            .where(WorkflowExecution.organization_id == ctx.organization_id)
            .order_by(WorkflowExecution.started_at.desc())
            .limit(50)
        )
        .scalars()
        .all()
    )
    return [_serialize_execution(db, r) for r in rows]


def get_execution(
    db: Session, ctx: TenantContext, execution_id: uuid.UUID
) -> WorkflowExecutionResponse:
    row = db.execute(
        select(WorkflowExecution).where(
            WorkflowExecution.id == execution_id,
            WorkflowExecution.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFoundError("WorkflowExecution", execution_id)
    return _serialize_execution(db, row)


def reconcile_procurement_lifecycle(
    db: Session,
    organization_id: uuid.UUID,
    purchase_order_id: uuid.UUID,
    *,
    connection_id: uuid.UUID | None = None,
    correlation_id: str | None = None,
) -> dict[str, Any]:
    """Reconcile PO, PR, SalesOrder, GoodsReceipt, and WorkflowExecution statuses atomically.

    Idempotent: emits an audit event only when at least one lifecycle status changes.
    Does not commit; participates in the caller's transaction.
    """
    po = db.execute(
        select(PurchaseOrderReference)
        .where(
            PurchaseOrderReference.id == purchase_order_id,
            PurchaseOrderReference.organization_id == organization_id,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if po is None:
        return {}

    po_lines = list(
        db.execute(
            select(PurchaseOrderLine)
            .where(
                PurchaseOrderLine.organization_id == organization_id,
                PurchaseOrderLine.purchase_order_id == po.id,
            )
            .order_by(PurchaseOrderLine.id.asc())
            .with_for_update()
        )
        .scalars()
        .all()
    )
    pol_ids = [pol.id for pol in po_lines]

    grs = list(
        db.execute(
            select(GoodsReceipt)
            .where(
                GoodsReceipt.organization_id == organization_id,
                GoodsReceipt.purchase_order_reference_id == po.id,
            )
            .order_by(GoodsReceipt.id.asc())
            .with_for_update()
        )
        .scalars()
        .all()
    )
    grl_rows = (
        list(
            db.execute(
                select(GoodsReceiptLine).where(
                    GoodsReceiptLine.organization_id == organization_id,
                    GoodsReceiptLine.purchase_order_line_id.in_(pol_ids),
                )
            )
            .scalars()
            .all()
        )
        if pol_ids
        else []
    )

    accepted_by_pol: dict[uuid.UUID, Decimal] = {pid: Decimal("0") for pid in pol_ids}
    unclassified_by_pol: dict[uuid.UUID, bool] = {pid: False for pid in pol_ids}
    unclassified_by_gr: dict[uuid.UUID, bool] = {gr.id: False for gr in grs}

    for grl in grl_rows:
        pid = grl.purchase_order_line_id
        if pid is None:
            continue
        acc = grl.accepted_quantity if grl.accepted_quantity is not None else Decimal("0")
        rej = grl.rejected_quantity if grl.rejected_quantity is not None else Decimal("0")
        dmg = grl.damaged_quantity if grl.damaged_quantity is not None else Decimal("0")
        rec = grl.received_quantity if grl.received_quantity is not None else Decimal("0")
        accepted_by_pol[pid] = accepted_by_pol.get(pid, Decimal("0")) + acc
        if rec > (acc + rej + dmg):
            unclassified_by_pol[pid] = True
            if grl.goods_receipt_id in unclassified_by_gr:
                unclassified_by_gr[grl.goods_receipt_id] = True

    old_po_status = po.status
    for gr in grs:
        if gr.status == "cancelled":
            continue
        if unclassified_by_gr.get(gr.id):
            gr.status = "partially_classified"
        elif gr.status == "partially_classified":
            gr.status = "received"

    if po.status != "cancelled":
        total_accepted = sum(accepted_by_pol.values(), Decimal("0"))
        all_lines_accepted = bool(po_lines) and all(
            accepted_by_pol.get(pol.id, Decimal("0")) >= pol.quantity
            and pol.quantity > 0
            and not unclassified_by_pol.get(pol.id, False)
            for pol in po_lines
        )
        if all_lines_accepted:
            po.status = "received"
        elif total_accepted > 0:
            po.status = "partially_received"
        else:
            po.status = po.status if po.status in ("submitted", "ordered") else "ordered"

    old_pr_status: str | None = None
    new_pr_status: str | None = None
    pr: PurchaseRequest | None = None
    if po.purchase_request_id is not None:
        pr = db.execute(
            select(PurchaseRequest)
            .where(
                PurchaseRequest.id == po.purchase_request_id,
                PurchaseRequest.organization_id == organization_id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if pr is not None:
            old_pr_status = pr.status
            if pr.status not in ("rejected", "cancelled"):
                if po.status == "received":
                    pr.status = "fulfilled"
                elif po.status == "partially_received":
                    pr.status = "partially_received"
                elif po.status == "cancelled":
                    pr.status = "cancelled"
                elif po.status in ("submitted", "ordered"):
                    pr.status = "ordered"
            new_pr_status = pr.status

            pr_lines = list(
                db.execute(
                    select(PurchaseRequestLine)
                    .where(
                        PurchaseRequestLine.organization_id == organization_id,
                        PurchaseRequestLine.purchase_request_id == pr.id,
                    )
                    .order_by(PurchaseRequestLine.id.asc())
                    .with_for_update()
                )
                .scalars()
                .all()
            )
            pol_by_prod = {pol.product_id: pol for pol in po_lines if pol.product_id is not None}
            pol_by_sku = {pol.sku.strip().lower(): pol for pol in po_lines if pol.sku}
            for prl in pr_lines:
                matched_pol = (
                    pol_by_prod.get(prl.product_id) if prl.product_id is not None else None
                ) or pol_by_sku.get(prl.sku.strip().lower())
                if matched_pol is not None:
                    acc_for_line = accepted_by_pol.get(matched_pol.id, Decimal("0"))
                    if (
                        acc_for_line >= matched_pol.quantity
                        and matched_pol.quantity > 0
                        and not unclassified_by_pol.get(matched_pol.id, False)
                    ):
                        line_status = "fulfilled"
                    elif acc_for_line > 0:
                        line_status = "partially_received"
                    else:
                        line_status = "ordered"
                    ext = dict(prl.extensions or {})
                    if ext.get("lifecycle_status") != line_status:
                        ext["lifecycle_status"] = line_status
                        prl.extensions = ext

    old_order_status: str | None = None
    new_order_status: str | None = None
    order: SalesOrder | None = None
    all_so_reserved = False
    if pr is not None and pr.sales_order_id is not None:
        order = db.execute(
            select(SalesOrder)
            .where(
                SalesOrder.id == pr.sales_order_id,
                SalesOrder.organization_id == organization_id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if order is not None:
            so_lines = list(
                db.execute(
                    select(SalesOrderLine)
                    .where(
                        SalesOrderLine.organization_id == organization_id,
                        SalesOrderLine.sales_order_id == order.id,
                    )
                    .order_by(SalesOrderLine.id.asc())
                    .with_for_update()
                )
                .scalars()
                .all()
            )
            active_res = list(
                db.execute(
                    select(Reservation).where(
                        Reservation.organization_id == organization_id,
                        Reservation.sales_order_id == order.id,
                        Reservation.status.in_(("pending", "confirmed", "uncertain")),
                    )
                )
                .scalars()
                .all()
            )
            reserved_by_sol: dict[uuid.UUID, Decimal] = {}
            total_so_reserved = Decimal("0")
            for r in active_res:
                total_so_reserved += r.quantity
                if r.sales_order_line_id is not None:
                    reserved_by_sol[r.sales_order_line_id] = (
                        reserved_by_sol.get(r.sales_order_line_id, Decimal("0")) + r.quantity
                    )
            all_so_reserved = bool(so_lines) and all(
                reserved_by_sol.get(sol.id, Decimal("0")) >= sol.quantity for sol in so_lines
            )
            old_order_status = order.status
            if order.status not in ("cancelled", "failed"):
                if all_so_reserved:
                    # Truthful status: full order demand is reserved/allocated (no shipment/delivery module exists)
                    order.status = "inventory_reserved"
                elif po.status == "partially_received" or (po.status == "received" and total_so_reserved > 0):
                    order.status = "partially_procured"
                elif po.status in ("submitted", "ordered"):
                    order.status = "awaiting_procurement"
            new_order_status = order.status

    old_wf_status: str | None = None
    new_wf_status: str | None = None
    wf: WorkflowExecution | None = None
    if pr is not None and pr.sales_order_id is not None:
        wf = db.execute(
            select(WorkflowExecution)
            .where(
                WorkflowExecution.organization_id == organization_id,
                WorkflowExecution.context_payload["sales_order_id"].astext == str(pr.sales_order_id),
                WorkflowExecution.status.in_(("awaiting_receipt", "partially_received", "completed")),
            )
            .order_by(WorkflowExecution.started_at.desc())
            .with_for_update()
        ).scalar_one_or_none()
        if wf is not None:
            old_wf_status = wf.status
            comp_state = (wf.context_payload or {}).get("compensation_state")
            if comp_state not in (
                "pending",
                "uncertain",
                "external_released",
                "needs_human_intervention",
                "completed",
            ):
                if po.status == "received" and (order is None or all_so_reserved):
                    wf.status = "completed"
                    wf.completed_at = wf.completed_at or utcnow()
                elif po.status == "partially_received" or (po.status == "received" and not all_so_reserved):
                    wf.status = "partially_received"
                    wf.completed_at = None
                elif po.status in ("submitted", "ordered"):
                    wf.status = "awaiting_receipt"
                    wf.completed_at = None
            new_wf_status = wf.status

    changed = (
        old_po_status != po.status
        or old_pr_status != new_pr_status
        or old_order_status != new_order_status
        or old_wf_status != new_wf_status
    )
    if changed:
        record_audit_event(
            db,
            organization_id=organization_id,
            actor_user_id=None,
            connection_id=connection_id,
            workflow_execution_id=wf.id if wf is not None else None,
            correlation_id=correlation_id or get_correlation_id(),
            operation="procurement.lifecycle.reconciled",
            result="success",
            message=f"Reconciled procurement lifecycle for PO '{po.po_number}' -> '{po.status}'.",
            details={
                "purchase_order_id": str(po.id),
                "po_status": po.status,
                "pr_status": new_pr_status,
                "sales_order_status": new_order_status,
                "workflow_status": new_wf_status,
            },
        )
    return {
        "purchase_order_id": str(po.id),
        "po_status": po.status,
        "pr_status": new_pr_status,
        "sales_order_status": new_order_status,
        "workflow_status": new_wf_status,
        "changed": changed,
    }
