from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TimestampMixin, UUIDPrimaryKeyMixin, utcnow


class WorkflowDefinition(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Canonical WorkflowDefinition entity with versioned step specifications."""

    __tablename__ = "workflow_definitions"
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "workflow_key", "version", name="uq_wf_def_org_key_ver"
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    workflow_key: Mapped[str] = mapped_column(String(120), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    default_timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=300)
    steps_schema: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)


class WorkflowExecution(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Canonical WorkflowExecution entity with durable checkpoints and idempotency."""

    __tablename__ = "workflow_executions"
    __table_args__ = (
        UniqueConstraint("organization_id", "idempotency_key", name="uq_wf_exec_org_idem"),
        Index("ix_wf_exec_org_status", "organization_id", "status"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    workflow_definition_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workflow_definitions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    workflow_key: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(
        String(40), nullable=False, default="running"
    )  # running | awaiting_approval | completed | failed | uncertain_outcome | needs_human_intervention | compensated | rejected
    idempotency_key: Mapped[str] = mapped_column(String(256), nullable=False)
    checkpoint_step_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    context_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    correlation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class WorkflowStepExecution(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Canonical WorkflowStepExecution entity capturing per-step idempotency, approvals, and external refs."""

    __tablename__ = "workflow_step_executions"
    __table_args__ = (
        UniqueConstraint("workflow_execution_id", "step_index", name="uq_wf_step_exec_idx"),
        Index("ix_wf_step_org_exec", "organization_id", "workflow_execution_id"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    workflow_execution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workflow_executions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    step_index: Mapped[int] = mapped_column(Integer, nullable=False)
    step_name: Mapped[str] = mapped_column(String(120), nullable=False)
    step_type: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="pending")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    idempotency_key: Mapped[str] = mapped_column(String(256), nullable=False)
    external_connection_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    external_operation_ref: Mapped[str | None] = mapped_column(String(256), nullable=True)
    input_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    output_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    error_category: Mapped[str | None] = mapped_column(String(80), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    timeout_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
