"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  AuditEventItem,
  AuditEventListResponse,
  IdentityAmbiguityListResponse,
  OverviewResponse,
  RchApiError,
  apiRequest,
} from "@/lib/api";
import { getActiveRole, isOperatorRole } from "@/lib/rbac";
import {
  AlertBanner,
  Button,
  CollapsiblePanel,
  EmptyState,
  LearnMore,
  LoadingState,
  PageHeader,
  SectionCard,
  StatusBadge,
  Tooltip,
  statusTone,
} from "@/components/ui";

function formatRelative(iso: string): string {
  const diffSec = Math.max(
    0,
    Math.floor((Date.now() - new Date(iso).getTime()) / 1000)
  );
  if (diffSec < 60) return `${diffSec}s ago`;
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  return new Date(iso).toLocaleDateString();
}

export default function HomePage() {
  const role = getActiveRole();
  const canReviewIdentity = isOperatorRole(role);

  const [data, setData] = useState<OverviewResponse | null>(null);
  const [openAmbiguities, setOpenAmbiguities] = useState<number | null>(null);
  const [recentEvents, setRecentEvents] = useState<AuditEventItem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const fetchOverview = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [res, ambRes, auditRes] = await Promise.all([
        apiRequest<OverviewResponse>("/api/v1/overview"),
        canReviewIdentity
          ? apiRequest<IdentityAmbiguityListResponse>(
              "/api/v1/identity-resolution/ambiguities?status=open&limit=1"
            ).catch(() => null)
          : Promise.resolve(null),
        apiRequest<AuditEventListResponse>("/api/v1/audit-events?limit=4").catch(
          () => null
        ),
      ]);
      setData(res);
      setOpenAmbiguities(ambRes ? ambRes.total : null);
      setRecentEvents(auditRes ? auditRes.items : []);
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `Could not load workspace summary: ${err.message}`
          : "Could not reach the server. Please refresh."
      );
    } finally {
      setLoading(false);
    }
  }, [canReviewIdentity]);

  useEffect(() => {
    fetchOverview();
  }, [fetchOverview]);

  const infraHealthy = data
    ? Object.values(data.infrastructure).every(Boolean)
    : false;
  const openConflicts = data?.metrics.open_conflicts ?? 0;
  const deadLetters = data?.metrics.dead_letter_events ?? 0;
  const awaitingApproval = data?.metrics.workflows_awaiting_approval ?? 0;
  const connectionsTotal = data?.metrics.connections_total ?? 0;
  const ambiguityCount = canReviewIdentity ? (openAmbiguities ?? 0) : 0;
  const attentionCount =
    openConflicts + deadLetters + ambiguityCount + awaitingApproval;

  // Single prioritized recommended action based on actual organization state
  const recommendedAction =
    connectionsTotal === 0
      ? {
          title: "Connect your first business system",
          summary:
            "Link HubSpot, ERPNext, Odoo, or a local test system to start syncing records.",
          cta: "Connect your first business system",
          href: "/connections",
          learnMore:
            "Connecting a system lets RCH read your customers, products, and inventory safely without changing your existing tools.",
        }
      : awaitingApproval > 0
        ? {
            title: `${awaitingApproval} purchase approval${awaitingApproval === 1 ? "" : "s"} waiting`,
            summary: "Review and approve or reject pending order requests.",
            cta: "Review approvals",
            href: "/workflows",
            learnMore:
              "Orders with stock shortages pause for human sign-off before any purchase request is sent.",
          }
        : ambiguityCount > 0
          ? {
              title: `${ambiguityCount} matching record${ambiguityCount === 1 ? "" : "s"} to review`,
              summary:
                "Confirm whether incoming records match existing customers or vendors.",
              cta: "Review matches",
              href: "/identity-review",
              learnMore:
                "Reviewing matches prevents duplicate customers or vendors when two systems spell a name slightly differently.",
            }
          : openConflicts > 0
            ? {
                title: `${openConflicts} data conflict${openConflicts === 1 ? "" : "s"} to resolve`,
                summary:
                  "Two connected systems disagree on a value such as stock quantity.",
                cta: "Resolve conflicts",
                href: "/stock-policies",
                learnMore:
                  "Your source-of-truth rules protect inventory and order amounts from being overwritten silently.",
              }
            : deadLetters > 0
              ? {
                  title: `${deadLetters} failed update${deadLetters === 1 ? "" : "s"} need attention`,
                  summary:
                    "Some data updates could not finish and are ready to inspect or retry.",
                  cta: "Inspect failed updates",
                  href: "/sync",
                  learnMore:
                    "Failed updates are saved safely so no record is lost while you fix a connection or retry.",
                }
              : {
                  title: "Everything is up to date",
                  summary:
                    "Browse your synced customers, products, and inventory.",
                  cta: "View business records",
                  href: "/catalog",
                  learnMore:
                    "Use the left menu anytime to check inventory, run data updates, or review team activity.",
                };

  return (
    <div>
      {/* 1. Page title and organization context */}
      <PageHeader
        variant="hero"
        eyebrow="Resource Coordination Hub"
        title="Home"
        subtitle={
          data
            ? `${data.organization.name} · ${data.organization.role}`
            : "Workspace summary"
        }
        actions={
          <Button variant="secondary" loading={loading} onClick={fetchOverview}>
            Refresh
          </Button>
        }
      />

      {error && (
        <AlertBanner
          tone="error"
          title="Unable to load workspace"
          message={error}
          onDismiss={() => setError(null)}
        />
      )}

      {loading && !data ? (
        <LoadingState label="Checking your workspace..." />
      ) : (
        data && (
          <>
            {/* 2. Overall system health · 3. Connected systems · 4. Items requiring attention */}
            <section
              className="grid grid-3"
              aria-label="Key status"
              style={{ marginBottom: 20 }}
            >
              <div className="metric-card">
                <div className="metric-label">
                  System health
                  <Tooltip text="Shows whether core RCH services (database, cache, and queue) are online." />
                </div>
                <div style={{ marginTop: 10 }}>
                  <StatusBadge tone={infraHealthy ? "ok" : "danger"} dot>
                    {infraHealthy ? "Everything is working" : "Service issue"}
                  </StatusBadge>
                </div>
              </div>

              <Link href="/connections" className="metric-card">
                <div className="metric-label">
                  Connected systems
                  <Tooltip text="External business apps linked to this workspace, such as HubSpot, ERPNext, or Odoo." />
                </div>
                <div className="metric-value">{connectionsTotal}</div>
              </Link>

              <Link
                href={
                  attentionCount > 0 ? recommendedAction.href : "/workflows"
                }
                className="metric-card"
              >
                <div className="metric-label">
                  Needs attention
                  <Tooltip text="Pending approvals, duplicate match reviews, data conflicts, or failed updates waiting for you." />
                </div>
                <div
                  className={`metric-value ${attentionCount > 0 ? "warn" : "ok"}`}
                >
                  {attentionCount}
                </div>
              </Link>
            </section>

            {/* 5. One prominent recommended next action */}
            <div style={{ marginBottom: 20 }}>
              <SectionCard
                title={recommendedAction.title}
                subtitle={recommendedAction.summary}
                actions={
                  <Link href={recommendedAction.href} className="btn">
                    {recommendedAction.cta}
                  </Link>
                }
              >
                {attentionCount > 0 && (
                  <div
                    className="row"
                    style={{ flexWrap: "wrap", gap: 8, marginBottom: 8 }}
                  >
                    {awaitingApproval > 0 && (
                      <Link href="/workflows" className="badge badge-warn">
                        {awaitingApproval} approval
                        {awaitingApproval === 1 ? "" : "s"}
                      </Link>
                    )}
                    {ambiguityCount > 0 && (
                      <Link href="/identity-review" className="badge badge-warn">
                        {ambiguityCount} match
                        {ambiguityCount === 1 ? "" : "es"} to review
                      </Link>
                    )}
                    {openConflicts > 0 && (
                      <Link href="/stock-policies" className="badge badge-warn">
                        {openConflicts} conflict
                        {openConflicts === 1 ? "" : "s"}
                      </Link>
                    )}
                    {deadLetters > 0 && (
                      <Link href="/sync" className="badge badge-danger">
                        {deadLetters} failed update
                        {deadLetters === 1 ? "" : "s"}
                      </Link>
                    )}
                  </div>
                )}
                <LearnMore>{recommendedAction.learnMore}</LearnMore>
              </SectionCard>
            </div>

            {/* 6. A small amount of recent activity */}
            <div style={{ marginBottom: 20 }}>
              <SectionCard
                title="Recent activity"
                actions={
                  <Link href="/audit" className="btn btn-ghost btn-sm">
                    View all →
                  </Link>
                }
              >
                {recentEvents.length === 0 ? (
                  <EmptyState
                    title="No recent activity yet"
                    description="Actions will appear here once you connect a system or update records."
                  />
                ) : (
                  <div className="stack-sm">
                    {recentEvents.map((ev) => (
                      <div className="infra-item" key={ev.id}>
                        <div style={{ minWidth: 0 }}>
                          <div
                            style={{
                              fontSize: 13.5,
                              fontWeight: 500,
                              color: "var(--text-primary)",
                            }}
                          >
                            {ev.operation}
                          </div>
                          {ev.message && (
                            <div
                              className="section-subtitle"
                              style={{ marginTop: 2 }}
                            >
                              {ev.message}
                            </div>
                          )}
                        </div>
                        <div className="row" style={{ flexShrink: 0 }}>
                          <StatusBadge tone={statusTone(ev.result)}>
                            {ev.result}
                          </StatusBadge>
                          <span className="section-subtitle mono">
                            {formatRelative(ev.created_at)}
                          </span>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </SectionCard>
            </div>

            {/* Expandable Advanced settings for administrators */}
            <CollapsiblePanel
              title="Advanced settings"
              subtitle="Background service status and technical counts."
              badge={<StatusBadge tone="neutral">For Administrators</StatusBadge>}
              defaultOpen={false}
            >
              <div className="stack-sm">
                {Object.entries(data.infrastructure).map(([service, ok]) => (
                  <div className="infra-item" key={service}>
                    <span className="infra-name">{service}</span>
                    <StatusBadge tone={ok ? "ok" : "danger"} dot>
                      {ok ? "Connected" : "Unavailable"}
                    </StatusBadge>
                  </div>
                ))}
                <div className="infra-item">
                  <span className="infra-name">Team members</span>
                  <span className="mono">
                    {data.metrics.active_members ?? 0}
                  </span>
                </div>
                <div className="infra-item">
                  <span className="infra-name">Connector manifests</span>
                  <span className="mono">
                    {data.metrics.active_connector_manifests ?? 0}
                  </span>
                </div>
              </div>
            </CollapsiblePanel>
          </>
        )
      )}
    </div>
  );
}
