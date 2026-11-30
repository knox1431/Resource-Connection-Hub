# Direct production rollback runbook

Rollback has not been exercised against production resources. Use this procedure only under an approved incident/change decision with an incident lead, database owner, and service operator. No staging environment is assumed.

## Before a release

- Record the previous known-good Tenant and Super Admin Vercel deployment IDs and domains.
- Record the previous immutable GHCR digest and source SHA used by API, worker, and scheduler. Confirm the previous trio is a compatible release, not three independently selected images.
- Preserve a versioned snapshot of non-secret runtime configuration and a reference to the secret-manager versions in use. Never put secret values in this runbook or Git.
- Confirm the production database backup/point-in-time recovery capability, retention window, recovery owner, and acceptable recovery point objective. A backup is not considered verified until its restore/recovery procedure and target are known.
- Review whether the previous application version is compatible with the current database schema and queued message format.

## Incident rollback procedure

1. **Declare and contain.** Name the incident lead and database owner. Stop further deploys and automated release activity. If unsafe writes are occurring, use the approved traffic/maintenance control to stop new writes. Record the incident time, current release SHA, frontend deployment IDs, all three backend digests, current Alembic revision, dependency status, and queue counts. Do not record secrets or message payloads.
2. **Choose the recovery path.** Decide whether this is an application/configuration rollback or whether database recovery is required. Prefer rolling the application forward with a fix when the current schema is compatible and data is sound. Database restore requires a separate explicit recovery decision.
3. **Rollback both frontends if needed.** In each Vercel project, promote/reassign traffic to that project's previous known-good production deployment using the provider's supported rollback procedure. Confirm the Tenant and Super Admin domains, project roots, and production API URL are correct. Do not route either portal to a preview deployment or an unverified backend.
4. **Restore backend version as one compatible set.** Select the previous known-good immutable image digest. Apply exactly the same digest to API, worker, and scheduler, or use a documented compatible release set if image digests differ by design. Do not mix new API with old workers or scheduler when schema, payload, or queue contracts may differ. Keep one scheduler active.
5. **Handle in-flight work safely.** Coordinate consumer shutdown/restart with the incident lead. Allow the worker's current synchronous message handling to finish where safe; when its broker connection closes, inspect broker state for unacknowledged messages that may be redelivered. Preserve all ready and DLQ messages. Do not purge, manually acknowledge, republish, or replay messages as a routine rollback step. Check that the chosen worker can safely process the queued message format and that repeated delivery remains idempotent.
6. **Rollback configuration carefully.** Restore the last known-good non-secret configuration values from the approved configuration record, including exact CORS origins, API URL, and service endpoints. Restore secret references by their secret-manager version; never retrieve a value from logs or Git. Apply shared backend settings consistently across API, worker, and scheduler. Do not rotate or replace `RCH_ENCRYPTION_KEY` during an ordinary rollback: stored credentials may only decrypt with the matching key. Preserve the encryption key and key version. JWT secret changes can invalidate active tokens; preserve the intended signing key or explicitly accept and communicate a session reset.
7. **Assess database and migration compatibility.** Record `alembic current` and compare the database revision with both the deployed and selected application versions. If the old application supports the current expanded schema, roll back the app without changing the database. Do not run `alembic downgrade` automatically; downgrade scripts may drop tables or columns and lose business data. Prefer a forward fix when safe. If the schema cannot be used by any safe application version, stop and obtain explicit approval for a database recovery plan.
8. **If restoring a backup is approved, account for lost writes.** Freeze writes and record the backup/point-in-time recovery target before restore. Restoring an older backup can discard every committed write after that recovery point, including legitimate tenant changes, workflow transitions, credentials, audit records, and outbox state. The database owner and incident lead must agree on the recovery point, expected data loss, and any separately approved reconciliation plan before cutover. Restore to a separate target where supported, validate revision and integrity there, then cut over only after approval. Never overwrite the active database as an exploratory step.
9. **Verify the rolled-back release.** Confirm the deployed backend digest set is compatible and identical where required; confirm frontend deployment IDs and API origin; check `/health`, database/Redis/RabbitMQ status, worker heartbeat, single scheduler heartbeat/lock, queue consumer count, unacknowledged and DLQ counts, and redacted logs. Run only the approved read-only production smoke checks with dedicated accounts. Do not trigger workflows, syncs, queue actions, or provider writes to “prove” recovery.
10. **Record the outcome.** Capture timeline, selected image/config versions, database revision/recovery point, known write loss, queue counts before/after, verification results, approval owners, and follow-up actions. Keep evidence redacted.

## Recovery rules

- Never use automatic Alembic downgrade as the default database rollback.
- Never restore a backup without an explicit decision about writes after that backup and their possible loss.
- Never deploy incompatible API, worker, and scheduler versions together.
- Never delete or purge production queue or DLQ messages as a routine rollback step.
- Never change the encryption key as part of an ordinary application rollback.
- Do not claim rollback readiness until previous immutable images, frontend deployments, configuration references, and a recoverable database target are actually recorded and accessible.
