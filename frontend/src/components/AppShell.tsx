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
import { AlertBanner, Button } from "@/components/ui";

interface NavItem {
  href: string;
  label: string;
  group: "platform" | "operations" | "governance";
}

const NAV_ITEMS: NavItem[] = [
  { href: "/", label: "Overview", group: "platform" },
  { href: "/connections", label: "Connections", group: "platform" },
  { href: "/discovery", label: "Capability discovery", group: "platform" },
  { href: "/mappings", label: "Field mapping", group: "operations" },
  { href: "/sync", label: "Synchronization activity", group: "operations" },
  { href: "/workflows", label: "Workflow execution", group: "operations" },
  { href: "/stock-policies", label: "Stock policies", group: "governance" },
  { href: "/audit", label: "Audit and settings", group: "governance" },
];

function NavIcon({ href }: { href: string }) {
  const common = {
    className: "nav-icon",
    viewBox: "0 0 16 16",
    fill: "none",
    stroke: "currentColor",
    strokeWidth: 1.5,
    strokeLinecap: "round" as const,
    strokeLinejoin: "round" as const,
    "aria-hidden": true,
  };
  switch (href) {
    case "/":
      return (
        <svg {...common}>
          <rect x="2" y="2" width="5" height="5" rx="1" />
          <rect x="9" y="2" width="5" height="5" rx="1" />
          <rect x="2" y="9" width="5" height="5" rx="1" />
          <rect x="9" y="9" width="5" height="5" rx="1" />
        </svg>
      );
    case "/connections":
      return (
        <svg {...common}>
          <path d="M6.5 9.5l3-3" />
          <path d="M5.5 6.5L4 8a2.5 2.5 0 003.5 3.5L9 10" />
          <path d="M10.5 9.5L12 8A2.5 2.5 0 008.5 4.5L7 6" />
        </svg>
      );
    case "/discovery":
      return (
        <svg {...common}>
          <circle cx="7" cy="7" r="4.5" />
          <path d="M10.5 10.5L14 14" />
        </svg>
      );
    case "/mappings":
      return (
        <svg {...common}>
          <path d="M2.5 4.5h4l3 7h4" />
          <path d="M11.5 9.5l2 2-2 2" />
          <path d="M2.5 11.5h3" />
        </svg>
      );
    case "/sync":
      return (
        <svg {...common}>
          <path d="M13 7a5 5 0 00-8.8-3.2L3 5" />
          <path d="M3 2.5V5h2.5" />
          <path d="M3 9a5 5 0 008.8 3.2L13 11" />
          <path d="M13 13.5V11h-2.5" />
        </svg>
      );
    case "/workflows":
      return (
        <svg {...common}>
          <rect x="2" y="2.5" width="4" height="3.5" rx="1" />
          <rect x="10" y="2.5" width="4" height="3.5" rx="1" />
          <rect x="6" y="10" width="4" height="3.5" rx="1" />
          <path d="M4 6v2h8V6M8 8v2" />
        </svg>
      );
    case "/stock-policies":
      return (
        <svg {...common}>
          <path d="M8 2L13.5 4.5V8c0 3.2-2.2 5.2-5.5 6-3.3-.8-5.5-2.8-5.5-6V4.5L8 2z" />
        </svg>
      );
    default:
      return (
        <svg {...common}>
          <path d="M3 4h10M3 8h10M3 12h6" />
        </svg>
      );
  }
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const [session, setSession] = useState<AuthSession | null>(null);
  const [ready, setReady] = useState(false);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);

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

  useEffect(() => {
    setMobileNavOpen(false);
  }, [pathname]);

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
    return (
      <div className="auth-shell">
        <div className="row" style={{ color: "var(--text-muted)" }}>
          <span className="spinner" />
          <span>Loading session...</span>
        </div>
      </div>
    );
  }

  if (!session) {
    return (
      <div className="auth-shell">
        <div className="auth-card">
          <div className="sidebar-brand" style={{ padding: 0, marginBottom: 16 }}>
            <div className="brand-mark">RC</div>
            <div>
              <div className="brand" style={{ fontSize: 16 }}>
                Resource Coordination Hub
              </div>
              <div className="brand-sub">
                Integration & business-process control plane
              </div>
            </div>
          </div>

          <div className="segmented" role="tablist" aria-label="Authentication mode">
            <button
              type="button"
              role="tab"
              aria-selected={authMode === "login"}
              className={`segmented-btn ${authMode === "login" ? "active" : ""}`}
              onClick={() => {
                setAuthMode("login");
                setAuthError(null);
              }}
            >
              Sign in
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={authMode === "register"}
              className={`segmented-btn ${authMode === "register" ? "active" : ""}`}
              onClick={() => {
                setAuthMode("register");
                setAuthError(null);
              }}
            >
              Register organization
            </button>
          </div>

          {authError && (
            <AlertBanner
              tone="error"
              title="Authentication failed"
              message={authError}
              onDismiss={() => setAuthError(null)}
            />
          )}

          <form onSubmit={handleAuthSubmit} className="stack">
            <div className="field">
              <label className="label" htmlFor="auth-email">
                Email
              </label>
              <input
                id="auth-email"
                className="input"
                type="email"
                required
                autoComplete="email"
                placeholder="operator@company.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </div>

            <div className="field">
              <label className="label" htmlFor="auth-password">
                Password
              </label>
              <input
                id="auth-password"
                className="input"
                type="password"
                required
                minLength={8}
                autoComplete={authMode === "register" ? "new-password" : "current-password"}
                placeholder="Minimum 8 characters"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </div>

            {authMode === "register" && (
              <>
                <div className="field">
                  <label className="label" htmlFor="auth-name">
                    Full name
                  </label>
                  <input
                    id="auth-name"
                    className="input"
                    type="text"
                    required
                    placeholder="Alex Rivera"
                    value={fullName}
                    onChange={(e) => setFullName(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label className="label" htmlFor="auth-org-name">
                    Organization name
                  </label>
                  <input
                    id="auth-org-name"
                    className="input"
                    type="text"
                    required
                    placeholder="Acme Operations"
                    value={orgName}
                    onChange={(e) => setOrgName(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label className="label" htmlFor="auth-org-slug">
                    Organization slug
                  </label>
                  <input
                    id="auth-org-slug"
                    className="input mono"
                    type="text"
                    required
                    pattern="^[a-z0-9][a-z0-9-]*$"
                    placeholder="acme-ops"
                    value={orgSlug}
                    onChange={(e) => setOrgSlug(e.target.value)}
                  />
                  <span className="field-hint">
                    Lowercase letters, numbers, and hyphens only.
                  </span>
                </div>
              </>
            )}

            <Button type="submit" loading={submitting} style={{ width: "100%", marginTop: 4 }}>
              {authMode === "register" ? "Create organization" : "Sign in"}
            </Button>
          </form>
        </div>
      </div>
    );
  }

  const isNavActive = (href: string) => {
    if (href === "/") return pathname === "/";
    return pathname === href || pathname.startsWith(`${href}/`);
  };

  const renderGroup = (
    group: NavItem["group"],
    label: string
  ) => (
    <div key={group}>
      <div className="nav-section-label">{label}</div>
      <div className="nav">
        {NAV_ITEMS.filter((item) => item.group === group).map((item) => (
          <Link
            key={item.href}
            href={item.href}
            className={`nav-link ${isNavActive(item.href) ? "active" : ""}`}
          >
            <NavIcon href={item.href} />
            <span>{item.label}</span>
          </Link>
        ))}
      </div>
    </div>
  );

  return (
    <div className="layout">
      <div className="mobile-header">
        <div className="sidebar-brand" style={{ padding: 0 }}>
          <div className="brand-mark">RC</div>
          <div className="brand">RCH Platform</div>
        </div>
        <Button
          variant="secondary"
          size="sm"
          onClick={() => setMobileNavOpen((prev) => !prev)}
          aria-expanded={mobileNavOpen}
          aria-label="Toggle navigation menu"
        >
          {mobileNavOpen ? "Close" : "Menu"}
        </Button>
      </div>

      <div
        className={`sidebar-backdrop ${mobileNavOpen ? "open" : ""}`}
        onClick={() => setMobileNavOpen(false)}
      />

      <aside className={`sidebar ${mobileNavOpen ? "open" : ""}`} aria-label="Primary navigation">
        <div className="sidebar-brand">
          <div className="brand-mark">RC</div>
          <div>
            <div className="brand">RCH Platform</div>
            <div className="brand-sub">Resource Coordination Hub</div>
          </div>
        </div>

        <div className="org-switcher field">
          <label className="label" htmlFor="org-select">
            Active organization
          </label>
          <select
            id="org-select"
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

        <nav className="stack-sm">
          {renderGroup("platform", "Integrations")}
          {renderGroup("operations", "Operations")}
          {renderGroup("governance", "Governance")}
        </nav>

        <div className="sidebar-footer">
          <div className="user-chip">
            <div className="user-chip-name">{session.user.full_name}</div>
            <div className="user-chip-email mono">{session.user.email}</div>
          </div>
          <Button
            variant="secondary"
            size="sm"
            style={{ width: "100%" }}
            onClick={handleSignOut}
          >
            Sign out
          </Button>
        </div>
      </aside>

      <div className="main-wrap">
        <main className="main">{children}</main>
      </div>
    </div>
  );
}
