from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import (
    ADMIN_ROLES,
    APPROVER_ROLES,
    OPERATOR_ROLES,
    TenantContext,
    get_tenant_context,
    require_roles,
)
from app.modules.mapping_engine import service
from app.modules.mapping_engine.schemas import (
    CreateFieldMappingRequest,
    FieldMappingHistoryResponse,
    FieldMappingResponse,
    ReviewMappingRequest,
    SuggestMappingRequest,
    SuggestMappingResponse,
    TestMappingRequest,
    TestMappingResponse,
)

router = APIRouter(tags=["Mapping Engine"])


@router.post("/api/v1/mappings/suggest", response_model=SuggestMappingResponse)
def suggest_field_mappings(
    payload: SuggestMappingRequest,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> SuggestMappingResponse:
    return service.suggest_mappings(db, ctx, payload)


@router.post(
    "/api/v1/mappings",
    response_model=FieldMappingResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_field_mapping(
    payload: CreateFieldMappingRequest,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> FieldMappingResponse:
    return service.create_mapping(db, ctx, payload)


@router.get("/api/v1/mappings", response_model=list[FieldMappingResponse])
def list_field_mappings(
    connection_id: uuid.UUID | None = Query(default=None),
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[FieldMappingResponse]:
    return service.list_mappings(db, ctx, connection_id=connection_id)


@router.post("/api/v1/mappings/{mapping_id}/test", response_model=TestMappingResponse)
def test_field_mapping(
    mapping_id: uuid.UUID,
    payload: TestMappingRequest,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> TestMappingResponse:
    return service.test_mapping(db, ctx, mapping_id, payload)


@router.post("/api/v1/mappings/{mapping_id}/review", response_model=FieldMappingResponse)
def review_field_mapping(
    mapping_id: uuid.UUID,
    payload: ReviewMappingRequest | None = None,
    ctx: TenantContext = Depends(require_roles(*APPROVER_ROLES)),
    db: Session = Depends(get_db),
) -> FieldMappingResponse:
    return service.review_mapping(db, ctx, mapping_id, payload or ReviewMappingRequest())


@router.post("/api/v1/mappings/{mapping_id}/activate", response_model=FieldMappingResponse)
def activate_field_mapping(
    mapping_id: uuid.UUID,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> FieldMappingResponse:
    return service.activate_mapping(db, ctx, mapping_id)


@router.post("/api/v1/mappings/{mapping_id}/deactivate", response_model=FieldMappingResponse)
def deactivate_field_mapping(
    mapping_id: uuid.UUID,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> FieldMappingResponse:
    return service.deactivate_mapping(db, ctx, mapping_id)


@router.get(
    "/api/v1/mappings/{mapping_id}/history",
    response_model=list[FieldMappingHistoryResponse],
)
def get_mapping_history(
    mapping_id: uuid.UUID,
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[FieldMappingHistoryResponse]:
    return service.list_mapping_history(db, ctx, mapping_id)
