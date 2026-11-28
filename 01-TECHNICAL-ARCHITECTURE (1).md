# Technical Architecture
## Resource Coordination Hub — v0.1

## 1. Architecture principles

1. Connector independence: vendor-specific logic stays inside adapters.
2. Company control: tenant-configured source-of-truth and workflow policies.
3. At-least-once event delivery with idempotent processing; do not claim exactly-once across third-party systems.
4. Durable state: PostgreSQL is the system of record for RCH configuration, workflow state, and synchronized data.
5. Asynchronous integration: slow or unreliable external APIs must not block user-facing requests.
6. Least privilege: dedicated integration identities and minimum scopes.
7. Observable operations: every event, sync run, workflow execution, and external write is traceable.
8. Modular monolith first; split services only when operational evidence requires it.

## 2. Recommended stack

| Concern | Recommendation | Reason |
|---|---|---|
| Web UI | Next.js + TypeScript | Strong admin UI ecosystem and type safety |
| Styling | Tailwind CSS + accessible component primitives | Consistent, responsive enterprise UI |
| API | Python FastAPI | Existing team familiarity, typed APIs, OpenAPI generation |
| Persistence | PostgreSQL | Transactions, constraints, JSONB for provider metadata |
| ORM/migrations | SQLAlchemy 2.x + Alembic | Explicit models and versioned schema |
| Queue | RabbitMQ | Durable work queues, acknowledgements, routing, dead-letter support |
| Workers | Python workers; Dramatiq or Celery after a small proof | Background sync and workflow execution |
| Cache/coordination | Redis | Cache, short-lived state, rate-limit counters, distributed locks where needed |
| API contract | OpenAPI 3.1.x | REST interface contract |
| Event contract | AsyncAPI 3.x + CloudEvents envelope where appropriate | Document event channels and standardize event metadata |
| Telemetry | OpenTelemetry | Traces, metrics, logs correlation |
| Packaging | Docker Compose for local; managed container platform for deployment | Reproducible environments |

Do not use Redis as the only durable event store. RabbitMQ and PostgreSQL provide the durable processing/state foundations; Redis is an optimization and coordination tool.

## 3. Logical components

### 3.1 Web application
- Organization dashboard
- Integration catalog and connection wizard
- Connector configuration and capability display
- Mapping studio
- Sync policy editor
- Workflow and stock threshold configuration
- Run history, failures, and audit views
- Organization, role, and governance settings

### 3.2 API application
Responsibilities:
- Authenticate users and establish tenant context.
- Enforce role and object-level authorization.
- Validate configuration and business commands.
- Persist commands and outbox records in a transaction.
- Return job/run identifiers for asynchronous work.

It should not perform long-running bulk synchronization inside a request.

### 3.3 Integration manager
- Connector registry and versioning.
- Connection instances and credential references.
- Provider capability discovery.
- Connection health checks.
- OAuth callback handling and token refresh.
- Credential rotation and revocation.

### 3.4 Connector adapter contract
Each adapter implements a stable internal interface, for example:
- `validate_credentials()`
- `discover_objects()`
- `discover_fields(object_type)`
- `read_records(query, cursor)`
- `get_record(record_id)`
- `create_record(payload)`
- `update_record(record_id, payload)`
- `register_webhook(subscription)`
- `verify_webhook(headers, body)`
- `get_changes(cursor, since)`
- `get_rate_limit_state()`

Methods are capability-dependent. An adapter must return `UnsupportedCapability` rather than pretending an operation exists.

Connector metadata should declare:
- Provider and product version.
- Authentication methods.
- Supported objects and operations.
- Webhook/event support.
- Polling support.
- Bulk API support.
- Pagination model.
- Rate limits and retry hints.
- API plan/edition requirements.
- Data types and custom-field support.

### 3.5 Ingestion and synchronization
Input paths:
- Webhook receiver.
- Scheduled polling.
- Authorized manual sync.
- Initial backfill.

Processing stages:
1. Verify source and webhook authenticity where supported.
2. Persist raw event envelope and delivery metadata.
3. Deduplicate by provider event ID or stable idempotency fingerprint.
4. Enqueue processing.
5. Fetch full record if webhook contains only a notification.
6. Normalize provider payload into canonical model.
7. Apply field mapping and transformation.
8. Apply tenant data-governance policy.
9. Resolve ownership/conflict policy.
10. Upsert synchronized record and append history.
11. Emit internal domain event.
12. Trigger relevant workflow.
13. Record outcome and cursor.

Webhook endpoints should acknowledge quickly after durable acceptance; processing happens asynchronously.

### 3.6 Mapping engine
Two user-selected modes:
- Automated: metadata discovery plus deterministic suggestions based on normalized names, labels, types, requiredness, relationships, and sample values where permitted.
- Manual: user selects source and target fields and transformations.

Both modes produce the same versioned mapping configuration. Users can edit, disable, or override any individual mapping.

Suggested confidence bands are UI guidance, not proof of semantic equivalence:
- High: propose for review.
- Medium: show alternatives.
- Low: require manual mapping.

Do not use an LLM as a silent authority for mapping. If AI assistance is added later, keep it optional, disclose data sent to the model, and require approval for consequential fields.

### 3.7 Canonical data model
Canonical models are the internal coordination language, not a claim that every provider has identical semantics.

Initial entities:
- Customer
- Product
- InventoryItem / StockBalance
- StockMovement
- SalesOrder and SalesOrderLine
- Vendor
- PurchaseRequest / PurchaseOrder
- GoodsReceipt
- IntegrationConnection
- ExternalRecordLink
- SyncRun / SyncEvent
- WorkflowDefinition / WorkflowExecution
- FieldMapping
- DataPolicy

Keep provider-specific fields in a controlled extension JSONB object with schema/version metadata; do not put every vendor payload into unvalidated business columns.

### 3.8 Workflow engine
Use explicit, persisted state transitions rather than a long-running in-memory function.

Initial order workflow states:
`RECEIVED -> VALIDATING -> INVENTORY_CHECK -> RESERVED | PROCUREMENT_REQUIRED -> PROCUREMENT_PENDING -> AWAITING_RECEIPT -> RECEIVED_AND_VERIFIED -> FULFILMENT_READY -> CRM_UPDATED -> COMPLETED`

Failure/exception states:
`RETRY_WAIT`, `APPROVAL_REQUIRED`, `CONFLICT_REVIEW`, `FAILED`, `CANCELLED`, `COMPENSATION_REQUIRED`.

Workflow steps must be idempotent and persist external references and outcomes.

### 3.9 Queue and reliability
- PostgreSQL transactional outbox: write state change and outbox event in the same DB transaction.
- Outbox publisher sends to RabbitMQ and marks publication.
- Consumers acknowledge only after durable state update.
- Retry transient errors with exponential backoff and jitter.
- Respect `Retry-After` and provider-specific rate limits.
- Route exhausted or non-retryable messages to dead-letter queues.
- Provide replay after operator review.
- Use idempotency keys for all internal commands and external writes where supported.
- Store provider cursor/checkpoint only after the corresponding page/batch is durably processed.

At-least-once delivery is expected. Deduplication and idempotent handlers prevent duplicate business effects.

## 4. Synchronization strategy

### Real-time
Use provider webhooks, change-data-capture, event streams, or Pub/Sub where supported. Validate signatures and replay windows where the provider supports them. Persist before acknowledging.

### Scheduled
Use polling for providers without reliable events, missed-event reconciliation, or periodic consistency checks. Use per-connection cursors and provider rate-limit budgets.

### Manual
Admin-triggered sync must still use the same job pipeline, authorization, idempotency, and audit trail.

### Conflict resolution
Tenant config can define:
- Source-of-truth per entity/field.
- Source priority.
- Last-write-wins only when explicitly selected and timestamps are trustworthy.
- Reject-and-review for conflicting writes.
- Merge rules for explicitly mergeable fields.

Never assume last-write-wins is safe for stock quantities, financial amounts, or order status.

## 5. Stock and procurement safety

Stock must be modeled as movements/reservations, not only a mutable quantity.

Recommended quantities:
- `on_hand`
- `reserved`
- `available = on_hand - reserved`
- `on_order`
- `safety_stock`
- `reorder_point`
- `reorder_quantity` or policy

Reservation must be concurrency-safe. Use a database transaction and row-level lock or atomic conditional update in RCH's own operational ledger. If IMS is authoritative, the connector must invoke the IMS's supported reservation operation and reconcile the result.

Threshold policy should specify:
- Product/location scope.
- Threshold/reorder point.
- Minimum order quantity and pack size.
- Lead time and safety stock.
- Preferred/approved vendors.
- Approval requirement.
- Cooldown/de-duplication rule.
- Notification/escalation policy.

A threshold trigger should create a procurement recommendation/request, not necessarily submit a binding purchase order without company authorization.

## 6. Data governance and security

### Tenant isolation
- Every tenant-owned row has `organization_id`.
- Enforce tenant scope in service/repository layer and PostgreSQL Row-Level Security where operationally appropriate.
- Never trust tenant ID supplied only by client request; derive it from authenticated membership.
- Test cross-tenant access for every endpoint and background worker.

### Credentials
- Store secrets in a managed secret manager or envelope-encrypted credential store.
- Encrypt at rest with KMS-backed keys where available.
- Never log tokens, API keys, full authorization headers, or secret payloads.
- Use per-connection credentials and minimum scopes.
- Support revoke, rotate, and reconnect flows.

### Authentication
- OIDC/OAuth 2.0 for user identity where available.
- Authorization Code with PKCE for browser-based authorization.
- Validate exact redirect URIs, state, issuer/audience, nonce where applicable.
- Avoid implicit and resource-owner-password flows.
- Service-to-service auth uses short-lived credentials where feasible.

### Data protection
- TLS in transit.
- Encryption at rest.
- Field-level access control for sensitive customer fields.
- Data classification and purpose tags.
- Configurable retention and deletion workflows.
- Data export and correction workflows as required.
- Audit every access to sensitive data and every policy change.
- Separate operational processing permission from any future AI model-training permission.

Important: “collect by default” must not be implemented as an unconditional legal default. Data ingestion must be limited to configured scopes and the company's documented authority, notices, purposes, contractual instructions, and applicable law. A ticket can be an operational request channel but cannot replace legally required rights handling.

## 7. Observability
Correlate:
- `organization_id`
- `connection_id`
- `sync_run_id`
- `event_id`
- `workflow_execution_id`
- `correlation_id`
- `external_record_id`

Metrics:
- Event ingestion rate.
- Queue depth and oldest message age.
- Sync lag per connection.
- Success/failure rate.
- Retry count.
- API rate-limit responses.
- Dead-letter count.
- Workflow duration.
- External API latency.
- Connector health.

Do not put personal data or secrets in metric labels.

## 8. Deployment topology

Initial deployment:
- Web frontend container.
- API container.
- Worker container(s).
- Scheduler container.
- PostgreSQL managed database.
- RabbitMQ managed or separately operated.
- Redis managed or separately operated.
- Object storage for encrypted raw payload archives only if justified by retention policy.
- Centralized logs/metrics/traces.
- Secret manager and key management.

Use separate development, staging, and production environments. Production secrets and customer data must never be copied into local development without an approved anonymization process.

## 9. Architecture evolution
Start as a modular monolith with independent worker processes. Potential future extraction boundaries:
- Connector runtime.
- Workflow execution.
- Data/analytics pipeline.
- Tenant identity and governance.

Do not split into microservices until scaling, deployment independence, or team ownership justifies the operational cost.
