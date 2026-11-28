# User, Integration, Synchronization and Workflow Flows
## Resource Coordination Hub — v0.1

## 1. Organization onboarding flow

1. User creates or joins an organization.
2. Owner verifies organization details.
3. Owner invites administrators and assigns roles.
4. Owner accepts applicable platform terms and configures data governance.
5. Admin opens Integration Catalog.
6. Admin selects provider and environment.
7. UI shows provider requirements, supported capabilities, plan restrictions, and required scopes.
8. Admin authorizes using OAuth or supplies an API key/credential through a secure form.
9. Backend stores a secret reference, not a plaintext credential.
10. Connector validates access and discovers available objects/fields.
11. Admin chooses sync scope and data policy.
12. Admin chooses automated or manual mapping.
13. Mapping is reviewed, tested, and activated.
14. Initial backfill is scheduled with rate-limit controls.
15. Connection health and first sync result are displayed.

## 2. Connection flow

`Select provider -> Read requirements -> Authorize -> Validate -> Discover capabilities -> Select objects/scopes -> Configure sync mode -> Configure mapping -> Test -> Activate`

Failure branches:
- Auth denied: retain no usable credential; show reconnect.
- Missing API entitlement: show provider plan requirement.
- Insufficient scopes: explain exact missing scope.
- Unsupported API version: block activation and show compatible version.
- Rate limit: schedule retry according to provider policy.

## 3. Mapping flow

### Automated mode
1. Fetch provider object and field metadata.
2. Normalize names and labels.
3. Compare field types, requiredness, relationships, enum values, and known semantic aliases.
4. Generate candidate mapping suggestions and confidence explanations.
5. Show source field, target field, transformation, and risk.
6. User accepts, edits, disables, or rejects each suggestion.
7. Validate mapping against sample records or a dry-run.
8. Save a versioned mapping.
9. Activate only after required fields and high-impact fields pass validation.

### Manual mode
1. User selects source object and target canonical entity.
2. User maps fields.
3. User configures transformations and null/default handling.
4. User selects conflict policy and direction.
5. System validates types and required fields.
6. User runs dry-run.
7. User activates a versioned mapping.

Users can edit either mapping mode later. Mapping changes should create a new version and not silently reinterpret already processed history.

## 4. Synchronization flow

### Webhook/event
1. Provider sends event to tenant/connection-specific endpoint.
2. Verify signature/token and timestamp if provider supports verification.
3. Persist raw envelope, event ID, and receipt time.
4. Deduplicate event.
5. Return successful acknowledgement after durable acceptance.
6. Publish internal event to queue.
7. Worker fetches full record if necessary.
8. Normalize and map.
9. Apply data governance.
10. Resolve source-of-truth/conflict rule.
11. Upsert canonical synchronized record and append history.
12. Emit domain event.
13. Trigger workflow if configured.
14. Update run status.

### Polling
1. Scheduler finds due active connections.
2. Acquire connection lease.
3. Read provider cursor/checkpoint.
4. Fetch changed records within rate budget.
5. Process records using same normalization and persistence pipeline.
6. Commit checkpoint only after durable processing.
7. Schedule next poll.

### Manual
Same worker pipeline as webhook/polling, with user identity and reason recorded in audit log.

## 5. Order-to-procurement flow

1. CRM creates or confirms sales order.
2. RCH receives webhook or discovers it during polling.
3. RCH creates an idempotent workflow execution keyed by tenant + source order identity + workflow version.
4. Validate customer, order lines, product identity, quantity, currency, and required fields.
5. Resolve the authoritative IMS connection for each relevant stock field.
6. Query inventory and reservation capability.
7. If stock is available:
   - Request reservation in authoritative IMS.
   - Confirm reservation.
   - Record external reservation ID.
   - Update RCH workflow state.
   - Send permitted order status update to CRM.
8. If stock is insufficient:
   - Calculate shortage.
   - Check configured threshold and procurement policy.
   - Identify eligible vendors using company-defined rules.
   - Create procurement request.
   - Require approval if configured.
   - Submit to VMS only after required approval.
9. Track vendor acknowledgement and expected delivery.
10. Receive goods through IMS/VMS workflow.
11. Require receipt and quality verification where configured.
12. Update authoritative inventory system.
13. Reconcile stock and order reservation.
14. Update CRM order/fulfilment status.
15. Close workflow and preserve full event history.

Exception paths:
- No eligible vendor -> `APPROVAL_REQUIRED` or `FAILED` with reason.
- Vendor API unavailable -> retry.
- Purchase request already created -> idempotent lookup; do not duplicate.
- Goods received partially -> record partial receipt and remaining quantity.
- Inventory update rejected -> `COMPENSATION_REQUIRED` or human review.
- CRM update fails after successful stock reservation -> retry CRM update; do not repeat reservation.
- Source systems disagree -> conflict review according to tenant policy.

## 6. Stock threshold flow

1. Receive stock movement or periodic stock snapshot.
2. Calculate available quantity using the configured inventory semantics.
3. Compare with tenant's reorder point/threshold.
4. Check whether a replenishment workflow already exists for same product/location/policy window.
5. Calculate suggested quantity using tenant policy.
6. Select eligible vendor candidates.
7. Create procurement recommendation/request.
8. Route for approval if required.
9. Submit to VMS after approval.
10. Track expected delivery and receipt.
11. Close threshold alert when replenishment is confirmed.

A threshold is not a purchase order by itself. The company controls approval and purchasing authority.

## 7. Source-of-truth and conflict flow

1. Incoming change identifies source connection and external record.
2. Resolve tenant's ownership policy for entity/field.
3. If incoming source is authoritative, accept after validation.
4. If source is not authoritative, ignore, quarantine, or request review according to configured policy.
5. If policy is ambiguous or concurrent updates conflict, create conflict record.
6. User resolves conflict or policy engine applies an explicitly configured deterministic rule.
7. Record decision, actor, before/after values, and policy version.

## 8. User navigation flow

Recommended initial navigation:
- Overview
- Integrations
- Workflows
- Synchronization
- Exceptions
- Data Governance
- Settings

Keep advanced configuration contextual to each integration/workflow. Avoid showing all configuration controls on the main dashboard.

## 9. Core screen flow

Dashboard -> Integrations -> Add integration -> Provider setup -> Authentication -> Capability discovery -> Data scope -> Mapping mode -> Mapping review -> Test sync -> Activate -> Connection detail -> Sync history.

Workflow setup:
Workflows -> Create from template (initially Order-to-Procurement) -> Select connected systems -> Configure source-of-truth -> Configure stock rules -> Configure approval policy -> Dry-run -> Activate.

## 10. User experience principles

- Show what the system will read and write before activation.
- Show provider capabilities and limitations before connection.
- Use progressive disclosure for advanced settings.
- Provide a dry-run and validation result before enabling mappings/workflows.
- Distinguish warning, error, and approval-required states.
- Make sync status and last successful sync visible.
- Make retry/replay actions explicit and permission-controlled.
- Do not use color alone to communicate status.
- Confirm destructive or financially consequential actions.
