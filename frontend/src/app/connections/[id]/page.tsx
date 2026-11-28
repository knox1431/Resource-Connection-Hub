"use client";

import React, { useEffect, useState } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import {
  ConnectionItem,
  CredentialSummaryItem,
  ExecuteRequestResponse,
  HealthCheckResult,
  IntegrationDefinitionItem,
  RchApiError,
  apiRequest,
} from "@/lib/api";

export default function ConnectionConfigurationPage() {
  const params = useParams();
  const connectionId = String(params.id);

  const [connection, setConnection] = useState<ConnectionItem | null>(null);
  const [definitions, setDefinitions] = useState<IntegrationDefinitionItem[]>([]);
  const [credentials, setCredentials] = useState<CredentialSummaryItem[]>([]);
  const [healthResult, setHealthResult] = useState<HealthCheckResult | null>(null);

  // Credential inputs (never hydrated from server!)
  const [apiKeyInput, setApiKeyInput] = useState("");
  const [apiKeyHeader, setApiKeyHeader] = useState("X-API-Key");
  const [bearerInput, setBearerInput] = useState("");
  const [basicUser, setBasicUser] = useState("");
  const [basicPass, setBasicPass] = useState("");
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [tokenUrl, setTokenUrl] = useState("");
  const [scopesInput, setScopesInput] = useState("read:all");

  const [defJson, setDefJson] = useState("");
  const [openapiSpec, setOpenapiSpec] = useState("");
  const [execResource, setExecResource] = useState("");
  const [execPaginate, setExecPaginate] = useState(false);
  const [execResult, setExecResult] = useState<ExecuteRequestResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  async function loadAll() {
    setError(null);
    try {
      const [cData, dData, credData] = await Promise.all([
        apiRequest<ConnectionItem>(`/api/v1/connections/${connectionId}`),
        apiRequest<IntegrationDefinitionItem[]>(
          `/api/v1/connections/${connectionId}/definitions`
        ),
        apiRequest<CredentialSummaryItem[]>(
          `/api/v1/connections/${connectionId}/credentials`
        ),
      ]);
      setConnection(cData);
      setDefinitions(dData);
      setCredentials(credData);
      if (!defJson) {
        setDefJson(
          JSON.stringify(
            {
              base_url: cData.base_url,
              default_headers: {},
              resources: [
                {
                  name: "list_customers",
                  method: "GET",
                  path: "/api/customers",
                  query_params: ["limit", "cursor"],
                },
                {
                  name: "list_inventory",
                  method: "GET",
                  path: "/api/inventory",
                  query_params: ["limit", "cursor"],
                },
              ],
              pagination_rules: {
                strategy: "cursor",
                page_size_param: "limit",
                default_page_size: 50,
                cursor_param: "cursor",
                cursor_response_path: "next_cursor",
                items_path: "items",
                max_pages: 10,
              },
              timeout_settings: {
                connect_seconds: 5,
                read_seconds: 15,
                write_seconds: 15,
              },
              rate_limit_settings: {
                requests_per_minute: 60,
                respect_retry_after: true,
              },
              error_mappings: {},
            },
            null,
            2
          )
        );
      }
      const activeDef = dData.find((d) => d.status === "active");
      if (activeDef && activeDef.resources.length > 0 && !execResource) {
        setExecResource(activeDef.resources[0].name);
      }
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message} (corr: ${err.correlationId || "n/a"})`
          : "Failed to load connection configuration."
      );
    }
  }

  useEffect(() => {
    loadAll();
  }, [connectionId]);

  async function handleStoreCredential(e: React.FormEvent) {
    e.preventDefault();
    if (!connection) return;
    setError(null);
    setNotice(null);
    const body: Record<string, unknown> = {
      scopes: scopesInput
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean),
    };
    if (connection.auth_method === "api_key") {
      body.api_key = apiKeyInput;
      body.api_key_header = apiKeyHeader;
    } else if (connection.auth_method === "bearer_token") {
      body.bearer_token = bearerInput;
    } else if (connection.auth_method === "basic") {
      body.username = basicUser;
      body.password = basicPass;
    } else if (connection.auth_method === "oauth2_client_credentials") {
      body.client_id = clientId;
      body.client_secret = clientSecret;
      body.token_url = tokenUrl;
    }
    try {
      const saved = await apiRequest<CredentialSummaryItem>(
        `/api/v1/connections/${connectionId}/credentials`,
        { method: "POST", body }
      );
      setApiKeyInput("");
      setBearerInput("");
      setBasicPass("");
      setClientSecret("");
      setNotice(`Stored encrypted credential v${saved.version} (${saved.encryption_key_version}).`);
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
          : "Failed to store credentials."
      );
    }
  }

  async function handleRefreshToken() {
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<CredentialSummaryItem>(
        `/api/v1/connections/${connectionId}/credentials/refresh`,
        { method: "POST" }
      );
      setNotice(`Refreshed OAuth token -> credential v${res.version}.`);
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Refresh failed.");
    }
  }

  async function handleRevokeCredential() {
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<CredentialSummaryItem>(
        `/api/v1/connections/${connectionId}/credentials/revoke`,
        { method: "POST" }
      );
      setNotice(`Revoked credential v${res.version}. Reconnect with new credentials to resume.`);
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Revocation failed.");
    }
  }

  async function handleHealthCheck() {
    setError(null);
    setHealthResult(null);
    try {
      const res = await apiRequest<HealthCheckResult>(
        `/api/v1/connections/${connectionId}/health-check`,
        { method: "POST", body: {} }
      );
      setHealthResult(res);
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Health check failed.");
    }
  }

  async function handleCreateDefinition(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    let parsed: unknown;
    try {
      parsed = JSON.parse(defJson);
    } catch {
      setError("Integration definition JSON is invalid.");
      return;
    }
    try {
      const created = await apiRequest<IntegrationDefinitionItem>(
        `/api/v1/connections/${connectionId}/definitions`,
        { method: "POST", body: parsed }
      );
      setNotice(
        `Created definition v${created.version} (validated=${String(created.is_validated)}).`
      );
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
          : "Failed to save integration definition."
      );
    }
  }

  async function handleImportOpenApi(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    try {
      const created = await apiRequest<IntegrationDefinitionItem>(
        `/api/v1/connections/${connectionId}/definitions/import-openapi`,
        { method: "POST", body: { spec_content: openapiSpec } }
      );
      setNotice(
        `Imported OpenAPI definition v${created.version} with ${created.resources.length} operations.`
      );
      setOpenapiSpec("");
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
          : "OpenAPI import failed."
      );
    }
  }

  async function handleActivate(definitionId: string) {
    setError(null);
    setNotice(null);
    try {
      const act = await apiRequest<IntegrationDefinitionItem>(
        `/api/v1/connections/${connectionId}/definitions/${definitionId}/activate`,
        { method: "POST" }
      );
      setNotice(`Activated definition v${act.version}.`);
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? err.message
          : "Failed to activate integration definition."
      );
    }
  }

  async function handleExecute(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setExecResult(null);
    try {
      const res = await apiRequest<ExecuteRequestResponse>(
        `/api/v1/connections/${connectionId}/execute`,
        {
          method: "POST",
          body: { resource_name: execResource, paginate: execPaginate },
        }
      );
      setExecResult(res);
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `[${err.category}] ${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
          : "Outbound execution failed."
      );
    }
  }

  const activeDef = definitions.find((d) => d.status === "active");

  return (
    <div>
      <div style={{ marginBottom: 12 }}>
        <Link href="/connections" className="btn btn-secondary">
          Back to Connections
        </Link>
      </div>
      <h1 style={{ marginTop: 0 }}>
        Connection configuration{connection ? `: ${connection.name}` : ""}
      </h1>
      {connection && (
        <div className="card">
          <div className="grid grid-3">
            <div>
              <div className="label">Base URL</div>
              <div className="mono">{connection.base_url}</div>
            </div>
            <div>
              <div className="label">Auth Method</div>
              <div className="mono">{connection.auth_method}</div>
            </div>
            <div>
              <div className="label">Status & Health</div>
              <span className="badge">{connection.status}</span>{" "}
              <span
                className={`badge ${
                  connection.health_status === "healthy"
                    ? "badge-ok"
                    : connection.health_status === "unhealthy"
                      ? "badge-danger"
                      : ""
                }`}
              >
                {connection.health_status}
              </span>
              {connection.is_test_provider && (
                <span className="badge badge-warn" style={{ marginLeft: 6 }}>
                  TEST PROVIDER
                </span>
              )}
            </div>
          </div>
          <div style={{ marginTop: 12, display: "flex", gap: 8, flexWrap: "wrap" }}>
            <button className="btn" onClick={handleHealthCheck}>
              Run Health Check
            </button>
            {(connection.auth_method === "oauth2_auth_code_pkce" ||
              connection.auth_method === "oauth2_client_credentials") && (
              <button className="btn btn-secondary" onClick={handleRefreshToken}>
                Refresh OAuth Token
              </button>
            )}
            <button className="btn btn-danger" onClick={handleRevokeCredential}>
              Revoke Active Credentials
            </button>
          </div>
          {healthResult && (
            <div style={{ marginTop: 10 }} className="mono">
              Health check ({new Date(healthResult.checked_at).toLocaleTimeString()}):{" "}
              {healthResult.healthy ? "HEALTHY" : "UNHEALTHY"} — {healthResult.message}
            </div>
          )}
        </div>
      )}

      {error && <div className="error-box">{error}</div>}
      {notice && (
        <div className="card" style={{ borderColor: "var(--ok)" }}>
          {notice}
        </div>
      )}

      {connection && (
        <div className="grid grid-2">
          <div className="card">
            <h2 style={{ marginTop: 0, fontSize: 16 }}>
              Encrypted Credentials ({credentials.length} versions)
            </h2>
            {credentials.length === 0 ? (
              <div style={{ color: "var(--muted)" }}>
                No encrypted credentials stored yet.
              </div>
            ) : (
              <table className="table">
                <thead>
                  <tr>
                    <th>Version</th>
                    <th>Status</th>
                    <th>Key Ver</th>
                    <th>Expires</th>
                  </tr>
                </thead>
                <tbody>
                  {credentials.map((cr) => (
                    <tr key={cr.id}>
                      <td className="mono">v{cr.version}</td>
                      <td>
                        <span
                          className={`badge ${
                            cr.status === "active"
                              ? "badge-ok"
                              : cr.status === "revoked"
                                ? "badge-danger"
                                : "badge-warn"
                          }`}
                        >
                          {cr.status}
                        </span>
                      </td>
                      <td className="mono">{cr.encryption_key_version}</td>
                      <td className="mono">
                        {cr.token_expires_at
                          ? new Date(cr.token_expires_at).toLocaleString()
                          : "non-expiring"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>

          <div className="card">
            <h2 style={{ marginTop: 0, fontSize: 16 }}>
              Store / Rotate Credentials ({connection.auth_method})
            </h2>
            {connection.auth_method === "oauth2_auth_code_pkce" ? (
              <div style={{ color: "var(--muted)", fontSize: 13 }}>
                Use <code>POST /api/v1/connections/{connection.id}/oauth/authorize</code> and{" "}
                <code>/oauth/callback</code> with your provider&apos;s verified OAuth endpoints.
              </div>
            ) : (
              <form onSubmit={handleStoreCredential} style={{ display: "grid", gap: 10 }}>
                {connection.auth_method === "api_key" && (
                  <>
                    <div>
                      <label className="label">Header Name</label>
                      <input
                        className="input mono"
                        value={apiKeyHeader}
                        onChange={(e) => setApiKeyHeader(e.target.value)}
                      />
                    </div>
                    <div>
                      <label className="label">API Key (encrypted at rest)</label>
                      <input
                        className="input mono"
                        type="password"
                        required
                        value={apiKeyInput}
                        onChange={(e) => setApiKeyInput(e.target.value)}
                      />
                    </div>
                  </>
                )}
                {connection.auth_method === "bearer_token" && (
                  <div>
                    <label className="label">Bearer Token</label>
                    <input
                      className="input mono"
                      type="password"
                      required
                      value={bearerInput}
                      onChange={(e) => setBearerInput(e.target.value)}
                    />
                  </div>
                )}
                {connection.auth_method === "basic" && (
                  <>
                    <div>
                      <label className="label">Username</label>
                      <input
                        className="input"
                        required
                        value={basicUser}
                        onChange={(e) => setBasicUser(e.target.value)}
                      />
                    </div>
                    <div>
                      <label className="label">Password</label>
                      <input
                        className="input"
                        type="password"
                        required
                        value={basicPass}
                        onChange={(e) => setBasicPass(e.target.value)}
                      />
                    </div>
                  </>
                )}
                {connection.auth_method === "oauth2_client_credentials" && (
                  <>
                    <div>
                      <label className="label">Provider Token URL</label>
                      <input
                        className="input mono"
                        required
                        value={tokenUrl}
                        onChange={(e) => setTokenUrl(e.target.value)}
                      />
                    </div>
                    <div>
                      <label className="label">Client ID</label>
                      <input
                        className="input mono"
                        required
                        value={clientId}
                        onChange={(e) => setClientId(e.target.value)}
                      />
                    </div>
                    <div>
                      <label className="label">Client Secret</label>
                      <input
                        className="input mono"
                        type="password"
                        required
                        value={clientSecret}
                        onChange={(e) => setClientSecret(e.target.value)}
                      />
                    </div>
                    <div>
                      <label className="label">Minimum Scopes (comma-separated)</label>
                      <input
                        className="input mono"
                        value={scopesInput}
                        onChange={(e) => setScopesInput(e.target.value)}
                      />
                    </div>
                  </>
                )}
                <button className="btn" type="submit">
                  Encrypt & Save Credentials
                </button>
              </form>
            )}
          </div>
        </div>
      )}

      <div className="card">
        <h2 style={{ marginTop: 0, fontSize: 16 }}>
          Integration Definitions ({definitions.length})
        </h2>
        {definitions.length === 0 ? (
          <div style={{ color: "var(--muted)" }}>
            No integration definitions configured yet.
          </div>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Version</th>
                <th>Status</th>
                <th>Validated</th>
                <th>Operations</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {definitions.map((d) => (
                <tr key={d.id}>
                  <td className="mono">v{d.version}</td>
                  <td>
                    <span
                      className={`badge ${
                        d.status === "active" ? "badge-ok" : ""
                      }`}
                    >
                      {d.status}
                    </span>
                  </td>
                  <td>
                    {d.is_validated ? (
                      <span className="badge badge-ok">validated</span>
                    ) : (
                      <span className="badge badge-danger">
                        invalid ({d.validation_errors.join("; ")})
                      </span>
                    )}
                  </td>
                  <td className="mono">
                    {d.resources.map((r) => `${r.method} ${r.name}`).join(", ")}
                  </td>
                  <td>
                    {d.status !== "active" && d.is_validated && (
                      <button
                        className="btn"
                        onClick={() => handleActivate(d.id)}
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

      {activeDef && (
        <div className="card">
          <h2 style={{ marginTop: 0, fontSize: 16 }}>
            Execute Test Operation (Active v{activeDef.version})
          </h2>
          <form
            onSubmit={handleExecute}
            style={{ display: "flex", gap: 12, alignItems: "flex-end", flexWrap: "wrap" }}
          >
            <div>
              <label className="label">Resource operation</label>
              <select
                className="select"
                value={execResource}
                onChange={(e) => setExecResource(e.target.value)}
              >
                {activeDef.resources.map((r) => (
                  <option key={r.name} value={r.name}>
                    {r.method} {r.name} ({r.path})
                  </option>
                ))}
              </select>
            </div>
            <label style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <input
                type="checkbox"
                checked={execPaginate}
                onChange={(e) => setExecPaginate(e.target.checked)}
              />
              Paginate all pages
            </label>
            <button className="btn" type="submit">
              Execute via Integration Engine
            </button>
          </form>
          {execResult && (
            <div style={{ marginTop: 14 }}>
              <div className="mono" style={{ marginBottom: 6 }}>
                HTTP {execResult.status_code} | pages: {execResult.pages_fetched} |
                corr: {execResult.correlation_id}
              </div>
              <pre
                className="mono"
                style={{
                  background: "var(--bg)",
                  padding: 12,
                  borderRadius: 6,
                  overflowX: "auto",
                  maxHeight: 280,
                }}
              >
                {JSON.stringify(execResult.items ?? execResult.data, null, 2)}
              </pre>
            </div>
          )}
        </div>
      )}

      <div className="grid grid-2">
        <div className="card">
          <h2 style={{ marginTop: 0, fontSize: 16 }}>
            New Integration Definition (JSON)
          </h2>
          <form onSubmit={handleCreateDefinition} style={{ display: "grid", gap: 10 }}>
            <textarea
              className="textarea mono"
              rows={12}
              value={defJson}
              onChange={(e) => setDefJson(e.target.value)}
            />
            <button className="btn" type="submit">
              Save & Validate Definition
            </button>
          </form>
        </div>

        <div className="card">
          <h2 style={{ marginTop: 0, fontSize: 16 }}>
            Import OpenAPI 3.x Specification (YAML / JSON)
          </h2>
          <form onSubmit={handleImportOpenApi} style={{ display: "grid", gap: 10 }}>
            <textarea
              className="textarea mono"
              rows={12}
              placeholder="Paste OpenAPI 3.x YAML or JSON here..."
              value={openapiSpec}
              onChange={(e) => setOpenapiSpec(e.target.value)}
            />
            <button className="btn" type="submit">
              Validate & Import OpenAPI
            </button>
          </form>
        </div>
      </div>
    </div>
  );
}
