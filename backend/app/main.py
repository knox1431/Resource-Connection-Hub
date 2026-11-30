from __future__ import annotations

from typing import Any

from fastapi import Depends, FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db
from app.core.errors import register_exception_handlers
from app.core.messaging import check_rabbitmq_health, check_redis_health
from app.core.security import TenantContext, get_tenant_context
from app.core.telemetry import CorrelationIdMiddleware, configure_logging, configure_telemetry
from app.modules.audit.models import AuditEvent
from app.modules.audit.router import router as audit_router
from app.modules.auth_manager.router import router as auth_manager_router
from app.modules.capability_discovery.router import router as capability_discovery_router
from app.modules.canonical_model.router import router as canonical_model_router
from app.modules.connector_registry.models import ConnectorManifest
from app.modules.connector_registry.router import router as connector_registry_router
from app.modules.governance.router import router as governance_router
from app.modules.identity.models import Membership, Organization
from app.modules.identity.router import router as identity_router
from app.modules.identity_resolution.router import router as identity_resolution_router
from app.modules.integration_engine.models import IntegrationConnection
from app.modules.integration_engine.router import router as integration_engine_router
from app.modules.mapping_engine.router import router as mapping_engine_router
from app.modules.ownership.models import OwnershipConflict
from app.modules.ownership.router import router as ownership_router
from app.modules.super_admin.router import router as super_admin_router
from app.modules.sync_engine.models import SyncEvent, SyncRun
from app.modules.sync_engine.router import router as sync_engine_router
from app.modules.telegram.router import router as telegram_router
from app.modules.workflow_engine.models import WorkflowExecution
from app.modules.workflow_engine.router import router as workflow_engine_router


def create_app() -> FastAPI:
    configure_logging()
    configure_telemetry()
    settings = get_settings()

    app = FastAPI(
        title="Resource Coordination Hub (RCH) API",
        version="0.1.0",
        description=(
            "Vendor-neutral integration and business-process coordination platform. "
            "All operational endpoints are tenant-scoped and contract-validated."
        ),
        openapi_url="/openapi.json",
        docs_url="/docs",
    )

    app.add_middleware(CorrelationIdMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Correlation-ID"],
    )

    register_exception_handlers(app)

    @app.get("/health", tags=["System"], responses={503: {"description": "Dependency unavailable"}})
    def health(response: Response, db: Session = Depends(get_db)) -> dict[str, Any]:
        db_ok = True
        try:
            db.execute(text("SELECT 1"))
        except Exception:
            db_ok = False

        redis_ok, _ = check_redis_health()
        rabbit_ok, _ = check_rabbitmq_health()
        services = {"postgres": db_ok, "redis": redis_ok, "rabbitmq": rabbit_ok}
        healthy = all(services.values())
        if not healthy:
            response.status_code = 503
        return {
            "status": "ok" if healthy else "degraded",
            "services": {name: {"ok": ok, "detail": "ok" if ok else "unavailable"}
                         for name, ok in services.items()},
        }

    @app.get("/api/v1/overview", tags=["Overview"])
    def overview(
        ctx: TenantContext = Depends(get_tenant_context),
        db: Session = Depends(get_db),
    ) -> dict[str, Any]:
        org = db.get(Organization, ctx.organization_id)
        member_count = db.execute(
            select(func.count())
            .select_from(Membership)
            .where(Membership.organization_id == ctx.organization_id, Membership.is_active.is_(True))
        ).scalar_one()
        audit_total = db.execute(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.organization_id == ctx.organization_id)
        ).scalar_one()
        audit_failures = db.execute(
            select(func.count())
            .select_from(AuditEvent)
            .where(
                AuditEvent.organization_id == ctx.organization_id,
                AuditEvent.result == "failure",
            )
        ).scalar_one()
        active_manifests = db.execute(
            select(func.count())
            .select_from(ConnectorManifest)
            .where(
                ConnectorManifest.organization_id == ctx.organization_id,
                ConnectorManifest.status == "active",
            )
        ).scalar_one()
        connections_total = db.execute(
            select(func.count())
            .select_from(IntegrationConnection)
            .where(IntegrationConnection.organization_id == ctx.organization_id)
        ).scalar_one()
        sync_runs_total = db.execute(
            select(func.count())
            .select_from(SyncRun)
            .where(SyncRun.organization_id == ctx.organization_id)
        ).scalar_one()
        dead_letter_events = db.execute(
            select(func.count())
            .select_from(SyncEvent)
            .where(
                SyncEvent.organization_id == ctx.organization_id,
                SyncEvent.status == "dead_lettered",
            )
        ).scalar_one()
        open_conflicts = db.execute(
            select(func.count())
            .select_from(OwnershipConflict)
            .where(
                OwnershipConflict.organization_id == ctx.organization_id,
                OwnershipConflict.status == "open",
            )
        ).scalar_one()
        workflows_total = db.execute(
            select(func.count())
            .select_from(WorkflowExecution)
            .where(WorkflowExecution.organization_id == ctx.organization_id)
        ).scalar_one()
        workflows_awaiting_approval = db.execute(
            select(func.count())
            .select_from(WorkflowExecution)
            .where(
                WorkflowExecution.organization_id == ctx.organization_id,
                WorkflowExecution.status == "awaiting_approval",
            )
        ).scalar_one()
        redis_ok, _ = check_redis_health()
        rabbit_ok, _ = check_rabbitmq_health()
        return {
            "organization": {
                "id": str(org.id) if org else str(ctx.organization_id),
                "name": org.name if org else "",
                "slug": org.slug if org else "",
                "role": ctx.role.value,
            },
            "metrics": {
                "active_members": member_count,
                "active_connector_manifests": active_manifests,
                "connections_total": connections_total,
                "sync_runs_total": sync_runs_total,
                "dead_letter_events": dead_letter_events,
                "open_conflicts": open_conflicts,
                "workflows_total": workflows_total,
                "workflows_awaiting_approval": workflows_awaiting_approval,
                "audit_events_total": audit_total,
                "audit_failures_total": audit_failures,
            },
            "infrastructure": {
                "postgres": True,
                "redis": redis_ok,
                "rabbitmq": rabbit_ok,
            },
        }

    app.include_router(identity_router)
    app.include_router(audit_router)
    app.include_router(connector_registry_router)
    app.include_router(integration_engine_router)
    app.include_router(auth_manager_router)
    app.include_router(capability_discovery_router)
    app.include_router(canonical_model_router)
    app.include_router(identity_resolution_router)
    app.include_router(governance_router)
    app.include_router(mapping_engine_router)
    app.include_router(sync_engine_router)
    app.include_router(ownership_router)
    app.include_router(workflow_engine_router)
    app.include_router(telegram_router)
    app.include_router(super_admin_router)

    FastAPIInstrumentor.instrument_app(app)
    return app


app = create_app()
