# Database Schema Design
## Resource Coordination Hub — v0.1

This is a logical starting schema. It must be reviewed against the selected connectors and finalized before migrations are written.

## 1. Modeling principles

- UUID primary keys.
- Tenant-owned tables include `organization_id`.
- External IDs are never used as internal primary keys.
- Unique constraints include tenant and connection boundaries.
- UTC timestamps.
- Soft deletion only where recovery/audit requirements justify it; otherwise use explicit lifecycle status.
- Store normalized fields in typed columns; provider extensions in versioned JSONB.
- Store secrets outside ordinary relational rows or as encrypted secret references.
- Historical data is append-oriented.

## 2. Core tables

### organizations
- `id UUID PK`
- `name TEXT`
- `slug TEXT UNIQUE`
- `status TEXT`
- `created_at TIMESTAMPTZ`
- `updated_at TIMESTAMPTZ`

### users
- `id UUID PK`
- `identity_subject TEXT UNIQUE`
- `email CITEXT`
- `display_name TEXT`
- `status TEXT`
- timestamps

### organization_memberships
- `id UUID PK`
- `organization_id UUID FK`
- `user_id UUID FK`
- `role TEXT`
- `status TEXT`
- unique `(organization_id, user_id)`

### connector_definitions
- `id UUID PK`
- `connector_key TEXT UNIQUE`
- `provider_name TEXT`
- `product_name TEXT`
- `version TEXT`
- `capability_manifest JSONB`
- `status TEXT`

### integration_connections
- `id UUID PK`
- `organization_id UUID FK`
- `connector_definition_id UUID FK`
- `display_name TEXT`
- `environment TEXT`
- `base_url TEXT`
- `auth_method TEXT`
- `secret_reference TEXT`
- `status TEXT`
- `capability_snapshot JSONB`
- `last_health_check_at TIMESTAMPTZ`
- timestamps

### connection_sync_policies
- `id UUID PK`
- `organization_id UUID FK`
- `connection_id UUID FK`
- `object_key TEXT`
- `mode TEXT` (`webhook`, `polling`, `hybrid`, `manual`)
- `direction TEXT`
- `interval_seconds INTEGER NULL`
- `enabled BOOLEAN`
- `last_cursor TEXT NULL`
- `next_run_at TIMESTAMPTZ NULL`
- unique `(connection_id, object_key)`

### field_mappings
- `id UUID PK`
- `organization_id UUID FK`
- `connection_id UUID FK`
- `source_object TEXT`
- `target_entity TEXT`
- `mapping_mode TEXT` (`manual`, `automated`)
- `mapping_version INTEGER`
- `direction TEXT`
- `status TEXT`
- `created_by UUID FK`
- timestamps

### field_mapping_rules
- `id UUID PK`
- `organization_id UUID FK`
- `mapping_id UUID FK`
- `source_field TEXT`
- `target_field TEXT`
- `transformation_spec JSONB`
- `enabled BOOLEAN`
- `confidence NUMERIC NULL`
- `review_status TEXT`
- `error_policy TEXT`

### ownership_policies
- `id UUID PK`
- `organization_id UUID FK`
- `entity_type TEXT`
- `field_key TEXT NULL`
- `authoritative_connection_id UUID FK`
- `conflict_strategy TEXT`
- `policy_version INTEGER`
- `status TEXT`

### external_record_links
- `id UUID PK`
- `organization_id UUID FK`
- `connection_id UUID FK`
- `entity_type TEXT`
- `internal_record_id UUID`
- `external_record_id TEXT`
- `external_parent_id TEXT NULL`
- `last_seen_version TEXT NULL`
- `last_synced_at TIMESTAMPTZ`
- unique `(connection_id, entity_type, external_record_id)`

### customers
- `id UUID PK`
- `organization_id UUID FK`
- `display_name TEXT`
- `email TEXT NULL`
- `phone TEXT NULL`
- `status TEXT`
- `data_classification TEXT`
- `source_metadata JSONB`
- timestamps

### products
- `id UUID PK`
- `organization_id UUID FK`
- `sku TEXT`
- `name TEXT`
- `unit_of_measure TEXT`
- `status TEXT`
- `attributes JSONB`
- unique `(organization_id, sku)`

### inventory_balances
- `id UUID PK`
- `organization_id UUID FK`
- `product_id UUID FK`
- `location_key TEXT`
- `on_hand NUMERIC(18,4)`
- `reserved NUMERIC(18,4)`
- `available NUMERIC(18,4)` (derived or maintained transactionally)
- `on_order NUMERIC(18,4)`
- `source_connection_id UUID FK`
- `observed_at TIMESTAMPTZ`
- unique `(organization_id, product_id, location_key, source_connection_id)`

### stock_movements
- `id UUID PK`
- `organization_id UUID FK`
- `product_id UUID FK`
- `location_key TEXT`
- `movement_type TEXT`
- `quantity NUMERIC(18,4)`
- `unit_of_measure TEXT`
- `external_reference TEXT NULL`
- `occurred_at TIMESTAMPTZ`
- `source_connection_id UUID FK`
- `payload_reference TEXT NULL`

### sales_orders
- `id UUID PK`
- `organization_id UUID FK`
- `customer_id UUID FK NULL`
- `order_number TEXT`
- `status TEXT`
- `currency CHAR(3)`
- `total_amount NUMERIC(18,4)`
- `source_connection_id UUID FK`
- `source_external_id TEXT`
- `ordered_at TIMESTAMPTZ`
- unique `(organization_id, source_connection_id, source_external_id)`

### sales_order_lines
- `id UUID PK`
- `organization_id UUID FK`
- `sales_order_id UUID FK`
- `product_id UUID FK NULL`
- `external_product_ref TEXT NULL`
- `quantity NUMERIC(18,4)`
- `unit_of_measure TEXT`
- `unit_price NUMERIC(18,4)`
- `line_status TEXT`

### vendors
- `id UUID PK`
- `organization_id UUID FK`
- `vendor_code TEXT NULL`
- `name TEXT`
- `status TEXT`
- `attributes JSONB`
- timestamps

### purchase_requests
- `id UUID PK`
- `organization_id UUID FK`
- `request_number TEXT`
- `status TEXT`
- `reason TEXT`
- `approval_status TEXT`
- `source_workflow_execution_id UUID`
- `vendor_id UUID FK NULL`
- `source_connection_id UUID FK NULL`
- `external_id TEXT NULL`
- timestamps

### goods_receipts
- `id UUID PK`
- `organization_id UUID FK`
- `purchase_request_id UUID FK`
- `status TEXT`
- `received_at TIMESTAMPTZ NULL`
- `verified_by UUID FK NULL`
- `verification_metadata JSONB`

### workflow_definitions
- `id UUID PK`
- `organization_id UUID FK`
- `key TEXT`
- `name TEXT`
- `version INTEGER`
- `definition JSONB`
- `status TEXT`
- unique `(organization_id, key, version)`

### workflow_executions
- `id UUID PK`
- `organization_id UUID FK`
- `workflow_definition_id UUID FK`
- `source_event_id UUID NULL`
- `business_key TEXT`
- `status TEXT`
- `current_step TEXT`
- `started_at TIMESTAMPTZ`
- `completed_at TIMESTAMPTZ NULL`
- unique `(organization_id, business_key, workflow_definition_id)`

### workflow_step_executions
- `id UUID PK`
- `organization_id UUID FK`
- `workflow_execution_id UUID FK`
- `step_key TEXT`
- `attempt INTEGER`
- `status TEXT`
- `input_reference TEXT NULL`
- `output_reference TEXT NULL`
- `external_reference TEXT NULL`
- `error_code TEXT NULL`
- `started_at TIMESTAMPTZ`
- `finished_at TIMESTAMPTZ NULL`

### stock_policies
- `id UUID PK`
- `organization_id UUID FK`
- `product_id UUID FK`
- `location_key TEXT`
- `reorder_point NUMERIC(18,4)`
- `target_stock NUMERIC(18,4)`
- `safety_stock NUMERIC(18,4)`
- `approval_required BOOLEAN`
- `cooldown_seconds INTEGER`
- `preferred_vendor_ids UUID[]`
- `status TEXT`

### sync_events
- `id UUID PK`
- `organization_id UUID FK`
- `connection_id UUID FK`
- `provider_event_id TEXT NULL`
- `event_fingerprint TEXT`
- `event_type TEXT`
- `external_record_id TEXT NULL`
- `received_at TIMESTAMPTZ`
- `processed_at TIMESTAMPTZ NULL`
- `status TEXT`
- unique `(connection_id, event_fingerprint)`

### sync_runs
- `id UUID PK`
- `organization_id UUID FK`
- `connection_id UUID FK`
- `trigger_type TEXT`
- `status TEXT`
- `started_by UUID FK NULL`
- `started_at TIMESTAMPTZ`
- `finished_at TIMESTAMPTZ NULL`
- `records_read INTEGER`
- `records_created INTEGER`
- `records_updated INTEGER`
- `records_failed INTEGER`
- `correlation_id UUID`

### record_history
- `id UUID PK`
- `organization_id UUID FK`
- `entity_type TEXT`
- `internal_record_id UUID`
- `source_connection_id UUID FK`
- `source_external_id TEXT`
- `change_type TEXT`
- `changed_fields JSONB`
- `before_snapshot JSONB NULL`
- `after_snapshot JSONB NULL`
- `occurred_at TIMESTAMPTZ`
- `recorded_at TIMESTAMPTZ`
- `retention_class TEXT`

### data_policies
- `id UUID PK`
- `organization_id UUID FK`
- `scope_key TEXT`
- `purpose TEXT`
- `collection_enabled BOOLEAN`
- `fields_allowed TEXT[]`
- `retention_days INTEGER NULL`
- `policy_version INTEGER`
- `effective_at TIMESTAMPTZ`
- `status TEXT`

### audit_events
- `id UUID PK`
- `organization_id UUID FK`
- `actor_type TEXT`
- `actor_id UUID NULL`
- `action TEXT`
- `resource_type TEXT`
- `resource_id UUID NULL`
- `outcome TEXT`
- `correlation_id UUID`
- `metadata JSONB`
- `created_at TIMESTAMPTZ`

### outbox_events
- `id UUID PK`
- `organization_id UUID FK`
- `aggregate_type TEXT`
- `aggregate_id UUID`
- `event_type TEXT`
- `payload JSONB`
- `created_at TIMESTAMPTZ`
- `published_at TIMESTAMPTZ NULL`
- `attempts INTEGER`

### idempotency_records
- `id UUID PK`
- `organization_id UUID FK`
- `idempotency_key TEXT`
- `operation TEXT`
- `request_hash TEXT`
- `response_reference TEXT NULL`
- `status TEXT`
- `created_at TIMESTAMPTZ`
- unique `(organization_id, idempotency_key, operation)`

## 3. Relationship summary

- Organization 1:N memberships, connections, mappings, policies, workflows, runs, and audit events.
- Connection 1:N sync policies, mappings, external record links, sync events, and sync runs.
- Workflow definition 1:N executions.
- Workflow execution 1:N step executions.
- Sales order 1:N order lines.
- Product 1:N inventory balances and stock movements.
- Purchase request 1:N goods receipts (allow partial receipt).
- Internal record 1:N record history entries.

## 4. Indexes and constraints

Recommended:
- Index all tenant foreign keys with common lookup columns.
- Unique external identity per `(organization_id, connection_id, entity_type, external_record_id)`.
- Unique event fingerprint per connection.
- Unique workflow business key to prevent duplicate executions.
- Partial indexes for active scheduled policies and pending outbox rows.
- Time-based indexes/partitioning for large `sync_events`, `record_history`, and `audit_events` only after measured volume justifies it.
- Numeric stock quantities must use decimal/numeric, never floating point.
- Use optimistic version columns for mutable configuration.

## 5. Data lifecycle

Define separate retention classes for:
- Current synchronized operational records.
- Raw provider payloads.
- Change history.
- Audit events.
- Personal/customer fields.
- Failed event payloads.
- Credentials (secret manager lifecycle).

Deletion should remove or irreversibly anonymize eligible copies, indexes, caches, and derived data according to approved retention/legal-hold rules. Preserve only records that have a valid retention basis.

## 6. Future analytics readiness

Capture time-series facts required for forecasting:
- Daily sales quantity by product/location.
- Stock balance snapshots.
- Stock movement events.
- Purchase order quantity and lead time.
- Goods receipt dates and partial receipts.
- Stockout periods and lost-sales indicators where available.
- Promotions/seasonality if source systems provide them.

Do not assume a synchronized customer profile is necessary for inventory forecasting. Future model training should prefer aggregated or pseudonymized operational data and have a separate approval and governance path.
