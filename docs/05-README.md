# Resource Coordination Hub

A vendor-neutral integration and business coordination layer for connecting existing CRM, Inventory Management, and Vendor Management systems.

## Current status

**Discovery baseline / architecture proposal. No production implementation is represented by this repository documentation.**

## Product objective

Connect existing business applications, synchronize authorized data, and coordinate workflows such as customer order -> inventory verification -> procurement -> goods receipt -> customer status update.

Companies retain control of their source-of-truth rules, mapping choices, synchronization policies, and approval requirements.

## Documentation

- `00-PRODUCT-BRIEF.md` — product purpose, requirements, personas, MVP.
- `01-TECHNICAL-ARCHITECTURE.md` — components, connector contract, sync, reliability, security, deployment.
- `02-FLOWS.md` — onboarding, mapping, sync, order-to-procurement, threshold and user flows.
- `03-API-DESIGN.md` — proposed REST endpoint catalogue and payload examples.
- `04-DATABASE-SCHEMA.md` — proposed logical database model.

## Proposed technology

- Frontend: Next.js + TypeScript
- Backend: Python + FastAPI
- Database: PostgreSQL
- ORM/migrations: SQLAlchemy 2.x + Alembic
- Queue: RabbitMQ
- Cache/coordination: Redis
- Workers: Python workers (Dramatiq/Celery to be selected after a proof)
- API contract: OpenAPI
- Event contract: AsyncAPI
- Observability: OpenTelemetry
- Deployment: Docker

## Development principles

1. Do not code before the first connector and workflow contract are approved.
2. Build one end-to-end vertical slice before broad connector coverage.
3. Keep provider-specific behavior inside adapters.
4. Persist events before acknowledging webhooks.
5. Use idempotency and at-least-once processing semantics.
6. Do not silently overwrite source-of-truth data.
7. Treat tenant isolation and secret handling as foundational.
8. Test connector behavior against provider sandboxes and contract fixtures.
9. Keep generated API documentation aligned with FastAPI/OpenAPI.
10. Do not claim production readiness without security, failure, load, and recovery tests.

## Local development (future implementation)

Once implementation begins, the repository should provide:
- `.env.example` with placeholders only.
- `docker-compose.yml` for local PostgreSQL, RabbitMQ, Redis, API, worker, scheduler, and frontend.
- Database migrations.
- Seed data that contains no real customer information.
- Unit, integration, contract, and end-to-end tests.
- OpenAPI and AsyncAPI documents.
- A documented local setup and test command.

Do not put real provider credentials or customer data in Git.

## Required environment configuration (names are provisional)

- `DATABASE_URL`
- `REDIS_URL`
- `RABBITMQ_URL`
- `APP_ENV`
- `AUTH_ISSUER_URL`
- `AUTH_AUDIENCE`
- `SECRET_MANAGER_CONFIG`
- `ENCRYPTION_KEY_REFERENCE`
- `OTEL_EXPORTER_OTLP_ENDPOINT`

Use a managed secret store in production rather than committing secrets or relying on a plaintext `.env` file.

## MVP demonstration

The management demo should show:
1. Connect a CRM, IMS, and VMS/sandbox.
2. Discover provider capabilities.
3. Choose automated or manual field mapping and edit a proposed mapping.
4. Configure source-of-truth rules.
5. Create an order in CRM.
6. Show inventory verification.
7. Show reservation or procurement path.
8. Show approval and vendor request if required.
9. Record receipt and inventory update.
10. Show CRM status update.
11. Show sync history, retries, and audit trail.

## Important limitation

“Any existing connector” is a long-term compatibility goal, not a day-one guarantee. Support depends on vendor API access, editions, scopes, rate limits, supported operations, and customer configuration.
