# RCH — Product Requirements Specification (From User Interview)

> [!IMPORTANT]
> This document records the confirmed product requirements from the user interview and serves as the authoritative baseline against which the Resource Coordination Hub (RCH) repository is audited in [RCH_MASTER_GAP_ANALYSIS.md](file:///Users/osmgx/Desktop/One%20connect/RCH_MASTER_GAP_ANALYSIS.md).

---

## 1. Product Definition & Boundaries

- **Identity:** Resource Coordination Hub (RCH) is a vendor-neutral integration and business workflow coordination platform.
- **Connected System Categories:**
  - Customer Relationship Management (**CRM**)
  - Inventory Management System (**IMS**)
  - Vendor Management System (**VMS**) / ERP procurement endpoints
- **Core Responsibilities:**
  1. Synchronize authorized business data across connected systems.
  2. Normalize and maintain governed canonical records with provenance and external record links.
  3. Enforce field-level source-of-truth ownership, detect conflicts, and route conflicts to assigned owners.
  4. Coordinate cross-system operational workflows (specifically Order-to-Procurement) with mandatory human approval gates.
- **Non-Goal / Boundary:** RCH does **not** automatically replace connected systems as their system of record; each organization explicitly configures which system owns which entity and field.

---

## 2. Confirmed Functional Requirements

### 2.1 Integration Architecture (`REQ-INT`)

| ID | Requirement | Specification |
|---|---|---|
| `REQ-INT-01` | Hybrid integration architecture | Combine a declarative generic REST integration engine with provider-specific adapters where provider protocols, payloads, or auth flows require custom handling. |
| `REQ-INT-02` | Multi-category support | First-class support for CRM, IMS, and VMS integrations without hardcoding any single vendor into core domain logic. |
| `REQ-INT-03` | Customer self-service + admin assistance | Allow organization administrators to self-configure standard connections while supporting RCH administrator assistance for complex definitions/mappings. |
| `REQ-INT-04` | Customer-owned credentials | Customers provide and own their external API credentials; credentials must be encrypted at rest, never exposed in responses/logs, rotatable, and immediately revocable. |
| `REQ-INT-05` | Honest test-provider separation | The Generic Local Test Provider must be explicitly labeled as a non-production test harness and never represented as a real CRM, IMS, or VMS integration. |

### 2.2 Data Synchronization (`REQ-SYNC`)

| ID | Requirement | Specification |
|---|---|---|
| `REQ-SYNC-01` | Full business data synchronization | Synchronize customers, products, inventory locations/balances, sales orders (including order lines), vendors, purchase orders, and goods receipts. |
| `REQ-SYNC-02` | Bidirectional synchronization | Support both inbound ingestion (external $\rightarrow$ RCH canonical) and outbound propagation (RCH canonical $\rightarrow$ authorized connected systems that support write operations on the entity/field). |
| `REQ-SYNC-03` | Webhooks + automatic polling fallback | Ingest real-time webhooks where supported and automatically poll due resources on a configurable schedule when webhooks are unavailable or missed. |
| `REQ-SYNC-04` | Event-driven near-real-time processing | Persist incoming events immediately and process asynchronously via durable RabbitMQ queues and worker processes without race conditions. |
| `REQ-SYNC-05` | Automatic retries with backoff | Retry transient failures (`rate_limited`, `timeout`, `upstream_server_error`, `network_error`) using exponential backoff with jitter while honoring `Retry-After`. |
| `REQ-SYNC-06` | Background initial synchronization | Support non-blocking background initial/backfill synchronization for existing external datasets with progress tracking. |
| `REQ-SYNC-07` | Record-level synchronization history | Maintain full per-record synchronization history (source, timestamp, payload hash, outcome, correlation ID, error details). |
| `REQ-SYNC-08` | Organization-configurable retention | Enforce per-organization data and audit retention periods via scheduled purge/archival jobs. |
| `REQ-SYNC-09` | Crash & restart durability | Persist transactional outbox events, inbox `SyncEvent` rows, and incremental checkpoints so interrupted runs resume cleanly after process or container restarts. |
| `REQ-SYNC-10` | Duplicate event & loop protection | Deduplicate repeat webhook/poll deliveries and prevent bidirectional echo loops using provenance/hash tracking. |

### 2.3 Data Ownership & Conflict Resolution (`REQ-OWN`)

| ID | Requirement | Specification |
|---|---|---|
| `REQ-OWN-01` | Mandatory ownership evaluation on every sync path | **Every** synchronization path (webhook, scheduled poll, manual sync, backfill, reconciliation, replay, and direct canonical upsert) must evaluate field-level ownership and write permissions **before** mutating canonical data or propagating changes. |
| `REQ-OWN-02` | Field-level source-of-truth policies | Support `authoritative_source`, `source_priority`, `manual_review`, `safe_lww` (blocked on protected fields), and `explicit_merge`. |
| `REQ-OWN-03` | Field-level write permissions | Enforce which connections are permitted to read or write specific entities and fields. |
| `REQ-OWN-04` | Conflict assignment to responsible owners | Assign each conflict to a responsible field/entity owner (`assigned_user_id` / role) and notify them. |
| `REQ-OWN-05` | Conflict resolution materialization & propagation | When an assigned owner resolves a conflict (`keep_existing`, `accept_incoming`, `custom_value`), RCH must (a) apply the resolved value to the canonical record, (b) record an immutable audit event, and (c) propagate the update to all authorized connected systems that support writing that entity/field. |
| `REQ-OWN-06` | Governed deletion review | External or internal record deletions must require manual review/approval before propagating deletions across connected systems. |

### 2.4 Procurement Workflow (`REQ-PROC`)

The end-to-end Order-to-Procurement workflow must execute the following **12 stages**:

```mermaid
flowchart TD
    S1["1. CRM Deal Won"] --> S2["2. RCH Receives Event & Materializes Order + Lines"]
    S2 --> S3["3. Check Every Relevant Inventory Line"]
    S3 --> S4["4. Reserve Available Stock & Calculate Line Shortages"]
    S4 --> S5["5. Prepare Procurement Proposal (Purchase Request)"]
    S5 --> S6["6. Recommend Vendors (Weighted Ranking: Price, Delivery, Reliability, Quality)"]
    S6 --> S7["7. Assigned Manager Reviews Proposal (Notification Sent)"]
    S7 --> S8{"8. Manager Approves or Rejects (Override Requires Reason)"}
    S8 -->|Rejected| REJ["Release/Compensate Reservations & Audit Rejection"]
    S8 -->|Approved| S9["9. Submit Approved Purchase Order to VMS"]
    S9 --> S10["10. Verify Goods Receipt"]
    S10 --> S11["11. Update IMS Inventory"]
    S11 --> S12["12. Update CRM Fulfilment Status"]
```

| ID | Requirement | Specification |
|---|---|---|
| `REQ-PROC-01` | Event-driven trigger on CRM deal/order won | Automatically trigger (or queue) the workflow when a won deal / confirmed sales order event is ingested from CRM, in addition to manual operator launch. |
| `REQ-PROC-02` | Multi-line inventory check & shortage calculation | Inspect **every** line item on the sales order against canonical/IMS inventory balances, reserve available stock per line, and compute exact per-line shortages. |
| `REQ-PROC-03` | Weighted vendor recommendation engine | Rank eligible vendors for shortage items using an organization-configurable weighted scoring model across **Price**, **Delivery time (lead time)**, **Reliability**, and **Quality**. |
| `REQ-PROC-04` | Manager vendor override with mandatory reason | Allow the reviewing manager to override the top recommended vendor only when providing a non-empty justification reason recorded in the audit trail. |
| `REQ-PROC-05` | Mandatory approval by assigned approver | Restrict approval/rejection to the specifically assigned approver (or explicit escalation policy). **Never** submit a purchase order to VMS before approval. |
| `REQ-PROC-06` | Post-PO fulfilment loop (Steps 10–12) | Support Goods Receipt verification (Step 10), canonical + external IMS inventory update (Step 11), and outbound CRM fulfilment status notification (Step 12). |
| `REQ-PROC-07` | Full reservation compensation | When a workflow is rejected or compensated, release external IMS reservations **and** restore canonical `InventoryBalance.reserved_qty` and `available_qty` with a compensating `StockMovement`. |

### 2.5 User Access & Security (`REQ-SEC`)

| ID | Requirement | Specification |
|---|---|---|
| `REQ-SEC-01` | Strict tenant isolation | Enforce `organization_id` scoping on every database query, API route, background worker job, cache key, and webhook/callback handler. |
| `REQ-SEC-02` | Role-based access + assigned approvers | Enforce `owner`, `admin`, `operator`, `approver`, and `viewer` roles, plus specific approver assignment on procurement proposals and owner assignment on conflicts. |
| `REQ-SEC-03` | Authenticated Telegram identity linking | Link each Telegram user (`telegram_user_id` / `chat_id`) to an authenticated RCH `User` and `Membership` via a one-time signed verification token before permitting commands or approval callbacks. |
| `REQ-SEC-04` | Secret hygiene & revocation | Require strong non-default secrets in production, redact secrets from all logs/errors/audit payloads, and support immediate credential revocation. |

### 2.6 Reliability & Recovery (`REQ-REL`)

| ID | Requirement | Specification |
|---|---|---|
| `REQ-REL-01` | Durable event persistence during outages | Persist all inbound webhooks and sync events before processing so external system outages never lose events. |
| `REQ-REL-02` | Live connection health tracking & admin outage alerts | Update connection health status automatically when live sync/workflow operations fail due to upstream outages, and immediately notify organization administrators. |
| `REQ-REL-03` | Automatic recovery & resumption | Periodically probe unhealthy connections and automatically resume queued/retrying sync events and paused operations once connectivity recovers. |
| `REQ-REL-04` | Uncertain write reconciliation before retry | When an external write (reservation or PO submission) times out or returns HTTP 503/504, mark the step `uncertain_outcome` and reconcile against the provider using the idempotency key before retrying. |
| `REQ-REL-05` | Duplicate PO & duplicate approval prevention | Enforce database row locking (`SELECT ... FOR UPDATE`) and unique idempotency constraints so concurrent clicks or retries cannot create duplicate purchase orders or duplicate approvals. |

### 2.7 Organization Configuration (`REQ-CFG`)

Each organization must independently configure and isolate its:
1. Connected integrations & credentials.
2. Field-level ownership policies & field write permissions.
3. Synchronization schedules, modes, and retention policies.
4. Conflict owner assignments.
5. Procurement approval rules, thresholds,assigned approvers, and vendor ranking weights.
6. Telegram bot/chat bindings and notification recipients.

### 2.8 Operational Control-Centre Dashboard (`REQ-DASH`)

The Overview (`/`) must act as a live operations control centre prioritizing:
1. **Integration health** (healthy vs. degraded/disconnected connections with direct links).
2. **Synchronization failures & dead-letter events** requiring operator action.
3. **Unresolved ownership conflicts** with assigned owners.
4. **Pending procurement approvals** awaiting manager sign-off.
5. **Blocked / uncertain-outcome workflows** requiring reconciliation or compensation.
6. **Near-real-time updates** (auto-polling / SSE refresh without manual page reload).

### 2.9 Telegram Adapter (`REQ-TG`)

Telegram operates strictly as an authenticated notification and interaction adapter layered on top of RCH services:
1. **Conflict notifications** to assigned field owners (entity, field, existing vs. incoming values, source systems, assigned owner, deep link to RCH conflict).
2. **Procurement proposal notifications** to assigned managers (order summary, shortage lines, weighted vendor recommendation, total cost, inline Approve / Reject callbacks).
3. **Authenticated callback execution:** Inline callbacks must verify linked RCH user identity, organization membership, and assigned-approver authorization, then invoke the RCH workflow approval service and audit the decision.
4. **Outage, sync failure & blocked workflow alerts** to organization administrators.
5. **Read-only bot commands** (scoped to the linked user's active organization): `/status`, `/pending`, `/inventory`, `/alerts`.
6. **Boundary:** External vendor Telegram access is **out of scope** pending product approval and must not be enabled.
