import test from "node:test";
import assert from "node:assert/strict";

// Minimal browser globals shim for testing api.ts without extra dependencies
const store = new Map<string, string>();
const dispatchedEvents: string[] = [];

(globalThis as unknown as Record<string, unknown>).window = {
  localStorage: {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => {
      store.set(k, v);
    },
    removeItem: (k: string) => {
      store.delete(k);
    },
  },
  dispatchEvent: (ev: { type: string }) => {
    dispatchedEvents.push(ev.type);
    return true;
  },
};

(globalThis as unknown as Record<string, unknown>).CustomEvent = class {
  type: string;
  constructor(type: string) {
    this.type = type;
  }
};

import {
  SESSION_EXPIRED_EVENT,
  apiRequest,
  loadSession,
  logoutSession,
  saveSession,
} from "../src/lib/api.ts";

function seedSession(token = "expired-token") {
  store.clear();
  dispatchedEvents.length = 0;
  saveSession({
    accessToken: token,
    activeOrganizationId: "org-1",
    user: {
      id: "user-1",
      email: "owner@example.com",
      full_name: "Owner",
      is_active: true,
    },
    organizations: [
      {
        id: "org-1",
        name: "Acme",
        slug: "acme",
        is_active: true,
        role: "owner",
        created_at: "2026-01-01T00:00:00Z",
      },
    ],
  });
}

test("automatic single-flight refresh retries concurrent 401 requests exactly once", async () => {
  seedSession("stale-jwt");
  let refreshCalls = 0;
  const authHeadersSeen: string[] = [];

  globalThis.fetch = (async (url: string | URL | Request, init?: RequestInit) => {
    const u = String(url);
    if (u.endsWith("/api/v1/auth/refresh")) {
      refreshCalls += 1;
      await new Promise((r) => setTimeout(r, 15));
      return new Response(
        JSON.stringify({
          access_token: "fresh-jwt",
          user: loadSession()!.user,
          active_organization: loadSession()!.organizations[0],
          organizations: loadSession()!.organizations,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }

    const headers = (init?.headers || {}) as Record<string, string>;
    const auth = headers["Authorization"] || "";
    authHeadersSeen.push(auth);
    if (auth === "Bearer stale-jwt") {
      return new Response(
        JSON.stringify({ error: { message: "Access token has expired." } }),
        { status: 401 }
      );
    }
    return new Response(JSON.stringify({ ok: true, path: u }), { status: 200 });
  }) as typeof fetch;

  const [r1, r2, r3] = await Promise.all([
    apiRequest<{ ok: boolean }>("/api/v1/overview"),
    apiRequest<{ ok: boolean }>("/api/v1/connections"),
    apiRequest<{ ok: boolean }>("/api/v1/audit-events"),
  ]);

  assert.equal(r1.ok, true);
  assert.equal(r2.ok, true);
  assert.equal(r3.ok, true);
  assert.equal(refreshCalls, 1);
  assert.equal(loadSession()?.accessToken, "fresh-jwt");
  assert.equal(
    authHeadersSeen.filter((h) => h === "Bearer fresh-jwt").length,
    3
  );
});

test("refresh failure clears session, notifies UI, and does not loop", async () => {
  seedSession("stale-jwt");
  let refreshCalls = 0;

  globalThis.fetch = (async (url: string | URL | Request) => {
    const u = String(url);
    if (u.endsWith("/api/v1/auth/refresh")) {
      refreshCalls += 1;
      return new Response(JSON.stringify({ detail: "Refresh expired" }), {
        status: 401,
      });
    }
    return new Response(JSON.stringify({ detail: "Access token has expired." }), {
      status: 401,
    });
  }) as typeof fetch;

  await assert.rejects(() => apiRequest("/api/v1/overview"));
  assert.equal(refreshCalls, 1);
  assert.equal(loadSession(), null);
  assert.ok(dispatchedEvents.includes(SESSION_EXPIRED_EVENT));
});

test("no infinite retry loop when refreshed token still returns 401", async () => {
  seedSession("stale-jwt");
  let refreshCalls = 0;
  let apiCalls = 0;

  globalThis.fetch = (async (url: string | URL | Request) => {
    const u = String(url);
    if (u.endsWith("/api/v1/auth/refresh")) {
      refreshCalls += 1;
      return new Response(
        JSON.stringify({
          access_token: "fresh-jwt",
          user: loadSession()!.user,
          active_organization: loadSession()!.organizations[0],
          organizations: loadSession()!.organizations,
        }),
        { status: 200 }
      );
    }
    apiCalls += 1;
    return new Response(JSON.stringify({ detail: "Unauthorized" }), {
      status: 401,
    });
  }) as typeof fetch;

  await assert.rejects(() => apiRequest("/api/v1/overview"));
  assert.equal(refreshCalls, 1);
  assert.equal(apiCalls, 2); // initial + 1 retry
});

test("logoutSession calls /api/v1/auth/logout and clears localStorage", async () => {
  seedSession("valid-jwt");
  let logoutCalled = false;

  globalThis.fetch = (async (url: string | URL | Request) => {
    if (String(url).endsWith("/api/v1/auth/logout")) {
      logoutCalled = true;
    }
    return new Response(JSON.stringify({ ok: true }), { status: 200 });
  }) as typeof fetch;

  await logoutSession();
  assert.equal(logoutCalled, true);
  assert.equal(loadSession(), null);
});
