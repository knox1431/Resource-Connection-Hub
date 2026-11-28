"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import {
  ConnectionItem,
  ConnectorManifestItem,
  RchApiError,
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
  TableWrap,
  statusTone,
} from "@/components/ui";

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
  const [hubspotTemplate, setHubspotTemplate] = useState<Record<
    string,
    unknown
  > | null>(null);
  const [erpnextTemplate, setErpnextTemplate] = useState<Record<
    string,
    unknown
  > | null>(null);
  const [odooTemplate, setOdooTemplate] = useState<Record<
    string,
    unknown
  > | null>(null);
  const [manifestJson, setManifestJson] = useState(
    JSON.stringify(LOCAL_TEST_PROVIDER_TEMPLATE, null, 2)
  );
  const [selectedManifestId, setSelectedManifestId] = useState("");
  const [connName, setConnName] = useState("");
  const [connAuthMethod, setConnAuthMethod] = useState("api_key");
  const [connBaseUrl, setConnBaseUrl] = useState("http://127.0.0.1:8100");
  const [odooDatabase, setOdooDatabase] = useState("");
  const [odooHostingType, setOdooHostingType] = useState("self_hosted_community");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [creatingConn, setCreatingConn] = useState(false);
  const [registeringManifest, setRegisteringManifest] = useState(false);
  const [registeringHubSpot, setRegisteringHubSpot] = useState(false);
  const [registeringErpNext, setRegisteringErpNext] = useState(false);
  const [registeringOdoo, setRegisteringOdoo] = useState(false);
  const [updatingManifestId, setUpdatingManifestId] = useState<string | null>(
    null
  );
  const [confirmDeprecate, setConfirmDeprecate] =
    useState<ConnectorManifestItem | null>(null);

  async function loadAll() {
    setLoading(true);
    setError(null);
    try {
      const [mData, cData, adaptersData] = await Promise.all([
        apiRequest<ConnectorManifestItem[]>("/api/v1/connectors"),
        apiRequest<ConnectionItem[]>("/api/v1/connections"),
        apiRequest<
          Array<{
            adapter_key: string;
            manifest_template: Record<string, unknown>;
          }>
        >("/api/v1/integrations/adapters").catch(() => []),
      ]);
      const hsAdapter = adaptersData.find(
        (a) => a.adapter_key === "hubspot-crm"
      );
      if (hsAdapter) {
        setHubspotTemplate(hsAdapter.manifest_template);
      }
      const erpAdapter = adaptersData.find(
        (a) => a.adapter_key === "erpnext-vms"
      );
      if (erpAdapter) {
        setErpnextTemplate(erpAdapter.manifest_template);
      }
      const odooAdapter = adaptersData.find(
        (a) => a.adapter_key === "odoo-ims"
      );
      if (odooAdapter) {
        setOdooTemplate(odooAdapter.manifest_template);
      }
      setManifests(mData);
      setConnections(cData);
      const activeList = mData.filter((m) => m.status === "active");
      const currentValid = activeList.find((m) => m.id === selectedManifestId);
      if (!currentValid && activeList.length > 0) {
        const active = activeList[0];
        setSelectedManifestId(active.id);
        if (active.auth_methods.length > 0) {
          setConnAuthMethod(active.auth_methods[0]);
        }
        if (active.connector_key === "hubspot-crm") {
          setConnBaseUrl("https://api.hubapi.com");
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
    setCreatingConn(true);
    try {
      const selectedManifest = manifests.find((m) => m.id === selectedManifestId);
      const extraConfig: Record<string, unknown> = {};
      if (selectedManifest?.connector_key === "odoo-ims") {
        extraConfig.database = odooDatabase.trim();
        extraConfig.hosting_type = odooHostingType;
      }
      const created = await apiRequest<ConnectionItem>("/api/v1/connections", {
        method: "POST",
        body: {
          connector_manifest_id: selectedManifestId,
          name: connName,
          auth_method: connAuthMethod,
          base_url: connBaseUrl,
          extra_config: extraConfig,
        },
      });
      setConnName("");
      setNotice(
        `Created connection "${created.name}". Open Configure to store credentials and definitions.`
      );
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
          : "Failed to create connection."
      );
    } finally {
      setCreatingConn(false);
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
      setError("Manifest JSON is invalid. Verify syntax before submitting.");
      return;
    }

    setRegisteringManifest(true);
    try {
      const created = await apiRequest<ConnectorManifestItem>(
        "/api/v1/connectors",
        {
          method: "POST",
          body: parsed,
        }
      );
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
    } finally {
      setRegisteringManifest(false);
    }
  }

  async function handleQuickRegisterHubSpot() {
    if (!hubspotTemplate) return;
    setError(null);
    setNotice(null);
    setRegisteringHubSpot(true);
    try {
      const created = await apiRequest<ConnectorManifestItem>(
        "/api/v1/connectors",
        {
          method: "POST",
          body: hubspotTemplate,
        }
      );
      setNotice(
        `Registered ${created.connector_key}@${created.connector_version}. You can now create a HubSpot CRM connection below.`
      );
      setSelectedManifestId(created.id);
      setConnAuthMethod("bearer_token");
      setConnBaseUrl("https://api.hubapi.com");
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
          : "Failed to register HubSpot CRM manifest."
      );
    } finally {
      setRegisteringHubSpot(false);
    }
  }

  async function handleQuickRegisterErpNext() {
    if (!erpnextTemplate) return;
    setError(null);
    setNotice(null);
    setRegisteringErpNext(true);
    try {
      const created = await apiRequest<ConnectorManifestItem>(
        "/api/v1/connectors",
        {
          method: "POST",
          body: erpnextTemplate,
        }
      );
      setNotice(
        `Registered ${created.connector_key}@${created.connector_version}. Enter your ERPNext instance URL below to create a connection.`
      );
      setSelectedManifestId(created.id);
      setConnAuthMethod("api_key");
      setConnBaseUrl("https://your-company.erpnext.com");
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
          : "Failed to register ERPNext VMS manifest."
      );
    } finally {
      setRegisteringErpNext(false);
    }
  }

  async function handleQuickRegisterOdoo() {
    if (!odooTemplate) return;
    setError(null);
    setNotice(null);
    setRegisteringOdoo(true);
    try {
      const created = await apiRequest<ConnectorManifestItem>(
        "/api/v1/connectors",
        {
          method: "POST",
          body: odooTemplate,
        }
      );
      setNotice(
        `Registered ${created.connector_key}@${created.connector_version}. Enter your Odoo URL and database name below to create a connection.`
      );
      setSelectedManifestId(created.id);
      setConnAuthMethod("api_key");
      setConnBaseUrl("http://localhost:8069");
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
          : "Failed to register Odoo IMS manifest."
      );
    } finally {
      setRegisteringOdoo(false);
    }
  }

  async function handleStatusChange(
    manifestId: string,
    status: "active" | "deprecated"
  ) {
    setError(null);
    setNotice(null);
    setUpdatingManifestId(manifestId);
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
      setConfirmDeprecate(null);
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? err.message
          : "Failed to update connector status."
      );
    } finally {
      setUpdatingManifestId(null);
    }
  }

  const activeManifests = manifests.filter((m) => m.status === "active");
  const activeManifest = activeManifests.find(
    (m) => m.id === selectedManifestId
  );

  return (
    <div>
      <PageHeader
        title="Connections"
        subtitle="Manage organization integration connections and registered connector capability manifests."
        actions={
          <>
            {hubspotTemplate &&
              !manifests.some((m) => m.connector_key === "hubspot-crm") && (
                <Button
                  loading={registeringHubSpot}
                  onClick={handleQuickRegisterHubSpot}
                >
                  Register HubSpot CRM
                </Button>
              )}
            {erpnextTemplate &&
              !manifests.some((m) => m.connector_key === "erpnext-vms") && (
                <Button
                  variant="secondary"
                  loading={registeringErpNext}
                  onClick={handleQuickRegisterErpNext}
                >
                  Register ERPNext VMS
                </Button>
              )}
            {odooTemplate &&
              !manifests.some((m) => m.connector_key === "odoo-ims") && (
                <Button
                  variant="secondary"
                  loading={registeringOdoo}
                  onClick={handleQuickRegisterOdoo}
                >
                  Register Odoo IMS
                </Button>
              )}
            <Button variant="secondary" loading={loading} onClick={loadAll}>
              Refresh
            </Button>
          </>
        }
      />

      {error && (
        <AlertBanner
          tone="error"
          title="Action failed"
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

      <SectionCard
        title="Integration Connections"
        count={connections.length}
        subtitle="Configured external application connections scoped to the active organization."
      >
        {loading && connections.length === 0 ? (
          <LoadingState label="Loading integration connections..." />
        ) : connections.length === 0 ? (
          <EmptyState
            title="No integration connections yet"
            description="Register or activate a connector manifest below, then create a connection to configure credentials and definitions."
          />
        ) : (
          <TableWrap>
            <table className="table">
              <thead>
                <tr>
                  <th>Connection</th>
                  <th>Base URL</th>
                  <th>Auth Method</th>
                  <th>Status</th>
                  <th>Health</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {connections.map((c) => (
                  <tr key={c.id}>
                    <td>
                      <div className="cell-primary">{c.name}</div>
                      {c.is_test_provider && (
                        <div style={{ marginTop: 4 }}>
                          <StatusBadge tone="warn">
                            TEST PROVIDER (NON-PRODUCTION)
                          </StatusBadge>
                        </div>
                      )}
                    </td>
                    <td className="mono cell-wrap">{c.base_url}</td>
                    <td className="mono">{c.auth_method}</td>
                    <td>
                      <StatusBadge tone={statusTone(c.status)} dot>
                        {c.status}
                      </StatusBadge>
                    </td>
                    <td>
                      <StatusBadge tone={statusTone(c.health_status)} dot>
                        {c.health_status}
                      </StatusBadge>
                    </td>
                    <td>
                      <Link
                        className="btn btn-secondary btn-sm"
                        href={`/connections/${c.id}`}
                      >
                        Configure
                      </Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        )}
      </SectionCard>

      {manifests.length > 0 && (
        <SectionCard
          title="Create Integration Connection"
          subtitle="Requires Admin or Owner role. Select an active connector manifest and target endpoint."
        >
          {activeManifests.length === 0 ? (
            <EmptyState
              title="No active connector manifests"
              description="Activate an existing connector manifest below or register a new manifest before creating a connection."
            />
          ) : (
            <form onSubmit={handleCreateConnection} className="stack">
              <div className="grid grid-2">
                <div className="field">
                  <label className="label" htmlFor="conn-manifest">
                    Connector Manifest
                  </label>
                  <select
                    id="conn-manifest"
                    className="select"
                    value={selectedManifestId}
                    onChange={(e) => {
                      setSelectedManifestId(e.target.value);
                      const found = activeManifests.find(
                        (m) => m.id === e.target.value
                      );
                      if (found && found.auth_methods.length > 0) {
                        setConnAuthMethod(found.auth_methods[0]);
                      }
                      if (found?.connector_key === "hubspot-crm") {
                        setConnBaseUrl("https://api.hubapi.com");
                      } else if (found?.connector_key === "erpnext-vms") {
                        setConnBaseUrl("https://your-company.erpnext.com");
                      } else if (found?.connector_key === "odoo-ims") {
                        setConnBaseUrl("http://localhost:8069");
                      } else if (found?.is_test_provider) {
                        setConnBaseUrl("http://127.0.0.1:8100");
                      }
                    }}
                  >
                    {activeManifests.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.connector_key}@{m.connector_version}
                        {m.is_test_provider ? " [TEST PROVIDER]" : ""}
                      </option>
                    ))}
                  </select>
                </div>

                <div className="field">
                  <label className="label" htmlFor="conn-name">
                    Connection Name
                  </label>
                  <input
                    id="conn-name"
                    className="input"
                    required
                    placeholder="e.g. Local Test Provider - Main"
                    value={connName}
                    onChange={(e) => setConnName(e.target.value)}
                  />
                </div>

                <div className="field">
                  <label className="label" htmlFor="conn-auth">
                    Authentication Method
                  </label>
                  <select
                    id="conn-auth"
                    className="select mono"
                    value={connAuthMethod}
                    onChange={(e) => setConnAuthMethod(e.target.value)}
                  >
                    {(activeManifest?.auth_methods || ["api_key"]).map(
                      (method) => (
                        <option key={method} value={method}>
                          {method}
                        </option>
                      )
                    )}
                  </select>
                </div>

                <div className="field">
                  <label className="label" htmlFor="conn-url">
                    API Base URL
                  </label>
                  <input
                    id="conn-url"
                    className="input mono"
                    required
                    value={connBaseUrl}
                    onChange={(e) => setConnBaseUrl(e.target.value)}
                  />
                  <span className="field-hint">
                    HTTPS is required for production providers.
                  </span>
                </div>
              </div>

              {activeManifest?.connector_key === "odoo-ims" && (
                <div className="grid grid-2">
                  <div className="field">
                    <label className="label" htmlFor="conn-odoo-db">
                      Odoo Database Name
                    </label>
                    <input
                      id="conn-odoo-db"
                      className="input mono"
                      required
                      placeholder="e.g. oswar_test"
                      value={odooDatabase}
                      onChange={(e) => setOdooDatabase(e.target.value)}
                    />
                  </div>
                  <div className="field">
                    <label className="label" htmlFor="conn-odoo-hosting">
                      Odoo Hosting Type
                    </label>
                    <select
                      id="conn-odoo-hosting"
                      className="select mono"
                      value={odooHostingType}
                      onChange={(e) => setOdooHostingType(e.target.value)}
                    >
                      <option value="self_hosted_community">self_hosted_community</option>
                      <option value="self_hosted_enterprise">self_hosted_enterprise</option>
                      <option value="odoo_sh">odoo_sh</option>
                      <option value="odoo_online_custom">odoo_online_custom</option>
                    </select>
                  </div>
                </div>
              )}

              <div className="form-footer">
                <Button type="submit" loading={creatingConn}>
                  Create Connection
                </Button>
              </div>
            </form>
          )}
        </SectionCard>
      )}

      <SectionCard
        title="Registered Connector Manifests"
        count={manifests.length}
        subtitle="Declared provider capabilities, authentication methods, pagination strategies, and lifecycle status."
      >
        {loading && manifests.length === 0 ? (
          <LoadingState label="Loading connector manifests..." />
        ) : manifests.length === 0 ? (
          <EmptyState
            title="No connector manifests registered"
            description="Expand Register Connector Manifest below to register a provider manifest or load the non-production local test provider template."
          />
        ) : (
          <TableWrap>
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
                      <div className="mono cell-primary">
                        {m.connector_key}@{m.connector_version}
                      </div>
                      <div className="cell-muted" style={{ marginTop: 2 }}>
                        {m.provider_name}
                      </div>
                      {m.is_test_provider && (
                        <div style={{ marginTop: 6 }}>
                          <StatusBadge tone="warn">
                            TEST PROVIDER (NON-PRODUCTION)
                          </StatusBadge>
                        </div>
                      )}
                    </td>
                    <td>
                      <div className="cell-primary">
                        {m.product_name} v{m.product_version}
                      </div>
                      <div
                        className="mono cell-muted cell-wrap"
                        style={{ marginTop: 4 }}
                      >
                        {m.auth_methods.join(", ")}
                      </div>
                    </td>
                    <td className="cell-wrap">
                      <div className="mono" style={{ fontSize: 12 }}>
                        {m.supported_resources.map((r) => r.name).join(", ")}
                      </div>
                      <div className="cell-muted" style={{ marginTop: 4 }}>
                        Pagination:{" "}
                        <span className="mono">
                          {m.pagination_capabilities.strategies.join(", ")}
                        </span>
                      </div>
                    </td>
                    <td>
                      <StatusBadge tone={statusTone(m.status)} dot>
                        {m.status}
                      </StatusBadge>
                    </td>
                    <td>
                      {m.status === "active" ? (
                        <Button
                          variant="secondary"
                          size="sm"
                          loading={updatingManifestId === m.id}
                          onClick={() => setConfirmDeprecate(m)}
                        >
                          Deprecate
                        </Button>
                      ) : (
                        <Button
                          variant="primary"
                          size="sm"
                          loading={updatingManifestId === m.id}
                          onClick={() => handleStatusChange(m.id, "active")}
                        >
                          Activate
                        </Button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        )}
      </SectionCard>

      <CollapsiblePanel
        title="Register Connector Manifest (Admin/Owner)"
        subtitle="Validate and register a standardized connector capability manifest JSON document."
        badge={<StatusBadge tone="neutral">Advanced JSON</StatusBadge>}
        defaultOpen={false}
      >
        <div
          className="row"
          style={{ justifyContent: "space-between", marginBottom: 12 }}
        >
          <span className="cell-muted">
            Provide a valid manifest payload or load the local test harness
            template.
          </span>
          <div className="row" style={{ gap: 8 }}>
            {hubspotTemplate && (
              <Button
                type="button"
                variant="secondary"
                size="sm"
                onClick={() =>
                  setManifestJson(JSON.stringify(hubspotTemplate, null, 2))
                }
              >
                Load HubSpot CRM Template
              </Button>
            )}
            {erpnextTemplate && (
              <Button
                type="button"
                variant="secondary"
                size="sm"
                onClick={() =>
                  setManifestJson(JSON.stringify(erpnextTemplate, null, 2))
                }
              >
                Load ERPNext VMS Template
              </Button>
            )}
            {odooTemplate && (
              <Button
                type="button"
                variant="secondary"
                size="sm"
                onClick={() =>
                  setManifestJson(JSON.stringify(odooTemplate, null, 2))
                }
              >
                Load Odoo IMS Template
              </Button>
            )}
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={() =>
                setManifestJson(
                  JSON.stringify(LOCAL_TEST_PROVIDER_TEMPLATE, null, 2)
                )
              }
            >
              Load Generic Local Test Provider Template
            </Button>
          </div>
        </div>
        <form onSubmit={handleRegisterManifest} className="stack">
          <div className="field">
            <label className="label" htmlFor="manifest-json">
              Connector Manifest JSON
            </label>
            <textarea
              id="manifest-json"
              className="textarea mono"
              rows={14}
              value={manifestJson}
              onChange={(e) => setManifestJson(e.target.value)}
            />
          </div>
          <div className="form-footer">
            <Button type="submit" loading={registeringManifest}>
              Validate &amp; Register Manifest
            </Button>
          </div>
        </form>
      </CollapsiblePanel>

      <ConfirmDialog
        open={Boolean(confirmDeprecate)}
        title="Deprecate connector manifest?"
        description={
          confirmDeprecate
            ? `Deprecating ${confirmDeprecate.connector_key}@${confirmDeprecate.connector_version} prevents new connections from selecting this version. Existing connections remain intact.`
            : ""
        }
        confirmLabel="Deprecate Manifest"
        confirmTone="danger"
        loading={
          Boolean(confirmDeprecate) &&
          updatingManifestId === confirmDeprecate?.id
        }
        onCancel={() => setConfirmDeprecate(null)}
        onConfirm={() => {
          if (confirmDeprecate) {
            handleStatusChange(confirmDeprecate.id, "deprecated");
          }
        }}
      />
    </div>
  );
}
