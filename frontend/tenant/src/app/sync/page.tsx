"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import {
  ConnectionItem,
  RchApiError,
  SyncEventItem,
  SyncRunItem,
  apiRequest,
} from "@/lib/api";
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
import { getActiveRole, isOperatorRole } from "@/lib/rbac";

export default function SynchronizationActivityPage() {
  const [connections, setConnections] = useState<ConnectionItem[]>([]);
  const [runs, setRuns] = useState<SyncRunItem[]>([]);
  const [events, setEvents] = useState<SyncEventItem[]>([]);
  const [statusFilter, setStatusFilter] = useState("");

  const [connId, setConnId] = useState("");
  const [mode, setMode] = useState("manual");
  const [resourceOp, setResourceOp] = useState("list_customers");
  const [externalResource, setExternalResource] = useState("customers");
  const [canonicalEntity, setCanonicalEntity] = useState("customer");

  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [triggering, setTriggering] = useState(false);
  const [dispatching, setDispatching] = useState(false);
  const [replayingId, setReplayingId] = useState<string | null>(null);

  async function loadAll() {
    setLoading(true);
    setError(null);
    try {
      const evQuery = statusFilter
        ? `?status=${encodeURIComponent(statusFilter)}`
        : "";
      const [cData, rData, eData] = await Promise.all([
        apiRequest<ConnectionItem[]>("/api/v1/connections"),
        apiRequest<SyncRunItem[]>("/api/v1/sync/runs"),
        apiRequest<SyncEventItem[]>(`/api/v1/sync/events${evQuery}`),
      ]);
      setConnections(cData);
      setRuns(rData);
      setEvents(eData);
      if (!connId && cData.length > 0) setConnId(cData[0].id);
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? err.message
          : "Failed to load sync activity."
      );
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadAll();
  }, [statusFilter]);

  async function handleTriggerSync(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setTriggering(true);
    try {
      const res = await apiRequest<SyncRunItem>("/api/v1/sync/runs", {
        method: "POST",
        body: {
          connection_id: connId,
          mode,
          resource_operation_name: resourceOp,
          external_resource: externalResource,
          canonical_entity_type: canonicalEntity,
          process_immediately: true,
        },
      });
      await loadAll();
      if (res.status === "failed" || res.status === "partial_failure") {
        setError(res.error_message || `Synchronization ${res.status.replaceAll("_", " ")}. Check the run details.`);
      } else {
        setNotice(
          `Sync run (${res.mode}) is ${res.status}: ${res.events_processed} processed, ${res.events_deduplicated} deduplicated, ${res.events_dead_lettered} dead-lettered.`
        );
      }
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `[${err.category}] ${err.message}`
          : "Sync trigger failed."
      );
    } finally {
      setTriggering(false);
    }
  }

  async function handleReplay(eventId: string) {
    setError(null);
    setNotice(null);
    setReplayingId(eventId);
    try {
      const res = await apiRequest<SyncEventItem>(
        `/api/v1/sync/events/${eventId}/replay`,
        { method: "POST" }
      );
      setNotice(
        `Replayed event ${res.external_record_id}: status=${res.status}.`
      );
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Replay failed.");
    } finally {
      setReplayingId(null);
    }
  }

  async function handleDispatchOutbox() {
    setError(null);
    setNotice(null);
    setDispatching(true);
    try {
      const res = await apiRequest<{ published: number }>(
        "/api/v1/sync/outbox/dispatch",
        { method: "POST" }
      );
      setNotice(
        `Dispatched ${res.published} pending outbox events to RabbitMQ.`
      );
    } catch (err) {
      setError(
        err instanceof RchApiError ? err.message : "Outbox dispatch failed."
      );
    } finally {
      setDispatching(false);
    }
  }

  const canOperate = isOperatorRole(getActiveRole());
  const awaitingReviewCount = events.filter(
    (ev) => ev.status === "awaiting_review"
  ).length;

  return (
    <div>
      <PageHeader
        eyebrow="Operations"
        title="Synchronization"
        subtitle="Run data updates and review or retry any updates that failed."
        actions={
          <>
            {canOperate && (
              <Button
                variant="secondary"
                loading={dispatching}
                onClick={handleDispatchOutbox}
              >
                Dispatch Outbox
              </Button>
            )}
            <Button variant="secondary" loading={loading} onClick={loadAll}>
              Refresh
            </Button>
          </>
        }
      />

      {awaitingReviewCount > 0 && (
        <div style={{ marginBottom: 16 }}>
          <AlertBanner
            tone="warning"
            title={`${awaitingReviewCount} event${awaitingReviewCount === 1 ? "" : "s"} awaiting identity review`}
            message="Ambiguous customer or vendor matches paused ingestion to prevent silent duplicates. Open Identity Review to resolve matches."
          />
          <div style={{ marginTop: 8 }}>
            <Link href="/identity-review" className="btn btn-primary btn-sm">
              Review Matches &rarr;
            </Link>
          </div>
        </div>
      )}

      {error && (
        <AlertBanner
          tone="error"
          title="Synchronization error"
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
        title="Trigger Synchronization Run"
        subtitle="Select a connection, sync mode, active integration operation, and target canonical entity."
      >
        {connections.length === 0 && !loading ? (
          <EmptyState
            title="No connections configured"
            description="Create and configure an integration connection before triggering synchronization runs."
          />
        ) : (
          <form onSubmit={handleTriggerSync} className="stack">
            <div className="grid grid-3">
              <div className="field">
                <label className="label" htmlFor="sync-conn">
                  Connection
                </label>
                <select
                  id="sync-conn"
                  className="select"
                  value={connId}
                  onChange={(e) => setConnId(e.target.value)}
                >
                  {connections.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label className="label" htmlFor="sync-mode">
                  Sync Mode
                </label>
                <select
                  id="sync-mode"
                  className="select"
                  value={mode}
                  onChange={(e) => setMode(e.target.value)}
                >
                  <option value="manual">manual</option>
                  <option value="backfill">backfill</option>
                  <option value="reconciliation">reconciliation</option>
                  <option value="scheduled_poll">scheduled_poll</option>
                </select>
              </div>
              <div className="field">
                <label className="label" htmlFor="sync-op">
                  Definition Operation Name
                </label>
                <input
                  id="sync-op"
                  className="input mono"
                  value={resourceOp}
                  onChange={(e) => setResourceOp(e.target.value)}
                />
              </div>
              <div className="field">
                <label className="label" htmlFor="sync-ext">
                  External Resource
                </label>
                <input
                  id="sync-ext"
                  className="input mono"
                  value={externalResource}
                  onChange={(e) => setExternalResource(e.target.value)}
                />
              </div>
              <div className="field">
                <label className="label" htmlFor="sync-entity">
                  Canonical Entity
                </label>
                <select
                  id="sync-entity"
                  className="select"
                  value={canonicalEntity}
                  onChange={(e) => setCanonicalEntity(e.target.value)}
                >
                  <option value="customer">customer</option>
                  <option value="product">product</option>
                  <option value="inventory_balance">inventory_balance</option>
                  <option value="sales_order">sales_order</option>
                  <option value="vendor">vendor</option>
                </select>
              </div>
            </div>
            <div className="form-footer">
              {canOperate ? (
                <Button type="submit" loading={triggering} disabled={!connId}>
                  Run Synchronization
                </Button>
              ) : (
                <span className="cell-muted">
                  Operator role or higher required to trigger synchronization runs.
                </span>
              )}
            </div>
          </form>
        )}
      </SectionCard>

      <SectionCard
        title="Sync Runs"
        count={runs.length}
        subtitle="Execution history showing processed, deduplicated, and dead-lettered event counts."
      >
        {loading && runs.length === 0 ? (
          <LoadingState label="Loading synchronization runs..." />
        ) : runs.length === 0 ? (
          <EmptyState
            title="No synchronization runs recorded"
            description="Trigger a manual, backfill, or reconciliation run above to ingest and normalize external records."
          />
        ) : (
          <TableWrap>
            <table className="table">
              <thead>
                <tr>
                  <th>Mode &amp; Resource</th>
                  <th>Status</th>
                  <th>Processed / Dedup / DLQ</th>
                  <th>Cursor</th>
                  <th>Correlation ID</th>
                </tr>
              </thead>
              <tbody>
                {runs.map((r) => (
                  <tr key={r.id}>
                    <td>
                      <div className="mono cell-primary">
                        {r.external_resource} &rarr; {r.canonical_entity_type}
                      </div>
                      <div className="cell-muted" style={{ marginTop: 2 }}>
                        mode: <span className="mono">{r.mode}</span>
                      </div>
                    </td>
                    <td>
                      <StatusBadge tone={statusTone(r.status)} dot>
                        {r.status}
                      </StatusBadge>
                    </td>
                    <td className="mono">
                      <span>{r.events_processed}</span>
                      <span className="cell-muted"> / </span>
                      <span>{r.events_deduplicated}</span>
                      <span className="cell-muted"> / </span>
                      <span
                        style={{
                          color:
                            r.events_dead_lettered > 0
                              ? "var(--danger)"
                              : undefined,
                          fontWeight: r.events_dead_lettered > 0 ? 600 : 400,
                        }}
                      >
                        {r.events_dead_lettered}
                      </span>
                    </td>
                    <td className="mono cell-muted">{r.cursor_after || "—"}</td>
                    <td className="mono cell-muted cell-wrap">
                      {r.correlation_id}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        )}
      </SectionCard>

      <SectionCard
        title="Sync Events & Dead-Letter Queue"
        count={events.length}
        subtitle="Inspect per-record ingestion attempts and replay retrying or dead-lettered events."
        actions={
          <select
            aria-label="Filter sync events by status"
            className="select"
            style={{ width: 200 }}
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
          >
            <option value="">All statuses</option>
            <option value="awaiting_review">awaiting_review</option>
            <option value="dead_lettered">dead_lettered</option>
            <option value="retrying">retrying</option>
            <option value="processed">processed</option>
            <option value="loop_prevented">loop_prevented</option>
            <option value="pending">pending</option>
          </select>
        }
      >
        {loading && events.length === 0 ? (
          <LoadingState label="Loading sync events..." />
        ) : events.length === 0 ? (
          <EmptyState
            title="No sync events match this filter"
            description={
              statusFilter
                ? `No events currently have status "${statusFilter}". Clear the status filter to inspect all events.`
                : "Events will appear here after synchronization runs or inbound webhooks are processed."
            }
          />
        ) : (
          <TableWrap>
            <table className="table">
              <thead>
                <tr>
                  <th>Record</th>
                  <th>Mode</th>
                  <th>Status</th>
                  <th>Attempts / Replays</th>
                  <th>Last Error</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {events.map((ev) => (
                  <tr key={ev.id}>
                    <td className="mono cell-primary">
                      {ev.external_resource}:{ev.external_record_id}
                    </td>
                    <td className="mono">{ev.source_mode}</td>
                    <td>
                      <StatusBadge tone={statusTone(ev.status)} dot>
                        {ev.status}
                      </StatusBadge>
                    </td>
                    <td className="mono">
                      {ev.attempt_count}/{ev.max_attempts}
                      <span className="cell-muted">
                        {" "}
                        (replays: {ev.replay_count})
                      </span>
                    </td>
                    <td className="cell-muted cell-wrap">
                      {ev.last_error_message || "—"}
                    </td>
                    <td>
                      {ev.status === "awaiting_review" && (
                        <Link
                          href="/identity-review"
                          className="btn btn-secondary btn-sm"
                        >
                          Review Match
                        </Link>
                      )}
                      {canOperate &&
                        (ev.status === "dead_lettered" ||
                          ev.status === "retrying") && (
                          <Button
                            size="sm"
                            loading={replayingId === ev.id}
                            onClick={() => handleReplay(ev.id)}
                          >
                            Replay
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
    </div>
  );
}
