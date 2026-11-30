from __future__ import annotations

from typing import Any
import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.errors import NotFoundError
from app.core.security import OPERATOR_ROLES, TenantContext, get_tenant_context, require_roles
from app.modules.canonical_model import service
from app.modules.canonical_model.schemas import (
    CreateCustomerRequest,
    CreateInventoryLocationRequest,
    CreateProductRequest,
    CreateSalesOrderRequest,
    CreateVendorRequest,
    ExternalRecordLinkResponse,
    UpsertInventoryBalanceRequest,
)
from app.modules.identity_resolution import manual_service as ir_manual_service
from app.modules.identity_resolution.schemas import ManualLinkRequest, UnlinkExternalLinkResponse

router = APIRouter(tags=["Canonical Business Data Model"])


@router.post("/api/v1/canonical/customers", status_code=status.HTTP_201_CREATED)
def create_customer(
    payload: CreateCustomerRequest,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.create_customer(db, ctx, payload)


@router.post("/api/v1/canonical/products", status_code=status.HTTP_201_CREATED)
def create_product(
    payload: CreateProductRequest,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.create_product(db, ctx, payload)


@router.post("/api/v1/canonical/inventory-locations", status_code=status.HTTP_201_CREATED)
def create_location(
    payload: CreateInventoryLocationRequest,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.create_location(db, ctx, payload)


@router.put("/api/v1/canonical/inventory-balances")
def upsert_balance(
    payload: UpsertInventoryBalanceRequest,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.upsert_inventory_balance(db, ctx, payload)


@router.post("/api/v1/canonical/vendors", status_code=status.HTTP_201_CREATED)
def create_vendor(
    payload: CreateVendorRequest,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.create_vendor(db, ctx, payload)


@router.post("/api/v1/canonical/sales-orders", status_code=status.HTTP_201_CREATED)
def create_sales_order(
    payload: CreateSalesOrderRequest,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.create_sales_order(db, ctx, payload)


@router.get("/api/v1/canonical/external-links", response_model=list[ExternalRecordLinkResponse])
def list_external_links(
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[ExternalRecordLinkResponse]:
    return service.list_external_links(db, ctx)


@router.post(
    "/api/v1/canonical/external-links/link",
    response_model=ExternalRecordLinkResponse,
    status_code=status.HTTP_201_CREATED,
)
def manual_link_external_record(
    payload: ManualLinkRequest,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> ExternalRecordLinkResponse:
    return ir_manual_service.manual_link_external_record(db, ctx, payload)


@router.delete(
    "/api/v1/canonical/external-links/{link_id}",
    response_model=UnlinkExternalLinkResponse,
)
def manual_unlink_external_record(
    link_id: uuid.UUID,
    reason: str = Query(..., min_length=3, max_length=1000),
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> UnlinkExternalLinkResponse:
    return ir_manual_service.manual_unlink_external_record(db, ctx, link_id, reason=reason)


@router.get("/api/v1/canonical/{resource_slug}")
def list_canonical(
    resource_slug: str,
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    if resource_slug not in service.ENTITY_MODEL_MAP:
        raise NotFoundError("CanonicalEntityCollection", resource_slug)
    return service.list_canonical_entities(db, ctx, resource_slug)
