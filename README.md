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
   cd frontend/tenant && npm run dev
   # In a separate terminal
   cd frontend/super-admin && npm run dev
   ```
4. See [docs/IMPLEMENTATION_REPORT.md](./docs/IMPLEMENTATION_REPORT.md) for verified test evidence, security controls, and remaining production-hardening work.

### Running both portals with Compose

Tenant uses port 3000 and Super Admin uses port 3001. Stop any local Next.js process occupying either port before starting its container. The app profile includes the Local Test Provider and uses local-development credentials.

```bash
docker compose up -d --wait postgres redis rabbitmq
docker compose --profile app build backend tenant super-admin test-provider
docker compose --profile app run --rm --no-deps backend alembic upgrade head
docker compose --profile app up -d --no-build backend worker scheduler test-provider tenant super-admin
```

The API, worker, and scheduler use the same `RCH_BACKEND_IMAGE` tag. Build that tag once per release and migrate the intended database before recreating the three processes. Set `NEXT_PUBLIC_API_BASE_URL` before building the frontend images when a browser should connect to a different API origin. Apply the matching CORS origins at the backend.

## Provider Adapters (Stage 3A / 3B / 3C)

RCH uses a unified `ProviderAdapter` contract ([`adapters.py`](./backend/app/modules/integration_engine/adapters.py)) with tenant-scoped Fernet-encrypted `ConnectionCredential` storage, SSRF protection, rate limiting, and audit logging:

- **HubSpot CRM (`hubspot-crm`, Stage 3A, read-only):** Service Key (`Authorization: Bearer`) for `contacts`, `companies`, `deals`, `products`, `line_items`, cursor pagination, v4 associations, and `/crm/v3/properties/*` discovery.
- **ERPNext VMS (`erpnext-vms`, Stage 3B, read-only):** Frappe token auth (`Authorization: token <api_key>:<api_secret>`) for `Supplier`, `Item`, `Purchase Order`, and `Purchase Receipt` with `limit_start` / `limit_page_length` offset pagination.
- **Odoo 18 Community IMS (`odoo-ims`, Stage 3C, read-only):** JSON-RPC (`/jsonrpc`, `common.login` + `object.execute_kw`) using `database`, `hosting_type`, `username`, and `api_key`.
  - **Supported models & operations:** `product.product` (`list_products`, `get_product`), `stock.quant` (`list_inventory`, `get_inventory`, filtered to internal locations with `available_quantity`), `stock.location` (`list_locations`), `res.partner` (`list_vendors`, `get_vendor`, `supplier_rank > 0`), `purchase.order` (`list_purchase_orders`, `get_purchase_order`), and `stock.picking` (`list_goods_receipts`, `get_goods_receipt`, incoming).
  - **Required permissions:** `stock.group_stock_user`, `purchase.group_purchase_user`, and read ACLs on the six models above.
  - **Known limitations:** Read-only in Stage 3C (write/reservation/receipt validation disabled); Odoo Online *One App Free* and *Standard* plans block external API access (*Custom*, *Odoo.sh*, or self-hosted required); localhost testing requires `RCH_ALLOW_LOOPBACK_TEST_PROVIDER=true` and `localhost` in `RCH_ALLOWED_TEST_HOSTS`.
  - **Local Odoo 18 testing:** Start the isolated `odoo:18.0` + `postgres:15` stack in `~/odoo-community-test`, set `ODOO_USERNAME` and `ODOO_API_KEY` in root `.env.local`, and run `cd backend && .venv/bin/pytest -v tests/test_odoo_integration.py`.
