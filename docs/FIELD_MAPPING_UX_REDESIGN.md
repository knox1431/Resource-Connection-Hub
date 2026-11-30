# RCH — Field Mapping UX Redesign

**Component:** `frontend/tenant/src/app/mappings/page.tsx`

**Backend Module:** `backend/app/modules/mapping_engine/`

---

## 1. Six-Step Guided Workflow

1. **Step 1 — Connection & Resource:** Select an accessible tenant connection, external resource (populated from `/api/v1/connections/{id}/capabilities` with manual fallback), and RCH canonical entity (`CANONICAL_ENTITY_SCHEMAS`). Progression is blocked until connection, resource, and canonical entity are selected.
2. **Step 2 — Map Fields:** Structured 5-column mapping table (`External Field`, `Canonical RCH Field`, `Transformation`, `Required`, `Status`, plus `Remove`). Includes searchable discovered external field autocomplete, duplicate target detection, real required-field completeness counter (`N of M required fields mapped — X%`), `Auto-Suggest Rules` (`POST /api/v1/mappings/suggest`), and collapsible `Advanced: Edit Raw Rules JSON`.
3. **Step 3 — Configure Transformations:** Configure any of the 14 backend-supported `TransformType` values (`none`, `trim`, `lower`, `upper`, `to_number`, `to_int`, `to_string`, `to_bool`, `prefix`, `suffix`, `map_enum`, `false_to_null`, `array_index`, `iso_datetime`) with live example input/output previews. Saving persists a versioned draft via `POST /api/v1/mappings`.
4. **Step 4 — Test & Validate:** Run `POST /api/v1/mappings/{id}/test` against a sample external JSON record without activating or running sync. Displays explicit field-level errors or canonical output preview.
5. **Step 5 — Review & Approve:** Displays mapping summary and explicit review state (`Review not required`, `Review pending`, `Review approved`). High-impact or assisted-suggestion mappings require `POST /api/v1/mappings/{id}/review` (Approver/Admin/Owner) before Step 6 is unlocked.
6. **Step 6 — Activate Mapping:** Final confirmation summary and `Activate Mapping` (`POST /api/v1/mappings/{id}/activate`, Admin/Owner). Displays post-activation state and link to `/sync` without claiming data has already synchronized.

## 2. Existing Mapping Versions

- Compact table below the workflow (`Source Resource`, `Canonical Entity`, `Version`, `Origin`, `Validation`, `Review`, `Status`, `Actions`).
- Long validation errors are shown inside an expandable per-row `AlertBanner` (`Errors (N)`) instead of overflowing table cells.

## 3. Verification Status

- **TypeScript & Build (`frontend/tenant/`):** `npx tsc --noEmit` & `npm run build` — **PASSED** (14/14 routes).
- **Backend Mapping Tests (`tests/test_module6_mapping_engine.py`):** **3 passed, 0 failed** in `2.16s`.
- **Manual Browser Testing:** **NOT TESTED** (`chrome_devtools` MCP is unavailable in this environment).
