# Super Admin — Page Ownership & Route Audit

**Date:** 2026-11-30

**Scope:** `frontend/super-admin/` and `backend/app/modules/super_admin/`

---

## 1. Root Cause of Page & Content Duplication

1. **Monolithic Single-Route State Machine:** `frontend/super-admin/src/app/page.tsx` renders all 8 sidebar sections via client state (`useState<NavSection>("overview")`) on `/` instead of dedicated Next.js routes (`/tenants`, `/integrations`, `/synchronization`, `/workflows`, `/deletion-tickets`, `/infrastructure`, `/alerts`, `/audit`).
2. **Literal Component Reuse Across Unrelated Sections:**
   - Line 493: `(section === "overview" || section === "integrations" || section === "synchronization" || section === "workflows")` renders the exact same 8-card **Platform health KPIs** grid.
   - Line 574: `(section === "overview" || section === "tenants" || section === "integrations" || section === "synchronization" || section === "workflows")` renders the exact same **Tenant Operations** table.
   - Consequently, clicking **Integrations**, **Synchronization**, or **Workflows** changes the sidebar highlight while leaving the **Platform KPIs + Tenant Operations** table on screen with **zero** dedicated integration, sync, or workflow tables.
3. **Overview Duplicates Full Module Tables:** `section === "overview"` renders full Infrastructure cards, full Tenant Operations table, and full Recent Platform Activity table simultaneously.
4. **No Persistent Alert Lifecycle:** `criticalAlerts` (lines 296–322) is derived ephemerally in the browser from `overview.infrastructure.services` and `overview.synchronization.dead_letter_events`, with no stable alert ID, occurrence count, timestamps, or Acknowledge/Snooze/Dismiss/Resolve backend persistence.

---

## 2. Route & Section Ownership Inventory

| Sidebar Item / Route | Current Component | Current Data / API | Duplicate Information | Required Unique Information | Existing Defects |
| --- | --- | --- | --- | --- | --- |
| `Overview` (`/`) | `page.tsx` (`section="overview"`) | `/overview`, `/tenants`, `/activity`, `/deletion-requests` | Full Infrastructure cards, full Tenant table, full Activity table | Compact platform KPIs, compact health summary, critical incident summary, recent important activity summary, module links | Loads all 4 endpoints upfront; duplicates 3 full modules |
| `Tenants` (`/tenants`) | `page.tsx` (`section="tenants"`) | `/tenants`, `/tenants/{id}` | Appears identically on Overview, Integrations, Sync, Workflows | Organization list, slug, status, created date, integration health summary, Suspend/Activate, Tenant Detail drawer | No dedicated URL route; Tenant Detail lacks user/role list |
| `Integrations` (`/integrations`) | `page.tsx` (`section="integrations"`) | None dedicated (reuses `/overview` + `/tenants`) | 100% duplicate of KPIs + Tenant Operations | Cross-tenant connections table (tenant, connection name, provider, status, auth, last health check, failure reason, filters) | Missing dedicated backend endpoint & frontend view |
| `Synchronization` (`/synchronization`) | `page.tsx` (`section="synchronization"`) | None dedicated (reuses `/overview` + `/tenants`) | 100% duplicate of KPIs + Tenant Operations | Cross-tenant sync runs table (run ID, tenant, resource, source/dest, started, duration, processed/failed, retry/DLQ status) | Missing dedicated backend endpoint & frontend view |
| `Workflows` (`/workflows`) | `page.tsx` (`section="workflows"`) | None dedicated (reuses `/overview` + `/tenants`) | 100% duplicate of KPIs + Tenant Operations | Cross-tenant workflow executions & pending approvals table (workflow, tenant, status, current step, failure reason) | Missing dedicated backend endpoint & frontend view |
| `Deletion Tickets` (`/deletion-tickets`) | `page.tsx` (`section="deletion_tickets"`) | `/deletion-requests`, `/{approve,reject,retry}` | None | Deletion ticket queue, scope, status, Approve/Reject/Retry actions | Clean functionally; needs its own route |
| `Infrastructure` (`/infrastructure`) | `page.tsx` (`section="infrastructure"`) | `/overview` (`infrastructure` field), `/health` | Full cards duplicated on Overview; alerts duplicated | API, PostgreSQL, Redis, RabbitMQ, Workers, Scheduler heartbeats, latency, last check, diagnostics | Should call `/health` directly and own full diagnostics |
| `Audit Logs` (`/audit`) | `page.tsx` (`section="audit"`) | `/activity?limit=30` | Full table duplicated on Overview | Filterable platform audit log (actor, action, resource, tenant, timestamp, result, correlation ID) | Missing filters and actor/correlation ID columns in UI |
| `Alerts & Incidents` (`/alerts`, planned) | Not implemented | Ephemeral client `criticalAlerts` | Banner duplicated across Overview & Infrastructure | Deduplicated active/resolved alerts with occurrence count, first/last seen, Acknowledge/Snooze/Dismiss/Resolve | Needs `platform_alerts` model, Alembic migration, and endpoints |

---

## 3. Backend Endpoint Gap Summary (`backend/app/modules/super_admin/`)

- **Existing:** `/auth/*`, `/overview`, `/health`, `/tenants`, `/tenants/{id}`, `/tenants/{id}/{activate,suspend}`, `/activity`, `/deletion-requests/*`.
- **Missing for Phase 2–4:**
  - `GET /api/v1/super-admin/integrations` (cross-tenant connection monitoring with tenant/provider/health filters)
  - `GET /api/v1/super-admin/synchronization` (cross-tenant sync runs & DLQ summary)
  - `GET /api/v1/super-admin/workflows` (cross-tenant workflow executions & pending approvals)
  - `GET /api/v1/super-admin/alerts` + `POST /api/v1/super-admin/alerts/{id}/{acknowledge,snooze,dismiss,resolve}` backed by a `platform_alerts` table + Alembic migration.
