"use client";

import React, { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { AnimatePresence, MotionConfig, motion } from "motion/react";
import gsap from "gsap";
import {
  AuthSession,
  RchApiError,
  SESSION_EXPIRED_EVENT,
  apiRequest,
  loadSession,
  logoutSession,
  saveSession,
} from "@/lib/api";
import { MemberRole, OPERATOR_ROLES, getActiveRole, hasAnyRole } from "@/lib/rbac";
import { AlertBanner, Button, StatusBadge } from "@/components/ui";

interface NavItem {
  href: string;
  label: string;
  group: "home" | "integrations" | "operations" | "admin";
  keywords?: string;
  allowedRoles?: readonly MemberRole[];
}

const NAV_ITEMS: NavItem[] = [
  { href: "/", label: "Home", group: "home", keywords: "overview dashboard status" },
  { href: "/connections", label: "Connected Systems", group: "integrations", keywords: "connections integrations hubspot erpnext odoo manifest" },
  { href: "/sync", label: "Synchronization", group: "operations", keywords: "data updates sync runs dead letter retry" },
  { href: "/identity-review", label: "Review Conflicts", group: "operations", keywords: "identity resolution ambiguity duplicates review matches", allowedRoles: OPERATOR_ROLES },
  { href: "/mappings", label: "Field Mapping", group: "operations", keywords: "field matching transform rules" },
  { href: "/stock-policies", label: "Source of Truth", group: "operations", keywords: "stock policies ownership conflicts" },
  { href: "/telegram", label: "Telegram Bot", group: "operations", keywords: "telegram byob bot notifications approvals" },
  { href: "/audit", label: "Team & Permissions", group: "admin", keywords: "audit settings members governance privacy activity" },
];

const QUICK_JUMP_EXTRA: NavItem[] = [
  { href: "/discovery", label: "Available Features", group: "integrations", keywords: "capability discovery metadata schema" },
  { href: "/workflows", label: "Order Approvals", group: "operations", keywords: "workflows procurement approval" },
  { href: "/catalog", label: "Business Records (Internal)", group: "operations", keywords: "canonical catalog customers products inventory" },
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
    case "/telegram":
      return (
        <svg {...common}>
          <path d="M14 2L7.5 8.5" />
          <path d="M14 2l-4 12-2.5-5.5L2 6l12-4z" />
        </svg>
      );
    case "/stock-policies":
      return (
        <svg {...common}>
          <path d="M8 2L13.5 4.5V8c0 3.2-2.2 5.2-5.5 6-3.3-.8-5.5-2.8-5.5-6V4.5L8 2z" />
        </svg>
      );
    case "/catalog?tab=inventory-balances":
      return (
        <svg {...common}>
          <path d="M2.5 5.5L8 2.5l5.5 3v5L8 13.5l-5.5-3v-5z" />
          <path d="M2.5 5.5L8 8.5l5.5-3M8 8.5v5" />
        </svg>
      );
    case "/catalog":
      return (
        <svg {...common}>
          <rect x="2.5" y="2.5" width="11" height="11" rx="1.5" />
          <path d="M5.5 6h5M5.5 8.5h5M5.5 11h3" />
        </svg>
      );
    case "/identity-review":
      return (
        <svg {...common}>
          <circle cx="6" cy="5.5" r="2.2" />
          <path d="M2.5 13c0-2 1.6-3.2 3.5-3.2s3.5 1.2 3.5 3.2" />
          <path d="M11 6l1.5 1.5L15 5" />
        </svg>
      );
    case "/audit":
      return (
        <svg {...common}>
          <circle cx="6" cy="5.5" r="2" />
          <path d="M2.5 12.5c0-1.8 1.5-3 3.5-3s3.5 1.2 3.5 3" />
          <path d="M11 4.5h3M11 7.5h3M11 10.5h2" />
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
  const router = useRouter();
  const [session, setSession] = useState<AuthSession | null>(null);
  const [ready, setReady] = useState(false);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [cmdOpen, setCmdOpen] = useState(false);
  const [cmdQuery, setCmdQuery] = useState("");
  const [currentSearch, setCurrentSearch] = useState("");
  const mainRef = useRef<HTMLElement>(null);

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

    function onSessionExpired() {
      setSession(null);
      setAuthError("Your session has expired. Please sign in again.");
    }
    function onStorage(e: StorageEvent) {
      if (e.key === "rch_auth_session_v1") {
        setSession(loadSession());
      }
    }
    window.addEventListener(SESSION_EXPIRED_EVENT, onSessionExpired);
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener(SESSION_EXPIRED_EVENT, onSessionExpired);
      window.removeEventListener("storage", onStorage);
    };
  }, []);

  useEffect(() => {
    setMobileNavOpen(false);
    setCmdOpen(false);
    if (typeof window !== "undefined") {
      setCurrentSearch(window.location.search);
    }
  }, [pathname]);

  useEffect(() => {
    if (!mainRef.current || typeof window === "undefined") return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const ctx = gsap.context(() => {
      gsap.fromTo(
        mainRef.current,
        { opacity: 0, y: 6 },
        {
          opacity: 1,
          y: 0,
          duration: 0.28,
          ease: "power2.out",
          clearProps: "transform,opacity",
        }
      );
    }, mainRef);
    return () => ctx.revert();
  }, [pathname]);

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setCmdOpen((prev) => !prev);
        setCmdQuery("");
      } else if (e.key === "Escape") {
        setCmdOpen(false);
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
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

  async function handleSignOut() {
    await logoutSession();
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
                Connect your business systems. Manage your operations in one place.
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
                    pattern="^[a-z0-9](?:[a-z0-9]|-)*$"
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

  if (pathname === "/super-admin" || pathname.startsWith("/super-admin/")) {
    return <>{children}</>;
  }

  const isNavActive = (href: string) => {
    if (href === "/") return pathname === "/";
    if (href.includes("?")) {
      const [base, query] = href.split("?");
      return pathname === base && currentSearch.includes(query);
    }
    if (href === "/catalog" && currentSearch.includes("tab=inventory-balances")) {
      return false;
    }
    return pathname === href || pathname.startsWith(`${href}/`);
  };

  const activeRole = getActiveRole(session);
  const visibleNavItems = NAV_ITEMS.filter(
    (item) => !item.allowedRoles || hasAnyRole(activeRole, item.allowedRoles)
  );
  const allQuickJumpItems = [...visibleNavItems, ...QUICK_JUMP_EXTRA];
  const currentNav = allQuickJumpItems.find((item) => isNavActive(item.href));
  const activeOrg = session.organizations.find((o) => o.id === session.activeOrganizationId);
  const cmdMatches = allQuickJumpItems.filter(
    (item) =>
      !cmdQuery.trim() ||
      item.label.toLowerCase().includes(cmdQuery.trim().toLowerCase()) ||
      item.href.toLowerCase().includes(cmdQuery.trim().toLowerCase()) ||
      (item.keywords && item.keywords.toLowerCase().includes(cmdQuery.trim().toLowerCase()))
  );

  const renderGroup = (
    group: NavItem["group"],
    label: string
  ) => {
    const items = visibleNavItems.filter((item) => item.group === group);
    if (items.length === 0) return null;
    return (
      <div key={group}>
        <div className="nav-section-label">{label}</div>
        <div className="nav">
          {items.map((item) => (
            <Link
              key={item.href}
              href={item.href}
              title={sidebarCollapsed ? item.label : undefined}
              className={`nav-link ${isNavActive(item.href) ? "active" : ""}`}
              onClick={() => {
                setCurrentSearch(
                  item.href.includes("?") ? `?${item.href.split("?")[1]}` : ""
                );
              }}
            >
              <NavIcon href={item.href} />
              <span className="nav-label">{item.label}</span>
            </Link>
          ))}
        </div>
      </div>
    );
  };

  return (
    <MotionConfig reducedMotion="user">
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

      <aside
        className={`sidebar ${mobileNavOpen ? "open" : ""} ${sidebarCollapsed ? "collapsed" : ""}`.trim()}
        aria-label="Primary navigation"
      >
        <div className="sidebar-brand">
          <div className="brand-mark">RC</div>
          <div className="brand-text">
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
          {renderGroup("home", "Home")}
          {renderGroup("integrations", "Integrations")}
          {renderGroup("operations", "Operations")}
          {renderGroup("admin", "Administration")}
        </nav>

        <div className="sidebar-footer">
          <div className="user-chip">
            <div className="user-chip-name">{session.user.full_name}</div>
            <div className="user-chip-email mono">{session.user.email}</div>
          </div>
          <Button
            variant="ghost"
            size="sm"
            style={{ width: "100%", marginBottom: 6 }}
            onClick={() => setSidebarCollapsed((prev) => !prev)}
          >
            {sidebarCollapsed ? "Expand" : "Collapse sidebar"}
          </Button>
          <Button
            variant="secondary"
            size="sm"
            style={{ width: "100%" }}
            onClick={handleSignOut}
          >
            {sidebarCollapsed ? "Exit" : "Sign out"}
          </Button>
        </div>
      </aside>

      <div className="main-wrap">
        <header className="topbar">
          <div className="topbar-left">
            <span className="topbar-context">
              {currentNav ? currentNav.label : "Resource Coordination Hub"}
            </span>
            {activeOrg && (
              <StatusBadge tone="info">
                {activeOrg.name} • {activeOrg.role || "member"}
              </StatusBadge>
            )}
          </div>
          <div className="topbar-right">
            <button
              type="button"
              className="cmd-trigger"
              onClick={() => {
                setCmdOpen(true);
                setCmdQuery("");
              }}
            >
              <span>Quick jump...</span>
              <span className="kbd-hint">⌘K</span>
            </button>
            <StatusBadge tone="neutral">{session.user.full_name}</StatusBadge>
          </div>
        </header>
        <main ref={mainRef} className="main">{children}</main>
      </div>

      <AnimatePresence>
      {cmdOpen && (
        <motion.div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="Quick navigation"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.16 }}
          onClick={() => setCmdOpen(false)}
        >
          <motion.div
            className="modal-panel"
            initial={{ opacity: 0, scale: 0.97, y: 6 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.97, y: 6 }}
            transition={{ duration: 0.2, ease: "easeOut" }}
            onClick={(e) => e.stopPropagation()}
          >
            <h3 className="modal-title">Quick jump</h3>
            <p className="modal-desc">Navigate to any permitted RCH workspace.</p>
            <input
              autoFocus
              className="input"
              aria-label="Filter routes"
              placeholder="Type a page name..."
              value={cmdQuery}
              onChange={(e) => setCmdQuery(e.target.value)}
              style={{ marginBottom: 12 }}
            />
            <div className="stack-sm">
              {cmdMatches.map((item) => (
                <Button
                  key={item.href}
                  variant={isNavActive(item.href) ? "primary" : "secondary"}
                  style={{ justifyContent: "space-between", width: "100%" }}
                  onClick={() => {
                    setCmdOpen(false);
                    router.push(item.href);
                  }}
                >
                  <span>{item.label}</span>
                  <span className="mono" style={{ opacity: 0.7 }}>{item.href}</span>
                </Button>
              ))}
            </div>
          </motion.div>
        </motion.div>
      )}
      </AnimatePresence>
    </div>
    </MotionConfig>
  );
}
