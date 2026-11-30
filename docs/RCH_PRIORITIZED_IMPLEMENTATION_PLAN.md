# RCH — Prioritized Implementation Plan

> [!IMPORTANT]
> **Execution Boundary:** Per Section 13, this plan has **not** been executed yet. It separates changes that require zero database schema changes from those requiring an Alembic migration (`0011`), estimates complexity/effort/risk, identifies external blockers, and defines exact acceptance criteria.

---

## 1. Architectural Separation: Code-Only vs. Schema-Migration Items

| Category | Items Included | Requires DB Migration? | Can Run Independently? |
|---|---|---|---|
| **Track A — Zero-Migration P0 Correctness & Reliability Fixes** | `P0-1` Sync Ownership enforcement, `P0-2` Conflict resolution canonical update, `P0-3` Synced `SalesOrderLine` materialization, `P0-4` Multi-line workflow inventory check & reservation locking, `P0-5` Workflow compensation inventory restoration, `P0-6` `SyncEvent`/`OutboxEvent`/`WorkflowExecution` `FOR UPDATE` concurrency locking & replay fix, `P0-7` Scheduler due-checkpoint polling & connection health auto-update, `P0-8` Production secret guard & login rate limit. | **NO** (uses existing tables `0001..0010`) | **YES — Immediate** |
| **Track B — Additive Schema Migration (`0011_product_gap_completion.py`)** | Vendor scoring columns (`price_score`, `lead_time_days`, `reliability_score`, `quality_score`), `OwnershipPolicy`/`OwnershipConflict` owner assignment (`assigned_user_id`) & field write permissions, `PurchaseRequest` vendor recommendation ranking JSONB + `override_reason` + `assigned_approver_user_id`, Workflow steps 10–12 (`verify_goods_receipt`, `update_ims_inventory`, `notify_crm_fulfilment`), Outbound propagation queue, and Telegram tables (`telegram_identity_links`, `telegram_link_tokens`, `notification_events`). | **YES** (1 additive Alembic migration `0011`, backward-compatible) | **YES — After Track A** |
| **Track C — Frontend UX & Control-Centre Upgrades** | Live auto-refreshing Overview Control Centre with exception queues & setup checklist, 1-click Definition generator, visual row-based Field Mapping builder, guided Sync operation selector + Checkpoint & Canonical Data explorer, OAuth PKCE & Webhook Secret UI forms, Multi-line + Vendor Recommendation + Override Reason + Goods Receipt Workflow UI, Conflict Owner & Custom Value UI, Telegram linking & notification log UI. | **NO** (Frontend TypeScript/React only) | **YES — Pairs with Track A & Track B** |

---

## 2. P0 — Critical Correctness, Security, and Durability

### `P0-1`: Enforce Ownership Engine on Every Synchronization & Canonical Write Path
- **Problem:** `_upsert_canonical_from_mapped` (`backend/app/modules/sync_engine/service.py:264-487`) and direct canonical upserts (`canonical_model/service.py`) mutate canonical tables without calling `evaluate_field_update`, allowing non-authoritative sources to overwrite protected fields (`on_hand_qty`, `total_amount`, `status`).
- **Fix:**
  1. Create a shared helper `apply_governed_field_updates(db, *, organization_id, actor_user_id, entity_type, entity_id, existing_obj, incoming_fields, incoming_source_connection_id, existing_source_connection_id, incoming_updated_at)` that iterates over each field in `incoming_fields`, calls `ownership.service.evaluate_field_update`, only applies fields where `decision == "apply_incoming"`, and records `OwnershipConflict` rows when `decision == "conflict_queued"`.
  2. Call this helper for every existing entity update in `_upsert_canonical_from_mapped` (`Customer`, `Product`, `InventoryBalance`, `SalesOrder`, `Vendor`) and `canonical_model/service.py:upsert_inventory_balance`.
- **Complexity:** Medium | **Effort:** ~2 hours | **Risk:** Low | **DB Migration:** No
- **Dependencies:** None
- **Acceptance Criteria:** Live Probe 1 scenario (`conn_a` authoritative for `inventory_balance.on_hand_qty = 10.0`, non-authoritative `conn_b` sends webhook `on_hand_qty = 999.0`) queues 1 `OwnershipConflict` (`status="open"`) and leaves canonical `on_hand_qty == 10.0`.

### `P0-2`: Materialize Conflict Resolution into Canonical Records & Trigger Propagation
- **Problem:** `resolve_conflict` (`backend/app/modules/ownership/service.py:414-463`) updates the `OwnershipConflict` row to `resolved`, but never writes `resolved_value` to the target canonical entity row.
- **Fix:**
  1. Inside `resolve_conflict`, load the target canonical entity row (`Customer`, `Product`, `InventoryBalance`, `SalesOrder`, `Vendor`, `PurchaseRequest`, `Reservation`) scoped by `(ctx.organization_id, c.entity_id)`.
  2. When `resolution_action` is `"accept_incoming"` or `"custom_value"`, coerce and assign `resolved_val` to `getattr(entity, c.field_name)` (and recalculate `available_qty = max(on_hand_qty - reserved_qty, 0)` when updating `InventoryBalance`), update provenance, and enqueue outbound propagation events for connected systems authorized to receive that entity/field.
- **Complexity:** Medium | **Effort:** ~1.5 hours | **Risk:** Low | **DB Migration:** No
- **Dependencies:** `P0-1`
- **Acceptance Criteria:** Live Probe 2 scenario (`accept_incoming` with value `42.0` on `inventory_balance.on_hand_qty`) atomically updates canonical `InventoryBalance.on_hand_qty` to `42.0` and records the audit trail.

### `P0-3`: Materialize `SalesOrderLine` Rows During Sales Order Synchronization
- **Problem:** `_upsert_canonical_from_mapped` (`sync_engine/service.py:416-441`) ignores `lines` when syncing a `sales_order`, and `canonical_schemas.py:39-49` strips `lines` into `unknown_fields`. Starting an Order-to-Procurement workflow on any synced sales order crashes with HTTP 500 `IndexError: list index out of range`.
- **Fix:**
  1. Allow `lines` (or `unknown_fields.get("lines")` / `event.payload.get("lines")`) in `sales_order` sync materialization.
  2. When upserting a `SalesOrder` in `_upsert_canonical_from_mapped`, upsert its `SalesOrderLine` rows (resolving `product_id` by `sku` or `product_ext_id`, `quantity`, `unit_price`), and if no `lines` array is provided by a flat order source, synthesize a default line from top-level `sku`/`product_ext_id` and `quantity` if present.
- **Complexity:** Low | **Effort:** ~1 hour | **Risk:** Low | **DB Migration:** No
- **Dependencies:** None
- **Acceptance Criteria:** Live Probe 3 scenario (syncing `SO-1001` from `test-provider` via `/api/v1/sync/runs` and starting `/api/v1/workflows/order-to-procurement`) succeeds with HTTP 201 and creates `SalesOrderLine` rows.

### `P0-4`: Multi-Line Inventory Verification, Shortage Calculation, and Row Locking in Workflow
- **Problem:** `_run_reserve_stock_step` (`workflow_engine/service.py:160-196`) only evaluates `first_line = lines[0]` without locking `InventoryBalance` rows, ignoring shortages on lines `1..N` and crashing with `IndexError` if `lines` is empty.
- **Fix:**
  1. If `len(lines) == 0`, raise a clean `RCHError(status_code=400, error_category="validation_error", code="sales_order_has_no_lines", ...)`.
  2. Iterate over **every** `line` in `lines`, locking the matching `InventoryBalance` row via `.with_for_update()`.
  3. Reserve available stock per line (`Reservation` + external reservation write with line-scoped idempotency key `f"{step.idempotency_key}-L{idx}"`), decrement canonical `available_qty` / increment `reserved_qty`, and collect per-line shortages into `context_payload["shortage_lines"]`.
  4. In `_run_shortage_and_approval_gate`, create a `PurchaseRequestLine` for **every** line with `shortage_qty > 0` and sum `total_estimated_amount`.
- **Complexity:** Medium | **Effort:** ~2.5 hours | **Risk:** Medium | **DB Migration:** No
- **Dependencies:** `P0-3`
- **Acceptance Criteria:** Live Probe 4 scenario (2-line order where Line 1 has 0 shortage and Line 2 has 23 shortage) reserves Line 1 + Line 2 available stock, detects the 23-unit shortage on Line 2, creates `PurchaseRequestLine` for Line 2, and transitions to `awaiting_approval`.

### `P0-5`: Restore Canonical `InventoryBalance` on Workflow Compensation & Rejection
- **Problem:** `compensate_workflow` (`workflow_engine/service.py:857-888`) deletes the external reservation and marks `Reservation.status = "released"`, but leaves canonical `InventoryBalance.reserved_qty` and `available_qty` permanently depleted.
- **Fix:**
  1. When releasing each `Reservation` for the workflow execution (with `InventoryBalance` locked via `.with_for_update()`), decrement `balance.reserved_qty = max(balance.reserved_qty - res.quantity, Decimal("0"))`, recalculate `balance.available_qty = max(balance.on_hand_qty - balance.reserved_qty, Decimal("0"))`, and insert a compensating `StockMovement(movement_type="release", quantity_delta=res.quantity, ...)`.
- **Complexity:** Low | **Effort:** ~1 hour | **Risk:** Low | **DB Migration:** No
- **Dependencies:** `P0-4`
- **Acceptance Criteria:** Live Probe 5 scenario restores `reserved_qty` from `6.0` to `0.0` and `available_qty` from `4.0` to `10.0` immediately after compensation.

### `P0-6`: Eliminate API-vs-Worker Race Condition & Enforce Row-Level Locking
- **Problem:** `ingest_webhook`, `trigger_sync_run`, and `replay_sync_event` dispatch outbox messages to RabbitMQ (where `rch-worker` consumes them) and simultaneously run `process_sync_event` in the API thread without `FOR UPDATE` locking. Also, `approve_or_reject_workflow` has no `FOR UPDATE` lock on `WorkflowExecution`, and operator replay is blocked by `last_synced_hash` loop-prevention.
- **Fix:**
  1. In `process_sync_event`, query `SyncEvent` with `.with_for_update()`. If `event.status in ("processed", "loop_prevented")`, return immediately.
  2. In `dispatch_pending_outbox`, query `OutboxEvent` with `.with_for_update(skip_locked=True)` and optional `organization_id` filter.
  3. When processing inline (`process_immediately=True` or synchronous webhook), mark the `OutboxEvent` as `published` after inline processing (or only publish to RabbitMQ when `process_immediately=False`) so the worker and API thread never double-execute the same event.
  4. Skip the `existing_link.last_synced_hash == event.payload_hash` check when `event.replay_count > 0`.
  5. Lock `WorkflowExecution` with `.with_for_update()` in `approve_or_reject_workflow`, `reconcile_uncertain_workflow`, and `compensate_workflow`.
- **Complexity:** Medium | **Effort:** ~2 hours | **Risk:** Low | **DB Migration:** No
- **Dependencies:** None
- **Acceptance Criteria:** Concurrent worker + API calls or concurrent approval requests never double-process an event or create duplicate purchase orders; replaying a processed/failed event re-runs mapping and ownership evaluation cleanly.

### `P0-7`: Automatic Polling Fallback in Scheduler & Live Connection Health Tracking
- **Problem:** `scheduler.py` never polls due `SyncCheckpoint` rows; `trigger_sync_run` resets offset cursors to `len(items)` on the last page; failed outbound operations in `integration_engine/service.py` never update `conn.health_status`.
- **Fix:**
  1. In `scheduler.py:run_scheduler_tick()`, query due `SyncCheckpoint` rows (`next_poll_at <= utcnow()`) with `FOR UPDATE SKIP LOCKED` and invoke `trigger_sync_run` in `scheduled_poll` mode.
  2. Fix cursor progression in `trigger_sync_run` so offset cursors advance monotonically (`int(cursor_before or 0) + len(items)` when `next_cursor is None` and `len(items) > 0`, or retain `cursor_before` when `len(items) == 0`).
  3. In `integration_engine/service.py:execute_connection_request`, update `conn.health_status = "healthy"` (and `last_health_check_at = utcnow()`) on successful outbound execution, and set `conn.health_status = "unhealthy"` + `conn.last_error_message = exc.message` when `exc.error_category in ("network_error", "timeout", "upstream_server_error", "authentication_error")`.
- **Complexity:** Medium | **Effort:** ~2 hours | **Risk:** Low | **DB Migration:** No
- **Dependencies:** `P0-6`
- **Acceptance Criteria:** Due checkpoints are automatically polled by `rch-scheduler`; an upstream timeout/502 automatically transitions the connection's `health_status` to `unhealthy` and recovers to `healthy` when upstream recovers.

### `P0-8`: Production Secret Validation, Login Rate Limiting, and Docker Volume Durability
- **Problem:** Default dev secrets in `config.py`, no brute-force rate limit on `/api/v1/auth/login`, and no named volumes for Redis/RabbitMQ in `docker-compose.yml`.
- **Fix:**
  1. Fail startup if `RCH_ENV == "production"` and default `RCH_ENCRYPTION_KEY` or `RCH_JWT_SECRET` is used.
  2. Add Redis rate limit (15 attempts/min per email/IP) on `/api/v1/auth/login` and record failed login audit events.
  3. Mount `rch_rabbitmq_data` and `rch_redis_data` volumes and set `restart: unless-stopped` in `docker-compose.yml` (when approved).
- **Complexity:** Low | **Effort:** ~1 hour | **Risk:** Low | **DB Migration:** No

---

## 3. P1 — Core User Journeys, Complete 12-Step Procurement, Bidirectional Sync & UX

### `P1-1`: Weighted Vendor Recommendation Engine & Manager Override with Mandatory Reason
- **Problem:** Requirements 4.4 / `REQ-PROC-03..04` specify weighted vendor ranking across **Price**, **Delivery time**, **Reliability**, and **Quality**, plus manager override with a mandatory reason.
- **Fix:**
  1. Add scoring fields to `Vendor` (`unit_price_level` / catalog pricing, `lead_time_days`, `reliability_score` 0–100, `quality_score` 0–100) and per-org weights (`price_weight=0.35`, `delivery_weight=0.25`, `reliability_weight=0.20`, `quality_weight=0.20`).
  2. During Step 2 (`create_purchase_request`), score all active organization vendors, select the highest-scoring vendor as `recommended_vendor_id`, and store the ranked breakdown in `step2.output_payload["vendor_recommendations"]`.
  3. In `ApproveWorkflowRequest`, accept optional `override_vendor_id` and `override_reason`; if `override_vendor_id != recommended_vendor_id` and `not override_reason`, reject with HTTP 400 `vendor_override_reason_required`. Record override and reason in `PurchaseRequest` and `AuditEvent`.
- **Complexity:** Medium | **Effort:** ~3 hours | **Risk:** Low | **DB Migration:** Yes (`0011`)

### `P1-2`: Procurement Post-PO Fulfilment Stages (Steps 10–12) & Event-Driven CRM Trigger
- **Problem:** Workflow stops at Step 9 (`submit_purchase_order`). Steps 10 (`verify_goods_receipt`), 11 (`update_ims_inventory`), and 12 (`notify_crm_fulfilment`), as well as automatic triggering when a won CRM order is synced, are missing.
- **Fix:**
  1. Add `POST /api/v1/workflows/executions/{execution_id}/goods-receipt` to record & verify `GoodsReceipt` against the submitted `PurchaseOrderReference` (Step 10), update canonical `InventoryBalance` + push stock receipt to IMS if write-supported (Step 11), and update `SalesOrder.status = "fulfilled"` + push fulfilment status to CRM if write-supported (Step 12).
  2. When a `sales_order` sync event completes with `status in ("won", "confirmed")` and the organization has auto-procurement enabled (or via a 1-click "Run Procurement" prompt), automatically trigger or queue `start_order_to_procurement`.
  3. Enforce `assigned_approver_user_id` on `PurchaseRequest` / `WorkflowExecution` when assigned.
- **Complexity:** Medium | **Effort:** ~3.5 hours | **Risk:** Medium | **DB Migration:** Yes (`0011`)

### `P1-3`: Outbound Bidirectional Propagation, Field Write Permissions, Conflict Owner Assignment & Deletion Review
- **Problem:** Sync is inbound-only; conflicts have no `assigned_user_id`; deletions execute immediately without manual review.
- **Fix:**
  1. Add `assigned_user_id` to `OwnershipPolicy` and `OwnershipConflict`, and `allowed_writer_connection_ids` / `propagate_target_connection_ids` to `OwnershipPolicy`.
  2. When a canonical entity is updated (via authoritative sync or conflict resolution), enqueue outbound propagation tasks to authorized connections whose manifest & active definition declare `supports_write=True` for that resource, tagging outbound payloads with `"_rch_origin": True` so echo webhooks are automatically loop-prevented.
  3. Change `POST /api/v1/governance/delete-entity` to queue a `pending_review` deletion request when deletion review is required, and add `POST /api/v1/governance/delete-requests/{id}/approve`.
- **Complexity:** Medium | **Effort:** ~3 hours | **Risk:** Medium | **DB Migration:** Yes (`0011`)

### `P1-4`: Self-Explanatory Enterprise UI/UX & Operations Control Centre
- **Problem:** Overview is a passive counter grid; Connection Definition and Field Mapping still require raw JSON for manual configuration; Sync requires typing operation names; OAuth PKCE, webhook secret, checkpoints, and mapping history are unwired.
- **Fix:**
  1. **Overview Operations Control Centre (`/`)**: Auto-refresh every 10s (with pause toggle), show **Integration Health Cards** (healthy vs. unhealthy connections), **Action Required Queues** (Pending Approvals, Open Conflicts, Uncertain/Blocked Workflows, Dead-Letter Events) with direct action links, and a **Guided Setup Progress Banner** for new organizations.
  2. **Connections & Configuration (`/connections`, `/connections/[id]`)**: Add CRM / IMS / VMS / Test Harness starter manifest templates, a 1-click **"Generate & Activate Default Definition"** button from discovered/manifest resources, interactive **OAuth 2.0 PKCE** form, and **Webhook Signing Secret** form.
  3. **Visual Field Mapping Builder (`/mappings`)**: Add a row-by-row visual mapping table (`Source Field` dropdown from discovered schema $\rightarrow$ `Transform` $\rightarrow$ `Canonical Field` $\rightarrow$ `Default`) synced bi-directionally with the collapsible JSON view, plus a **Mapping History** modal.
  4. **Guided Sync & Canonical Data Inspector (`/sync`)**: Replace free-text `Definition Operation Name` with a dropdown populated from the connection's active definition, display **Sync Checkpoints & Polling Schedule**, and add a **Canonical Records Preview** tab (`customers`, `products`, `inventory-balances`, `sales-orders`, `vendors`).
  5. **Complete Procurement & Conflict UI (`/workflows`, `/stock-policies`)**: Show multi-line reservation/shortage table, weighted vendor ranking cards, vendor override + reason input, Goods Receipt verification button (Steps 10–12), conflict owner assignment, and custom resolution value input.
- **Complexity:** Medium | **Effort:** ~5 hours | **Risk:** Low | **DB Migration:** No (Frontend)

---

## 4. P2 — Telegram Integration Adapter & Extended Capabilities

### `P2-1`: Authenticated Telegram Adapter (`backend/app/modules/telegram/`)
- **Problem:** Section 4.9 requires a Telegram adapter for conflict notifications, procurement proposal notifications with authenticated Approve/Reject callbacks, outage/failure alerts, and `/status`, `/pending`, `/inventory`, `/alerts` commands.
- **Fix:**
  1. Implement `TelegramIdentityLink` (mapping `user_id` + `organization_id` $\leftrightarrow$ `telegram_user_id` + `telegram_chat_id`), `TelegramLinkToken` (short-lived verification token), and `NotificationDeliveryLog`.
  2. Implement `POST /api/v1/telegram/link-token`, `GET /api/v1/telegram/status`, `POST /api/v1/telegram/webhook` (verifying `X-Telegram-Bot-Api-Secret-Token`), and `POST /api/v1/telegram/simulate` (local test harness endpoint to simulate incoming Telegram commands/callbacks without requiring external internet access during automated tests).
  3. Implement `/status`, `/pending`, `/inventory`, `/alerts` read-only command handlers and `approve:<execution_id>` / `reject:<execution_id>` callback handlers that authenticate the linked RCH user, verify `APPROVER_ROLES` / `assigned_approver_user_id`, invoke `approve_or_reject_workflow`, and audit the decision with `"channel": "telegram"`.
  4. Add Telegram linking & notification log panel to `/audit` (`Audit and settings`).
- **Complexity:** Medium | **Effort:** ~4 hours | **Risk:** Low | **DB Migration:** Yes (`0011`)
- **External Dependency Note:** Live push to Telegram servers uses `TELEGRAM_BOT_TOKEN` when configured; when unset, notifications are persisted in `NotificationDeliveryLog` and testable end-to-end via `/api/v1/telegram/simulate` and the UI Notification Log.

### `P2-2`: Scheduled Retention Enforcement Job
- **Problem:** `DataGovernancePolicy.retention_days` and `audit_retention_days` are stored in PostgreSQL but never enforced by a background cleanup job.
- **Fix:** Add a daily/periodic retention enforcement function in `scheduler.py` that purges expired `SyncEvent` and `AuditEvent` records older than each organization's configured `retention_days` / `audit_retention_days` and records a `governance.retention.purge` summary audit event.
- **Complexity:** Low | **Effort:** ~1 hour | **Risk:** Low | **DB Migration:** No
