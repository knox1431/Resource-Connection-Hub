"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import {
  ConnectionItem,
  ConnectorManifestItem,
  RchApiError,
  apiRequest,
} from "@/lib/api";

const LOCAL_TEST_PROVIDER_TEMPLATE = {
  connector_key: "generic-local-test-provider",
  provider_name: "RCH Local Test Harness (Non-Production)",
  product_name: "Generic Local Test Provider",
  product_version: "1.0",
  connector_version: "1.0.0",
  is_test_provider: true,
  description:
    "Generic local test provider strictly for validating RCH connector, sync, and workflow behaviors. Not a real external integration.",
  auth_methods: [
    "oauth2_auth_code_pkce",
    "oauth2_client_credentials",
    "api_key",
    "bearer_token",
    "basic",
  ],
  supported_resources: [
    {
      name: "customers",
      operations: ["read", "list", "create"],
      supports_read: true,
      supports_write: true,
      supports_delete: false,
      supports_compensation: false,
    },
    {
      name: "products",
      operations: ["read", "list"],
      supports_read: true,
      supports_write: false,
      supports_delete: false,
      supports_compensation: false,
    },
    {
      name: "inventory",
      operations: ["read", "list"],
      supports_read: true,
      supports_write: false,
      supports_delete: false,
      supports_compensation: false,
      notes: "Read-only stock balances",
    },
    {
      name: "orders",
      operations: ["read", "list", "create"],
      supports_read: true,
      supports_write: true,
      supports_delete: false,
      supports_compensation: false,
    },
    {
      name: "reservations",
      operations: ["read", "list", "create", "delete", "compensate"],
      supports_read: true,
      supports_write: true,
      supports_delete: true,
      supports_compensation: true,
    },
    {
      name: "purchase_orders",
      operations: ["read", "list", "create"],
      supports_read: true,
      supports_write: true,
      supports_delete: false,
      supports_compensation: false,
    },
  ],
  supported_operations: ["read", "list", "create", "delete", "compensate"],
  pagination_capabilities: {
    strategies: ["cursor", "offset"],
    max_page_size: 200,
    default_page_size: 50,
  },
  webhook_capabilities: {
    supported: true,
    signature_verification: true,
    signature_header: "X-Test-Provider-Signature",
    event_types: ["order.created", "inventory.updated"],
  },
  polling_capabilities: {
    supported: true,
    min_interval_seconds: 10,
    supports_incremental_cursor: true,
  },
  rate_limit_behavior: {
    requests_per_minute: 120,
    burst_limit: 20,
    respects_retry_after: true,
    rate_limit_headers: ["Retry-After"],
  },
  known_restrictions: [
    "Non-production local test provider only",
    "Inventory balances are read-only; reservations must target /api/reservations",
  ],
};

export default function ConnectionsPage() {
  const [manifests, setManifests] = useState<ConnectorManifestItem[]>([]);
  const [connections, setConnections] = useState<ConnectionItem[]>([]);
  const [manifestJson, setManifestJson] = useState(
    JSON.stringify(LOCAL_TEST_PROVIDER_TEMPLATE, null, 2)
  );
  const [selectedManifestId, setSelectedManifestId] = useState("");
  const [connName, setConnName] = useState("");
  const [connAuthMethod, setConnAuthMethod] = useState("api_key");
  const [connBaseUrl, setConnBaseUrl] = useState("http://127.0.0.1:8100");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  async function loadAll() {
    setLoading(true);
    setError(null);
    try {
      const [mData, cData] = await Promise.all([
        apiRequest<ConnectorManifestItem[]>("/api/v1/connectors"),
        apiRequest<ConnectionItem[]>("/api/v1/connections"),
      ]);
      setManifests(mData);
      setConnections(cData);
      if (!selectedManifestId && mData.length > 0) {
        const active = mData.find((m) => m.status === "active") || mData[0];
        setSelectedManifestId(active.id);
        if (active.auth_methods.length > 0) {
          setConnAuthMethod(active.auth_methods[0]);
        }
      }
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message} (corr: ${err.correlationId || "n/a"})`
          : "Failed to load connections and connector manifests."
      );
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadAll();
  }, []);

  async function handleCreateConnection(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    try {
      const created = await apiRequest<ConnectionItem>("/api/v1/connections", {
        method: "POST",
        body: {
          connector_manifest_id: selectedManifestId,
          name: connName,
          auth_method: connAuthMethod,
          base_url: connBaseUrl,
        },
      });
      setConnName("");
      setNotice(`Created connection '${created.name}'. Configure it via its Configuration link.`);
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
          : "Failed to create connection."
      );
    }
  }

  async function handleRegisterManifest(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    let parsed: unknown;
    try {
      parsed = JSON.parse(manifestJson);
    } catch {
      setError("Manifest JSON is invalid.");
      return;
    }

    try {
      const created = await apiRequest<ConnectorManifestItem>("/api/v1/connectors", {
        method: "POST",
        body: parsed,
      });
      setNotice(
        `Registered connector manifest ${created.connector_key}@${created.connector_version}.`
      );
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
          : "Failed to register connector manifest."
      );
    }
  }

  async function handleStatusChange(
    manifestId: string,
    status: "active" | "deprecated"
  ) {
    setError(null);
    setNotice(null);
    try {
      const updated = await apiRequest<ConnectorManifestItem>(
        `/api/v1/connectors/${manifestId}/status`,
        {
          method: "PATCH",
          body: { status },
        }
      );
      setNotice(
        `Updated ${updated.connector_key}@${updated.connector_version} to ${updated.status}.`
      );
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? err.message
          : "Failed to update connector status."
      );
    }
  }

  const activeManifest = manifests.find((m) => m.id === selectedManifestId);

  return (
    <div>
      <h1 style={{ marginTop: 0 }}>Connections</h1>
      <p style={{ color: "var(--muted)" }}>
        Organization integration connections and registered connector capability manifests.
      </p>

      {error && <div className="error-box">{error}</div>}
      {notice && (
        <div className="card" style={{ borderColor: "var(--ok)" }}>
          {notice}
        </div>
      )}

      <div className="card">
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            marginBottom: 12,
          }}
        >
          <h2 style={{ margin: 0, fontSize: 16 }}>
            Integration Connections ({connections.length})
          </h2>
          <button className="btn btn-secondary" onClick={loadAll}>
            Refresh
          </button>
        </div>

        {loading ? (
          <div>Loading connections...</div>
        ) : connections.length === 0 ? (
          <div style={{ color: "var(--muted)" }}>
            No connections created yet. Register a connector manifest below and create a connection.
          </div>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Connection</th>
                <th>Base URL</th>
                <th>Auth Method</th>
                <th>Status & Health</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {connections.map((c) => (
                <tr key={c.id}>
                  <td>
                    <div style={{ fontWeight: 600 }}>{c.name}</div>
                    {c.is_test_provider && (
                      <span className="badge badge-warn">TEST PROVIDER</span>
                    )}
                  </td>
                  <td className="mono">{c.base_url}</td>
                  <td className="mono">{c.auth_method}</td>
                  <td>
                    <span
                      className={`badge ${
                        c.status === "active"
                          ? "badge-ok"
                          : c.status === "error" || c.status === "revoked"
                            ? "badge-danger"
                            : "badge-warn"
                      }`}
                    >
                      {c.status}
                    </span>{" "}
                    <span className="badge">health: {c.health_status}</span>
                  </td>
                  <td>
                    <Link className="btn" href={`/connections/${c.id}`}>
                      Configure
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {manifests.length > 0 && (
        <div className="card">
          <h2 style={{ marginTop: 0, fontSize: 16 }}>
            Create Integration Connection (Admin/Owner)
          </h2>
          <form onSubmit={handleCreateConnection} className="grid grid-2">
            <div>
              <label className="label">Connector Manifest</label>
              <select
                className="select"
                value={selectedManifestId}
                onChange={(e) => {
                  setSelectedManifestId(e.target.value);
                  const found = manifests.find((m) => m.id === e.target.value);
                  if (found && found.auth_methods.length > 0) {
                    setConnAuthMethod(found.auth_methods[0]);
                  }
                }}
              >
                {manifests
                  .filter((m) => m.status === "active")
                  .map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.connector_key}@{m.connector_version}{" "}
                      {m.is_test_provider ? "[TEST PROVIDER]" : ""}
                    </option>
                  ))}
              </select>
            </div>
            <div>
              <label className="label">Connection Name</label>
              <input
                className="input"
                required
                placeholder="e.g. Local Test Provider - Main"
                value={connName}
                onChange={(e) => setConnName(e.target.value)}
              />
            </div>
            <div>
              <label className="label">Authentication Method</label>
              <select
                className="select"
                value={connAuthMethod}
                onChange={(e) => setConnAuthMethod(e.target.value)}
              >
                {(activeManifest?.auth_methods || ["api_key"]).map((method) => (
                  <option key={method} value={method}>
                    {method}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="label">API Base URL (HTTPS required for production)</label>
              <input
                className="input mono"
                required
                value={connBaseUrl}
                onChange={(e) => setConnBaseUrl(e.target.value)}
              />
            </div>
            <div>
              <button className="btn" type="submit">
                Create Connection
              </button>
            </div>
          </form>
        </div>
      )}

      <div className="card">
        <h2 style={{ marginTop: 0, fontSize: 16 }}>
          Registered Connector Manifests ({manifests.length})
        </h2>
        {manifests.length === 0 ? (
          <div style={{ color: "var(--muted)" }}>No connector manifests registered yet.</div>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Connector</th>
                <th>Product & Auth</th>
                <th>Capabilities</th>
                <th>Status</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {manifests.map((m) => (
                <tr key={m.id}>
                  <td>
                    <div className="mono" style={{ fontWeight: 600 }}>
                      {m.connector_key}@{m.connector_version}
                    </div>
                    <div style={{ fontSize: 12, color: "var(--muted)" }}>
                      {m.provider_name}
                    </div>
                    {m.is_test_provider && (
                      <span className="badge badge-warn">TEST PROVIDER (NON-PRODUCTION)</span>
                    )}
                  </td>
                  <td>
                    <div>
                      {m.product_name} v{m.product_version}
                    </div>
                    <div className="mono" style={{ color: "var(--muted)" }}>
                      {m.auth_methods.join(", ")}
                    </div>
                  </td>
                  <td className="mono">
                    <div>
                      Resources: {m.supported_resources.map((r) => r.name).join(", ")}
                    </div>
                    <div>
                      Pagination: {m.pagination_capabilities.strategies.join(", ")}
                    </div>
                  </td>
                  <td>
                    <span
                      className={`badge ${
                        m.status === "active" ? "badge-ok" : "badge-warn"
                      }`}
                    >
                      {m.status}
                    </span>
                  </td>
                  <td>
                    {m.status === "active" ? (
                      <button
                        className="btn btn-secondary"
                        onClick={() => handleStatusChange(m.id, "deprecated")}
                      >
                        Deprecate
                      </button>
                    ) : (
                      <button
                        className="btn"
                        onClick={() => handleStatusChange(m.id, "active")}
                      >
                        Activate
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <div className="card">
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            marginBottom: 10,
          }}
        >
          <h2 style={{ margin: 0, fontSize: 16 }}>
            Register Connector Manifest (Admin/Owner)
          </h2>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() =>
              setManifestJson(
                JSON.stringify(LOCAL_TEST_PROVIDER_TEMPLATE, null, 2)
              )
            }
          >
            Load Generic Local Test Provider Template
          </button>
        </div>
        <form onSubmit={handleRegisterManifest} style={{ display: "grid", gap: 12 }}>
          <textarea
            className="textarea mono"
            rows={14}
            value={manifestJson}
            onChange={(e) => setManifestJson(e.target.value)}
          />
          <div>
            <button className="btn" type="submit">
              Validate & Register Manifest
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
