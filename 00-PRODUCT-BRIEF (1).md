# Resource Coordination Hub
## Product and Engineering Blueprint — v0.1 (Discovery baseline)
**Organization:** OSWAR Teck  
**Status:** Proposed; not yet approved by management  
**Prepared:** 27 November 2026

## 1. Executive summary

Resource Coordination Hub (RCH) is a vendor-neutral integration and business-process coordination layer. It connects an organization's existing CRM, Inventory Management System (IMS), Vendor Management System (VMS), and potentially ERP or custom applications. It synchronizes authorized data, coordinates cross-system workflows, and gives administrators visibility and control without requiring replacement of their existing applications.

The product is not intended to become the system of record for every business entity. Each customer organization chooses which connected application is authoritative for each entity or field. RCH stores a governed synchronized copy of configured business data and its history to support coordination, auditability, and future analytics.

The first target workflow is order-to-procurement:
1. A customer order is created in the CRM.
2. Inventory is checked in the IMS.
3. Available stock is reserved; insufficient stock can initiate procurement.
4. The VMS is used to identify a vendor and initiate a procurement request.
5. Received and verified goods update inventory.
6. CRM receives the latest order/fulfilment status.

Companies can configure stock thresholds so replenishment can be triggered independently of a customer order.

## 2. Confirmed requirements from product discovery

- Connect existing CRM, IMS, and VMS applications rather than forcing replacement.
- Coordinate customer, inventory, order, and vendor information across connected systems.
- Automate the order-to-procurement workflow described above.
- Support configurable stock thresholds and replenishment rules.
- Offer both automated and manual field mapping.
- Automated mapping must remain editable; users can change, disable, or add individual field mappings.
- The company chooses source of truth / ownership rules. RCH must not impose a universal owner.
- Support real-time synchronization where source capabilities permit, scheduled polling where necessary, and authorized manual synchronization.
- Retry transient failures and expose failed operations.
- Maintain a synchronized copy of configured business data and historical changes for operational coordination and future analytics.
- Customer data can be collected from connected CRM systems, subject to company configuration, permissions, purpose, and applicable legal requirements.
- Future AI scope includes stockout prediction, demand forecasting, fast/slow-selling product analysis, replenishment recommendations, and operational insights. AI model training is not an MVP requirement.
- Security, efficiency, and compatibility with different existing connectors are core product goals.

## 3. Product boundary

### RCH is
- An integration and coordination layer.
- A connector runtime and capability registry.
- A data synchronization and transformation service.
- A configurable workflow orchestrator.
- A governed operational data store and audit/history layer.

### RCH is not (unless separately approved later)
- A replacement CRM, IMS, VMS, or ERP.
- A universal database that automatically overrides source applications.
- A guarantee that every vendor supports every operation.
- An autonomous purchasing agent with unrestricted authority.
- An AI-training platform in the initial release.

## 4. Personas

| Persona | Primary needs |
|---|---|
| Organization Owner | Connect systems, govern data, control access and approve policies |
| Integration Administrator | Configure credentials, mappings, sync modes, schedules, and troubleshooting |
| Operations Manager | Monitor orders, stock, procurement, and exceptions |
| Procurement User | Review vendor options and approve purchase requests |
| Warehouse/Inventory User | Confirm receipt, quality checks, and stock movements |
| Auditor/Security Administrator | Review access, data flows, configuration changes, and audit history |

## 5. Core product modules

1. Organization and access management
2. Integration catalog and connection management
3. Connector capability registry
4. Automated/manual mapping and transformation
5. Synchronization scheduler and event ingestion
6. Canonical business data model
7. Workflow orchestration
8. Stock threshold and replenishment rules
9. Error handling, retries, and dead-letter review
10. Audit, monitoring, and data governance
11. Historical event and change capture

## 6. Important product rules

- Each organization is isolated from every other organization.
- Every connected system has explicit credentials, scopes, and a capability profile.
- A connector must declare supported operations, authentication modes, event mechanisms, pagination, rate-limit behavior, and known limitations.
- No field mapping is activated merely because a similarity score is high; high-impact mappings require review and validation.
- Source-of-truth rules are configurable by organization and can be entity- or field-specific.
- Synchronization must be idempotent and must prevent update loops.
- Business actions with financial or stock consequences must respect configured approval policies.
- RCH must distinguish source data, normalized data, and RCH-generated workflow state.
- Data collection and retention must be purpose-limited and configurable. A support ticket cannot be the only channel for legally required privacy requests.

## 7. MVP recommendation

Build one end-to-end, demonstrable vertical slice before expanding connector coverage:
- One CRM connector.
- One IMS/ERP connector.
- One VMS connector or a controlled vendor sandbox.
- Manual and assisted automated mapping.
- Webhook plus polling synchronization.
- Canonical customer, product, stock, order, vendor, purchase-request, and receipt models.
- Order-to-procurement workflow.
- Stock threshold rule.
- Execution history, retries, and administrator controls.

Recommended initial connector candidates for evaluation: Salesforce or Zoho CRM; Odoo or SAP environment for inventory; Coupa or a sandbox/custom REST VMS. Final selection depends on OSWAR's available test accounts, API access, licensing, and management priorities.

## 8. Non-goals for first release

- Supporting every commercial connector.
- Arbitrary visual workflow builder with unlimited branching.
- Cross-company pooled AI training.
- Autonomous vendor purchase without approval controls.
- Full master-data-management replacement.
- Multi-region active-active deployment before scale requirements are known.

## 9. Open decisions requiring management confirmation

These are not interview questions to block architecture work; they are recorded decision gates:
- First three connector products and access to sandboxes.
- Whether this is single-customer deployment, multi-tenant SaaS, or both.
- Hosting/cloud and data residency requirements.
- Expected organizations, integrations, records, events/day, and concurrent users.
- Required availability, RPO, and RTO.
- Approval authority for purchase orders and inventory adjustments.
- Exact legal role and contractual arrangement for customer personal data.
- Retention and deletion schedules.
- Whether RCH may write to source systems and under which scopes.
- Commercial packaging and connector licensing costs.

## 10. Acceptance definition for MVP

A demonstrable MVP should prove:
- A tenant can connect three supported systems using documented auth flows.
- Connector capabilities and limitations are visible.
- A user can select automatic or manual mapping and edit mappings before activation.
- A CRM order triggers inventory verification.
- Stock is reserved safely when available.
- Low stock or an unmet order can trigger a configurable procurement workflow.
- Vendor selection and purchase request follow configured policies.
- Goods receipt updates inventory and order status.
- Changes synchronize according to real-time/scheduled configuration.
- Duplicate events do not duplicate business actions.
- Transient failures retry; terminal failures become visible and recoverable.
- Tenant boundaries, audit records, and credential protection pass security tests.
