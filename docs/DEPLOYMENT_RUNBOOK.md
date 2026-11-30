# Manual production deployment runbook

**Deployment source:** GitHub `main`. There is no separate staging environment. Production deployment has not been performed. Build the backend image from a clean checkout of the approved main commit. Do not start services until the release, dependency, backup, and operator approval gates below are satisfied.

## Release gates

- [ ] Review and approve the release commit on `main`; record its full 40-character SHA and included files.
- [ ] Confirm the production change window, operator, API and portal domains, service regions, dependency owners, and rollback decision maker.
- [ ] Confirm Docker can authenticate to the GHCR package and the Render registry credential `rch-backend-ghcr` is available to the authorized operator.
- [ ] Provision access to production secrets through the designated secret manager or provider dashboard; never store values in Git or deployment logs.
- [ ] Confirm the database recovery point and restore procedure before approving a migration.
- [ ] Inspect RabbitMQ queue and DLQ counts read-only; record the result without consuming, replaying, or purging messages.

## Deployment sequence

1. Review and approve the release tree on `main`; push the commit and verify that `origin/main` points to its exact SHA.
2. Create a clean detached checkout at that SHA. Confirm `git rev-parse HEAD` matches it and `git status --porcelain` is empty.
3. From that checkout, build the backend with `docker build --file backend/Dockerfile --tag rch-backend:manual-<FULL_SHA> backend` and tag it as `ghcr.io/knox1431/resource-connection-hub:manual-<FULL_SHA>`.
4. Authenticate to GHCR using an existing secure credential and `--password-stdin`; push the SHA-tagged image. Resolve the tag independently from GHCR, record the actual `sha256:` digest, and verify it is 64 lowercase hex characters.
5. Set all three image-backed Render services to the same verified digest. Never apply `render.yaml` while it contains `REPLACE_WITH_REVIEWED_RELEASE_DIGEST`. Keep Render Git-backed builds and automatic deployment disabled. Record the image source SHA separately from the later Render configuration commit SHA.
6. Provision and verify production PostgreSQL, Redis, and RabbitMQ endpoints, TLS, credentials, network access, and capacity before starting services. Configure required runtime variables through Render's secret settings, not Git.
7. Verify a recoverable database backup/point-in-time recovery option and record the current Alembic revision with `alembic current`. Compare it with code head `0022_platform_incidents` and review every pending migration.
8. Obtain separate explicit approval for one controlled migration job. Run it once with the reviewed image and production migration credentials, then record `alembic current`. Never run migrations from service startup or multiple replicas.
9. Start API, worker, and scheduler from the same immutable digest. Keep one worker and one scheduler unless a reviewed capacity plan says otherwise.
10. Verify API `/health`, worker and scheduler Redis heartbeats, the single scheduler lock, RabbitMQ consumer/queue state, service logs, and identical image digests.
11. Deploy the Tenant Portal and Super Admin Portal as separate Vercel projects, with the correct project roots and production `NEXT_PUBLIC_API_BASE_URL` in each.
12. Run the approved production checks in `PRODUCTION_SMOKE_TESTS.md`: verify authentication, session cookies, CORS, frontend routes, read-only tenant isolation, and safe operational visibility. Do not run prohibited write or destructive tests.

## Migration and recovery rules

Do not attach Alembic to service startup or a deploy hook. Take and verify a recoverable backup, inspect the current database revision, review pending scripts, and obtain approval before the single migration job. Never use `alembic downgrade` as an automatic production rollback. A restore can discard all writes made after the recovery point; use it only after an explicit recovery decision that accounts for that data loss and any approved reconciliation plan.

Keep API, worker, and scheduler on compatible versions. Preserve the active Fernet encryption key and key version across normal deploys and rollback; existing stored credentials depend on them. Never put keys or connection strings into Git, workflow output, screenshots, or logs.

See [Render deployment](RENDER_DEPLOYMENT.md), [Vercel deployment](VERCEL_DEPLOYMENT.md), [production smoke tests](PRODUCTION_SMOKE_TESTS.md), and [rollback runbook](ROLLBACK_RUNBOOK.md) for component-specific procedures.
