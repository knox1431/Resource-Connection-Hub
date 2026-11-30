from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class StartOrderToProcurementRequest(BaseModel):
    sales_order_id: uuid.UUID
    inventory_connection_id: uuid.UUID
    procurement_connection_id: uuid.UUID
    location_id: uuid.UUID | None = None
    vendor_id: uuid.UUID | None = None
    approver_user_id: uuid.UUID | None = None
    reservation_resource_name: str = "create_reservation"
    reservation_reconcile_resource_name: str = "get_reservation"
    reservation_delete_resource_name: str = "delete_reservation"
    purchase_order_resource_name: str = "create_purchase_order"
    purchase_order_reconcile_resource_name: str = "get_purchase_order"
    idempotency_key: str | None = None


class ApproveWorkflowRequest(BaseModel):
    decision: str = Field(pattern=r"^(approve|reject)$")
    notes: str | None = None


class WorkflowStepResponse(BaseModel):
    id: uuid.UUID
    step_index: int
    step_name: str
    step_type: str
    status: str
    attempt_count: int
    max_attempts: int
    idempotency_key: str
    external_connection_id: uuid.UUID | None
    external_operation_ref: str | None
    output_payload: dict[str, Any]
    error_category: str | None
    error_message: str | None
    approved_by_user_id: uuid.UUID | None
    approved_at: datetime | None
    started_at: datetime | None
    completed_at: datetime | None


class WorkflowExecutionResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    workflow_definition_id: uuid.UUID
    workflow_key: str
    status: str
    idempotency_key: str
    checkpoint_step_index: int
    context_payload: dict[str, Any]
    correlation_id: str
    started_at: datetime
    completed_at: datetime | None
    error_message: str | None
    steps: list[WorkflowStepResponse]
