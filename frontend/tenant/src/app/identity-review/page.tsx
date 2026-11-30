"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  ConnectionItem,
  ExternalRecordLinkItem,
  IdentityAmbiguityItem,
  IdentityAmbiguityListResponse,
  RchApiError,
  ResolveAmbiguityResponse,
  apiRequest,
} from "@/lib/api";
import { getActiveRole, isOperatorRole } from "@/lib/rbac";
import {
  AlertBanner,
  Button,
  CollapsiblePanel,
  ConfirmDialog,
  EmptyState,
  FormField,
  LoadingState,
  PageHeader,
  SectionCard,
  StatusBadge,
  TableWrap,
  Tooltip,
  statusTone,
} from "@/components/ui";

const ENTITY_SLUG_MAP: Record<string, string> = {
  customer: "customers",
  contact: "contacts",
  product: "products",
  vendor: "vendors",
  inventory_location: "inventory-locations",
  inventory_balance: "inventory-balances",
  sales_order: "sales-orders",
  purchase_order_reference: "purchase-order-references",
  purchase_order_line: "purchase-order-lines",
  goods_receipt: "goods-receipts",
  goods_receipt_line: "goods-receipt-lines",
};

const ENTITY_LABELS: Record<string, string> = {
  customer: "Customer",
  contact: "Contact",
  product: "Product",
  vendor: "Vendor",
  inventory_location: "Location",
  inventory_balance: "Inventory",
  sales_order: "Sales Order",
  purchase_order_reference: "Purchase Order",
};

const FIELD_LABELS: Record<string, string> = {
  name: "Name",
  company_name: "Company Name",
  full_name: "Full Name",
  email: "Email",
  contact_email: "Contact Email",
  phone: "Phone",
  tax_id: "Tax ID",
  customer_code: "Customer Code",
  vendor_code: "Vendor Code",
  sku: "SKU",
  currency: "Currency",
  status: "Status",
};

const PAGE_SIZE = 20;

function friendlyEntityName(item: IdentityAmbiguityItem): string {
  const s = item.incoming_payload_summary || {};
  const val =
    s.company_name ||
    s.name ||
    s.full_name ||
    s.email ||
    s.contact_email ||
    s.sku ||
    s.vendor_code ||
    s.customer_code;
  return val ? String(val) : `${item.external_resource} #${item.external_record_id}`;
}

function friendlyIdentifier(item: IdentityAmbiguityItem): string {
  const s = item.incoming_payload_summary || {};
  const parts: string[] = [];
  if (s.email || s.contact_email) {
    parts.push(String(s.email || s.contact_email));
  }
  if (s.customer_code || s.vendor_code || s.sku) {
    parts.push(String(s.customer_code || s.vendor_code || s.sku));
  }
  if (s.phone) {
    parts.push(String(s.phone));
  }
  return parts.length > 0
    ? parts.join(" · ")
    : `${item.external_resource}:${item.external_record_id}`;
}

function formatFieldLabel(key: string): string {
  if (FIELD_LABELS[key]) return FIELD_LABELS[key];
  return key
    .replace(/_/g, " ")
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

function formatRelative(iso?: string | null): string {
  if (!iso) return "—";
  const diffSec = Math.max(
    0,
    Math.floor((Date.now() - new Date(iso).getTime()) / 1000)
  );
  if (diffSec < 60) return `${diffSec}s ago`;
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  return new Date(iso).toLocaleDateString();
}

export default function IdentityReviewPage() {
  const role = getActiveRole();
  const canOperate = isOperatorRole(role);

  const [connections, setConnections] = useState<ConnectionItem[]>([]);
  const [ambiguities, setAmbiguities] = useState<IdentityAmbiguityItem[]>([]);
  const [total, setTotal] = useState(0);
  const [counts, setCounts] = useState({
    open: 0,
    linked: 0,
    created_new: 0,
    dismissed: 0,
  });
  const [links, setLinks] = useState<ExternalRecordLinkItem[]>([]);

  // Filters
  const [statusFilter, setStatusFilter] = useState("open");
  const [entityTypeFilter, setEntityTypeFilter] = useState("");
  const [sourceFilter, setSourceFilter] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [offset, setOffset] = useState(0);

  // Selected ambiguity comparison state
  const [selected, setSelected] = useState<IdentityAmbiguityItem | null>(null);
  const [candidates, setCandidates] = useState<Array<Record<string, unknown>>>(
    []
  );
  const [loadingCandidates, setLoadingCandidates] = useState(false);

  // Resolution form state
  const [action, setAction] = useState<
    "link_existing" | "create_new" | "dismiss"
  >("link_existing");
  const [targetEntityId, setTargetEntityId] = useState("");
  const [reason, setReason] = useState("");
  const [manualSku, setManualSku] = useState("");
  const [manualVendorCode, setManualVendorCode] = useState("");
  const [confirmDismissOpen, setConfirmDismissOpen] = useState(false);

  // Manual link form state (Advanced)
  const [linkConnId, setLinkConnId] = useState("");
  const [linkEntityType, setLinkEntityType] = useState("product");
  const [linkEntityId, setLinkEntityId] = useState("");
  const [linkResource, setLinkResource] = useState("products");
  const [linkExtId, setLinkExtId] = useState("");
  const [linkReason, setLinkReason] = useState("");
  const [unlinkTarget, setUnlinkTarget] =
    useState<ExternalRecordLinkItem | null>(null);
  const [unlinkReason, setUnlinkReason] = useState("");

  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const connMap = useMemo(() => {
    const m = new Map<string, ConnectionItem>();
    for (const c of connections) m.set(c.id, c);
    return m;
  }, [connections]);

  const loadAll = useCallback(async () => {
    if (!canOperate) {
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const qs = new URLSearchParams({
        limit: String(PAGE_SIZE),
        offset: String(offset),
      });
      if (statusFilter) qs.set("status", statusFilter);
      if (entityTypeFilter) qs.set("entity_type", entityTypeFilter);

      const [
        cData,
        listData,
        openData,
        linkedData,
        createdData,
        dismissedData,
        linkData,
      ] = await Promise.all([
        apiRequest<ConnectionItem[]>("/api/v1/connections"),
        apiRequest<IdentityAmbiguityListResponse>(
          `/api/v1/identity-resolution/ambiguities?${qs.toString()}`
        ),
        apiRequest<IdentityAmbiguityListResponse>(
          "/api/v1/identity-resolution/ambiguities?status=open&limit=1"
        ),
        apiRequest<IdentityAmbiguityListResponse>(
          "/api/v1/identity-resolution/ambiguities?status=linked&limit=1"
        ),
        apiRequest<IdentityAmbiguityListResponse>(
          "/api/v1/identity-resolution/ambiguities?status=created_new&limit=1"
        ),
        apiRequest<IdentityAmbiguityListResponse>(
          "/api/v1/identity-resolution/ambiguities?status=dismissed&limit=1"
        ),
        apiRequest<ExternalRecordLinkItem[]>("/api/v1/canonical/external-links"),
      ]);

      setConnections(cData);
      if (!linkConnId && cData.length > 0) setLinkConnId(cData[0].id);
      setAmbiguities(listData.items);
      setTotal(listData.total);
      setCounts({
        open: openData.total,
        linked: linkedData.total,
        created_new: createdData.total,
        dismissed: dismissedData.total,
      });
      setLinks(linkData);
    } catch (err) {
      if (err instanceof RchApiError && err.status === 403) {
        setError(
          "Access denied: Operator, Admin, or Owner role is required to review matches."
        );
      } else {
        setError(
          err instanceof RchApiError
            ? err.message
            : "Failed to load matching records."
        );
      }
    } finally {
      setLoading(false);
    }
  }, [canOperate, entityTypeFilter, linkConnId, offset, statusFilter]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  async function selectAmbiguity(item: IdentityAmbiguityItem) {
    setSelected(item);
    setReason("");
    setManualSku(String(item.incoming_payload_summary?.sku || ""));
    setManualVendorCode(
      String(item.incoming_payload_summary?.vendor_code || "")
    );
    setTargetEntityId(item.candidate_entity_ids[0] || "");
    setAction(
      item.candidate_entity_ids.length > 0 ? "link_existing" : "create_new"
    );
    setError(null);

    const slug = ENTITY_SLUG_MAP[item.canonical_entity_type];
    if (!slug) {
      setCandidates([]);
      return;
    }
    setLoadingCandidates(true);
    try {
      const allEntities = await apiRequest<Array<Record<string, unknown>>>(
        `/api/v1/canonical/${slug}`
      );
      setCandidates(allEntities);
    } catch {
      setCandidates([]);
    } finally {
      setLoadingCandidates(false);
    }
  }

  async function executeResolve(
    overrideAction?: "link_existing" | "create_new" | "dismiss"
  ) {
    if (!selected) return;
    const act = overrideAction || action;
    if (reason.trim().length < 3) {
      setError("Please enter a short reason (at least 3 characters).");
      return;
    }
    setSubmitting(true);
    setError(null);
    setNotice(null);
    try {
      const body: Record<string, unknown> = {
        action: act,
        reason: reason.trim(),
      };
      if (act === "link_existing") {
        if (!targetEntityId.trim()) {
          setError("Select an existing RCH record to link to.");
          setSubmitting(false);
          return;
        }
        body.target_canonical_entity_id = targetEntityId.trim();
      } else if (act === "create_new") {
        if (selected.canonical_entity_type === "product" && manualSku.trim()) {
          body.sku = manualSku.trim();
        }
        if (
          selected.canonical_entity_type === "vendor" &&
          manualVendorCode.trim()
        ) {
          body.vendor_code = manualVendorCode.trim();
        }
      }
      const res = await apiRequest<ResolveAmbiguityResponse>(
        `/api/v1/identity-resolution/ambiguities/${selected.id}/resolve`,
        { method: "POST", body }
      );
      const replayedCount = res.replayed_event_ids.length;
      setNotice(
        `Decision saved for ${friendlyEntityName(selected)} (${res.ambiguity.status})` +
          (replayedCount > 0
            ? ` and ${replayedCount} pending update(s) resumed.`
            : ".")
      );
      setSelected(null);
      setConfirmDismissOpen(false);
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Decision failed.");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleManualLink(e: React.FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    setNotice(null);
    try {
      const created = await apiRequest<ExternalRecordLinkItem>(
        "/api/v1/canonical/external-links/link",
        {
          method: "POST",
          body: {
            connection_id: linkConnId,
            canonical_entity_type: linkEntityType,
            canonical_entity_id: linkEntityId.trim(),
            external_resource: linkResource.trim(),
            external_record_id: linkExtId.trim(),
            reason: linkReason.trim(),
          },
        }
      );
      setNotice(
        `Linked ${created.external_resource}:${created.external_record_id}.`
      );
      setLinkExtId("");
      setLinkReason("");
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? err.message
          : "Failed to create external link."
      );
    } finally {
      setSubmitting(false);
    }
  }

  async function handleConfirmUnlink() {
    if (!unlinkTarget) return;
    if (unlinkReason.trim().length < 3) {
      setError("Unlink reason must be at least 3 characters.");
      return;
    }
    setSubmitting(true);
    setError(null);
    setNotice(null);
    try {
      await apiRequest(
        `/api/v1/canonical/external-links/${unlinkTarget.id}?reason=${encodeURIComponent(
          unlinkReason.trim()
        )}`,
        { method: "DELETE" }
      );
      setNotice(
        `Unlinked ${unlinkTarget.external_resource}:${unlinkTarget.external_record_id}.`
      );
      setUnlinkTarget(null);
      setUnlinkReason("");
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError ? err.message : "Failed to unlink record."
      );
    } finally {
      setSubmitting(false);
    }
  }

  const filteredQueue = useMemo(() => {
    return ambiguities.filter((item) => {
      if (sourceFilter && item.connection_id !== sourceFilter) return false;
      if (searchQuery.trim()) {
        const q = searchQuery.trim().toLowerCase();
        const hay = `${friendlyEntityName(item)} ${friendlyIdentifier(item)} ${item.match_reason}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [ambiguities, searchQuery, sourceFilter]);

  const candidateMatches = useMemo(() => {
    if (!selected) return [];
    return candidates.filter((c) =>
      selected.candidate_entity_ids.includes(String(c.id))
    );
  }, [candidates, selected]);

  const activeCandidate = useMemo(() => {
    if (!selected) return null;
    return (
      candidates.find((c) => String(c.id) === targetEntityId) ||
      candidateMatches[0] ||
      null
    );
  }, [candidates, candidateMatches, selected, targetEntityId]);

  const comparisonRows = useMemo(() => {
    if (!selected) return [];
    const incoming = selected.incoming_payload_summary || {};
    const existing = activeCandidate || {};
    const skipKeys = new Set([
      "id",
      "organization_id",
      "created_at",
      "updated_at",
    ]);
    const keys = Array.from(
      new Set([...Object.keys(incoming), ...Object.keys(existing)])
    ).filter((k) => !skipKeys.has(k));

    return keys.map((key) => {
      const inVal =
        incoming[key] !== undefined && incoming[key] !== null && incoming[key] !== ""
          ? String(incoming[key])
          : null;
      const exVal =
        existing[key] !== undefined && existing[key] !== null && existing[key] !== ""
          ? String(existing[key])
          : null;

      let state: "match" | "conflict" | "missing" = "missing";
      if (inVal && exVal) {
        state =
          inVal.trim().toLowerCase() === exVal.trim().toLowerCase()
            ? "match"
            : "conflict";
      }
      return { key, label: formatFieldLabel(key), inVal, exVal, state };
    });
  }, [activeCandidate, selected]);

  if (!canOperate) {
    return (
      <div>
        <PageHeader
          eyebrow="Operations"
          title="Review Conflicts"
          subtitle="Review potential duplicate records and maintain consistent business identities across connected systems."
        />
        <AlertBanner
          tone="error"
          title="Restricted to Operators"
          message={`Your current role (${role || "unknown"}) does not have permission to review or resolve matching records. Operator, Admin, or Owner role is required.`}
        />
      </div>
    );
  }

  return (
    <div>
      <PageHeader
        eyebrow="Operations"
        title="Review Conflicts"
        subtitle="Review potential duplicate records and maintain consistent business identities across connected systems."
        actions={
          <div className="row">
            <Tooltip text="When two systems might refer to the same customer or vendor, RCH pauses saving until you confirm whether to link or separate them." />
            <Button variant="secondary" loading={loading} onClick={loadAll}>
              Refresh
            </Button>
          </div>
        }
      />

      {error && (
        <AlertBanner
          tone="error"
          title="Review error"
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

      {/* Compact Horizontal Statistics Strip */}
      <section className="context-strip" aria-label="Review queue summary">
        <div>
          <div className="context-cell-label">Open ambiguities</div>
          <div className="context-cell-val">
            <span
              className="mono"
              style={{
                color: counts.open > 0 ? "var(--warn)" : "var(--text-primary)",
              }}
            >
              {counts.open}
            </span>
          </div>
        </div>
        <div>
          <div className="context-cell-label">Linked existing</div>
          <div className="context-cell-val">
            <span className="mono" style={{ color: "var(--ok)" }}>
              {counts.linked}
            </span>
          </div>
        </div>
        <div>
          <div className="context-cell-label">Created new</div>
          <div className="context-cell-val">
            <span className="mono" style={{ color: "var(--info)" }}>
              {counts.created_new}
            </span>
          </div>
        </div>
        <div>
          <div className="context-cell-label">Dismissed</div>
          <div className="context-cell-val">
            <span className="mono" style={{ color: "var(--text-secondary)" }}>
              {counts.dismissed}
            </span>
          </div>
        </div>
      </section>

      {/* Primary Review Queue */}
      <SectionCard
        title="Review queue"
        count={filteredQueue.length}
        subtitle="Select a record to compare details side by side."
        actions={
          <div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
            <input
              className="input"
              aria-label="Search records"
              placeholder="Search name, email, or ID..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              style={{ width: 200 }}
            />
            <select
              className="select"
              aria-label="Filter by entity type"
              value={entityTypeFilter}
              onChange={(e) => {
                setOffset(0);
                setEntityTypeFilter(e.target.value);
              }}
              style={{ width: 150 }}
            >
              <option value="">All types</option>
              <option value="customer">Customers</option>
              <option value="vendor">Vendors</option>
              <option value="product">Products</option>
              <option value="contact">Contacts</option>
            </select>
            <select
              className="select"
              aria-label="Filter by status"
              value={statusFilter}
              onChange={(e) => {
                setOffset(0);
                setStatusFilter(e.target.value);
              }}
              style={{ width: 145 }}
            >
              <option value="open">Open</option>
              <option value="linked">Linked</option>
              <option value="created_new">Created</option>
              <option value="dismissed">Dismissed</option>
              <option value="">All statuses</option>
            </select>
            <select
              className="select"
              aria-label="Filter by source system"
              value={sourceFilter}
              onChange={(e) => setSourceFilter(e.target.value)}
              style={{ width: 170 }}
            >
              <option value="">All systems</option>
              {connections.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </select>
          </div>
        }
      >
        {loading ? (
          <LoadingState label="Loading review queue..." />
        ) : filteredQueue.length === 0 ? (
          statusFilter === "open" &&
          !entityTypeFilter &&
          !sourceFilter &&
          !searchQuery ? (
            <EmptyState
              title="All records are reviewed"
              description="There are no potential duplicate records requiring your attention right now. Your business records will appear here when RCH detects an identity that needs manual verification."
            />
          ) : (
            <EmptyState
              title="No matching queue items"
              description="No records match your current search or filter settings."
              action={
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => {
                    setStatusFilter("open");
                    setEntityTypeFilter("");
                    setSourceFilter("");
                    setSearchQuery("");
                    setOffset(0);
                  }}
                >
                  Clear filters
                </Button>
              }
            />
          )
        ) : (
          <>
            <TableWrap>
              <table>
                <thead>
                  <tr>
                    <th>Record</th>
                    <th>Type</th>
                    <th>Source System</th>
                    <th>Potential Matches</th>
                    <th>Status</th>
                    <th>Updated</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredQueue.map((item) => (
                    <tr key={item.id}>
                      <td>
                        <div className="cell-primary">
                          {friendlyEntityName(item)}
                        </div>
                        <div className="cell-muted">
                          {friendlyIdentifier(item)}
                        </div>
                      </td>
                      <td>
                        <StatusBadge tone="info">
                          {ENTITY_LABELS[item.canonical_entity_type] ||
                            item.canonical_entity_type}
                        </StatusBadge>
                      </td>
                      <td>
                        {connMap.get(item.connection_id)?.name ||
                          "Connected System"}
                      </td>
                      <td className="mono">
                        {item.candidate_entity_ids.length}
                      </td>
                      <td>
                        <StatusBadge tone={statusTone(item.status)} dot>
                          {item.status === "created_new"
                            ? "Created"
                            : item.status}
                        </StatusBadge>
                      </td>
                      <td className="cell-muted">
                        {formatRelative(item.updated_at || item.created_at)}
                      </td>
                      <td>
                        <Button
                          size="sm"
                          variant={
                            selected?.id === item.id ? "primary" : "secondary"
                          }
                          onClick={() => selectAmbiguity(item)}
                        >
                          {item.status === "open" ? "Review" : "Inspect"}
                        </Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableWrap>

            {total > PAGE_SIZE && (
              <div
                className="row"
                style={{ justifyContent: "space-between", marginTop: 12 }}
              >
                <span className="section-subtitle">
                  Showing {offset + 1}–
                  {Math.min(offset + ambiguities.length, total)} of {total}
                </span>
                <div className="row">
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={offset === 0}
                    onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
                  >
                    Previous
                  </Button>
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={offset + PAGE_SIZE >= total}
                    onClick={() => setOffset(offset + PAGE_SIZE)}
                  >
                    Next
                  </Button>
                </div>
              </div>
            )}
          </>
        )}
      </SectionCard>

      {/* Side-by-Side Record Comparison Workspace */}
      {selected && (
        <div style={{ marginTop: 20 }}>
          <SectionCard
            title={`Possible duplicate: ${friendlyEntityName(selected)}`}
            subtitle={`Source: ${connMap.get(selected.connection_id)?.name || "Connected System"} · Reason: ${selected.match_reason}`}
            actions={
              <Button
                size="sm"
                variant="ghost"
                onClick={() => setSelected(null)}
              >
                Close
              </Button>
            }
          >
            {loadingCandidates ? (
              <LoadingState label="Loading matching record details..." />
            ) : (
              <div className="stack">
                {candidateMatches.length > 1 && (
                  <FormField
                    id="candidate-compare-select"
                    label="Comparing against existing RCH record"
                  >
                    <select
                      id="candidate-compare-select"
                      className="select"
                      value={targetEntityId}
                      onChange={(e) => setTargetEntityId(e.target.value)}
                    >
                      {candidateMatches.map((c) => {
                        const cid = String(c.id || "");
                        const label = String(
                          c.name ||
                            c.company_name ||
                            c.full_name ||
                            c.email ||
                            c.sku ||
                            c.vendor_code ||
                            cid
                        );
                        return (
                          <option key={cid} value={cid}>
                            {label}
                          </option>
                        );
                      })}
                    </select>
                  </FormField>
                )}

                <TableWrap>
                  <table>
                    <thead>
                      <tr>
                        <th>Attribute</th>
                        <th>
                          Incoming (
                          {connMap.get(selected.connection_id)?.name ||
                            "Source"}
                          )
                        </th>
                        <th>
                          Existing RCH Record
                          {!activeCandidate && " (No match selected)"}
                        </th>
                        <th>Comparison</th>
                      </tr>
                    </thead>
                    <tbody>
                      {comparisonRows.map((row) => {
                        const rowBg =
                          row.state === "match"
                            ? "rgba(38, 155, 104, 0.08)"
                            : row.state === "conflict"
                              ? "rgba(214, 154, 53, 0.1)"
                              : "transparent";
                        return (
                          <tr key={row.key} style={{ background: rowBg }}>
                            <td className="cell-primary">{row.label}</td>
                            <td>
                              {row.inVal ?? (
                                <span className="cell-muted">Not provided</span>
                              )}
                            </td>
                            <td>
                              {row.exVal ?? (
                                <span className="cell-muted">Not provided</span>
                              )}
                            </td>
                            <td>
                              {row.state === "match" ? (
                                <StatusBadge tone="ok">Matches</StatusBadge>
                              ) : row.state === "conflict" ? (
                                <StatusBadge tone="warn">Differs</StatusBadge>
                              ) : (
                                <StatusBadge tone="neutral">
                                  Missing
                                </StatusBadge>
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </TableWrap>

                {selected.status === "open" ? (
                  <div className="stack" style={{ marginTop: 8 }}>
                    <div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
                      <Button
                        size="sm"
                        variant={
                          action === "link_existing" ? "primary" : "secondary"
                        }
                        onClick={() => setAction("link_existing")}
                      >
                        Link Existing
                      </Button>
                      <Button
                        size="sm"
                        variant={
                          action === "create_new" ? "primary" : "secondary"
                        }
                        onClick={() => setAction("create_new")}
                      >
                        Create New
                      </Button>
                      <Button
                        size="sm"
                        variant={action === "dismiss" ? "danger" : "secondary"}
                        onClick={() => setAction("dismiss")}
                      >
                        Dismiss
                      </Button>
                    </div>

                    <p className="section-subtitle">
                      {action === "link_existing"
                        ? "Connect the incoming record to an existing canonical RCH identity and resume any paused updates."
                        : action === "create_new"
                          ? "Create a separate canonical identity when this record represents a genuinely different business entity."
                          : "Dismiss this suspected duplicate without linking or creating a new record."}
                    </p>

                    {action === "link_existing" && (
                      <FormField
                        id="target-entity-select"
                        label={`Existing ${ENTITY_LABELS[selected.canonical_entity_type] || selected.canonical_entity_type} in RCH`}
                        required
                      >
                        <select
                          id="target-entity-select"
                          className="select"
                          value={targetEntityId}
                          onChange={(e) => setTargetEntityId(e.target.value)}
                        >
                          <option value="">Select existing record...</option>
                          {candidates.map((c) => {
                            const cid = String(c.id || "");
                            const label = String(
                              c.name ||
                                c.company_name ||
                                c.full_name ||
                                c.email ||
                                c.sku ||
                                c.vendor_code ||
                                c.customer_code ||
                                cid
                            );
                            return (
                              <option key={cid} value={cid}>
                                {label}
                              </option>
                            );
                          })}
                        </select>
                      </FormField>
                    )}

                    {action === "create_new" &&
                      selected.canonical_entity_type === "product" && (
                        <FormField
                          id="manual-sku"
                          label="Product SKU"
                          required
                          hint="Required to create a new product record."
                        >
                          <input
                            id="manual-sku"
                            className="input mono"
                            value={manualSku}
                            onChange={(e) => setManualSku(e.target.value)}
                            placeholder="e.g. SKU-1001"
                          />
                        </FormField>
                      )}

                    {action === "create_new" &&
                      selected.canonical_entity_type === "vendor" && (
                        <FormField
                          id="manual-vcode"
                          label="Vendor Code"
                          required
                          hint="Required to create a new vendor record."
                        >
                          <input
                            id="manual-vcode"
                            className="input mono"
                            value={manualVendorCode}
                            onChange={(e) =>
                              setManualVendorCode(e.target.value)
                            }
                            placeholder="e.g. VEND-1001"
                          />
                        </FormField>
                      )}

                    <FormField
                      id="resolve-reason"
                      label="Decision note"
                      required
                      hint="Briefly explain why you chose this decision (at least 3 characters)."
                    >
                      <input
                        id="resolve-reason"
                        className="input"
                        value={reason}
                        onChange={(e) => setReason(e.target.value)}
                        placeholder="e.g. Verified same email and company name"
                      />
                    </FormField>

                    <div className="form-footer">
                      {action === "dismiss" ? (
                        <Button
                          variant="danger-solid"
                          loading={submitting}
                          onClick={() => setConfirmDismissOpen(true)}
                        >
                          Dismiss Potential Duplicate
                        </Button>
                      ) : (
                        <Button
                          loading={submitting}
                          onClick={() => executeResolve()}
                        >
                          {action === "link_existing"
                            ? "Confirm Link to Existing"
                            : "Confirm Create New Record"}
                        </Button>
                      )}
                    </div>
                  </div>
                ) : (
                  <AlertBanner
                    tone="info"
                    title={`Resolved (${selected.status === "created_new" ? "Created New" : selected.status})`}
                    message={`Note: ${selected.resolution_reason || "—"}`}
                  />
                )}
              </div>
            )}
          </SectionCard>
        </div>
      )}

      {/* Preserved Advanced External Record Links */}
      <div style={{ marginTop: 20 }}>
        <CollapsiblePanel
          title="Advanced settings — External Record Links"
          subtitle="Inspect or manually manage provider-to-canonical record links."
          badge={<StatusBadge tone="neutral">{links.length} links</StatusBadge>}
          defaultOpen={false}
        >
          <div className="grid grid-2">
            <div>
              {links.length === 0 ? (
                <EmptyState
                  title="No external record links"
                  description="Links appear automatically after data updates or manual review."
                />
              ) : (
                <TableWrap>
                  <table>
                    <thead>
                      <tr>
                        <th>Type</th>
                        <th>System</th>
                        <th>External ID</th>
                        <th>Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {links.slice(0, 25).map((l) => (
                        <tr key={l.id}>
                          <td>
                            {ENTITY_LABELS[l.canonical_entity_type] ||
                              l.canonical_entity_type}
                          </td>
                          <td>
                            {connMap.get(l.connection_id)?.name ||
                              l.connection_id.slice(0, 8)}
                          </td>
                          <td className="mono">
                            {l.external_resource}:{l.external_record_id}
                          </td>
                          <td>
                            <Button
                              size="sm"
                              variant="danger"
                              onClick={() => {
                                setUnlinkTarget(l);
                                setUnlinkReason("");
                              }}
                            >
                              Unlink
                            </Button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </TableWrap>
              )}
            </div>

            <form onSubmit={handleManualLink} className="stack">
              <FormField id="ml-conn" label="Connected System" required>
                <select
                  id="ml-conn"
                  className="select"
                  value={linkConnId}
                  onChange={(e) => setLinkConnId(e.target.value)}
                  required
                >
                  {connections.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name}
                    </option>
                  ))}
                </select>
              </FormField>
              <FormField id="ml-etype" label="Record Type" required>
                <select
                  id="ml-etype"
                  className="select"
                  value={linkEntityType}
                  onChange={(e) => setLinkEntityType(e.target.value)}
                >
                  {Object.keys(ENTITY_SLUG_MAP).map((et) => (
                    <option key={et} value={et}>
                      {ENTITY_LABELS[et] || et}
                    </option>
                  ))}
                </select>
              </FormField>
              <FormField id="ml-eid" label="RCH Record ID (UUID)" required>
                <input
                  id="ml-eid"
                  className="input mono"
                  required
                  value={linkEntityId}
                  onChange={(e) => setLinkEntityId(e.target.value)}
                  placeholder="UUID of existing RCH record"
                />
              </FormField>
              <div className="grid grid-2">
                <FormField id="ml-res" label="External Resource" required>
                  <input
                    id="ml-res"
                    className="input mono"
                    required
                    value={linkResource}
                    onChange={(e) => setLinkResource(e.target.value)}
                  />
                </FormField>
                <FormField id="ml-ext" label="External Record ID" required>
                  <input
                    id="ml-ext"
                    className="input mono"
                    required
                    value={linkExtId}
                    onChange={(e) => setLinkExtId(e.target.value)}
                  />
                </FormField>
              </div>
              <FormField id="ml-reason" label="Reason" required>
                <input
                  id="ml-reason"
                  className="input"
                  required
                  minLength={3}
                  value={linkReason}
                  onChange={(e) => setLinkReason(e.target.value)}
                />
              </FormField>
              <div className="form-footer">
                <Button type="submit" size="sm" loading={submitting}>
                  Create External Link
                </Button>
              </div>
            </form>
          </div>
        </CollapsiblePanel>
      </div>

      <ConfirmDialog
        open={confirmDismissOpen}
        title="Dismiss potential duplicate?"
        description="Dismissing closes this review item without linking it to an existing record or creating a new record."
        confirmLabel="Confirm Dismiss"
        loading={submitting}
        onConfirm={() => executeResolve("dismiss")}
        onCancel={() => setConfirmDismissOpen(false)}
      />

      {unlinkTarget && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-labelledby="unlink-title"
        >
          <div className="modal-panel">
            <h3 id="unlink-title" className="modal-title">
              Unlink {unlinkTarget.external_resource}:
              {unlinkTarget.external_record_id}
            </h3>
            <p className="modal-desc">
              Removes only the external link; your RCH record is preserved.
            </p>
            <div className="field" style={{ marginBottom: 12 }}>
              <label className="label" htmlFor="unlink-reason">
                Reason (min 3 chars)
              </label>
              <input
                id="unlink-reason"
                className="input"
                value={unlinkReason}
                onChange={(e) => setUnlinkReason(e.target.value)}
                placeholder="Reason for unlinking..."
              />
            </div>
            <div className="modal-actions">
              <Button variant="secondary" onClick={() => setUnlinkTarget(null)}>
                Cancel
              </Button>
              <Button
                variant="danger-solid"
                loading={submitting}
                onClick={handleConfirmUnlink}
              >
                Confirm Unlink
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
