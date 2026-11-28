# Resource Coordination Hub (RCH)

Vendor-neutral integration and business-process coordination platform.

## Architecture

Modular monolith with strict module boundaries:

- **Backend:** FastAPI + SQLAlchemy 2.x + Alembic + PostgreSQL + RabbitMQ + Redis + OpenTelemetry (`backend/`)
- **Async Processes:** Dedicated RabbitMQ consumer worker (`python -m app.worker`) and polling/outbox/retry scheduler (`python -m app.scheduler`)
- **Frontend:** Next.js + TypeScript (`frontend/`) covering the 9 product screens:
  1. Overview (`/`)
  2. Connections (`/connections`)
  3. Connection configuration (`/connections/[id]`)
  4. Capability discovery (`/discovery`)
  5. Field mapping (`/mappings`)
  6. Synchronization activity (`/sync`)
  7. Workflow execution (`/workflows`)
  8. Stock policies (`/stock-policies`)
  9. Audit and settings (`/audit`)
- **Generic Local Test Provider (`test_provider/`):** Clearly labeled non-production local test harness used solely to validate the RCH connector, authentication, discovery, sync, and workflow framework. Never presented as a real external integration.

## Core Modules

1. `identity` — Multi-tenant organizations, memberships, JWT authentication, and RBAC (`owner`, `admin`, `operator`, `approver`, `viewer`).
2. `audit` — Tenant-scoped audit persistence with automatic secret redaction and correlation IDs.
3. `connector_registry` — Versioned, immutable connector capability manifests and consistency validation.
4. `integration_engine` — Configurable integration definitions, safe OpenAPI 3.x import, SSRF-hardened outbound HTTP client (scheme/DNS/IP/redirect/size/timeout guards), pagination, rate-limit handling, and error classification.
5. `auth_manager` — Encrypted credential storage with key versioning, OAuth 2.0 + PKCE (CSRF state + callback), Client Credentials, API Key, Bearer, Basic, auto-refresh + refresh-token rotation, revocation, and health checks.
6. `capability_discovery` — Live metadata discovery with explicit configured resource fallback and accurate unsupported-capability reporting.
7. `canonical_model` & `governance` — All canonical order-to-procurement business entities with schema versioning, provenance, provider extensions, unknown-field capture, external record links, field minimization, sensitive-field exclusions, retention rules, governed export/deletion, and explicit AI authorization controls.
8. `mapping_engine` — Manual and assisted mappings, type/required validation, safe explicit transforms, dry-run testing, versioning, history, and mandatory human review for high-impact/assisted mappings.
9. `sync_engine` — Unified at-least-once pipeline converging webhook (HMAC verified), polling, manual, backfill, and reconciliation; deduplication, idempotency, transactional outbox -> RabbitMQ, exponential backoff + jitter + `Retry-After`, dead-letter handling, loop prevention, checkpoints, and operator replay.
10. `ownership` — Entity/field source-of-truth policies (`authoritative_source`, `source_priority`, `safe_lww`, `manual_review`, `explicit_merge`) with hard guards against silent overwrites on inventory, financial, procurement approval, and consequential order states.
11. `workflow_engine` — Persisted workflow definitions/executions/steps, RBAC approval gates, durable checkpoints, per-operation idempotency, uncertain-outcome reconciliation prior to retrying external writes, manifest-gated compensating actions, and the canonical Order-to-Procurement workflow.

## Quick Start (Local Development)

1. Start core infrastructure via Docker Compose:
   ```bash
   docker compose up -d --wait postgres redis rabbitmq
   ```
2. Run database migrations and tests:
   ```bash
   cd backend
   .venv/bin/alembic upgrade head
   .venv/bin/pytest -v
   ```
3. Run backend API, worker, scheduler, and frontend:
   ```bash
   # API
   cd backend && .venv/bin/uvicorn app.main:app --port 8000
   # Worker
   cd backend && .venv/bin/python -m app.worker
   # Scheduler
   cd backend && .venv/bin/python -m app.scheduler
   # Frontend
   cd frontend && npm run dev
   ```
4. See [IMPLEMENTATION_REPORT.md](./IMPLEMENTATION_REPORT.md) for verified test evidence, security controls, and remaining production-hardening work.
