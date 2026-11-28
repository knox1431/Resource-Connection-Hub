"""FastAPI router for manual identity ambiguity resolution (Phase 5D.3)."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import OPERATOR_ROLES, TenantContext, get_tenant_context, require_roles
from app.modules.identity_resolution import manual_service
from app.modules.identity_resolution.schemas import (
    IdentityAmbiguityListResponse,
    ResolveAmbiguityRequest,
    ResolveAmbiguityResponse,
)

router = APIRouter(tags=["Identity Resolution"])


@router.get("/api/v1/identity-resolution/ambiguities", response_model=IdentityAmbiguityListResponse)
def list_ambiguities(
    status_filter: str | None = Query(default=None, alias="status"),
    entity_type: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> IdentityAmbiguityListResponse:
    return manual_service.list_identity_ambiguities(
        db,
        ctx,
        status_filter=status_filter,
        entity_type_filter=entity_type,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/api/v1/identity-resolution/ambiguities/{ambiguity_id}/resolve",
    response_model=ResolveAmbiguityResponse,
)
def resolve_ambiguity(
    ambiguity_id: uuid.UUID,
    payload: ResolveAmbiguityRequest,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> ResolveAmbiguityResponse:
    return manual_service.resolve_identity_ambiguity(db, ctx, ambiguity_id, payload)
