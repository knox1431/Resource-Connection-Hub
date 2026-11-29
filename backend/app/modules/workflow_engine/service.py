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
from app.core.errors import NotFoundError, RCHError
from app.core.security import TenantContext
from app.core.telemetry import get_correlation_id
from app.modules.audit.service import record_audit_event
from app.modules.canonical_model.models import (
    CANONICAL_SCHEMA_VERSION,
    InventoryBalance,
    InventoryLocation,
    Product,
    PurchaseOrderReference,
    PurchaseRequest,
    PurchaseRequestLine,
    Reservation,
    SalesOrder,
    SalesOrderLine,
    StockMovement,
)
from app.modules.connector_registry.models import ConnectorManifest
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


def _run_reserve_stock_step(
    db: Session,
    ctx: TenantContext,
    execution: WorkflowExecution,
    step: WorkflowStepExecution,
    *,
    reconcile_first: bool = False,
) -> bool:
    """Execute stock reservation against the external IMS connection.

    Places an atomic local hold under SELECT ... FOR UPDATE before calling the
    external provider so concurrent orders cannot oversell stock. Releases the
    local hold on definitive external failure, and preserves it on uncertain outcome.
    """
    cfg = execution.context_payload
    inv_conn_id = uuid.UUID(cfg["inventory_connection_id"])
    sales_order_id = uuid.UUID(cfg["sales_order_id"])
    order = db.get(SalesOrder, sales_order_id)
    assert order is not None

    lines = (
        db.execute(
            select(SalesOrderLine).where(
                SalesOrderLine.organization_id == ctx.organization_id,
                SalesOrderLine.sales_order_id == order.id,
            )
        )
        .scalars()
        .all()
    )
    first_line = lines[0]
    product = (
        db.execute(
            select(Product).where(
                Product.id == first_line.product_id,
                Product.organization_id == ctx.organization_id,
            )
        ).scalar_one_or_none()
        if first_line.product_id
        else db.execute(
            select(Product).where(
                Product.organization_id == ctx.organization_id,
                Product.sku == first_line.sku,
            )
        ).scalar_one_or_none()
    )
    if product is None:
        raise RCHError(
            status_code=422,
            error_category="validation_error",
            code="product_not_found",
            message=f"Product '{first_line.sku}' was not found for this organization.",
        )

    requested_location_id = uuid.UUID(cfg["location_id"]) if cfg.get("location_id") else None
    reservation_id_str = cfg.get("reservation_id")
    reservation = db.get(Reservation, uuid.UUID(reservation_id_str)) if reservation_id_str else None

    step.status = "running"
    step.attempt_count += 1
    step.external_connection_id = inv_conn_id
    step.started_at = step.started_at or utcnow()
    step.timeout_at = utcnow() + timedelta(seconds=60)

    requested_qty = first_line.quantity
    if reservation is None and not reconcile_first:
        balance = _lock_inventory_balance_for_reservation(
            db,
            organization_id=ctx.organization_id,
            product=product,
            location_id=requested_location_id,
        )
        available_qty = balance.available_qty
        qty_to_reserve = min(available_qty, requested_qty)
        shortage_qty = max(requested_qty - qty_to_reserve, Decimal("0"))

        if qty_to_reserve > 0:
            reservation = Reservation(
                organization_id=ctx.organization_id,
                sales_order_id=order.id,
                sales_order_line_id=first_line.id,
                workflow_execution_id=execution.id,
                product_id=product.id,
                location_id=balance.location_id,
                quantity=qty_to_reserve,
                status="pending",
                schema_version=CANONICAL_SCHEMA_VERSION,
            )
            db.add(reservation)
            db.flush()

            # Atomic local hold before external call so concurrent orders see reduced availability
            balance.reserved_qty = balance.reserved_qty + qty_to_reserve
            balance.available_qty = max(balance.on_hand_qty - balance.reserved_qty, Decimal("0"))

            cfg = dict(cfg)
            cfg["reservation_id"] = str(reservation.id)
            cfg["location_id"] = str(balance.location_id)
            execution.context_payload = cfg
            # Commit local hold before execute_connection_request() commits internally
            db.commit()
    else:
        target_loc_id = reservation.location_id if reservation is not None else requested_location_id
        balance = _lock_inventory_balance_for_reservation(
            db,
            organization_id=ctx.organization_id,
            product=product,
            location_id=target_loc_id,
        )
        qty_to_reserve = reservation.quantity if reservation is not None else Decimal("0")
        shortage_qty = max(requested_qty - qty_to_reserve, Decimal("0"))
        db.flush()

    if qty_to_reserve <= 0:
        step.status = "completed"
        step.completed_at = utcnow()
        step.output_payload = {
            "reserved_qty": 0.0,
            "shortage_qty": float(shortage_qty),
            "note": "No available stock to reserve; proceeding to procurement shortage.",
        }
        cfg = dict(execution.context_payload)
        cfg["reserved_qty"] = 0.0
        cfg["shortage_qty"] = float(shortage_qty)
        cfg["shortage_sku"] = first_line.sku
        cfg["shortage_unit_cost"] = float(product.unit_cost if product else first_line.unit_price)
        execution.context_payload = cfg
        execution.checkpoint_step_index = 2
        db.commit()
        return True

    # If recovering from an uncertain write outcome, ALWAYS reconcile BEFORE retrying!
    ext_ref: str | None = None
    reconciled_existing = False
    if reconcile_first:
        try:
            probe = execute_connection_request(
                db,
                ctx,
                inv_conn_id,
                ExecuteRequestInput(
                    resource_name=cfg["reservation_reconcile_resource_name"],
                    path_params={"ext_id": step.idempotency_key},
                ),
            )
            if isinstance(probe.data, dict) and probe.data.get("ext_id"):
                ext_ref = str(probe.data["ext_id"])
                reconciled_existing = True
        except RCHError:
            # 404 means the uncertain write did NOT commit -> safe to retry with same idempotency_key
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
                        "product_ext_id": first_line.sku,
                        "quantity": float(qty_to_reserve),
                    },
                    idempotency_key=step.idempotency_key,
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
            step.error_category = exc.error_category
            step.error_message = exc.message
            if is_uncertain:
                step.status = "uncertain_outcome"
                execution.status = "uncertain_outcome"
                execution.error_message = (
                    "External reservation write ended with an uncertain outcome. "
                    "Run reconciliation before retrying to prevent duplicate stock reservation."
                )
                if reservation is not None:
                    reservation.status = "uncertain"
            else:
                step.status = "failed"
                execution.status = "failed"
                execution.error_message = f"External reservation failed: {exc.message}"
                if reservation is not None:
                    reservation.status = "failed"
                # Definitive external failure -> release local hold under row lock
                if qty_to_reserve > 0:
                    locked_bal = db.execute(
                        select(InventoryBalance)
                        .where(
                            InventoryBalance.organization_id == ctx.organization_id,
                            InventoryBalance.product_id == product.id,
                            InventoryBalance.location_id == balance.location_id,
                        )
                        .with_for_update()
                    ).scalar_one_or_none()
                    if locked_bal is not None:
                        locked_bal.reserved_qty = max(locked_bal.reserved_qty - qty_to_reserve, Decimal("0"))
                        locked_bal.available_qty = max(
                            locked_bal.on_hand_qty - locked_bal.reserved_qty, Decimal("0")
                        )

            record_audit_event(
                db,
                organization_id=ctx.organization_id,
                actor_user_id=ctx.user_id,
                connection_id=inv_conn_id,
                workflow_execution_id=execution.id,
                correlation_id=execution.correlation_id,
                operation="workflow.step.reserve_stock",
                result="failure",
                error_category=exc.error_category,
                message=execution.error_message,
                details={"step_status": step.status, "idempotency_key": step.idempotency_key},
            )
            db.commit()
            return False

    # External reservation ACTUALLY succeeded (or reconciled as committed) -> confirm canonical state!
    locked_bal = db.execute(
        select(InventoryBalance)
        .where(
            InventoryBalance.organization_id == ctx.organization_id,
            InventoryBalance.product_id == product.id,
            InventoryBalance.location_id == balance.location_id,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if reservation is not None:
        reservation.status = "confirmed"
        reservation.external_reservation_ref = ext_ref
    if locked_bal is not None:
        db.add(
            StockMovement(
                organization_id=ctx.organization_id,
                product_id=locked_bal.product_id,
                location_id=locked_bal.location_id,
                movement_type="reservation",
                quantity_delta=-qty_to_reserve,
                reference_type="workflow_execution",
                reference_id=str(execution.id),
                schema_version=CANONICAL_SCHEMA_VERSION,
            )
        )

    step.status = "completed"
    step.external_operation_ref = ext_ref
    step.error_category = None
    step.error_message = None
    step.completed_at = utcnow()
    step.output_payload = {
        "reserved_qty": float(qty_to_reserve),
        "shortage_qty": float(shortage_qty),
        "external_reservation_ref": ext_ref,
        "recovered_via_reconciliation": reconciled_existing,
    }
    cfg = dict(execution.context_payload)
    cfg["reserved_qty"] = float(qty_to_reserve)
    cfg["shortage_qty"] = float(shortage_qty)
    cfg["shortage_sku"] = first_line.sku
    cfg["shortage_unit_cost"] = float(product.unit_cost if product else first_line.unit_price)
    cfg["external_reservation_ref"] = ext_ref
    execution.context_payload = cfg
    execution.checkpoint_step_index = 2
    execution.status = "running"
    execution.error_message = None

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=inv_conn_id,
        workflow_execution_id=execution.id,
        correlation_id=execution.correlation_id,
        operation="workflow.step.reserve_stock",
        result="success",
        message=f"Confirmed external stock reservation '{ext_ref}' (reconciled={reconciled_existing}).",
        details=step.output_payload,
    )
    db.commit()
    return True


def _run_shortage_and_approval_gate(
    db: Session, ctx: TenantContext, execution: WorkflowExecution
) -> None:
    cfg = execution.context_payload
    shortage_qty = Decimal(str(cfg.get("shortage_qty", 0)))
    step2 = _get_step(db, execution.id, 2)
    step3 = _get_step(db, execution.id, 3)

    if shortage_qty <= 0:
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
        db.commit()
        return

    # Create Purchase Request for shortage
    unit_cost = Decimal(str(cfg.get("shortage_unit_cost", 0)))
    pr_num = f"PR-{execution.id.hex[:8].upper()}"
    pr = PurchaseRequest(
        organization_id=ctx.organization_id,
        sales_order_id=uuid.UUID(cfg["sales_order_id"]),
        vendor_id=uuid.UUID(cfg["vendor_id"]) if cfg.get("vendor_id") else None,
        request_number=pr_num,
        status="pending_approval",
        total_estimated_amount=shortage_qty * unit_cost,
        currency="USD",
        schema_version=CANONICAL_SCHEMA_VERSION,
    )
    db.add(pr)
    db.flush()
    db.add(
        PurchaseRequestLine(
            organization_id=ctx.organization_id,
            purchase_request_id=pr.id,
            sku=cfg["shortage_sku"],
            quantity=shortage_qty,
            estimated_unit_cost=unit_cost,
            schema_version=CANONICAL_SCHEMA_VERSION,
        )
    )
    step2.status = "completed"
    step2.started_at = utcnow()
    step2.completed_at = utcnow()
    step2.output_payload = {
        "purchase_request_id": str(pr.id),
        "request_number": pr_num,
        "shortage_qty": float(shortage_qty),
    }

    # Pause at Step 3: Approval Gate!
    step3.status = "awaiting_approval"
    step3.started_at = utcnow()
    step3.timeout_at = utcnow() + timedelta(hours=24)

    cfg = dict(execution.context_payload)
    cfg["purchase_request_id"] = str(pr.id)
    cfg["purchase_request_number"] = pr_num
    execution.context_payload = cfg
    execution.checkpoint_step_index = 3
    execution.status = "awaiting_approval"

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        workflow_execution_id=execution.id,
        correlation_id=execution.correlation_id,
        operation="workflow.approval_gate.paused",
        result="pending",
        message=f"Purchase request {pr_num} created for shortage of {shortage_qty}; awaiting approval.",
        details={"purchase_request_id": str(pr.id), "shortage_qty": float(shortage_qty)},
    )
    db.commit()


def _run_submit_purchase_order_step(
    db: Session,
    ctx: TenantContext,
    execution: WorkflowExecution,
    *,
    reconcile_first: bool = False,
) -> None:
    cfg = execution.context_payload
    step4 = _get_step(db, execution.id, 4)
    proc_conn_id = uuid.UUID(cfg["procurement_connection_id"])
    pr = db.get(PurchaseRequest, uuid.UUID(cfg["purchase_request_id"]))
    assert pr is not None

    step4.status = "running"
    step4.attempt_count += 1
    step4.external_connection_id = proc_conn_id
    step4.started_at = step4.started_at or utcnow()
    db.flush()

    ext_po_id: str | None = None
    reconciled_existing = False
    if reconcile_first:
        try:
            probe = execute_connection_request(
                db,
                ctx,
                proc_conn_id,
                ExecuteRequestInput(
                    resource_name=cfg["purchase_order_reconcile_resource_name"],
                    path_params={"ext_id": step4.idempotency_key},
                ),
            )
            if isinstance(probe.data, dict) and probe.data.get("ext_id"):
                ext_po_id = str(probe.data["ext_id"])
                reconciled_existing = True
        except RCHError:
            reconciled_existing = False

    if not reconciled_existing:
        try:
            res = execute_connection_request(
                db,
                ctx,
                proc_conn_id,
                ExecuteRequestInput(
                    resource_name=cfg["purchase_order_resource_name"],
                    json_body={
                        "vendor_ext_id": str(cfg.get("vendor_id") or "VENDOR-DEFAULT"),
                        "reference_number": pr.request_number,
                        "sku": cfg["shortage_sku"],
                        "quantity": cfg["shortage_qty"],
                    },
                    idempotency_key=step4.idempotency_key,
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
            step4.error_category = exc.error_category
            step4.error_message = exc.message
            if is_uncertain:
                step4.status = "uncertain_outcome"
                execution.status = "uncertain_outcome"
                execution.error_message = "External PO write outcome is uncertain; reconcile before retrying."
            else:
                step4.status = "failed"
                execution.status = "failed"
                execution.error_message = f"External PO submission failed: {exc.message}"
            record_audit_event(
                db,
                organization_id=ctx.organization_id,
                actor_user_id=ctx.user_id,
                connection_id=proc_conn_id,
                workflow_execution_id=execution.id,
                correlation_id=execution.correlation_id,
                operation="workflow.step.submit_po",
                result="failure",
                error_category=exc.error_category,
                message=execution.error_message,
            )
            db.commit()
            return

    po_ref = PurchaseOrderReference(
        organization_id=ctx.organization_id,
        purchase_request_id=pr.id,
        vendor_id=pr.vendor_id,
        po_number=f"PO-{execution.id.hex[:8].upper()}",
        external_po_id=ext_po_id,
        status="submitted",
        schema_version=CANONICAL_SCHEMA_VERSION,
    )
    db.add(po_ref)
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
    execution.status = "completed"
    execution.checkpoint_step_index = 5
    execution.completed_at = utcnow()
    execution.error_message = None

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
    execution = db.execute(
        select(WorkflowExecution).where(
            WorkflowExecution.id == execution_id,
            WorkflowExecution.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if execution is None:
        raise NotFoundError("WorkflowExecution", execution_id)
    if execution.status != "awaiting_approval":
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="workflow_not_awaiting_approval",
            message=f"Workflow is in state '{execution.status}', not 'awaiting_approval'.",
        )

    step3 = _get_step(db, execution.id, 3)
    pr_id = execution.context_payload.get("purchase_request_id")
    pr = db.get(PurchaseRequest, uuid.UUID(pr_id)) if pr_id else None

    if payload.decision == "reject":
        step3.status = "failed"
        step3.approved_by_user_id = ctx.user_id
        step3.approved_at = utcnow()
        step3.error_message = payload.notes or "Procurement rejected by approver."
        if pr is not None:
            pr.status = "rejected"
        execution.status = "rejected"
        execution.completed_at = utcnow()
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

    # Approved!
    step3.status = "completed"
    step3.approved_by_user_id = ctx.user_id
    step3.approved_at = utcnow()
    step3.completed_at = utcnow()
    step3.output_payload = {"decision": "approve", "notes": payload.notes}
    if pr is not None:
        pr.status = "approved"
        pr.approved_by_user_id = ctx.user_id
        pr.approved_at = utcnow()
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
    execution = db.execute(
        select(WorkflowExecution).where(
            WorkflowExecution.id == execution_id,
            WorkflowExecution.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if execution is None:
        raise NotFoundError("WorkflowExecution", execution_id)

    comp_state = (execution.context_payload or {}).get("compensation_state")
    if execution.status == "compensated" and comp_state == "completed":
        return _serialize_execution(db, execution)
    if comp_state in ("pending", "uncertain", "external_released", "needs_human_intervention") and (
        execution.status in ("uncertain_outcome", "needs_human_intervention", "running", "awaiting_approval")
    ):
        return compensate_workflow(db, ctx, execution_id)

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


def compensate_workflow(
    db: Session, ctx: TenantContext, execution_id: uuid.UUID
) -> WorkflowExecutionResponse:
    """Execute 3-stage idempotent compensating release for a workflow's stock reservation.

    Stage 1 (short TX): Lock WorkflowExecution & Reservation, validate state/capability,
                        and persist compensation intent before releasing DB locks.
    Stage 2 (no locks): Execute external DELETE outside DB row locks (skipped if already
                        confirmed released in a prior attempt).
    Stage 3 (short TX): Lock WorkflowExecution, Reservation, and InventoryBalance in
                        deterministic order; restore reserved_qty & available_qty exactly
                        once, insert exactly one release StockMovement, and mark compensated.
    """
    # ------------------------------------------------------------------
    # Stage 1 — Claim compensation (serialize concurrent in-flight callers)
    # ------------------------------------------------------------------
    needs_recovery_lookup = False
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

        comp_state = cfg.get("compensation_state")
        if comp_state == "pending":
            started_raw = cfg.get("compensation_started_at")
            is_fresh = False
            if started_raw:
                try:
                    started_dt = datetime.fromisoformat(started_raw)
                    is_fresh = (utcnow() - started_dt).total_seconds() < 30.0
                except ValueError:
                    is_fresh = False
            if is_fresh:
                db.commit()
                time.sleep(0.05)
                continue
            needs_recovery_lookup = True
        elif comp_state in ("uncertain", "needs_human_intervention") and not cfg.get("external_released_at"):
            needs_recovery_lookup = True
        break
    else:
        raise RCHError(
            status_code=409,
            error_category="conflict",
            code="compensation_in_progress",
            message="Compensation is currently in progress for this workflow execution.",
        )

    res_id_str = cfg.get("reservation_id")
    ext_res_ref = cfg.get("external_reservation_ref")
    if not res_id_str and not ext_res_ref:
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="nothing_to_compensate",
            message="No confirmed external reservation exists to compensate.",
        )
    if not res_id_str:
        raise RCHError(
            status_code=404,
            error_category="not_found",
            code="reservation_not_found",
            message="Reservation record reference is missing from workflow context.",
        )

    reservation = db.execute(
        select(Reservation)
        .where(
            Reservation.id == uuid.UUID(res_id_str),
            Reservation.organization_id == ctx.organization_id,
            Reservation.sales_order_id == uuid.UUID(cfg["sales_order_id"]),
        )
        .with_for_update()
    ).scalar_one_or_none()
    if reservation is None:
        raise RCHError(
            status_code=404,
            error_category="not_found",
            code="reservation_not_found",
            message=f"Reservation '{res_id_str}' was not found for this workflow execution.",
        )

    if reservation.status == "released":
        # Already released; ensure execution reflects compensated idempotently if movement exists
        existing_rel = db.execute(
            select(StockMovement).where(
                StockMovement.organization_id == ctx.organization_id,
                StockMovement.movement_type == "release",
                StockMovement.reference_type == "reservation",
                StockMovement.reference_id == str(reservation.id),
            )
        ).scalar_one_or_none()
        if existing_rel is not None or execution.status == "compensated":
            step1 = _get_step(db, execution.id, 1)
            step1.status = "compensated"
            execution.status = "compensated"
            execution.completed_at = execution.completed_at or utcnow()
            cfg["compensation_state"] = "completed"
            execution.context_payload = cfg
            db.commit()
            return _serialize_execution(db, execution)
        raise RCHError(
            status_code=409,
            error_category="validation_error",
            code="invalid_reservation_state",
            message="Reservation is already marked 'released' without a release StockMovement; investigation required.",
        )

    if reservation.status == "failed":
        raise RCHError(
            status_code=409,
            error_category="validation_error",
            code="invalid_reservation_state",
            message="Cannot compensate a reservation in 'failed' state; local hold was already released.",
        )

    if reservation.status == "pending" or (reservation.status == "uncertain" and not ext_res_ref):
        raise RCHError(
            status_code=409,
            error_category="validation_error",
            code="reconciliation_required",
            message=(
                f"Cannot compensate reservation in '{reservation.status}' state without a confirmed "
                "external reservation reference. Reconcile the reservation step first."
            ),
        )

    if not ext_res_ref:
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="nothing_to_compensate",
            message="No confirmed external reservation exists to compensate.",
        )

    inv_conn_id = uuid.UUID(cfg["inventory_connection_id"])
    conn = db.get(IntegrationConnection, inv_conn_id)
    assert conn is not None
    manifest = db.get(ConnectorManifest, conn.connector_manifest_id)
    assert manifest is not None

    supports_comp = bool(
        (manifest.read_write_capabilities.get("reservations") or {}).get("compensate", False)
    )
    if not supports_comp:
        cfg["compensation_state"] = "needs_human_intervention"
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

    already_external_released = cfg.get("compensation_state") == "external_released" or bool(
        cfg.get("external_released_at")
    )
    if already_external_released:
        needs_recovery_lookup = False

    reconcile_res_name = cfg.get("reservation_reconcile_resource_name")
    lookup_supported = False
    if needs_recovery_lookup:
        defn = get_active_definition_or_400(db, ctx.organization_id, conn.id)
        reconcile_resource = next(
            (
                r
                for r in (defn.resources or [])
                if r.get("name") == reconcile_res_name and str(r.get("method", "")).upper() == "GET"
            ),
            None,
        )
        supports_read = bool((manifest.read_write_capabilities.get("reservations") or {}).get("read", False))
        lookup_supported = bool(reconcile_resource is not None and supports_read and ext_res_ref)
        if not lookup_supported:
            cfg["compensation_state"] = "needs_human_intervention"
            execution.context_payload = cfg
            execution.status = "needs_human_intervention"
            execution.error_message = (
                "Stale or uncertain compensation requires provider reservation lookup, "
                "which is unavailable for this connection; human intervention required."
            )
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
        record_audit_event(
            db,
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            connection_id=inv_conn_id,
            workflow_execution_id=execution.id,
            correlation_id=execution.correlation_id,
            operation="workflow.compensate.recovery",
            result="success",
            message=f"Starting provider lookup recovery for reservation '{ext_res_ref}'.",
        )

    comp_idem_key = cfg.get("compensation_idempotency_key") or f"{execution.idempotency_key}:compensate:{reservation.id}"
    if not already_external_released:
        cfg["compensation_state"] = "pending"
        cfg["compensation_idempotency_key"] = comp_idem_key
        cfg["compensation_started_at"] = utcnow().isoformat()
        execution.context_payload = cfg
    # Commit Stage 1 so all DB row locks are released BEFORE any external HTTP call
    db.commit()

    # ------------------------------------------------------------------
    # Stage 1.5 — Provider Lookup Probe (when recovering stale/uncertain claim)
    # ------------------------------------------------------------------
    if needs_recovery_lookup and not already_external_released:
        lookup_confirmed_absent = False
        try:
            probe = execute_connection_request(
                db,
                ctx,
                inv_conn_id,
                ExecuteRequestInput(
                    resource_name=reconcile_res_name,
                    path_params={"ext_id": ext_res_ref},
                ),
            )
            probe_status = (
                str(probe.data.get("status", "")).lower() if isinstance(probe.data, dict) else ""
            )
            if probe_status in ("released", "cancelled", "canceled", "deleted"):
                lookup_confirmed_absent = True
            else:
                record_audit_event(
                    db,
                    organization_id=ctx.organization_id,
                    actor_user_id=ctx.user_id,
                    connection_id=inv_conn_id,
                    workflow_execution_id=execution.id,
                    correlation_id=execution.correlation_id,
                    operation="workflow.compensate.recovery",
                    result="success",
                    message=f"Provider lookup confirmed reservation '{ext_res_ref}' still exists; retrying DELETE.",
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
                        Reservation.id == uuid.UUID(res_id_str),
                        Reservation.organization_id == ctx.organization_id,
                    )
                    .with_for_update()
                ).scalar_one()
                err_cfg = dict(locked_exec.context_payload or {})
                err_cfg["compensation_state"] = "uncertain"
                locked_exec.context_payload = err_cfg
                locked_exec.status = "uncertain_outcome"
                locked_exec.error_message = (
                    f"Compensation recovery lookup failed ({exc.code}); local inventory hold preserved."
                )
                locked_res.status = "uncertain"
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
                    message=locked_exec.error_message,
                )
                db.commit()
                raise

        if lookup_confirmed_absent:
            locked_exec = db.execute(
                select(WorkflowExecution)
                .where(
                    WorkflowExecution.id == execution_id,
                    WorkflowExecution.organization_id == ctx.organization_id,
                )
                .with_for_update()
            ).scalar_one()
            rec_cfg = dict(locked_exec.context_payload or {})
            rec_cfg["compensation_state"] = "external_released"
            rec_cfg["external_released_at"] = utcnow().isoformat()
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
                message=f"Provider lookup confirmed reservation '{ext_res_ref}' is absent/released; skipping duplicate DELETE.",
            )
            db.commit()
            already_external_released = True

    # ------------------------------------------------------------------
    # Stage 2 — External release (outside DB row locks)
    # ------------------------------------------------------------------
    if not already_external_released:
        try:
            execute_connection_request(
                db,
                ctx,
                inv_conn_id,
                ExecuteRequestInput(
                    resource_name=cfg["reservation_delete_resource_name"],
                    path_params={"ext_id": ext_res_ref},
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
                    Reservation.id == uuid.UUID(res_id_str),
                    Reservation.organization_id == ctx.organization_id,
                )
                .with_for_update()
            ).scalar_one()
            err_cfg = dict(locked_exec.context_payload or {})
            if is_uncertain:
                err_cfg["compensation_state"] = "uncertain"
                locked_exec.status = "uncertain_outcome"
                locked_exec.error_message = (
                    "External reservation release ended with an uncertain outcome; "
                    "local inventory hold preserved pending reconciliation."
                )
                locked_res.status = "uncertain"
            else:
                err_cfg["compensation_state"] = "failed"
                locked_exec.status = "needs_human_intervention"
                locked_exec.error_message = f"External reservation release failed: {exc.message}"
            locked_exec.context_payload = err_cfg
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
                message=locked_exec.error_message,
                details={"compensation_state": err_cfg["compensation_state"], "idempotency_key": comp_idem_key},
            )
            db.commit()
            raise

        # Persist external_released durably before Stage 3 so a Stage 3 failure never re-fires DELETE
        locked_exec = db.execute(
            select(WorkflowExecution)
            .where(
                WorkflowExecution.id == execution_id,
                WorkflowExecution.organization_id == ctx.organization_id,
            )
            .with_for_update()
        ).scalar_one()
        stage2_cfg = dict(locked_exec.context_payload or {})
        stage2_cfg["compensation_state"] = "external_released"
        stage2_cfg["external_released_at"] = utcnow().isoformat()
        locked_exec.context_payload = stage2_cfg
        db.commit()

    # ------------------------------------------------------------------
    # Stage 3 — Local finalization (atomic transaction, deterministic locks)
    # ------------------------------------------------------------------
    execution = db.execute(
        select(WorkflowExecution)
        .where(
            WorkflowExecution.id == execution_id,
            WorkflowExecution.organization_id == ctx.organization_id,
        )
        .with_for_update()
    ).scalar_one()
    final_cfg = dict(execution.context_payload or {})
    if execution.status == "compensated" and final_cfg.get("compensation_state") == "completed":
        db.commit()
        return _serialize_execution(db, execution)

    reservation = db.execute(
        select(Reservation)
        .where(
            Reservation.id == uuid.UUID(res_id_str),
            Reservation.organization_id == ctx.organization_id,
        )
        .with_for_update()
    ).scalar_one()

    balance = db.execute(
        select(InventoryBalance)
        .where(
            InventoryBalance.organization_id == ctx.organization_id,
            InventoryBalance.product_id == reservation.product_id,
            InventoryBalance.location_id == reservation.location_id,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if balance is None:
        final_cfg["compensation_state"] = "needs_human_intervention"
        execution.context_payload = final_cfg
        execution.status = "needs_human_intervention"
        execution.error_message = (
            f"InventoryBalance missing for product '{reservation.product_id}' at location "
            f"'{reservation.location_id}' during compensation."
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
            error_category="inventory_reconciliation_error",
            message=execution.error_message,
        )
        db.commit()
        raise RCHError(
            status_code=409,
            error_category="inventory_reconciliation_error",
            code="inventory_balance_missing",
            message=execution.error_message,
        )

    existing_movement = db.execute(
        select(StockMovement).where(
            StockMovement.organization_id == ctx.organization_id,
            StockMovement.movement_type == "release",
            StockMovement.reference_type == "reservation",
            StockMovement.reference_id == str(reservation.id),
        )
    ).scalar_one_or_none()

    if existing_movement is None and reservation.status != "released":
        if balance.reserved_qty < reservation.quantity:
            final_cfg["compensation_state"] = "needs_human_intervention"
            execution.context_payload = final_cfg
            execution.status = "needs_human_intervention"
            execution.error_message = (
                f"Inventory accounting inconsistency: cannot release {reservation.quantity} units "
                f"when InventoryBalance.reserved_qty is {balance.reserved_qty}."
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
                error_category="inventory_reconciliation_error",
                message=execution.error_message,
            )
            db.commit()
            raise RCHError(
                status_code=409,
                error_category="inventory_reconciliation_error",
                code="inventory_reserved_qty_underflow",
                message=execution.error_message,
            )

        new_reserved = balance.reserved_qty - reservation.quantity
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
        db.add(
            StockMovement(
                organization_id=ctx.organization_id,
                product_id=balance.product_id,
                location_id=balance.location_id,
                movement_type="release",
                quantity_delta=reservation.quantity,
                reference_type="reservation",
                reference_id=str(reservation.id),
                schema_version=CANONICAL_SCHEMA_VERSION,
            )
        )

    reservation.status = "released"
    step1 = _get_step(db, execution.id, 1)
    step1.status = "compensated"
    execution.status = "compensated"
    execution.completed_at = utcnow()
    execution.error_message = None
    final_cfg["compensation_state"] = "completed"
    final_cfg["compensation_completed_at"] = utcnow().isoformat()
    execution.context_payload = final_cfg

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=inv_conn_id,
        workflow_execution_id=execution.id,
        correlation_id=execution.correlation_id,
        operation="workflow.compensate",
        result="success",
        message=f"Compensated external reservation '{ext_res_ref}' and restored {reservation.quantity} units.",
        details={"reservation_id": str(reservation.id), "released_qty": float(reservation.quantity)},
    )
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
