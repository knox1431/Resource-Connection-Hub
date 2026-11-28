"use client";

import React, { useEffect, useState } from "react";
import {
  ConnectionItem,
  DiscoveredCapabilityItem,
  RchApiError,
  apiRequest,
} from "@/lib/api";

const EXPLICIT_TEMPLATE = [
  {
    resource_name: "customers",
    endpoint_path: "/api/customers",
    fields: [
      { name: "ext_id", type: "string", required: true, read_only: true },
      { name: "company_name", type: "string", required: true, read_only: false },
      { name: "contact_email", type: "email", required: false, read_only: false },
    ],
    relationships: [],
    supported_operations: ["read", "list", "create"],
  },
];

export default function CapabilityDiscoveryPage() {
  const [connections, setConnections] = useState<ConnectionItem[]>([]);
  const [selectedConnId, setSelectedConnId] = useState("");
  const [metadataPath, setMetadataPath] = useState("/meta/schema");
  const [capabilities, setCapabilities] = useState<DiscoveredCapabilityItem[]>([]);
  const [explicitJson, setExplicitJson] = useState(
    JSON.stringify(EXPLICIT_TEMPLATE, null, 2)
  );
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function loadConnections() {
    try {
      const conns = await apiRequest<ConnectionItem[]>("/api/v1/connections");
      setConnections(conns);
      if (conns.length > 0 && !selectedConnId) {
        setSelectedConnId(conns[0].id);
      }
    } catch (err) {
      setError(
        err instanceof RchApiError ? err.message : "Failed to load connections."
      );
    }
  }

  async function loadCapabilities(connId: string) {
    if (!connId) return;
    setError(null);
    try {
      const data = await apiRequest<DiscoveredCapabilityItem[]>(
        `/api/v1/connections/${connId}/capabilities`
      );
      setCapabilities(data);
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? err.message
          : "Failed to load discovered capabilities."
      );
    }
  }

  useEffect(() => {
    loadConnections();
  }, []);

  useEffect(() => {
    if (selectedConnId) {
      loadCapabilities(selectedConnId);
    }
  }, [selectedConnId]);

  async function handleRunDiscovery(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedConnId) return;
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<{
        metadata_supported: boolean;
        discovery_source: string;
        message: string;
        capabilities: DiscoveredCapabilityItem[];
      }>(`/api/v1/connections/${selectedConnId}/discover`, {
        method: "POST",
        body: { metadata_path: metadataPath },
      });
      setNotice(res.message);
      await loadCapabilities(selectedConnId);
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `[${err.category}] ${err.message}`
          : "Capability discovery failed."
      );
    }
  }

  async function handleSaveExplicit(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedConnId) return;
    setError(null);
    setNotice(null);
    let parsed: unknown;
    try {
      parsed = JSON.parse(explicitJson);
    } catch {
      setError("Explicit resource definitions JSON is invalid.");
      return;
    }
    try {
      const res = await apiRequest<DiscoveredCapabilityItem[]>(
        `/api/v1/connections/${selectedConnId}/capabilities/explicit`,
        { method: "POST", body: parsed }
      );
      setNotice(
        `Registered ${res.length} explicitly configured resource definitions.`
      );
      await loadCapabilities(selectedConnId);
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? err.message
          : "Failed to save explicit capabilities."
      );
    }
  }

  return (
    <div>
      <h1 style={{ marginTop: 0 }}>Capability discovery</h1>
      <p style={{ color: "var(--muted)" }}>
        Retrieve live external metadata schemas or register explicit resource
        definitions, showing supported and unsupported operations accurately.
      </p>

      {error && <div className="error-box">{error}</div>}
      {notice && (
        <div className="card" style={{ borderColor: "var(--ok)" }}>
          {notice}
        </div>
      )}

      <div className="card">
        <form
          onSubmit={handleRunDiscovery}
          style={{ display: "flex", gap: 12, alignItems: "flex-end", flexWrap: "wrap" }}
        >
          <div style={{ minWidth: 260 }}>
            <label className="label">Integration Connection</label>
            <select
              className="select"
              value={selectedConnId}
              onChange={(e) => setSelectedConnId(e.target.value)}
            >
              {connections.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name} {c.is_test_provider ? "[TEST PROVIDER]" : ""}
                </option>
              ))}
            </select>
          </div>
          <div style={{ minWidth: 220 }}>
            <label className="label">Metadata Endpoint Path</label>
            <input
              className="input mono"
              value={metadataPath}
              onChange={(e) => setMetadataPath(e.target.value)}
            />
          </div>
          <button className="btn" type="submit" disabled={!selectedConnId}>
            Run Live Discovery
          </button>
        </form>
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0, fontSize: 16 }}>
          Discovered & Configured Resources ({capabilities.length})
        </h2>
        {capabilities.length === 0 ? (
          <div style={{ color: "var(--muted)" }}>
            No capabilities recorded for this connection yet.
          </div>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Resource & Source</th>
                <th>Supported Ops</th>
                <th>Unsupported Ops</th>
                <th>Fields & Types</th>
                <th>Relationships</th>
              </tr>
            </thead>
            <tbody>
              {capabilities.map((cap) => (
                <tr key={cap.id}>
                  <td>
                    <div className="mono" style={{ fontWeight: 600 }}>
                      {cap.resource_name}
                    </div>
                    <div className="mono" style={{ color: "var(--muted)" }}>
                      {cap.endpoint_path || "-"}
                    </div>
                    <span
                      className={`badge ${
                        cap.metadata_available ? "badge-ok" : "badge-warn"
                      }`}
                    >
                      {cap.discovery_source}
                    </span>
                  </td>
                  <td>
                    {cap.supported_operations.map((op) => (
                      <span
                        key={op}
                        className="badge badge-ok"
                        style={{ marginRight: 4, marginBottom: 4 }}
                      >
                        {op}
                      </span>
                    ))}
                  </td>
                  <td>
                    {cap.unsupported_operations.map((op) => (
                      <span
                        key={op}
                        className="badge badge-danger"
                        style={{ marginRight: 4, marginBottom: 4 }}
                      >
                        {op}
                      </span>
                    ))}
                  </td>
                  <td className="mono">
                    {cap.fields.map((f) => (
                      <div key={f.name}>
                        {f.name}: {f.type}
                        {f.required ? " *" : ""}
                        {f.read_only ? " [ro]" : ""}
                      </div>
                    ))}
                  </td>
                  <td className="mono">
                    {cap.relationships.length > 0
                      ? cap.relationships
                          .map((r) => `${r.field} -> ${r.target_resource}`)
                          .join(", ")
                      : "None"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0, fontSize: 16 }}>
          Explicit Resource Definitions (Fallback when Metadata Discovery is Unavailable)
        </h2>
        <form onSubmit={handleSaveExplicit} style={{ display: "grid", gap: 10 }}>
          <textarea
            className="textarea mono"
            rows={10}
            value={explicitJson}
            onChange={(e) => setExplicitJson(e.target.value)}
          />
          <div>
            <button className="btn btn-secondary" type="submit" disabled={!selectedConnId}>
              Save Explicit Resource Definitions
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
