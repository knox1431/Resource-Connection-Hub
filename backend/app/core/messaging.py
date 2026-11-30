from __future__ import annotations

import json
import logging
from typing import Any

import pika
import redis

from app.core.config import get_settings

logger = logging.getLogger(__name__)

SYNC_EXCHANGE = "rch.sync"
SYNC_QUEUE = "rch.sync.events"
SYNC_ROUTING_KEY = "sync.event"
SYNC_DLX = "rch.sync.dlx"
SYNC_DLQ = "rch.sync.dlq"


def get_redis_client() -> redis.Redis:
    settings = get_settings()
    return redis.Redis.from_url(settings.redis_url, decode_responses=True)


def check_redis_health() -> tuple[bool, str]:
    try:
        client = get_redis_client()
        client.ping()
        return True, "ok"
    except Exception as exc:
        return False, str(exc)


def check_rabbitmq_health() -> tuple[bool, str]:
    settings = get_settings()
    try:
        params = pika.URLParameters(settings.rabbitmq_url)
        params.socket_timeout = 3
        conn = pika.BlockingConnection(params)
        conn.close()
        return True, "ok"
    except Exception as exc:
        return False, str(exc)


def publish_process_heartbeat(
    role: str,
    instance_id: str,
    *,
    ttl_seconds: int = 30,
    metadata: dict[str, Any] | None = None,
) -> bool:
    """Write a TTL-expiring heartbeat key for worker/scheduler liveness detection."""
    from datetime import datetime, timezone

    try:
        client = get_redis_client()
        payload = {
            "role": role,
            "instance_id": instance_id,
            "last_seen_at": datetime.now(timezone.utc).isoformat(),
            "ttl_seconds": ttl_seconds,
            **(metadata or {}),
        }
        client.set(f"rch:heartbeat:{role}:{instance_id}", json.dumps(payload), ex=ttl_seconds)
        return True
    except Exception:
        return False


def read_process_heartbeats(role: str) -> tuple[bool, list[dict[str, Any]]]:
    """Read active (non-expired) heartbeats for a process role from Redis. Returns (redis_ok, instances)."""
    try:
        client = get_redis_client()
        keys = list(client.scan_iter(match=f"rch:heartbeat:{role}:*"))
        instances: list[dict[str, Any]] = []
        for k in keys:
            raw = client.get(k)
            if not raw:
                continue
            try:
                data = json.loads(raw)
                data["ttl_remaining_seconds"] = max(0, int(client.ttl(k)))
                instances.append(data)
            except Exception:
                continue
        return True, instances
    except Exception:
        return False, []


def declare_sync_topology(channel: pika.adapters.blocking_connection.BlockingChannel) -> None:
    channel.exchange_declare(exchange=SYNC_EXCHANGE, exchange_type="direct", durable=True)
    channel.exchange_declare(exchange=SYNC_DLX, exchange_type="direct", durable=True)
    channel.queue_declare(queue=SYNC_DLQ, durable=True)
    channel.queue_bind(queue=SYNC_DLQ, exchange=SYNC_DLX, routing_key=SYNC_ROUTING_KEY)
    channel.queue_declare(
        queue=SYNC_QUEUE,
        durable=True,
        arguments={
            "x-dead-letter-exchange": SYNC_DLX,
            "x-dead-letter-routing-key": SYNC_ROUTING_KEY,
        },
    )
    channel.queue_bind(queue=SYNC_QUEUE, exchange=SYNC_EXCHANGE, routing_key=SYNC_ROUTING_KEY)


def publish_sync_message(
    payload: dict[str, Any],
    *,
    correlation_id: str,
    organization_id: str,
) -> None:
    """Publish a durable tenant-scoped message to RabbitMQ with publisher confirms."""
    settings = get_settings()
    params = pika.URLParameters(settings.rabbitmq_url)
    params.socket_timeout = 5
    conn = pika.BlockingConnection(params)
    try:
        ch = conn.channel()
        declare_sync_topology(ch)
        ch.confirm_delivery()
        body = json.dumps(payload).encode("utf-8")
        ch.basic_publish(
            exchange=SYNC_EXCHANGE,
            routing_key=SYNC_ROUTING_KEY,
            body=body,
            mandatory=True,
            properties=pika.BasicProperties(
                delivery_mode=2,  # persistent
                content_type="application/json",
                correlation_id=correlation_id,
                headers={"organization_id": organization_id},
            ),
        )
    finally:
        conn.close()


def get_sync_dead_letter_queue_depth() -> int | None:
    """Read ready messages without creating the queue or consuming deliveries."""
    try:
        params = pika.URLParameters(get_settings().rabbitmq_url)
        params.socket_timeout = 3
        params.stack_timeout = 5
        params.connection_attempts = 1
        with pika.BlockingConnection(params) as connection:
            result = connection.channel().queue_declare(queue=SYNC_DLQ, passive=True)
            return result.method.message_count
    except (pika.exceptions.AMQPError, OSError):
        return None
