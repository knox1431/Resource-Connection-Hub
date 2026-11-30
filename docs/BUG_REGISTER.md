# Focused defect register — 30 November 2026

| ID | Severity | Root cause | Correction | Evidence / remaining limit |
|---|---|---|---|---|
| RCH-01 | High | Compose used legacy combined frontend and API/worker/scheduler image definitions could drift. | Compose now builds split Tenant and Super Admin portals; backend services use a shared image. | Disposable image identity and health/heartbeat checks passed. Existing live containers were not replaced. |
| RCH-02 | High | Super Admin module pages were missing and overview repeated unrelated tables. | Added independent routes, operational APIs, page-specific data and pagination. | Browser verified direct navigation and reload; automated tests rerunning. |
| RCH-03 | High | Mapping activation trusted client-side dry-run state. | Backend verifies successful dry-run fingerprint against mapping version/rules. | Regression coverage exists; final run pending. |
| RCH-04 | High | Alembic environment omitted Telegram metadata; schema comparison risked table-removal suggestions. | Imported model metadata and added migration `0022_platform_incidents`. | Disposable migration upgrade/downgrade/re-upgrade passed; schema comparison no longer proposes table removals. |
| RCH-05 | Medium | Provider fixture used blocked placeholder endpoint and generic REST config serialization assumed object fields. | Fixtures use isolated test hosts and serializers normalize supported config shapes. | Regression tests added; final run pending. Destination restrictions remain enabled. |
| RCH-06 | Medium | Degraded health could return success and expose dependency exception details. | Health response uses 503 on degraded status and redacts dependency detail. | Automated checks in final suite; local live stack predates source rebuild. |
| RCH-07 | High | Alert actions were client-only and did not persist. | Added platform incident records and authorized state transitions. | Browser verified acknowledge/snooze/resolve persistence in disposable database; no DLQ replay. |
| RCH-08 | High | Live DLQ backlog is large and unexplained. | No destructive change made; preserve evidence for investigation. | 1,349 ready messages, zero consumer/unacked at sample. Cause unresolved; replay is not verified safe. |
| RCH-09 | Medium | Test provider injected delayed faults in a way that could affect later requests. | Fault state is claimed atomically under a lock. | Regression test added; final suite pending. |
| RCH-10 | Medium | Redacted exception formatting could stringify URL/token values after filtering. | Redaction filter and Telegram API error normalization now redact tokenized URLs/provider detail. | Regression tests added; final suite pending. |

No observed defect authorizes claiming generic provider write support, live Telegram delivery, or physical fulfillment.
| RCH-11 | Medium | A live Odoo test silently loaded credentials from ignored `.env.local`; its health expectation failed against `localhost:8069`. | Test now requires explicit `RCH_RUN_LIVE_ODOO_TESTS=1`; migration tests resolve Alembic config independently of current directory. | Full suite passed with live Odoo deselected. No write was performed in the initial probe; live-provider health remains NOT VERIFIED. |
