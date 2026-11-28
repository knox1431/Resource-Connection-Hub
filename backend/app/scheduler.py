"""Separate Python scheduler process for outbox dispatch, retry scheduling, and polling."""
from __future__ import annotations

import logging
import signal
import sys
import time
from typing import Any

from sqlalchemy import select

from app.core.database import get_session_factory, utcnow
from app.core.messaging import get_redis_client
from app.core.telemetry import configure_logging, configure_telemetry, set_correlation_id
from app.modules.sync_engine.models import SyncEvent
from app.modules.sync_engine.service import dispatch_pending_outbox, process_sync_event

logger = logging.getLogger("rch.scheduler")
_shutdown = False
SCHEDULER_LOCK_KEY = "rch:scheduler:leader"


def _handle_signal(signum: int, _frame: Any) -> None:
    global _shutdown
    logger.info("Scheduler received signal %s; shutting down gracefully.", signum)
    _shutdown = True


def run_scheduler_tick() -> dict[str, int]:
    """Dispatch pending transactional outbox messages and re-process due retrying sync events."""
    set_correlation_id()
    db = get_session_factory()()
    try:
        dispatched = dispatch_pending_outbox(db, limit=100)
        due_retries = (
            db.execute(
                select(SyncEvent)
                .where(
                    SyncEvent.status == "retrying",
                    SyncEvent.next_retry_at <= utcnow(),
                )
                .limit(50)
            )
            .scalars()
            .all()
        )
        retried = 0
        for ev in due_retries:
            process_sync_event(db, organization_id=ev.organization_id, sync_event_id=ev.id)
            retried += 1
        return {"outbox_dispatched": dispatched, "retries_processed": retried}
    finally:
        db.close()


def run_scheduler(interval_seconds: float = 5.0) -> None:
    configure_logging()
    configure_telemetry()
    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    logger.info("Scheduler started (interval=%ss)", interval_seconds)

    while not _shutdown:
        try:
            redis_client = get_redis_client()
            acquired = redis_client.set(
                SCHEDULER_LOCK_KEY, "active", nx=True, ex=int(interval_seconds * 2)
            )
            if acquired:
                stats = run_scheduler_tick()
                if stats["outbox_dispatched"] or stats["retries_processed"]:
                    logger.info("Scheduler tick completed: %s", stats)
        except Exception:
            logger.exception("Scheduler tick error")
        time.sleep(interval_seconds)


if __name__ == "__main__":
    run_scheduler()
    sys.exit(0)
