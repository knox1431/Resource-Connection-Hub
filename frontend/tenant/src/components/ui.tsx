"use client";

import React, { useEffect, useId, useRef, useState } from "react";
import { AnimatePresence, HTMLMotionProps, motion } from "motion/react";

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
    ["active", "healthy", "completed", "success", "processed", "loop_prevented", "validated", "resolved", "connected", "linked", "created_new"].includes(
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
    ["draft", "pending", "awaiting_approval", "awaiting_review", "retrying", "deprecated", "uncertain_outcome", "partial_failure", "paused", "warning"].includes(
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
}: Omit<HTMLMotionProps<"button">, "children"> & {
  variant?: "primary" | "secondary" | "ghost" | "danger" | "danger-solid";
  size?: "sm" | "md";
  loading?: boolean;
  children?: React.ReactNode;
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
  const isDisabled = Boolean(disabled || loading);

  return (
    <motion.button
      {...rest}
      disabled={isDisabled}
      aria-busy={loading || undefined}
      whileHover={isDisabled ? undefined : { y: -1 }}
      whileTap={isDisabled ? undefined : { scale: 0.985 }}
      transition={{ duration: 0.14, ease: "easeOut" }}
      className={`btn ${variantClass} ${sizeClass} ${className}`.trim()}
    >
      {loading && <span className="spinner" aria-hidden="true" />}
      {children}
    </motion.button>
  );
}

export function PageHeader({
  eyebrow,
  title,
  subtitle,
  actions,
  breadcrumb,
  variant = "default",
}: {
  eyebrow?: string;
  title: string;
  subtitle?: string;
  actions?: React.ReactNode;
  breadcrumb?: React.ReactNode;
  variant?: "default" | "hero";
}) {
  const inner = (
    <>
      {breadcrumb && <div className="breadcrumb-row">{breadcrumb}</div>}
      {eyebrow && <div className="page-eyebrow">{eyebrow}</div>}
      <header className="page-header" style={variant === "hero" ? { marginBottom: 0 } : undefined}>
        <div>
          <h1 className="page-title">{title}</h1>
          {subtitle && <p className="page-subtitle">{subtitle}</p>}
        </div>
        {actions && <div className="page-actions">{actions}</div>}
      </header>
    </>
  );
  if (variant === "hero") {
    return <div className="hero-horizon">{inner}</div>;
  }
  return inner;
}

export function FormField({
  id,
  label,
  required = false,
  hint,
  error,
  children,
}: {
  id: string;
  label: string;
  required?: boolean;
  hint?: string;
  error?: string | null;
  children: React.ReactNode;
}) {
  return (
    <div className="field">
      <label className="label" htmlFor={id}>
        {label}
        {required && (
          <span className="required-mark" aria-hidden="true">
            *
          </span>
        )}
      </label>
      {children}
      {hint && !error && <span className="field-hint">{hint}</span>}
      {error && (
        <span
          className="field-hint"
          style={{ color: "#f87171", fontWeight: 500 }}
          role="alert"
        >
          {error}
        </span>
      )}
    </div>
  );
}

export function StepProgress({
  steps,
}: {
  steps: Array<{ label: string; state: "done" | "active" | "pending" | "failed" }>;
}) {
  return (
    <div className="stepper-track" role="list" aria-label="Progress steps">
      {steps.map((step, idx) => (
        <div
          key={step.label}
          role="listitem"
          className={`stepper-node ${step.state === "pending" ? "" : step.state}`.trim()}
        >
          <span className="mono">{idx + 1}.</span>
          <span>{step.label}</span>
        </div>
      ))}
    </div>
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
    <motion.div
      initial={{ opacity: 0, y: -4 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.18, ease: "easeOut" }}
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
    </motion.div>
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
      <AnimatePresence initial={false}>
        {open && (
          <motion.div
            initial={{ opacity: 0, height: 0 }}
            animate={{ opacity: 1, height: "auto" }}
            exit={{ opacity: 0, height: 0 }}
            transition={{ duration: 0.2, ease: "easeOut" }}
            style={{ overflow: "hidden" }}
          >
            <div className="collapsible-body">{children}</div>
          </motion.div>
        )}
      </AnimatePresence>
    </section>
  );
}

export function Tooltip({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const wrapRef = useRef<HTMLSpanElement>(null);

  useEffect(() => {
    if (!open) return;
    function onDocClick(e: MouseEvent | TouchEvent) {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    }
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("touchstart", onDocClick);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("touchstart", onDocClick);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <span
      ref={wrapRef}
      className="tooltip-wrap"
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
    >
      <button
        type="button"
        className="tooltip-btn"
        aria-label={text}
        aria-expanded={open}
        aria-describedby={open ? id : undefined}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onClick={(e) => {
          e.preventDefault();
          e.stopPropagation();
          setOpen((prev) => !prev);
        }}
      >
        i
      </button>
      {open && (
        <span id={id} role="tooltip" className="tooltip-popover">
          {text}
        </span>
      )}
    </span>
  );
}

export function LearnMore({
  label = "Learn more",
  children,
}: {
  label?: string;
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(false);
  return (
    <div className="learn-more">
      <button
        type="button"
        className="learn-more-btn"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
      >
        <span>{open ? "Hide details" : label}</span>
        <span aria-hidden="true">{open ? "▴" : "▾"}</span>
      </button>
      {open && <div className="learn-more-body">{children}</div>}
    </div>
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
  return (
    <AnimatePresence>
      {open && (
        <motion.div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-labelledby="confirm-dialog-title"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.18 }}
        >
          <motion.div
            className="modal-panel"
            initial={{ opacity: 0, scale: 0.97, y: 6 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.97, y: 6 }}
            transition={{ duration: 0.2, ease: "easeOut" }}
          >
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
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
