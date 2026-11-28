"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  AuthSession,
  RchApiError,
  apiRequest,
  loadSession,
  saveSession,
} from "@/lib/api";

interface NavItem {
  href: string;
  label: string;
}

const NAV_ITEMS: NavItem[] = [
  { href: "/", label: "Overview" },
  { href: "/connections", label: "Connections" },
  { href: "/discovery", label: "Capability discovery" },
  { href: "/mappings", label: "Field mapping" },
  { href: "/sync", label: "Synchronization activity" },
  { href: "/workflows", label: "Workflow execution" },
  { href: "/stock-policies", label: "Stock policies" },
  { href: "/audit", label: "Audit and settings" },
];

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const [session, setSession] = useState<AuthSession | null>(null);
  const [ready, setReady] = useState(false);

  // Auth form state
  const [authMode, setAuthMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [fullName, setFullName] = useState("");
  const [orgName, setOrgName] = useState("");
  const [orgSlug, setOrgSlug] = useState("");
  const [authError, setAuthError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    setSession(loadSession());
    setReady(true);
  }, []);

  async function handleAuthSubmit(e: React.FormEvent) {
    e.preventDefault();
    setAuthError(null);
    setSubmitting(true);
    try {
      const endpoint =
        authMode === "register" ? "/api/v1/auth/register" : "/api/v1/auth/login";
      const body =
        authMode === "register"
          ? {
              email,
              password,
              full_name: fullName,
              organization_name: orgName,
              organization_slug: orgSlug,
            }
          : { email, password };

      const res = await apiRequest<{
        access_token: string;
        user: AuthSession["user"];
        active_organization: AuthSession["organizations"][number];
        organizations: AuthSession["organizations"];
      }>(endpoint, { method: "POST", body, token: null, organizationId: null });

      const nextSession: AuthSession = {
        accessToken: res.access_token,
        activeOrganizationId: res.active_organization.id,
        user: res.user,
        organizations: res.organizations,
      };
      saveSession(nextSession);
      setSession(nextSession);
      window.location.reload();
    } catch (err) {
      if (err instanceof RchApiError) {
        setAuthError(
          `${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`
        );
      } else {
        setAuthError("Unable to reach RCH backend API.");
      }
    } finally {
      setSubmitting(false);
    }
  }

  function handleOrgChange(newOrgId: string) {
    if (!session) return;
    const updated: AuthSession = { ...session, activeOrganizationId: newOrgId };
    saveSession(updated);
    setSession(updated);
    window.location.reload();
  }

  function handleSignOut() {
    saveSession(null);
    setSession(null);
  }

  if (!ready) {
    return <div className="main">Loading session...</div>;
  }

  if (!session) {
    return (
      <div className="main" style={{ maxWidth: 460, margin: "48px auto" }}>
        <div className="card">
          <h1 style={{ marginTop: 0 }}>Resource Coordination Hub</h1>
          <p style={{ color: "var(--muted)", fontSize: 14 }}>
            Sign in or register an organization to access the RCH control plane.
          </p>
          <div style={{ display: "flex", gap: 8, marginBottom: 16 }}>
            <button
              type="button"
              className={`btn ${authMode === "login" ? "" : "btn-secondary"}`}
              onClick={() => setAuthMode("login")}
            >
              Sign in
            </button>
            <button
              type="button"
              className={`btn ${authMode === "register" ? "" : "btn-secondary"}`}
              onClick={() => setAuthMode("register")}
            >
              Register organization
            </button>
          </div>
          {authError && <div className="error-box">{authError}</div>}
          <form onSubmit={handleAuthSubmit} style={{ display: "grid", gap: 12 }}>
            <div>
              <label className="label">Email</label>
              <input
                className="input"
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </div>
            <div>
              <label className="label">Password</label>
              <input
                className="input"
                type="password"
                required
                minLength={8}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </div>
            {authMode === "register" && (
              <>
                <div>
                  <label className="label">Full name</label>
                  <input
                    className="input"
                    type="text"
                    required
                    value={fullName}
                    onChange={(e) => setFullName(e.target.value)}
                  />
                </div>
                <div>
                  <label className="label">Organization name</label>
                  <input
                    className="input"
                    type="text"
                    required
                    value={orgName}
                    onChange={(e) => setOrgName(e.target.value)}
                  />
                </div>
                <div>
                  <label className="label">Organization slug (lowercase)</label>
                  <input
                    className="input"
                    type="text"
                    required
                    pattern="^[a-z0-9][a-z0-9-]*$"
                    placeholder="acme-ops"
                    value={orgSlug}
                    onChange={(e) => setOrgSlug(e.target.value)}
                  />
                </div>
              </>
            )}
            <button className="btn" type="submit" disabled={submitting}>
              {submitting
                ? "Submitting..."
                : authMode === "register"
                  ? "Create organization"
                  : "Sign in"}
            </button>
          </form>
        </div>
      </div>
    );
  }

  return (
    <div className="layout">
      <aside className="sidebar">
        <div>
          <div className="brand">RCH Platform</div>
          <div className="brand-sub">Resource Coordination Hub</div>
        </div>

        <div>
          <label className="label">Active organization</label>
          <select
            className="select"
            value={session.activeOrganizationId}
            onChange={(e) => handleOrgChange(e.target.value)}
          >
            {session.organizations.map((org) => (
              <option key={org.id} value={org.id}>
                {org.name} ({org.role || "member"})
              </option>
            ))}
          </select>
        </div>

        <nav className="nav">
          {NAV_ITEMS.map((item) => (
            <Link
              key={item.href}
              href={item.href}
              className={`nav-link ${pathname === item.href ? "active" : ""}`}
            >
              {item.label}
            </Link>
          ))}
        </nav>

        <div style={{ marginTop: "auto", fontSize: 12, color: "var(--muted)" }}>
          <div>{session.user.full_name}</div>
          <div className="mono">{session.user.email}</div>
          <button
            type="button"
            className="btn btn-secondary"
            style={{ marginTop: 10, width: "100%" }}
            onClick={handleSignOut}
          >
            Sign out
          </button>
        </div>
      </aside>
      <main className="main">{children}</main>
    </div>
  );
}
