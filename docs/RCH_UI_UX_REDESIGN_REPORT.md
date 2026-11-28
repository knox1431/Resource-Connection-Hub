# RCH — UI/UX Audit and Visual Redesign Report

**Scope Compliance:** This redesign strictly preserved the existing Next.js 15.5.29 + React 19 + TypeScript + vanilla CSS stack. No backend code, database schemas, Alembic migrations, API contracts (`frontend/src/lib/api.ts`), Docker/environment configurations, or Git branches were modified. Zero new features, pages, mock data, or invented metrics were introduced.

---

## 1. Screens Inspected

All **9 application routes** plus the **unauthenticated Sign-in / Register shell** were inspected live against the Docker Compose stack (`http://localhost:3000` backed by `http://localhost:8000` and `http://localhost:8100`) across desktop (`1440×900`), tablet (`768×1024`), and mobile (`390×844`) viewports:

| # | Route | Screen | Authenticated |
|---|---|---|---|
| 0 | `/` (unauthenticated) | Sign-in / Register Organization | No |
| 1 | `/` | Overview | Yes |
| 2 | `/connections` | Connections | Yes |
| 3 | `/connections/[id]` | Connection configuration | Yes |
| 4 | `/discovery` | Capability discovery | Yes |
| 5 | `/mappings` | Field mapping | Yes |
| 6 | `/sync` | Synchronization activity | Yes |
| 7 | `/workflows` | Workflow execution | Yes |
| 8 | `/stock-policies` | Stock policies | Yes |
| 9 | `/audit` | Audit and settings | Yes |

---

## 2. Visual & UX Problems Found (Before Redesign)

1. **Severe horizontal overflow and sidebar crushing:**
   - `.sidebar` had no `flex-shrink: 0` and `.main` lacked `min-width: 0`. Long redacted JSON strings on `/audit` overflowed the table container, crushed the desktop sidebar width, and broke viewport bounds (`1479px` at `1440px` desktop; `1476px` at `768px` tablet and `390px` mobile).
   - Tables had no overflow scroll wrapper, causing horizontal overflow on `/connections` (`870px`), `/sync` (`636px`), `/` (`483px`), and `/audit` (`1476px`) on smaller viewports.
2. **Weak visual hierarchy & raw JSON dominance:**
   - Large multi-line raw JSON textareas (`Register Connector Manifest` on `/connections`, `New Integration Definition` & `Import OpenAPI` on `/connections/[id]`, `Explicit Resource Definitions` on `/discovery`) were expanded by default and dominated vertical page real estate over operational tables and actions.
3. **Unbalanced dashboard & unformatted labels:**
   - Overview rendered 10 raw snake_case metrics (`dead letter events`, `active connector manifests`) in a 3-column grid (leaving an awkward 3+3+3+1 orphan row) with no semantic distinction between healthy zero counts and operational alerts.
4. **Weak empty states & orphaned table headers:**
   - Empty data views rendered bare muted text or orphaned table header rows with zero body rows (e.g., `Data Governance & Minimization Policies (0)` on `/audit`).
   - On `/workflows`, when no canonical sales orders existed yet, the form still rendered an empty `<select>` and disabled submit button without explaining how to populate sales orders.
5. **Missing interaction states & destructive action safeguards:**
   - Buttons had no loading spinners, pressed feedback, or consistent focus-visible rings; forms lacked aligned `.form-footer` action rows.
   - Destructive actions (`Deprecate` manifest, `Revoke Active Credentials`, `Reject` workflow approval, `Compensate Reservation`) fired immediately without a confirmation dialog.
6. **Unclear page scope on `/stock-policies`:**
   - The route titled **Stock policies** manages entity/field source-of-truth ownership policies and conflict resolution rather than stock reorder-point/safety-stock thresholds, which was not clearly explained to operators.
7. **Unusable mobile navigation:**
   - At `768px` and `390px`, the fixed desktop sidebar compressed the main content column with no mobile drawer or top bar.

---

## 3. Design System & Visual Decisions

All styling was consolidated into `frontend/src/app/globals.css`, `frontend/src/app/layout.tsx`, and shared primitives in `frontend/src/components/ui.tsx`:

- **4-Tier Dark Enterprise Palette:** Canvas `#090d14`, Sidebar `#0d131d`, Surface `#111824`, Elevated Surface `#162030`, Subtle borders `#1e293b`, Strong input borders `#304159`.
- **Single Primary Accent + Restrained Semantic Colours:** Primary blue `#3b82f6` reserved for primary CTAs and active navigation; semantic green (`--ok`), amber (`--warn`), red (`--danger`), and info blue (`--info`) used strictly for live statuses, validation badges, and non-production `TEST PROVIDER` warnings.
- **Typography Scale (`Inter` + `JetBrains Mono`):** Loaded via `next/font/google`. `22px` page titles, `15px` section headers, `13.5px` subtitles, `13px` table/form text, `12px` tabular-nums monospace for IDs, URLs, paths, and JSON.
- **4-Point Spacing System:** `--s-1` (`4px`) through `--s-8` (`32px`) applied consistently across page headers, cards, form fields, and `.form-footer` rows.
- **De-Emphasized Advanced JSON Editors:** Introduced `CollapsiblePanel` (`defaultOpen={false}`) for raw JSON/OpenAPI authoring blocks on Connections, Connection configuration, and Capability discovery — preserving 100% of editing functionality without cluttering primary operational flows.
- **Structured States & Safeguards:** Added `LoadingState`, `EmptyState`, dismissible `AlertBanner`, button loading spinners, disabled states, `TableWrap` overflow-safe tables, `.step-strip` workflow progress pills, and `ConfirmDialog` modals for destructive operations.
- **Responsive Shell:** Non-shrinking `256px` desktop sidebar (`flex: 0 0 256px`) with grouped navigation (`Integrations`, `Operations`, `Governance`) and inline SVG icons; below `900px`, collapses into a sticky `.mobile-header` with a slide-over drawer and backdrop.

---

## 4. Files & Components Modified

- `frontend/src/app/layout.tsx` — Added `Inter` (`--font-sans`) and `JetBrains_Mono` (`--font-mono`) font setup.
- `frontend/src/app/globals.css` — Full dark enterprise design token system, typography, interaction states, overflow-safe tables, collapsibles, confirmation modal, workflow step pills, responsive drawer.
- `frontend/src/components/ui.tsx` — New shared UI primitives (`StatusBadge`, `statusTone`, `Button`, `PageHeader`, `SectionCard`, `AlertBanner`, `EmptyState`, `LoadingState`, `TableWrap`, `CollapsiblePanel`, `Tooltip`, `ConfirmDialog`).
- `frontend/src/components/AppShell.tsx` — Grouped navigation with SVG icons, child-route active highlighting, mobile drawer, segmented Sign-in / Register card.
- `frontend/src/app/page.tsx` — Balanced 5+5 metric grouping, humanized labels, calm zero vs alert styling, upgraded Organization & Infrastructure sections.
- `frontend/src/app/connections/page.tsx` — Overflow-safe tables, explicit `TEST PROVIDER (NON-PRODUCTION)` badges, aligned Create Connection form, `ConfirmDialog` on manifest deprecation, collapsible `Register Connector Manifest` JSON editor.
- `frontend/src/app/connections/[id]/page.tsx` — Breadcrumb header, `ConfirmDialog` on credential revocation, inline health-check banner, separated Credential & Rotate cards, collapsible JSON Definition & OpenAPI import panels.
- `frontend/src/app/discovery/page.tsx` — Focused Live Metadata Discovery panel, green vs red supported/unsupported op badges, structured field/type display, collapsible Explicit Resource Definitions fallback JSON.
- `frontend/src/app/mappings/page.tsx` — Scannable Saved Mapping Versions table with review/high-impact badges and action loading states; 2-column Source→Target vs structured Dry-Run Validation workspace.
- `frontend/src/app/sync/page.tsx` — Aligned 3-column Trigger form, Sync Runs with DLQ highlighting, status-filtered Sync Events & DLQ table with Replay loading states.
- `frontend/src/app/workflows/page.tsx` — Guided Start Workflow empty state, `.workflow-card` with `.step-strip` progress pills, `ConfirmDialog` for Reject and Compensate Reservation.
- `frontend/src/app/stock-policies/page.tsx` — Explicit `AlertBanner` clarifying Ownership & Conflict Policy scope, aligned 2-column policy form & table, clearer Existing vs Incoming conflict diff.
- `frontend/src/app/audit/page.tsx` — Clean 3-section separation (Members, Data Governance Policies with proper empty state, Audit Events with overflow-safe wrapped redacted details).

**Unmodified:** `backend/`, `test_provider/`, `frontend/src/lib/api.ts`, `docker-compose.yml`, `.env*`, Git branch (`knox`).

---

## 5. Preserved Functionality

All existing routes, API integrations, RBAC behaviors, validations, and data shapes remain 100% intact across Auth, Overview, Connections, Connection configuration, Capability discovery, Field mapping, Synchronization activity, Workflow execution, Stock policies, and Audit and settings.

---

## 6. Functional & Responsive Regression Test Results

| Verification Check | Result | Details |
|---|---|---|
| Frontend TypeScript (`npm run typecheck`) | **PASS** | `tsc --noEmit` exited `0` with zero type errors. |
| Frontend Production Build (`npm run build`) | **PASS** | Next.js 15.5.29 compiled in `2.7s`, linted, and generated all 11 routes cleanly. |
| Backend Regression Suite (`pytest -v`) | **PASS** | **28 / 28 passed** in `9.03s` (zero backend files modified). |
| Docker Frontend Rebuild (`rch-frontend`) | **PASS** | Rebuilt and running healthy alongside all 7 other Docker containers. |
| Interactive Browser Verification (Playwright + Chrome) | **PASS (8 / 8)** | Live UI sign-in, all 8 sidebar nav active states + `/connections/[id]` child highlight, collapsible JSON panels, `Deprecate` confirmation modal cancel, live ownership policy save, live audit event filter, mobile drawer open/close. Zero 4xx/5xx API network errors. |

### Horizontal Overflow Verification (Before vs. After)

| Viewport | Route | Before `scrollWidth / clientWidth` | After `scrollWidth / clientWidth` | Status |
|---|---|---:|---:|---|
| Desktop `1440×900` | All 8 other routes | `1440 / 1440` | `1440 / 1440` | OK |
| Desktop `1440×900` | `/audit` | `1479 / 1440` (OVERFLOW) | `1440 / 1440` | **FIXED** |
| Tablet `768×1024` | `/`, `/sync` | `768 / 768` | `768 / 768` | OK |
| Tablet `768×1024` | `/connections` | `870 / 768` (OVERFLOW) | `768 / 768` | **FIXED** |
| Tablet `768×1024` | `/audit` | `1476 / 768` (OVERFLOW) | `768 / 768` | **FIXED** |
| Mobile `390×844` | `/` | `483 / 390` (OVERFLOW) | `390 / 390` | **FIXED** |
| Mobile `390×844` | `/connections` | `870 / 390` (OVERFLOW) | `390 / 390` | **FIXED** |
| Mobile `390×844` | `/sync` | `636 / 390` (OVERFLOW) | `390 / 390` | **FIXED** |
| Mobile `390×844` | `/audit` | `1476 / 390` (OVERFLOW) | `390 / 390` | **FIXED** |

---

## 7. Incomplete Items & Issues Requiring Separate Approval

1. **`Stock policies` (`/stock-policies`) Naming & Feature Mismatch:** Manages entity/field source-of-truth ownership and conflict review (`/api/v1/ownership/policies` & `/api/v1/ownership/conflicts`), not inventory reorder-point / safety-stock thresholds. Clarified in UI copy; renaming the route or adding threshold models requires separate approval.
2. **OAuth 2.0 PKCE & Webhook Secret UI Controls (`/connections/[id]`):** OAuth PKCE currently displays API endpoint instructions rather than an interactive redirect/callback flow, and webhook secret rotation has no dedicated UI form.
3. **Unwired Backend Read Endpoints:** Backend mapping history and sync checkpoint endpoints are not wired into UI controls; exposing them requires feature-scope approval.
4. **Missing Favicon Asset:** Repository has no `/favicon.ico` or `app/icon.svg`, producing a benign browser `404` on initial load.

---

## 8. Before-and-After Screenshot Archive

All 36 captured before-and-after screenshots (Sign-in + all 9 authenticated routes at `1440×900`, plus `768×1024` tablet and `390×844` mobile) are stored in the conversation artifacts directory (`/Users/osmgx/.gemini/antigravity/brain/c65c486c-9500-4bfe-bfd7-cae16d2850cb/screenshots/`) and embedded side-by-side in the accompanying user-facing report artifact.
