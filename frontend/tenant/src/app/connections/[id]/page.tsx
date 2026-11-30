"use client";

import React, { useEffect, useState } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import {
  ConnectionItem,
  CredentialSummaryItem,
  DiscoveredCapabilityItem,
  ExecuteRequestResponse,
  HealthCheckResult,
  IntegrationDefinitionItem,
  RchApiError,
  SyncEventItem,
  SyncRunItem,
  apiRequest,
} from "@/lib/api";
import {
  AlertBanner,
  Button,
  CollapsiblePanel,
  ConfirmDialog,
  EmptyState,
  LoadingState,
  PageHeader,
  SectionCard,
  StatusBadge,
  StepProgress,
  TableWrap,
  statusTone,
} from "@/components/ui";
import { getActiveRole, isAdminRole, isOperatorRole } from "@/lib/rbac";

export default function ConnectionConfigurationPage() {
  const params = useParams();
  const connectionId = String(params.id);

  const [connection, setConnection] = useState<ConnectionItem | null>(null);
  const [definitions, setDefinitions] = useState<IntegrationDefinitionItem[]>(
    []
  );
  const [credentials, setCredentials] = useState<CredentialSummaryItem[]>([]);
  const [capabilities, setCapabilities] = useState<DiscoveredCapabilityItem[]>(
    []
  );
  const [connSyncRuns, setConnSyncRuns] = useState<SyncRunItem[]>([]);
  const [connFailedEvents, setConnFailedEvents] = useState<SyncEventItem[]>([]);
  const [replayingId, setReplayingId] = useState<string | null>(null);
  const [healthResult, setHealthResult] = useState<HealthCheckResult | null>(
    null
  );
  const [loading, setLoading] = useState(true);

  // Credential inputs (never hydrated from server)
  const [apiKeyInput, setApiKeyInput] = useState("");
  const [apiSecretInput, setApiSecretInput] = useState("");
  const [usernameInput, setUsernameInput] = useState("");
  const [apiKeyHeader, setApiKeyHeader] = useState("X-API-Key");
  const [bearerInput, setBearerInput] = useState("");
  const [basicUser, setBasicUser] = useState("");
  const [basicPass, setBasicPass] = useState("");
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [tokenUrl, setTokenUrl] = useState("");
  const [authorizeUrl, setAuthorizeUrl] = useState("");
  const [redirectUri, setRedirectUri] = useState("");
  const [scopesInput, setScopesInput] = useState("read:all");
  const [pkceState, setPkceState] = useState<{ authorization_url: string; state: string } | null>(null);
  const [pkceCode, setPkceCode] = useState("");
  const [startingPkce, setStartingPkce] = useState(false);
  const [completingPkce, setCompletingPkce] = useState(false);

  const [defJson, setDefJson] = useState("");
  const [openapiSpec, setOpenapiSpec] = useState("");
  const [execResource, setExecResource] = useState("");
  const [execRecordId, setExecRecordId] = useState("");
  const [execLimit, setExecLimit] = useState("1");
  const [execPaginate, setExecPaginate] = useState(false);
  const [execResult, setExecResult] = useState<ExecuteRequestResponse | null>(
    null
  );
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [savingCred, setSavingCred] = useState(false);
  const [checkingHealth, setCheckingHealth] = useState(false);
  const [refreshingToken, setRefreshingToken] = useState(false);
  const [revokingCred, setRevokingCred] = useState(false);
  const [confirmRevoke, setConfirmRevoke] = useState(false);
  const [savingDef, setSavingDef] = useState(false);
  const [generatingDef, setGeneratingDef] = useState(false);
  const [importingOpenApi, setImportingOpenApi] = useState(false);
  const [activatingDefId, setActivatingDefId] = useState<string | null>(null);
  const [executingOp, setExecutingOp] = useState(false);
  const [discovering, setDiscovering] = useState(false);

  async function loadAll() {
    setLoading(true);
    setError(null);
    try {
      const [cData, dData, credData, capData, runsData, eventsData] =
        await Promise.all([
          apiRequest<ConnectionItem>(`/api/v1/connections/${connectionId}`),
          apiRequest<IntegrationDefinitionItem[]>(
            `/api/v1/connections/${connectionId}/definitions`
          ),
          apiRequest<CredentialSummaryItem[]>(
            `/api/v1/connections/${connectionId}/credentials`
          ),
          apiRequest<DiscoveredCapabilityItem[]>(
            `/api/v1/connections/${connectionId}/capabilities`
          ).catch(() => []),
          apiRequest<SyncRunItem[]>("/api/v1/sync/runs").catch(() => []),
          apiRequest<SyncEventItem[]>("/api/v1/sync/events").catch(() => []),
        ]);
      setConnection(cData);
      setDefinitions(dData);
      setCredentials(credData);
      setCapabilities(capData);
      setConnSyncRuns(runsData.filter((r) => r.connection_id === connectionId));
      setConnFailedEvents(
        eventsData.filter(
          (ev) =>
            ev.connection_id === connectionId &&
            (ev.status === "dead_lettered" || ev.status === "retrying")
        )
      );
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
    } finally {
      setLoading(false);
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
      if (usernameInput.trim()) {
        body.username = usernameInput.trim();
      }
      if (apiSecretInput.trim()) {
        body.api_secret = apiSecretInput.trim();
      }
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
    setSavingCred(true);
    try {
      const saved = await apiRequest<CredentialSummaryItem>(
        `/api/v1/connections/${connectionId}/credentials`,
        { method: "POST", body }
      );
      setApiKeyInput("");
      setApiSecretInput("");
      setUsernameInput("");
      setBearerInput("");
      setBasicPass("");
      setClientSecret("");
      setNotice(
        `Stored encrypted credential v${saved.version} (${saved.encryption_key_version}).`
      );
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
          : "Failed to store credentials."
      );
    } finally {
      setSavingCred(false);
    }
  }

  async function handleRefreshToken() {
    setError(null);
    setNotice(null);
    setRefreshingToken(true);
    try {
      const res = await apiRequest<CredentialSummaryItem>(
        `/api/v1/connections/${connectionId}/credentials/refresh`,
        { method: "POST" }
      );
      setNotice(`Refreshed OAuth token to credential v${res.version}.`);
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Refresh failed.");
    } finally {
      setRefreshingToken(false);
    }
  }

  async function handleStartOAuthPkce(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setStartingPkce(true);
    try {
      const res = await apiRequest<{
        authorization_url: string;
        state: string;
        code_challenge_method: string;
        expires_at: string;
      }>(`/api/v1/connections/${connectionId}/oauth/authorize`, {
        method: "POST",
        body: JSON.stringify({
          authorize_url: authorizeUrl.trim(),
          token_url: tokenUrl.trim(),
          client_id: clientId.trim(),
          client_secret: clientSecret.trim() || null,
          redirect_uri: redirectUri.trim(),
          scopes: scopesInput
            .split(/[\s,]+/)
            .map((s) => s.trim())
            .filter(Boolean),
        }),
      });
      setPkceState({ authorization_url: res.authorization_url, state: res.state });
      setNotice("OAuth 2.0 PKCE session initiated. Open the authorization URL and paste the returned code below.");
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Failed to start OAuth PKCE.");
    } finally {
      setStartingPkce(false);
    }
  }

  async function handleCompleteOAuthPkce(e: React.FormEvent) {
    e.preventDefault();
    if (!pkceState) return;
    setError(null);
    setNotice(null);
    setCompletingPkce(true);
    try {
      const res = await apiRequest<CredentialSummaryItem>(
        `/api/v1/connections/${connectionId}/oauth/callback`,
        {
          method: "POST",
          body: JSON.stringify({
            code: pkceCode.trim(),
            state: pkceState.state,
          }),
        }
      );
      setPkceCode("");
      setPkceState(null);
      setNotice(`Stored OAuth 2.0 PKCE credentials (v${res.version}).`);
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "OAuth callback exchange failed.");
    } finally {
      setCompletingPkce(false);
    }
  }

  async function handleRevokeCredential() {
    setError(null);
    setNotice(null);
    setRevokingCred(true);
    try {
      const res = await apiRequest<CredentialSummaryItem>(
        `/api/v1/connections/${connectionId}/credentials/revoke`,
        { method: "POST" }
      );
      setConfirmRevoke(false);
      setNotice(
        `Revoked credential v${res.version}. Store new credentials to reconnect.`
      );
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Revocation failed.");
    } finally {
      setRevokingCred(false);
    }
  }

  async function handleHealthCheck() {
    setError(null);
    setHealthResult(null);
    setCheckingHealth(true);
    try {
      const res = await apiRequest<HealthCheckResult>(
        `/api/v1/connections/${connectionId}/health-check`,
        { method: "POST", body: {} }
      );
      setHealthResult(res);
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError ? err.message : "Health check failed."
      );
    } finally {
      setCheckingHealth(false);
    }
  }

  async function handleRediscover() {
    setError(null);
    setNotice(null);
    setDiscovering(true);
    try {
      const res = await apiRequest<{
        metadata_supported: boolean;
        discovery_source: string;
        message: string;
        capabilities: DiscoveredCapabilityItem[];
      }>(`/api/v1/connections/${connectionId}/discover`, {
        method: "POST",
        body: { metadata_path: "/meta/schema" },
      });
      setNotice(
        res.message || `Discovered ${res.capabilities.length} resource(s).`
      );
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? err.message
          : "Feature discovery failed."
      );
    } finally {
      setDiscovering(false);
    }
  }

  async function handleReplayEvent(eventId: string) {
    setError(null);
    setNotice(null);
    setReplayingId(eventId);
    try {
      const res = await apiRequest<SyncEventItem>(
        `/api/v1/sync/events/${eventId}/replay`,
        { method: "POST" }
      );
      setNotice(`Retried event (${res.status}).`);
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError ? err.message : "Retry failed."
      );
    } finally {
      setReplayingId(null);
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
    setSavingDef(true);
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
    } finally {
      setSavingDef(false);
    }
  }

  async function handleImportOpenApi(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setImportingOpenApi(true);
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
    } finally {
      setImportingOpenApi(false);
    }
  }

  async function handleActivate(definitionId: string) {
    setError(null);
    setNotice(null);
    setActivatingDefId(definitionId);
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
    } finally {
      setActivatingDefId(null);
    }
  }

  async function handleGenerateDefaultDefinition() {
    setError(null);
    setNotice(null);
    setGeneratingDef(true);
    try {
      const act = await apiRequest<IntegrationDefinitionItem>(
        `/api/v1/connections/${connectionId}/definitions/from-adapter`,
        { method: "POST" }
      );
      setNotice(
        `Generated and activated definition v${act.version} (${act.resources.length} operations).`
      );
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
          : "Failed to generate default definition."
      );
    } finally {
      setGeneratingDef(false);
    }
  }

  async function handleExecute(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setExecResult(null);
    setExecutingOp(true);
    try {
      const pathParams: Record<string, string> = {};
      if (execRecordId.trim()) {
        pathParams.record_id = execRecordId.trim();
        pathParams.ext_id = execRecordId.trim();
      }
      const queryParams: Record<string, string> = {};
      if (execLimit.trim()) {
        queryParams.limit = execLimit.trim();
      }
      const res = await apiRequest<ExecuteRequestResponse>(
        `/api/v1/connections/${connectionId}/execute`,
        {
          method: "POST",
          body: {
            resource_name: execResource,
            path_params: pathParams,
            query_params: queryParams,
            paginate: execPaginate,
          },
        }
      );
      setExecResult(res);
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `[${err.category}] ${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
          : "Outbound execution failed."
      );
    } finally {
      setExecutingOp(false);
    }
  }

  const activeDef = definitions.find((d) => d.status === "active");
  const hasActiveCredential = credentials.some((cr) => cr.status === "active");
  const role = getActiveRole();
  const canAdmin = isAdminRole(role);
  const canOperate = isOperatorRole(role);

  return (
    <div>
      <PageHeader
        eyebrow="Connected Apps · System Details"
        breadcrumb={
          <Link href="/connections" className="btn btn-secondary btn-sm">
            &larr; Back to Connected Systems
          </Link>
        }
        title={
          connection ? connection.name : "System Details"
        }
        subtitle="View connection health, manage login credentials, and inspect technical settings."
        actions={
          connection && (
            <>
              {canOperate && (
                <Button loading={checkingHealth} onClick={handleHealthCheck}>
                  Run Health Check
                </Button>
              )}
              {canOperate && (
                <Button
                  variant="secondary"
                  loading={discovering}
                  onClick={handleRediscover}
                >
                  Re-discover Features
                </Button>
              )}
              {canOperate &&
                (connection.auth_method === "oauth2_auth_code_pkce" ||
                  connection.auth_method === "oauth2_client_credentials") && (
                  <Button
                    variant="secondary"
                    loading={refreshingToken}
                    onClick={handleRefreshToken}
                  >
                    Refresh OAuth Token
                  </Button>
                )}
              {canAdmin && (
                <Button
                  variant="danger"
                  disabled={!hasActiveCredential}
                  onClick={() => setConfirmRevoke(true)}
                >
                  Revoke Active Credentials
                </Button>
              )}
            </>
          )
        }
      />

      {!loading && connection && !activeDef && (
        <SectionCard
          title="Set up synchronization"
          subtitle="Activate an integration definition so RCH knows which provider operations it can call."
          actions={canAdmin && connection.is_test_provider ? (
            <Button loading={generatingDef} onClick={handleGenerateDefaultDefinition}>
              Activate Local Test Provider operations
            </Button>
          ) : undefined}
        >
          <p className="section-subtitle">
            {connection.is_test_provider
              ? "The test template defines the supported operations for this sandbox."
              : "Use Integration Definitions in Advanced settings to configure and review the provider operations."}
          </p>
        </SectionCard>
      )}

      {error && (
        <AlertBanner
          tone="error"
          title="Operation error"
          message={error}
          onDismiss={() => setError(null)}
        />
      )}
      {notice && (
        <AlertBanner
          tone="success"
          message={notice}
          onDismiss={() => setNotice(null)}
        />
      )}

      {healthResult && (
        <AlertBanner
          tone={healthResult.healthy ? "success" : "error"}
          title={`Health check (${new Date(healthResult.checked_at).toLocaleTimeString()}): ${
            healthResult.healthy
              ? "Connected"
              : healthResult.error_category === "authentication_error"
                ? "Authentication Failure"
                : healthResult.error_category === "authorization_error"
                  ? "Permission / Scope Failure"
                  : healthResult.error_category === "rate_limited"
                    ? "Rate Limited"
                    : "Provider Unavailable"
          }`}
          message={`${healthResult.message}${
            healthResult.http_status ? ` (HTTP ${healthResult.http_status})` : ""
          }`}
          onDismiss={() => setHealthResult(null)}
        />
      )}

      {loading && !connection ? (
        <LoadingState label="Loading connection configuration..." />
      ) : (
        connection && (
          <>
            <SectionCard title="Connection Overview">
              <div className="grid grid-4">
                <div>
                  <div className="label">Endpoint URL</div>
                  <div
                    className="mono cell-wrap"
                    style={{ marginTop: 4, color: "var(--text-primary)" }}
                  >
                    {connection.base_url}
                  </div>
                </div>
                <div>
                  <div className="label">Authentication</div>
                  <div
                    className="mono"
                    style={{ marginTop: 4, color: "var(--text-primary)" }}
                  >
                    {connection.auth_method}
                  </div>
                </div>
                <div>
                  <div className="label">Last Successful Sync</div>
                  <div
                    className="cell-muted"
                    style={{ marginTop: 4, color: "var(--text-primary)" }}
                  >
                    {(() => {
                      const lastOk = connSyncRuns.find(
                        (r) => r.status === "completed" && r.completed_at
                      );
                      return lastOk?.completed_at
                        ? new Date(lastOk.completed_at).toLocaleString()
                        : "No completed syncs yet";
                    })()}
                  </div>
                </div>
                <div>
                  <div className="label">Status &amp; Health</div>
                  <div className="row" style={{ marginTop: 6 }}>
                    <StatusBadge tone={statusTone(connection.status)} dot>
                      {connection.status}
                    </StatusBadge>
                    <StatusBadge
                      tone={statusTone(connection.health_status)}
                      dot
                    >
                      {connection.health_status}
                    </StatusBadge>
                    {connection.is_test_provider && (
                      <StatusBadge tone="warn">
                        TEST PROVIDER (NON-PRODUCTION)
                      </StatusBadge>
                    )}
                  </div>
                  {connection.last_health_check_at && (
                    <div className="cell-muted mono" style={{ marginTop: 6 }}>
                      Last tested:{" "}
                      {new Date(connection.last_health_check_at).toLocaleString()}
                    </div>
                  )}
                  {connection.last_error_message && (
                    <div
                      className="cell-muted"
                      style={{ marginTop: 4, color: "var(--danger)" }}
                    >
                      Last error: {connection.last_error_message}
                    </div>
                  )}
                </div>
              </div>
            </SectionCard>

            <StepProgress
              steps={[
                {
                  label: "Store Credentials",
                  state: hasActiveCredential ? "done" : "active",
                },
                {
                  label: "Verify Health",
                  state:
                    connection.health_status === "healthy"
                      ? "done"
                      : hasActiveCredential
                        ? "active"
                        : "pending",
                },
                {
                  label: "Activate Definition",
                  state: activeDef
                    ? "done"
                    : connection.health_status === "healthy"
                      ? "active"
                      : "pending",
                },
                {
                  label: "Discover Capabilities",
                  state:
                    capabilities.length > 0
                      ? "done"
                      : activeDef
                        ? "active"
                        : "pending",
                },
              ]}
            />

            <div className="grid grid-2" style={{ marginBottom: 20 }}>
              <section className="card" style={{ marginBottom: 0 }}>
                <div className="card-header">
                  <div>
                    <h2 className="section-title">
                      Encrypted Credentials
                      <span className="count-pill">{credentials.length}</span>
                    </h2>
                    <p className="section-subtitle">
                      Secrets are encrypted at rest and never returned to the
                      browser.
                    </p>
                  </div>
                </div>
                {credentials.length === 0 ? (
                  <EmptyState
                    title="No credentials stored"
                    description="Store an encrypted credential on the right to authenticate outbound requests and health checks."
                  />
                ) : (
                  <TableWrap>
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
                            <td className="mono cell-primary">v{cr.version}</td>
                            <td>
                              <StatusBadge tone={statusTone(cr.status)} dot>
                                {cr.status}
                              </StatusBadge>
                            </td>
                            <td className="mono">{cr.encryption_key_version}</td>
                            <td className="mono cell-muted">
                              {cr.token_expires_at
                                ? new Date(cr.token_expires_at).toLocaleString()
                                : "non-expiring"}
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
                    <h2 className="section-title">Store / Rotate Credentials</h2>
                    <p className="section-subtitle">
                      Configured auth method:{" "}
                      <span className="mono">{connection.auth_method}</span>
                    </p>
                  </div>
                </div>

                {connection.auth_method === "oauth2_auth_code_pkce" ? (
                  <div className="stack">
                    <form onSubmit={handleStartOAuthPkce} className="stack">
                      <div className="field">
                        <label className="label" htmlFor="pkce-client-id">Client ID</label>
                        <input
                          id="pkce-client-id"
                          className="input mono"
                          required
                          value={clientId}
                          onChange={(e) => setClientId(e.target.value)}
                        />
                      </div>
                      <div className="field">
                        <label className="label" htmlFor="pkce-auth-url">Authorize URL</label>
                        <input
                          id="pkce-auth-url"
                          className="input mono"
                          required
                          placeholder="https://provider.example.com/oauth/authorize"
                          value={authorizeUrl}
                          onChange={(e) => setAuthorizeUrl(e.target.value)}
                        />
                      </div>
                      <div className="field">
                        <label className="label" htmlFor="pkce-token-url">Token URL</label>
                        <input
                          id="pkce-token-url"
                          className="input mono"
                          required
                          placeholder="https://provider.example.com/oauth/token"
                          value={tokenUrl}
                          onChange={(e) => setTokenUrl(e.target.value)}
                        />
                      </div>
                      <div className="field">
                        <label className="label" htmlFor="pkce-redirect-uri">Redirect URI</label>
                        <input
                          id="pkce-redirect-uri"
                          className="input mono"
                          required
                          value={redirectUri}
                          placeholder="Enter the redirect URI registered with your provider"
                          onChange={(e) => setRedirectUri(e.target.value)}
                        />
                      </div>
                      <div className="field">
                        <label className="label" htmlFor="pkce-scopes">Scopes</label>
                        <input
                          id="pkce-scopes"
                          className="input mono"
                          required
                          value={scopesInput}
                          onChange={(e) => setScopesInput(e.target.value)}
                        />
                      </div>
                      <button className="btn btn-primary" type="submit" disabled={startingPkce}>
                        {startingPkce ? "Starting PKCE..." : "Start OAuth 2.0 PKCE"}
                      </button>
                    </form>
                    {pkceState && (
                      <form onSubmit={handleCompleteOAuthPkce} className="stack">
                        <AlertBanner
                          tone="info"
                          title="Authorization URL Ready"
                          message={`State: ${pkceState.state}`}
                        />
                        <a
                          href={pkceState.authorization_url}
                          target="_blank"
                          rel="noreferrer"
                          className="btn btn-secondary"
                        >
                          Open Provider Authorization Page
                        </a>
                        <div className="field">
                          <label className="label" htmlFor="pkce-code">Authorization Code</label>
                          <input
                            id="pkce-code"
                            className="input mono"
                            required
                            placeholder="Paste code from callback URL"
                            value={pkceCode}
                            onChange={(e) => setPkceCode(e.target.value)}
                          />
                        </div>
                        <button className="btn btn-primary" type="submit" disabled={completingPkce}>
                          {completingPkce ? "Exchanging Code..." : "Complete OAuth Callback"}
                        </button>
                      </form>
                    )}
                  </div>
                ) : (
                  <form onSubmit={handleStoreCredential} className="stack">
                    {connection.auth_method === "api_key" && (
                      <>
                        <div className="field">
                          <label className="label" htmlFor="cred-header">
                            Header Name
                          </label>
                          <input
                            id="cred-header"
                            className="input mono"
                            value={apiKeyHeader}
                            onChange={(e) => setApiKeyHeader(e.target.value)}
                          />
                        </div>
                        <div className="field">
                          <label className="label" htmlFor="cred-username">
                            Username / Login (Odoo / dual-field providers)
                          </label>
                          <input
                            id="cred-username"
                            className="input mono"
                            autoComplete="username"
                            placeholder="Optional unless provider requires login + API key (e.g. Odoo)"
                            value={usernameInput}
                            onChange={(e) => setUsernameInput(e.target.value)}
                          />
                        </div>
                        <div className="field">
                          <label className="label" htmlFor="cred-apikey">
                            API Key
                          </label>
                          <input
                            id="cred-apikey"
                            className="input mono"
                            type="password"
                            required
                            autoComplete="new-password"
                            placeholder="Enter secret API key"
                            value={apiKeyInput}
                            onChange={(e) => setApiKeyInput(e.target.value)}
                          />
                          <span className="field-hint">
                            Encrypted before storage; previous active version is
                            rotated automatically.
                          </span>
                        </div>
                        <div className="field">
                          <label className="label" htmlFor="cred-apisecret">
                            API Secret (ERPNext / dual-key providers)
                          </label>
                          <input
                            id="cred-apisecret"
                            className="input mono"
                            type="password"
                            autoComplete="new-password"
                            placeholder="Optional unless provider requires API Key + Secret (e.g. ERPNext)"
                            value={apiSecretInput}
                            onChange={(e) => setApiSecretInput(e.target.value)}
                          />
                          <span className="field-hint">
                            Stored encrypted at rest and never displayed again
                            after submission.
                          </span>
                        </div>
                      </>
                    )}
                    {connection.auth_method === "bearer_token" && (
                      <div className="field">
                        <label className="label" htmlFor="cred-bearer">
                          Service Key / Bearer Token
                        </label>
                        <input
                          id="cred-bearer"
                          className="input mono"
                          type="password"
                          required
                          autoComplete="new-password"
                          placeholder="Enter Service Key or Bearer token"
                          value={bearerInput}
                          onChange={(e) => setBearerInput(e.target.value)}
                        />
                        <span className="field-hint">
                          Encrypted at rest before storage; never displayed
                          again after submission.
                        </span>
                      </div>
                    )}
                    {connection.auth_method === "basic" && (
                      <>
                        <div className="field">
                          <label className="label" htmlFor="cred-user">
                            Username
                          </label>
                          <input
                            id="cred-user"
                            className="input"
                            required
                            value={basicUser}
                            onChange={(e) => setBasicUser(e.target.value)}
                          />
                        </div>
                        <div className="field">
                          <label className="label" htmlFor="cred-pass">
                            Password
                          </label>
                          <input
                            id="cred-pass"
                            className="input"
                            type="password"
                            required
                            autoComplete="new-password"
                            value={basicPass}
                            onChange={(e) => setBasicPass(e.target.value)}
                          />
                        </div>
                      </>
                    )}
                    {connection.auth_method === "oauth2_client_credentials" && (
                      <>
                        <div className="field">
                          <label className="label" htmlFor="cred-token-url">
                            Provider Token URL
                          </label>
                          <input
                            id="cred-token-url"
                            className="input mono"
                            required
                            value={tokenUrl}
                            onChange={(e) => setTokenUrl(e.target.value)}
                          />
                        </div>
                        <div className="field">
                          <label className="label" htmlFor="cred-client-id">
                            Client ID
                          </label>
                          <input
                            id="cred-client-id"
                            className="input mono"
                            required
                            value={clientId}
                            onChange={(e) => setClientId(e.target.value)}
                          />
                        </div>
                        <div className="field">
                          <label className="label" htmlFor="cred-client-secret">
                            Client Secret
                          </label>
                          <input
                            id="cred-client-secret"
                            className="input mono"
                            type="password"
                            required
                            autoComplete="new-password"
                            value={clientSecret}
                            onChange={(e) => setClientSecret(e.target.value)}
                          />
                        </div>
                        <div className="field">
                          <label className="label" htmlFor="cred-scopes">
                            Minimum Scopes (comma-separated)
                          </label>
                          <input
                            id="cred-scopes"
                            className="input mono"
                            value={scopesInput}
                            onChange={(e) => setScopesInput(e.target.value)}
                          />
                        </div>
                      </>
                    )}
                    <div className="form-footer">
                      {canAdmin ? (
                        <Button type="submit" loading={savingCred}>
                          Encrypt &amp; Save Credentials
                        </Button>
                      ) : (
                        <span className="cell-muted">
                          Admin or Owner role required to store credentials.
                        </span>
                      )}
                    </div>
                  </form>
                )}
              </section>
            </div>

            <SectionCard
              title="Synchronization"
              count={connSyncRuns.length}
              subtitle="Recent sync runs and failed updates for this connection. Scheduled background polling is not yet enabled; trigger manual runs on Synchronization."
              actions={
                <Link href="/sync" className="btn btn-secondary btn-sm">
                  Open Synchronization &rarr;
                </Link>
              }
            >
              {connFailedEvents.length > 0 && (
                <div style={{ marginBottom: 14 }}>
                  <AlertBanner
                    tone="warning"
                    title={`${connFailedEvents.length} failed update${connFailedEvents.length === 1 ? "" : "s"} needing attention`}
                    message="You can safely retry failed records below once the connection is healthy."
                  />
                  <TableWrap>
                    <table className="table">
                      <thead>
                        <tr>
                          <th>Record</th>
                          <th>Status</th>
                          <th>Last Error</th>
                          <th>Action</th>
                        </tr>
                      </thead>
                      <tbody>
                        {connFailedEvents.map((ev) => (
                          <tr key={ev.id}>
                            <td className="mono">
                              {ev.external_resource}:{ev.external_record_id}
                            </td>
                            <td>
                              <StatusBadge tone={statusTone(ev.status)} dot>
                                {ev.status}
                              </StatusBadge>
                            </td>
                            <td className="cell-muted cell-wrap">
                              {ev.last_error_message || "—"}
                            </td>
                            <td>
                              {canOperate && (
                                <Button
                                  size="sm"
                                  loading={replayingId === ev.id}
                                  onClick={() => handleReplayEvent(ev.id)}
                                >
                                  Retry
                                </Button>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </TableWrap>
                </div>
              )}

              {connSyncRuns.length === 0 ? (
                <EmptyState
                  title="No synchronization runs yet"
                  description="Trigger a manual synchronization run on the Synchronization page."
                />
              ) : (
                <TableWrap>
                  <table className="table">
                    <thead>
                      <tr>
                        <th>Resource &amp; Mode</th>
                        <th>Status</th>
                        <th>Processed</th>
                        <th>Completed</th>
                      </tr>
                    </thead>
                    <tbody>
                      {connSyncRuns.slice(0, 5).map((r) => (
                        <tr key={r.id}>
                          <td className="mono">
                            {r.external_resource} ({r.mode})
                          </td>
                          <td>
                            <StatusBadge tone={statusTone(r.status)} dot>
                              {r.status}
                            </StatusBadge>
                          </td>
                          <td className="mono">
                            {r.events_processed} ok / {r.events_dead_lettered} failed
                          </td>
                          <td className="cell-muted">
                            {r.completed_at
                              ? new Date(r.completed_at).toLocaleString()
                              : "In progress"}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </TableWrap>
              )}
            </SectionCard>

            <CollapsiblePanel
              title="Advanced settings"
              subtitle="Integration definitions, OpenAPI import, and manual test execution."
              badge={<StatusBadge tone="neutral">For Administrators</StatusBadge>}
              defaultOpen={false}
            >
            <SectionCard
              title="Integration Definitions"
              count={definitions.length}
              subtitle="Versioned declarative endpoint, pagination, timeout, and rate-limit rules for outbound calls."
              actions={
                canAdmin ? (
                  <Button
                    variant="secondary"
                    size="sm"
                    loading={generatingDef}
                    onClick={handleGenerateDefaultDefinition}
                  >
                    Generate &amp; Activate Adapter Definition
                  </Button>
                ) : undefined
              }
            >
              {definitions.length === 0 ? (
                <EmptyState
                  title="No integration definitions configured"
                  description="Expand New Integration Definition or Import OpenAPI 3.x below to define and activate endpoint operations."
                />
              ) : (
                <TableWrap>
                  <table className="table">
                    <thead>
                      <tr>
                        <th>Version</th>
                        <th>Status</th>
                        <th>Validation</th>
                        <th>Operations</th>
                        <th>Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {definitions.map((d) => (
                        <tr key={d.id}>
                          <td className="mono cell-primary">v{d.version}</td>
                          <td>
                            <StatusBadge tone={statusTone(d.status)} dot>
                              {d.status}
                            </StatusBadge>
                          </td>
                          <td>
                            {d.is_validated ? (
                              <StatusBadge tone="ok">validated</StatusBadge>
                            ) : (
                              <StatusBadge tone="danger">
                                invalid ({d.validation_errors.join("; ")})
                              </StatusBadge>
                            )}
                          </td>
                          <td className="mono cell-wrap">
                            {d.resources
                              .map((r) => `${r.method} ${r.name}`)
                              .join(", ")}
                          </td>
                          <td>
                            {d.status !== "active" && d.is_validated ? (
                              <Button
                                size="sm"
                                loading={activatingDefId === d.id}
                                onClick={() => handleActivate(d.id)}
                              >
                                Activate
                              </Button>
                            ) : (
                              <span className="cell-muted">
                                {d.status === "active"
                                  ? "Current active"
                                  : "Fix validation errors"}
                              </span>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </TableWrap>
              )}
            </SectionCard>

            {activeDef && (
              <SectionCard
                title={`Execute Test Operation (Active v${activeDef.version})`}
                subtitle="Run a live operation through the outbound integration engine with retry, rate-limit, and pagination handling."
              >
                <form onSubmit={handleExecute} className="stack">
                  <div className="grid grid-3" style={{ alignItems: "end" }}>
                    <div className="field">
                      <label className="label" htmlFor="exec-resource">
                        Resource Operation
                      </label>
                      <select
                        id="exec-resource"
                        className="select mono"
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
                    <div className="field">
                      <label className="label" htmlFor="exec-record-id">
                        Record ID (for get / associations)
                      </label>
                      <input
                        id="exec-record-id"
                        className="input mono"
                        placeholder="Optional record_id"
                        value={execRecordId}
                        onChange={(e) => setExecRecordId(e.target.value)}
                      />
                    </div>
                    <div className="field">
                      <label className="label" htmlFor="exec-limit">
                        Page Limit
                      </label>
                      <input
                        id="exec-limit"
                        className="input mono"
                        placeholder="1"
                        value={execLimit}
                        onChange={(e) => setExecLimit(e.target.value)}
                      />
                    </div>
                  </div>
                  <div
                    className="row"
                    style={{ justifyContent: "space-between", paddingTop: 4 }}
                  >
                    <label className="checkbox-row">
                      <input
                        type="checkbox"
                        checked={execPaginate}
                        onChange={(e) => setExecPaginate(e.target.checked)}
                      />
                      Paginate all pages
                    </label>
                    {canOperate && (
                      <Button type="submit" loading={executingOp}>
                        Execute via Integration Engine
                      </Button>
                    )}
                  </div>
                </form>
                {execResult && (
                  <div style={{ marginTop: 16 }}>
                    <div className="row" style={{ marginBottom: 8 }}>
                      <StatusBadge
                        tone={
                          execResult.status_code >= 200 &&
                          execResult.status_code < 300
                            ? "ok"
                            : "warn"
                        }
                      >
                        HTTP {execResult.status_code}
                      </StatusBadge>
                      <span className="mono cell-muted">
                        pages: {execResult.pages_fetched} &middot; corr:{" "}
                        {execResult.correlation_id}
                      </span>
                    </div>
                    <pre className="code-block mono">
                      {JSON.stringify(
                        execResult.items ?? execResult.data,
                        null,
                        2
                      )}
                    </pre>
                  </div>
                )}
              </SectionCard>
            )}

            <SectionCard
              title="Discovered Resource Capabilities"
              count={capabilities.length}
              subtitle="Live or explicit capabilities, supported read operations, and unsupported operations."
              actions={
                <Link href="/discovery" className="btn btn-secondary btn-sm">
                  Open Capability Discovery
                </Link>
              }
            >
              {capabilities.length === 0 ? (
                <EmptyState
                  title="No capabilities discovered yet"
                  description="Open Capability Discovery to inspect provider properties and supported operations."
                />
              ) : (
                <TableWrap>
                  <table className="table">
                    <thead>
                      <tr>
                        <th>Resource</th>
                        <th>Source</th>
                        <th>Supported Ops</th>
                        <th>Unsupported Ops</th>
                        <th>Fields</th>
                      </tr>
                    </thead>
                    <tbody>
                      {capabilities.map((cap) => (
                        <tr key={cap.id}>
                          <td className="mono cell-primary">
                            {cap.resource_name}
                          </td>
                          <td>
                            <StatusBadge
                              tone={cap.metadata_available ? "ok" : "warn"}
                            >
                              {cap.discovery_source}
                            </StatusBadge>
                          </td>
                          <td>
                            <div className="row" style={{ gap: 4 }}>
                              {cap.supported_operations.length > 0 ? (
                                cap.supported_operations.map((op) => (
                                  <StatusBadge key={op} tone="ok">
                                    {op}
                                  </StatusBadge>
                                ))
                              ) : (
                                <span className="cell-muted">None</span>
                              )}
                            </div>
                          </td>
                          <td>
                            <div className="row" style={{ gap: 4 }}>
                              {cap.unsupported_operations.map((op) => (
                                <StatusBadge key={op} tone="danger">
                                  {op}
                                </StatusBadge>
                              ))}
                            </div>
                          </td>
                          <td className="mono cell-muted">
                            {cap.fields.length} fields
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </TableWrap>
              )}
            </SectionCard>

            {canAdmin && (
              <>
                <CollapsiblePanel
                  title="New Integration Definition (JSON)"
              subtitle="Create and validate a new versioned integration definition payload."
              badge={<StatusBadge tone="neutral">Advanced JSON</StatusBadge>}
              defaultOpen={false}
            >
              <form onSubmit={handleCreateDefinition} className="stack">
                <div className="field">
                  <label className="label" htmlFor="def-json">
                    Integration Definition JSON
                  </label>
                  <textarea
                    id="def-json"
                    className="textarea mono"
                    rows={12}
                    value={defJson}
                    onChange={(e) => setDefJson(e.target.value)}
                  />
                </div>
                <div className="form-footer">
                  <Button type="submit" loading={savingDef}>
                    Save &amp; Validate Definition
                  </Button>
                </div>
              </form>
            </CollapsiblePanel>

            <CollapsiblePanel
              title="Import OpenAPI 3.x Specification (YAML / JSON)"
              subtitle="Generate a validated integration definition directly from an OpenAPI 3.x document."
              badge={<StatusBadge tone="neutral">Advanced Import</StatusBadge>}
              defaultOpen={false}
            >
              <form onSubmit={handleImportOpenApi} className="stack">
                <div className="field">
                  <label className="label" htmlFor="openapi-spec">
                    OpenAPI 3.x Spec Content
                  </label>
                  <textarea
                    id="openapi-spec"
                    className="textarea mono"
                    rows={12}
                    placeholder="Paste OpenAPI 3.x YAML or JSON here..."
                    value={openapiSpec}
                    onChange={(e) => setOpenapiSpec(e.target.value)}
                  />
                </div>
                <div className="form-footer">
                  <Button
                    type="submit"
                    loading={importingOpenApi}
                    disabled={!openapiSpec.trim()}
                  >
                    Validate &amp; Import OpenAPI
                  </Button>
                </div>
              </form>
            </CollapsiblePanel>
              </>
            )}
            </CollapsiblePanel>
          </>
        )
      )}

      <ConfirmDialog
        open={confirmRevoke}
        title="Revoke credentials &amp; disconnect?"
        description="This revokes the active encrypted credential version so RCH stops calling this provider. Existing canonical business records and audit history are preserved."
        confirmLabel="Revoke Credentials"
        confirmTone="danger"
        loading={revokingCred}
        onCancel={() => setConfirmRevoke(false)}
        onConfirm={handleRevokeCredential}
      />
    </div>
  );
}
