"use client";

import React, { useEffect, useState } from "react";
import {
  ConnectionItem,
  OwnershipConflictItem,
  OwnershipPolicyItem,
  RchApiError,
  apiRequest,
} from "@/lib/api";

export default function StockPoliciesPage() {
  const [connections, setConnections] = useState<ConnectionItem[]>([]);
  const [policies, setPolicies] = useState<OwnershipPolicyItem[]>([]);
  const [conflicts, setConflicts] = useState<OwnershipConflictItem[]>([]);

  const [entityType, setEntityType] = useState("inventory_balance");
  const [fieldName, setFieldName] = useState("on_hand_qty");
  const [strategy, setStrategy] = useState("authoritative_source");
  const [authConnId, setAuthConnId] = useState("");
  const [mergeRule, setMergeRule] = useState("keep_existing");

  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function loadAll() {
    setError(null);
    try {
      const [cData, pData, cfData] = await Promise.all([
        apiRequest<ConnectionItem[]>("/api/v1/connections"),
        apiRequest<OwnershipPolicyItem[]>("/api/v1/ownership/policies"),
        apiRequest<OwnershipConflictItem[]>("/api/v1/ownership/conflicts"),
      ]);
      setConnections(cData);
      setPolicies(pData);
      setConflicts(cfData);
      if (!authConnId && cData.length > 0) setAuthConnId(cData[0].id);
    } catch (err) {
      setError(
        err instanceof RchApiError ? err.message : "Failed to load stock policies."
      );
    }
  }

  useEffect(() => {
    loadAll();
  }, []);

  async function handleSavePolicy(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    const body: Record<string, unknown> = {
      entity_type: entityType,
      field_name: fieldName,
      strategy,
    };
    if (strategy === "authoritative_source") {
      body.authoritative_connection_id = authConnId || null;
    } else if (strategy === "source_priority") {
      body.priority_connection_ids = authConnId ? [authConnId] : [];
    } else if (strategy === "explicit_merge") {
      body.merge_rule = mergeRule;
    }
    try {
      const saved = await apiRequest<OwnershipPolicyItem>(
        "/api/v1/ownership/policies",
        { method: "PUT", body }
      );
      setNotice(
        `Saved ownership policy for ${saved.entity_type}.${saved.field_name} (${saved.strategy}).`
      );
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError ? err.message : "Failed to save ownership policy."
      );
    }
  }

  async function handleResolve(
    conflictId: string,
    resolution_action: "keep_existing" | "accept_incoming"
  ) {
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<OwnershipConflictItem>(
        `/api/v1/ownership/conflicts/${conflictId}/resolve`,
        { method: "POST", body: { resolution_action } }
      );
      setNotice(
        `Resolved conflict on ${res.entity_type}.${res.field_name} via ${res.resolution_action}.`
      );
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Resolution failed.");
    }
  }

  return (
    <div>
      <h1 style={{ marginTop: 0 }}>Stock policies</h1>
      <p style={{ color: "var(--muted)" }}>
        Entity and field source-of-truth ownership policies and manual conflict review.
        Protected inventory quantities, financial amounts, procurement approvals, and
        consequential order states are never silently overwritten.
      </p>

      {error && <div className="error-box">{error}</div>}
      {notice && (
        <div className="card" style={{ borderColor: "var(--ok)" }}>
          {notice}
        </div>
      )}

      <div className="grid grid-2">
        <div className="card">
          <h2 style={{ marginTop: 0, fontSize: 16 }}>
            Configure Ownership / Source-of-Truth Policy
          </h2>
          <form onSubmit={handleSavePolicy} style={{ display: "grid", gap: 10 }}>
            <div>
              <label className="label">Canonical Entity</label>
              <select
                className="select"
                value={entityType}
                onChange={(e) => setEntityType(e.target.value)}
              >
                <option value="inventory_balance">inventory_balance</option>
                <option value="sales_order">sales_order</option>
                <option value="purchase_request">purchase_request</option>
                <option value="reservation">reservation</option>
                <option value="product">product</option>
                <option value="customer">customer</option>
              </select>
            </div>
            <div>
              <label className="label">Field Name (or * for entity default)</label>
              <input
                className="input mono"
                value={fieldName}
                onChange={(e) => setFieldName(e.target.value)}
              />
            </div>
            <div>
              <label className="label">Resolution Strategy</label>
              <select
                className="select"
                value={strategy}
                onChange={(e) => setStrategy(e.target.value)}
              >
                <option value="authoritative_source">authoritative_source</option>
                <option value="source_priority">source_priority</option>
                <option value="manual_review">manual_review</option>
                <option value="safe_lww">safe_lww</option>
                <option value="explicit_merge">explicit_merge</option>
              </select>
            </div>
            {(strategy === "authoritative_source" ||
              strategy === "source_priority") && (
              <div>
                <label className="label">Authoritative / Primary Connection</label>
                <select
                  className="select"
                  value={authConnId}
                  onChange={(e) => setAuthConnId(e.target.value)}
                >
                  {connections.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name}
                    </option>
                  ))}
                </select>
              </div>
            )}
            {strategy === "explicit_merge" && (
              <div>
                <label className="label">Merge Rule</label>
                <select
                  className="select"
                  value={mergeRule}
                  onChange={(e) => setMergeRule(e.target.value)}
                >
                  <option value="keep_existing">keep_existing</option>
                  <option value="prefer_non_null">prefer_non_null</option>
                  <option value="max_numeric">max_numeric</option>
                </select>
              </div>
            )}
            <button className="btn" type="submit">
              Save Ownership Policy
            </button>
          </form>
        </div>

        <div className="card">
          <h2 style={{ marginTop: 0, fontSize: 16 }}>
            Active Ownership Policies ({policies.length})
          </h2>
          {policies.length === 0 ? (
            <div style={{ color: "var(--muted)" }}>No ownership policies configured yet.</div>
          ) : (
            <table className="table">
              <thead>
                <tr>
                  <th>Entity.Field</th>
                  <th>Strategy</th>
                  <th>Silent Overwrite</th>
                </tr>
              </thead>
              <tbody>
                {policies.map((p) => (
                  <tr key={p.id}>
                    <td className="mono">
                      {p.entity_type}.{p.field_name}
                    </td>
                    <td className="mono">{p.strategy}</td>
                    <td>
                      <span
                        className={`badge ${
                          p.block_silent_overwrite ? "badge-ok" : "badge-warn"
                        }`}
                      >
                        {p.block_silent_overwrite ? "blocked" : "allowed"}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0, fontSize: 16 }}>
          Source-of-Truth Conflict Queue ({conflicts.length})
        </h2>
        {conflicts.length === 0 ? (
          <div style={{ color: "var(--muted)" }}>No ownership conflicts recorded.</div>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Entity & Field</th>
                <th>Existing vs Incoming</th>
                <th>Reason</th>
                <th>Status</th>
                <th>Resolution</th>
              </tr>
            </thead>
            <tbody>
              {conflicts.map((cf) => (
                <tr key={cf.id}>
                  <td className="mono">
                    {cf.entity_type}:{cf.entity_id}.{cf.field_name}
                  </td>
                  <td className="mono">
                    <div>Existing: {JSON.stringify(cf.existing_value)}</div>
                    <div>Incoming: {JSON.stringify(cf.incoming_value)}</div>
                  </td>
                  <td style={{ fontSize: 12, color: "var(--muted)" }}>{cf.reason}</td>
                  <td>
                    <span
                      className={`badge ${
                        cf.status === "open" ? "badge-danger" : "badge-ok"
                      }`}
                    >
                      {cf.status}
                    </span>
                  </td>
                  <td>
                    {cf.status === "open" ? (
                      <div style={{ display: "flex", gap: 6 }}>
                        <button
                          className="btn btn-secondary"
                          onClick={() => handleResolve(cf.id, "keep_existing")}
                        >
                          Keep Existing
                        </button>
                        <button
                          className="btn"
                          onClick={() => handleResolve(cf.id, "accept_incoming")}
                        >
                          Accept Incoming
                        </button>
                      </div>
                    ) : (
                      <span className="mono">
                        {cf.resolution_action} ({JSON.stringify(cf.resolved_value)})
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
