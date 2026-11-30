# Production environment variable matrix

Names below are the actual application keys/aliases in `backend/app/core/config.py`, `docker-compose.yml`, and the split Next.js apps. The brief's suggested `APP_ENV`, `APP_SECRET_KEY`, `TENANT_JWT_AUDIENCE`, `CORS_ALLOWED_ORIGINS`, and `SENTRY_DSN` are not current setting names. Do not create secrets in a Vercel project.

| Variable | Service | Secret? | Required? | Safe default / guidance |
|---|---|---:|---:|---|
| `RCH_ENV` | API, worker, scheduler | No | Yes | Set `production`; default `development` is unsafe for deployment. |
| `RCH_APP_NAME` | API | No | No | `Resource Coordination Hub`. |
| `RCH_LOG_LEVEL` | API, worker, scheduler | No | No | `INFO`. |
| `RCH_PUBLIC_BASE_URL` | API | No | Yes for Telegram webhook | Final HTTPS API origin; current config defaults unset. |
| `RCH_CORS_ORIGINS` | API | No | Yes | Exact tenant/admin origins. Production rejects the local defaults; no wildcard. |
| `RCH_JWT_SECRET` | API, worker, scheduler | **Yes** | Yes | Render generates one shared value; must be >=32 bytes and not development default. Preserve across all processes. |
| `RCH_JWT_AUDIENCE_TENANT` | API and token consumers | No | Yes | `rch-tenant-portal`. |
| `RCH_JWT_AUDIENCE_ADMIN` | API and token consumers | No | Yes | `rch-super-admin`, distinct from tenant audience. |
| `RCH_JWT_ISSUER` | API and token consumers | No | No | `rch-api`. |
| `RCH_ACCESS_TOKEN_EXPIRE_MINUTES` | API | No | No | Code default 15; keep short. |
| `RCH_REFRESH_TOKEN_EXPIRE_DAYS` | API | No | No | Code default 7. |
| `RCH_REFRESH_RATE_LIMIT_RPM` | API | No | No | Code default 30. |
| `RCH_ENCRYPTION_KEY` | API, worker, scheduler | **Yes** | Yes | Render generates Fernet-format key; identical across services. The known local development fallback is rejected outside development/test/local. Rotation requires a planned keyring migration. |
| `RCH_ENCRYPTION_KEY_VERSION` | API, worker, scheduler | No | Yes | `v1`; advance only with coordinated rotation. |
| `RCH_PREVIOUS_ENCRYPTION_KEYS` | API, worker, scheduler | **Yes** | Only during rotation | Optional comma-separated `version:key`; protect and remove after re-encryption verification. |
| `DATABASE_URL` | API, worker, scheduler, migration job | **Yes** | Yes | Supabase `postgresql+psycopg://...` with TLS and appropriate direct/session-pooler host. Separate migration role preferred. |
| `DB_POOL_SIZE` | API, worker, scheduler | No | No | Blueprint sets 3. Budget across all instances/roles and provider limits. |
| `DB_MAX_OVERFLOW` | API, worker, scheduler | No | No | Blueprint sets 0. |
| `DB_POOL_RECYCLE` | API, worker, scheduler | No | No | Code default 300 seconds. |
| `DB_POOL_TIMEOUT` | API, worker, scheduler | No | No | Code default 30 seconds. |
| `REDIS_URL` | API, worker, scheduler | **Yes** | Yes | Authenticated TLS `rediss://` URL from managed service. |
| `RABBITMQ_URL` | API, worker, scheduler | **Yes** | Yes | Authenticated TLS `amqps://` URL with the correct vhost. |
| `RCH_ALLOW_LOOPBACK_TEST_PROVIDER` | Backend processes | No | No | `false`; never enable in production. |
| `RCH_SYNC_INLINE_IN_TESTS` | Backend tests only | No | No | `false`; do not set in hosted services. |
| `RCH_SCHEDULER_LOCK_TTL_SECONDS` | Scheduler | No | No | Code default 30 seconds; coordinate with scheduler interval. |
| `RCH_SCHEDULER_INTERVAL_SECONDS` | Scheduler | No | No | Code default 5 seconds; assess external rate limits before changing. |
| `RCH_STALE_EVENT_TIMEOUT_SECONDS` | Scheduler/worker | No | No | Code default 300 seconds. |
| `RCH_STALE_RUN_TIMEOUT_SECONDS` | Scheduler/worker | No | No | Code default 600 seconds. |
| `RCH_WEBHOOK_MAX_BYTES` | API | No | No | Code default 1 MiB; retain bounded request bodies. |
| `RCH_WEBHOOK_RATE_LIMIT_RPM` | API | No | No | Code default 120; validate at expected traffic. |
| `RCH_WEBHOOK_HUBSPOT_MAX_AGE_SECONDS` | API | No | No | Code default 300 seconds. |
| `RCH_WEBHOOK_TEST_MAX_AGE_SECONDS` | API | No | No | Code default 300 seconds; test webhook key only. |
| `RCH_TRUSTED_PROXIES` | API | No | No | Empty. Setting is declared but no proxy-trust behavior is currently wired; do not rely on it for security. |
| `RCH_ALLOWED_TEST_HOSTS` | Backend processes | No | No | Empty; production allowlist is always empty in code. |
| `OTEL_SERVICE_NAME` | each backend process | No | No | Use `rch-api`, `rch-worker`, `rch-scheduler` respectively. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | each backend process | No | Optional | Empty disables export. Configure only with an approved collector. |
| `NEXT_PUBLIC_API_BASE_URL` | Vercel Tenant + Super Admin | No (public) | Yes | Actual HTTPS API origin, set separately for Preview/Staging and Production. Never put credentials in this URL. |

### Config not currently supported as global env

Provider OAuth client settings are configured per tenant connection, not through global Salesforce/SAP/Odoo env aliases. Telegram bot tokens are tenant-owned and encrypted in the database; the server uses `RCH_PUBLIC_BASE_URL` to register webhook URLs. Repository search found no implemented email sender, S3/Supabase Storage integration, uploaded business files, or Sentry DSN setting. Do not configure a fictional integration; implement and review one if required by product operations.

Render's Blueprint generates the JWT and encryption secrets and prompts for `sync:false` values. Verify generated keys once, set the same secret values for API/worker/scheduler, and retain them securely across redeploys.
