# RCH product owner guide

RCH coordinates data and work across compatible business systems. A connection is an organization's credentialed link to one provider. Discovery asks that provider what resources and operations it supports. Mapping translates those fields into RCH's shared records. Synchronization processes supported records and records outcomes. Conflicts need a human decision when ownership rules cannot choose safely.

## Typical use

1. Create or select a connection using organization-owned credentials.
2. Verify the endpoint and authentication, then discover supported resources.
3. Map provider fields to the relevant RCH entity and run the dry-run.
4. Review validation and activate only the current mapping version.
5. Run synchronization and review record counts, errors, and conflicts.
6. Configure ownership policies and assign authorized workflow approvers.
7. Review activity and governance evidence in Audit.

## Procurement example

RCH compares a sales requirement with available inventory, proposes the shortage, and recommends an active supplier when linked supplier records are available. An assigned authorized human must confirm approval before the supported provider creates a purchase order. A Local Test Provider purchase order is a sandbox record, not a supplier commitment or physical shipment.

## Integration limits

RCH is provider-agnostic in its architecture, not in provider behavior. Each real CRM, inventory system, ERP, or VMS must expose a compatible API, authentication method, and operation. The current verified demo proves the Local Test Provider path. Confirm read/write capabilities and field ownership with the provider before enabling production writes. Telegram uses each tenant's own bot; live delivery requires tenant configuration and was not verified here.
