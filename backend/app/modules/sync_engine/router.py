from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import (
    ADMIN_ROLES,
    OPERATOR_ROLES,
    TenantContext,
    get_tenant_context,
    require_roles,
)
from app.modules.sync_engine import service
from app.modules.sync_engine.schemas import (
    ConfigureWebhookSecretRequest,
    SyncCheckpointResponse,
    SyncEventResponse,
    SyncRunResponse,
    TriggerSyncRequest,
    WebhookIngestResponse,
)

router = APIRouter(tags=["Synchronization Engine"])


@router.post("/api/v1/connections/{connection_id}/webhook-secret")
def set_webhook_secret(
    connection_id: uuid.UUID,
    payload: ConfigureWebhookSecretRequest,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.configure_webhook_secret(db, ctx, connection_id, payload.webhook_secret)


@router.post("/api/v1/webhooks/{connection_id}", response_model=WebhookIngestResponse)
async def receive_webhook(
    connection_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
) -> WebhookIngestResponse:
    raw = await request.body()
    return service.ingest_webhook(
        db,
        connection_id=connection_id,
        raw_body=raw,
        headers=dict(request.headers),
    )


@router.post(
    "/api/v1/sync/runs",
    response_model=SyncRunResponse,
    status_code=status.HTTP_201_CREATED,
)
def trigger_sync(
    payload: TriggerSyncRequest,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> SyncRunResponse:
    return service.trigger_sync_run(db, ctx, payload)


@router.get("/api/v1/sync/runs", response_model=list[SyncRunResponse])
def get_sync_runs(
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[SyncRunResponse]:
    return service.list_sync_runs(db, ctx)


@router.get("/api/v1/sync/events", response_model=list[SyncEventResponse])
def get_sync_events(
    status_filter: str | None = Query(default=None, alias="status"),
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[SyncEventResponse]:
    return service.list_sync_events(db, ctx, status_filter=status_filter)


@router.post("/api/v1/sync/events/{event_id}/replay", response_model=SyncEventResponse)
def replay_event(
    event_id: uuid.UUID,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> SyncEventResponse:
    return service.replay_sync_event(db, ctx, event_id, process_immediately=True)


@router.post("/api/v1/sync/outbox/dispatch")
def dispatch_outbox(
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    count = service.dispatch_pending_outbox(db, limit=100)
    return {"published": count}


@router.get("/api/v1/sync/checkpoints", response_model=list[SyncCheckpointResponse])
def get_checkpoints(
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[SyncCheckpointResponse]:
    return service.list_checkpoints(db, ctx)
