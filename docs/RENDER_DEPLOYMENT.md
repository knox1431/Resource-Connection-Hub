# Render deployment

## Blueprint

Root `render.yaml` defines three image-backed services that pull one shared immutable GHCR digest. For this manual deployment, build `backend/Dockerfile` from a clean checkout of the approved `main` SHA, tag the image `ghcr.io/knox1431/resource-connection-hub:manual-<FULL_SHA>`, authenticate with a secure credential, and push it directly with Docker. Resolve the tag from GHCR and record the actual digest before updating the Blueprint. Create the Render registry credential named `rch-backend-ghcr`. Never use Render Git-backed Docker builds, deploy a mutable `latest` tag, or apply the Blueprint while `REPLACE_WITH_REVIEWED_RELEASE_DIGEST` remains.

- `rch-api`: Web Service, `/health`, uses Render's assigned `$PORT`.
- `rch-worker`: Background Worker, `python -m app.worker`.
- `rch-scheduler`: Background Worker, `python -m app.scheduler`, one instance only.

The worker and scheduler are private processes; do not create public web services for them. Do not add a second scheduler. Render's long-running worker model matches the scheduler loop. The app handles SIGTERM/SIGINT; the worker finishes synchronous message handling before its loop exits and closes the RabbitMQ connection. After launch, verify consumer count, acknowledgements, reconnect behavior, heartbeats, and scheduler lock using service logs and broker/Redis metrics; do not send synthetic production messages. Keep `autoDeployTrigger: "off"` on all three services.

## Initial setup

1. Review and commit the complete release tree on `main`. Do not connect a dirty worktree to the production Blueprint.
2. Create the Render registry credential `rch-backend-ghcr` for the private GHCR package.
3. Build from the exact clean `main` SHA and push the image tagged `manual-<FULL_SHA>` to GHCR using Docker.
4. Retrieve the digest from the GHCR tag independently and verify its `sha256:<64 lowercase hex>` format. Record the exact digest.
5. Replace all three digest guards in `render.yaml` with that same verified digest, then review and apply the image-backed Blueprint only after required dashboard values are ready.
6. Fill `sync: false` values in the Render Dashboard. The generated `RCH_JWT_SECRET` and `RCH_ENCRYPTION_KEY` values are shared through the Blueprint environment group. Preserve those exact values across services and future deploys; rotating the encryption key requires a tested migration/rotation plan because tenant credentials are encrypted with it.
7. Set the three connection URLs to the same environment's Supabase session-pooler, Redis, and RabbitMQ endpoints. Use TLS schemes and verify each endpoint from the Render region.
8. Set API `RCH_PUBLIC_BASE_URL` to the final HTTPS API origin and `RCH_CORS_ORIGINS` to the exact tenant and admin HTTPS origins, comma-separated without wildcards/trailing slash.
9. Deploy dependencies first, then API, then worker, then scheduler. Review service logs and health/heartbeats after each step.
10. Confirm API, worker, and scheduler pull the same immutable image digest. Record the source SHA-to-digest mapping; do not rely on Render Git-commit metadata for image-backed services.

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
