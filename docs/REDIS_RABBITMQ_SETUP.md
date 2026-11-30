# Managed Redis and RabbitMQ

## Redis

Set `REDIS_URL` to the managed provider's authenticated TLS URL (`rediss://` where supported). The backend uses Redis for refresh rate limiting, worker/scheduler TTL heartbeats, and a scheduler leader lock. The worker and scheduler need access to the same Redis logical database/keyspace; keep staging and production isolated. Confirm TLS CA handling, authentication, key eviction policy, timeouts, reconnect behavior, and firewall rules from Render. Do not substitute process-local memory.

The scheduler uses a short-lived owner-token lock; Redis availability is required for election. Run one scheduler service instance. Confirm heartbeats and lock expiry after a forced staging restart.

## RabbitMQ

Set `RABBITMQ_URL` to a private authenticated TLS AMQPS URL with URL-encoded credentials and the intended virtual host. RCH declares durable `rch.sync` and `rch.sync.dlx` exchanges, durable `rch.sync.events` and `rch.sync.dlq` queues, publisher confirms, and persistent messages. The worker uses prefetch 10, acknowledges success, and dead-letters permanent/second delivery failures. Confirm broker topology, permissions, TLS, reconnect, monitoring, and queue retention from Render.

## Existing dead-letter blocker

The previously inspected local broker had **1,349 ready DLQ messages, zero consumers, zero unacknowledged**. That sample is not a count for a new hosted broker and its cause remains unknown. It is a reliability blocker: do not import, replay, purge, or otherwise alter those messages. Forensic triage must be read-only and capture queue/message metadata, routing keys, failure reasons, retry history, and idempotency impact. A recovery proposal requires explicit approval and a staging rehearsal.
