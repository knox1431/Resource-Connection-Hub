"use client";

import React, { useEffect, useState } from "react";
import {
  ConnectionItem,
  DiscoveredCapabilityItem,
  RchApiError,
  apiRequest,
} from "@/lib/api";
import {
  AlertBanner,
  Button,
  CollapsiblePanel,
  EmptyState,
  FormField,
  LoadingState,
  PageHeader,
  SectionCard,
  StatusBadge,
  TableWrap,
} from "@/components/ui";
import { getActiveRole, isOperatorRole } from "@/lib/rbac";

const EXPLICIT_TEMPLATE = [
  {
    resource_name: "customers",
    endpoint_path: "/api/customers",
    fields: [
      { name: "ext_id", type: "string", required: true, read_only: true },
      { name: "company_name", type: "string", required: true, read_only: false },
      {
        name: "contact_email",
        type: "email",
        required: false,
        read_only: false,
      },
    ],
    relationships: [],
    supported_operations: ["read", "list", "create"],
  },
];

export default function CapabilityDiscoveryPage() {
  const [connections, setConnections] = useState<ConnectionItem[]>([]);
  const [selectedConnId, setSelectedConnId] = useState("");
  const [metadataPath, setMetadataPath] = useState("/meta/schema");
  const [capabilities, setCapabilities] = useState<DiscoveredCapabilityItem[]>(
    []
  );
  const [explicitJson, setExplicitJson] = useState(
    JSON.stringify(EXPLICIT_TEMPLATE, null, 2)
  );
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [discovering, setDiscovering] = useState(false);
  const [savingExplicit, setSavingExplicit] = useState(false);

  async function loadConnections() {
    setLoading(true);
    try {
      const conns = await apiRequest<ConnectionItem[]>("/api/v1/connections");
      setConnections(conns);
      if (conns.length > 0 && !selectedConnId) {
        setSelectedConnId(conns[0].id);
      } else if (conns.length === 0) {
        setLoading(false);
      }
    } catch (err) {
      setError(
        err instanceof RchApiError ? err.message : "Failed to load connections."
      );
      setLoading(false);
    }
  }

  async function loadCapabilities(connId: string) {
    if (!connId) return;
    setLoading(true);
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
    } finally {
      setLoading(false);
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
    setDiscovering(true);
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
    } finally {
      setDiscovering(false);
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
    setSavingExplicit(true);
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
    } finally {
      setSavingExplicit(false);
    }
  }

  const canOperate = isOperatorRole(getActiveRole());
  const selectedConn = connections.find((c) => c.id === selectedConnId);

  return (
    <div>
      <PageHeader
        eyebrow="Connected Apps"
        title="Available Features"
        subtitle="See what records each connected system can read or update."
        actions={
          selectedConnId && (
            <Button
              variant="secondary"
              loading={loading}
              onClick={() => loadCapabilities(selectedConnId)}
            >
              Refresh
            </Button>
          )
        }
      />

      {error && (
        <AlertBanner
          tone="error"
          title="Discovery error"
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
        title="Live Metadata Discovery"
        subtitle="Select an integration connection and query its metadata endpoint."
      >
        {connections.length === 0 && !loading ? (
          <EmptyState
            title="No connections available"
            description="Create a connection on the Connections screen before running capability discovery."
          />
        ) : (
          <form onSubmit={handleRunDiscovery} className="stack">
            <div className="grid grid-2">
              <div className="field">
                <label className="label" htmlFor="disc-conn">
                  Integration Connection
                </label>
                <select
                  id="disc-conn"
                  className="select"
                  value={selectedConnId}
                  onChange={(e) => setSelectedConnId(e.target.value)}
                >
                  {connections.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name}
                      {c.is_test_provider ? " [TEST PROVIDER]" : ""}
                    </option>
                  ))}
                </select>
                {selectedConn?.is_test_provider && (
                  <span className="field-hint">
                    Selected connection targets the non-production local test
                    provider.
                  </span>
                )}
              </div>
              <div className="field">
                <label className="label" htmlFor="disc-path">
                  Metadata Endpoint Path
                </label>
                <input
                  id="disc-path"
                  className="input mono"
                  value={metadataPath}
                  onChange={(e) => setMetadataPath(e.target.value)}
                />
                <span className="field-hint">
                  Relative path queried against the connection&apos;s base URL.
                </span>
              </div>
            </div>
            <div className="form-footer">
              {canOperate ? (
                <Button
                  type="submit"
                  loading={discovering}
                  disabled={!selectedConnId}
                >
                  Run Live Discovery
                </Button>
              ) : (
                <span className="cell-muted">
                  Operator role or higher required to run live discovery.
                </span>
              )}
            </div>
          </form>
        )}
      </SectionCard>

      <SectionCard
        title="Discovered & Configured Resources"
        count={capabilities.length}
        subtitle="Explicit separation of supported and unsupported operations for downstream mapping and workflow safety."
      >
        {loading && capabilities.length === 0 ? (
          <LoadingState label="Loading recorded capabilities..." />
        ) : capabilities.length === 0 ? (
          <EmptyState
            title="No capabilities recorded for this connection"
            description="Run Live Discovery above to introspect provider metadata, or expand Explicit Resource Definitions below if the provider does not expose a metadata schema."
          />
        ) : (
          <TableWrap>
            <table className="table">
              <thead>
                <tr>
                  <th>Resource &amp; Source</th>
                  <th>Supported Ops</th>
                  <th>Unsupported Ops</th>
                  <th>Fields &amp; Types</th>
                  <th>Relationships</th>
                </tr>
              </thead>
              <tbody>
                {capabilities.map((cap) => (
                  <tr key={cap.id}>
                    <td>
                      <div className="mono cell-primary">
                        {cap.resource_name}
                      </div>
                      <div
                        className="mono cell-muted"
                        style={{ marginTop: 2, marginBottom: 6 }}
                      >
                        {cap.endpoint_path || "No endpoint path"}
                      </div>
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
                        {cap.unsupported_operations.length > 0 ? (
                          cap.unsupported_operations.map((op) => (
                            <StatusBadge key={op} tone="danger">
                              {op}
                            </StatusBadge>
                          ))
                        ) : (
                          <span className="cell-muted">None</span>
                        )}
                      </div>
                    </td>
                    <td>
                      <div className="stack-sm mono" style={{ gap: 3 }}>
                        {cap.fields.map((f) => (
                          <div key={f.name} style={{ fontSize: 12 }}>
                            <span className="cell-primary">{f.name}</span>
                            <span className="cell-muted">: {f.type}</span>
                            {f.required && (
                              <span
                                style={{
                                  color: "var(--warn)",
                                  marginLeft: 4,
                                }}
                                title="Required field"
                              >
                                *
                              </span>
                            )}
                            {f.read_only && (
                              <span
                                className="cell-muted"
                                style={{ marginLeft: 4 }}
                              >
                                [ro]
                              </span>
                            )}
                          </div>
                        ))}
                      </div>
                    </td>
                    <td className="mono cell-wrap">
                      {cap.relationships.length > 0 ? (
                        <div className="stack-sm" style={{ gap: 3 }}>
                          {cap.relationships.map((r) => (
                            <div key={`${r.field}-${r.target_resource}`}>
                              {r.field} &rarr; {r.target_resource}
                            </div>
                          ))}
                        </div>
                      ) : (
                        <span className="cell-muted">None</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        )}
      </SectionCard>

      {canOperate && (
        <CollapsiblePanel
          title="Explicit Resource Definitions (Fallback)"
          subtitle="Manually declare resources, fields, and supported operations when a provider does not expose live metadata discovery."
          badge={<StatusBadge tone="neutral">Fallback JSON</StatusBadge>}
          defaultOpen={false}
        >
        <form onSubmit={handleSaveExplicit} className="stack">
          <div className="field">
            <label className="label" htmlFor="explicit-json">
              Resource Definitions JSON Array
            </label>
            <textarea
              id="explicit-json"
              className="textarea mono"
              rows={10}
              value={explicitJson}
              onChange={(e) => setExplicitJson(e.target.value)}
            />
          </div>
          <div className="form-footer">
            <Button
              type="submit"
              variant="secondary"
              loading={savingExplicit}
              disabled={!selectedConnId}
            >
              Save Explicit Resource Definitions
            </Button>
          </div>
        </form>
        </CollapsiblePanel>
      )}
    </div>
  );
}
