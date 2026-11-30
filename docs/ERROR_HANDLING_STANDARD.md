# RCH — Error Handling Standard

## 1. Backend API Error Contract
All domain and validation errors raise `RCHError` (or subclasses `UnauthorizedError`, `ForbiddenError`, `NotFoundError`, `ConflictError`, `SSRFBlockedError`) and return structured JSON:
- `error.category`: e.g. `validation_error`, `ssrf_blocked`, `authentication_error`, `authorization_error`, `timeout_error`, `tls_error`, `network_error`, `rate_limited`
- `error.code`: machine-readable code
- `error.message`: clear human-readable explanation of what failed and why
- `error.remediation`: specific next step when actionable
- `error.correlation_id`: request correlation ID for log tracing

## 2. Connection Verification Granular Standard
`POST /api/v1/connections/{id}/health-check` returns `checks` with explicit states (`passed`, `failed`, `pending`, `not_applicable`, `not_tested`) across:
1. Configuration saved (frontend Step 2 -> `POST /api/v1/connections`)
2. Credentials securely stored (frontend Step 2 -> `POST /api/v1/connections/{id}/credentials`)
3. `dns_resolution`
4. `network_connection`
5. `tls_verification` (`not_applicable` for HTTP Local Test Provider)
6. `authentication`
7. `capabilities`

## 3. Secret Redaction
- Never log, return, or display passwords, API keys, bearer tokens, refresh tokens, JWTs, or Telegram bot tokens.
- Credential storage responses return redacted metadata only (`_to_summary` via `redact_data`).
