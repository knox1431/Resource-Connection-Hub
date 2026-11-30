# Architecture status — 30 November 2026

## Application boundaries

- Tenant portal: `frontend/tenant/`; business-facing organization operations.
- Super Admin portal: `frontend/super-admin/`; platform operations with separate JWT audience and platform-admin authorization.
- API: FastAPI modular monolith; PostgreSQL persists tenant/platform state, Redis supports coordination/heartbeats, RabbitMQ carries background sync work.
- Worker and scheduler run the same backend image as the API in the Compose definition. Verify image identity in each target environment during deployment.
- Local Test Provider is a test fixture, not a production integration.

## Current routes

Tenant routes include overview, connections, connection details, discovery, mappings, sync, identity review, stock policies, workflows, Telegram, audit/team/governance, and catalog. Super Admin routes are `/`, `/tenants`, `/integrations`, `/synchronization`, `/workflows`, `/deletion-tickets`, `/infrastructure`, `/alerts`, and `/audit`.

## Important integrity controls

- Mapping activation checks that a passing dry run corresponds to the saved mapping version and current rules.
- Procurement proposal approval is restricted to the assigned authorized member. Explicit confirmation precedes creation; real provider execution depends on configured provider capability.
- Admin and tenant APIs retain audience and authorization boundaries.
- Secret-bearing provider errors and health dependency detail are redacted.
- Alembic head includes Telegram metadata and persistent platform incidents.

## Limits

The architecture can connect compatible provider APIs, but it does not make every CRM, supplier/VMS, inventory, ERP, SOAP, or GraphQL service automatically writable. Provider-specific authentication, capability discovery, field ownership/write permissions, API semantics, and credential configuration still determine available operations. The verified PO flow used Local Test Provider and must not be interpreted as real supplier fulfillment.
