# RCH — System-Wide Error Audit

**Date:** 2026-11-30

**Scope:** Tenant Portal (`frontend/tenant/`), Super Admin Portal (`frontend/super-admin/`), FastAPI Backend (`backend/app/`), Connector Registry, and Docker Compose runtime.

---

## 1. Audited Issues & Fixes

| Issue | Root Cause | Affected Component | Fix | Test | Result |
| --- | --- | --- | --- | --- | --- |
| `DNS resolution failed for outbound host 'api.example.com'` in Connection Wizard | `providerMetaByKey` in `connections/page.tsx` pre-filled `defaultUrl` with `"https://api.example.com"`, `"https://api.example.com/graphql"`, `"https://api.example.com/soap"`, and `"https://your-company.erpnext.com"`. `selectProvider()` copied `defaultUrl` into `connBaseUrl`, sending placeholder domains to `POST /api/v1/connections`. | Frontend (`frontend/tenant/src/app/connections/page.tsx`) + Backend (`ssrf.py`) | Replaced `defaultUrl` with `""` + `placeholderUrl` for unconfigured external providers; added `isPlaceholderUrl()` client validation; added RFC 2606 / placeholder domain rejection in `validate_outbound_url()` before DNS resolution. | Automated: `test_placeholder_and_invalid_endpoints_rejected` (`pytest`) | **PASS (Automated)** |
| Step 3 Verify showed all 3 checks as `Pending` when `POST /api/v1/connections` failed | `runVerifyStep()` threw before `setConfigSaved(true)` / `setCredsSaved(true)` / `setHealthResult(...)`, leaving all UI badges in `Pending` state. | Frontend (`connections/page.tsx`) + Backend (`auth_manager/schemas.py`, `auth_manager/service.py`) | Expanded Step 3 to 7 granular checks (`Configuration saved`, `Credentials stored`, `DNS resolution`, `Network connection`, `TLS verification`, `Authentication`, `API capabilities`) with `Passed` / `Failed` / `Pending` / `Not applicable` / `Not tested` states and exact failure reasons. | Automated: `test_health_check_granular_checks_dns_timeout_tls_auth_and_retry` | **PASS (Automated)** |
| Stale `rch-frontend` Docker container serving pre-fix bundle on `:3000` | `docker-compose.yml` builds `rch-frontend` with `COPY . .` and no live volume mount. | Infrastructure / Runtime | Stopped `rch-frontend`, rebuilt `backend`/`worker`/`scheduler`, and started `frontend/tenant` (`:3000`) and `frontend/super-admin` (`:3001`). | `curl` HTTP 200 checks on `:8000/health`, `:3000/connections`, `:3001/` | **PASS (HTTP)** |
| Timeout / TLS / Auth errors collapsed into generic `network_error` during health check | `run_connection_health_check` caught `Exception` generically without distinguishing `httpx.TimeoutException` or SSL/TLS handshake errors. | Backend (`backend/app/modules/auth_manager/service.py`) | Added explicit `httpx.TimeoutException` (`timeout_error`) and TLS/SSL detection (`tls_error`) with per-step `checks` breakdown. | Automated: `test_health_check_granular_checks_dns_timeout_tls_auth_and_retry` | **PASS (Automated)** |

---

## 2. Remaining Scans (Inspected, No Executable Defect Found)

- `frontend/tenant/src/app/catalog/page.tsx:317`: `ops@example.com` is a UI `placeholder` attribute only (not a pre-filled value).
- `frontend/tenant/src/app/connections/[id]/page.tsx:855, 866`: `https://provider.example.com/oauth/...` are UI `placeholder` attributes only.
- PostgreSQL `integration_connections` table: inspected 11 rows; zero rows contained `api.example.com` or `your-company.erpnext.com`.

---

## 3. Verification Classification

- **Automated tests passed:** `test_system_error_audit.py` (3/3), `test_portal_separation_auth.py` (4/4), `test_generic_protocols.py` (4/4), `test_module3_auth_manager.py` (3/3).
- **Manually tested in browser:** **NOT TESTED** (`chrome_devtools` MCP unavailable in this environment).
- **Blocked by external service access:** Live third-party SaaS credentials (HubSpot, ERPNext Cloud, Odoo Cloud) not exercised against live external accounts in this audit.
