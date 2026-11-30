"""Separate Python scheduler process for outbox dispatch, retry scheduling, recovery, and polling."""
from __future__ import annotations

import logging
import signal
import sys
import time
import uuid
from typing import Any

from app.core.config import get_settings
from app.core.database import get_session_factory
from app.core.messaging import get_redis_client
from app.core.telemetry import configure_logging, configure_telemetry, set_correlation_id
import app.modules.identity.models  # noqa: F401
from app.modules.sync_engine.service import (
    dispatch_pending_outbox,
    get_sync_observability_summary,
    recover_stuck_jobs,
    run_scheduled_polling,
    schedule_due_retries,
)

logger = logging.getLogger("rch.scheduler")
_shutdown = False
SCHEDULER_LOCK_KEY = "rch:scheduler:leader"

_RELEASE_LOCK_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""


def _handle_signal(signum: int, _frame: Any) -> None:
    global _shutdown
    logger.info("Scheduler received signal %s; shutting down gracefully.", signum)
    _shutdown = True


def acquire_scheduler_lock(
    redis_client: Any,
    *,
    key: str = SCHEDULER_LOCK_KEY,
    owner_token: str | None = None,
    ttl_seconds: int = 30,
) -> str | None:
    """Acquire the Redis leadership lock with a unique owner token and TTL."""
    token = owner_token or str(uuid.uuid4())
    try:
        acquired = redis_client.set(key, token, nx=True, ex=max(1, int(ttl_seconds)))
        return token if acquired else None
    except Exception as exc:
        logger.warning("Failed to acquire scheduler Redis lock: %s", exc)
        return None


def release_scheduler_lock(
    redis_client: Any,
    *,
    key: str = SCHEDULER_LOCK_KEY,
    owner_token: str,
) -> bool:
    """Atomically release the Redis leadership lock only if owned by this instance."""
    try:
        result = redis_client.eval(_RELEASE_LOCK_LUA, 1, key, owner_token)
        return int(result or 0) == 1
    except Exception as exc:
        logger.warning("Failed to release scheduler Redis lock: %s", exc)
        return False


def run_scheduler_tick() -> dict[str, int]:
    """Recover stuck jobs, poll due checkpoints, enqueue due retries, and dispatch outbox."""
    set_correlation_id()
    db = get_session_factory()()
    try:
        recovery_stats = recover_stuck_jobs(db)
        polling_stats = run_scheduled_polling(db, limit=20)
        retries_enqueued = schedule_due_retries(db, limit=50)
        dispatched = dispatch_pending_outbox(db, limit=100)
        return {
            "outbox_dispatched": dispatched,
            "retries_enqueued": retries_enqueued,
            "checkpoints_polled": polling_stats["checkpoints_polled"],
            "checkpoints_skipped": polling_stats["checkpoints_skipped"],
            "checkpoints_failed": polling_stats["checkpoints_failed"],
            "events_recovered": recovery_stats["events_recovered"],
            "events_dead_lettered": recovery_stats["events_dead_lettered"],
            "runs_recovered": recovery_stats["runs_recovered"],
        }
    finally:
        db.close()


def run_scheduler(interval_seconds: float | None = None) -> None:
    import os
    import socket

    from app.core.messaging import publish_process_heartbeat

    configure_logging()
    configure_telemetry()
    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    settings = get_settings()
    interval = (
        interval_seconds
        if interval_seconds is not None
        else settings.rch_scheduler_interval_seconds
    )
    lock_ttl = max(settings.rch_scheduler_lock_ttl_seconds, int(interval * 3))
    hb_ttl = max(30, int(interval * 3))
    instance_id = f"{socket.gethostname()}-{os.getpid()}"
    scheduler_failures = 0

    logger.info("Scheduler started (interval=%ss, lock_ttl=%ss)", interval, lock_ttl)

    while not _shutdown:
        owner_token: str | None = None
        redis_client: Any = None
        try:
            redis_client = get_redis_client()
            publish_process_heartbeat(
                "scheduler",
                instance_id,
                ttl_seconds=hb_ttl,
                metadata={"interval_seconds": interval, "scheduler_failures": scheduler_failures},
            )
            owner_token = acquire_scheduler_lock(redis_client, ttl_seconds=lock_ttl)
            if owner_token:
                stats = run_scheduler_tick()
                if any(
                    stats[k]
                    for k in (
                        "outbox_dispatched",
                        "retries_enqueued",
                        "checkpoints_polled",
                        "events_recovered",
                        "events_dead_lettered",
                        "runs_recovered",
                        "checkpoints_failed",
                    )
                ):
                    db = get_session_factory()()
                    try:
                        obs = get_sync_observability_summary(db)
                    finally:
                        db.close()
                    logger.info(
                        "Scheduler tick completed: stats=%s observability=%s scheduler_failures=%s",
                        stats,
                        obs,
                        scheduler_failures,
                    )
        except Exception:
            scheduler_failures += 1
            logger.exception("Scheduler tick error (scheduler_failures=%s)", scheduler_failures)
        finally:
            if owner_token and redis_client is not None:
                release_scheduler_lock(redis_client, owner_token=owner_token)
        time.sleep(interval)


if __name__ == "__main__":
    run_scheduler()
    sys.exit(0)
