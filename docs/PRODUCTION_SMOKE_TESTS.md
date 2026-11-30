# Production smoke tests — safe, read-only

Run only after an approved release. Do not use registration, data writes, procurement approvals, synchronization triggers, tenant suspension, credential rotation, deletion operations, webhook test messages, or queue replay in production. Those tests belong in isolated staging.

## External availability

- [ ] Open the actual Tenant and Super Admin origins over HTTPS; validate certificates and expected portal shells.
- [ ] Open the actual API `/health`; expect HTTP 200 only when Postgres, Redis, RabbitMQ all pass. On degraded dependencies expect 503 and generic `unavailable` details.
- [ ] Inspect Render service status/logs; verify API/worker/scheduler `RENDER_GIT_COMMIT` is the approved SHA.
- [ ] Confirm one scheduler heartbeat and worker heartbeat in platform diagnostics; check queue consumer count and ready/unacked counts read-only.
- [ ] Review alerting/telemetry delivery and secret-free logs.

## Authentication and browser

Use pre-provisioned authorized production smoke accounts with read-only access. Do not create accounts or mutate permissions.

- [ ] Tenant login and an authorized read-only overview request; refresh/logout only if explicitly accepted as account-session side effects.
- [ ] Admin login with an existing platform-admin smoke identity and a read-only audit/overview request.
- [ ] Confirm tenant JWT is rejected by a Super Admin endpoint and admin token is rejected by tenant authorization as expected.
- [ ] Verify HttpOnly, Secure refresh cookie attributes, CSRF origin behavior, and refresh failure/logout. Check browser network for exact origin CORS and credential inclusion.
- [ ] Directly load and refresh representative routes from both apps; inspect console, failed requests, and production bundles for localhost endpoints.

Record checks as PASS/FAIL/BLOCKED with timestamp, region, commit, build identity, and redacted evidence. Hosted smoke tests have not been run.
