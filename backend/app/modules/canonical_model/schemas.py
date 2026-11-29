from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class CanonicalPayloadBase(BaseModel):
    model_config = ConfigDict(extra="allow")  # Captures unknown fields explicitly without mutating canonical columns
    extensions: dict[str, Any] = Field(default_factory=dict)
    provenance: dict[str, Any] = Field(default_factory=dict)
    external_connection_id: uuid.UUID | None = None
    external_resource: str | None = None
    external_record_id: str | None = None


class CreateCustomerRequest(CanonicalPayloadBase):
    customer_code: str | None = None
    name: str = Field(min_length=1, max_length=255)
    email: str | None = None
    currency: str = "USD"
    status: str = "active"


class CreateProductRequest(CanonicalPayloadBase):
    sku: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=255)
    unit_cost: Decimal = Decimal("0")
    currency: str = "USD"
    status: str = "active"


class CreateInventoryLocationRequest(CanonicalPayloadBase):
    code: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=255)
    location_type: str = "warehouse"


class UpsertInventoryBalanceRequest(CanonicalPayloadBase):
    product_id: uuid.UUID
    location_id: uuid.UUID
    on_hand_qty: Decimal = Field(ge=0)
    reserved_qty: Decimal = Field(default=Decimal("0"), ge=0)
    available_qty: Decimal | None = Field(default=None, ge=0)


class CreateVendorRequest(CanonicalPayloadBase):
    vendor_code: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=255)
    contact_email: str | None = None
    status: str = "active"


class SalesOrderLineInput(BaseModel):
    line_number: int | None = Field(default=None, ge=1)
    product_id: uuid.UUID | None = None
    sku: str = Field(min_length=1, max_length=120)
    uom: str | None = Field(default=None, max_length=64)
    quantity: Decimal = Field(gt=0)
    unit_price: Decimal = Field(ge=0)


class CreateSalesOrderRequest(CanonicalPayloadBase):
    customer_id: uuid.UUID | None = None
    order_number: str = Field(min_length=1, max_length=120)
    status: str = "confirmed"
    currency: str = "USD"
    lines: list[SalesOrderLineInput] = Field(min_length=1)


class ExternalRecordLinkResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    connection_id: uuid.UUID
    canonical_entity_type: str
    canonical_entity_id: uuid.UUID
    external_resource: str
    external_record_id: str
    provider_reference: str | None
    last_synced_hash: str | None
    last_synced_at: datetime
