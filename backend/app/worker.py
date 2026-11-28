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
from app.core.messaging import SYNC_QUEUE, declare_sync_topology
from app.core.telemetry import configure_logging, configure_telemetry, set_correlation_id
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
        db = get_session_factory()()
        try:
            res = process_sync_event(
                db,
                organization_id=uuid.UUID(str(organization_id)),
                sync_event_id=uuid.UUID(str(payload["sync_event_id"])),
            )
            logger.info(
                "Worker processed sync_event=%s org=%s status=%s",
                res.id,
                organization_id,
                res.status,
            )
            return res.status != "dead_lettered"
        finally:
            db.close()

    logger.info("Worker acknowledged message type=%s org=%s", msg_type, organization_id)
    return True


def run_worker() -> None:
    configure_logging()
    configure_telemetry()
    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    settings = get_settings()

    while not _shutdown:
        try:
            params = pika.URLParameters(settings.rabbitmq_url)
            conn = pika.BlockingConnection(params)
            channel = conn.channel()
            declare_sync_topology(channel)
            channel.basic_qos(prefetch_count=10)
            logger.info("Worker connected to RabbitMQ queue=%s", SYNC_QUEUE)

            def _on_message(ch, method, properties, body):
                ok = process_message(body, properties)
                if ok:
                    ch.basic_ack(delivery_tag=method.delivery_tag)
                else:
                    ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)

            channel.basic_consume(queue=SYNC_QUEUE, on_message_callback=_on_message)
            while not _shutdown:
                conn.process_data_events(time_limit=1)
            conn.close()
        except Exception:
            logger.exception("Worker connection error; retrying in 3s")
            time.sleep(3)


if __name__ == "__main__":
    run_worker()
    sys.exit(0)
