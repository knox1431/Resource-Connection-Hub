"use client";

import React, { useEffect, useState } from "react";
import {
  AuditEventItem,
  AuditEventListResponse,
  MembershipItem,
  RchApiError,
  apiRequest,
} from "@/lib/api";

export default function AuditAndSettingsPage() {
  const [events, setEvents] = useState<AuditEventItem[]>([]);
  const [totalEvents, setTotalEvents] = useState(0);
  const [memberships, setMemberships] = useState<MembershipItem[]>([]);
  const [operationFilter, setOperationFilter] = useState("");
  const [resultFilter, setResultFilter] = useState("");
  const [error, setError] = useState<string | null>(null);

  // Add member form
  const [memberEmail, setMemberEmail] = useState("");
  const [memberName, setMemberName] = useState("");
  const [memberPassword, setMemberPassword] = useState("");
  const [memberRole, setMemberRole] = useState("operator");
  const [memberStatus, setMemberStatus] = useState<string | null>(null);

  // Governance policy state
  const [policies, setPolicies] = useState<
    Array<{
      id: string;
      entity_type: string;
      sensitive_field_exclusions: string[];
      retention_days: number;
      audit_retention_days: number;
      ai_processing_authorized: boolean;
    }>
  >([]);
  const [govEntity, setGovEntity] = useState("customer");
  const [govExclusions, setGovExclusions] = useState("email");
  const [govRetention, setGovRetention] = useState(365);
  const [govAiAuthorized, setGovAiAuthorized] = useState(false);
  const [exportOutput, setExportOutput] = useState<string | null>(null);

  async function loadAll() {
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
        apiRequest<
          Array<{
            id: string;
            entity_type: string;
            sensitive_field_exclusions: string[];
            retention_days: number;
            audit_retention_days: number;
            ai_processing_authorized: boolean;
          }>
        >("/api/v1/governance/policies"),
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
    }
  }

  useEffect(() => {
    loadAll();
  }, []);

  async function handleAddMember(e: React.FormEvent) {
    e.preventDefault();
    setMemberStatus(null);
    setError(null);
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
      setMemberStatus("Member added and audited.");
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
          : "Failed to add member."
      );
    }
  }

  async function handleSaveGovernance(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setMemberStatus(null);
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
      setMemberStatus(`Saved data governance policy for '${govEntity}'.`);
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Failed to save governance policy.");
    }
  }

  async function handleGovernedExport() {
    setError(null);
    setExportOutput(null);
    try {
      const res = await apiRequest("/api/v1/governance/export", {
        method: "POST",
        body: { entity_type: govEntity, purpose: "operator audit settings export" },
      });
      setExportOutput(JSON.stringify(res, null, 2));
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Export failed.");
    }
  }

  return (
    <div>
      <h1 style={{ marginTop: 0 }}>Audit and settings</h1>
      <p style={{ color: "var(--muted)" }}>
        Organization memberships (RBAC) and redacted audit trail.
      </p>

      {error && <div className="error-box">{error}</div>}
      {memberStatus && (
        <div className="card" style={{ borderColor: "var(--ok)" }}>
          {memberStatus}
        </div>
      )}

      <div className="grid grid-2">
        <div className="card">
          <h2 style={{ marginTop: 0, fontSize: 16 }}>Organization Members</h2>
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
                  <td>{m.full_name}</td>
                  <td className="mono">{m.email}</td>
                  <td>
                    <span className="badge">{m.role}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <div className="card">
          <h2 style={{ marginTop: 0, fontSize: 16 }}>Add Member (Admin/Owner)</h2>
          <form onSubmit={handleAddMember} style={{ display: "grid", gap: 10 }}>
            <div>
              <label className="label">Email</label>
              <input
                className="input"
                type="email"
                required
                value={memberEmail}
                onChange={(e) => setMemberEmail(e.target.value)}
              />
            </div>
            <div>
              <label className="label">Full name</label>
              <input
                className="input"
                type="text"
                required
                value={memberName}
                onChange={(e) => setMemberName(e.target.value)}
              />
            </div>
            <div>
              <label className="label">Initial password (for new users)</label>
              <input
                className="input"
                type="password"
                minLength={8}
                value={memberPassword}
                onChange={(e) => setMemberPassword(e.target.value)}
              />
            </div>
            <div>
              <label className="label">Role</label>
              <select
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
            <button className="btn" type="submit">
              Add member
            </button>
          </form>
        </div>
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0, fontSize: 16 }}>
          Data Governance & Minimization Policies ({policies.length})
        </h2>
        <div className="grid grid-2">
          <form onSubmit={handleSaveGovernance} style={{ display: "grid", gap: 10 }}>
            <div>
              <label className="label">Canonical Entity Type</label>
              <select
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
            <div>
              <label className="label">Sensitive Field Exclusions (comma-separated)</label>
              <input
                className="input mono"
                value={govExclusions}
                onChange={(e) => setGovExclusions(e.target.value)}
              />
            </div>
            <div>
              <label className="label">Retention Days</label>
              <input
                className="input"
                type="number"
                min={1}
                value={govRetention}
                onChange={(e) => setGovRetention(Number(e.target.value))}
              />
            </div>
            <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 13 }}>
              <input
                type="checkbox"
                checked={govAiAuthorized}
                onChange={(e) => setGovAiAuthorized(e.target.checked)}
              />
              Explicitly authorize future AI processing for this entity
            </label>
            <div style={{ display: "flex", gap: 8 }}>
              <button className="btn" type="submit">
                Save Governance Policy
              </button>
              <button
                className="btn btn-secondary"
                type="button"
                onClick={handleGovernedExport}
              >
                Governed Export ({govEntity})
              </button>
            </div>
          </form>
          <div>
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
                    <td className="mono">{p.entity_type}</td>
                    <td className="mono">
                      {p.sensitive_field_exclusions.join(", ") || "none"}
                    </td>
                    <td className="mono">{p.retention_days}d</td>
                    <td>
                      <span
                        className={`badge ${
                          p.ai_processing_authorized ? "badge-warn" : ""
                        }`}
                      >
                        {p.ai_processing_authorized ? "authorized" : "blocked"}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {exportOutput && (
              <pre
                className="mono"
                style={{
                  marginTop: 10,
                  background: "var(--bg)",
                  padding: 10,
                  borderRadius: 6,
                  maxHeight: 180,
                  overflow: "auto",
                }}
              >
                {exportOutput}
              </pre>
            )}
          </div>
        </div>
      </div>

      <div className="card">
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "flex-end",
            gap: 12,
            marginBottom: 14,
            flexWrap: "wrap",
          }}
        >
          <div>
            <h2 style={{ margin: 0, fontSize: 16 }}>
              Audit Events ({totalEvents})
            </h2>
          </div>
          <div style={{ display: "flex", gap: 8, alignItems: "flex-end" }}>
            <div>
              <label className="label">Operation</label>
              <input
                className="input"
                placeholder="e.g. identity.login"
                value={operationFilter}
                onChange={(e) => setOperationFilter(e.target.value)}
              />
            </div>
            <div>
              <label className="label">Result</label>
              <select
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
            <button className="btn btn-secondary" onClick={loadAll}>
              Filter
            </button>
          </div>
        </div>

        <table className="table">
          <thead>
            <tr>
              <th>Timestamp</th>
              <th>Operation</th>
              <th>Result</th>
              <th>Correlation ID</th>
              <th>Message & Redacted Details</th>
            </tr>
          </thead>
          <tbody>
            {events.map((ev) => (
              <tr key={ev.id}>
                <td className="mono">
                  {new Date(ev.created_at).toLocaleString()}
                </td>
                <td className="mono">{ev.operation}</td>
                <td>
                  <span
                    className={`badge ${
                      ev.result === "success"
                        ? "badge-ok"
                        : ev.result === "failure"
                          ? "badge-danger"
                          : "badge-warn"
                    }`}
                  >
                    {ev.result}
                  </span>
                </td>
                <td className="mono">{ev.correlation_id}</td>
                <td>
                  <div>{ev.message || "-"}</div>
                  {ev.error_category && (
                    <div className="mono" style={{ color: "var(--danger)" }}>
                      category: {ev.error_category}
                    </div>
                  )}
                  <pre
                    className="mono"
                    style={{
                      margin: "4px 0 0",
                      color: "var(--muted)",
                      whiteSpace: "pre-wrap",
                    }}
                  >
                    {JSON.stringify(ev.details)}
                  </pre>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
