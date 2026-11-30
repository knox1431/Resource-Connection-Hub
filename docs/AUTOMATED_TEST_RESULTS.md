# Automated verification results

**Run date:** 30 November 2026. **Environment:** local development checkout; tests use disposable PostgreSQL database(s) and test provider. No production data or credentials.

| Check | Status | Result |
|---|---|---|
| Docker Compose config (`app` + `test`) | PASS | Configuration parsed successfully. |
| Docker image builds | PASS | `docker compose build backend tenant super-admin`; all three images built. Docker used the classic builder because buildx is unavailable. Running developer containers were left untouched. |
| Tenant portal typecheck and production build | PASS | `npm run typecheck && npm run build`; 12 product routes generated. Next emitted a non-fatal workspace-root warning due to the legacy root lockfile. |
| Super Admin typecheck and production build | PASS | `npm run typecheck && npm run build`; all nine admin routes plus login generated. Next emitted a non-fatal workspace-root warning due to the legacy root lockfile. |
| Backend targeted regression suites | PASS | 25 passed across system error/redaction, portal separation, mapping, workflow, Telegram, and Super Admin. |
| Disposable migration 0022 upgrade/downgrade/re-upgrade | PASS | Verified independently of the developer database. |
| Schema metadata comparison | PASS WITH REVIEW | No table removals; remaining index/constraint candidates require review. |
| Dependency audit | PASS | Both portal production dependency audits reported zero vulnerabilities after PostCSS override. |
| Full backend suite | PASS | `pytest -q tests -k 'not test_live_odoo18_connectivity_models_pagination_and_discovery'`: 239 passed, 1 live Odoo test deselected, 45 warnings in 163.62 seconds. The live test now requires explicit `RCH_RUN_LIVE_ODOO_TESTS=1`. |

The complete automated suite passed with the explicitly live Odoo test deselected. Warnings include dependency deprecations for Starlette/httpx, Pika blocking adapter, and Alembic path configuration. Automated checks do not establish visual or manual browser behavior; see `MANUAL_BROWSER_TEST_RESULTS.md`.

## Explicitly excluded live-provider check

An initial unrestricted run discovered credentials in the ignored local `.env.local` and contacted `http://localhost:8069` for the Odoo live-read test. The connection returned HTTP 200, but the test's expected authenticated healthy response was false. No write operation was performed. To prevent implicit access to a locally configured provider, the test now requires `RCH_RUN_LIVE_ODOO_TESTS=1`; it was deselected from the passing suite. Investigate against an explicitly designated disposable Odoo instance before opting in.

The two migration tests that previously depended on launching pytest from `backend/` now load the Alembic config relative to their source files; the full run from the backend directory passed those cases.


## Hosted deployment preparation checks

| Check | Status | Evidence |
|---|---|---|
| Render Blueprint syntax | PASS (YAML parse only) | Parsed `render.yaml` and confirmed API + worker + continuous scheduler declarations. Render service validation was not available because no Render workspace/CLI is connected. |
| API Render port | PASS (local container) | Disposable backend image bound to `PORT=18765`; `/health` returned expected 503 with all three managed dependencies absent. Container stopped after check. |
| Production frontend bundles | PASS | Both Next production builds used reserved `https://api.example.invalid`; scans of `.next/static` found no `localhost:8000`, `localhost:3000`, or `localhost:3001` URLs. |
| Production configuration | PASS | `backend/tests/test_phase5e1a_jwt_config.py`: 8 passed, including rejection of implicit local CORS defaults. |
| Hosted deployment | NOT TESTED | No external projects, domains, connection URLs, or deployment credentials available. |
