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

  async function loadAll() {
    setLoading(true);
    setError(null);
    try {
      const qs = new URLSearchParams();
      if (operationFilter.trim()) qs.set("operation", operationFilter.trim());
      if (resultFilter.trim()) qs.set("result", resultFilter.trim());
      const [auditRes, memberRes, polRes] = await Promise.all([
        apiRequest<AuditEventListResponse>(
          `/api/v1/audit-events${qs.toString() ? `?${qs.toString()}` : ""}`
        ),
        apiRequest<MembershipItem[]>("/api/v1/memberships"),
        apiRequest<GovernancePolicy[]>("/api/v1/governance/policies"),
      ]);
      setEvents(auditRes.items);
      setTotalEvents(auditRes.total);
      setMemberships(memberRes);
      setPolicies(polRes);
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
