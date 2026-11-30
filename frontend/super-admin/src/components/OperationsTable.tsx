"use client";

import { useState } from "react";
import { adminApiRequest } from "@/lib/admin-api";

const columns = {
  integrations: [["tenant", "Tenant"], ["name", "Connection"], ["provider", "Provider"], ["auth_method", "Authentication"], ["status", "Status"], ["health", "Health"], ["checked_at", "Last checked"]],
  synchronization: [["tenant", "Tenant"], ["connection", "Connection"], ["resource", "Resource"], ["status", "Status"], ["processed", "Processed"], ["failed", "Failed"], ["dead_lettered", "Dead letters"], ["started_at", "Started"]],
  workflows: [["tenant", "Tenant"], ["workflow", "Workflow"], ["status", "Status"], ["checkpoint", "Checkpoint"], ["started_at", "Started"], ["completed_at", "Completed"]],
  alerts: [["tenant", "Tenant"], ["resource", "Resource"], ["category", "Failure category"], ["attempts", "Attempts"], ["status", "Review status"], ["event_status", "Sync event status"], ["observed_at", "Last event update"], ["snoozed_until", "Snoozed until"]],
} as const;

export type OperationsPage = keyof typeof columns;
export type OperationRow = { id: string } & Record<string, string | number | null>;

export function operationsRoute(section: string): section is OperationsPage {
  return Object.hasOwn(columns, section);
}

const descriptions: Record<OperationsPage, string> = {
  integrations: "Monitor connections and their most recent health check across tenants.",
  synchronization: "Review incoming and outgoing sync runs and their recorded outcomes.",
  workflows: "Track workflow executions and approvals across tenants.",
  alerts: "Review dead-letter incidents. These actions record platform follow-up without replaying sync events.",
};

function display(value: OperationRow[string], key: string) {
  if (value === null || value === undefined) return "—";
  if ((key.endsWith("_at") || key.endsWith("_until")) && typeof value === "string") {
    return new Date(value).toLocaleString();
  }
  return typeof value === "string" ? value.replaceAll("_", " ") : value;
}

export function OperationsTable({ section, rows, deadLetters, brokerDeadLetters, onUpdated }: {
  section: OperationsPage;
  rows: OperationRow[];
  deadLetters: number | null;
  brokerDeadLetters: number | null;
  onUpdated: () => Promise<void>;
}) {
  const [updating, setUpdating] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function update(eventId: string, action: string) {
    setUpdating(true);
    setError(null);
    try {
      await adminApiRequest(`/api/v1/super-admin/alerts/${eventId}/${action}`, { method: "POST" });
      await onUpdated();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Incident update failed.");
    } finally {
      setUpdating(false);
    }
  }

  return (
    <section className="oswar-panel" aria-label={section}>
      <div className="oswar-panel-header">
        <p className="oswar-panel-sub">{descriptions[section]}</p>
        {section === "synchronization" && (
          <div className="platform-actions">
            <span className="oswar-status-pill">{deadLetters} recorded dead-letter events</span>
            <span className="oswar-status-pill">{brokerDeadLetters === null ? "Broker depth unavailable" : `${brokerDeadLetters} waiting in the broker DLQ`}</span>
          </div>
        )}
      </div>
      {error && <p role="alert" className="platform-error">{error}</p>}
      {rows.length === 0 ? <p className="platform-empty">No {section === "alerts" ? "incidents" : "records"} on this page.</p> : (
        <div className="oswar-table-wrap">
          <table className="oswar-table">
            <thead><tr>
              {columns[section].map(([key, label]) => <th scope="col" key={key}>{label}</th>)}
              {section === "alerts" && <th scope="col">Review actions</th>}
            </tr></thead>
            <tbody>
              {rows.map((row) => <tr key={row.id}>
                {columns[section].map(([key]) => <td key={key}>{display(row[key], key)}</td>)}
                {section === "alerts" && (
                  <td><div className="platform-actions">
                    <button type="button" className="oswar-btn" disabled={updating || row.status === "acknowledged"} onClick={() => update(row.id, "acknowledge")}>Acknowledge</button>
                    <button type="button" className="oswar-btn" disabled={updating || row.status === "snoozed"} onClick={() => update(row.id, "snooze")}>Snooze 1 hour</button>
                    <button type="button" className="oswar-btn" disabled={updating || row.status === "dismissed"} onClick={() => update(row.id, "dismiss")}>Dismiss</button>
                    <button type="button" className="oswar-btn" disabled={updating || row.status === "resolved"} onClick={() => update(row.id, "resolve")}>Resolve</button>
                  </div></td>
                )}
              </tr>)}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
