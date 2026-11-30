"use client";

import Link from "next/link";
import { OperationsTable, operationsRoute, type OperationsPage, type OperationRow } from "@/components/OperationsTable";
import React, { useCallback, useEffect, useMemo, useState } from "react";
import { AdminLoginScreen } from "@/components/AdminLoginScreen";
import {
  ADMIN_SESSION_EXPIRED_EVENT,
  AdminApiError,
  AdminAuthSession,
  adminApiRequest,
  adminLogout,
  loadAdminSession,
} from "@/lib/admin-api";

type NavSection =
  | "overview"
  | "tenants"
  | "integrations"
  | "synchronization"
  | "workflows"
  | "deletion_tickets"
  | "infrastructure"
  | "audit"
  | "alerts";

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
  actor_user_id: string | null;
  resource_id: string | null;
  correlation_id: string;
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
  { id: "alerts", label: "Alerts" },
  { id: "audit", label: "Audit Logs" },
];

export function PlatformPage({ section }: { section: NavSection }) {
  const [session, setSession] = useState<AdminAuthSession | null>(null);
  const [authReady, setAuthReady] = useState(false);
  const [sessionNotice, setSessionNotice] = useState<string | null>(null);
  const [health, setHealth] = useState<OverviewPayload["infrastructure"] | null>(null);
  const [operations, setOperations] = useState<OperationRow[]>([]);
  const [deadLetters, setDeadLetters] = useState<number | null>(null);
  const [brokerDeadLetters, setBrokerDeadLetters] = useState<number | null>(null);
  const [offset, setOffset] = useState(0);
  const [auditResult, setAuditResult] = useState("");
  const title = NAV_ITEMS.find((item) => item.id === section)?.label;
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
    if (!loadAdminSession()) {
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    setForbidden(false);
    try {
      const base = "/api/v1/super-admin";
      const page = `offset=${offset}&limit=30`;
      switch (section) {
        case "overview": {
          const [summary, recent] = await Promise.all([
            adminApiRequest<OverviewPayload>(base + "/overview"),
            adminApiRequest<ActivityItem[]>(base + "/activity?limit=4"),
          ]);
          setOverview(summary);
          setActivity(recent);
          break;
        }
        case "tenants":
          setTenants(await adminApiRequest<TenantSummary[]>(base + "/tenants"));
          break;
        case "audit":
          setActivity(await adminApiRequest<ActivityItem[]>(`${base}/activity?${page}&result=${encodeURIComponent(auditResult)}`));
          break;
        case "deletion_tickets":
          setDeletionTickets(await adminApiRequest<DeletionTicket[]>(base + "/deletion-requests"));
          break;
        case "infrastructure":
          setHealth(await adminApiRequest<OverviewPayload["infrastructure"]>(base + "/health"));
          break;
        case "synchronization": {
          const data = await adminApiRequest<{ runs: OperationRow[]; dead_letter_events: number; broker_dead_letters_ready: number | null }>(
            `${base}/synchronization?${page}`
          );
          setOperations(data.runs);
          setDeadLetters(data.dead_letter_events);
          setBrokerDeadLetters(data.broker_dead_letters_ready);
          break;
        }
        default:
          setOperations(await adminApiRequest<OperationRow[]>(`${base}/${section}?${page}`));
      }
    } catch (err) {
      if (err instanceof AdminApiError && err.status === 401) {
        setSession(null);
        setSessionNotice("Your Super Admin session expired. Please sign in again.");
      } else if (err instanceof AdminApiError && err.status === 403) {
        setForbidden(true);
      } else {
        setError(err instanceof AdminApiError ? err.message : "Failed to load platform control data.");
      }
    } finally {
      setLoading(false);
    }
  }, [section, offset, auditResult]);

  useEffect(() => {
    const existing = loadAdminSession();
    setSession(existing);
    setAuthReady(true);
    if (existing) {
      loadData();
    } else {
      setLoading(false);
    }
  }, [loadData]);

  useEffect(() => {
    function onExpired() {
      setSession(null);
      setSessionNotice("Your Super Admin session expired. Please sign in again.");
    }
    window.addEventListener(ADMIN_SESSION_EXPIRED_EVENT, onExpired);
    return () => window.removeEventListener(ADMIN_SESSION_EXPIRED_EVENT, onExpired);
  }, []);

  async function openTenantDetail(orgId: string) {
    setError(null);
    try {
      const detail = await adminApiRequest<TenantDetail>(`/api/v1/super-admin/tenants/${orgId}`);
      setSelectedTenant(detail);
    } catch (err) {
      setError(err instanceof AdminApiError ? err.message : "Failed to load tenant details.");
    }
  }

  async function executeTenantToggle() {
    if (!confirmAction) return;
    setActing(true);
    setError(null);
    setNotice(null);
    try {
      const endpoint = confirmAction.targetActive ? "activate" : "suspend";
      const updated = await adminApiRequest<TenantSummary>(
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
      setError(err instanceof AdminApiError ? err.message : "Tenant status update failed.");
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
      const res = await adminApiRequest<DeletionTicket>(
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
      setError(err instanceof AdminApiError ? err.message : "Deletion ticket action failed.");
    } finally {
      setActing(false);
    }
  }

  async function retryDeletionTicket(ticketId: string) {
    setActing(true);
    setError(null);
    setNotice(null);
    try {
      const res = await adminApiRequest<DeletionTicket>(
        `/api/v1/super-admin/deletion-requests/${ticketId}/retry`,
        { method: "POST" }
      );
      setNotice(`Retried ticket ${res.ticket_reference}: status '${res.status}'.`);
      await loadData();
    } catch (err) {
      setError(err instanceof AdminApiError ? err.message : "Retry failed.");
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

  if (!authReady) {
    return (
      <div className="oswar-shell" style={{ justifyContent: "center", alignItems: "center", padding: 24 }}>
        <div style={{ color: "var(--oswar-text-muted)", fontSize: 13 }}>Initializing Platform Control...</div>
      </div>
    );
  }

  if (!session) {
    return (
      <AdminLoginScreen
        initialNotice={sessionNotice}
        onSuccess={(nextSession) => {
          setSessionNotice(null);
          setSession(nextSession);
          loadData();
        }}
      />
    );
  }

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
          <button
            type="button"
            className="oswar-btn primary"
            onClick={async () => {
              await adminLogout();
              setForbidden(false);
              setSession(null);
            }}
          >
            Sign in with Platform Admin Account
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="oswar-shell">
      <header className="oswar-header">
        <div className="oswar-brand">
          <div className="oswar-brand-mark" aria-hidden="true">↗</div>
          <div>
            <div className="oswar-brand-title">RCH Platform Control</div>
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
          <span>{session?.user?.email}</span>
          <button
            type="button"
            className="oswar-btn"
            onClick={async () => {
              await adminLogout();
              setSession(null);
              setOverview(null);
              setTenants([]);
              setActivity([]);
              setDeletionTickets([]);
            }}
          >
            Logout
          </button>
        </div>
      </header>

      <div className="oswar-body">
        <nav className="oswar-rail" aria-label="Platform navigation">
          {NAV_ITEMS.map((item) => (
            <Link
              key={item.id}
              href={item.id === "overview" ? "/" : `/${item.id.replace("_", "-")}`}
              className={`oswar-nav-btn ${section === item.id ? "active" : ""}`}
              aria-current={section === item.id ? "page" : undefined}
            >
              {item.label}
            </Link>
          ))}
        </nav>

        <main className="oswar-main">
          <div className={`platform-heading ${section === "overview" ? "orbit-heading" : ""}`}>
            <h1>{title}</h1>
            {section === "overview" && <p>Platform health, tenant activity, and operational exceptions.</p>}
          </div>
          {error && (
            <div role="alert" className="oswar-panel" style={{ borderColor: "var(--oswar-red)", padding: 12 }}>
              <span style={{ color: "#fca5a5", fontSize: 13 }}>{error}</span>
            </div>
          )}
          {notice && (
            <div role="status" className="oswar-panel" style={{ borderColor: "var(--oswar-green)", padding: 12 }}>
              <span style={{ color: "#6ee7b7", fontSize: 13 }}>{notice}</span>
            </div>
          )}

          {loading ? (
            <div className="oswar-panel" style={{ padding: 24, color: "var(--oswar-text-muted)" }}>
              Loading live platform telemetry...
            </div>
          ) : (
              <>
                {section === "overview" && criticalAlerts.length > 0 && (
                  <Link href="/infrastructure" className="oswar-panel oswar-summary-link">
                    {criticalAlerts.length} condition{criticalAlerts.length === 1 ? "" : "s"} require attention
                    <span aria-hidden="true"> →</span>
                  </Link>
                )}
                {operationsRoute(section) && !error && (
                  <OperationsTable section={section as OperationsPage} rows={operations}
                    deadLetters={deadLetters} brokerDeadLetters={brokerDeadLetters} onUpdated={loadData} />
                )}
                {(operationsRoute(section) || section === "audit") && !error && (
                  <div className="platform-pagination">
                    <button className="oswar-btn" disabled={!offset} onClick={() => setOffset(offset - 30)}>Previous</button>
                    <span>Page {offset / 30 + 1}</span>
                    <button className="oswar-btn" disabled={(section === "audit" ? activity : operations).length < 30}
                      onClick={() => setOffset(offset + 30)}>Next</button>
                  </div>
                )}
                {section === "overview" && overview && (
                  <>
                    <section aria-label="Platform key metrics" className="oswar-kpi-grid">
                      {[
                        { label: "Active tenants", value: `${overview.tenants.active} / ${overview.tenants.total}`, href: "/tenants" },
                        { label: "Active connections", value: `${overview.integrations.active} / ${overview.integrations.total}`, href: "/integrations" },
                        { label: "Failed sync runs", value: overview.synchronization.failed_runs, href: "/synchronization" },
                        { label: "Pending approvals", value: overview.workflows.pending_approvals, href: "/workflows" },
                        { label: "Dead-letter events", value: overview.synchronization.dead_letter_events, href: "/alerts" },
                      ].map(({ label, value, href }) => (
                        <Link href={href} key={label} className="oswar-kpi-card">
                          <span className="oswar-kpi-label">{label}</span>
                          <strong className="oswar-kpi-value">{value}</strong>
                        </Link>
                      ))}
                    </section>
                    <section className="oswar-panel" aria-label="Recent activity summary">
                      <div className="oswar-panel-header">
                        <h2 className="oswar-panel-title">Recent activity</h2>
                        <Link className="oswar-btn" href="/audit">View audit log →</Link>
                      </div>
                      {activity.length === 0 ? <p className="platform-empty">No activity has been recorded.</p> : (
                        <ul className="platform-recent">
                          {activity.map((event) => (
                            <li key={event.id}>
                              <span><strong>{event.operation}</strong><small>{event.organization_name ?? "Organization"}</small></span>
                              <time dateTime={event.created_at}>{new Date(event.created_at).toLocaleString()}</time>
                            </li>
                          ))}
                        </ul>
                      )}
                    </section>
                  </>
                )}

                {(section === "infrastructure" && health) && (
                  <section className="oswar-panel" aria-label="Live infrastructure health">
                    <div className="oswar-panel-header">
                      <div>
                        <div className="oswar-panel-title">System &amp; Infrastructure Health</div>
                        <div className="oswar-panel-sub">
                          Live probes and Redis TTL process heartbeats (checked{" "}
                          {new Date(health.checked_at).toLocaleTimeString()})
                        </div>
                      </div>
                      <span className={`oswar-status-pill ${health.overall_status}`}>
                        {health.overall_status}
                      </span>
                    </div>
                    <div className="oswar-health-grid">
                      {health.services.map((svc) => (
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

                {(section === "tenants" && !error) && (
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

                {(section === "audit" && !error) && (
                  <section className="oswar-panel" aria-label="Recent platform activity">
                    <label className="platform-filter">Result
                      <select value={auditResult} onChange={(event) => { setOffset(0); setAuditResult(event.target.value); }}>
                        <option value="">All results</option><option value="success">Success</option>
                        <option value="failure">Failure</option>
                      </select>
                    </label>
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
                            <th>Actor</th>
                            <th>Resource</th>
                            <th>Correlation ID</th>
                            <th>Result</th>
                            <th>Details</th>
                          </tr>
                        </thead>
                        <tbody>
                          {activity.length === 0 && <tr><td colSpan={8}>No audit records match this page and filter.</td></tr>}
                          {activity.map((ev) => (
                            <tr key={ev.id}>
                              <td style={{ whiteSpace: "nowrap" }}>
                                {new Date(ev.created_at).toLocaleString()}
                              </td>
                              <td>{ev.organization_name || ev.organization_id}</td>
                              <td style={{ fontFamily: "monospace", fontSize: 12 }}>{ev.operation}</td>
                              <td>{ev.actor_user_id ?? "System"}</td>
                              <td>{ev.resource_id ?? "—"}</td>
                              <td>{ev.correlation_id}</td>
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
                {(section === "deletion_tickets" && !error) && (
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
