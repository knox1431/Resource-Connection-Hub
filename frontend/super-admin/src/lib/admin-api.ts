const configuredApiBaseUrl = process.env.NEXT_PUBLIC_API_BASE_URL;
if (process.env.NODE_ENV === "production" && !configuredApiBaseUrl) {
  throw new Error("NEXT_PUBLIC_API_BASE_URL must be set for production builds.");
}
const developmentApiBaseUrl =
  process.env.NODE_ENV === "development" ? "http://localhost:8000" : "";
export const API_BASE_URL = configuredApiBaseUrl || developmentApiBaseUrl;

export interface AdminApiErrorPayload {
  error?: {
    category?: string;
    code?: string;
    message?: string;
    remediation?: string | null;
    correlation_id?: string;
  };
  detail?: string;
}

export class AdminApiError extends Error {
  status: number;
  category: string;
  code: string;
  remediation?: string | null;
  correlationId?: string;

  constructor(status: number, payload: AdminApiErrorPayload) {
    const msg =
      payload.error?.message ||
      payload.detail ||
      `Request failed with HTTP ${status}`;
    super(msg);
    this.status = status;
    this.category = payload.error?.category || "api_error";
    this.code = payload.error?.code || `http_${status}`;
    this.remediation = payload.error?.remediation;
    this.correlationId = payload.error?.correlation_id;
  }
}

export interface AdminUserSummary {
  id: string;
  email: string;
  full_name: string;
  is_active: boolean;
  is_platform_admin: boolean;
}

export interface AdminAuthSession {
  accessToken: string;
  user: AdminUserSummary;
}

const ADMIN_STORAGE_KEY = "rch_admin_auth_session_v1";
export const ADMIN_SESSION_EXPIRED_EVENT = "rch:admin-session-expired";

export function loadAdminSession(): AdminAuthSession | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(ADMIN_STORAGE_KEY);
    if (!raw) return null;
    return JSON.parse(raw) as AdminAuthSession;
  } catch {
    return null;
  }
}

export function saveAdminSession(session: AdminAuthSession | null): void {
  if (typeof window === "undefined") return;
  if (!session) {
    window.localStorage.removeItem(ADMIN_STORAGE_KEY);
    return;
  }
  window.localStorage.setItem(ADMIN_STORAGE_KEY, JSON.stringify(session));
}

let inFlightAdminRefresh: Promise<AdminAuthSession | null> | null = null;

function notifyAdminSessionExpired(): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent(ADMIN_SESSION_EXPIRED_EVENT));
  }
}

async function performAdminRefresh(
  failedToken: string | undefined
): Promise<AdminAuthSession | null> {
  const current = loadAdminSession();
  if (current && failedToken && current.accessToken !== failedToken) {
    return current;
  }
  try {
    const resp = await fetch(`${API_BASE_URL}/api/v1/super-admin/auth/refresh`, {
      method: "POST",
      credentials: "include",
    });
    if (!resp.ok) {
      saveAdminSession(null);
      notifyAdminSessionExpired();
      return null;
    }
    const data = (await resp.json()) as {
      access_token: string;
      user: AdminUserSummary;
    };
    const nextSession: AdminAuthSession = {
      accessToken: data.access_token,
      user: data.user,
    };
    saveAdminSession(nextSession);
    return nextSession;
  } catch {
    return null;
  }
}

export async function refreshAdminSession(
  failedToken?: string
): Promise<AdminAuthSession | null> {
  if (!inFlightAdminRefresh) {
    inFlightAdminRefresh = performAdminRefresh(failedToken).finally(() => {
      inFlightAdminRefresh = null;
    });
  }
  return inFlightAdminRefresh;
}

export async function adminLogin(
  email: string,
  password: string
): Promise<AdminAuthSession> {
  const resp = await fetch(`${API_BASE_URL}/api/v1/super-admin/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "include",
    body: JSON.stringify({ email, password }),
  });

  const payload = (await resp.json().catch(() => ({}))) as AdminApiErrorPayload & {
    access_token?: string;
    user?: AdminUserSummary;
  };
  if (!resp.ok || !payload.access_token || !payload.user) {
    throw new AdminApiError(resp.status, payload);
  }
  const session: AdminAuthSession = {
    accessToken: payload.access_token,
    user: payload.user,
  };
  saveAdminSession(session);
  return session;
}

export async function adminLogout(): Promise<void> {
  try {
    await fetch(`${API_BASE_URL}/api/v1/super-admin/auth/logout`, {
      method: "POST",
      credentials: "include",
    });
  } catch {
    // Best-effort server revocation; always clear local admin session
  }
  saveAdminSession(null);
}

export async function adminApiRequest<T>(
  path: string,
  options: {
    method?: string;
    body?: unknown;
    _retried?: boolean;
  } = {}
): Promise<T> {
  const session = loadAdminSession();
  const headers: Record<string, string> = {};
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }
  if (session?.accessToken) {
    headers["Authorization"] = `Bearer ${session.accessToken}`;
  }

  const resp = await fetch(`${API_BASE_URL}${path}`, {
    method: options.method || "GET",
    headers,
    credentials: "include",
    body:
      options.body === undefined
        ? undefined
        : typeof options.body === "string"
          ? options.body
          : JSON.stringify(options.body),
  });

  if (resp.status === 401 && !options._retried) {
    const refreshed = await refreshAdminSession(session?.accessToken);
    if (refreshed) {
      return adminApiRequest<T>(path, { ...options, _retried: true });
    }
  }

  const text = await resp.text();
  let parsed: unknown = {};
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = { detail: text };
    }
  }
  if (!resp.ok) {
    throw new AdminApiError(resp.status, parsed as AdminApiErrorPayload);
  }
  return parsed as T;
}
