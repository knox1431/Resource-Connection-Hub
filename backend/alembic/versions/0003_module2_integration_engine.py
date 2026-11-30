"""Module 2: integration_connections and integration_definitions tables

Revision ID: 0003_module2_integration_engine
Revises: 0002_module1_connector_registry
Create Date: 2026-11-28
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0003_module2_integration_engine"
down_revision: Union[str, None] = "0002_module1_connector_registry"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "integration_connections",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "connector_manifest_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("connector_manifests.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column("auth_method", sa.String(length=64), nullable=False),
        sa.Column("base_url", sa.String(length=1024), nullable=False),
        sa.Column("is_test_provider", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False, server_default="15"),
        sa.Column("max_response_bytes", sa.Integer(), nullable=False, server_default="5242880"),
        sa.Column("rate_limit_rpm", sa.Integer(), nullable=False, server_default="60"),
        sa.Column("max_retries", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("health_status", sa.String(length=32), nullable=False, server_default="unknown"),
        sa.Column("last_health_check_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_message", sa.Text(), nullable=True),
        sa.Column("extra_config", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("organization_id", "name", name="uq_integration_conn_org_name"),
    )
    op.create_index("ix_integration_connections_organization_id", "integration_connections", ["organization_id"])
    op.create_index("ix_integration_connections_connector_manifest_id", "integration_connections", ["connector_manifest_id"])
    op.create_index("ix_integration_conn_org_status", "integration_connections", ["organization_id", "status"])

    op.create_table(
        "integration_definitions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "connection_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("integration_connections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column("base_url", sa.String(length=1024), nullable=False),
        sa.Column("default_headers", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("default_query_params", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("auth_reference", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("resources", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("pagination_rules", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("rate_limit_settings", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("timeout_settings", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("error_mappings", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("openapi_source_checksum", sa.String(length=64), nullable=True),
        sa.Column("is_validated", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("validation_errors", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("connection_id", "version", name="uq_integration_def_conn_ver"),
    )
    op.create_index("ix_integration_definitions_organization_id", "integration_definitions", ["organization_id"])
    op.create_index("ix_integration_definitions_connection_id", "integration_definitions", ["connection_id"])
    op.create_index("ix_integration_def_org_conn", "integration_definitions", ["organization_id", "connection_id"])


def downgrade() -> None:
    op.drop_table("integration_definitions")
    op.drop_table("integration_connections")
