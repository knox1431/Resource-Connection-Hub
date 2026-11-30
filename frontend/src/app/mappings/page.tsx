"use client";

import React, { useEffect, useState } from "react";
import {
  ConnectionItem,
  FieldMappingItem,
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
  statusTone,
} from "@/components/ui";
import {
  getActiveRole,
  isAdminRole,
  isApproverRole,
  isOperatorRole,
} from "@/lib/rbac";

interface DryRunResult {
  valid?: boolean;
  canonical_output?: Record<string, unknown>;
  errors?: string[];
  unknown_source_fields?: string[];
  [key: string]: unknown;
}

export default function FieldMappingPage() {
  const [connections, setConnections] = useState<ConnectionItem[]>([]);
  const [mappings, setMappings] = useState<FieldMappingItem[]>([]);
  const [connectionId, setConnectionId] = useState("");
  const [externalResource, setExternalResource] = useState("customers");
  const [canonicalEntity, setCanonicalEntity] = useState("customer");
  const [origin, setOrigin] = useState<"manual" | "assisted_suggestion">(
    "manual"
  );
  const [rulesJson, setRulesJson] = useState(
    JSON.stringify(
      [
        {
          source_field: "ext_id",
          target_field: "customer_code",
          transform: "trim",
        },
        {
          source_field: "company_name",
          target_field: "name",
          transform: "trim",
        },
        {
          source_field: "contact_email",
          target_field: "email",
          transform: "lower",
        },
        {
          source_field: "currency_code",
          target_field: "currency",
          default_value: "USD",
          transform: "upper",
        },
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
  const [testResult, setTestResult] = useState<DryRunResult | null>(null);
  const [testedMappingLabel, setTestedMappingLabel] = useState<string | null>(
    null
  );
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [suggesting, setSuggesting] = useState(false);
  const [creating, setCreating] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);

  async function loadAll() {
    setLoading(true);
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
      setError(
        err instanceof RchApiError ? err.message : "Failed to load mappings."
      );
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadAll();
  }, []);

  async function handleSuggest() {
    if (!connectionId) return;
    setError(null);
    setNotice(null);
    setSuggesting(true);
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
      setError(
        err instanceof RchApiError ? err.message : "Suggestion failed."
      );
    } finally {
      setSuggesting(false);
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
    setCreating(true);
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
      setError(
        err instanceof RchApiError ? err.message : "Failed to save mapping."
      );
    } finally {
      setCreating(false);
    }
  }

  async function handleAction(
    mappingId: string,
    action: "review" | "activate" | "deactivate"
  ) {
    setError(null);
    setNotice(null);
    const key = `${mappingId}:${action}`;
    setBusyAction(key);
    try {
      const res = await apiRequest<FieldMappingItem>(
        `/api/v1/mappings/${mappingId}/${action}`,
        {
          method: "POST",
          body: action === "review" ? { notes: "Reviewed in UI" } : undefined,
        }
      );
      setNotice(
        `Mapping v${res.version}: ${action} succeeded (status=${res.status}).`
      );
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
          : `Failed to ${action} mapping.`
      );
    } finally {
      setBusyAction(null);
    }
  }

  async function handleDryRun(mapping: FieldMappingItem) {
    setError(null);
    setTestResult(null);
    let parsedSample: unknown;
    try {
      parsedSample = JSON.parse(samplePayloadJson);
    } catch {
      setError("Sample payload JSON is invalid.");
      return;
    }
    const key = `${mapping.id}:test`;
    setBusyAction(key);
    try {
      const res = await apiRequest<DryRunResult>(
        `/api/v1/mappings/${mapping.id}/test`,
        {
          method: "POST",
          body: { sample_payload: parsedSample },
        }
      );
      setTestResult(res);
      setTestedMappingLabel(
        `${mapping.external_resource} → ${mapping.canonical_entity_type} (v${mapping.version})`
      );
    } catch (err) {
      setError(
        err instanceof RchApiError ? err.message : "Dry-run test failed."
      );
    } finally {
      setBusyAction(null);
    }
  }

  const role = getActiveRole();
  const canOperate = isOperatorRole(role);
  const canApprove = isApproverRole(role);
  const canAdmin = isAdminRole(role);

  return (
    <div>
      <PageHeader
        eyebrow="Operations"
        title="Field Mapping"
        subtitle="Match fields from your connected systems to your RCH business records."
        actions={
          <Button variant="secondary" loading={loading} onClick={loadAll}>
            Refresh
          </Button>
        }
      />

      {error && (
        <AlertBanner
          tone="error"
          title="Mapping error"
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
        title="Field Mapping Versions"
        count={mappings.length}
        subtitle="Dry-run any mapping against the sample payload below, approve required reviews, and activate validated versions."
      >
        {loading && mappings.length === 0 ? (
          <LoadingState label="Loading field mappings..." />
        ) : mappings.length === 0 ? (
          <EmptyState
            title="No field mappings created yet"
            description="Configure a source-to-canonical mapping version below, or generate assisted suggestions from discovered schemas."
          />
        ) : (
          <TableWrap>
            <table className="table">
              <thead>
                <tr>
                  <th>Source &rarr; Canonical</th>
                  <th>Origin &amp; Impact</th>
                  <th>Validation &amp; Review</th>
                  <th>Status</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {mappings.map((m) => (
                  <tr key={m.id}>
                    <td>
                      <div className="mono cell-primary">
                        {m.external_resource} &rarr; {m.canonical_entity_type}
                      </div>
                      <div className="mono cell-muted" style={{ marginTop: 2 }}>
                        version v{m.version} &middot; {m.rules.length} rule
                        {m.rules.length === 1 ? "" : "s"}
                      </div>
                    </td>
                    <td>
                      <div className="row" style={{ gap: 4 }}>
                        <StatusBadge
                          tone={
                            m.origin === "assisted_suggestion"
                              ? "info"
                              : "neutral"
                          }
                        >
                          {m.origin}
                        </StatusBadge>
                        {m.is_high_impact && (
                          <StatusBadge tone="warn">HIGH IMPACT</StatusBadge>
                        )}
                      </div>
                    </td>
                    <td className="cell-wrap">
                      <div className="row" style={{ gap: 4 }}>
                        {m.is_valid ? (
                          <StatusBadge tone="ok">valid</StatusBadge>
                        ) : (
                          <StatusBadge tone="danger">
                            invalid: {m.validation_errors.join("; ")}
                          </StatusBadge>
                        )}
                        {m.requires_review && (
                          <StatusBadge
                            tone={m.reviewed_by_user_id ? "ok" : "warn"}
                          >
                            {m.reviewed_by_user_id
                              ? "reviewed"
                              : "review required"}
                          </StatusBadge>
                        )}
                      </div>
                    </td>
                    <td>
                      <StatusBadge tone={statusTone(m.status)} dot>
                        {m.status}
                      </StatusBadge>
                    </td>
                    <td>
                      <div className="row" style={{ gap: 6 }}>
                        {canOperate && (
                          <Button
                            variant="secondary"
                            size="sm"
                            loading={busyAction === `${m.id}:test`}
                            onClick={() => handleDryRun(m)}
                          >
                            Test Dry-Run
                          </Button>
                        )}
                        {canApprove &&
                          m.requires_review &&
                          !m.reviewed_by_user_id &&
                          m.is_valid && (
                            <Button
                              variant="secondary"
                              size="sm"
                              loading={busyAction === `${m.id}:review`}
                              onClick={() => handleAction(m.id, "review")}
                            >
                              Approve Review
                            </Button>
                          )}
                        {canAdmin && m.status !== "active" && m.is_valid && (
                          <Button
                            size="sm"
                            loading={busyAction === `${m.id}:activate`}
                            onClick={() => handleAction(m.id, "activate")}
                          >
                            Activate
                          </Button>
                        )}
                        {canAdmin && m.status === "active" && (
                          <Button
                            variant="secondary"
                            size="sm"
                            loading={busyAction === `${m.id}:deactivate`}
                            onClick={() => handleAction(m.id, "deactivate")}
                          >
                            Deactivate
                          </Button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        )}
      </SectionCard>

      <div className="grid grid-2">
        <section className="card" style={{ marginBottom: 0 }}>
          <div className="card-header">
            <div>
              <h2 className="section-title">Create Mapping Version</h2>
              <p className="section-subtitle">
                Define explicit source-to-target transformation rules or
                generate suggestions from discovered metadata.
              </p>
            </div>
            <StatusBadge
              tone={origin === "assisted_suggestion" ? "info" : "neutral"}
            >
              {origin}
            </StatusBadge>
          </div>

          <form onSubmit={handleCreateMapping} className="stack">
            <div className="field">
              <label className="label" htmlFor="map-conn">
                Connection
              </label>
              <select
                id="map-conn"
                className="select"
                value={connectionId}
                onChange={(e) => setConnectionId(e.target.value)}
              >
                {connections.length === 0 ? (
                  <option value="">No connections available</option>
                ) : (
                  connections.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name}
                    </option>
                  ))
                )}
              </select>
            </div>

            <div className="grid grid-2">
              <div className="field">
                <label className="label" htmlFor="map-resource">
                  External Resource
                </label>
                <input
                  id="map-resource"
                  className="input mono"
                  value={externalResource}
                  onChange={(e) => setExternalResource(e.target.value)}
                />
              </div>
              <div className="field">
                <label className="label" htmlFor="map-entity">
                  Canonical Entity
                </label>
                <select
                  id="map-entity"
                  className="select"
                  value={canonicalEntity}
                  onChange={(e) => setCanonicalEntity(e.target.value)}
                >
                  <option value="customer">customer</option>
                  <option value="product">product</option>
                  <option value="inventory_balance">
                    inventory_balance (high impact)
                  </option>
                  <option value="sales_order">sales_order (high impact)</option>
                  <option value="vendor">vendor</option>
                  <option value="purchase_request">
                    purchase_request (high impact)
                  </option>
                </select>
              </div>
            </div>

            <div
              className="row"
              style={{
                justifyContent: "space-between",
                padding: "10px 12px",
                background: "var(--bg-surface-2)",
                border: "1px solid var(--border-subtle)",
                borderRadius: "var(--radius-md)",
              }}
            >
              <span className="cell-muted">
                Prefill rules from discovered connection metadata
              </span>
              <Button
                type="button"
                variant="secondary"
                size="sm"
                loading={suggesting}
                onClick={handleSuggest}
                disabled={!connectionId}
              >
                Generate Assisted Suggestions
              </Button>
            </div>

            <CollapsiblePanel
              title="Transformation Rules JSON"
              subtitle="Edit raw source-to-target field rules and transform functions."
              badge={<StatusBadge tone="neutral">Advanced JSON</StatusBadge>}
              defaultOpen={true}
            >
              <FormField id="map-rules" label="Rules Array" required>
                <textarea
                  id="map-rules"
                  className="textarea mono"
                  rows={10}
                  value={rulesJson}
                  onChange={(e) => {
                    setRulesJson(e.target.value);
                    setOrigin("manual");
                  }}
                />
              </FormField>
            </CollapsiblePanel>

            <div className="form-footer">
              {canOperate ? (
                <Button
                  type="submit"
                  loading={creating}
                  disabled={!connectionId}
                >
                  Save &amp; Validate Mapping Version
                </Button>
              ) : (
                <span className="cell-muted">
                  Operator role or higher required to create mapping versions.
                </span>
              )}
            </div>
          </form>
        </section>

        <section className="card" style={{ marginBottom: 0 }}>
          <div className="card-header">
            <div>
              <h2 className="section-title">Dry-Run Validation</h2>
              <p className="section-subtitle">
                Provide a sample external record, then click Test Dry-Run on any
                mapping version above.
              </p>
            </div>
          </div>

          <div className="stack">
            <div className="field">
              <label className="label" htmlFor="map-sample">
                Sample External Record JSON
              </label>
              <textarea
                id="map-sample"
                className="textarea mono"
                rows={8}
                value={samplePayloadJson}
                onChange={(e) => setSamplePayloadJson(e.target.value)}
              />
            </div>

            {testResult ? (
              <div className="stack-sm">
                <div
                  className="row"
                  style={{ justifyContent: "space-between" }}
                >
                  <span className="label">
                    Dry-Run Output
                    {testedMappingLabel ? ` — ${testedMappingLabel}` : ""}
                  </span>
                  {typeof testResult.valid === "boolean" && (
                    <StatusBadge tone={testResult.valid ? "ok" : "danger"} dot>
                      {testResult.valid ? "Passed" : "Validation Failed"}
                    </StatusBadge>
                  )}
                </div>
                {Array.isArray(testResult.errors) &&
                  testResult.errors.length > 0 && (
                    <AlertBanner
                      tone="error"
                      title="Dry-run errors"
                      message={testResult.errors.join("; ")}
                    />
                  )}
                <pre className="code-block mono">
                  {JSON.stringify(testResult, null, 2)}
                </pre>
              </div>
            ) : (
              <EmptyState
                title="No dry-run result yet"
                description="Click Test Dry-Run on any saved mapping version to inspect normalized canonical output and validation errors without writing data."
              />
            )}
          </div>
        </section>
      </div>
    </div>
  );
}
