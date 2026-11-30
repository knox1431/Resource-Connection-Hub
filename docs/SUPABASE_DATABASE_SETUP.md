# Supabase PostgreSQL setup

## Connection choice

RCH uses SQLAlchemy with psycopg 3 and a bounded application-side pool (`DB_POOL_SIZE=3`, `DB_MAX_OVERFLOW=0` in the Render Blueprint; tune after measuring). API, worker, and scheduler are persistent processes. Prefer a direct Supabase connection when the Render network supports its IP family; otherwise use the Supabase **session pooler**. Avoid transaction pooling for these persistent workers until session semantics and driver behavior have been tested. Supabase documents that transaction pooling does not retain session state; RCH currently uses normal SQLAlchemy transactions and does not intentionally use LISTEN/NOTIFY, but future drivers/extensions must recheck compatibility.

Use the Supabase Dashboard's generated connection string and ensure TLS is required. The application driver URL should use SQLAlchemy's psycopg dialect, e.g. `postgresql+psycopg://...` with `sslmode=require`. URL-encode reserved characters in passwords. Keep this value only in Render's secret environment field; never commit or paste it into the Vercel projects.

## Role and least privilege

Create a dedicated application role with only privileges required for application DML, schema usage, sequences, and migrations. Prefer a separate migration role for DDL; run it only in the one-off migration job, then use the constrained runtime role for API/worker/scheduler. Review required permissions against every Alembic migration and bootstrap/provisioning operation before production. Do not use Supabase's default project owner role as the app runtime credential.

## Before migration

1. Confirm the target Supabase project/ref and environment.
2. Record current `alembic_version` and inspect schema without changing it.
3. Obtain a verified backup/recovery point and document restore owner/time.
4. Review migration chain `0001`–`0022`; inspect every `upgrade()` path for table/column/index changes and data backfills. Downgrade functions are destructive and are not production rollback.
5. Run `alembic upgrade head` once using the reviewed release image and migration role; verify head `0022_platform_incidents` and run read-only checks.
6. Verify a restore plan in a separate project before production launch.

No Supabase project, production role, backup, or restore drill is currently configured or verified. Never point local tests at the target project.
