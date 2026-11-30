# Render deployment

## Blueprint

Root `render.yaml` defines three services that pull one shared immutable GHCR digest. `.github/workflows/publish-backend-image.yml` builds the backend once from an explicitly supplied full commit SHA, publishes a commit-tagged image and reports its immutable digest. Before syncing the Blueprint, replace every `REPLACE_WITH_REVIEWED_RELEASE_DIGEST` with that exact `sha256:...` value and create the Render registry credential named `rch-backend-ghcr`. Never deploy a mutable `latest` tag.

- `rch-api`: Web Service, `/health`, uses Render's assigned `$PORT`.
- `rch-worker`: Background Worker, `python -m app.worker`.
- `rch-scheduler`: Background Worker, `python -m app.scheduler`, one instance only.

The worker and scheduler are private processes; do not create public web services for them. Do not add a second scheduler. Render's long-running worker model matches the scheduler loop. The app handles SIGTERM/SIGINT; the worker finishes synchronous message handling before its loop exits and closes the RabbitMQ connection. Validate acknowledgement and reconnect behavior in staging with a disposable queue before launch.

## Initial setup

1. Review and commit the complete release tree. Do not connect the current dirty worktree to a production Blueprint.
2. Create the Render registry credential `rch-backend-ghcr` for the private GHCR package.
3. Manually dispatch `Publish approved RCH backend image` with the full reviewed commit SHA; record its image digest.
4. Replace the digest placeholder in all three Render image URLs with the exact same digest.
5. Create/sync the Render Blueprint from the reviewed revision and verify the image digest and service configuration before applying changes.
6. Fill `sync: false` values in the Render Dashboard. The generated `RCH_JWT_SECRET` and `RCH_ENCRYPTION_KEY` values are shared through the Blueprint environment group. Preserve those exact values across services and future deploys; rotating the encryption key requires a tested migration/rotation plan because tenant credentials are encrypted with it.
7. Set the three connection URLs to the same environment's Supabase session-pooler, Redis, and RabbitMQ endpoints. Use TLS schemes and verify each endpoint from the Render region.
8. Set API `RCH_PUBLIC_BASE_URL` to the final HTTPS API origin and `RCH_CORS_ORIGINS` to the exact tenant and admin HTTPS origins, comma-separated without wildcards/trailing slash.
9. Deploy dependencies first, then API, then worker, then scheduler. Review service logs and health/heartbeats after each step.
10. Confirm API, worker, scheduler all report the same Render Git commit (`RENDER_GIT_COMMIT`) and pull the same immutable image digest.

## Migrations

Do not attach Alembic to each service's startup or pre-deploy hook. Take/verify a recoverable database backup and review the current revision and upgrade scripts first. Then run exactly once as a reviewed Render one-off job/shell using the API environment and image:

```sh
alembic current
alembic upgrade head
alembic current
```

Expected head in this checkout: `0022_platform_incidents`. A disposable database successfully upgraded, downgraded to `0021`, and re-upgraded during local verification. That is not production backup or migration evidence. Never use downgrade as a production rollback plan.

## Service runtime evidence required

- API `/health` reports Postgres, Redis and RabbitMQ healthy; HTTP 200 only when all three pass.
- Redis has fresh worker and scheduler heartbeat keys.
- RabbitMQ shows the intended queue/exchanges and one worker consumer; inspect DLQ without consuming.
- Scheduler has one running instance and fresh heartbeat. Investigate logs for errors and verify its leader lock.
- Confirm deploy rollback artifact and environment group values are preserved.
