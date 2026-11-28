"use client";

import React, { useEffect, useState } from "react";
import {
  ConnectionItem,
  RchApiError,
  SyncEventItem,
  SyncRunItem,
  apiRequest,
} from "@/lib/api";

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

  async function loadAll() {
    setError(null);
    try {
      const evQuery = statusFilter ? `?status=${encodeURIComponent(statusFilter)}` : "";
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
      setError(err instanceof RchApiError ? err.message : "Failed to load sync activity.");
    }
  }

  useEffect(() => {
    loadAll();
  }, [statusFilter]);

  async function handleTriggerSync(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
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
      setNotice(
        `Sync run ${res.mode} finished (${res.status}): ${res.events_processed} processed, ${res.events_deduplicated} deduplicated, ${res.events_dead_lettered} dead-lettered.`
      );
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `[${err.category}] ${err.message}`
          : "Sync trigger failed."
      );
    }
  }

  async function handleReplay(eventId: string) {
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<SyncEventItem>(
        `/api/v1/sync/events/${eventId}/replay`,
        { method: "POST" }
      );
      setNotice(`Replayed event ${res.external_record_id}: status=${res.status}.`);
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Replay failed.");
    }
  }

  async function handleDispatchOutbox() {
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<{ published: number }>(
        "/api/v1/sync/outbox/dispatch",
        { method: "POST" }
      );
      setNotice(`Dispatched ${res.published} pending outbox events to RabbitMQ.`);
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Outbox dispatch failed.");
    }
  }

  return (
    <div>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          marginBottom: 12,
        }}
      >
        <div>
          <h1 style={{ margin: 0 }}>Synchronization activity</h1>
          <p style={{ color: "var(--muted)", margin: "4px 0 0" }}>
            Unified at-least-once synchronization pipeline with idempotent deduplication,
            transactional outbox, dead-letter handling, and operator replay.
          </p>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          <button className="btn btn-secondary" onClick={handleDispatchOutbox}>
            Dispatch Outbox
          </button>
          <button className="btn btn-secondary" onClick={loadAll}>
            Refresh
          </button>
        </div>
      </div>

      {error && <div className="error-box">{error}</div>}
      {notice && (
        <div className="card" style={{ borderColor: "var(--ok)" }}>
          {notice}
        </div>
      )}

      <div className="card">
        <h2 style={{ marginTop: 0, fontSize: 16 }}>Trigger Synchronization Run</h2>
        <form onSubmit={handleTriggerSync} className="grid grid-3">
          <div>
            <label className="label">Connection</label>
            <select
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
          <div>
            <label className="label">Mode</label>
            <select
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
          <div>
            <label className="label">Definition Operation Name</label>
            <input
              className="input mono"
              value={resourceOp}
              onChange={(e) => setResourceOp(e.target.value)}
            />
          </div>
          <div>
            <label className="label">External Resource</label>
            <input
              className="input mono"
              value={externalResource}
              onChange={(e) => setExternalResource(e.target.value)}
            />
          </div>
          <div>
            <label className="label">Canonical Entity</label>
            <select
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
          <div style={{ display: "flex", alignItems: "flex-end" }}>
            <button className="btn" type="submit" disabled={!connId}>
              Run Synchronization
            </button>
          </div>
        </form>
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0, fontSize: 16 }}>Sync Runs ({runs.length})</h2>
        {runs.length === 0 ? (
          <div style={{ color: "var(--muted)" }}>No sync runs recorded yet.</div>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Mode & Resource</th>
                <th>Status</th>
                <th>Processed / Dedup / DLQ</th>
                <th>Cursor</th>
                <th>Correlation</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.id}>
                  <td className="mono">
                    {r.mode}: {r.external_resource} -&gt; {r.canonical_entity_type}
                  </td>
                  <td>
                    <span
                      className={`badge ${
                        r.status === "completed"
                          ? "badge-ok"
                          : r.status === "failed"
                            ? "badge-danger"
                            : "badge-warn"
                      }`}
                    >
                      {r.status}
                    </span>
                  </td>
                  <td className="mono">
                    {r.events_processed} / {r.events_deduplicated} / {r.events_dead_lettered}
                  </td>
                  <td className="mono">{r.cursor_after || "-"}</td>
                  <td className="mono">{r.correlation_id}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <div className="card">
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            marginBottom: 12,
          }}
        >
          <h2 style={{ margin: 0, fontSize: 16 }}>
            Sync Events & Dead-Letter Queue ({events.length})
          </h2>
          <select
            className="select"
            style={{ width: 200 }}
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
          >
            <option value="">All statuses</option>
            <option value="dead_lettered">dead_lettered</option>
            <option value="retrying">retrying</option>
            <option value="processed">processed</option>
            <option value="loop_prevented">loop_prevented</option>
            <option value="pending">pending</option>
          </select>
        </div>

        {events.length === 0 ? (
          <div style={{ color: "var(--muted)" }}>No sync events match the current filter.</div>
        ) : (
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
                  <td className="mono">
                    {ev.external_resource}:{ev.external_record_id}
                  </td>
                  <td className="mono">{ev.source_mode}</td>
                  <td>
                    <span
                      className={`badge ${
                        ev.status === "processed" || ev.status === "loop_prevented"
                          ? "badge-ok"
                          : ev.status === "dead_lettered"
                            ? "badge-danger"
                            : "badge-warn"
                      }`}
                    >
                      {ev.status}
                    </span>
                  </td>
                  <td className="mono">
                    {ev.attempt_count}/{ev.max_attempts} (replays: {ev.replay_count})
                  </td>
                  <td style={{ fontSize: 12, color: "var(--muted)" }}>
                    {ev.last_error_message || "-"}
                  </td>
                  <td>
                    {(ev.status === "dead_lettered" || ev.status === "retrying") && (
                      <button
                        className="btn"
                        onClick={() => handleReplay(ev.id)}
                      >
                        Replay
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
