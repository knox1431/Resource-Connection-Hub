# RCH hosted deployment architecture

**Preparation status: NOT DEPLOYED.** This plan reflects repository state inspected on 30 November 2026. The current branch is `feat/knox/order-to-procurement`, HEAD is `6e12f0de72d951f9a1eb23b43fac410dd1700f0c`, and the working tree contains extensive pre-existing and current uncommitted work. No hosted release commit has been selected; do not connect the current tree to production auto-deploy.

## Target topology

| Component | Target | Configuration | Public? |
|---|---|---|---|
| Tenant UI | Vercel project A | Next.js; root `frontend/tenant`; build `npm run build` | Yes, after real domain supplied |
| Super Admin UI | Vercel project B | Next.js; root `frontend/super-admin`; build `npm run build` | Yes, after real domain supplied; protect admin registration/provisioning |
| API | Render Web Service | Dockerfile `backend/Dockerfile`, `/health`, bind Render `PORT` | Yes, behind exact CORS origins |
| Worker | Render Background Worker | Same backend Docker build/commit; `python -m app.worker` | No HTTP endpoint |
| Scheduler | Render Background Worker | Same backend Docker build/commit; `python -m app.scheduler`; exactly one instance | No HTTP endpoint |
| PostgreSQL | Supabase | SQLAlchemy psycopg 3, TLS, session pooler preferred for long-lived services | No public app endpoint |
| Redis | Managed Redis-compatible service | Authenticated `rediss://` where available | No |
| RabbitMQ | Managed RabbitMQ | Authenticated TLS `amqps://`, durable topology | No |

The API, worker, and scheduler must use one reviewed source commit and matching immutable image digest. The Render Blueprint references the same immutable GHCR image digest for each process. The workflow builds once from a manually supplied full reviewed SHA and prints the immutable digest. The digest placeholder and Render registry credential must be filled before syncing the Blueprint. The scheduler is continuous, uses a Redis leader lock, and is a long-running Render worker, not a Cron Job. A cron execution model would change its retry/poll/outbox cadence and is not suitable without redesign.

## Hosting readiness findings

- Compose/developer environment is not a release environment. No Vercel, Render, or Supabase account/project is connected to this workspace.
- An image-pinned infrastructure template is provided in root `render.yaml`; its digest is intentionally a placeholder until an approved commit is published by `.github/workflows/publish-backend-image.yml`. It contains no custom domain or credential. Create Render registry credential `rch-backend-ghcr`, then apply one identical published digest to all three services.
- Backend Docker startup now honors Render's `PORT`. Production config rejects the development CORS defaults instead of substituting an invented domain. Frontend production builds require `NEXT_PUBLIC_API_BASE_URL`.
- Build both Vercel projects from the same reviewed repository revision, but set each project's root directory independently. Since Vercel root directories cannot access files above the selected root, each split portal carries its own manifest and lockfile.
- API cookie paths are host-only on the API host, HttpOnly, Secure outside local/test, and SameSite=Lax. The intended app/admin/API subdomains under a single registrable domain are same-site; verify actual browser behavior with the chosen domains and exact origins before release.

## Known release gates

No exact custom domain, external service credentials, Supabase project, recovery/backup proof, managed Redis, managed RabbitMQ, or approved clean commit has been supplied. The live local RabbitMQ DLQ count was 1,349 ready messages, with no consumer/unacked messages at the prior read-only sample; cause remains unknown. Do not replay or purge. Generic external provider writes, live Telegram delivery, and staging readiness have not been established.

## References

- [Render Blueprint specification](https://render.com/docs/blueprint-spec) and [Cron Jobs guidance](https://render.com/docs/cronjobs).
- [Vercel monorepo setup](https://vercel.com/docs/monorepos) and [build/root-directory settings](https://vercel.com/docs/builds/configure-a-build).
- [Supabase PostgreSQL connections](https://supabase.com/docs/guides/database/connecting-to-postgres) and [pooling modes/limits](https://supabase.com/docs/guides/database/connecting-to-postgres/pooling-and-limits).
