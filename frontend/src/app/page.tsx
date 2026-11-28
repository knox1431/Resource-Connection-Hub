"use client";

import React, { useEffect, useState } from "react";
import { OverviewResponse, RchApiError, apiRequest } from "@/lib/api";
import {
  AlertBanner,
  Button,
  LoadingState,
  PageHeader,
  SectionCard,
  StatusBadge,
} from "@/components/ui";

interface MetricMeta {
  label: string;
  hint: string;
  group: "platform" | "attention";
  alertTone?: "warn" | "danger";
}

const METRIC_CATALOG: Record<string, MetricMeta> = {
  active_members: {
    label: "Active Members",
    hint: "Users in active organization",
    group: "platform",
  },
  active_connector_manifests: {
    label: "Connector Manifests",
    hint: "Active capability definitions",
    group: "platform",
  },
  connections_total: {
    label: "Connections",
    hint: "Configured external endpoints",
    group: "platform",
  },
  sync_runs_total: {
    label: "Sync Runs",
    hint: "Recorded synchronization jobs",
    group: "platform",
  },
  workflows_total: {
    label: "Workflows",
    hint: "Cross-system executions",
    group: "platform",
  },
  workflows_awaiting_approval: {
    label: "Awaiting Approval",
    hint: "Workflows pending human sign-off",
    group: "attention",
    alertTone: "warn",
  },
  open_conflicts: {
    label: "Open Conflicts",
    hint: "Source-of-truth conflicts to review",
    group: "attention",
    alertTone: "warn",
  },
  dead_letter_events: {
    label: "Dead-Letter Events",
    hint: "Sync events requiring replay",
    group: "attention",
    alertTone: "danger",
  },
  audit_events_total: {
    label: "Audit Events",
    hint: "Recorded operational log entries",
    group: "attention",
  },
  audit_failures_total: {
    label: "Audit Failures",
    hint: "Failed or rejected operations",
    group: "attention",
    alertTone: "danger",
  },
};

function humanizeMetricKey(key: string): string {
  return key
    .split("_")
    .map((part) => (part ? part[0].toUpperCase() + part.slice(1) : ""))
    .join(" ");
}

function MetricTile({
  metricKey,
  value,
}: {
  metricKey: string;
  value: number;
}) {
  const meta = METRIC_CATALOG[metricKey];
  const label = meta?.label || humanizeMetricKey(metricKey);
  const hint = meta?.hint;
  const valueClass =
    value > 0 && meta?.alertTone === "danger"
      ? "is-alert"
      : value > 0 && meta?.alertTone === "warn"
        ? "is-warn"
        : value === 0
          ? "is-zero"
          : "";

  return (
    <div className="metric-card">
      <div className="metric-label">{label}</div>
      <div className={`metric-value ${valueClass}`.trim()}>{value}</div>
      {hint && <div className="metric-hint">{hint}</div>}
    </div>
  );
}

export default function OverviewPage() {
  const [data, setData] = useState<OverviewResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  async function fetchOverview() {
    setLoading(true);
    setError(null);
    try {
      const res = await apiRequest<OverviewResponse>("/api/v1/overview");
      setData(res);
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message} (corr: ${err.correlationId || "n/a"})`
          : "Failed to load overview metrics."
      );
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    fetchOverview();
  }, []);

  const metricEntries = data ? Object.entries(data.metrics) : [];
  const platformKeys = [
    "active_members",
    "active_connector_manifests",
    "connections_total",
    "sync_runs_total",
    "workflows_total",
  ];
  const attentionKeys = [
    "workflows_awaiting_approval",
    "open_conflicts",
    "dead_letter_events",
    "audit_events_total",
    "audit_failures_total",
  ];

  const platformMetrics = platformKeys
    .filter((k) => data && k in data.metrics)
    .map((k) => [k, data!.metrics[k]] as const);
  const attentionMetrics = attentionKeys
    .filter((k) => data && k in data.metrics)
    .map((k) => [k, data!.metrics[k]] as const);
  const extraMetrics = metricEntries.filter(
    ([k]) => !platformKeys.includes(k) && !attentionKeys.includes(k)
  );

  return (
    <div>
      <PageHeader
        title="Overview"
        subtitle="Live organization operational status, exception counts, and core infrastructure health."
        actions={
          <Button variant="secondary" loading={loading} onClick={fetchOverview}>
            Refresh
          </Button>
        }
      />

      {error && (
        <AlertBanner
          tone="error"
          title="Unable to load overview"
          message={error}
          onDismiss={() => setError(null)}
        />
      )}

      {loading && !data ? (
        <LoadingState label="Loading live backend metrics..." />
      ) : (
        data && (
          <>
            <SectionCard
              title="Active Organization"
              subtitle="All connections, synchronization pipelines, workflows, and audit logs are scoped to this tenant."
            >
              <div className="grid grid-3">
                <div>
                  <div className="label">Organization Name</div>
                  <div
                    className="cell-primary"
                    style={{ marginTop: 4, fontSize: 15 }}
                  >
                    {data.organization.name}
                  </div>
                </div>
                <div>
                  <div className="label">Slug</div>
                  <div
                    className="mono"
                    style={{ marginTop: 4, color: "var(--text-secondary)" }}
                  >
                    {data.organization.slug}
                  </div>
                </div>
                <div>
                  <div className="label">Your Role</div>
                  <div style={{ marginTop: 6 }}>
                    <StatusBadge tone="info">{data.organization.role}</StatusBadge>
                  </div>
                </div>
              </div>
            </SectionCard>

            {platformMetrics.length > 0 && (
              <section style={{ marginBottom: 20 }}>
                <div
                  className="section-title"
                  style={{ marginBottom: 12, fontSize: 13.5, color: "var(--text-secondary)" }}
                >
                  Platform &amp; Operations
                </div>
                <div className="grid grid-5">
                  {platformMetrics.map(([key, value]) => (
                    <MetricTile key={key} metricKey={key} value={value} />
                  ))}
                </div>
              </section>
            )}

            {attentionMetrics.length > 0 && (
              <section style={{ marginBottom: 20 }}>
                <div
                  className="section-title"
                  style={{ marginBottom: 12, fontSize: 13.5, color: "var(--text-secondary)" }}
                >
                  Governance, Exceptions &amp; Audit
                </div>
                <div className="grid grid-5">
                  {attentionMetrics.map(([key, value]) => (
                    <MetricTile key={key} metricKey={key} value={value} />
                  ))}
                </div>
              </section>
            )}

            {extraMetrics.length > 0 && (
              <section style={{ marginBottom: 20 }}>
                <div
                  className="section-title"
                  style={{ marginBottom: 12, fontSize: 13.5, color: "var(--text-secondary)" }}
                >
                  Additional Metrics
                </div>
                <div className="grid grid-4">
                  {extraMetrics.map(([key, value]) => (
                    <MetricTile key={key} metricKey={key} value={value} />
                  ))}
                </div>
              </section>
            )}

            <SectionCard
              title="Core Infrastructure"
              subtitle="Live connectivity status of backing persistence, caching, and durable messaging services."
            >
              <div className="infra-grid">
                {Object.entries(data.infrastructure).map(([service, ok]) => (
                  <div className="infra-item" key={service}>
                    <span className="infra-name">{service}</span>
                    <StatusBadge tone={ok ? "ok" : "danger"} dot>
                      {ok ? "Connected" : "Unavailable"}
                    </StatusBadge>
                  </div>
                ))}
              </div>
            </SectionCard>
          </>
        )
      )}
    </div>
  );
}
