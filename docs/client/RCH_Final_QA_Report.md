# RCH Final Tenant Portal QA and Release Verification

**Run date:** 30 November 2026 (local sandbox)

**Environment:** isolated local API and PostgreSQL databases; disposable browser profiles; non-production Local Test Provider; no production writes

**Report scope:** final verification requested in the staging-launch, complete tenant-portal QA, and client-guide instructions.

## Release classifications

| Area | Classification | Basis |
|---|---|---|
| Tenant Portal | **TENANT PORTAL VERIFIED WITH LIMITATIONS** | All 12 routes opened directly and after refresh at desktop, tablet, and mobile sizes; navigation and session checks passed; isolated backend workflow and backend regression passed. Live third-party provider and Telegram delivery were unavailable. |
| Super Admin | **SUPER ADMIN VERIFIED WITH LIMITATIONS** | All 9 routes opened directly and after refresh at all three viewport sizes; navigation and persisted sandbox activity views passed. Hosted staging operations and production infrastructure controls were not available. |
| Integration workflow | **INTEGRATION WORKFLOW VERIFIED WITH LIMITATIONS** | SO-RCH-001 completed against isolated database records and Local Test Provider fixtures. Telegram approval used mock transport; no real CRM/IMS/VMS write or live Telegram message was tested. |
| Overall demo readiness | **LOCAL SANDBOX DEMO READY WITH LIMITATIONS** | A reproducible local workflow and matching portal/admin views are available. This is not a staging deployment or production release approval. |
| Staging / production | **NOT VERIFIED / NOT READY TO CLAIM** | No staging URLs, Vercel/Render/Supabase deployment credentials, or live provider/Telegram credentials were present. No deployment was performed. |

## Passed

### Routes, navigation, sessions, and viewports

Browser automation ran in Google Chrome with extensions disabled and a fresh profile. Every route below was opened by URL and refreshed in desktop (1440×900), tablet (768×1024), and mobile (390×844) viewports. All route responses and refresh responses were HTTP 200. All route measurements reported no horizontal overflow. Login was tested through the form; the access session and organization context survived refresh. Tenant and Super Admin navigation clicks were separately exercised, including the mobile tenant menu and a dynamic connection detail link.

| Portal | Route | Direct + refresh | Desktop / tablet / mobile | Navigation click |
|---|---|---:|---:|---:|
| Tenant | `/` | Pass | Pass | Pass |
| Tenant | `/connections` | Pass | Pass | Pass |
| Tenant | `/connections/{id}` | Pass | Pass | Pass |
| Tenant | `/discovery` | Pass | Pass | Pass |
| Tenant | `/mappings` | Pass | Pass | Pass |
| Tenant | `/sync` | Pass | Pass | Pass |
| Tenant | `/catalog` | Pass | Pass | Pass (Quick jump) |
| Tenant | `/workflows` | Pass | Pass | Pass |
| Tenant | `/identity-review` | Pass | Pass | Pass |
| Tenant | `/stock-policies` | Pass | Pass | Pass |
| Tenant | `/telegram` | Pass | Pass | Pass |
| Tenant | `/audit` | Pass | Pass | Pass |
| Super Admin | `/` | Pass | Pass | Pass |
| Super Admin | `/tenants` | Pass | Pass | Pass |
| Super Admin | `/integrations` | Pass | Pass | Pass |
| Super Admin | `/synchronization` | Pass | Pass | Pass |
| Super Admin | `/workflows` | Pass | Pass | Pass |
| Super Admin | `/deletion-tickets` | Pass | Pass | Pass |
| Super Admin | `/infrastructure` | Pass | Pass | Pass |
| Super Admin | `/alerts` | Pass | Pass | Pass |
| Super Admin | `/audit` | Pass | Pass | Pass |

**Browser evidence:** 36 tenant route × viewport direct/reload cases and 27 Super Admin route × viewport cases passed. Tenant browser collection observed 414 API responses, all HTTP 200; Super Admin observed 43, all HTTP 200. Navigation recheck passed all 10 tenant sidebar routes, Catalog Quick jump, a dynamic connection detail link, the mobile menu route, and all 9 Admin links. The clean-profile check returned HTTP 200 for both `/icon.svg` endpoints and had no console or page errors; `/sync` did not produce a hydration warning. Browser logs contained transient `net::ERR_ABORTED` requests during route transitions; these were navigation cancellations, not HTTP error responses.

### Major tenant actions and persisted workflow

| Scenario | Result | Evidence / limits |
|---|---|---|
| Fresh disposable tenant registration, login, refresh, logout, and protected access | Pass | Browser registered a fresh synthetic tenant through the form, confirmed `/auth/me` returned HTTP 200 and the backend overview loaded, refreshed with organization context intact, logged out, and verified `/connections` returned to the sign-in form. Invalid organization slug was rejected by browser validation; a valid slug was accepted. |
| Tenant isolation and cross-tenant authorization | Pass in backend security regression coverage | Isolation checks cover tenant-owned connection, mapping, synchronization, catalog, workflow, approval, audit, and governance paths. UI routes were rendered under an authenticated tenant context. |
| Dashboard values and recent activity | Pass | UI requests used persisted overview/activity APIs; sample overview showed 3 connections, 8 runs, 1 workflow and audit activity for the isolated demo organization. Counts are fixture-specific. |
| Connection lifecycle and validation | Pass in sandbox/backend coverage | Connection create/update, verification/health, credential validation, and disconnect behavior were covered against disposable sandbox records. No real provider endpoint was contacted. |
| Discovery and mapping | Pass in sandbox/backend coverage | Valid/invalid dry-runs, type/required-field validation, version activation and history were covered. The captured empty discovery state is labeled as such; fixture capability is not represented as live provider discovery. |
| Manual synchronization and idempotency | Pass in backend regression | Duplicate events, webhook idempotency, outbox/sync handling, retry and partial-processing scenarios are represented in tests. No shared DLQ was purged or replayed. |
| SO-RCH-001 workflow | Pass | `test_so_rch_001_crm_ims_vms_approval_receipt_and_admin_monitoring` passed against the isolated QA database. Synthetic order quantity 10 minus available inventory 3 yielded shortage 7; authorized mock approval, sandbox proposal, receipt, workflow completion, audit, and final inventory assertions passed. |
| Telegram mock notification / approval | Pass (mock only) | Mock transport and callback authorization/duplicate behavior were covered. Unauthorized callback was rejected; authorized callback advanced the test workflow. No Telegram message was delivered. |
| Deletion ticket | Pass (non-executing) | Disposable pending tenant-data ticket was persisted and visible with audit history. Ticket was not executed and no user or shared data was deleted. |
| Super Admin consistency | Pass for isolated persisted records | Overview, tenant, integration, sync, workflow, alert, health, deletion, and activity APIs were HTTP 200 and displayed the same sandbox workflow activity. |

### API paths observed in the browser

All observed calls returned HTTP 200 in the route collection. This is the set of paths seen in browser requests; backend tests separately exercised mutation, validation, authorization, and error paths.

**Tenant:** `/api/v1/overview`, `/api/v1/connectors`, `/api/v1/integrations/adapters`, `/api/v1/connections`, `/api/v1/connections/{id}`, `/api/v1/connections/{id}/capabilities`, `/api/v1/connections/{id}/credentials`, `/api/v1/connections/{id}/definitions`, `/api/v1/mappings`, `/api/v1/sync/runs`, `/api/v1/sync/events`, `/api/v1/canonical/customers`, `/api/v1/canonical/sales-orders`, `/api/v1/canonical/external-links`, `/api/v1/workflows/executions`, `/api/v1/identity-resolution/ambiguities`, `/api/v1/ownership/policies`, `/api/v1/ownership/conflicts`, `/api/v1/telegram/integration`, `/api/v1/telegram/account-link`, `/api/v1/governance/coverage`, `/api/v1/governance/collected-data`, `/api/v1/governance/policies`, `/api/v1/governance/deletion-requests`, `/api/v1/memberships`, and `/api/v1/audit-events`.

**Super Admin:** `/api/v1/super-admin/overview`, `/api/v1/super-admin/tenants`, `/api/v1/super-admin/integrations`, `/api/v1/super-admin/synchronization`, `/api/v1/super-admin/workflows`, `/api/v1/super-admin/deletion-requests`, `/api/v1/super-admin/health`, `/api/v1/super-admin/alerts`, and `/api/v1/super-admin/activity`.

**Backend mutation and negative paths exercised by the test suite:** auth `POST /api/v1/auth/register|login|refresh|logout` and `GET /api/v1/auth/me`; connections create, credentials, definitions, definition activation, adapter execution, invalid/unauthorized connection access; mapping create, review, dry-run (`POST /api/v1/mappings/{id}/test`), activate/deactivate/history; `POST /api/v1/connections/{id}/discover`; `POST /api/v1/sync/runs`, checkpoint reads, event replay, signed webhook delivery and duplicate delivery; `POST /api/v1/workflows/order-to-procurement` and authorized/unauthorized Telegram approval callbacks; tenant deletion-ticket create/detail and Super Admin approve/retry; Telegram bot connect, chat discover/connect, preference update, mock test, disconnect, account link, and callback webhook. These are automated backend-test operations, not all browser form submissions.

### Regression and build results

| Check | Result |
|---|---|
| Backend suite against isolated regression database | **241 passed, 1 deselected, 47 warnings** (182.82 s). The deselected case requires live Odoo connectivity. Warnings were emitted and not suppressed. |
| Focused SO-RCH-001 sandbox workflow test | **1 passed, 4 warnings** (13.07 s). |
| Tenant frontend TypeScript check | Pass (`npm run typecheck`, rerun after slug validation fix) |
| Super Admin frontend TypeScript check | Pass (`npm run typecheck`) |
| Tenant production build | Pass (`next build`, 15 routes; rerun after slug validation fix) |
| Super Admin production build | Pass (`next build`, 14 routes) |
| Alembic database revision | `0022_platform_incidents` (head) on the isolated QA database |

The initial tenant build collided with its temporary dev server because both used the same generated `.next` directory. The disposable build copy was recreated separately and the production build then passed. No source assertion or build warning was weakened to obtain the pass.

## Failed

**No final product test failed in the completed isolated run.** One intermediate browser attempt returned HTTP 500 after the temporary build/dev collision removed its generated route manifest. The temporary server was stopped, the build copy isolated, and a clean browser/server rerun passed. This was a test-harness collision, not a source defect.

No responsive overflow or reproducible `/sync` hydration warning was found. The initial clean-profile registration run exposed an invalid HTML `pattern` expression for organization slugs under Chrome's newer `v` regular-expression mode. The pattern now expresses the same accepted slug characters using a literal hyphen outside the character class. A second registration run verified rejection of an invalid slug, acceptance of a valid slug, successful registration, and zero console errors. The initial route run also exposed favicon 404s; tenant and Super Admin `icon.svg` assets were added to the existing visual language, and the clean recheck observed HTTP 200 for both with zero console errors. No layout redesign was needed because no actual viewport defect was reproduced.

## Skipped or unverified

| Test area | Status | Reason / evidence boundary |
|---|---|---|
| Hosted staging setup or deployment | Skipped | No staging domain, deployment project credentials, or user-provided deployment targets were present. Deployment was explicitly prohibited. |
| Live Telegram message and callback | Skipped | No live test bot credential, public HTTPS callback, or recipient confirmation was configured. Mock transport is not live-delivery evidence. |
| Live CRM / IMS / VMS endpoints and writes | Skipped | No real provider credentials or approved provider sandbox endpoints were present. Only Local Test Provider and isolated fixtures were used. |
| Scheduled sync on a restarted worker, durable broker acknowledgment/recovery | Unverified at runtime | Scheduler/checkpoint/retry behavior is covered by automated tests, but a full isolated broker-backed schedule and worker restart/recovery run was not completed. The isolated reltest broker was inspected read-only: `rch.sync.events` had 150 ready messages and 0 consumers; `rch.sync.dlq` had 0 messages and 0 consumers. Neither queue was changed, purged, or replayed. |
| Live Redis availability/rate-limit and external provider timeout/rate-limit behavior | Partially verified in tests; live services unverified | Automated error/idempotency coverage ran in the isolated regression suite. No external provider rate-limit or production service fault was induced. |
| Odoo live connectivity | Skipped | The one explicitly live Odoo test was deselected; it requires external Odoo availability/credentials. |
| Production migrations, deployment, and real deletion execution | Skipped | No production migration/deploy was run. The disposable deletion ticket remains pending; deletion was not executed. |
| Every primary UI form action on every route and viewport | Unverified exhaustively | All routes were directly loaded, refreshed, navigated, and checked responsively. Registration/login, slug validation, navigation, and selected operational screens were interacted with. The complete create/edit/error form matrix was not submitted across all pages and sizes; backend regression tests cover many corresponding API mutations and validation cases. |

## Persistence and safety evidence

- Backend regression and focused workflow tests used separate local disposable databases (`rch_final_regression_20261130` and `rch_final_qa_20261130`).
- The QA schema was at Alembic head `0022_platform_incidents`.
- The SO-RCH-001 test asserted persisted tenant, connection, synchronization, canonical, workflow, approval, purchase proposal, receipt, inventory, and audit outcomes.
- The captured deletion ticket is a synthetic pending request and was never executed.
- Test connections and records are synthetic, scoped to disposable tenants, and labeled sandbox/non-production in the UI.
- Existing demo data and uncommitted work were preserved. No production database, migration, deployment, commit, push, or shared RabbitMQ DLQ operation occurred.

## Remaining limitations

This release has evidence for an isolated local sandbox workflow and responsive portal routes. Backend tests cover operation validation and authorization, but primary UI form actions were not submitted exhaustively on every route/viewport combination. It does not establish hosted staging readiness, real provider interoperability, live Telegram delivery, or worker recovery with a scheduled broker-backed synchronization. Obtain a dedicated staging environment and test credentials, then run the skipped end-to-end checks there before describing the integration as live or approving production use.

## Artifacts

- Client manual: `docs/client/RCH_Tenant_Portal_User_Guide.pdf` (21 pages; includes actual application screenshots and sandbox/live boundaries).
- Reproducible PDF source: `docs/client/build_user_guide.py`.
- Screenshot evidence: `docs/client/screenshots/`.
- This verification report: `docs/client/RCH_Final_QA_Report.md`.
