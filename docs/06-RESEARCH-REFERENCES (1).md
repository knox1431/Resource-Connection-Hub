# Research Notes and Official References
## Resource Coordination Hub — 27 November 2026

This file records public documentation used to shape the proposed design. Provider features and API availability change; validate the current documentation and the customer's subscription/edition before implementing a connector.

## Provider integration research

### Odoo 19
- External JSON-2 API: https://www.odoo.com/documentation/19.0/developer/reference/external_api.html
- API security/transactions: https://www.odoo.com/documentation/19.0/developer/misc/api/odoo.html
- Webhooks: https://www.odoo.com/documentation/19.0/applications/studio/automated_actions/webhooks.html

Findings:
- JSON-2 is available from `/json/2/<model>/<method>` and uses bearer API keys.
- External API access is plan-dependent; the cited documentation states Custom plan access.
- Model and field availability is database-specific and can be discovered from the instance documentation.
- Odoo documents that each JSON-2 call runs in its own SQL transaction; multiple independent calls cannot be chained into one transaction. Critical multi-step operations should be implemented as one server-side method where possible.
- Older external XML-RPC/JSON-RPC endpoints are deprecated with future removal schedules. Avoid building a new connector around deprecated endpoints unless a legacy deployment requires it.

### Salesforce
- Pub/Sub API introduction: https://developer.salesforce.com/docs/platform/pub-sub-api/guide/intro.html
- Pub/Sub authentication: https://developer.salesforce.com/docs/platform/pub-sub-api/guide/supported-auth.html

Findings:
- Pub/Sub API supports platform events and change data capture.
- It is based on gRPC and HTTP/2 and uses Avro event messages.
- Authentication can use OAuth/session-based mechanisms as documented by Salesforce.
- API/edition availability must be checked for the target organization.

### Zoho CRM
- Developer resources: https://www.zoho.com/crm/developer/docs/
- API v8: https://www.zoho.com/crm/developer/docs/api/v8/
- Create webhook: https://www.zoho.com/crm/developer/docs/api/v8/create-webhook.html

Findings:
- Zoho documents core CRUD, metadata, bulk, notification, query, and GraphQL APIs.
- Webhooks can notify external systems of record creation, update, and deletion.
- This provides a basis for metadata-assisted mapping and event-driven ingestion, subject to scopes and edition limits.

## Standards and security references

### OpenAPI
- https://spec.openapis.org/oas/v3.1.1.html
- https://spec.openapis.org/oas/

Use OpenAPI as the machine-readable REST contract. Keep API docs generated from implementation where possible.

### AsyncAPI
- https://www.asyncapi.com/docs/reference/specification/v3.0.0

Use AsyncAPI to document asynchronous channels, operations, message schemas, and correlation information.

### OAuth 2.0 Security Best Current Practice
- https://www.rfc-editor.org/rfc/rfc9700

Use current OAuth security guidance. In particular, use Authorization Code + PKCE for browser-based authorization, exact redirect URI matching, and avoid deprecated/insecure grant types.

### OWASP API Security
- https://owasp.org/projects/api-security-project

Use OWASP API Security Top 10 as a threat-model and test checklist. Pay particular attention to broken object-level authorization, broken authentication, excessive data exposure, resource consumption, and security misconfiguration.

## Research gaps



The following provider-specific research remains necessary before connector implementation:
- HubSpot OAuth, CRM object APIs, webhook subscriptions, rate limits, and API version lifecycle.
- SAP Integration Suite / Event Mesh requirements and tenant landscape.
- Coupa API authentication, scopes, rate limits, and customer-specific modules.
- Microsoft Dynamics 365 and Oracle ERP integration capabilities if in initial target market.
- n8n, Workato, MuleSoft, Boomi, and Make product/architecture/competitive analysis.
- OSWAR Teck's current website design system: colors, typography, component patterns, accessibility, and responsive behavior must be inspected directly before UI tokens are finalized.

## Research integrity note

The findings above are drawn from public vendor/specification documentation. They do not prove that a particular customer's instance has the required API entitlement, enabled modules, scopes, webhook access, or write permissions. Each connection must perform capability discovery and validation.
