"""Separate Python worker process consuming durable RabbitMQ synchronization jobs."""
from __future__ import annotations

import json
import logging
import signal
import sys
import time
import uuid
from typing import Any

import pika

from app.core.config import get_settings
from app.core.database import get_session_factory
from app.core.errors import NotFoundError
from app.core.messaging import SYNC_QUEUE, declare_sync_topology
from app.core.telemetry import configure_logging, configure_telemetry, set_correlation_id
import app.modules.identity.models  # noqa: F401
from app.modules.sync_engine.service import process_sync_event

logger = logging.getLogger("rch.worker")
_shutdown = False


def _handle_signal(signum: int, _frame: Any) -> None:
    global _shutdown
    logger.info("Worker received signal %s; shutting down gracefully.", signum)
    _shutdown = True


def process_message(body: bytes, properties: pika.BasicProperties) -> bool:
    """Process a single tenant-scoped message. Returns True to ack, False to nack/DLQ."""
    correlation_id = set_correlation_id(getattr(properties, "correlation_id", None))
    headers = getattr(properties, "headers", None) or {}
    organization_id = headers.get("organization_id")
    if not organization_id:
        logger.error("Rejecting message without organization_id header (corr=%s)", correlation_id)
        return False
    try:
        payload = json.loads(body.decode("utf-8"))
    except Exception:
        logger.exception("Malformed JSON message sent to DLQ (corr=%s)", correlation_id)
        return False

    if payload.get("organization_id") != str(organization_id):
        logger.error(
            "Tenant mismatch between message header and payload (corr=%s)", correlation_id
        )
        return False

    msg_type = payload.get("type", "unknown")
    if msg_type == "sync.event.process" and payload.get("sync_event_id"):
        try:
            org_uuid = uuid.UUID(str(organization_id))
            event_uuid = uuid.UUID(str(payload["sync_event_id"]))
        except ValueError:
            logger.error(
                "Invalid UUID in message (corr=%s)", correlation_id
            )
            return False

        db = get_session_factory()()
        try:
            res = process_sync_event(
                db,
                organization_id=org_uuid,
                sync_event_id=event_uuid,
            )
            logger.info(
                "Worker processed sync_event=%s org=%s status=%s",
                res.id,
                organization_id,
                res.status,
            )
            return res.status != "dead_lettered"
        except NotFoundError:
            logger.error(
                "SyncEvent %s not found for org=%s; sending to DLQ (corr=%s)",
                event_uuid,
                organization_id,
                correlation_id,
            )
            return False
        finally:
            db.close()

    logger.info("Worker acknowledged message type=%s org=%s", msg_type, organization_id)
    return True


def run_worker() -> None:
    import os
    import socket

    from app.core.messaging import publish_process_heartbeat

    configure_logging()
    configure_telemetry()
    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    settings = get_settings()
    instance_id = f"{socket.gethostname()}-{os.getpid()}"
    last_hb = 0.0

    while not _shutdown:
        try:
            params = pika.URLParameters(settings.rabbitmq_url)
            conn = pika.BlockingConnection(params)
            channel = conn.channel()
            declare_sync_topology(channel)
            channel.basic_qos(prefetch_count=10)
            logger.info("Worker connected to RabbitMQ queue=%s", SYNC_QUEUE)
            publish_process_heartbeat("worker", instance_id, ttl_seconds=30, metadata={"queue": SYNC_QUEUE})
            last_hb = time.monotonic()

            def _on_message(ch, method, properties, body):
                try:
                    ok = process_message(body, properties)
                except Exception:
                    logger.exception("Unhandled worker error during message processing")
                    # Requeue at most once for transient infrastructure errors; send repeated failures to DLQ
                    ch.basic_nack(
                        delivery_tag=method.delivery_tag,
                        requeue=not bool(getattr(method, "redelivered", False)),
                    )
                    return

                if ok:
                    ch.basic_ack(delivery_tag=method.delivery_tag)
                else:
                    ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)

            channel.basic_consume(queue=SYNC_QUEUE, on_message_callback=_on_message)
            while not _shutdown:
                conn.process_data_events(time_limit=1)
                now_mono = time.monotonic()
                if now_mono - last_hb >= 10.0:
                    publish_process_heartbeat("worker", instance_id, ttl_seconds=30, metadata={"queue": SYNC_QUEUE})
                    last_hb = now_mono
            conn.close()
        except Exception:
            logger.exception("Worker connection error; retrying in 3s")
            time.sleep(3)


if __name__ == "__main__":
    run_worker()
    sys.exit(0)
