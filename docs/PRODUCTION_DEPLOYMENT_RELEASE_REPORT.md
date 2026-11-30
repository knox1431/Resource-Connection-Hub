# Production deployment release report

**Release classification: BLOCKED / NOT DEPLOYED.** Prepared 30 November 2026 (Asia/Kolkata). No production services were created or changed.

| Area | Status | Evidence / blocker |
|---|---|---|
| Release commit | BLOCKED | Current branch `feat/knox/order-to-procurement`; HEAD `6e12f0de72d951f9a1eb23b43fac410dd1700f0c`; working tree has extensive uncommitted work. No clean reviewed release commit exists. |
| Domains | BLOCKED | Actual tenant, admin, and API domains were not supplied. No invented domains were configured. |
| Vercel projects | NOT DEPLOYED | No Vercel connector/account/project available. Root directories and env requirements documented. |
| Render services | NOT DEPLOYED | No Render connector/workspace available. `render.yaml` prepared but not applied. |
| Supabase | NOT CONFIGURED | No project, app roles, connection URL, backup or restore proof supplied. No migration was run against a hosted database. |
| Redis/RabbitMQ | BLOCKED | No managed endpoints/credentials. Local DLQ prior read-only observation: 1,349 ready, zero consumers/unacked; cause unresolved. No replay/purge. |
| API, worker, scheduler image | BLOCKED | Workflow and Render Blueprint now support one GHCR image digest. The workflow has not been dispatched; choose a reviewed commit, publish the image, add Render registry credential, and replace the digest placeholder before syncing. |
| Database schema | NOT DEPLOYED | Expected head `0022_platform_incidents`; local disposable upgrade/re-downgrade/re-upgrade passed. Hosted revision/backup unknown. |
| API health/heartbeats | NOT TESTED HOSTED | Local disposable service liveness/build checks only. |
| Auth/CORS/cookies | NOT TESTED HOSTED | Existing code uses audiences `rch-tenant-portal` and `rch-super-admin`; production CORS now requires explicit exact origins. Actual domain-dependent browser behavior not tested. |
| Frontends | NOT DEPLOYED | Local builds/typechecks passed before this deployment-specific build run; build with a reserved test API origin is running. No production bundle/hosted verification yet. |
| Monitoring | BLOCKED | No exporter, collector, Sentry, or alert delivery destination configured. Sentry variable is not supported in current code. |
| Backup/restore and rollback | NOT TESTED | No Supabase recovery point or staging restore drill available. |
| External providers/Telegram | NOT TESTED | No live provider credentials or Telegram message was used for deployment validation. |

## Prepared changes

- `render.yaml` describes image-pinned API, continuous worker and scheduler services, shared protected secrets, and dashboard-only values for actual service URLs/domains. A manual GitHub Actions workflow publishes one backend image for an explicitly reviewed SHA.
- API Docker entrypoint honors Render `PORT` and uses `exec` so signals reach Uvicorn.
- Production CORS configuration no longer substitutes placeholder hostnames.
- Both frontends require `NEXT_PUBLIC_API_BASE_URL` in production builds; OAuth redirect URI no longer defaults to localhost.
- Deployment, environment, migration, smoke, and rollback procedures are documented in the companion runbooks.

## Release decision

Do not deploy until the Git tree is reviewed and committed, domains and hosted account resources are selected, secret values are provisioned in the right services, Supabase recovery is verified, a single immutable backend image digest is selected, the live DLQ is triaged, and staging passes the deployment smoke and functional suites. This report makes no claim of production readiness.
