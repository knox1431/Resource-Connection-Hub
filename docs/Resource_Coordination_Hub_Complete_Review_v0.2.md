# Resource Coordination Hub — Complete Product Review
## Product, workflow, architecture, data, security, risks and delivery plan
**Version:** 0.2 review edition  
**Date:** 27 November 2026  
**Status:** Proposed design based on discovery; not production-approved

---

## 1. Executive assessment

Resource Coordination Hub (RCH) is an independent, vendor-neutral business integration and workflow-coordination product. It connects an organization's existing CRM, inventory management, vendor management, ERP and custom applications; synchronizes authorized data; and coordinates cross-system business workflows.

RCH is not intended to replace those applications or become the universal system of record. Each organization controls which connected system is authoritative for each entity or field. RCH maintains a governed synchronized copy and operational history to coordinate processes, support traceability and enable future analytics.

**Product thesis:** organizations should not need employees to manually carry the same business event from one disconnected application to another.

**Initial proof point:** automate an order-to-procurement workflow across one CRM, one IMS/ERP inventory module and one VMS/vendor system, including inventory verification, stock reservation or procurement initiation, receipt confirmation and CRM status update.

### Assessment in brief

- The problem is real and technically meaningful.
- The product category is competitive. Integration platforms and iPaaS products already provide connectors, data mapping, automation and monitoring.
- The product needs a narrow, demonstrable first workflow—not a promise to connect every application.
- Reliability, tenant isolation, permissions, data ownership and recoverability are core product features, not later polish.
- The proposed modular-monolith architecture is a sensible starting point.
- The current database/API documents are logical proposals, not implementation-ready specifications.
- AI belongs in a later phase. Storing data now does not automatically make it suitable, lawful or sufficient for model training later.

---

## 2. Product definition and boundary

### What RCH is

1. A connector platform for authorized connections to external business software.
2. A synchronization and transformation layer.
3. A canonical business data layer for cross-system coordination.
4. A persisted workflow engine for business processes.
5. An operational control plane for sync status, errors, approvals and audit.
6. A governed historical data layer that may support future analytics.

### What RCH is not in the first release

- A replacement CRM, IMS, VMS or ERP.
- A guarantee that every vendor exposes the same API operations.
- An unrestricted autonomous purchasing system.
- A general-purpose visual workflow builder with unlimited complexity.
- An AI model-training product.
- A universal master-data-management platform.

### Product boundary diagram

```mermaid
flowchart TB
    subgraph External["Customer's existing systems"]
      CRM["CRM"]
      IMS["IMS / ERP inventory"]
      VMS["VMS / Procurement"]
      OTHER["Other approved APIs"]
    end

    subgraph RCH["Resource Coordination Hub"]
      CON["Connector adapters"]
      SYNC["Synchronization & transformation"]
      CAN["Canonical business data"]
      WF["Workflow orchestration"]
      CTRL["Policies, approvals, audit & monitoring"]
      CON --> SYNC --> CAN
      CAN --> WF
      CTRL --- CON
      CTRL --- SYNC
      CTRL --- WF
    end

    CRM <--> CON
    IMS <--> CON
    VMS <--> CON
    OTHER <--> CON
```

The diagram represents logical boundaries, not a requirement to deploy every box as a separate microservice.

---

## 3. Confirmed requirements versus decisions still open

### Confirmed from discovery

- Connect existing applications rather than force replacement.
- Coordinate customer, product, inventory, order, vendor and procurement information.
- Implement the order-to-procurement workflow.
- Support stock thresholds and replenishment rules.
- Offer manual and assisted automated field mapping.
- Let users edit, disable, replace and add individual mappings.
- Let each organization define source-of-truth rules.
- Support real-time synchronization where the provider supports events, scheduled polling where needed, and authorized manual sync.
- Retry transient failures and expose terminal failures for review.
- Keep a governed synchronized copy and historical changes for operational use and future analytics.
- Customer data may be synchronized from a connected CRM, subject to permissions, purpose, scope, company configuration and applicable law.
- AI is future scope, not an MVP requirement.
- Future AI use cases include stockout prediction, demand forecasting, fast/slow-selling analysis and replenishment recommendations.
- Security, efficiency and connector compatibility are core priorities.

### Decisions not yet approved

These must be settled with the product owner/management before production implementation:

- First connector vendors and actual sandbox/API credentials.
- Deployment model: single-tenant, multi-tenant SaaS, or both.
- Hosting provider, region and data residency.
- Expected tenant count, records, events/day and concurrency.
- Availability target, recovery point objective (RPO) and recovery time objective (RTO).
- Which source systems permit writes, and which operations/scopes are approved.
- Purchase-request and purchase-order approval authority.
- Data retention, deletion and legal-hold rules.
- Contractual privacy roles and customer data-processing terms.
- Commercial connector licensing and API entitlement costs.

Do not silently convert these open items into assumed requirements.

---

## 4. Target users and their jobs

| User | Main job in RCH |
|---|---|
| Organization owner | Set organization policy, authorize systems and govern access |
| Integration administrator | Connect applications, configure credentials, mappings and sync |
| Operations manager | Monitor orders, inventory and workflow exceptions |
| Procurement user | Review vendor choices and approve purchase requests |
| Warehouse/inventory user | Confirm receipt, quality checks and stock changes |
| Auditor/security administrator | Inspect permissions, data flows, configuration changes and audit records |

The MVP should focus on the integration administrator, operations manager and procurement/warehouse users. Avoid building a large role matrix before actual access needs are known.

---

## 5. End-to-end business workflow

### Normal path: sufficient stock

1. Customer order is created in CRM.
2. CRM webhook or polling identifies the order.
3. RCH accepts the event durably and deduplicates it.
4. RCH fetches the complete order if the event is only a notification.
5. The order is normalized and mapped to the canonical model.
6. Workflow checks the inventory authority and available quantity.
7. Inventory is reserved using the IMS's supported reservation operation, or through RCH's own ledger only if RCH is explicitly authoritative for that inventory.
8. RCH records the reservation result.
9. CRM receives the updated order/fulfilment status.
10. Workflow completes and records its audit trail.

### Exception path: insufficient stock

1. Inventory check returns insufficient availability.
2. Workflow records the shortage and determines the procurement quantity using approved policy.
3. RCH identifies eligible vendors from configured vendor data and rules.
4. RCH creates a purchase request or procurement recommendation.
5. Approval is requested if policy requires it.
6. Only after authorization does RCH submit the approved procurement action to the source system.
7. Goods are received and verified.
8. IMS stock is updated through its supported API or approved inventory process.
9. RCH reconciles the new stock and resumes the order workflow.
10. CRM receives the latest fulfilment status.

### Workflow diagram

```mermaid
flowchart TD
    A["Order created in CRM"] --> B["Receive webhook / scheduled poll"]
    B --> C["Persist event and deduplicate"]
    C --> D["Normalize order and validate mapping"]
    D --> E["Check inventory authority"]
    E --> F{"Sufficient available stock?"}
    F -->|Yes| G["Reserve stock"]
    F -->|No| H["Calculate shortage / procurement need"]
    H --> I["Select eligible vendor"]
    I --> J["Create purchase request"]
    J --> K{"Approval required?"}
    K -->|Yes| L["Wait for authorized approval"]
    K -->|No| M["Submit permitted procurement action"]
    L --> M
    M --> N["Receive and verify goods"]
    N --> O["Update / reconcile IMS stock"]
    O --> G
    G --> P["Update CRM fulfilment status"]
    P --> Q["Complete workflow and audit"]
```

### Important correction

“Stock available” is not merely a read operation. If multiple orders arrive concurrently, two workflows must not reserve the same units. Reservation must be atomic in the authoritative inventory system. If the connected IMS does not expose a reservation operation, RCH cannot honestly promise safe reservation by simply reading stock and writing an order status.

---

## 6. Stock-threshold replenishment

Threshold replenishment is a separate trigger from a customer order.

A policy should be scoped by product and location and include:
- Reorder point.
- Target stock or reorder quantity.
- Safety stock.
- Supplier lead time.
- Minimum order quantity and pack size.
- Approved/preferred vendors.
- Approval requirement.
- Cooldown and duplicate-request prevention.

```mermaid
flowchart TD
    A["Stock update or scheduled evaluation"] --> B["Read authoritative stock"]
    B --> C["Calculate available and projected stock"]
    C --> D{"Below configured reorder point?"}
    D -->|No| E["Record evaluation"]
    D -->|Yes| F["Check open procurement requests"]
    F --> G{"Existing request already covers need?"}
    G -->|Yes| H["Do not create duplicate"]
    G -->|No| I["Create replenishment recommendation"]
    I --> J{"Approval required?"}
    J -->|Yes| K["Request approval"]
    J -->|No| L["Submit permitted action"]
    K --> M["Authorized decision"]
    M --> L
```

A threshold crossing should not automatically issue a binding purchase order unless the organization has explicitly configured and authorized that behavior.

---

## 7. System architecture

### Recommended starting architecture

Use a **modular monolith** for the core application, with separately running worker and scheduler processes. Keep clear module boundaries, but do not start with a distributed microservice fleet.

```mermaid
flowchart TB
    USER["Business users / admins"]
    UI["Next.js + TypeScript web app"]
    API["FastAPI application"]
    AUTH["Authentication, tenant context, RBAC"]
    CORE["Domain modules"]
    PG[("PostgreSQL")]
    OUTBOX["Transactional outbox publisher"]
    MQ[("RabbitMQ")]
    WORKER["Sync & workflow workers"]
    SCHED["Scheduler / polling dispatcher"]
    REDIS[("Redis")]
    CONNECT["Connector adapter runtime"]
    PROVIDERS["CRM · IMS/ERP · VMS · custom APIs"]
    OBS["OpenTelemetry / logs / metrics / traces"]

    USER --> UI --> API
    API --> AUTH --> CORE
    CORE <--> PG
    CORE --> OUTBOX --> MQ
    SCHED --> PG
    SCHED --> MQ
    MQ --> WORKER
    WORKER <--> PG
    WORKER <--> REDIS
    WORKER --> CONNECT --> PROVIDERS
    API --> OBS
    WORKER --> OBS
    SCHED --> OBS
```

### Component responsibilities

| Component | Responsibility |
|---|---|
| Web application | Setup, mapping, workflow configuration, monitoring and approvals |
| API | Authenticated commands, validation, tenant authorization and job creation |
| Connector registry | Provider metadata, versioning and capability manifests |
| Connector adapters | Provider-specific authentication, API calls, pagination, events and rate limits |
| Sync engine | Webhook, polling, manual sync, backfill, mapping and reconciliation |
| Canonical data model | Stable internal representation for cross-system operations |
| Workflow engine | Persisted state machine, retries, approvals and compensating actions |
| PostgreSQL | Durable configuration, business data, history and workflow state |
| RabbitMQ | Durable asynchronous work distribution |
| Redis | Cache, rate-limit counters, short-lived coordination and optional locks |
| Scheduler | Dispatch scheduled polling and threshold evaluation |
| Observability | Trace each event, sync run and workflow across modules |

### Why not microservices immediately?

The product has complex domain boundaries, but the first release has uncertain connector scope, workload and team size. A modular monolith is easier to test, deploy and debug. Workers can run as separate processes without splitting every domain into its own service.

Split services only when measurable load, release independence, security isolation or team ownership justifies the operational cost.

---

## 8. Connector architecture

The long-term goal is broad compatibility. The realistic implementation model is a connector ecosystem with a common internal contract.

Each connector must declare a capability manifest:
- Provider and product/version.
- Authentication methods.
- Supported objects and operations.
- Read/write capability by object.
- Webhook/event support.
- Polling support.
- Bulk API support.
- Pagination and cursor model.
- Rate limits and retry behavior.
- Plan/edition requirements.
- Custom-field support and known limitations.

### Connector lifecycle

```mermaid
sequenceDiagram
    actor Admin
    participant UI as RCH Web
    participant API as RCH API
    participant Conn as Connector adapter
    participant SaaS as External provider

    Admin->>UI: Add application
    UI->>API: Create connection request
    API->>Conn: Start auth / validate credentials
    Conn->>SaaS: OAuth or API authentication
    SaaS-->>Conn: Token / auth result
    Conn-->>API: Credential reference + connection result
    API->>Conn: Discover capabilities and fields
    Conn->>SaaS: Metadata / capability requests
    SaaS-->>Conn: Objects, fields, supported operations
    Conn-->>API: Capability manifest
    API-->>UI: Connection status and capabilities
    Admin->>UI: Configure mappings and sync policy
    UI->>API: Save reviewed configuration
```

Do not promise “connect any software” as a literal first-release capability. Some providers lack APIs, restrict API access by plan, expose only read operations, or require customer-specific configuration.

---

## 9. Synchronization design

RCH has three entry paths that must converge on the same processing pipeline:

1. **Event-driven:** webhooks, change-data-capture or provider event streams.
2. **Scheduled:** polling and periodic reconciliation.
3. **Manual:** an authorized administrator starts a sync.

```mermaid
flowchart LR
    WH["Webhook"] --> ACCEPT["Authenticate / validate / persist"]
    POLL["Scheduled poll"] --> FETCH["Fetch changes using cursor"]
    MAN["Manual sync"] --> JOB["Create authorized sync job"]
    ACCEPT --> QUEUE["Durable queue"]
    FETCH --> QUEUE
    JOB --> QUEUE
    QUEUE --> DEDUP["Deduplicate / idempotency"]
    DEDUP --> NORMAL["Normalize and map"]
    NORMAL --> POLICY["Governance + ownership policy"]
    POLICY --> UPSERT["Upsert canonical record"]
    UPSERT --> HISTORY["Append change history"]
    HISTORY --> EVENT["Emit internal event"]
    EVENT --> WF["Trigger workflow"]
```

### Reliability rules

- Persist webhook delivery before acknowledging it.
- Verify webhook signatures and replay protections where the provider supports them.
- Assume at-least-once delivery.
- Make handlers idempotent.
- Store polling cursors/checkpoints only after the relevant batch is durably processed.
- Retry transient errors with exponential backoff and jitter.
- Respect provider `Retry-After` and rate limits.
- Route exhausted or non-retryable jobs to a dead-letter queue.
- Provide operator-visible replay after review.
- Prevent synchronization loops with origin metadata, correlation IDs and event fingerprints.
- Use a transactional outbox so database changes and event publication cannot silently diverge.

**Do not claim exactly-once delivery across third-party systems.** The practical guarantee is at-least-once delivery plus deduplication and idempotent business effects.

### Source-of-truth and conflict handling

Each organization controls ownership by entity or field. For example, it may choose CRM as the authority for customer contact fields and IMS as the authority for stock quantities. These are examples, not fixed product rules.

Possible strategies:
- Authoritative source wins.
- Explicit source priority.
- Last-write-wins only when timestamps are trustworthy and the field is safe.
- Reject and send for human review.
- Merge only for fields with a defined merge rule.

Avoid last-write-wins for stock, money, procurement approvals and consequential order states.

---

## 10. Mapping and canonical data

### Mapping modes

**Manual mapping:** an administrator selects source fields, target fields and transformations.

**Assisted automated mapping:** RCH discovers metadata and proposes candidate mappings based on field names, types, requiredness, relationships and permitted sample values.

Both modes must create the same versioned mapping configuration. Users can edit, disable, replace or add individual rules.

Automated suggestions are not proof of semantic equivalence. High-impact mappings need review and validation. A field called `status` in two products may represent different lifecycle concepts.

### Canonical entities for the first workflow

- Organization and membership.
- Integration connection and provider capability.
- Customer.
- Product.
- Inventory balance and stock movement.
- Sales order and order line.
- Vendor.
- Purchase request / purchase order reference.
- Goods receipt.
- External record link.
- Field mapping and mapping rule.
- Ownership policy.
- Sync event and sync run.
- Workflow definition, execution and step execution.
- Data policy and audit event.

The canonical model is an internal coordination language. It must preserve provider-specific identifiers and selected extension data without blindly copying arbitrary raw payloads into business columns.

---

## 11. Database design review

The current schema draft is a useful logical starting point, but needs changes before implementation.

### Keep

- Organization-scoped records.
- Integration connections and capability snapshots.
- Per-object sync policies and cursors.
- Versioned mappings and ownership policies.
- External record links.
- Workflow definitions, executions and step executions.
- Sync events, sync runs, audit events and outbox events.
- Idempotency records.
- Separate data policies and record history.

### Fix before building

1. Replace `preferred_vendor_ids UUID[]` with a normalized join table such as `stock_policy_vendors`.
2. Add purchase-request/purchase-order line items. A header-only purchase request cannot accurately represent multiple products and quantities.
3. Add inventory location as a first-class entity or well-defined external-location mapping, not only a free-text `location_key`.
4. Add explicit stock reservation records and reservation lifecycle if RCH is responsible for reservations.
5. Add provider credential metadata/version references and token refresh/revocation state; actual secrets stay in a secret manager or encrypted vault.
6. Add webhook subscription records, verification configuration references and delivery-attempt history.
7. Add sync cursor/checkpoint history or versioning so cursor changes can be debugged and recovered.
8. Add mapping validation runs and mapping test results before activation.
9. Add workflow definition schema/version validation and migration rules.
10. Define uniqueness and idempotency for purchase requests, stock threshold triggers and external writes.
11. Avoid storing full customer snapshots in history by default. Use field-level history exclusions and retention policies.
12. Define foreign-key deletion behavior explicitly, especially for audit, history and workflow records.

### Inventory model warning

`available = on_hand - reserved` is a useful derived quantity, but the system must define who owns the authoritative balance and reservation ledger. Do not let RCH and an IMS independently mutate the same stock quantity.

---

## 12. API design review

The existing API catalogue is a proposal, not a complete OpenAPI contract. Group endpoints by domain:

- `/organizations`, `/memberships`
- `/connectors`, `/connections`
- `/connections/{id}/auth`, `/capabilities`, `/health`
- `/mappings`, `/mapping-validation`
- `/sync-policies`, `/sync-runs`, `/sync-runs/{id}/retry`
- `/webhooks/{provider}/{connection_id}`
- `/ownership-policies`
- `/workflow-definitions`, `/workflow-executions`
- `/purchase-requests`, `/approvals`, `/goods-receipts`
- `/stock-policies`
- `/audit-events`

### API rules

- Derive tenant context from authenticated membership; never trust a client-supplied organization ID by itself.
- Use idempotency keys on commands that may be retried.
- Return `202 Accepted` plus a job/run ID for asynchronous sync or workflow commands.
- Use pagination and filtering for histories and large collections.
- Use consistent error codes and correlation IDs.
- Validate OAuth state and exact redirect URI on callbacks.
- Enforce object-level authorization on every resource.
- Publish an OpenAPI contract and test it against implementation.
- Version breaking public API changes deliberately.

---

## 13. Security, privacy and governance

Security is a product requirement because RCH can access several systems containing commercially sensitive and personal data.

### Required controls

- Tenant isolation in every API, query, worker and event.
- Role-based access and object-level authorization.
- OAuth Authorization Code + PKCE where appropriate.
- Least-privilege scopes and dedicated integration accounts.
- Managed secret storage or envelope encryption.
- Encryption in transit and at rest.
- Token refresh, rotation and revocation.
- Audit of connection, mapping, policy, approval and data-access changes.
- Rate limits and resource-consumption controls.
- Webhook signature validation and replay protection.
- Redaction of tokens, secrets and sensitive personal fields from logs.
- Backups, restore tests and incident response procedures.

### Customer data collection

A connected CRM credential is not blanket permission to copy every customer field. Data synchronization must be constrained by documented purpose, permissions, applicable legal basis, customer configuration, field selection, retention and deletion requirements.

Treat privacy compliance as a design and contractual workstream. This review is not a legal opinion. Applicable Indian data-protection requirements and any other relevant jurisdiction must be assessed with qualified legal/compliance input before production customer data is processed.

### Future AI governance

Historical data capture is not the same as permission to train a model. Future AI use needs a separate purpose, approval, data-minimization strategy, retention rules, evaluation and access controls. Inventory forecasting should generally begin with operational quantities and time-series events, not identifiable customer profiles.

---

## 14. UI/UX product structure

Do not build every possible admin screen by default. The initial UI should make the primary job obvious: connect systems, configure safe synchronization, and see whether the business workflow is working.

### MVP screen map

1. Overview: connection health, active workflows, recent sync failures and pending approvals.
2. Connections: provider catalog, connect flow, capability and health view.
3. Mapping: source/target fields, transformations, validation and activation.
4. Sync activity: runs, records processed, errors, retries and replay.
5. Workflow: order-to-procurement status, step history and exceptions.
6. Stock policies: threshold configuration and pending replenishment recommendations.
7. Audit/settings: users, roles, data policies and organization configuration.

### UX principles

- Use familiar enterprise navigation and consistent interaction patterns.
- Reduce visible choices during setup; reveal advanced options progressively.
- Make status and failure states explicit.
- Show users what a mapping will do before activation.
- Make irreversible or financially consequential actions require confirmation/approval.
- Provide actionable error messages: what failed, why, impact, next action and retry eligibility.
- Design for keyboard use, readable contrast, responsive layouts and accessible controls.

A dashboard full of charts is not a substitute for a usable integration setup and recovery experience.

---

## 15. Observability and operations

Every significant operation should carry:
- `organization_id`
- `connection_id`
- `sync_run_id`
- `event_id`
- `workflow_execution_id`
- `correlation_id`

Monitor:
- Connection health and token expiry.
- Webhook delivery failures.
- Sync lag and queue lag.
- Records read/created/updated/failed.
- Provider latency and rate-limit responses.
- Retry count and dead-letter queue depth.
- Workflow duration and stuck executions.
- Reconciliation mismatches.
- Approval wait time.

An operator should be able to answer: what failed, which organization and connection were affected, which records were involved, whether a retry is safe, and what the retry will do.

---

## 16. Testing strategy

### Unit tests
- Mapping transformations.
- Ownership/conflict policy.
- Workflow state transitions.
- Threshold calculation.
- Idempotency key behavior.
- Retry classification and backoff policy.

### Connector contract tests
- Authentication and token refresh.
- Pagination and cursor behavior.
- Rate-limit handling.
- Webhook signature verification.
- Read/write capability behavior.
- Provider error normalization.

### Integration tests
- PostgreSQL transactions and outbox.
- RabbitMQ redelivery and dead-letter behavior.
- Redis unavailable/timeout behavior.
- Worker restart during a workflow.
- Duplicate webhook delivery.
- Polling cursor recovery.

### End-to-end tests
- Connect test CRM, IMS and VMS.
- Map and validate required fields.
- Run an order with sufficient stock.
- Run an order with insufficient stock.
- Approve and reject procurement.
- Receive partial and complete goods.
- Verify CRM update.
- Verify retry, replay and audit.
- Verify cross-tenant access is denied.

### Failure injection tests
- Provider timeout.
- Provider 429/rate limit.
- Expired/revoked token.
- Duplicate/out-of-order event.
- Database interruption.
- Queue outage.
- Worker crash after external write but before local acknowledgement.
- Mapping changed while a sync is running.

---

## 17. Deployment architecture

### Development

Docker Compose can run:
- Web app.
- API.
- Worker.
- Scheduler.
- PostgreSQL.
- RabbitMQ.
- Redis.
- Local telemetry collector if needed.

### Production

Use managed PostgreSQL, managed RabbitMQ or an appropriately operated broker, managed Redis if needed, containerized API/workers, a secret manager, centralized logs/metrics/traces, backups and tested restore procedures.

Do not choose Kubernetes, multi-region active-active or a large microservice topology without workload and operational requirements.

---

## 18. MVP scope and delivery phases

### Phase 0 — Product and connector validation
- Confirm the first three provider systems.
- Obtain sandbox accounts and API entitlements.
- Verify auth, read/write operations, webhook support and rate limits.
- Confirm the first workflow and approval policy.

**Exit criteria:** a documented capability matrix and successful proof-of-connection for each selected provider.

### Phase 1 — Platform foundation
- Organization, membership and authorization.
- Connection registry and credential references.
- Connector interface and one working connector.
- PostgreSQL migrations, outbox and worker baseline.
- Audit and telemetry foundations.

**Exit criteria:** tenant-safe connection creation and a traceable background job.

### Phase 2 — Data mapping and sync
- Metadata discovery.
- Manual mapping.
- Assisted mapping suggestions.
- Mapping validation and versioning.
- Webhook ingestion and polling.
- Idempotency, retry and dead-letter handling.

**Exit criteria:** safe synchronization of selected objects with observable failure recovery.

### Phase 3 — Business workflow
- Canonical order, product, stock, vendor and procurement records.
- Inventory check and safe reservation integration.
- Procurement request and approval.
- Goods receipt and reconciliation.
- CRM status update.

**Exit criteria:** full happy path and shortage path pass end-to-end tests.

### Phase 4 — Threshold replenishment and operations UX
- Stock threshold policies.
- Duplicate request prevention and cooldown.
- Admin monitoring and replay.
- Operational dashboard and audit screens.

**Exit criteria:** threshold workflow operates without duplicate procurement actions and can be audited.

### Phase 5 — Production hardening
- Security review and tenant isolation tests.
- Load and provider rate-limit tests.
- Backup/restore and recovery exercises.
- Retention/deletion implementation.
- Alerting, runbooks and deployment automation.

**Exit criteria:** explicit production-readiness sign-off against agreed SLO, RPO and RTO.

### Later phase — Analytics and AI
- Aggregate sales/stock/lead-time datasets.
- Data quality and feature pipelines.
- Baseline forecasting and evaluation.
- Explainable replenishment recommendations.
- Separate approval and governance for any model training.

---

## 19. Main risks and hard truths

| Risk | Why it matters | Mitigation |
|---|---|---|
| Connector breadth | Every provider has different APIs and limits | Start with three validated connectors |
| No reservation API | A read-then-write flow can oversell stock | Require authoritative atomic reservation or clearly limit the promise |
| Sync loops | Bidirectional updates can echo forever | Origin metadata, event fingerprints and loop tests |
| Duplicate effects | Webhooks and queues redeliver | Idempotent handlers and external idempotency where supported |
| Conflicting ownership | Systems disagree about a field | Explicit per-field ownership and review policy |
| Customer data exposure | RCH centralizes sensitive information | Minimize fields, tenant isolation, retention and legal review |
| Procurement mistakes | Automated writes can create financial commitments | Approval gates and scoped permissions |
| Scope creep | Universal connector platform is enormous | One end-to-end vertical slice first |
| Premature AI | Historical data may be incomplete or biased | Capture useful operational facts; validate later use separately |
| Operational complexity | Queues, workers and connectors fail independently | Observability, runbooks, replay and failure testing |

### Competitive reality

RCH enters a category that already includes integration-platform and workflow-automation products. Its differentiation cannot simply be “we connect apps and automate tasks.” That is table stakes.

A credible differentiation hypothesis is a focused, opinionated coordination product for inventory, order and procurement operations, with transparent source ownership, robust reconciliation and domain-specific workflows. This hypothesis must be tested with actual target customers and a competitor feature comparison before it becomes a marketing claim.

---

## 20. Final architecture recommendation

Proceed with:
- Next.js + TypeScript frontend.
- FastAPI modular-monolith backend.
- PostgreSQL as durable application and workflow store.
- SQLAlchemy 2.x + Alembic.
- RabbitMQ for durable asynchronous processing.
- Redis only for cache and short-lived coordination.
- Python worker and scheduler processes.
- Connector adapters behind a stable internal contract.
- Transactional outbox, idempotent consumers, retries and dead-letter handling.
- OpenAPI for REST and AsyncAPI for event contracts.
- OpenTelemetry for traceability.
- Docker-based development and container deployment.

Do not lock the worker framework, cloud provider, deployment topology or exact connector vendors until a small technical proof validates the required provider APIs and operational needs.

---

## 21. Go / no-go checklist before serious implementation

- [ ] Product owner approves the independent product boundary.
- [ ] First CRM, IMS and VMS are selected.
- [ ] Sandbox accounts and API entitlements are available.
- [ ] Required read/write operations are proven, not assumed.
- [ ] Reservation authority and procurement approval rules are defined.
- [ ] Tenant deployment model is decided.
- [ ] Customer data purposes, fields and retention are approved.
- [ ] Initial scale and reliability targets are documented.
- [ ] Connector capability matrix is complete.
- [ ] One vertical-slice acceptance test is agreed.

**Bottom line:** RCH is a viable engineering direction, but it is not yet a validated commercial product or production-ready architecture. The correct next move is to validate the first three connectors and prove one end-to-end workflow. Do not start by building a universal connector marketplace, a visual workflow builder or AI features.
