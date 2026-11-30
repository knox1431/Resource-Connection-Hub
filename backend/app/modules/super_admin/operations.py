from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.database import utcnow
from app.core.errors import NotFoundError
from app.core.messaging import get_sync_dead_letter_queue_depth
from app.core.security import PlatformAdminContext
from app.modules.audit.service import record_audit_event
from app.modules.connector_registry.models import ConnectorManifest
from app.modules.identity.models import Organization
from app.modules.integration_engine.models import IntegrationConnection
from app.modules.super_admin.models import PlatformIncident
from app.modules.sync_engine.models import SyncEvent, SyncRun
from app.modules.workflow_engine.models import WorkflowExecution

IncidentAction = Literal["acknowledge", "snooze", "dismiss", "resolve"]


def list_integrations(db: Session, offset: int, limit: int) -> list[dict]:
    c = IntegrationConnection
    query = (
        select(c.id, Organization.name.label("tenant"), c.name, ConnectorManifest.connector_key.label("provider"),
               c.status, c.auth_method, c.health_status.label("health"), c.last_health_check_at.label("checked_at"))
        .join(Organization, Organization.id == c.organization_id)
        .join(ConnectorManifest, ConnectorManifest.id == c.connector_manifest_id)
        .order_by(c.updated_at.desc(), c.id.desc())
    )
    return [dict(row) for row in db.execute(query.offset(offset).limit(limit)).mappings()]


def list_synchronization(db: Session, offset: int, limit: int) -> dict:
    r = SyncRun
    runs = (
        select(r.id, Organization.name.label("tenant"), IntegrationConnection.name.label("connection"),
               r.external_resource.label("resource"), r.mode, r.status, r.events_processed.label("processed"),
               r.events_failed.label("failed"), r.events_dead_lettered.label("dead_lettered"), r.started_at)
        .join(Organization, Organization.id == r.organization_id)
        .join(IntegrationConnection, IntegrationConnection.id == r.connection_id)
        .order_by(r.started_at.desc(), r.id.desc())
        .offset(offset).limit(limit)
    )
    dead_letters = db.scalar(select(func.count()).select_from(SyncEvent).where(SyncEvent.status == "dead_lettered"))
    return {
        "runs": [dict(row) for row in db.execute(runs).mappings()],
        "dead_letter_events": dead_letters,
        "broker_dead_letters_ready": get_sync_dead_letter_queue_depth(),
    }


def list_workflows(db: Session, offset: int, limit: int) -> list[dict]:
    w = WorkflowExecution
    query = (
        select(w.id, Organization.name.label("tenant"), w.workflow_key.label("workflow"),
               w.status, w.checkpoint_step_index.label("checkpoint"), w.started_at, w.completed_at)
        .join(Organization, Organization.id == w.organization_id)
        .order_by(w.started_at.desc(), w.id.desc())
    )
    return [dict(row) for row in db.execute(query.offset(offset).limit(limit)).mappings()]


def list_incidents(db: Session, offset: int, limit: int) -> list[dict]:
    event = SyncEvent
    incident = PlatformIncident
    query = (
        select(event.id, Organization.name.label("tenant"), event.external_resource.label("resource"),
               event.last_error_category.label("category"), event.status.label("event_status"),
               event.attempt_count.label("attempts"), event.updated_at.label("observed_at"),
               incident.status, incident.snoozed_until)
        .join(Organization, Organization.id == event.organization_id)
        .outerjoin(incident, incident.event_id == event.id)
        .where((event.status == "dead_lettered") | (incident.event_id.is_not(None)))
        .order_by(event.updated_at.desc(), event.id.desc()).offset(offset).limit(limit)
    )
    now = utcnow()
    rows = [dict(row) for row in db.execute(query).mappings()]
    for row in rows:
        if not row["status"] or (row["status"] == "snoozed" and row["snoozed_until"] and row["snoozed_until"] <= now):
            row["status"] = "open" if row["event_status"] == "dead_lettered" else "resolved"
    return rows


def update_incident(
    db: Session, ctx: PlatformAdminContext, event_id: uuid.UUID, action: IncidentAction
) -> dict:
    event = db.get(SyncEvent, event_id)
    existing = db.get(PlatformIncident, event_id)
    if not event or (event.status != "dead_lettered" and not existing):
        raise NotFoundError("PlatformIncident", event_id)
    status = {"acknowledge": "acknowledged", "snooze": "snoozed",
              "dismiss": "dismissed", "resolve": "resolved"}[action]
    now = utcnow()
    snoozed_until = now + timedelta(hours=1) if action == "snooze" else None
    stmt = insert(PlatformIncident).values(
        event_id=event_id, status=status, snoozed_until=snoozed_until, created_at=now, updated_at=now
    )
    db.execute(stmt.on_conflict_do_update(
        index_elements=[PlatformIncident.event_id],
        set_={"status": status, "snoozed_until": snoozed_until, "updated_at": now},
    ))
    record_audit_event(
        db, organization_id=event.organization_id, actor_user_id=ctx.user_id,
        correlation_id=ctx.correlation_id, event_id=event_id, operation=f"platform.incident.{action}",
        result="success", message=f"Incident {status}.",
    )
    db.commit()
    return {"status": status, "snoozed_until": snoozed_until}
