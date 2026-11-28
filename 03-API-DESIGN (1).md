# API Design and Endpoint Catalogue
## Resource Coordination Hub — v0.1

This is a proposed internal API contract. It is not an implementation-generated OpenAPI file and must be validated against the final schema and security review.

## 1. Conventions

Base path: `/api/v1`

- JSON request/response unless otherwise stated.
- UTC timestamps in RFC 3339 format.
- UUID identifiers.
- `organization_id` is derived from authenticated membership; never trust a body-supplied tenant ID.
- Cursor pagination for potentially large collections.
- Mutating operations accept `Idempotency-Key`.
- Use `ETag`/`If-Match` or explicit version fields for concurrent configuration edits.
- Errors use a consistent problem-details structure.
- Long-running work returns `202 Accepted` with a run/job resource.

Example error:
```json
{
  "type": "https://rch.example/errors/validation",
  "title": "Validation failed",
  "status": 422,
  "code": "MAPPING_REQUIRED_FIELD_MISSING",
  "detail": "The destination requires a customer identifier mapping.",
  "correlation_id": "7b5d..."
}
```

## 2. Authentication and authorization

User API:
- OIDC/OAuth2 session or bearer token from approved identity provider.
- Authorization Code + PKCE for browser sign-in.
- Roles and permissions checked on every object access.

Suggested roles:
- `ORG_OWNER`
- `ORG_ADMIN`
- `INTEGRATION_ADMIN`
- `OPERATIONS_MANAGER`
- `PROCUREMENT_APPROVER`
- `VIEWER`
- `AUDITOR`

Integration credentials are separate from user credentials and are never returned by API.

## 3. Organization and membership

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/organizations` | List organizations user belongs to |
| POST | `/organizations` | Create organization |
| GET | `/organizations/{org_id}` | Organization details |
| PATCH | `/organizations/{org_id}` | Update organization settings |
| GET | `/organizations/{org_id}/members` | List members |
| POST | `/organizations/{org_id}/invitations` | Invite member |
| PATCH | `/organizations/{org_id}/members/{member_id}` | Change role/status |

## 4. Connector catalog and connections

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/connectors` | List available connector definitions |
| GET | `/connectors/{connector_key}` | Connector requirements/capabilities |
| POST | `/connections` | Create connection draft |
| GET | `/connections` | List tenant connections |
| GET | `/connections/{connection_id}` | Connection details and health |
| POST | `/connections/{connection_id}/authorize` | Begin OAuth authorization |
| GET | `/oauth/callback/{provider}` | OAuth callback |
| POST | `/connections/{connection_id}/validate` | Validate credentials |
| POST | `/connections/{connection_id}/discover` | Discover objects/fields/capabilities |
| PATCH | `/connections/{connection_id}` | Update connection configuration |
| POST | `/connections/{connection_id}/activate` | Activate after validation |
| POST | `/connections/{connection_id}/pause` | Pause sync |
| POST | `/connections/{connection_id}/revoke` | Revoke/deactivate credentials |
| DELETE | `/connections/{connection_id}` | Delete connection metadata after policy checks |

Create connection example:
```json
{
  "connector_key": "odoo_json2",
  "display_name": "Primary Odoo",
  "environment": "production",
  "auth_method": "api_key",
  "base_url": "https://example.odoo.com",
  "requested_capabilities": ["read_products", "read_stock", "write_reservations"]
}
```
The API key is submitted through a secure secret-ingestion mechanism and must not be stored in ordinary connection JSON or logs.

## 5. Mapping APIs

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/connections/{id}/mapping-discovery` | Generate mapping suggestions |
| GET | `/connections/{id}/mapping-suggestions/{job_id}` | Read suggestions |
| POST | `/mappings` | Create manual/accepted mapping |
| GET | `/mappings` | List mappings |
| GET | `/mappings/{mapping_id}` | Mapping detail |
| PATCH | `/mappings/{mapping_id}` | Edit mapping |
| POST | `/mappings/{mapping_id}/validate` | Validate types/required fields |
| POST | `/mappings/{mapping_id}/dry-run` | Test against sample data |
| POST | `/mappings/{mapping_id}/activate` | Activate version |
| POST | `/mappings/{mapping_id}/disable` | Disable mapping |

Mapping example:
```json
{
  "connection_id": "2c9c...",
  "source_object": "Contacts",
  "target_entity": "customer",
  "mode": "assisted_automated",
  "direction": "source_to_hub",
  "fields": [
    {
      "source_field": "Full_Name",
      "target_field": "display_name",
      "transformation": "trim",
      "enabled": true,
      "review_status": "approved"
    },
    {
      "source_field": "Email",
      "target_field": "email",
      "transformation": "lowercase",
      "enabled": true,
      "review_status": "approved"
    }
  ]
}
```

## 6. Synchronization APIs

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/connections/{id}/sync-runs` | Start manual sync |
| GET | `/sync-runs` | List sync runs |
| GET | `/sync-runs/{run_id}` | Run status and summary |
| GET | `/sync-runs/{run_id}/items` | Item-level outcomes |
| POST | `/sync-runs/{run_id}/retry` | Retry eligible failures |
| POST | `/sync-runs/{run_id}/cancel` | Cancel queued/running work if safe |
| GET | `/sync-events` | Search event history |
| GET | `/dead-letters` | List dead-letter items |
| POST | `/dead-letters/{id}/replay` | Replay after review |

Manual sync example:
```json
{
  "objects": ["customers", "products", "sales_orders"],
  "direction": "source_to_hub",
  "mode": "incremental",
  "reason": "Admin requested reconciliation"
}
```
Response:
```json
{
  "sync_run_id": "e7b2...",
  "status": "queued",
  "accepted_at": "2026-11-27T12:00:00Z"
}
```

## 7. Data and source-of-truth APIs

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/data/customers` | Search synchronized customers |
| GET | `/data/customers/{id}` | Customer detail |
| GET | `/data/products` | Search products |
| GET | `/data/inventory` | Inventory snapshots |
| GET | `/data/orders` | Sales orders |
| GET | `/data/vendors` | Vendors |
| GET | `/data/stock-movements` | Stock movement history |
| GET | `/ownership-policies` | List source-of-truth policies |
| POST | `/ownership-policies` | Create policy |
| PATCH | `/ownership-policies/{id}` | Update policy |
| POST | `/conflicts/{id}/resolve` | Resolve conflict |

## 8. Workflow APIs

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/workflow-templates` | List approved templates |
| POST | `/workflows` | Create workflow |
| GET | `/workflows` | List workflows |
| GET | `/workflows/{id}` | Workflow detail |
| PATCH | `/workflows/{id}` | Edit draft |
| POST | `/workflows/{id}/validate` | Validate dependencies |
| POST | `/workflows/{id}/dry-run` | Simulate workflow |
| POST | `/workflows/{id}/activate` | Activate workflow |
| POST | `/workflows/{id}/pause` | Pause workflow |
| GET | `/workflow-executions` | List executions |
| GET | `/workflow-executions/{id}` | Execution detail |
| POST | `/workflow-executions/{id}/retry` | Retry safe failed step |
| POST | `/workflow-executions/{id}/approve` | Approve gated action |
| POST | `/workflow-executions/{id}/cancel` | Cancel if safe |

## 9. Stock threshold APIs

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/stock-policies` | List threshold policies |
| POST | `/stock-policies` | Create policy |
| PATCH | `/stock-policies/{id}` | Update policy |
| POST | `/stock-policies/{id}/test` | Evaluate policy without purchase action |
| POST | `/stock-policies/{id}/activate` | Activate policy |

Example:
```json
{
  "name": "Main warehouse reorder",
  "product_external_ref": "SKU-100",
  "location_external_ref": "WH-01",
  "reorder_point": 100,
  "target_stock": 250,
  "safety_stock": 30,
  "preferred_vendor_refs": ["VENDOR-12"],
  "approval_required": true,
  "cooldown_hours": 24
}
```

## 10. Webhook receiver APIs

Provider-specific routes:
- `POST /webhooks/{provider}/{connection_public_id}`

Requirements:
- Validate provider signature/token and timestamp where available.
- Use a random, unguessable connection endpoint identifier.
- Do not trust tenant IDs from payload.
- Persist delivery envelope before acknowledging.
- Apply request size limits and replay protection.
- Return provider-required response shape.
- Avoid exposing internal errors to provider.

## 11. Data governance APIs

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/data-policies` | View ingestion/retention policies |
| PATCH | `/data-policies/{id}` | Update permitted scope/purpose |
| POST | `/data-restriction-requests` | Submit restriction request |
| GET | `/data-restriction-requests/{id}` | Track request |
| POST | `/data-subject-requests` | Register applicable data-subject request |
| GET | `/audit-events` | Search audit records |

A ticket workflow may support company requests, but legal rights requests must be handled according to applicable law and contractual roles, with defined deadlines and escalation.

## 12. Standard response and status codes

- `200`: successful read/update
- `201`: resource created
- `202`: asynchronous job accepted
- `204`: successful no-content action
- `400`: malformed request
- `401`: unauthenticated
- `403`: authenticated but not authorized
- `404`: not found (also use to avoid cross-tenant existence disclosure)
- `409`: conflict or stale version
- `422`: semantic validation failure
- `429`: rate limited
- `502/503/504`: upstream/dependency failure

## 13. API contract generation

FastAPI can generate OpenAPI from typed route definitions. Commit the generated OpenAPI document and add CI checks for breaking changes. Document asynchronous events separately with AsyncAPI. Do not hand-maintain a separate API reference that drifts from implementation.
