# RCH — Master Product Gap Analysis

> [!IMPORTANT]
> **Methodology:** Every classification below is backed by direct code inspection of the repository (`/Users/osmgx/Desktop/One connect`) and live execution probes against the running Docker stack (`rch-backend`, `rch-worker`, `rch-scheduler`, `rch-postgres`, `rch-redis`, `rch-rabbitmq`, `rch-test-provider`, `rch-frontend`). Previous reports were verified rather than assumed.

---

## 1. Verification of Previous Baseline Claims (Section 2)

| Baseline Claim | Verified Status | Evidence & Actual Execution Result |
|---|---|---|
| Stack: Next.js 15.5.29, React 19, TypeScript, Vanilla CSS, FastAPI, Postgres 16, SQLAlchemy 2.x, Alembic (10 migrations `0001..0010`), Redis 7, RabbitMQ 3.13, `app.worker`, `app.scheduler` | **VERIFIED** | `frontend/package.json`, `backend/pyproject.toml`, `docker-compose.yml`, `backend/alembic/versions/0001..0010`. All 8 containers running. |
| 28/28 backend pytest tests passing | **VERIFIED (with coverage caveat)** | `cd backend && .venv/bin/pytest -q` $\rightarrow$ `28 passed in 9.81s`. **Caveat:** Existing tests test modules in isolation and did **not** catch the ownership bypass during sync, multi-line order truncation, or synced order workflow crash. |
| Frontend `npm run typecheck` and `npm run build` passing | **VERIFIED** | `tsc --noEmit` exits `0`; `next build` compiles all 11 routes in `2.7s`. |
| 8/8 interactive browser checks & zero responsive overflow (`1440px`, `768px`, `390px`) | **VERIFIED** | Verified via headless Chrome (`capture.js` & `verify_interactions.js`): `scrollWidth == clientWidth` on all tested routes/viewports. |
| Git state Note | **FINDING** | Current branch is `feat/knox/ui-updation` pointing at commit `3499590` (same commit as `knox` and `origin/knox`), with 13 modified/untracked frontend files in the working tree. Per Section 1 Rule 11, Git branches and uncommitted work were left untouched. |

---

## 2. Executive Summary of Module Classifications

| Classification | Count | Summary |
|---|---:|---|
| `COMPLETE AND VERIFIED` | 11 | Multi-tenant JWT + RBAC foundation, Scrypt password hashing, Fernet key-versioned credential encryption, SSRF validation, Connector registry, OpenAPI importer, Capability discovery + fallback, Mapping rules + dry-run + high-impact review gate, Webhook HMAC verification, Audit redaction, Responsive dark UI shell. |
| `PARTIALLY IMPLEMENTED` | 10 | Generic REST engine (inbound GET/POST works; no provider adapters), Outbox/Worker pipeline (race with synchronous API processing), Checkpoint polling (model exists, scheduler never polls), Ownership conflict resolution (does not update canonical record), Procurement workflow (only 5 of 12 stages; only checks `lines[0]`), RBAC approvers (role-level only, not assigned approver), Retention policies (stored, not purged), Overview dashboard (static counts, no real-time refresh or health breakdown). |
| `BROKEN` | 3 | **1. Sync Engine bypasses Ownership Engine completely** (`_upsert_canonical_from_mapped` never calls `evaluate_field_update`).<br>**2. Synced `SalesOrder` drops `lines` and crashes Workflow start with HTTP 500 `IndexError`.**<br>**3. Workflow `compensate` releases external reservation but leaks canonical `InventoryBalance.reserved_qty`.** |
| `NOT IMPLEMENTED` | 6 | Outbound bidirectional sync propagation + field write permissions, Governed deletion review queue, Weighted vendor recommendation engine + override reason, Post-PO steps 10–12 (Goods Receipt verification $\rightarrow$ IMS update $\rightarrow$ CRM status update), Outage notification & auto-resume health probe, Telegram integration adapter (`/status`, `/pending`, `/inventory`, `/alerts`, linked identity, approval callbacks). |
| `BLOCKED BY EXTERNAL DEPENDENCY` | 2 | Real third-party CRM/IMS/VMS sandbox verification (requires external provider credentials/sandboxes); Live Telegram Bot delivery (requires `TELEGRAM_BOT_TOKEN` from BotFather, though full adapter + webhook/command handler + test harness can be built and verified locally). |

---

## 3. Detailed Module-by-Module Functional Gap Audit (Section 5)

### 3.1 Identity and Organization Management

| Field | Detail |
|---|---|
| **Requirement** | Multi-organization registration, login, JWT authentication, RBAC (`owner`, `admin`, `operator`, `approver`, `viewer`), strict tenant isolation (`REQ-SEC-01`, `REQ-SEC-02`). |
| **Classification** | `COMPLETE AND VERIFIED` (Core Auth/RBAC) / `PARTIALLY IMPLEMENTED` (Assigned Approver & Login Rate Limiting) |
| **Current Implementation** | `backend/app/core/security.py:24-170` implements `scrypt` password hashing, HS256 JWT tokens, `get_tenant_context` verifying active `User`, `Membership`, and `Organization` on every request via `X-Organization-ID`. `backend/app/modules/identity/service.py:49-285` handles org registration, login, org creation, and member addition. |
| **Evidence** | `backend/app/core/security.py:111-156`, `backend/app/modules/identity/service.py:49-285`, `backend/tests/test_phase0_foundation.py:39-125`. |
| **Actual Test Performed** | Executed `pytest backend/tests/test_phase0_foundation.py` + live registration & cross-tenant access checks. |
| **Expected vs. Actual** | Cross-tenant requests without valid membership return `403 Forbidden`. **Gaps:** (1) No login brute-force rate limit on `POST /api/v1/auth/login`; (2) No user-to-Telegram identity link table; (3) Approval checks role (`APPROVER_ROLES`) rather than per-proposal assigned approver. |
| **Severity** | Medium |
| **Proposed Fix** | Add Redis-backed login rate limiting, add `TelegramIdentityLink` model + verification flow, and add `assigned_approver_user_id` to procurement requests/workflows. |
| **Dependencies / Approval** | Requires DB migration for `TelegramIdentityLink` and `assigned_approver_user_id`. Approval required before schema change. |

---

### 3.2 Connector Registry

| Field | Detail |
|---|---|
| **Requirement** | Standardized versioned connector capability manifests with checksum, auth methods, supported resources/operations, read/write/delete/compensate matrix, pagination, webhook, polling, rate limits, and explicit non-production `is_test_provider` flag (`REQ-INT-01..05`). |
| **Classification** | `COMPLETE AND VERIFIED` |
| **Current Implementation** | `backend/app/modules/connector_registry/service.py:48-196` and `schemas.py:1-177` validate capability consistency (rejecting write operations when `supports_write=False`), compute SHA-256 manifest checksums, enforce immutable version uniqueness per org, and expose status toggling (`active` / `deprecated`). |
| **Evidence** | `backend/app/modules/connector_registry/service.py:48-196`, `backend/tests/test_module1_connector_registry.py`. |
| **Actual Test Performed** | Ran `test_module1_connector_registry.py` (3/3 passed) and registered manifest via live API in `live_gap_probes.py`. |
| **Expected vs. Actual** | Matches specification. |
| **Severity** | Low (Complete) |
| **Proposed Fix** | Provide pre-built starter manifest templates in UI for CRM, IMS, and VMS archetypes so administrators do not need to author raw JSON from scratch. |
| **Dependencies / Approval** | UI-only template helper; no schema change. |

---

### 3.3 Generic Integration Engine & Provider Adapters

| Field | Detail |
|---|---|
| **Requirement** | Hybrid integration architecture: generic REST engine (cursor/offset/link-header pagination, timeouts, Redis rate limit, schema validation, SSRF protection, OpenAPI 3.x import) + provider-specific adapters for CRM/IMS/VMS (`REQ-INT-01`, `REQ-INT-02`, `REQ-REL-02`). |
| **Classification** | `PARTIALLY IMPLEMENTED` |
| **Current Implementation** | `backend/app/modules/integration_engine/http_client.py:107-420`, `ssrf.py:34-116`, `openapi_importer.py:1-173`, `service.py:91-534`. Generic outbound HTTP execution, SSRF blocking (private IPs, metadata hosts, HTTP redirects), OpenAPI 3.x import (blocking external `$ref`), Redis RPM counter, and cursor/offset/link-header pagination work as designed. |
| **Evidence** | `backend/app/modules/integration_engine/http_client.py:309-420`, `service.py:452-534`, `backend/tests/test_module2_integration_engine.py`. |
| **Actual Test Performed** | Ran `test_module2_integration_engine.py` (4/4 passed) + live execution probe. |
| **Expected vs. Actual** | **Gaps found:**<br>1. `execute_connection_request` (`service.py:521-534`) catches `RCHError` and writes an audit event, **but never updates `conn.health_status = "unhealthy"` or `conn.last_error_message`** when live requests fail (only manual `POST /health-check` updates `health_status`).<br>2. `IntegrationConnection` has no `system_role` / category label (`crm`, `ims`, `vms`, `custom`) to guide users when selecting connections in workflows.<br>3. No provider-specific adapter hook/interface exists for non-standard CRM/IMS/VMS payloads; real third-party verification is blocked without external sandbox credentials. |
| **Severity** | High |
| **Proposed Fix** | (1) Update `conn.health_status`, `conn.last_error_message`, and trigger outage notification whenever `execute_connection_request` fails with `network_error`, `timeout`, `upstream_server_error`, or `authentication_error`, and recover to `healthy` on success. (2) Add an adapter registry/hook layer and connection category tags (`crm` / `ims` / `vms`). |
| **Dependencies / Approval** | Requires approval for backend change; real third-party live testing requires external sandbox credentials. |

---

### 3.4 Authentication Manager

| Field | Detail |
|---|---|
| **Requirement** | Customer-owned encrypted credentials (`api_key`, `bearer_token`, `basic`, `oauth2_client_credentials`, `oauth2_auth_code_pkce`), CSRF-bound PKCE state, automatic token refresh, key-versioned rotation, immediate revocation (`REQ-INT-04`, `REQ-SEC-04`). |
| **Classification** | `COMPLETE AND VERIFIED` (Backend API) / `PARTIALLY IMPLEMENTED` (Frontend OAuth PKCE & Webhook Secret UI) |
| **Current Implementation** | `backend/app/modules/auth_manager/service.py:158-774` encrypts all secrets via Fernet with key-version prefixes (`v1:...`), rotates previous versions, validates OAuth PKCE `S256` + 10-minute single-use `state_token`, auto-refreshes expired tokens with 30s skew, and revokes credentials locally and remotely. |
| **Evidence** | `backend/app/modules/auth_manager/service.py:158-774`, `backend/tests/test_module3_auth_manager.py`, `frontend/src/app/connections/[id]/page.tsx:504-511`. |
| **Actual Test Performed** | Ran `test_module3_auth_manager.py` (3/3 passed) and inspected `/connections/[id]` UI. |
| **Expected vs. Actual** | Backend passes all OAuth PKCE, client credentials, rotation, and revocation tests. **Gap:** In `frontend/src/app/connections/[id]/page.tsx:504-511`, selecting `oauth2_auth_code_pkce` shows a static info banner telling the user to call `POST /api/v1/connections/{id}/oauth/authorize` via API instead of providing an interactive form, and `POST /api/v1/connections/{id}/webhook-secret` has no UI form. |
| **Severity** | Medium |
| **Proposed Fix** | Add interactive OAuth 2.0 PKCE Authorize/Callback form and Webhook Signing Secret configuration form to `/connections/[id]`. Also add startup warning/check if default dev encryption key (`AAAA...`) is used outside development. |
| **Dependencies / Approval** | Frontend form addition utilizing existing backend endpoints; requires approval. |

---

### 3.5 Capability Discovery

| Field | Detail |
|---|---|
| **Requirement** | Live metadata schema discovery + explicit resource fallback when metadata discovery is unsupported, intersecting with manifest read/write capabilities (`REQ-INT-01`, `REQ-INT-03`). |
| **Classification** | `COMPLETE AND VERIFIED` |
| **Current Implementation** | `backend/app/modules/capability_discovery/service.py:64-336` queries the provider metadata endpoint, falls back to explicit resource definitions on non-200 responses, and computes `supported_operations` vs. `unsupported_operations`. |
| **Evidence** | `backend/app/modules/capability_discovery/service.py:136-318`, `backend/tests/test_module4_capability_discovery.py`. |
| **Actual Test Performed** | Ran `test_module4_capability_discovery.py` (2/2 passed) and verified `/discovery` UI. |
| **Expected vs. Actual** | Works as expected. **UX Gap:** Discovering capabilities does not offer a one-click action to generate an `IntegrationDefinition` from the discovered resources, forcing users to manually author JSON on `/connections/[id]`. |
| **Severity** | Low |
| **Proposed Fix** | Add "Generate Integration Definition from Discovered Resources" convenience action on `/discovery` or `/connections/[id]`. |
| **Dependencies / Approval** | Requires approval. |

---

### 3.6 Canonical Data Model

| Field | Detail |
|---|---|
| **Requirement** | Vendor-neutral canonical entities (`Customer`, `Product`, `InventoryLocation`, `InventoryBalance`, `StockMovement`, `SalesOrder`, `SalesOrderLine`, `Reservation`, `Vendor`, `PurchaseRequest`, `PurchaseRequestLine`, `PurchaseOrderReference`, `GoodsReceipt`, `ExternalRecordLink`) with schema version, provenance, extensions, and unknown fields (`REQ-SYNC-01`, `REQ-PROC-03`). |
| **Classification** | `PARTIALLY IMPLEMENTED` |
| **Current Implementation** | `backend/app/modules/canonical_model/models.py:17-283` and `service.py:123-384` define all 14 tables with `schema_version`, `provenance`, `extensions`, and `unknown_fields`. |
| **Evidence** | `backend/app/modules/canonical_model/models.py:166-177` (`Vendor`), `backend/app/modules/canonical_model/service.py:217-259` (`upsert_inventory_balance`). |
| **Actual Test Performed** | Inspected schema columns and ran live probes (`live_gap_probes.py`). |
| **Expected vs. Actual** | **Gaps:**<br>1. `Vendor` model (`models.py:166-177`) only has `vendor_code`, `name`, `contact_email`, `status`. It lacks attributes required for weighted vendor recommendation (`unit_price_catalog` / price score, `lead_time_days`, `reliability_score`, `quality_score`).<br>2. Direct canonical write endpoints (`POST /api/v1/canonical/*`, `PUT /api/v1/canonical/inventory-balances`) write directly to DB without calling `evaluate_field_update` in the ownership engine. |
| **Severity** | High |
| **Proposed Fix** | Add vendor scoring metrics columns (or structured `scoring_metrics` JSONB + typed columns) to `Vendor` and route canonical upserts through ownership evaluation. |
| **Dependencies / Approval** | Requires DB migration (`0011`) and approval. |

---

### 3.7 Field Mapping Engine

| Field | Detail |
|---|---|
| **Requirement** | Versioned manual & assisted field mappings, transforms, type checking, dry-run validation, mandatory human review before activating high-impact or assisted mappings, and mapping audit history (`REQ-INT-03`, `REQ-SYNC-01`). |
| **Classification** | `COMPLETE AND VERIFIED` (Core Engine) / `PARTIALLY IMPLEMENTED` (Nested Line-Item Mapping & UI History View) |
| **Current Implementation** | `backend/app/modules/mapping_engine/service.py:54-546` and `canonical_schemas.py:1-65` support 11 transforms, type validation, schema alias suggestion, dry-run test endpoint, high-impact review enforcement, and `FieldMappingHistory`. |
| **Evidence** | `backend/app/modules/mapping_engine/service.py:149-546`, `canonical_schemas.py:39-49` (`sales_order` schema), `backend/tests/test_module6_mapping_engine.py`. |
| **Actual Test Performed** | Ran `test_module6_mapping_engine.py` (2/2 passed) and inspected `canonical_schemas.py`. |
| **Expected vs. Actual** | **Gaps:**<br>1. In `canonical_schemas.py:39-49`, `sales_order` schema only defines `order_number`, `status`, `total_amount`, `currency`, `customer_ext_id` — it does **not** map nested order `lines` (`sku`, `quantity`, `unit_price`), causing `lines` to be treated as `unknown_fields` during mapped order sync!<br>2. `GET /api/v1/mappings/{mapping_id}/history` exists in the backend (`router.py:99-110`) but is not wired into the `/mappings` frontend screen. |
| **Severity** | High |
| **Proposed Fix** | Support array/line-item mapping for `sales_order.lines` in `canonical_schemas.py` & `mapping_engine/service.py`, and expose a Mapping History drawer/modal on `/mappings`. |
| **Dependencies / Approval** | Requires approval. |

---

### 3.8 Ownership and Governance Engine

| Field | Detail |
|---|---|
| **Requirement** | Field-level source-of-truth ownership policies, mandatory evaluation on every sync path, conflict assignment to responsible owners, canonical update & outbound propagation upon conflict resolution, field-level write permissions, deletion manual review, and enforced retention policies (`REQ-OWN-01..06`, `REQ-SYNC-08`). |
| **Classification** | `BROKEN` (Sync Bypass & Conflict Resolution Disconnect) / `PARTIALLY IMPLEMENTED` (Assignment, Propagation, Deletion Review, Retention Enforcement) |
| **Current Implementation** | `backend/app/modules/ownership/service.py:216-463` implements `evaluate_field_update` and `resolve_conflict`. `backend/app/modules/governance/service.py:41-200` implements `DataGovernancePolicy`, governed export, and `delete_governed_entity`. |
| **Evidence** | 1. `backend/app/modules/sync_engine/service.py:264-487` (`_upsert_canonical_from_mapped` has **zero** calls to `evaluate_field_update`).<br>2. `backend/app/modules/ownership/service.py:414-463` (`resolve_conflict` updates `OwnershipConflict` status to `"resolved"` but **never** mutates the target canonical entity row or triggers outbound propagation).<br>3. `backend/app/modules/ownership/models.py:42-64` (`OwnershipConflict` has no `assigned_user_id` column).<br>4. `backend/app/modules/governance/service.py:155-200` (`delete_governed_entity` immediately runs `db.delete(row)` without a review/approval queue). |
| **Actual Test Performed** | **Live Probe 1 & Probe 2 (`live_gap_probes.py`):**<br>- Probe 1: Set `conn_a` as `authoritative_source` for `inventory_balance.on_hand_qty` (value `10.0`). Sent webhook to non-authoritative `conn_b` with `on_hand_qty: 999`.<br>- Probe 2: Evaluated conflict (`999.0` vs `42.0`) and resolved with `accept_incoming` (`42.0`). |
| **Expected vs. Actual** | - **Probe 1 Expected:** Webhook blocked from overwriting `on_hand_qty`; conflict queued; canonical value remains `10.0`.<br>- **Probe 1 Actual:** Canonical `on_hand_qty` silently overwritten to **`999.0`**; **`0` conflicts created**.<br>- **Probe 2 Expected:** Resolving conflict with `accept_incoming` updates canonical `on_hand_qty` to `42.0`.<br>- **Probe 2 Actual:** Conflict marked `resolved` (`resolved_value=42.0`), but canonical `on_hand_qty` remained **`999.0`**. |
| **Severity** | **Critical (P0)** |
| **Proposed Fix** | 1. Wire `evaluate_field_update` into `_upsert_canonical_from_mapped` (and direct canonical upserts) for every modified field before writing to canonical tables; if a field returns `conflict_queued` or `keep_existing`, preserve the existing canonical field value.<br>2. Update `resolve_conflict` to apply `resolved_value` to the target canonical record (`entity_type`, `entity_id`, `field_name`) within the same DB transaction and enqueue outbound propagation events to authorized target connections.<br>3. Add `assigned_user_id` to `OwnershipPolicy` / `OwnershipConflict`, add field-level write permission rules, and require manual approval before executing deletions. |
| **Dependencies / Approval** | P0 core fix in `sync_engine/service.py` and `ownership/service.py` requires **no** schema migration; adding `assigned_user_id` and write-permission columns requires migration + approval. |

---

### 3.9 Synchronization Engine & Event Processing

| Field | Detail |
|---|---|
| **Requirement** | Bidirectional sync, webhooks + automatic polling fallback, transactional outbox + durable RabbitMQ worker processing without race conditions, exponential backoff retries, record-level history, and synced `SalesOrderLine` materialization (`REQ-SYNC-01..10`). |
| **Classification** | `BROKEN` (SalesOrderLine Drop & API-vs-Worker Race Condition) / `PARTIALLY IMPLEMENTED` (Polling Fallback & Outbound Sync) |
| **Current Implementation** | `backend/app/modules/sync_engine/service.py:161-1094`, `backend/app/worker.py:30-103`, `backend/app/scheduler.py:29-76`. |
| **Evidence** | 1. **SalesOrderLine dropped on sync (`sync_engine/service.py:416-441`):** `_upsert_canonical_from_mapped` creates/updates `SalesOrder` (`order_number`, `status`, `total_amount`, `currency`), **ignoring `lines` in the payload**. When `/api/v1/workflows/order-to-procurement` is called on that synced order, `_run_reserve_stock_step` (`workflow_engine/service.py:170`) executes `first_line = lines[0]` and crashes with `IndexError: list index out of range` (HTTP 500)!<br>2. **API vs. Worker race condition (`sync_engine/service.py:819-820, 936-945, 1024-1031`):** `ingest_webhook`, `trigger_sync_run`, and `replay_sync_event` call `dispatch_pending_outbox(db)` (publishing the job to RabbitMQ where `rch-worker` immediately consumes it) **and then immediately call `process_sync_event(db, ...)` in the HTTP thread** without `SELECT ... FOR UPDATE` row locking.<br>3. **Scheduler never runs polling fallback (`backend/app/scheduler.py:29-54`):** `run_scheduler_tick()` only dispatches outbox events and retries `status == "retrying"` events; it **never queries `SyncCheckpoint.next_poll_at <= utcnow()`** and never triggers scheduled polling runs.<br>4. **No outbound propagation (`sync_engine/service.py`):** Sync is 100% inbound (`external -> canonical`). There is no outbound sync event generator to push canonical updates to other connected systems. |
| **Actual Test Performed** | **Live Probe 3 (`live_gap_probes.py`):** Synced `SO-1001` from `test-provider` (`list_orders` $\rightarrow$ `sales_order`), then called `POST /api/v1/workflows/order-to-procurement` with the synced `sales_order_id`. |
| **Expected vs. Actual** | - **Expected:** `SO-1001` syncs with its line item (`VALVE-42`, qty `15`), and workflow starts cleanly.<br>- **Actual:** `POST /api/v1/workflows/order-to-procurement` returned **`HTTP 500 Internal Server Error`** (`IndexError: list index out of range`). |
| **Severity** | **Critical (P0)** |
| **Proposed Fix** | 1. Materialize `SalesOrderLine` rows inside `_upsert_canonical_from_mapped` when syncing `sales_order` records (from `canonical_data.get("lines")` or `event.payload.get("lines")`).<br>2. Acquire `SELECT ... FOR UPDATE SKIP LOCKED` on `SyncEvent` (and `OutboxEvent`) inside `process_sync_event` and `dispatch_pending_outbox`, and avoid dispatching to RabbitMQ when `process_immediately=True` processes inline (or process exclusively via worker/locked claim).<br>3. Implement due-checkpoint polling in `scheduler.py:run_scheduler_tick()` querying `SyncCheckpoint.next_poll_at <= utcnow()`.<br>4. Add outbound propagation event creation when canonical records are updated or conflicts resolved. |
| **Dependencies / Approval** | Fixes 1–3 require **no** schema migration; outbound propagation requires approval. |

---

### 3.10 Workflow Engine (Order-to-Procurement)

| Field | Detail |
|---|---|
| **Requirement** | 12-stage procurement workflow: event-driven trigger on CRM deal won, multi-line inventory verification & shortage calculation, procurement proposal, weighted vendor recommendation (price, delivery, reliability, quality) + override reason, assigned manager approval gate, VMS PO submission strictly after approval, goods receipt verification, IMS inventory update, CRM fulfilment update, and accurate reservation compensation (`REQ-PROC-01..07`). |
| **Classification** | `BROKEN` (Multi-Line Truncation, Empty-Line 500 Crash, Compensation Inventory Leak) / `PARTIALLY IMPLEMENTED` (5 of 12 Steps Implemented; No Vendor Ranking or Steps 10–12) |
| **Current Implementation** | `backend/app/modules/workflow_engine/service.py:47-916` implements 5 steps (`validate_sales_order`, `reserve_available_stock`, `create_purchase_request`, `procurement_approval_gate`, `submit_purchase_order`) with idempotency keys and uncertain-outcome reconciliation (`reconcile_uncertain_workflow`). |
| **Evidence** | 1. **Multi-line truncation (`workflow_engine/service.py:160-170`):** `first_line = lines[0]` — only index `0` is checked/reserved; lines `1..N` are ignored. If `lines` is empty, `lines[0]` raises `IndexError` (HTTP 500).<br>2. **Compensation inventory leak (`workflow_engine/service.py:857-888`):** `compensate_workflow` calls external `DELETE /api/reservations/{ext_id}` and sets `res.status = "released"`, **but never decrements `balance.reserved_qty` or restores `balance.available_qty` on `InventoryBalance`**, permanently leaking reserved stock.<br>3. **No row lock on approval (`workflow_engine/service.py:702-717`):** `approve_or_reject_workflow` queries `WorkflowExecution` without `.with_for_update()`.<br>4. **Missing stages:** No automatic trigger on CRM deal won, no weighted vendor recommendation engine or override reason, no assigned-approver check, and no Steps 10–12 (Goods Receipt verification, IMS stock receipt update, CRM fulfilment status update). |
| **Actual Test Performed** | **Live Probe 4 & Probe 5 (`live_gap_probes.py`):**<br>- Probe 4: Submitted 2-line order (`Line 1: PROD-001 qty 6, avail 10 -> shortage 0`; `Line 2: PROD-002 qty 25, avail 2 -> shortage 23`).<br>- Probe 5: Reserved 6 units of `PROD-001` (`available_qty: 10 -> 4, reserved_qty: 0 -> 6`), then called `POST /api/v1/workflows/executions/{id}/compensate`. |
| **Expected vs. Actual** | - **Probe 4 Expected:** Workflow detects `23.0` shortage on `Line 2` (`PROD-002`), creates a Purchase Request, and pauses at `awaiting_approval`.<br>- **Probe 4 Actual:** Workflow ignored Line 2, reported `shortage_qty: 0.0`, and marked execution **`completed`** without creating a Purchase Request!<br>- **Probe 5 Expected:** After compensation, `available_qty` returns to `10.0` and `reserved_qty` returns to `0.0`.<br>- **Probe 5 Actual:** After compensation, `available_qty` stayed **`4.0`** and `reserved_qty` stayed **`6.0`**. |
| **Severity** | **Critical (P0)** |
| **Proposed Fix** | 1. Loop over **all** `SalesOrderLine` items in `_run_reserve_stock_step` (with `with_for_update()` on `InventoryBalance`), reserving stock per line and aggregating all line shortages into `PurchaseRequestLine` rows (raising a clean 400 validation error if an order has 0 lines).<br>2. In `compensate_workflow`, restore `InventoryBalance.reserved_qty` and `available_qty` and write a `"release"` `StockMovement` row.<br>3. Lock `WorkflowExecution` with `.with_for_update()` in `approve_or_reject_workflow`, `reconcile_uncertain_workflow`, and `compensate_workflow`.<br>4. Implement weighted vendor recommendation (`price`, `delivery_time`, `reliability`, `quality`), manager override reason validation, assigned approver enforcement, and Steps 10–12 (`verify_goods_receipt` $\rightarrow$ `update_ims_inventory` $\rightarrow$ `notify_crm_fulfilment`). |
| **Dependencies / Approval** | Fixes 1–3 require **no** schema migration; Fix 4 requires schema additions + approval. |

---

### 3.11 Audit System

| Field | Detail |
|---|---|
| **Requirement** | Immutable organization-scoped audit log with correlation IDs and automatic secret redaction across all security, sync, ownership, governance, and workflow operations (`REQ-OWN-05`, `REQ-SEC-04`). |
| **Classification** | `COMPLETE AND VERIFIED` |
| **Current Implementation** | `backend/app/modules/audit/service.py:15-118` and `backend/app/core/redaction.py:1-84` redact sensitive keys (`password`, `secret`, `token`, `api_key`, `authorization`, `cookie`, etc.) and regex patterns (`Bearer ...`) before inserting `AuditEvent` rows. No update or delete endpoints exist on `AuditEvent`. |
| **Evidence** | `backend/app/modules/audit/service.py:15-50`, `backend/app/core/redaction.py:1-84`, `backend/tests/test_phase0_foundation.py:128-156`. |
| **Actual Test Performed** | Ran `test_audit_persistence_and_secret_redaction` (passed) and inspected live `/api/v1/audit-events` output. |
| **Expected vs. Actual** | Matches specification. (Optional hardening: add a PostgreSQL trigger blocking `UPDATE`/`DELETE` on `audit_events` except via governed retention purge.) |
| **Severity** | Low |
| **Proposed Fix** | Add failed-login audit recording in `identity/service.py:login_user` when password verification fails for a known organization user. |
| **Dependencies / Approval** | Minor service enhancement. |

---

### 3.12 Telegram Integration Adapter

| Field | Detail |
|---|---|
| **Requirement** | Authenticated Telegram adapter linked to RCH user identities: conflict owner notifications with deep links, manager procurement proposal notifications with inline Approve/Reject callbacks, admin outage/sync-failure/blocked-workflow alerts, and read-only commands (`/status`, `/pending`, `/inventory`, `/alerts`) (`REQ-TG`, `REQ-SEC-03`). |
| **Classification** | `NOT IMPLEMENTED` |
| **Current Implementation** | Zero Telegram files, models, routers, or settings exist in `backend/` or `frontend/`. |
| **Evidence** | Full repository search for `telegram` across `backend/` and `frontend/` returns `0` matches. |
| **Actual Test Performed** | Verified via file inventory and OpenAPI route inspection (`GET /openapi.json` has 0 Telegram endpoints). |
| **Expected vs. Actual** | Not yet implemented. |
| **Severity** | High (P1/P2 interview requirement) |
| **Proposed Fix** | Create `backend/app/modules/telegram/` as a first-class modular-monolith adapter:<br>1. `TelegramLinkToken` & `TelegramIdentityLink` + `OrganizationNotificationSettings` models.<br>2. `POST /api/v1/telegram/link-token` (generates one-time `/start <token>` code for authenticated RCH user) & `POST /api/v1/telegram/webhook` (verifies `X-Telegram-Bot-Api-Secret-Token`).<br>3. Command handlers for `/status`, `/pending`, `/inventory`, `/alerts` verifying linked user's active organization membership.<br>4. Callback handler (`approve:<wf_id>` / `reject:<wf_id>`) verifying linked user is the assigned approver (or has `APPROVER_ROLES`) and calling `workflow_engine.service.approve_or_reject_workflow` directly.<br>5. Outbound notification hooks for conflict opened, workflow awaiting approval, connection outage, sync dead-lettered, and workflow blocked/uncertain.<br>6. Frontend settings panel on `/audit` to link Telegram account and view notification outbox/delivery log (allowing full local verification even without a live external Telegram token). |
| **Dependencies / Approval** | Requires DB migration + user approval; live external Telegram delivery requires `TELEGRAM_BOT_TOKEN`. |

---

### 3.13 Frontend & Operational Dashboard

| Field | Detail |
|---|---|
| **Requirement** | Self-explanatory enterprise operations platform, near-real-time Overview control centre prioritizing integration health/failures/conflicts/approvals/blocked workflows, guided setup, and zero raw-JSON intimidation (`Section 4.8`, `Section 7`, `Section 9`). |
| **Classification** | `PARTIALLY IMPLEMENTED` |
| **Current Implementation** | `frontend/src/app/**` (9 routes) and `frontend/src/components/{AppShell.tsx,ui.tsx}`. Visual hierarchy, dark enterprise palette, responsive drawer, collapsible advanced JSON panels, confirmation dialogs, and overflow-safe tables are implemented and verified. |
| **Evidence** | `frontend/src/app/page.tsx:1-291`, `connections/[id]/page.tsx:1-916`, `mappings/page.tsx:1-601`, `workflows/page.tsx:1-500`, `stock-policies/page.tsx:1-432`. |
| **Actual Test Performed** | Visual and interactive Playwright audit across all 9 routes at `1440×900`, `768×1024`, and `390×844`. |
| **Expected vs. Actual** | **Remaining UX & Operational Gaps:**<br>1. **Overview (`page.tsx`) is passive:** Shows 10 numeric counters but does not list unhealthy connections, actionable pending approvals, open conflicts, or blocked (`uncertain_outcome`) workflows, and does not auto-refresh in near-real-time.<br>2. **JSON still required for Field Mapping rules (`mappings/page.tsx:480-493`):** While Assisted Suggestions prefill JSON, users editing rules manually must edit a raw JSON array instead of a visual row-by-row `Source Field -> Transform -> Target Field` builder.<br>3. **Connection setup requires manual Definition JSON (`connections/[id]/page.tsx`):** No 1-click "Auto-Configure from Manifest / Discovered Capabilities" button.<br>4. **Missing UI controls for existing backend routes:** OAuth 2.0 PKCE authorize/callback, webhook secret configuration, mapping history (`GET /api/v1/mappings/{id}/history`), sync checkpoints (`GET /api/v1/sync/checkpoints`), and governed entity deletion (`POST /api/v1/governance/delete-entity`).<br>5. **No Canonical Data Explorer / Order Seeder in UI:** If an external provider has no orders or the user wants to inspect synced canonical customers/products/inventory/orders, there is no UI view for `GET /api/v1/canonical/{resource_slug}`. |
| **Severity** | High (Usability & Demo Readiness) |
| **Proposed Fix** | Upgrade Overview into a live auto-refreshing Operations Control Centre with actionable exception queues; add a visual row-based mapping rule editor (with JSON toggle); add 1-click definition generation from discovered capabilities; wire OAuth PKCE, webhook secret, checkpoints, and mapping history into existing screens. |
| **Dependencies / Approval** | Requires approval. |

---

### 3.14 Infrastructure and Deployment

| Field | Detail |
|---|---|
| **Requirement** | Durable Docker Compose deployment across restarts for Postgres, Redis, RabbitMQ, backend, worker, scheduler, and frontend (`Section 2`, `REQ-SYNC-09`). |
| **Classification** | `PARTIALLY IMPLEMENTED` |
| **Current Implementation** | `docker-compose.yml:1-138`, `backend/Dockerfile`, `frontend/Dockerfile`. |
| **Evidence** | `docker-compose.yml:19-44` (`redis` and `rabbitmq` have **no named volume** mounted for data persistence across container recreation and no `restart: unless-stopped` policy), `frontend/Dockerfile:7` (`CMD ["npm", "run", "dev"]` runs Next.js dev server in Docker). |
| **Actual Test Performed** | Inspected `docker-compose.yml` and running containers (`docker compose --profile app ps`). |
| **Expected vs. Actual** | All 8 containers run and pass health checks, but recreating `rch-rabbitmq` or `rch-redis` loses queued messages/rate-limit state because only `postgres` has a named volume (`rch_postgres_data`), and services lack `restart: unless-stopped`. |
| **Severity** | Medium |
| **Proposed Fix** | Add named volumes `rch_rabbitmq_data:/var/lib/rabbitmq` and `rch_redis_data:/data` (with `--appendonly yes`), add `restart: unless-stopped` to all services, and run `alembic upgrade head` automatically on backend startup. |
| **Dependencies / Approval** | Requires approval before modifying `docker-compose.yml`. |
