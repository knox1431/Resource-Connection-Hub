# RCH — System Regression Results

**Date:** 2026-11-30

## 1. Automated Tests Passed (Latest Run)
- **System Error Audit & Portal Auth & Protocols (`pytest`):** **14 passed, 0 failed** in `5.59s`
  - `tests/test_system_error_audit.py` (3/3): placeholder & invalid URL rejection, granular 7-check DNS/timeout/TLS/auth/retry verification, Local Test Provider verification without external DNS.
  - `tests/test_portal_separation_auth.py` (4/4): strict JWT audience isolation (`rch-tenant-portal` vs `rch-super-admin`), `403` for tenant owners on Super Admin login, host-only `rch_admin_refresh_token` cookie/rotation/reuse/CSRF/logout, production CORS/audience validation.
  - `tests/test_generic_protocols.py` (4/4): generic REST/GraphQL/SOAP adapters & XXE rejection.
  - `tests/test_module3_auth_manager.py` (3/3): encrypted credentials, OAuth2 PKCE, OAuth2 client credentials, tenant isolation.
- **Full Backend Regression Baseline (prior to Step 8 test addition):** `233 passed, 0 failed` in `149.75s`.
- **Tenant Portal (`frontend/tenant/`):** `npx tsc --noEmit` & `npm run build` — **PASSED** (14/14 routes).
- **Super Admin Portal (`frontend/super-admin/`):** `npx tsc --noEmit` & `npm run build` — **PASSED** (5/5 routes).

## 2. Live HTTP Checks
- `http://localhost:8000/health` -> HTTP `200`
- `http://localhost:3000/connections` -> HTTP `200`
- `http://localhost:3001/` -> HTTP `200`

## 3. Not Tested / Blocked
- **Manual Browser Testing:** **NOT TESTED** (`chrome_devtools` MCP is unavailable in this environment).
- **Live External SaaS Endpoints:** **BLOCKED** for unconfigured external accounts in this session; Local Test Provider verified via automated tests.
