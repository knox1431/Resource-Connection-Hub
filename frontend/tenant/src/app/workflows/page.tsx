"use client";

import React, { useEffect, useState } from "react";
import {
  ConnectionItem,
  MembershipItem,
  loadSession,
  RchApiError,
  WorkflowExecutionItem,
  apiRequest,
} from "@/lib/api";
import {
  AlertBanner,
  Button,
  ConfirmDialog,
  EmptyState,
  LoadingState,
  PageHeader,
  SectionCard,
  StatusBadge,
  StepProgress,
  TableWrap,
  statusTone,
} from "@/components/ui";
import {
  getActiveRole,
  isApproverRole,
  isOperatorRole,
} from "@/lib/rbac";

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

  const [approvers, setApprovers] = useState<MembershipItem[]>([]);
  const [approverId, setApproverId] = useState("");
  const [salesOrderId, setSalesOrderId] = useState("");
  const [inventoryConnId, setInventoryConnId] = useState("");
  const [procurementConnId, setProcurementConnId] = useState("");

  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [starting, setStarting] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [confirmAction, setConfirmAction] = useState<{
    kind: "approve" | "reject" | "compensate";
    wf: WorkflowExecutionItem;
  } | null>(null);

  async function loadAll() {
    setLoading(true);
    setError(null);
    try {
      const [wfData, cData, soData, members] = await Promise.all([
        apiRequest<WorkflowExecutionItem[]>("/api/v1/workflows/executions"),
        apiRequest<ConnectionItem[]>("/api/v1/connections"),
        apiRequest<SalesOrderSummary[]>("/api/v1/canonical/sales-orders"),
        apiRequest<MembershipItem[]>("/api/v1/memberships"),
      ]);
      setExecutions(wfData);
      setConnections(cData);
      setSalesOrders(soData);
      setApprovers(members.filter((member) => member.is_active && ["owner", "admin", "approver"].includes(member.role)));
      if (!inventoryConnId && cData.length > 0) setInventoryConnId(cData[0].id);
      if (!procurementConnId && cData.length > 0)
        setProcurementConnId(cData[0].id);
      if (!salesOrderId && soData.length > 0) setSalesOrderId(soData[0].id);
    } catch (err) {
      setError(
        err instanceof RchApiError ? err.message : "Failed to load workflows."
      );
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadAll();
  }, []);

  async function handleStartWorkflow(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setStarting(true);
    try {
      const wf = await apiRequest<WorkflowExecutionItem>(
        "/api/v1/workflows/order-to-procurement",
        {
          method: "POST",
          body: {
            sales_order_id: salesOrderId,
            inventory_connection_id: inventoryConnId,
            procurement_connection_id: procurementConnId,
            approver_user_id: approverId || null,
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
    } finally {
      setStarting(false);
    }
  }

  async function handleApprove(
    executionId: string,
    decision: "approve" | "reject"
  ) {
    setError(null);
    setNotice(null);
    const key = `${executionId}:${decision}`;
    setBusyAction(key);
    try {
      const wf = await apiRequest<WorkflowExecutionItem>(
        `/api/v1/workflows/executions/${executionId}/approve`,
        { method: "POST", body: { decision } }
      );
      setConfirmAction(null);
      await loadAll();
      if (decision === "approve" && ["failed", "uncertain_outcome", "needs_human_intervention"].includes(wf.status)) {
        setError(wf.error_message || "Approval was recorded. Purchase order submission needs attention.");
      } else {
        setNotice(decision === "approve" ? "Approval recorded." : "Procurement rejected and decision recorded.");
      }
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
          : "Approval action failed."
      );
    } finally {
      setBusyAction(null);
    }
  }

  async function handleReconcile(executionId: string) {
    setError(null);
    setNotice(null);
    const key = `${executionId}:reconcile`;
    setBusyAction(key);
    try {
      const wf = await apiRequest<WorkflowExecutionItem>(
        `/api/v1/workflows/executions/${executionId}/reconcile`,
        { method: "POST" }
      );
      setNotice(`Reconciled uncertain external write — status=${wf.status}.`);
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError ? err.message : "Reconciliation failed."
      );
    } finally {
      setBusyAction(null);
    }
  }

  async function handleCompensate(executionId: string) {
    setError(null);
    setNotice(null);
    const key = `${executionId}:compensate`;
    setBusyAction(key);
    try {
      const wf = await apiRequest<WorkflowExecutionItem>(
        `/api/v1/workflows/executions/${executionId}/compensate`,
        { method: "POST" }
      );
      setNotice(`Executed compensating action — status=${wf.status}.`);
      setConfirmAction(null);
      await loadAll();
    } catch (err) {
      setError(
        err instanceof RchApiError ? err.message : "Compensation failed."
      );
    } finally {
      setBusyAction(null);
    }
  }

  const selectedInvConn = connections.find((c) => c.id === inventoryConnId);
  const selectedProcConn = connections.find((c) => c.id === procurementConnId);
  const usingTestProvider = Boolean(
    selectedInvConn?.is_test_provider || selectedProcConn?.is_test_provider
  );

  const role = getActiveRole();
  const canOperate = isOperatorRole(role);
  const canApprove = isApproverRole(role);

  return (
    <div>
      <PageHeader
        eyebrow="My Business"
        title="Order Approvals"
        subtitle="Track stock checks and approve or reject purchase requests."
        actions={
          <Button variant="secondary" loading={loading} onClick={loadAll}>
            Refresh
          </Button>
        }
      />

      <AlertBanner
        tone="info"
        title="Adapter write guardrails"
        message="Real ERP purchase-order writes are disabled on read-only production adapters; end-to-end procurement write execution is supported on the non-production Local Test Provider."
      />

      {error && (
        <AlertBanner
          tone="error"
          title="Workflow error"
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
        title="Start Order-to-Procurement Workflow"
        subtitle="Select a canonical sales order and the target inventory and procurement connections."
      >
        {loading && connections.length === 0 && salesOrders.length === 0 ? (
          <LoadingState label="Loading sales orders and connections..." />
        ) : salesOrders.length === 0 ? (
          <EmptyState
            title="No canonical sales orders available"
            description="Synchronize sales orders from an external system on Synchronization activity before starting an Order-to-Procurement workflow."
          />
        ) : (
          <form onSubmit={handleStartWorkflow} className="stack">
            <div className="grid grid-3">
              <div className="field">
                <label className="label" htmlFor="wf-order">
                  Canonical Sales Order
                </label>
                <select
                  id="wf-order"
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
              <div className="field">
                <label className="label" htmlFor="wf-ims">
                  Inventory Connection (IMS)
                </label>
                <select
                  id="wf-ims"
                  className="select"
                  value={inventoryConnId}
                  onChange={(e) => setInventoryConnId(e.target.value)}
                >
                  {connections.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name}
                      {c.is_test_provider ? " [TEST PROVIDER]" : ""}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label className="label" htmlFor="wf-proc">
                  Procurement Connection (VMS/ERP)
                </label>
                <select
                  id="wf-proc"
                  className="select"
                  value={procurementConnId}
                  onChange={(e) => setProcurementConnId(e.target.value)}
                >
                  {connections.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name}
                      {c.is_test_provider ? " [TEST PROVIDER]" : ""}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="field">
              <label className="label" htmlFor="wf-approver">Assigned approver</label>
              <select id="wf-approver" className="select" value={approverId} onChange={(event) => setApproverId(event.target.value)}>
                <option value="">Any authorized approver</option>
                {approvers.map((approver) => <option key={approver.user_id} value={approver.user_id}>{approver.full_name}</option>)}
              </select>
              <p className="section-subtitle">An assigned approver receives the approval request privately if their Telegram account is linked.</p>
            </div>

            {usingTestProvider && (
              <div className="row">
                <StatusBadge tone="warn">
                  TEST PROVIDER (NON-PRODUCTION)
                </StatusBadge>
                <span className="cell-muted">
                  Selected workflow target uses the local test harness
                  connection.
                </span>
              </div>
            )}

            <div className="form-footer">
              {canOperate ? (
                <Button
                  type="submit"
                  loading={starting}
                  disabled={
                    !salesOrderId || !inventoryConnId || !procurementConnId
                  }
                >
                  Start Order-to-Procurement
                </Button>
              ) : (
                <span className="cell-muted">
                  Operator role or higher required to start workflow executions.
                </span>
              )}
            </div>
          </form>
        )}
      </SectionCard>

      <SectionCard
        title="Workflow Executions"
        count={executions.length}
        subtitle="Track step checkpoints, approve or reject procurement gates, reconcile uncertain external writes, or run supported compensation."
      >
        {loading && executions.length === 0 ? (
          <LoadingState label="Loading workflow executions..." />
        ) : executions.length === 0 ? (
          <EmptyState
            title="No workflow executions recorded yet"
            description="Start an Order-to-Procurement workflow above to execute cross-system stock checks, reservations, approval gates, and procurement writes."
          />
        ) : (
          <div className="stack">
            {executions.map((wf) => (
              <div className="workflow-card" key={wf.id}>
                <div className="card-header" style={{ marginBottom: 12 }}>
                  <div>
                    <div className="row" style={{ gap: 8 }}>
                      <span className="mono cell-primary" style={{ fontSize: 14 }}>
                        {wf.workflow_key}
                      </span>
                      <StatusBadge tone={statusTone(wf.status)} dot>
                        {wf.status}
                      </StatusBadge>
                    </div>
                    <div className="mono cell-muted" style={{ marginTop: 4 }}>
                      Order:{" "}
                      {String(wf.context_payload.order_number || "—")} &middot;
                      Checkpoint: step {wf.checkpoint_step_index} &middot; Corr:{" "}
                      {wf.correlation_id}
                    </div>
                  </div>
                  <div className="row">
                    {canApprove && wf.status === "awaiting_approval" &&
                      (!wf.context_payload.approver_user_id || wf.context_payload.approver_user_id === loadSession()?.user.id) && (
                      <>
                        <Button
                          size="sm"
                          loading={busyAction === `${wf.id}:approve`}
                          onClick={() => setConfirmAction({ kind: "approve", wf })}
                        >
                          Approve Procurement
                        </Button>
                        <Button
                          variant="danger"
                          size="sm"
                          onClick={() =>
                            setConfirmAction({ kind: "reject", wf })
                          }
                        >
                          Reject
                        </Button>
                      </>
                    )}
                    {canOperate && wf.status === "uncertain_outcome" && (
                      <Button
                        size="sm"
                        loading={busyAction === `${wf.id}:reconcile`}
                        onClick={() => handleReconcile(wf.id)}
                      >
                        Reconcile Uncertain Write
                      </Button>
                    )}
                    {canOperate &&
                      Boolean(wf.context_payload.external_reservation_ref) &&
                      wf.status !== "compensated" && (
                        <Button
                          variant="secondary"
                          size="sm"
                          onClick={() =>
                            setConfirmAction({ kind: "compensate", wf })
                          }
                        >
                          Compensate Reservation
                        </Button>
                      )}
                  </div>
                </div>

                {wf.steps.length > 0 && (
                  <StepProgress
                    steps={wf.steps.map((s) => ({
                      label: `${s.step_index}. ${s.step_name}`,
                      state:
                        s.status === "completed"
                          ? "done"
                          : s.status === "failed" || s.status === "rejected"
                            ? "failed"
                            : s.status === "awaiting_approval" ||
                                s.status === "running" ||
                                s.status === "uncertain_outcome"
                              ? "active"
                              : "pending",
                    }))}
                  />
                )}

                {wf.error_message && (
                  <AlertBanner
                    tone="error"
                    title="Execution error"
                    message={wf.error_message}
                  />
                )}

                {wf.steps.some((step) => step.step_name === "create_purchase_request" && step.output_payload?.request_number) && (
                  <div className="infra-item">
                    <strong>Procurement proposal</strong>
                    <span>{String(wf.steps.find((step) => step.step_name === "create_purchase_request")?.output_payload?.vendor_name || "Supplier not selected")}</span>
                  </div>
                )}
                <TableWrap>
                  <table className="table">
                    <thead>
                      <tr>
                        <th>Step</th>
                        <th>Type</th>
                        <th>Status</th>
                        <th>External Ref</th>
                        <th>Details</th>
                      </tr>
                    </thead>
                    <tbody>
                      {wf.steps.map((s) => (
                        <tr key={s.id}>
                          <td className="mono cell-primary">
                            {s.step_index + 1}. {s.step_name.replaceAll("_", " ")}
                          </td>
                          <td className="mono">{s.step_type}</td>
                          <td>
                            <StatusBadge tone={statusTone(s.status)} dot>
                              {s.status}
                            </StatusBadge>
                          </td>
                          <td className="mono cell-muted">
                            {s.external_operation_ref || "—"}
                          </td>
                          <td className="mono cell-muted cell-wrap">
                            {s.error_message || (s.output_payload && Object.keys(s.output_payload).length > 0 ? (
                              <details>
                                <summary>View step details</summary>
                                <pre>{JSON.stringify(s.output_payload, null, 2)}</pre>
                              </details>
                            ) : "—")}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </TableWrap>
              </div>
            ))}
          </div>
        )}
      </SectionCard>

      <ConfirmDialog
        open={Boolean(confirmAction)}
        title={
          confirmAction?.kind === "approve" ? "Approve procurement?"
            : confirmAction?.kind === "reject" ? "Reject procurement approval?"
            : "Compensate external reservation?"
        }
        description={
          confirmAction?.kind === "approve"
            ? `Approval is recorded immediately and authorizes RCH to submit a purchase order for ${String(confirmAction.wf.context_payload.order_number || "this order")} through the selected provider.`
            : confirmAction?.kind === "reject"
            ? `Rejecting this approval gate halts procurement execution for order ${String(
                confirmAction.wf.context_payload.order_number || ""
              )} and marks the workflow as rejected.`
            : `This will invoke the provider's compensating action to release reservation ${String(
                confirmAction?.wf.context_payload.external_reservation_ref || ""
              )}.`
        }
        confirmLabel={
          confirmAction?.kind === "approve" ? "Approve and submit purchase order"
            : confirmAction?.kind === "reject" ? "Reject Workflow"
            : "Run Compensation"
        }
        confirmTone={confirmAction?.kind === "approve" ? "primary" : "danger"}
        loading={
          Boolean(confirmAction) &&
          busyAction === `${confirmAction?.wf.id}:${confirmAction?.kind}`
        }
        onCancel={() => setConfirmAction(null)}
        onConfirm={() => {
          if (!confirmAction) return;
          if (confirmAction.kind === "compensate") {
            handleCompensate(confirmAction.wf.id);
          } else {
            handleApprove(confirmAction.wf.id, confirmAction.kind);
          }
        }}
      />
    </div>
  );
}
