"use client";

import React, { useEffect, useState } from "react";
import {
  ConnectionItem,
  FieldMappingItem,
  RchApiError,
  apiRequest,
} from "@/lib/api";

export default function FieldMappingPage() {
  const [connections, setConnections] = useState<ConnectionItem[]>([]);
  const [mappings, setMappings] = useState<FieldMappingItem[]>([]);
  const [connectionId, setConnectionId] = useState("");
  const [externalResource, setExternalResource] = useState("customers");
  const [canonicalEntity, setCanonicalEntity] = useState("customer");
  const [origin, setOrigin] = useState<"manual" | "assisted_suggestion">("manual");
  const [rulesJson, setRulesJson] = useState(
    JSON.stringify(
      [
        { source_field: "ext_id", target_field: "customer_code", transform: "trim" },
        { source_field: "company_name", target_field: "name", transform: "trim" },
        { source_field: "contact_email", target_field: "email", transform: "lower" },
        { source_field: "currency_code", target_field: "currency", default_value: "USD", transform: "upper" },
      ],
      null,
      2
    )
  );
  const [samplePayloadJson, setSamplePayloadJson] = useState(
    JSON.stringify(
      {
        ext_id: "CUST-001",
        company_name: "Acme Industrial Supply",
        contact_email: "OPS@ACME.EXAMPLE",
      },
      null,
      2
    )
  );
  const [testOutput, setTestOutput] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function loadAll() {
    setError(null);
    try {
      const [cData, mData] = await Promise.all([
        apiRequest<ConnectionItem[]>("/api/v1/connections"),
        apiRequest<FieldMappingItem[]>("/api/v1/mappings"),
      ]);
      setConnections(cData);
      setMappings(mData);
      if (!connectionId && cData.length > 0) {
        setConnectionId(cData[0].id);
      }
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Failed to load mappings.");
    }
  }

  useEffect(() => {
    loadAll();
  }, []);

  async function handleSuggest() {
    if (!connectionId) return;
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<{
        suggested_rules: Array<Record<string, unknown>>;
        is_high_impact: boolean;
        unmatched_canonical_required_fields: string[];
      }>("/api/v1/mappings/suggest", {
        method: "POST",
        body: {
          connection_id: connectionId,
          external_resource: externalResource,
          canonical_entity_type: canonicalEntity,
        },
      });
      setRulesJson(JSON.stringify(res.suggested_rules, null, 2));
      setOrigin("assisted_suggestion");
      setNotice(
        `Generated ${res.suggested_rules.length} assisted suggestions (requires human review before activation).${
          res.unmatched_canonical_required_fields.length > 0
            ? ` Unmatched required fields: ${res.unmatched_canonical_required_fields.join(", ")}`
            : ""
        }`
      );
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Suggestion failed.");
    }
  }

  async function handleCreateMapping(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    let parsedRules: unknown;
    try {
      parsedRules = JSON.parse(rulesJson);
    } catch {
      setError("Mapping rules JSON is invalid.");
      return;
    }
    try {
      const created = await apiRequest<FieldMappingItem>("/api/v1/mappings", {
        method: "POST",
        body: {
          connection_id: connectionId,
          external_resource: externalResource,
          canonical_entity_type: canonicalEntity,
          origin,
          rules: parsedRules,
        },
      });
      setNotice(
        `Created mapping v${created.version} (valid=${String(created.is_valid)}, requires_review=${String(created.requires_review)}).`
      );
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Failed to save mapping.");
    }
  }

  async function handleAction(
    mappingId: string,
    action: "review" | "activate" | "deactivate"
  ) {
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<FieldMappingItem>(
        `/api/v1/mappings/${mappingId}/${action}`,
        { method: "POST", body: action === "review" ? { notes: "Reviewed in UI" } : undefined }
      );
      setNotice(`Mapping v${res.version}: ${action} succeeded (status=${res.status}).`);
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
          : `Failed to ${action} mapping.`
      );
    }
  }

  async function handleDryRun(mappingId: string) {
    setError(null);
    setTestOutput(null);
    let parsedSample: unknown;
    try {
      parsedSample = JSON.parse(samplePayloadJson);
    } catch {
      setError("Sample payload JSON is invalid.");
      return;
    }
    try {
      const res = await apiRequest(`/api/v1/mappings/${mappingId}/test`, {
        method: "POST",
        body: { sample_payload: parsedSample },
      });
      setTestOutput(JSON.stringify(res, null, 2));
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Dry-run test failed.");
    }
  }

  return (
    <div>
      <h1 style={{ marginTop: 0 }}>Field mapping</h1>
      <p style={{ color: "var(--muted)" }}>
        Versioned manual and assisted field mappings with type validation, explicit
        transforms, dry-run execution, and mandatory review for high-impact entities.
      </p>

      {error && <div className="error-box">{error}</div>}
      {notice && (
        <div className="card" style={{ borderColor: "var(--ok)" }}>
          {notice}
        </div>
      )}

      <div className="card">
        <h2 style={{ marginTop: 0, fontSize: 16 }}>
          Field Mapping Versions ({mappings.length})
        </h2>
        {mappings.length === 0 ? (
          <div style={{ color: "var(--muted)" }}>No field mappings created yet.</div>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Mapping</th>
                <th>Origin & Impact</th>
                <th>Validation & Review</th>
                <th>Status</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {mappings.map((m) => (
                <tr key={m.id}>
                  <td className="mono">
                    {m.external_resource} -&gt; {m.canonical_entity_type} (v{m.version})
                  </td>
                  <td>
                    <span className="badge">{m.origin}</span>{" "}
                    {m.is_high_impact && (
                      <span className="badge badge-warn">HIGH IMPACT</span>
                    )}
                  </td>
                  <td>
                    {m.is_valid ? (
                      <span className="badge badge-ok">valid</span>
                    ) : (
                      <span className="badge badge-danger">
                        invalid: {m.validation_errors.join("; ")}
                      </span>
                    )}{" "}
                    {m.requires_review && (
                      <span
                        className={`badge ${
                          m.reviewed_by_user_id ? "badge-ok" : "badge-warn"
                        }`}
                      >
                        {m.reviewed_by_user_id ? "reviewed" : "review required"}
                      </span>
                    )}
                  </td>
                  <td>
                    <span
                      className={`badge ${m.status === "active" ? "badge-ok" : ""}`}
                    >
                      {m.status}
                    </span>
                  </td>
                  <td style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                    <button
                      className="btn btn-secondary"
                      onClick={() => handleDryRun(m.id)}
                    >
                      Test Dry-Run
                    </button>
                    {m.requires_review && !m.reviewed_by_user_id && m.is_valid && (
                      <button
                        className="btn btn-secondary"
                        onClick={() => handleAction(m.id, "review")}
                      >
                        Approve Review
                      </button>
                    )}
                    {m.status !== "active" && m.is_valid && (
                      <button
                        className="btn"
                        onClick={() => handleAction(m.id, "activate")}
                      >
                        Activate
                      </button>
                    )}
                    {m.status === "active" && (
                      <button
                        className="btn btn-secondary"
                        onClick={() => handleAction(m.id, "deactivate")}
                      >
                        Deactivate
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <div className="grid grid-2">
        <div className="card">
          <h2 style={{ marginTop: 0, fontSize: 16 }}>Create Mapping Version</h2>
          <form onSubmit={handleCreateMapping} style={{ display: "grid", gap: 10 }}>
            <div>
              <label className="label">Connection</label>
              <select
                className="select"
                value={connectionId}
                onChange={(e) => setConnectionId(e.target.value)}
              >
                {connections.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            </div>
            <div className="grid grid-2">
              <div>
                <label className="label">External Resource</label>
                <input
                  className="input mono"
                  value={externalResource}
                  onChange={(e) => setExternalResource(e.target.value)}
                />
              </div>
              <div>
                <label className="label">Canonical Entity</label>
                <select
                  className="select"
                  value={canonicalEntity}
                  onChange={(e) => setCanonicalEntity(e.target.value)}
                >
                  <option value="customer">customer</option>
                  <option value="product">product</option>
                  <option value="inventory_balance">inventory_balance (high impact)</option>
                  <option value="sales_order">sales_order (high impact)</option>
                  <option value="vendor">vendor</option>
                  <option value="purchase_request">purchase_request (high impact)</option>
                </select>
              </div>
            </div>
            <div>
              <button
                type="button"
                className="btn btn-secondary"
                onClick={handleSuggest}
                disabled={!connectionId}
              >
                Generate Assisted Suggestions from Discovered Schema
              </button>
            </div>
            <div>
              <label className="label">Rules JSON (origin: {origin})</label>
              <textarea
                className="textarea mono"
                rows={10}
                value={rulesJson}
                onChange={(e) => {
                  setRulesJson(e.target.value);
                  setOrigin("manual");
                }}
              />
            </div>
            <button className="btn" type="submit" disabled={!connectionId}>
              Save & Validate Mapping Version
            </button>
          </form>
        </div>

        <div className="card">
          <h2 style={{ marginTop: 0, fontSize: 16 }}>Dry-Run Test Payload</h2>
          <label className="label">Sample External Record JSON</label>
          <textarea
            className="textarea mono"
            rows={8}
            value={samplePayloadJson}
            onChange={(e) => setSamplePayloadJson(e.target.value)}
          />
          {testOutput && (
            <pre
              className="mono"
              style={{
                marginTop: 12,
                background: "var(--bg)",
                padding: 12,
                borderRadius: 6,
                overflow: "auto",
                maxHeight: 260,
              }}
            >
              {testOutput}
            </pre>
          )}
        </div>
      </div>
    </div>
  );
}
