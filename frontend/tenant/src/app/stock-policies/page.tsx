"use client";

import React, { useEffect, useState } from "react";
import {
  ConnectionItem,
  OwnershipConflictItem,
  OwnershipPolicyItem,
  RchApiError,
  apiRequest,
} from "@/lib/api";
import { getActiveRole, isAdminRole, isApproverRole } from "@/lib/rbac";
import {
  AlertBanner,
  Button,
  EmptyState,
  LoadingState,
  PageHeader,
  SectionCard,
  StatusBadge,
  TableWrap,
  statusTone,
} from "@/components/ui";

export default function StockPoliciesPage() {
  const role = getActiveRole();
  const canEditPolicies = isAdminRole(role);
  const canResolveConflicts = isApproverRole(role);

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
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [resolvingKey, setResolvingKey] = useState<string | null>(null);

  async function loadAll() {
    setLoading(true);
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
        err instanceof RchApiError
          ? err.message
          : "Failed to load stock policies."
      );
    } finally {
      setLoading(false);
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
    setSaving(true);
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
        err instanceof RchApiError
          ? err.message
          : "Failed to save ownership policy."
      );
    } finally {
      setSaving(false);
    }
  }

  async function handleResolve(
    conflictId: string,
    resolution_action: "keep_existing" | "accept_incoming"
  ) {
    setError(null);
    setNotice(null);
    const key = `${conflictId}:${resolution_action}`;
    setResolvingKey(key);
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
    } finally {
      setResolvingKey(null);
    }
  }

  return (
    <div>
      <PageHeader
        eyebrow="Operations"
        title="Source of Truth"
        subtitle="Choose which system wins when two connected apps disagree on a value."
        actions={
          <Button variant="secondary" loading={loading} onClick={loadAll}>
            Refresh
          </Button>
        }
      />

      <AlertBanner
        tone="info"
        title="Scope note: Ownership & Conflict Policies"
        message="This screen governs entity/field source-of-truth ownership and conflict resolution (including protected inventory fields like on_hand_qty). Separate inventory reorder-point / safety-stock thresholds are not configured here."
      />

      {error && (
        <AlertBanner
          tone="error"
          title="Policy operation failed"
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

      <div className="grid grid-2" style={{ marginBottom: 20 }}>
        <section className="card" style={{ marginBottom: 0 }}>
          <div className="card-header">
            <div>
              <h2 className="section-title">
                Configure Ownership / Source-of-Truth Policy
              </h2>
              <p className="section-subtitle">
                Assign an authoritative system or explicit resolution rule for
                any canonical entity or field.
              </p>
            </div>
          </div>

          <form onSubmit={handleSavePolicy} className="stack">
            <div className="field">
              <label className="label" htmlFor="pol-entity">
                Canonical Entity
              </label>
              <select
                id="pol-entity"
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

            <div className="field">
              <label className="label" htmlFor="pol-field">
                Field Name
              </label>
              <input
                id="pol-field"
                className="input mono"
                value={fieldName}
                onChange={(e) => setFieldName(e.target.value)}
              />
              <span className="field-hint">
                Specify a field name (e.g. on_hand_qty) or * for the entity
                default.
              </span>
            </div>

            <div className="field">
              <label className="label" htmlFor="pol-strategy">
                Resolution Strategy
              </label>
              <select
                id="pol-strategy"
                className="select mono"
                value={strategy}
                onChange={(e) => setStrategy(e.target.value)}
              >
                <option value="authoritative_source">
                  authoritative_source
                </option>
                <option value="source_priority">source_priority</option>
                <option value="manual_review">manual_review</option>
                <option value="safe_lww">safe_lww</option>
                <option value="explicit_merge">explicit_merge</option>
              </select>
            </div>

            {(strategy === "authoritative_source" ||
              strategy === "source_priority") && (
              <div className="field">
                <label className="label" htmlFor="pol-conn">
                  Authoritative / Primary Connection
                </label>
                <select
                  id="pol-conn"
                  className="select"
                  value={authConnId}
                  onChange={(e) => setAuthConnId(e.target.value)}
                >
                  {connections.length === 0 ? (
                    <option value="">No connections configured</option>
                  ) : (
                    connections.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.name}
                      </option>
                    ))
                  )}
                </select>
              </div>
            )}

            {strategy === "explicit_merge" && (
              <div className="field">
                <label className="label" htmlFor="pol-merge">
                  Merge Rule
                </label>
                <select
                  id="pol-merge"
                  className="select mono"
                  value={mergeRule}
                  onChange={(e) => setMergeRule(e.target.value)}
                >
                  <option value="keep_existing">keep_existing</option>
                  <option value="prefer_non_null">prefer_non_null</option>
                  <option value="max_numeric">max_numeric</option>
                </select>
              </div>
            )}

            <div className="form-footer">
              {canEditPolicies ? (
                <Button type="submit" loading={saving}>
                  Save Ownership Policy
                </Button>
              ) : (
                <span className="cell-muted">
                  Requires Admin or Owner role to modify ownership policies.
                </span>
              )}
            </div>
          </form>
        </section>

        <section className="card" style={{ marginBottom: 0 }}>
          <div className="card-header">
            <div>
              <h2 className="section-title">
                Active Ownership Policies
                <span className="count-pill">{policies.length}</span>
              </h2>
              <p className="section-subtitle">
                Evaluated during synchronization before writing canonical
                updates.
              </p>
            </div>
          </div>

          {loading && policies.length === 0 ? (
            <LoadingState label="Loading ownership policies..." />
          ) : policies.length === 0 ? (
            <EmptyState
              title="No ownership policies configured"
              description="Save a policy on the left to define authoritative sources and silent-overwrite protection for canonical fields."
            />
          ) : (
            <TableWrap>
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
                      <td className="mono cell-primary">
                        {p.entity_type}.{p.field_name}
                      </td>
                      <td className="mono">{p.strategy}</td>
                      <td>
                        <StatusBadge
                          tone={p.block_silent_overwrite ? "ok" : "warn"}
                          dot
                        >
                          {p.block_silent_overwrite ? "blocked" : "allowed"}
                        </StatusBadge>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableWrap>
          )}
        </section>
      </div>

      <SectionCard
        title="Source-of-Truth Conflict Queue"
        count={conflicts.length}
        subtitle="Conflicts raised when incoming updates cannot silently overwrite protected fields."
      >
        {loading && conflicts.length === 0 ? (
          <LoadingState label="Loading conflict queue..." />
        ) : conflicts.length === 0 ? (
          <EmptyState
            title="No ownership conflicts recorded"
            description="When multiple connected systems disagree on a protected field, conflicts will appear here for explicit operator resolution."
          />
        ) : (
          <TableWrap>
            <table className="table">
              <thead>
                <tr>
                  <th>Entity &amp; Field</th>
                  <th>Existing vs Incoming</th>
                  <th>Reason</th>
                  <th>Status</th>
                  <th>Resolution</th>
                </tr>
              </thead>
              <tbody>
                {conflicts.map((cf) => (
                  <tr key={cf.id}>
                    <td className="mono cell-primary cell-wrap">
                      {cf.entity_type}:{cf.entity_id}.{cf.field_name}
                    </td>
                    <td className="mono cell-wrap">
                      <div>
                        <span className="cell-muted">Existing: </span>
                        <span className="cell-primary">
                          {JSON.stringify(cf.existing_value)}
                        </span>
                      </div>
                      <div style={{ marginTop: 2 }}>
                        <span className="cell-muted">Incoming: </span>
                        <span style={{ color: "var(--info)" }}>
                          {JSON.stringify(cf.incoming_value)}
                        </span>
                      </div>
                    </td>
                    <td className="cell-muted cell-wrap">{cf.reason}</td>
                    <td>
                      <StatusBadge tone={statusTone(cf.status)} dot>
                        {cf.status}
                      </StatusBadge>
                    </td>
                    <td>
                      {cf.status === "open" ? (
                        canResolveConflicts ? (
                          <div className="row" style={{ gap: 6 }}>
                            <Button
                              variant="secondary"
                              size="sm"
                              loading={
                                resolvingKey === `${cf.id}:keep_existing`
                              }
                              onClick={() =>
                                handleResolve(cf.id, "keep_existing")
                              }
                            >
                              Keep Existing
                            </Button>
                            <Button
                              size="sm"
                              loading={
                                resolvingKey === `${cf.id}:accept_incoming`
                              }
                              onClick={() =>
                                handleResolve(cf.id, "accept_incoming")
                              }
                            >
                              Accept Incoming
                            </Button>
                          </div>
                        ) : (
                          <span className="cell-muted">
                            Requires Approver, Admin, or Owner role
                          </span>
                        )
                      ) : (
                        <span className="mono cell-muted">
                          {cf.resolution_action} (
                          {JSON.stringify(cf.resolved_value)})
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
    </div>
  );
}
