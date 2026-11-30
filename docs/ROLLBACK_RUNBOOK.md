# Rollback runbook

Rollback procedure has **not been rehearsed**. Assign an incident lead and database owner before production.

1. Declare incident; stop further deploys and record current release commit/image digests, service logs, queue depths, and DB revision.
2. If application-only and schema-compatible, redeploy the previously verified API, worker, and scheduler commit together. Preserve the same encryption key, JWT secret policy, and service URLs.
3. Do not roll back only the worker or only the scheduler when message/schema contracts changed. Pause message consumption only under an incident plan that prevents unsafe redelivery and backlog growth.
4. Do not run Alembic downgrade as rollback. Multiple downgrade paths drop tables/columns and can irreversibly delete business data.
5. If database restoration is needed, use the verified Supabase recovery/point-in-time restore process into a separate target first; validate revision and representative integrity before any cutover. Restore evidence is currently absent.
6. Verify health, process heartbeats, broker consumer/ack behavior, authentication, and read-only tenant/admin pages. Maintain audit/correlation evidence.
7. Record impact, recovery point/time, queue effects, customer notification decision, and follow-up actions.

Before launch, rehearse this procedure in staging with a disposable database and queue, including an image rollback and backup restore. Never use the local DLQ backlog as rollback material.
