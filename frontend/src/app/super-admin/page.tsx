"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { RchApiError, apiRequest, loadSession, logoutSession } from "@/lib/api";
import "./super-admin.css";

type NavSection =
  | "overview"
  | "tenants"
  | "integrations"
  | "synchronization"
  | "workflows"
  | "deletion_tickets"
  | "infrastructure"
  | "audit";

interface ServiceHealthItem {
  service: string;
  status: "healthy" | "degraded" | "unavailable" | "unknown";
  last_checked_at: string;
  latency_ms: number | null;
  detail: string;
  instances: Array<Record<string, unknown>>;
}

interface OverviewPayload {
  environment: string;
  generated_at: string;
  tenants: { total: number; active: number; suspended: number };
  integrations: { total: number; active: number; failed: number };
  synchronization: {
    total_runs: number;
    completed_runs: number;
    failed_runs: number;
    dead_letter_events: number;
  };
  workflows: { total: number; pending_approvals: number; failed_or_uncertain: number };
  workers: { status: string; active_count: number; instances: Array<Record<string, unknown>> };
  scheduler: { status: string; active_count: number; instances: Array<Record<string, unknown>> };
  infrastructure: {
    overall_status: string;
    environment: string;
    checked_at: string;
    services: ServiceHealthItem[];
  };
}

interface TenantSummary {
  id: string;
  name: string;
  slug: string;
  is_active: boolean;
  status: string;
  created_at: string;
  member_count: number;
  connections_total: number;
  connections_healthy: number;
  connections_failed: number;
  last_sync_at: string | null;
  sync_runs_failed: number;
  pending_workflows: number;
}

interface TenantDetail {
  tenant: TenantSummary;
  connections: Array<{
    id: string;
    name: string;
    connector_key: string | null;
    status: string;
    health_status: string;
    last_health_check_at: string | null;
    last_error_message: string | null;
  }>;
  recent_sync_runs: Array<{
    id: string;
    external_resource: string;
    canonical_entity_type: string;
    status: string;
    events_processed: number;
    events_failed: number;
    started_at: string;
  }>;
}

interface ActivityItem {
  id: string;
  organization_id: string;
  organization_name: string | null;
  operation: string;
  result: string;
  error_category: string | null;
  message: string;
  created_at: string;
}

interface DeletionTicket {
  id: string;
  ticket_reference: string;
  organization_id: string;
  organization_name: string | null;
  scope_type: string;
  entity_type: string | null;
  entity_id: string | null;
  connection_id: string | null;
  reason: string;
  status: string;
  review_notes: string | null;
  execution_summary: Record<string, unknown> | null;
  error_message: string | null;
  created_at: string;
  resolved_at: string | null;
}

const NAV_ITEMS: Array<{ id: NavSection; label: string }> = [
  { id: "overview", label: "Overview" },
  { id: "tenants", label: "Tenants" },
  { id: "integrations", label: "Integrations" },
  { id: "synchronization", label: "Synchronization" },
  { id: "workflows", label: "Workflows" },
  { id: "deletion_tickets", label: "Deletion Tickets" },
  { id: "infrastructure", label: "Infrastructure" },
  { id: "audit", label: "Audit Logs" },
];

export default function SuperAdminCommandCenterPage() {
  const session = loadSession();
  const [section, setSection] = useState<NavSection>("overview");
  const [overview, setOverview] = useState<OverviewPayload | null>(null);
  const [tenants, setTenants] = useState<TenantSummary[]>([]);
  const [activity, setActivity] = useState<ActivityItem[]>([]);
  const [deletionTickets, setDeletionTickets] = useState<DeletionTicket[]>([]);
  const [ticketFilter, setTicketFilter] = useState<string>("all");
  const [ticketReviewModal, setTicketReviewModal] = useState<{
    ticket: DeletionTicket;
    action: "approve" | "reject";
  } | null>(null);
  const [reviewNoteInput, setReviewNoteInput] = useState("");
  const [selectedTenant, setSelectedTenant] = useState<TenantDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState<"all" | "active" | "suspended">("all");
  const [sortBy, setSortBy] = useState<"created_at" | "name" | "pending_workflows">("created_at");
  const [confirmAction, setConfirmAction] = useState<{
    tenant: TenantSummary;
    targetActive: boolean;
  } | null>(null);
  const [acting, setActing] = useState(false);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError(null);
    setForbidden(false);
    try {
      const [ov, ts, act, dt] = await Promise.all([
        apiRequest<OverviewPayload>("/api/v1/super-admin/overview"),
        apiRequest<TenantSummary[]>("/api/v1/super-admin/tenants"),
        apiRequest<ActivityItem[]>("/api/v1/super-admin/activity?limit=30"),
        apiRequest<DeletionTicket[]>("/api/v1/super-admin/deletion-requests"),
      ]);
      setOverview(ov);
      setTenants(ts);
      setActivity(act);
      setDeletionTickets(dt);
    } catch (err) {
      if (err instanceof RchApiError && (err.status === 401 || err.status === 403)) {
        setForbidden(true);
      } else {
        setError(err instanceof RchApiError ? err.message : "Failed to load platform control data.");
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadData();
  }, [loadData]);

  async function openTenantDetail(orgId: string) {
    setError(null);
    try {
      const detail = await apiRequest<TenantDetail>(`/api/v1/super-admin/tenants/${orgId}`);
      setSelectedTenant(detail);
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Failed to load tenant details.");
    }
  }

  async function executeTenantToggle() {
    if (!confirmAction) return;
    setActing(true);
    setError(null);
    setNotice(null);
    try {
      const endpoint = confirmAction.targetActive ? "activate" : "suspend";
      const updated = await apiRequest<TenantSummary>(
        `/api/v1/super-admin/tenants/${confirmAction.tenant.id}/${endpoint}`,
        { method: "POST" }
      );
      setNotice(
        `Tenant '${updated.name}' ${updated.is_active ? "activated" : "suspended"} and audited.`
      );
      setConfirmAction(null);
      await loadData();
      if (selectedTenant?.tenant.id === updated.id) {
        await openTenantDetail(updated.id);
      }
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Tenant status update failed.");
    } finally {
      setActing(false);
    }
  }

  async function executeDeletionTicketReview() {
    if (!ticketReviewModal) return;
    setActing(true);
    setError(null);
    setNotice(null);
    try {
      const { ticket, action } = ticketReviewModal;
      const body =
        action === "approve"
          ? { review_notes: reviewNoteInput.trim() || null }
          : { reason: reviewNoteInput.trim() };
      const res = await apiRequest<DeletionTicket>(
        `/api/v1/super-admin/deletion-requests/${ticket.id}/${action}`,
        {
          method: "POST",
          body: JSON.stringify(body),
        }
      );
      setNotice(
        `Ticket ${res.ticket_reference} is now '${res.status}'.`
      );
      setTicketReviewModal(null);
      setReviewNoteInput("");
      await loadData();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Deletion ticket action failed.");
    } finally {
      setActing(false);
    }
  }

  async function retryDeletionTicket(ticketId: string) {
    setActing(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<DeletionTicket>(
        `/api/v1/super-admin/deletion-requests/${ticketId}/retry`,
        { method: "POST" }
      );
      setNotice(`Retried ticket ${res.ticket_reference}: status '${res.status}'.`);
      await loadData();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Retry failed.");
    } finally {
      setActing(false);
    }
  }

  const filteredTenants = useMemo(() => {
    const q = search.trim().toLowerCase();
    return tenants
      .filter((t) => {
        if (statusFilter === "active" && !t.is_active) return false;
        if (statusFilter === "suspended" && t.is_active) return false;
        if (q && !t.name.toLowerCase().includes(q) && !t.slug.toLowerCase().includes(q)) {
          return false;
        }
        return true;
      })
      .sort((a, b) => {
        if (sortBy === "name") return a.name.localeCompare(b.name);
        if (sortBy === "pending_workflows") return b.pending_workflows - a.pending_workflows;
        return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
      });
  }, [tenants, search, statusFilter, sortBy]);

  const criticalAlerts = useMemo(() => {
    if (!overview) return [];
    const alerts: Array<{ severity: "unavailable" | "degraded"; title: string; detail: string }> = [];
    for (const svc of overview.infrastructure.services) {
      if (svc.status === "unavailable") {
        alerts.push({
          severity: "unavailable",
          title: `${svc.service.toUpperCase()} UNAVAILABLE`,
          detail: svc.detail,
        });
      } else if (svc.status === "degraded") {
        alerts.push({
          severity: "degraded",
          title: `${svc.service.toUpperCase()} DEGRADED`,
          detail: svc.detail,
        });
      }
    }
    if (overview.synchronization.dead_letter_events > 0) {
      alerts.push({
        severity: "degraded",
        title: `${overview.synchronization.dead_letter_events} DEAD-LETTER SYNC EVENT(S)`,
        detail: "Events require inspection or replay in tenant synchronization queues.",
      });
    }
    return alerts;
  }, [overview]);

  if (forbidden) {
    return (
      <div className="oswar-shell" style={{ justifyContent: "center", alignItems: "center", padding: 24 }}>
        <div className="oswar-panel" style={{ maxWidth: 460, width: "100%", padding: 24 }}>
          <div className="oswar-status-pill unavailable" style={{ marginBottom: 12 }}>
            HTTP 403 — ACCESS DENIED
          </div>
          <h1 style={{ fontSize: 18, fontWeight: 600, marginBottom: 8 }}>
            Platform Administrator Privileges Required
          </h1>
          <p style={{ fontSize: 13, color: "var(--oswar-text-muted)", marginBottom: 16 }}>
            Tenant owner and admin roles do not grant access to cross-tenant platform control.
          </p>
          <Link href="/" className="oswar-btn primary">
            Return to Tenant Workspace
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div className="oswar-shell">
      <header className="oswar-header">
        <div className="oswar-brand">
          <div className="oswar-brand-mark">OW</div>
          <div>
            <div className="oswar-brand-title">OSWAR // RCH Platform Control</div>
          </div>
          {overview && <span className="oswar-env-pill">{overview.environment}</span>}
        </div>
        <div className="oswar-header-meta">
          {overview && (
            <span>Updated: {new Date(overview.generated_at).toLocaleTimeString()}</span>
          )}
          <button type="button" className="oswar-btn" onClick={loadData} disabled={loading}>
            {loading ? "Refreshing..." : "Refresh"}
          </button>
          <Link href="/" className="oswar-btn">
            Tenant UI
          </Link>
          <span>{session?.user?.email}</span>
          <button
            type="button"
            className="oswar-btn"
            onClick={async () => {
              await logoutSession();
              window.location.href = "/";
            }}
          >
            Logout
          </button>
        </div>
      </header>

      <div className="oswar-body">
        <nav className="oswar-rail" aria-label="Platform navigation">
          {NAV_ITEMS.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`oswar-nav-btn ${section === item.id ? "active" : ""}`}
              onClick={() => setSection(item.id)}
            >
              <span>{item.label}</span>
            </button>
          ))}
        </nav>

        <main className="oswar-main">
          {error && (
            <div className="oswar-panel" style={{ borderColor: "var(--oswar-red)", padding: 12 }}>
              <span style={{ color: "#fca5a5", fontSize: 13 }}>{error}</span>
            </div>
          )}
          {notice && (
            <div className="oswar-panel" style={{ borderColor: "var(--oswar-green)", padding: 12 }}>
              <span style={{ color: "#6ee7b7", fontSize: 13 }}>{notice}</span>
            </div>
          )}

          {loading && !overview ? (
            <div className="oswar-panel" style={{ padding: 24, color: "var(--oswar-text-muted)" }}>
              Loading live platform telemetry...
            </div>
          ) : (
            overview && (
              <>
                {criticalAlerts.length > 0 && (section === "overview" || section === "infrastructure") && (
                  <section aria-label="Critical alerts" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                    {criticalAlerts.map((a, idx) => (
                      <div
                        key={idx}
                        className="oswar-panel"
                        style={{
                          padding: "10px 14px",
                          borderColor:
                            a.severity === "unavailable"
                              ? "rgba(239,68,68,0.5)"
                              : "rgba(245,158,11,0.5)",
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                          gap: 12,
                        }}
                      >
                        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                          <span className={`oswar-status-pill ${a.severity}`}>{a.severity}</span>
                          <strong style={{ fontSize: 12 }}>{a.title}</strong>
                          <span style={{ fontSize: 12, color: "var(--oswar-text-muted)" }}>{a.detail}</span>
                        </div>
                      </div>
                    ))}
                  </section>
                )}

                {(section === "overview" || section === "integrations" || section === "synchronization" || section === "workflows") && (
                  <section aria-label="Platform health KPIs" className="oswar-kpi-grid">
                    <div className="oswar-kpi-card">
                      <span className="oswar-kpi-label">Total Tenants</span>
                      <span className="oswar-kpi-value">{overview.tenants.total}</span>
                    </div>
                    <div className="oswar-kpi-card">
                      <span className="oswar-kpi-label">Active Tenants</span>
                      <span className="oswar-kpi-value" style={{ color: "#34d399" }}>
                        {overview.tenants.active}
                      </span>
                    </div>
                    <div className="oswar-kpi-card">
                      <span className="oswar-kpi-label">Suspended Tenants</span>
                      <span className="oswar-kpi-value" style={{ color: overview.tenants.suspended > 0 ? "#fbbf24" : "var(--oswar-text)" }}>
                        {overview.tenants.suspended}
                      </span>
                    </div>
                    <div className="oswar-kpi-card">
                      <span className="oswar-kpi-label">Connected Integrations</span>
                      <span className="oswar-kpi-value">{overview.integrations.active} / {overview.integrations.total}</span>
                    </div>
                    <div className="oswar-kpi-card">
                      <span className="oswar-kpi-label">Failed Integrations</span>
                      <span className="oswar-kpi-value" style={{ color: overview.integrations.failed > 0 ? "#f87171" : "var(--oswar-text)" }}>
                        {overview.integrations.failed}
                      </span>
                    </div>
                    <div className="oswar-kpi-card">
                      <span className="oswar-kpi-label">Pending Approvals</span>
                      <span className="oswar-kpi-value">{overview.workflows.pending_approvals}</span>
                    </div>
                    <div className="oswar-kpi-card">
                      <span className="oswar-kpi-label">Sync Runs (Failed / Total)</span>
                      <span className="oswar-kpi-value">
                        {overview.synchronization.failed_runs} / {overview.synchronization.total_runs}
                      </span>
                    </div>
                    <div className="oswar-kpi-card">
                      <span className="oswar-kpi-label">DLQ Events</span>
                      <span className="oswar-kpi-value" style={{ color: overview.synchronization.dead_letter_events > 0 ? "#fbbf24" : "var(--oswar-text)" }}>
                        {overview.synchronization.dead_letter_events}
                      </span>
                    </div>
                  </section>
                )}

                {(section === "overview" || section === "infrastructure") && (
                  <section className="oswar-panel" aria-label="Live infrastructure health">
                    <div className="oswar-panel-header">
                      <div>
                        <div className="oswar-panel-title">System &amp; Infrastructure Health</div>
                        <div className="oswar-panel-sub">
                          Live probes and Redis TTL process heartbeats (checked{" "}
                          {new Date(overview.infrastructure.checked_at).toLocaleTimeString()})
                        </div>
                      </div>
                      <span className={`oswar-status-pill ${overview.infrastructure.overall_status}`}>
                        {overview.infrastructure.overall_status}
                      </span>
                    </div>
                    <div className="oswar-health-grid">
                      {overview.infrastructure.services.map((svc) => (
                        <div key={svc.service} className="oswar-health-card">
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                            <strong style={{ fontSize: 13, textTransform: "uppercase", letterSpacing: "0.04em" }}>
                              {svc.service.replace("_", " ")}
                            </strong>
                            <span className={`oswar-status-pill ${svc.status}`}>{svc.status}</span>
                          </div>
                          <div style={{ fontSize: 12, color: "var(--oswar-text-muted)" }}>{svc.detail}</div>
                          <div style={{ fontSize: 11, color: "var(--oswar-neutral)", display: "flex", justifyContent: "space-between" }}>
                            <span>{svc.latency_ms !== null ? `${svc.latency_ms} ms` : "heartbeat / state"}</span>
                            <span>{new Date(svc.last_checked_at).toLocaleTimeString()}</span>
                          </div>
                        </div>
                      ))}
                    </div>
                  </section>
                )}

                {(section === "overview" || section === "tenants" || section === "integrations" || section === "synchronization" || section === "workflows") && (
                  <section className="oswar-panel" aria-label="Tenant operations">
                    <div className="oswar-panel-header">
                      <div>
                        <div className="oswar-panel-title">Tenant Operations</div>
                        <div className="oswar-panel-sub">
                          Click any tenant row to inspect connection health and recent sync runs.
                        </div>
                      </div>
                      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                        <input
                          className="oswar-input"
                          placeholder="Search tenant..."
                          value={search}
                          onChange={(e) => setSearch(e.target.value)}
                        />
                        <select
                          className="oswar-input"
                          value={statusFilter}
                          onChange={(e) => setStatusFilter(e.target.value as "all" | "active" | "suspended")}
                        >
                          <option value="all">All statuses</option>
                          <option value="active">Active only</option>
                          <option value="suspended">Suspended only</option>
                        </select>
                        <select
                          className="oswar-input"
                          value={sortBy}
                          onChange={(e) => setSortBy(e.target.value as "created_at" | "name" | "pending_workflows")}
                        >
                          <option value="created_at">Newest first</option>
                          <option value="name">Name A–Z</option>
                          <option value="pending_workflows">Pending workflows</option>
                        </select>
                      </div>
                    </div>
                    <div className="oswar-table-wrap">
                      <table className="oswar-table">
                        <thead>
                          <tr>
                            <th>Organization</th>
                            <th>Status</th>
                            <th>Integration Health</th>
                            <th>Last Sync</th>
                            <th>Pending Workflows</th>
                            <th>Created</th>
                            <th>Actions</th>
                          </tr>
                        </thead>
                        <tbody>
                          {filteredTenants.length === 0 ? (
                            <tr>
                              <td colSpan={7} style={{ textAlign: "center", color: "var(--oswar-text-muted)", padding: 24 }}>
                                No tenants match the current filter.
                              </td>
                            </tr>
                          ) : (
                            filteredTenants.map((t) => (
                              <tr key={t.id} onClick={() => openTenantDetail(t.id)}>
                                <td>
                                  <div style={{ fontWeight: 600 }}>{t.name}</div>
                                  <div style={{ fontSize: 11, color: "var(--oswar-text-muted)" }}>{t.slug}</div>
                                </td>
                                <td>
                                  <span className={`oswar-status-pill ${t.is_active ? "healthy" : "unavailable"}`}>
                                    {t.status}
                                  </span>
                                </td>
                                <td>
                                  {t.connections_total === 0 ? (
                                    <span style={{ color: "var(--oswar-text-muted)" }}>None</span>
                                  ) : (
                                    <span>
                                      {t.connections_healthy}/{t.connections_total} healthy
                                      {t.connections_failed > 0 && (
                                        <span style={{ color: "#f87171", marginLeft: 6 }}>
                                          ({t.connections_failed} failed)
                                        </span>
                                      )}
                                    </span>
                                  )}
                                </td>
                                <td>
                                  {t.last_sync_at
                                    ? new Date(t.last_sync_at).toLocaleString()
                                    : "Never"}
                                </td>
                                <td>{t.pending_workflows}</td>
                                <td>{new Date(t.created_at).toLocaleDateString()}</td>
                                <td onClick={(e) => e.stopPropagation()}>
                                  {t.is_active ? (
                                    <button
                                      type="button"
                                      className="oswar-btn danger"
                                      onClick={() => setConfirmAction({ tenant: t, targetActive: false })}
                                    >
                                      Suspend
                                    </button>
                                  ) : (
                                    <button
                                      type="button"
                                      className="oswar-btn primary"
                                      onClick={() => setConfirmAction({ tenant: t, targetActive: true })}
                                    >
                                      Activate
                                    </button>
                                  )}
                                </td>
                              </tr>
                            ))
                          )}
                        </tbody>
                      </table>
                    </div>
                  </section>
                )}

                {selectedTenant && (
                  <section className="oswar-panel" aria-label="Tenant detail view">
                    <div className="oswar-panel-header">
                      <div>
                        <div className="oswar-panel-title">
                          Tenant Detail: {selectedTenant.tenant.name}
                        </div>
                        <div className="oswar-panel-sub">
                          Metadata and infrastructure health only (business records isolated)
                        </div>
                      </div>
                      <button type="button" className="oswar-btn" onClick={() => setSelectedTenant(null)}>
                        Close
                      </button>
                    </div>
                    <div style={{ padding: 16, display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(280px, 1fr))", gap: 16 }}>
                      <div>
                        <h3 style={{ fontSize: 12, textTransform: "uppercase", color: "var(--oswar-text-muted)", marginBottom: 8 }}>
                          Connections ({selectedTenant.connections.length})
                        </h3>
                        {selectedTenant.connections.length === 0 ? (
                          <p style={{ fontSize: 12, color: "var(--oswar-text-muted)" }}>No connections.</p>
                        ) : (
                          selectedTenant.connections.map((c) => (
                            <div key={c.id} className="oswar-health-card" style={{ marginBottom: 8 }}>
                              <div style={{ display: "flex", justifyContent: "space-between" }}>
                                <strong style={{ fontSize: 12 }}>{c.name}</strong>
                                <span className={`oswar-status-pill ${c.health_status === "healthy" ? "healthy" : c.health_status === "unhealthy" ? "unavailable" : "unknown"}`}>
                                  {c.health_status}
                                </span>
                              </div>
                              <div style={{ fontSize: 11, color: "var(--oswar-text-muted)" }}>
                                {c.connector_key || "generic"} — status: {c.status}
                              </div>
                            </div>
                          ))
                        )}
                      </div>
                      <div>
                        <h3 style={{ fontSize: 12, textTransform: "uppercase", color: "var(--oswar-text-muted)", marginBottom: 8 }}>
                          Recent Sync Runs ({selectedTenant.recent_sync_runs.length})
                        </h3>
                        {selectedTenant.recent_sync_runs.length === 0 ? (
                          <p style={{ fontSize: 12, color: "var(--oswar-text-muted)" }}>No sync runs recorded.</p>
                        ) : (
                          selectedTenant.recent_sync_runs.map((r) => (
                            <div key={r.id} className="oswar-health-card" style={{ marginBottom: 8 }}>
                              <div style={{ display: "flex", justifyContent: "space-between" }}>
                                <strong style={{ fontSize: 12 }}>{r.external_resource} → {r.canonical_entity_type}</strong>
                                <span className={`oswar-status-pill ${r.status === "completed" ? "healthy" : r.status === "failed" ? "unavailable" : "degraded"}`}>
                                  {r.status}
                                </span>
                              </div>
                              <div style={{ fontSize: 11, color: "var(--oswar-text-muted)" }}>
                                {r.events_processed} processed, {r.events_failed} failed
                              </div>
                            </div>
                          ))
                        )}
                      </div>
                    </div>
                  </section>
                )}

                {(section === "overview" || section === "audit") && (
                  <section className="oswar-panel" aria-label="Recent platform activity">
                    <div className="oswar-panel-header">
                      <div>
                        <div className="oswar-panel-title">Recent Platform Activity</div>
                        <div className="oswar-panel-sub">Chronological audit stream across tenants</div>
                      </div>
                    </div>
                    <div className="oswar-table-wrap">
                      <table className="oswar-table">
                        <thead>
                          <tr>
                            <th>Timestamp</th>
                            <th>Tenant</th>
                            <th>Operation</th>
                            <th>Result</th>
                            <th>Details</th>
                          </tr>
                        </thead>
                        <tbody>
                          {activity.map((ev) => (
                            <tr key={ev.id}>
                              <td style={{ whiteSpace: "nowrap" }}>
                                {new Date(ev.created_at).toLocaleString()}
                              </td>
                              <td>{ev.organization_name || ev.organization_id}</td>
                              <td style={{ fontFamily: "monospace", fontSize: 12 }}>{ev.operation}</td>
                              <td>
                                <span className={`oswar-status-pill ${ev.result === "success" ? "healthy" : ev.result === "failure" ? "unavailable" : "degraded"}`}>
                                  {ev.result}
                                </span>
                              </td>
                              <td style={{ color: "var(--oswar-text-muted)" }}>{ev.message}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </section>
                )}
                {(section === "overview" || section === "deletion_tickets") && (
                  <section className="oswar-panel" aria-label="Data deletion tickets">
                    <div className="oswar-panel-header">
                      <div>
                        <div className="oswar-panel-title">Data Deletion Request Tickets</div>
                        <div className="oswar-panel-sub">
                          Cross-tenant deletion governance queue. Audit evidence is always retained.
                        </div>
                      </div>
                      <select
                        className="oswar-input"
                        value={ticketFilter}
                        onChange={(e) => setTicketFilter(e.target.value)}
                      >
                        <option value="all">All statuses</option>
                        <option value="pending">Pending</option>
                        <option value="resolved">Resolved</option>
                        <option value="rejected">Rejected</option>
                        <option value="failed">Failed</option>
                      </select>
                    </div>
                    <div className="oswar-table-wrap">
                      <table className="oswar-table">
                        <thead>
                          <tr>
                            <th>Ticket</th>
                            <th>Tenant</th>
                            <th>Scope</th>
                            <th>Status</th>
                            <th>Reason</th>
                            <th>Execution / Notes</th>
                            <th>Actions</th>
                          </tr>
                        </thead>
                        <tbody>
                          {deletionTickets.filter((dt) => ticketFilter === "all" || dt.status === ticketFilter).length === 0 ? (
                            <tr>
                              <td colSpan={7} style={{ textAlign: "center", color: "var(--oswar-text-muted)", padding: 20 }}>
                                No deletion request tickets.
                              </td>
                            </tr>
                          ) : (
                            deletionTickets
                              .filter((dt) => ticketFilter === "all" || dt.status === ticketFilter)
                              .map((dt) => (
                                <tr key={dt.id}>
                                  <td style={{ fontFamily: "monospace", fontSize: 12 }}>{dt.ticket_reference}</td>
                                  <td>{dt.organization_name || dt.organization_id}</td>
                                  <td>
                                    {dt.scope_type}
                                    {dt.entity_type ? ` (${dt.entity_type})` : ""}
                                  </td>
                                  <td>
                                    <span
                                      className={`oswar-status-pill ${
                                        dt.status === "resolved"
                                          ? "healthy"
                                          : dt.status === "rejected" || dt.status === "failed"
                                          ? "unavailable"
                                          : "degraded"
                                      }`}
                                    >
                                      {dt.status}
                                    </span>
                                  </td>
                                  <td style={{ color: "var(--oswar-text-muted)" }}>{dt.reason}</td>
                                  <td style={{ fontFamily: "monospace", fontSize: 11, color: "var(--oswar-text-muted)" }}>
                                    {dt.execution_summary
                                      ? JSON.stringify(dt.execution_summary)
                                      : dt.error_message || dt.review_notes || "Pending review"}
                                  </td>
                                  <td>
                                    {dt.status === "pending" && (
                                      <div style={{ display: "flex", gap: 6 }}>
                                        <button
                                          type="button"
                                          className="oswar-btn primary"
                                          onClick={() => {
                                            setReviewNoteInput("");
                                            setTicketReviewModal({ ticket: dt, action: "approve" });
                                          }}
                                        >
                                          Approve
                                        </button>
                                        <button
                                          type="button"
                                          className="oswar-btn danger"
                                          onClick={() => {
                                            setReviewNoteInput("");
                                            setTicketReviewModal({ ticket: dt, action: "reject" });
                                          }}
                                        >
                                          Reject
                                        </button>
                                      </div>
                                    )}
                                    {dt.status === "failed" && (
                                      <button
                                        type="button"
                                        className="oswar-btn"
                                        disabled={acting}
                                        onClick={() => retryDeletionTicket(dt.id)}
                                      >
                                        Retry
                                      </button>
                                    )}
                                  </td>
                                </tr>
                              ))
                          )}
                        </tbody>
                      </table>
                    </div>
                  </section>
                )}
              </>
            )
          )}
        </main>
      </div>

      {ticketReviewModal && (
        <div className="oswar-modal-backdrop" role="dialog" aria-modal="true">
          <div className="oswar-modal">
            <h2 style={{ fontSize: 16, fontWeight: 600 }}>
              {ticketReviewModal.action === "approve"
                ? `Approve & Execute ${ticketReviewModal.ticket.ticket_reference}`
                : `Reject ${ticketReviewModal.ticket.ticket_reference}`}
            </h2>
            <p style={{ fontSize: 13, color: "var(--oswar-text-muted)" }}>
              Tenant: <strong>{ticketReviewModal.ticket.organization_name || ticketReviewModal.ticket.organization_id}</strong> | Scope: <strong>{ticketReviewModal.ticket.scope_type}</strong>
            </p>
            <input
              className="oswar-input"
              placeholder={ticketReviewModal.action === "approve" ? "Optional approval notes..." : "Required rejection reason..."}
              value={reviewNoteInput}
              onChange={(e) => setReviewNoteInput(e.target.value)}
            />
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button type="button" className="oswar-btn" disabled={acting} onClick={() => setTicketReviewModal(null)}>
                Cancel
              </button>
              <button
                type="button"
                className={`oswar-btn ${ticketReviewModal.action === "approve" ? "primary" : "danger"}`}
                disabled={acting || (ticketReviewModal.action === "reject" && reviewNoteInput.trim().length < 3)}
                onClick={executeDeletionTicketReview}
              >
                {acting ? "Processing..." : ticketReviewModal.action === "approve" ? "Confirm Approve & Execute" : "Confirm Reject"}
              </button>
            </div>
          </div>
        </div>
      )}

      {confirmAction && (
        <div className="oswar-modal-backdrop" role="dialog" aria-modal="true">
          <div className="oswar-modal">
            <h2 style={{ fontSize: 16, fontWeight: 600 }}>
              {confirmAction.targetActive ? "Activate Tenant" : "Suspend Tenant"}
            </h2>
            <p style={{ fontSize: 13, color: "var(--oswar-text-muted)" }}>
              {confirmAction.targetActive
                ? `Restore active access for '${confirmAction.tenant.name}'?`
                : `Suspend '${confirmAction.tenant.name}'? Tenant users will be blocked from API access, while all data and audit logs remain intact.`}
            </p>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button
                type="button"
                className="oswar-btn"
                disabled={acting}
                onClick={() => setConfirmAction(null)}
              >
                Cancel
              </button>
              <button
                type="button"
                className={`oswar-btn ${confirmAction.targetActive ? "primary" : "danger"}`}
                disabled={acting}
                onClick={executeTenantToggle}
              >
                {acting ? "Applying..." : confirmAction.targetActive ? "Confirm Activate" : "Confirm Suspend"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
