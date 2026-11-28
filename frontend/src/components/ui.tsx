"use client";

import React, { useState } from "react";

export type BadgeTone = "ok" | "warn" | "danger" | "info" | "neutral";

export function StatusBadge({
  tone = "neutral",
  dot = false,
  children,
}: {
  tone?: BadgeTone;
  dot?: boolean;
  children: React.ReactNode;
}) {
  return (
    <span className={`badge badge-${tone}`}>
      {dot && <span className="badge-dot" aria-hidden="true" />}
      {children}
    </span>
  );
}

export function statusTone(status: string): BadgeTone {
  const s = (status || "").toLowerCase();
  if (
    ["active", "healthy", "completed", "success", "processed", "loop_prevented", "validated", "resolved", "connected"].includes(
      s
    )
  ) {
    return "ok";
  }
  if (
    ["failed", "error", "unhealthy", "revoked", "dead_lettered", "rejected", "open", "invalid", "unavailable", "blocked"].includes(
      s
    )
  ) {
    return "danger";
  }
  if (
    ["draft", "pending", "awaiting_approval", "retrying", "deprecated", "uncertain_outcome", "partial_failure", "paused", "warning"].includes(
      s
    )
  ) {
    return "warn";
  }
  if (["running", "processing", "queued"].includes(s)) {
    return "info";
  }
  return "neutral";
}

export function Button({
  variant = "primary",
  size = "md",
  loading = false,
  disabled,
  children,
  className = "",
  ...rest
}: React.ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "secondary" | "ghost" | "danger" | "danger-solid";
  size?: "sm" | "md";
  loading?: boolean;
}) {
  const variantClass =
    variant === "secondary"
      ? "btn-secondary"
      : variant === "ghost"
        ? "btn-ghost"
        : variant === "danger"
          ? "btn-danger"
          : variant === "danger-solid"
            ? "btn-danger-solid"
            : "";
  const sizeClass = size === "sm" ? "btn-sm" : "";

  return (
    <button
      {...rest}
      disabled={disabled || loading}
      className={`btn ${variantClass} ${sizeClass} ${className}`.trim()}
    >
      {loading && <span className="spinner" aria-hidden="true" />}
      {children}
    </button>
  );
}

export function PageHeader({
  title,
  subtitle,
  actions,
  breadcrumb,
}: {
  title: string;
  subtitle?: string;
  actions?: React.ReactNode;
  breadcrumb?: React.ReactNode;
}) {
  return (
    <>
      {breadcrumb && <div className="breadcrumb-row">{breadcrumb}</div>}
      <header className="page-header">
        <div>
          <h1 className="page-title">{title}</h1>
          {subtitle && <p className="page-subtitle">{subtitle}</p>}
        </div>
        {actions && <div className="page-actions">{actions}</div>}
      </header>
    </>
  );
}

export function SectionCard({
  title,
  subtitle,
  count,
  actions,
  children,
}: {
  title: string;
  subtitle?: string;
  count?: number;
  actions?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <section className="card">
      <div className="card-header">
        <div>
          <h2 className="section-title">
            {title}
            {typeof count === "number" && (
              <span className="count-pill">{count}</span>
            )}
          </h2>
          {subtitle && <p className="section-subtitle">{subtitle}</p>}
        </div>
        {actions && <div className="row">{actions}</div>}
      </div>
      {children}
    </section>
  );
}

export function AlertBanner({
  tone,
  title,
  message,
  onDismiss,
}: {
  tone: "error" | "success" | "warning" | "info";
  title?: string;
  message: string;
  onDismiss?: () => void;
}) {
  return (
    <div
      className={`alert alert-${tone}`}
      role={tone === "error" ? "alert" : "status"}
    >
      <div>
        {title && <div className="alert-title">{title}</div>}
        <div>{message}</div>
      </div>
      {onDismiss && (
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          onClick={onDismiss}
          aria-label="Dismiss notification"
        >
          Dismiss
        </button>
      )}
    </div>
  );
}

export function EmptyState({
  title,
  description,
  action,
}: {
  title: string;
  description: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="empty-state">
      <div className="empty-state-title">{title}</div>
      <div className="empty-state-desc">{description}</div>
      {action && <div style={{ marginTop: 8 }}>{action}</div>}
    </div>
  );
}

export function LoadingState({ label = "Loading data..." }: { label?: string }) {
  return (
    <div className="empty-state" role="status" aria-live="polite">
      <span className="spinner" style={{ width: 18, height: 18 }} />
      <div className="empty-state-desc">{label}</div>
    </div>
  );
}

export function TableWrap({ children }: { children: React.ReactNode }) {
  return <div className="table-wrap">{children}</div>;
}

export function CollapsiblePanel({
  title,
  subtitle,
  badge,
  defaultOpen = false,
  children,
}: {
  title: string;
  subtitle?: string;
  badge?: React.ReactNode;
  defaultOpen?: boolean;
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <section className="collapsible">
      <button
        type="button"
        className="collapsible-trigger"
        onClick={() => setOpen((prev) => !prev)}
        aria-expanded={open}
      >
        <div>
          <div className="section-title">
            {title}
            {badge}
          </div>
          {subtitle && <div className="section-subtitle">{subtitle}</div>}
        </div>
        <span className="badge badge-neutral">
          {open ? "Hide" : "Expand"}
        </span>
      </button>
      {open && <div className="collapsible-body">{children}</div>}
    </section>
  );
}

export function Tooltip({ text }: { text: string }) {
  return (
    <span className="tooltip-trigger" title={text} aria-label={text}>
      ?
    </span>
  );
}

export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel = "Confirm",
  confirmTone = "danger",
  loading = false,
  onConfirm,
  onCancel,
}: {
  open: boolean;
  title: string;
  description: string;
  confirmLabel?: string;
  confirmTone?: "danger" | "primary";
  loading?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  if (!open) return null;
  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="confirm-dialog-title"
    >
      <div className="modal-panel">
        <h3 id="confirm-dialog-title" className="modal-title">
          {title}
        </h3>
        <p className="modal-desc">{description}</p>
        <div className="modal-actions">
          <Button variant="secondary" onClick={onCancel} disabled={loading}>
            Cancel
          </Button>
          <Button
            variant={confirmTone === "danger" ? "danger-solid" : "primary"}
            loading={loading}
            onClick={onConfirm}
          >
            {confirmLabel}
          </Button>
        </div>
      </div>
    </div>
  );
}
