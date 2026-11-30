# RCH engineering takeover and implementation status

**Updated 30 November 2026, Asia/Kolkata.** This report reflects the current working tree and the disposable verification performed during the redesign task. The checkout contains pre-existing uncommitted work; it has been preserved. This is local development evidence, not a production release sign-off.

## Runtime and architecture

- FastAPI modular backend with SQLAlchemy/Alembic, PostgreSQL, Redis, RabbitMQ, separate worker/scheduler processes, and Local Test Provider.
- Independent Next.js App Router apps live in `frontend/tenant/` and `frontend/super-admin/`. Compose now builds these two apps; backend, worker, and scheduler share one backend image definition.
- The configured developer stack was already running when work resumed: PostgreSQL, Redis, RabbitMQ, API, worker, scheduler, and Local Test Provider. Existing containers and persisted data were not replaced. Compose config validation passes. The running stack may still be on images created before the current source changes; parity was verified with separate disposable containers.
- Both audience-specific portals have independent routes and data loading. Tenant APIs remain tenant-scoped; Super Admin endpoints require the platform-admin audience and role.

## Implemented and verified

- Space-inspired design based on the repository reference image, clearer tenant overview and navigation, progressive detail disclosure, and independent Super Admin pages for Overview, Tenants, Integrations, Synchronization, Workflows, Deletion Tickets, Infrastructure, Alerts, and Audit.
- Cross-tenant operational APIs, audit filters/pagination, and persistent incident review actions.
- Mapping activation now requires a successful dry run matching the exact mapping version and rules.
- Vendor recommendations are based on linked active supplier records. Production procurement requires a linked supplier; approval is assigned to an authorized tenant member and confirmed before the sandbox/local-provider purchase order is created.
- Health endpoint reports degraded dependency state with HTTP 503 and redacted dependency details. Telegram model registration and migration `0022_platform_incidents` are included. Platform incident state is persistent.
- Docker Compose uses split portal Dockerfiles, API health check, and a shared backend image for API/worker/scheduler. Production dependency audit is clean for both portal lockfiles after the PostCSS override.
- Browser E2E was performed against disposable test data and an isolated provider: registration, portal navigation, connection verification, discovery, mapping, dry-run and activation, sync, inventory shortage, assigned approval, sandbox PO, and admin alert review/navigation. No live business supplier, production PO, real Telegram message, external CRM/IMS, or physical fulfillment was involved.

## Current environment evidence

- Compose configuration: PASS (`docker compose --profile app --profile test config --quiet`). Backend, Tenant, and Super Admin images also built successfully from the current source. The existing developer containers were not recreated; their running backend image predates the new local build.
- Local service containers: up at inspection; API, database, cache, broker, worker, scheduler, and test provider. This is liveness evidence only and does not prove source parity for those pre-existing containers.
- Disposable API/worker/scheduler containers used the same built image; health endpoint and worker/scheduler heartbeat checks passed. Migration `0022` upgrade and downgrade-to-`0021` then re-upgrade passed against a disposable database.
- Schema autogenerate after full metadata registration proposed no table removals; remaining index/constraint candidates need review before any generated migration is used.
- Live RabbitMQ DLQ inspection found 1,349 ready messages and no consumer/unacked deliveries. The cause and message-to-database relationship remain unresolved. No purge or replay was performed.

## Remaining limitations and release blockers

- Provider support is capability-specific. This implementation does not establish generic bidirectional CRM/VRM/IMS writes, provider field-level write permissions, or synchronization of every purchase-order/goods-receipt state. Local Test Provider exercises sandbox workflow behavior only.
- Telegram ownership, authorization, and callback behavior are covered by implementation/tests; live bot validation and actual notification delivery were not performed.
- No staging or production environment, production smoke test, backup/restore drill, deployment rollback, HTTPS/secret-manager review, representative load test, or external provider credential was available. Do not describe the system as production-ready.
- The live DLQ backlog remains a reliability investigation item. Avoid replay until a read-only forensic analysis establishes the effects and safe idempotent handling.
- Automated verification completed: 239 backend tests passed and the credentialed live Odoo test was explicitly deselected; both portal typechecks/builds passed. See `AUTOMATED_TEST_RESULTS.md`.

## Safe startup

For local development, use `docker compose up -d --wait postgres redis rabbitmq`, apply migrations to the intended development database with `cd backend && .venv/bin/alembic upgrade head`, then start `docker compose --profile app up -d --build backend worker scheduler tenant super-admin` (and `--profile test up -d --build test-provider` when required). Review environment values before use; the Compose defaults are development-only. Do not apply migrations to production from this procedure.
