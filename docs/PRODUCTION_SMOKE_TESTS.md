# Production smoke tests

RCH production releases originate from GitHub `main`; no staging environment is used. Keep production smoke checks limited to availability, authentication, read-only views, and operational visibility. Use pre-provisioned dedicated smoke accounts and controlled test tenants containing only designated test records. Do not create tenants, accounts, or test records during the smoke run.

Record each check as PASS, FAIL, or BLOCKED with timestamp, region, release SHA, frontend deployment IDs, immutable backend image digest, and redacted evidence. Never record tokens, cookies, provider credentials, connection strings, or customer payloads.

## Preconditions

- Release and smoke window are approved, and an incident contact is present.
- Dedicated tenant and platform-admin smoke identities are pre-provisioned, scoped to controlled test tenants, and do not have permissions that can execute business writes.
- The rollback runbook and previous frontend deployments/backend image digests are available.
- The smoke operator has read-only access to production service, queue, and heartbeat metrics where possible.

If these preconditions are not met, mark the affected checks BLOCKED. Do not create or mutate production data to make a check possible.

## Public availability and backend services

- [ ] Open the public API `/health` endpoint. Expect HTTP 200 only when PostgreSQL, Redis, and RabbitMQ checks pass; expect 503 if a dependency is unavailable. Record status and generic dependency health only.
- [ ] Check Render status and redacted logs for startup errors. Record the configured immutable image digest for API, worker, and scheduler; confirm all three use the same digest.
- [ ] Confirm exactly one scheduler is active and its heartbeat/leader lock is fresh. Confirm the worker heartbeat is fresh.
- [ ] Inspect RabbitMQ queue, consumer, ready, unacknowledged, and DLQ counts through read-only metrics or dashboard views. Do not consume, publish, replay, acknowledge, or purge messages as part of smoke testing.
- [ ] Confirm no secret material appears in logs or error responses.

## Authentication, sessions, and tenant isolation

Use only the dedicated smoke identities and controlled test tenants. Login, refresh, and logout change session/token state for those identities; do not use customer accounts.

- [ ] Tenant smoke user logs in, receives the expected tenant session, and requests a read-only overview/catalog endpoint.
- [ ] Refresh the tenant session once, verify the HttpOnly/Secure/SameSite cookie attributes and credentialed CORS response, then log out and confirm the session is invalidated.
- [ ] Platform-admin smoke user logs in and opens only read-only admin overview/audit pages; verify its separate audience and session cookie.
- [ ] With the dedicated tenant identities, attempt only read requests across the two controlled test tenants. Confirm data from the other tenant is not returned. Do not perform cross-tenant write attempts.
- [ ] Confirm the tenant token cannot access a read-only Super Admin endpoint and the admin token cannot access tenant data. Use only designated smoke identities and non-mutating requests.
- [ ] Check browser requests use the configured production API origin, exact CORS origins, and credential inclusion. Do not copy cookies or tokens into notes or logs.

## Read-only catalog and connection checks

- [ ] Open the tenant catalog and connection list/details using GET/read-only views for the controlled test tenant.
- [ ] Confirm secret fields are masked and no provider credentials are returned in browser responses or logs.
- [ ] Do not click connection health-check actions unless the provider owner has explicitly confirmed they are read-only and approved that call; a health check can make an external provider request.

## Frontend and workflow checks

- [ ] Open and refresh representative Tenant Portal routes, including overview, catalog, connections, sync history, and workflows.
- [ ] Open and refresh representative Super Admin routes, including overview, audit, integrations, and tenant summaries.
- [ ] Check browser console/network errors, login/refresh/logout behavior, cookie attributes, CORS, and that production bundles do not use localhost API URLs.
- [ ] In the controlled test tenant, inspect only an already-existing, designated test workflow through read-only detail/history views. Confirm status and audit history render. Do not start, approve, reject, compensate, reconcile, replay, or otherwise advance a workflow.
- [ ] If there is no safe pre-existing test workflow, mark this check BLOCKED. Do not create one in production.

## Prohibited without separate explicit authorization

These operations are not smoke tests and must not be run against production without a separate, specific approval and reviewed safety plan:

- Tenant/account creation, permission changes, tenant suspension, customer/order/inventory/procurement writes, or deletion/retention execution.
- Synchronization triggers, provider write tests, webhook test messages, Telegram test delivery, OAuth credential changes, or key rotation.
- Starting, approving, rejecting, compensating, reconciling, or replaying business workflows or sync events.
- Publishing, consuming, acknowledging, replaying, or purging production queue/DLQ messages.
- Database migrations, downgrade operations, destructive tests, load tests, or restoring a backup over the active production database.

No destructive smoke tests are permitted. Hosted checks have not been run unless a dated evidence record says otherwise.
