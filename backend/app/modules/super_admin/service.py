from __future__ import annotations

import time
import uuid
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import utcnow
from app.core.errors import NotFoundError
from app.core.messaging import (
    check_rabbitmq_health,
    check_redis_health,
    read_process_heartbeats,
)
from app.core.security import PlatformAdminContext
from app.modules.audit.models import AuditEvent
from app.modules.audit.service import record_audit_event
from app.modules.connector_registry.models import ConnectorManifest
from app.modules.identity.models import Membership, Organization
from app.modules.integration_engine.models import IntegrationConnection
from app.modules.sync_engine.models import SyncEvent, SyncRun
from app.modules.workflow_engine.models import WorkflowExecution


def get_live_infrastructure_health(db: Session) -> dict[str, Any]:
    """Check actual API, Postgres, Redis, RabbitMQ, Worker, Scheduler, and Integration health."""
    settings = get_settings()
    now = utcnow()
    services: list[dict[str, Any]] = []

    # 1. API
    services.append(
        {
            "service": "api",
            "status": "healthy",
            "last_checked_at": now,
            "latency_ms": 0.1,
            "detail": f"FastAPI process serving ({settings.rch_env})",
            "instances": [],
        }
    )

    # 2. PostgreSQL
    pg_start = time.perf_counter()
    try:
        db.execute(text("SELECT 1"))
        pg_ms = round((time.perf_counter() - pg_start) * 1000.0, 2)
        services.append(
            {
                "service": "postgresql",
                "status": "healthy",
                "last_checked_at": now,
                "latency_ms": pg_ms,
                "detail": "SELECT 1 succeeded",
                "instances": [],
            }
        )
    except Exception as exc:
        services.append(
            {
                "service": "postgresql",
                "status": "unavailable",
                "last_checked_at": now,
                "latency_ms": None,
                "detail": f"PostgreSQL check failed: {type(exc).__name__}",
                "instances": [],
            }
        )

    # 3. Redis
    r_start = time.perf_counter()
    redis_ok, redis_msg = check_redis_health()
    r_ms = round((time.perf_counter() - r_start) * 1000.0, 2) if redis_ok else None
    services.append(
        {
            "service": "redis",
            "status": "healthy" if redis_ok else "unavailable",
            "last_checked_at": now,
            "latency_ms": r_ms,
            "detail": "PING ok" if redis_ok else f"Redis unavailable: {redis_msg}",
            "instances": [],
        }
    )

    # 4. RabbitMQ
    mq_start = time.perf_counter()
    mq_ok, mq_msg = check_rabbitmq_health()
    mq_ms = round((time.perf_counter() - mq_start) * 1000.0, 2) if mq_ok else None
    services.append(
        {
            "service": "rabbitmq",
            "status": "healthy" if mq_ok else "unavailable",
            "last_checked_at": now,
            "latency_ms": mq_ms,
            "detail": "AMQP connection ok" if mq_ok else f"RabbitMQ unavailable: {mq_msg}",
            "instances": [],
        }
    )

    # 5. Background Workers (Redis TTL heartbeats)
    if not redis_ok:
        services.append(
            {
                "service": "workers",
                "status": "unknown",
                "last_checked_at": now,
                "latency_ms": None,
                "detail": "Cannot read worker heartbeats while Redis is unavailable",
                "instances": [],
            }
        )
    else:
        _, worker_instances = read_process_heartbeats("worker")
        services.append(
            {
                "service": "workers",
                "status": "healthy" if worker_instances else "unavailable",
                "last_checked_at": now,
                "latency_ms": None,
                "detail": (
                    f"{len(worker_instances)} active worker instance(s)"
                    if worker_instances
                    else "No active worker heartbeats in Redis (stale or stopped)"
                ),
                "instances": worker_instances,
            }
        )

    # 6. Scheduler (Redis TTL heartbeats)
    if not redis_ok:
        services.append(
            {
                "service": "scheduler",
                "status": "unknown",
                "last_checked_at": now,
                "latency_ms": None,
                "detail": "Cannot read scheduler heartbeat while Redis is unavailable",
                "instances": [],
            }
        )
    else:
        _, sched_instances = read_process_heartbeats("scheduler")
        services.append(
            {
                "service": "scheduler",
                "status": "healthy" if sched_instances else "unavailable",
                "last_checked_at": now,
                "latency_ms": None,
                "detail": (
                    f"{len(sched_instances)} active scheduler instance(s)"
                    if sched_instances
                    else "No active scheduler heartbeat in Redis (stale or stopped)"
                ),
                "instances": sched_instances,
            }
        )

    # 7. Integration Subsystem (aggregate connection health)
    total_conns = db.execute(select(func.count()).select_from(IntegrationConnection)).scalar_one()
    unhealthy_conns = db.execute(
        select(func.count())
        .select_from(IntegrationConnection)
        .where(IntegrationConnection.health_status == "unhealthy")
    ).scalar_one()
    if total_conns == 0:
        int_status = "unknown"
        int_detail = "No external connections configured yet"
    elif unhealthy_conns == 0:
        int_status = "healthy"
        int_detail = f"All {total_conns} connection(s) healthy or pending"
    elif unhealthy_conns < total_conns:
        int_status = "degraded"
        int_detail = f"{unhealthy_conns} of {total_conns} connection(s) unhealthy"
    else:
        int_status = "unavailable"
        int_detail = f"All {total_conns} connection(s) unhealthy"

    services.append(
        {
            "service": "integration_subsystem",
            "status": int_status,
            "last_checked_at": now,
            "latency_ms": None,
            "detail": int_detail,
            "instances": [],
        }
    )

    statuses = {s["status"] for s in services}
    if "unavailable" in statuses:
        overall = "degraded" if "healthy" in statuses else "unavailable"
    elif "degraded" in statuses:
        overall = "degraded"
    else:
        overall = "healthy"

    return {
        "overall_status": overall,
        "environment": settings.rch_env,
        "checked_at": now,
        "services": services,
    }


def get_super_admin_overview(db: Session) -> dict[str, Any]:
    settings = get_settings()
    now = utcnow()
    infra = get_live_infrastructure_health(db)

    tenants_total = db.execute(select(func.count()).select_from(Organization)).scalar_one()
    tenants_active = db.execute(
        select(func.count()).select_from(Organization).where(Organization.is_active.is_(True))
    ).scalar_one()
    tenants_suspended = tenants_total - tenants_active

    conns_total = db.execute(select(func.count()).select_from(IntegrationConnection)).scalar_one()
    conns_active = db.execute(
        select(func.count())
        .select_from(IntegrationConnection)
        .where(IntegrationConnection.status == "active")
    ).scalar_one()
    conns_failed = db.execute(
        select(func.count())
        .select_from(IntegrationConnection)
        .where(
            (IntegrationConnection.status == "error")
            | (IntegrationConnection.health_status == "unhealthy")
        )
    ).scalar_one()

    sync_total = db.execute(select(func.count()).select_from(SyncRun)).scalar_one()
    sync_completed = db.execute(
        select(func.count()).select_from(SyncRun).where(SyncRun.status == "completed")
    ).scalar_one()
    sync_failed = db.execute(
        select(func.count()).select_from(SyncRun).where(SyncRun.status == "failed")
    ).scalar_one()
    dlq_events = db.execute(
        select(func.count()).select_from(SyncEvent).where(SyncEvent.status == "dead_lettered")
    ).scalar_one()

    wf_total = db.execute(select(func.count()).select_from(WorkflowExecution)).scalar_one()
    wf_pending = db.execute(
        select(func.count())
        .select_from(WorkflowExecution)
        .where(WorkflowExecution.status == "awaiting_approval")
    ).scalar_one()
    wf_failed = db.execute(
        select(func.count())
        .select_from(WorkflowExecution)
        .where(WorkflowExecution.status.in_(["failed", "uncertain_outcome", "needs_human_intervention"]))
    ).scalar_one()

    worker_svc = next((s for s in infra["services"] if s["service"] == "workers"), {})
    sched_svc = next((s for s in infra["services"] if s["service"] == "scheduler"), {})

    return {
        "environment": settings.rch_env,
        "generated_at": now,
        "tenants": {
            "total": tenants_total,
            "active": tenants_active,
            "suspended": tenants_suspended,
        },
        "integrations": {
            "total": conns_total,
            "active": conns_active,
            "failed": conns_failed,
        },
        "synchronization": {
            "total_runs": sync_total,
            "completed_runs": sync_completed,
            "failed_runs": sync_failed,
            "dead_letter_events": dlq_events,
        },
        "workflows": {
            "total": wf_total,
            "pending_approvals": wf_pending,
            "failed_or_uncertain": wf_failed,
        },
        "workers": {
            "status": worker_svc.get("status", "unknown"),
            "active_count": len(worker_svc.get("instances") or []),
            "instances": worker_svc.get("instances") or [],
        },
        "scheduler": {
            "status": sched_svc.get("status", "unknown"),
            "active_count": len(sched_svc.get("instances") or []),
            "instances": sched_svc.get("instances") or [],
        },
        "infrastructure": infra,
    }


def _build_tenant_summary(db: Session, org: Organization) -> dict[str, Any]:
    member_count = db.execute(
        select(func.count())
        .select_from(Membership)
        .where(Membership.organization_id == org.id, Membership.is_active.is_(True))
    ).scalar_one()
    conns_total = db.execute(
        select(func.count())
        .select_from(IntegrationConnection)
        .where(IntegrationConnection.organization_id == org.id)
    ).scalar_one()
    conns_healthy = db.execute(
        select(func.count())
        .select_from(IntegrationConnection)
        .where(
            IntegrationConnection.organization_id == org.id,
            IntegrationConnection.health_status == "healthy",
        )
    ).scalar_one()
    conns_failed = db.execute(
        select(func.count())
        .select_from(IntegrationConnection)
        .where(
            IntegrationConnection.organization_id == org.id,
            (IntegrationConnection.status == "error")
            | (IntegrationConnection.health_status == "unhealthy"),
        )
    ).scalar_one()
    last_sync_at = db.execute(
        select(func.max(SyncRun.started_at)).where(SyncRun.organization_id == org.id)
    ).scalar_one()
    sync_runs_failed = db.execute(
        select(func.count())
        .select_from(SyncRun)
        .where(SyncRun.organization_id == org.id, SyncRun.status == "failed")
    ).scalar_one()
    pending_workflows = db.execute(
        select(func.count())
        .select_from(WorkflowExecution)
        .where(
            WorkflowExecution.organization_id == org.id,
            WorkflowExecution.status == "awaiting_approval",
        )
    ).scalar_one()

    return {
        "id": org.id,
        "name": org.name,
        "slug": org.slug,
        "is_active": org.is_active,
        "status": "active" if org.is_active else "suspended",
        "created_at": org.created_at,
        "member_count": member_count,
        "connections_total": conns_total,
        "connections_healthy": conns_healthy,
        "connections_failed": conns_failed,
        "last_sync_at": last_sync_at,
        "sync_runs_failed": sync_runs_failed,
        "pending_workflows": pending_workflows,
    }


def list_tenants(
    db: Session,
    *,
    search: str | None = None,
    status_filter: str | None = None,
) -> list[dict[str, Any]]:
    stmt = select(Organization).order_by(Organization.created_at.desc())
    if status_filter == "active":
        stmt = stmt.where(Organization.is_active.is_(True))
    elif status_filter == "suspended":
        stmt = stmt.where(Organization.is_active.is_(False))
    orgs = db.execute(stmt).scalars().all()
    if search:
        q = search.strip().lower()
        orgs = [o for o in orgs if q in o.name.lower() or q in o.slug.lower()]
    return [_build_tenant_summary(db, o) for o in orgs]


def get_tenant_detail(db: Session, organization_id: uuid.UUID) -> dict[str, Any]:
    org = db.get(Organization, organization_id)
    if org is None:
        raise NotFoundError("Organization", organization_id)

    summary = _build_tenant_summary(db, org)
    conns = db.execute(
        select(IntegrationConnection, ConnectorManifest.connector_key)
        .outerjoin(
            ConnectorManifest,
            ConnectorManifest.id == IntegrationConnection.connector_manifest_id,
        )
        .where(IntegrationConnection.organization_id == org.id)
        .order_by(IntegrationConnection.created_at.desc())
    ).all()
    conn_items = [
        {
            "id": c.id,
            "name": c.name,
            "connector_key": key,
            "status": c.status,
            "health_status": c.health_status,
            "last_health_check_at": c.last_health_check_at,
            "last_error_message": c.last_error_message,
        }
        for c, key in conns
    ]
    recent_runs = (
        db.execute(
            select(SyncRun)
            .where(SyncRun.organization_id == org.id)
            .order_by(SyncRun.started_at.desc())
            .limit(10)
        )
        .scalars()
        .all()
    )
    run_items = [
        {
            "id": str(r.id),
            "external_resource": r.external_resource,
            "canonical_entity_type": r.canonical_entity_type,
            "status": r.status,
            "events_processed": r.events_processed,
            "events_failed": r.events_failed,
            "started_at": r.started_at.isoformat(),
        }
        for r in recent_runs
    ]
    return {
        "tenant": summary,
        "connections": conn_items,
        "recent_sync_runs": run_items,
    }


def set_tenant_active_status(
    db: Session,
    ctx: PlatformAdminContext,
    organization_id: uuid.UUID,
    *,
    is_active: bool,
) -> dict[str, Any]:
    org = db.get(Organization, organization_id)
    if org is None:
        raise NotFoundError("Organization", organization_id)

    org.is_active = is_active
    action = "super_admin.tenant.activated" if is_active else "super_admin.tenant.suspended"
    record_audit_event(
        db,
        organization_id=org.id,
        actor_user_id=ctx.user_id,
        correlation_id=ctx.correlation_id,
        operation=action,
        result="success",
        message=f"Platform admin {ctx.email} {'activated' if is_active else 'suspended'} tenant '{org.name}'.",
        details={"organization_id": str(org.id), "is_active": is_active},
    )
    db.commit()
    db.refresh(org)
    return _build_tenant_summary(db, org)


def list_platform_activity(
    db: Session, *, limit: int = 30, offset: int = 0, result: str | None = None
) -> list[dict[str, Any]]:
    query = select(AuditEvent, Organization.name).outerjoin(
        Organization, Organization.id == AuditEvent.organization_id
    )
    if result:
        query = query.where(AuditEvent.result == result)
    rows = db.execute(
        query.order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).offset(offset).limit(limit)
    ).all()
    return [
        {
            "id": ev.id,
            "organization_id": ev.organization_id,
            "organization_name": org_name,
            "actor_user_id": ev.actor_user_id,
            "resource_id": ev.event_id or ev.workflow_execution_id or ev.sync_run_id or ev.connection_id,
            "correlation_id": ev.correlation_id,
            "operation": ev.operation,
            "result": ev.result,
            "error_category": ev.error_category,
            "message": ev.message,
            "created_at": ev.created_at,
        }
        for ev, org_name in rows
    ]
