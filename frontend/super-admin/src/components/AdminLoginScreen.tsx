"use client";

import React, { useState } from "react";
import { AdminApiError, AdminAuthSession, adminLogin } from "@/lib/admin-api";

export function AdminLoginScreen({
  onSuccess,
  initialNotice,
}: {
  onSuccess: (session: AdminAuthSession) => void;
  initialNotice?: string | null;
}) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(initialNotice || null);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const session = await adminLogin(email.trim(), password);
      onSuccess(session);
    } catch (err) {
      if (err instanceof AdminApiError) {
        if (err.status === 403) {
          setError(
            "HTTP 403 — Platform administrator privileges are required. Tenant accounts cannot access OSWAR Platform Control."
          );
        } else {
          setError(err.message);
        }
      } else {
        setError("Unable to reach RCH backend authentication service.");
      }
    } finally {
      setLoading(false);
    }
  }

  return (
    <div
      className="oswar-shell"
      style={{ justifyContent: "center", alignItems: "center", padding: 24 }}
    >
      <div
        className="oswar-panel"
        style={{ maxWidth: 440, width: "100%", padding: 28 }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 12,
            marginBottom: 18,
          }}
        >
          <div className="oswar-brand-mark">OW</div>
          <div>
            <div className="oswar-brand-title">
              OSWAR // RCH Platform Control
            </div>
            <div style={{ fontSize: 12, color: "var(--oswar-text-muted)" }}>
              Restricted Platform Administrator Portal
            </div>
          </div>
        </div>

        <div
          className="oswar-env-pill"
          style={{ display: "inline-block", marginBottom: 16 }}
        >
          AUDIENCE: rch-super-admin
        </div>

        {error && (
          <div
            className="oswar-alert-bar"
            style={{ marginBottom: 16, fontSize: 12 }}
          >
            {error}
          </div>
        )}

        <form
          onSubmit={handleSubmit}
          style={{ display: "flex", flexDirection: "column", gap: 14 }}
        >
          <label style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            <span style={{ fontSize: 12, color: "var(--oswar-text-muted)" }}>
              Platform Admin Email
            </span>
            <input
              type="email"
              required
              autoComplete="email"
              className="oswar-input"
              placeholder="superadmin@oswarteck.com"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </label>

          <label style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            <span style={{ fontSize: 12, color: "var(--oswar-text-muted)" }}>
              Password
            </span>
            <input
              type="password"
              required
              autoComplete="current-password"
              className="oswar-input"
              placeholder="Enter platform admin password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </label>

          <button
            type="submit"
            className="oswar-btn primary"
            disabled={loading}
            style={{ marginTop: 4, padding: "10px 14px" }}
          >
            {loading ? "Authenticating..." : "Sign in to Platform Control"}
          </button>
        </form>
      </div>
    </div>
  );
}
