"use client";

import React, { useEffect, useState } from "react";
import {
  ConnectionItem,
  RchApiError,
  WorkflowExecutionItem,
  apiRequest,
} from "@/lib/api";

interface SalesOrderSummary {
  id: string;
  order_number: string;
  status: string;
  total_amount: number;
}

export default function WorkflowExecutionPage() {
  const [executions, setExecutions] = useState<WorkflowExecutionItem[]>([]);
  const [connections, setConnections] = useState<ConnectionItem[]>([]);
  const [salesOrders, setSalesOrders] = useState<SalesOrderSummary[]>([]);

  const [salesOrderId, setSalesOrderId] = useState("");
  const [inventoryConnId, setInventoryConnId] = useState("");
  const [procurementConnId, setProcurementConnId] = useState("");

  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function loadAll() {
    setError(null);
    try {
      const [wfData, cData, soData] = await Promise.all([
        apiRequest<WorkflowExecutionItem[]>("/api/v1/workflows/executions"),
        apiRequest<ConnectionItem[]>("/api/v1/connections"),
        apiRequest<SalesOrderSummary[]>("/api/v1/canonical/sales-orders"),
      ]);
      setExecutions(wfData);
      setConnections(cData);
      setSalesOrders(soData);
      if (!inventoryConnId && cData.length > 0) setInventoryConnId(cData[0].id);
      if (!procurementConnId && cData.length > 0) setProcurementConnId(cData[0].id);
      if (!salesOrderId && soData.length > 0) setSalesOrderId(soData[0].id);
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Failed to load workflows.");
    }
  }

  useEffect(() => {
    loadAll();
  }, []);

  async function handleStartWorkflow(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    try {
      const wf = await apiRequest<WorkflowExecutionItem>(
        "/api/v1/workflows/order-to-procurement",
        {
          method: "POST",
          body: {
            sales_order_id: salesOrderId,
            inventory_connection_id: inventoryConnId,
            procurement_connection_id: procurementConnId,
          },
        }
      );
      setNotice(`Started Order-to-Procurement workflow: status=${wf.status}.`);
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `[${err.category}] ${err.message}`
          : "Failed to start workflow."
      );
    }
  }

  async function handleApprove(executionId: string, decision: "approve" | "reject") {
    setError(null);
    setNotice(null);
    try {
      const wf = await apiRequest<WorkflowExecutionItem>(
        `/api/v1/workflows/executions/${executionId}/approve`,
        { method: "POST", body: { decision } }
      );
      setNotice(`Workflow ${decision}d -> status=${wf.status}.`);
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
          : "Approval action failed."
      );
    }
  }

  async function handleReconcile(executionId: string) {
    setError(null);
    setNotice(null);
    try {
      const wf = await apiRequest<WorkflowExecutionItem>(
        `/api/v1/workflows/executions/${executionId}/reconcile`,
        { method: "POST" }
      );
      setNotice(`Reconciled uncertain external write -> status=${wf.status}.`);
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Reconciliation failed.");
    }
  }

  async function handleCompensate(executionId: string) {
    setError(null);
    setNotice(null);
    try {
      const wf = await apiRequest<WorkflowExecutionItem>(
        `/api/v1/workflows/executions/${executionId}/compensate`,
        { method: "POST" }
      );
      setNotice(`Executed compensating action -> status=${wf.status}.`);
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Compensation failed.");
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
          <h1 style={{ margin: 0 }}>Workflow execution</h1>
          <p style={{ color: "var(--muted)", margin: "4px 0 0" }}>
            Order-to-Procurement workflow orchestration with durable checkpoints,
            approval gates, uncertain-outcome reconciliation, and supported compensation.
          </p>
        </div>
        <button className="btn btn-secondary" onClick={loadAll}>
          Refresh
        </button>
      </div>

      {error && <div className="error-box">{error}</div>}
      {notice && (
        <div className="card" style={{ borderColor: "var(--ok)" }}>
          {notice}
        </div>
      )}

      <div className="card">
        <h2 style={{ marginTop: 0, fontSize: 16 }}>
          Start Order-to-Procurement Workflow
        </h2>
        <form onSubmit={handleStartWorkflow} className="grid grid-3">
          <div>
            <label className="label">Canonical Sales Order</label>
            <select
              className="select"
              value={salesOrderId}
              onChange={(e) => setSalesOrderId(e.target.value)}
            >
              {salesOrders.map((so) => (
                <option key={so.id} value={so.id}>
                  {so.order_number} ({so.status}, ${so.total_amount})
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="label">Inventory Connection (IMS)</label>
            <select
              className="select"
              value={inventoryConnId}
              onChange={(e) => setInventoryConnId(e.target.value)}
            >
              {connections.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="label">Procurement Connection (VMS/ERP)</label>
            <select
              className="select"
              value={procurementConnId}
              onChange={(e) => setProcurementConnId(e.target.value)}
            >
              {connections.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </select>
          </div>
          <div>
            <button
              className="btn"
              type="submit"
              disabled={!salesOrderId || !inventoryConnId || !procurementConnId}
            >
              Start Order-to-Procurement
            </button>
          </div>
        </form>
      </div>

      {executions.length === 0 ? (
        <div className="card" style={{ color: "var(--muted)" }}>
          No workflow executions recorded yet.
        </div>
      ) : (
        executions.map((wf) => (
          <div className="card" key={wf.id}>
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                flexWrap: "wrap",
                gap: 8,
                marginBottom: 10,
              }}
            >
              <div>
                <span className="mono" style={{ fontWeight: 700 }}>
                  {wf.workflow_key}
                </span>{" "}
                <span
                  className={`badge ${
                    wf.status === "completed"
                      ? "badge-ok"
                      : wf.status === "failed" || wf.status === "rejected"
                        ? "badge-danger"
                        : "badge-warn"
                  }`}
                >
                  {wf.status}
                </span>
                <div className="mono" style={{ color: "var(--muted)", marginTop: 2 }}>
                  Order: {String(wf.context_payload.order_number || "-")} | Checkpoint: step{" "}
                  {wf.checkpoint_step_index} | Corr: {wf.correlation_id}
                </div>
              </div>
              <div style={{ display: "flex", gap: 8 }}>
                {wf.status === "awaiting_approval" && (
                  <>
                    <button
                      className="btn"
                      onClick={() => handleApprove(wf.id, "approve")}
                    >
                      Approve Procurement
                    </button>
                    <button
                      className="btn btn-danger"
                      onClick={() => handleApprove(wf.id, "reject")}
                    >
                      Reject
                    </button>
                  </>
                )}
                {wf.status === "uncertain_outcome" && (
                  <button
                    className="btn"
                    onClick={() => handleReconcile(wf.id)}
                  >
                    Reconcile Uncertain Write
                  </button>
                )}
                {Boolean(wf.context_payload.external_reservation_ref) &&
                  wf.status !== "compensated" && (
                    <button
                      className="btn btn-secondary"
                      onClick={() => handleCompensate(wf.id)}
                    >
                      Compensate Reservation
                    </button>
                  )}
              </div>
            </div>

            {wf.error_message && (
              <div className="error-box" style={{ marginBottom: 10 }}>
                {wf.error_message}
              </div>
            )}

            <table className="table">
              <thead>
                <tr>
                  <th>Step</th>
                  <th>Type</th>
                  <th>Status</th>
                  <th>External Ref</th>
                  <th>Output / Error</th>
                </tr>
              </thead>
              <tbody>
                {wf.steps.map((s) => (
                  <tr key={s.id}>
                    <td className="mono">
                      {s.step_index}. {s.step_name}
                    </td>
                    <td className="mono">{s.step_type}</td>
                    <td>
                      <span
                        className={`badge ${
                          s.status === "completed"
                            ? "badge-ok"
                            : s.status === "failed"
                              ? "badge-danger"
                              : s.status === "pending"
                                ? ""
                                : "badge-warn"
                        }`}
                      >
                        {s.status}
                      </span>
                    </td>
                    <td className="mono">{s.external_operation_ref || "-"}</td>
                    <td className="mono" style={{ color: "var(--muted)" }}>
                      {s.error_message || JSON.stringify(s.output_payload)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))
      )}
    </div>
  );
}
