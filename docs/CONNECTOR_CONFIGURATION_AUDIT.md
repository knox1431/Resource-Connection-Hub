# RCH — Connector Configuration Audit

## Registered Adapters & Default Configuration

| Adapter Key | Category | Auth Methods | Base URL Handling | Health Probe | Timeout / SSRF Policy |
| --- | --- | --- | --- | --- | --- |
| `hubspot-crm` | Native CRM | `oauth2_auth_code_pkce`, `bearer_token` | `https://api.hubapi.com` (real HubSpot API host) | `/crm/v3/objects/contacts?limit=1` | HTTPS enforced, DNS + private-IP SSRF blocked |
| `odoo-ims` | Native ERP / Inventory | `api_key`, `basic` | User-configured (no placeholder pre-fill); requires `database` in `extra_config` | `/jsonrpc` (`Odoo` JSON-RPC) | HTTPS enforced for external; `http://` only if `is_test_provider` + allowlisted |
| `erpnext-vms` | Native ERP / Vendor | `api_key`, `bearer_token` | User-configured (no `your-company.erpnext.com` pre-fill) | `/api/method/frappe.auth.get_logged_user` | HTTPS enforced, placeholder domains rejected |
| `generic-rest` | Generic Protocol (REST) | `api_key`, `bearer_token`, `basic`, `oauth2_client_credentials` | User-configured (no `api.example.com` pre-fill) | `/` or configured `GET` resource path | HTTPS enforced, placeholder domains rejected |
| `generic-graphql` | Generic Protocol (GraphQL) | `bearer_token`, `api_key`, `basic` | User-configured (no `api.example.com/graphql` pre-fill) | Introspection / configured probe | HTTPS enforced, placeholder domains rejected |
| `generic-soap` | Generic Protocol (SOAP) | `basic`, `api_key`, `bearer_token` | User-configured (no `api.example.com/soap` pre-fill) | WSDL / configured probe | HTTPS enforced, placeholder domains rejected, XXE disabled |
| `generic-local-test-provider` | Development & Demo (`NON-PRODUCTION`) | `oauth2_auth_code_pkce`, `oauth2_client_credentials`, `api_key`, `bearer_token`, `basic` | `http://test-provider:8100` (Docker) or `http://127.0.0.1:8100` (local) | `/health` | Allowed HTTP only when `RCH_ALLOW_LOOPBACK_TEST_PROVIDER=true` and host in `RCH_ALLOWED_TEST_HOSTS` |

## Verification Status

- **Automated adapter & protocol tests:** `test_generic_protocols.py` (4/4), `test_local_test_provider_verification_without_external_dns` (PASS).
- **Live external third-party SaaS:** Not executed against live HubSpot/Odoo/ERPNext cloud accounts in this session.
