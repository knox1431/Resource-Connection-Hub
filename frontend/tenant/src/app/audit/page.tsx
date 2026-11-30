"use client";

import React, { useEffect, useState } from "react";
import {
  AuditEventItem,
  AuditEventListResponse,
  MembershipItem,
  RchApiError,
  apiRequest,
} from "@/lib/api";
import {
  AlertBanner,
  Button,
  EmptyState,
  LoadingState,
  PageHeader,
  SectionCard,
  StatusBadge,
  TableWrap,
  statusTone,
} from "@/components/ui";
import { getActiveRole, isAdminRole } from "@/lib/rbac";

interface GovernancePolicy {
  id: string;
  entity_type: string;
  sensitive_field_exclusions: string[];
  retention_days: number;
  audit_retention_days: number;
  ai_processing_authorized: boolean;
}

export default function AuditAndSettingsPage() {
  const [events, setEvents] = useState<AuditEventItem[]>([]);
  const [totalEvents, setTotalEvents] = useState(0);
  const [memberships, setMemberships] = useState<MembershipItem[]>([]);
  const [operationFilter, setOperationFilter] = useState("");
  const [resultFilter, setResultFilter] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  // Add member form
  const [memberEmail, setMemberEmail] = useState("");
  const [memberName, setMemberName] = useState("");
  const [memberPassword, setMemberPassword] = useState("");
  const [memberRole, setMemberRole] = useState("operator");
  const [memberStatus, setMemberStatus] = useState<string | null>(null);
  const [addingMember, setAddingMember] = useState(false);

  // Governance policy state
  const [policies, setPolicies] = useState<GovernancePolicy[]>([]);
  const [govEntity, setGovEntity] = useState("customer");
  const [govExclusions, setGovExclusions] = useState("email");
  const [govRetention, setGovRetention] = useState(365);
  const [govAiAuthorized, setGovAiAuthorized] = useState(false);
  const [exportOutput, setExportOutput] = useState<string | null>(null);
  const [savingGov, setSavingGov] = useState(false);
  const [exportingGov, setExportingGov] = useState(false);

  // Deletion request ticket state
  const [deletionTickets, setDeletionTickets] = useState<Array<{
    id: string;
    ticket_reference: string;
    scope_type: string;
    entity_type: string | null;
    entity_id: string | null;
    connection_id: string | null;
    reason: string;
    status: string;
    review_notes: string | null;
    execution_summary: Record<string, unknown> | null;
    created_at: string;
  }>>([]);
  const [delScope, setDelScope] = useState<"entity" | "connection" | "tenant_canonical_data">("entity");
  const [delEntityType, setDelEntityType] = useState("customer");
  const [delTargetId, setDelTargetId] = useState("");
  const [delReason, setDelReason] = useState("");
  const [submittingDeletion, setSubmittingDeletion] = useState(false);

  // Phase 6: Collected Data & Historical Coverage state
  const [coverage, setCoverage] = useState<{
    canonical_records_count: number;
    historical_events_count: number;
    inventory_snapshots_count: number;
    connected_sources_count: number;
    data_quality_issues_count: number;
    missing_governance_policies_count: number;
    latest_collection_at: string | null;
    domains: Record<string, { records_count: number; earliest_observation_at: string | null; latest_observation_at: string | null }>;
    ai_authorized_entities: string[];
  } | null>(null);
  const [collectedData, setCollectedData] = useState<Array<{
    link_id: string;
    provider: string | null;
    connection_id: string;
    connection_name: string | null;
    resource: string;
    external_record_id: string;
    canonical_entity: string;
    canonical_entity_id: string;
    mapped_fields: string[];
    historical_records_count: number;
    last_synchronized_at: string;
    source_of_truth: string;
    collection_purpose: string;
    ai_processing_authorized: boolean;
    data_quality_status: string;
    retention_days: number;
  }>>([]);
  const [collectedEntityFilter, setCollectedEntityFilter] = useState("");
  const [collectedCategoryFilter, setCollectedCategoryFilter] = useState("");
  const [selectedCollectedItem, setSelectedCollectedItem] = useState<(typeof collectedData)[0] | null>(null);

  async function loadAll() {
    setLoading(true);
    setError(null);
    try {
      const qs = new URLSearchParams();
      if (operationFilter.trim()) qs.set("operation", operationFilter.trim());
      if (resultFilter.trim()) qs.set("result", resultFilter.trim());
      const [auditRes, memberRes, polRes, delRes, covRes, colRes] = await Promise.all([
        apiRequest<AuditEventListResponse>(
          `/api/v1/audit-events${qs.toString() ? `?${qs.toString()}` : ""}`
        ),
        apiRequest<MembershipItem[]>("/api/v1/memberships"),
        apiRequest<GovernancePolicy[]>("/api/v1/governance/policies"),
        apiRequest<typeof deletionTickets>("/api/v1/governance/deletion-requests").catch(() => []),
        apiRequest<typeof coverage>("/api/v1/governance/coverage").catch(() => null),
        apiRequest<{ items: typeof collectedData }>("/api/v1/governance/collected-data?limit=50").catch(() => ({ items: [] })),
      ]);
      setEvents(auditRes.items);
      setTotalEvents(auditRes.total);
      setMemberships(memberRes);
      setPolicies(polRes);
      setDeletionTickets(delRes);
      setCoverage(covRes);
      setCollectedData(colRes.items || []);
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message} (corr: ${err.correlationId || "n/a"})`
          : "Failed to load audit and organization settings."
      );
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadAll();
  }, []);

  async function handleAddMember(e: React.FormEvent) {
    e.preventDefault();
    setMemberStatus(null);
    setError(null);
    setAddingMember(true);
    try {
      await apiRequest<MembershipItem>("/api/v1/memberships", {
        method: "POST",
        body: {
          email: memberEmail,
          full_name: memberName,
          password: memberPassword || null,
          role: memberRole,
        },
      });
      setMemberEmail("");
      setMemberName("");
      setMemberPassword("");
      setMemberStatus("Member added and recorded in the audit trail.");
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
          : "Failed to add member."
      );
    } finally {
      setAddingMember(false);
    }
  }

  async function handleSubmitDeletionRequest(e: React.FormEvent) {
    e.preventDefault();
    setSubmittingDeletion(true);
    setError(null);
    setMemberStatus(null);
    try {
      const payload: Record<string, unknown> = {
        scope_type: delScope,
        reason: delReason.trim(),
      };
      if (delScope === "entity") {
        payload.entity_type = delEntityType.trim();
        payload.entity_id = delTargetId.trim();
      } else if (delScope === "connection") {
        payload.connection_id = delTargetId.trim();
      }
      const created = await apiRequest<{ ticket_reference: string }>(
        "/api/v1/governance/deletion-requests",
        {
          method: "POST",
          body: JSON.stringify(payload),
        }
      );
      setDelTargetId("");
      setDelReason("");
      setMemberStatus(`Submitted deletion ticket ${created.ticket_reference} for Super Admin review.`);
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Failed to submit deletion request.");
    } finally {
      setSubmittingDeletion(false);
    }
  }

  async function handleSaveGovernance(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setMemberStatus(null);
    setSavingGov(true);
    try {
      await apiRequest("/api/v1/governance/policies", {
        method: "PUT",
        body: {
          entity_type: govEntity,
          sensitive_field_exclusions: govExclusions
            .split(",")
            .map((s) => s.trim())
            .filter(Boolean),
          retention_days: Number(govRetention),
          ai_processing_authorized: govAiAuthorized,
        },
      });
      setMemberStatus(`Saved data governance policy for "${govEntity}".`);
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? err.message
          : "Failed to save governance policy."
      );
    } finally {
      setSavingGov(false);
    }
  }

  async function handleGovernedExport() {
    setError(null);
    setExportOutput(null);
    setExportingGov(true);
    try {
      const res = await apiRequest("/api/v1/governance/export", {
        method: "POST",
        body: {
          entity_type: govEntity,
          purpose: "operator audit settings export",
        },
      });
      setExportOutput(JSON.stringify(res, null, 2));
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Export failed.");
    } finally {
      setExportingGov(false);
    }
  }

  const canAdmin = isAdminRole(getActiveRole());

  return (
    <div>
      <PageHeader
        eyebrow="Administration"
        title="Team & Permissions"
        subtitle="Manage team access, privacy settings, and your workspace activity log."
        actions={
          <Button variant="secondary" loading={loading} onClick={loadAll}>
            Refresh
          </Button>
        }
      />

      {error && (
        <AlertBanner
          tone="error"
          title="Request failed"
          message={error}
          onDismiss={() => setError(null)}
        />
      )}
      {memberStatus && (
        <AlertBanner
          tone="success"
          message={memberStatus}
          onDismiss={() => setMemberStatus(null)}
        />
      )}

      <div className="grid grid-2" style={{ marginBottom: 20 }}>
        <section className="card" style={{ marginBottom: 0 }}>
          <div className="card-header">
            <div>
              <h2 className="section-title">
                Organization Members
                <span className="count-pill">{memberships.length}</span>
              </h2>
              <p className="section-subtitle">
                Active users and RBAC roles assigned in this organization.
              </p>
            </div>
          </div>
          {loading && memberships.length === 0 ? (
            <LoadingState label="Loading memberships..." />
          ) : memberships.length === 0 ? (
            <EmptyState
              title="No members found"
              description="Add organization members on the right to grant role-scoped access."
            />
          ) : (
            <TableWrap>
              <table className="table">
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>Email</th>
                    <th>Role</th>
                  </tr>
                </thead>
                <tbody>
                  {memberships.map((m) => (
                    <tr key={m.id}>
                      <td className="cell-primary">{m.full_name}</td>
                      <td className="mono cell-wrap">{m.email}</td>
                      <td>
                        <StatusBadge tone="info">{m.role}</StatusBadge>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableWrap>
          )}
        </section>

        <section className="card" style={{ marginBottom: 0 }}>
          <div className="card-header">
            <div>
              <h2 className="section-title">Add Member</h2>
              <p className="section-subtitle">
                Requires Admin or Owner role. Assigns an existing or new user to
                the active organization.
              </p>
            </div>
          </div>

          <form onSubmit={handleAddMember} className="stack">
            <div className="field">
              <label className="label" htmlFor="mem-email">
                Email
              </label>
              <input
                id="mem-email"
                className="input"
                type="email"
                required
                placeholder="operator@company.com"
                value={memberEmail}
                onChange={(e) => setMemberEmail(e.target.value)}
              />
            </div>

            <div className="field">
              <label className="label" htmlFor="mem-name">
                Full Name
              </label>
              <input
                id="mem-name"
                className="input"
                type="text"
                required
                placeholder="Alex Rivera"
                value={memberName}
                onChange={(e) => setMemberName(e.target.value)}
              />
            </div>

            <div className="grid grid-2">
              <div className="field">
                <label className="label" htmlFor="mem-password">
                  Initial Password
                </label>
                <input
                  id="mem-password"
                  className="input"
                  type="password"
                  minLength={8}
                  autoComplete="new-password"
                  placeholder="New users only"
                  value={memberPassword}
                  onChange={(e) => setMemberPassword(e.target.value)}
                />
              </div>
              <div className="field">
                <label className="label" htmlFor="mem-role">
                  Role
                </label>
                <select
                  id="mem-role"
                  className="select"
                  value={memberRole}
                  onChange={(e) => setMemberRole(e.target.value)}
                >
                  <option value="admin">admin</option>
                  <option value="operator">operator</option>
                  <option value="approver">approver</option>
                  <option value="viewer">viewer</option>
                </select>
              </div>
            </div>

            <div className="form-footer">
              {canAdmin ? (
                <Button type="submit" loading={addingMember}>
                  Add Member
                </Button>
              ) : (
                <span className="cell-muted">
                  Admin or Owner role required to add organization members.
                </span>
              )}
            </div>
          </form>
        </section>
      </div>

      <SectionCard
        title="Data Governance & Minimization Policies"
        count={policies.length}
        subtitle="Control field exclusions, retention periods, AI processing authorization, and audited governed exports."
      >
        <div className="grid grid-2">
          <form onSubmit={handleSaveGovernance} className="stack">
            <div className="field">
              <label className="label" htmlFor="gov-entity">
                Canonical Entity Type
              </label>
              <select
                id="gov-entity"
                className="select"
                value={govEntity}
                onChange={(e) => setGovEntity(e.target.value)}
              >
                <option value="customer">customer</option>
                <option value="product">product</option>
                <option value="sales_order">sales_order</option>
                <option value="inventory_balance">inventory_balance</option>
                <option value="vendor">vendor</option>
              </select>
            </div>

            <div className="field">
              <label className="label" htmlFor="gov-exclusions">
                Sensitive Field Exclusions (comma-separated)
              </label>
              <input
                id="gov-exclusions"
                className="input mono"
                value={govExclusions}
                onChange={(e) => setGovExclusions(e.target.value)}
              />
            </div>

            <div className="field">
              <label className="label" htmlFor="gov-retention">
                Retention Days
              </label>
              <input
                id="gov-retention"
                className="input"
                type="number"
                min={1}
                value={govRetention}
                onChange={(e) => setGovRetention(Number(e.target.value))}
              />
            </div>

            <label className="checkbox-row">
              <input
                type="checkbox"
                checked={govAiAuthorized}
                onChange={(e) => setGovAiAuthorized(e.target.checked)}
              />
              Explicitly authorize future AI processing for this entity
            </label>

            <div className="form-footer form-footer-start">
              {canAdmin && (
                <Button type="submit" loading={savingGov}>
                  Save Governance Policy
                </Button>
              )}
              <Button
                variant="secondary"
                type="button"
                loading={exportingGov}
                onClick={handleGovernedExport}
              >
                Governed Export ({govEntity})
              </Button>
            </div>
          </form>

          <div className="stack">
            {policies.length === 0 ? (
              <EmptyState
                title="No governance policies configured"
                description="Save a minimization policy on the left to exclude sensitive fields and enforce retention rules on governed exports."
              />
            ) : (
              <TableWrap>
                <table className="table">
                  <thead>
                    <tr>
                      <th>Entity</th>
                      <th>Excluded Fields</th>
                      <th>Retention</th>
                      <th>AI Auth</th>
                    </tr>
                  </thead>
                  <tbody>
                    {policies.map((p) => (
                      <tr key={p.id}>
                        <td className="mono cell-primary">{p.entity_type}</td>
                        <td className="mono cell-wrap">
                          {p.sensitive_field_exclusions.join(", ") || "none"}
                        </td>
                        <td className="mono">{p.retention_days}d</td>
                        <td>
                          <StatusBadge
                            tone={p.ai_processing_authorized ? "warn" : "neutral"}
                          >
                            {p.ai_processing_authorized
                              ? "authorized"
                              : "blocked"}
                          </StatusBadge>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </TableWrap>
            )}

            {exportOutput && (
              <div>
                <div className="label">Governed Export Output</div>
                <pre className="code-block mono">{exportOutput}</pre>
              </div>
            )}
          </div>
        </div>
      </SectionCard>

      <SectionCard
        title="Collected Data & Historical ML Readiness"
        count={collectedData.length}
        subtitle="Inspect collected records, provenance, source of truth, historical coverage, data quality, and operational vs. AI authorization."
      >
        <div className="stack">
          {coverage && (
            <div className="stack">
              <div className="row" style={{ gap: "1rem", flexWrap: "wrap" }}>
                <span><strong>Canonical Records:</strong> {coverage.canonical_records_count}</span>
                <span><strong>Historical Events:</strong> {coverage.historical_events_count}</span>
                <span><strong>Inventory Snapshots:</strong> {coverage.inventory_snapshots_count}</span>
                <span><strong>Connected Sources:</strong> {coverage.connected_sources_count}</span>
                <span><strong>Quality Issues:</strong> {coverage.data_quality_issues_count}</span>
                <span><strong>Missing Governance Policies:</strong> {coverage.missing_governance_policies_count}</span>
              </div>
              <div className="row" style={{ gap: "1rem", flexWrap: "wrap", fontSize: "0.85rem" }}>
                {Object.entries(coverage.domains).map(([dom, info]) => (
                  <span key={dom} className="muted">
                    <strong>{dom}:</strong> {info.records_count} record(s)
                    {info.latest_observation_at ? ` (latest ${new Date(info.latest_observation_at).toLocaleDateString()})` : ""}
                  </span>
                ))}
              </div>
            </div>
          )}

          <div className="row" style={{ gap: "0.75rem", flexWrap: "wrap" }}>
            <input
              className="input"
              placeholder="Filter canonical entity (e.g. customer)..."
              value={collectedEntityFilter}
              onChange={(e) => setCollectedEntityFilter(e.target.value)}
            />
            <select
              className="input"
              value={collectedCategoryFilter}
              onChange={(e) => setCollectedCategoryFilter(e.target.value)}
            >
              <option value="">All categories</option>
              <option value="sales">Sales</option>
              <option value="product">Product</option>
              <option value="inventory">Inventory</option>
              <option value="procurement">Procurement</option>
            </select>
          </div>

          <TableWrap>
            <table className="table">
              <thead>
                <tr>
                  <th>Provider / Connection</th>
                  <th>Resource / External ID</th>
                  <th>Canonical Entity</th>
                  <th>History</th>
                  <th>Purpose</th>
                  <th>Quality</th>
                  <th>Retention</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {collectedData
                  .filter((item) => {
                    if (collectedEntityFilter && !item.canonical_entity.includes(collectedEntityFilter.trim())) return false;
                    return true;
                  })
                  .map((item) => (
                    <tr key={item.link_id}>
                      <td>
                        <div>{item.connection_name || item.connection_id}</div>
                        <div className="muted mono" style={{ fontSize: "0.75rem" }}>{item.provider || "generic"}</div>
                      </td>
                      <td>
                        <div>{item.resource}</div>
                        <div className="muted mono" style={{ fontSize: "0.75rem" }}>{item.external_record_id}</div>
                      </td>
                      <td className="mono">{item.canonical_entity}</td>
                      <td>{item.historical_records_count}</td>
                      <td>
                        <StatusBadge tone={item.ai_processing_authorized ? "info" : "neutral"}>
                          {item.ai_processing_authorized ? "Operational + AI" : "Operational Only"}
                        </StatusBadge>
                      </td>
                      <td>
                        <StatusBadge tone={item.data_quality_status === "valid" ? "ok" : "warn"}>
                          {item.data_quality_status}
                        </StatusBadge>
                      </td>
                      <td>{item.retention_days}d</td>
                      <td>
                        <div className="row" style={{ gap: "0.4rem" }}>
                          <Button type="button" variant="secondary" onClick={() => setSelectedCollectedItem(item)}>
                            Details
                          </Button>
                          <Button
                            type="button"
                            variant="secondary"
                            onClick={() => {
                              setDelScope("entity");
                              setDelEntityType(item.canonical_entity);
                              setDelTargetId(item.canonical_entity_id);
                              setDelReason("Requested from Collected Data inventory");
                            }}
                          >
                            Request Deletion
                          </Button>
                        </div>
                      </td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </TableWrap>

          {selectedCollectedItem && (
            <div className="stack" style={{ padding: "0.75rem", border: "1px solid var(--border)" }}>
              <div className="row" style={{ justifyContent: "space-between", alignItems: "center" }}>
                <strong>Data Provenance &amp; Mapping: {selectedCollectedItem.canonical_entity} ({selectedCollectedItem.external_record_id})</strong>
                <Button type="button" variant="secondary" onClick={() => setSelectedCollectedItem(null)}>Close</Button>
              </div>
              <div className="mono" style={{ fontSize: "0.8rem" }}>
                Mapped Fields: {selectedCollectedItem.mapped_fields.join(", ") || "default"} | Source of Truth: {selectedCollectedItem.source_of_truth} | Last Sync: {new Date(selectedCollectedItem.last_synchronized_at).toLocaleString()}
              </div>
            </div>
          )}
        </div>
      </SectionCard>

      <SectionCard
        title="Data Deletion Request Tickets"
        count={deletionTickets.length}
        subtitle="Submit governed deletion requests for Platform Super Admin review and execution. Audit evidence is always retained."
      >
        <div className="stack">
          {isAdminRole(getActiveRole()) && (
            <form onSubmit={handleSubmitDeletionRequest} className="stack">
              <div className="row" style={{ gap: "0.75rem", flexWrap: "wrap", alignItems: "flex-end" }}>
                <div className="field">
                  <label className="label" htmlFor="del-scope">Scope</label>
                  <select
                    id="del-scope"
                    className="input"
                    value={delScope}
                    onChange={(e) => setDelScope(e.target.value as "entity" | "connection" | "tenant_canonical_data")}
                  >
                    <option value="entity">Individual Canonical Entity</option>
                    <option value="connection">Connection &amp; Synced Links</option>
                    <option value="tenant_canonical_data">All Tenant Canonical Data</option>
                  </select>
                </div>
                {delScope === "entity" && (
                  <div className="field">
                    <label className="label" htmlFor="del-etype">Entity Type</label>
                    <input
                      id="del-etype"
                      className="input mono"
                      value={delEntityType}
                      onChange={(e) => setDelEntityType(e.target.value)}
                    />
                  </div>
                )}
                {delScope !== "tenant_canonical_data" && (
                  <div className="field" style={{ flex: 1 }}>
                    <label className="label" htmlFor="del-target-id">
                      {delScope === "entity" ? "Entity UUID" : "Connection UUID"}
                    </label>
                    <input
                      id="del-target-id"
                      className="input mono"
                      required
                      placeholder="UUID..."
                      value={delTargetId}
                      onChange={(e) => setDelTargetId(e.target.value)}
                    />
                  </div>
                )}
                <div className="field" style={{ flex: 2 }}>
                  <label className="label" htmlFor="del-reason">Reason</label>
                  <input
                    id="del-reason"
                    className="input"
                    required
                    minLength={5}
                    placeholder="GDPR erasure request / test cleanup..."
                    value={delReason}
                    onChange={(e) => setDelReason(e.target.value)}
                  />
                </div>
                <Button type="submit" disabled={submittingDeletion}>
                  {submittingDeletion ? "Submitting..." : "Submit Deletion Ticket"}
                </Button>
              </div>
            </form>
          )}
          {deletionTickets.length > 0 && (
            <TableWrap>
              <table className="table">
                <thead>
                  <tr>
                    <th>Ticket</th>
                    <th>Scope</th>
                    <th>Status</th>
                    <th>Reason</th>
                    <th>Resolution / Summary</th>
                  </tr>
                </thead>
                <tbody>
                  {deletionTickets.map((t) => (
                    <tr key={t.id}>
                      <td className="mono">{t.ticket_reference}</td>
                      <td>{t.scope_type}{t.entity_type ? ` (${t.entity_type})` : ""}</td>
                      <td>
                        <StatusBadge tone={t.status === "resolved" ? "ok" : t.status === "rejected" || t.status === "failed" ? "danger" : "warn"}>
                          {t.status}
                        </StatusBadge>
                      </td>
                      <td>{t.reason}</td>
                      <td className="mono" style={{ fontSize: "0.75rem" }}>
                        {t.execution_summary ? JSON.stringify(t.execution_summary) : t.review_notes || "Awaiting Super Admin review"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableWrap>
          )}
        </div>
      </SectionCard>

      <SectionCard
        title="Audit Events"
        count={totalEvents}
        subtitle="Immutable, secret-redacted operational audit trail filterable by operation and outcome."
        actions={
          <form
            className="row"
            style={{ alignItems: "flex-end" }}
            onSubmit={(e) => {
              e.preventDefault();
              loadAll();
            }}
          >
            <div className="field" style={{ width: 190 }}>
              <label className="label" htmlFor="audit-op-filter">
                Operation
              </label>
              <input
                id="audit-op-filter"
                className="input mono"
                placeholder="e.g. identity.login"
                value={operationFilter}
                onChange={(e) => setOperationFilter(e.target.value)}
              />
            </div>
            <div className="field" style={{ width: 130 }}>
              <label className="label" htmlFor="audit-res-filter">
                Result
              </label>
              <select
                id="audit-res-filter"
                className="select"
                value={resultFilter}
                onChange={(e) => setResultFilter(e.target.value)}
              >
                <option value="">All</option>
                <option value="success">success</option>
                <option value="failure">failure</option>
                <option value="denied">denied</option>
              </select>
            </div>
            <Button variant="secondary" type="submit" loading={loading}>
              Filter
            </Button>
          </form>
        }
      >
        {loading && events.length === 0 ? (
          <LoadingState label="Loading audit events..." />
        ) : events.length === 0 ? (
          <EmptyState
            title="No audit events match the current filter"
            description="Adjust or clear the operation and result filters above to view recorded organization audit events."
          />
        ) : (
          <TableWrap>
            <table className="table">
              <thead>
                <tr>
                  <th>Timestamp</th>
                  <th>Operation</th>
                  <th>Result</th>
                  <th>Correlation ID</th>
                  <th>Message &amp; Redacted Details</th>
                </tr>
              </thead>
              <tbody>
                {events.map((ev) => (
                  <tr key={ev.id}>
                    <td
                      className="mono cell-muted"
                      style={{ whiteSpace: "nowrap" }}
                    >
                      {new Date(ev.created_at).toLocaleString()}
                    </td>
                    <td className="mono cell-primary cell-wrap">
                      {ev.operation}
                    </td>
                    <td>
                      <StatusBadge tone={statusTone(ev.result)} dot>
                        {ev.result}
                      </StatusBadge>
                    </td>
                    <td className="mono cell-muted cell-wrap">
                      {ev.correlation_id}
                    </td>
                    <td className="cell-wrap">
                      <div className="cell-primary">{ev.message || "—"}</div>
                      {ev.error_category && (
                        <div
                          className="mono"
                          style={{ color: "var(--danger)", marginTop: 2 }}
                        >
                          category: {ev.error_category}
                        </div>
                      )}
                      {ev.details && Object.keys(ev.details).length > 0 && (
                        <pre
                          className="code-block mono"
                          style={{
                            maxHeight: 110,
                            padding: "6px 8px",
                            fontSize: 11.5,
                          }}
                        >
                          {JSON.stringify(ev.details)}
                        </pre>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        )}
      </SectionCard>
    </div>
  );
}
