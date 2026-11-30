from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TimestampMixin, UUIDPrimaryKeyMixin


class ConnectorManifest(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Persisted, versioned capability manifest for a connector."""

    __tablename__ = "connector_manifests"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "connector_key",
            "connector_version",
            name="uq_connector_manifest_org_key_ver",
        ),
        Index("ix_connector_manifests_org_key", "organization_id", "connector_key"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    connector_key: Mapped[str] = mapped_column(String(120), nullable=False)
    provider_name: Mapped[str] = mapped_column(String(200), nullable=False)
    product_name: Mapped[str] = mapped_column(String(200), nullable=False)
    product_version: Mapped[str] = mapped_column(String(64), nullable=False)
    connector_version: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    is_test_provider: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    auth_methods: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    supported_resources: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    supported_operations: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    read_write_capabilities: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    pagination_capabilities: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    webhook_capabilities: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    polling_capabilities: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    rate_limit_behavior: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    known_restrictions: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    manifest_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
