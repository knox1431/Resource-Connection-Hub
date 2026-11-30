# Hosted deployment runbook

**Do not execute against production until the release gates are checked.** Current state is NOT DEPLOYED; no target domains/accounts/projects/secrets are available.

## Release gate

- [ ] Review the full working tree, including pre-existing uncommitted changes and migrations `0017`–`0022`.
- [ ] Commit the approved release; record full commit SHA and branch. Deploy only this clean commit.
- [ ] Supply exact Tenant, Admin, and API domains; confirm project/region/owner for Vercel, Render, Supabase, Redis, RabbitMQ.
- [ ] Create isolated staging with test provider/accounts; no real customer/provider data.
- [ ] Obtain and verify Supabase backup/restore point; identify migration role.
- [ ] Complete read-only DLQ investigation and a reviewed recovery decision; do not replay or purge.

## Deployment sequence

1. Create Supabase and dedicated migration/runtime roles; TLS and session-compatible connection string.
2. Create managed Redis and RabbitMQ; verify private TLS connectivity and credentials from Render.
3. Create Render Blueprint from the reviewed commit, fill secret dashboard values, check regions and environment group.
4. Verify dependency health before starting services.
5. Run one migration job: record `alembic current`, `alembic upgrade head`, then `alembic current`. Expected code head: `0022_platform_incidents`. Never run this from multiple replicas.
6. Deploy API and verify `/health` reports all dependencies healthy; check logs for redaction and startup failures.
7. Deploy exactly one worker and one scheduler. Verify worker consumer, acknowledgements, Redis heartbeats, and scheduler lock/heartbeat.
8. Create separate Vercel Tenant and Super Admin projects with root directories as in `VERCEL_DEPLOYMENT.md`. Set only the public API URL on each project.
9. Configure actual domains, API exact CORS origins, and Telegram API base URL. Verify HTTPS and cookie behavior in a real browser.
10. Run only the read-only hosted smoke procedure until staging has functional validation. Never create real orders, approve production workflows, mutate tenant status, or delete data during release smoke.
11. Capture commit SHA, image/build identity, migration revision, service status, queue/DLQ counts, backup evidence, auth test outcomes, monitoring, and rollback owner in the release report.

## Roll forward

Prefer a corrected forward migration/deploy. Before any change, assess whether an old and new app image can safely share the schema. Keep API/worker/scheduler on one release version during rollout; avoid mixed incompatible consumers. If rollback requires schema downgrade, stop and use the approved database restore strategy instead of improvising.
