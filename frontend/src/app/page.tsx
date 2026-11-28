"use client";

import React, { useEffect, useState } from "react";
import { OverviewResponse, RchApiError, apiRequest } from "@/lib/api";

export default function OverviewPage() {
  const [data, setData] = useState<OverviewResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  async function fetchOverview() {
    setLoading(true);
    setError(null);
    try {
      const res = await apiRequest<OverviewResponse>("/api/v1/overview");
      setData(res);
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? `${err.message} (corr: ${err.correlationId || "n/a"})`
          : "Failed to load overview metrics."
      );
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    fetchOverview();
  }, []);

  return (
    <div>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          marginBottom: 16,
        }}
      >
        <div>
          <h1 style={{ margin: 0 }}>Overview</h1>
          <p style={{ color: "var(--muted)", margin: "4px 0 0" }}>
            Live organization operational status and infrastructure health.
          </p>
        </div>
        <button className="btn btn-secondary" onClick={fetchOverview}>
          Refresh
        </button>
      </div>

      {error && <div className="error-box">{error}</div>}
      {loading && <div className="card">Loading live backend metrics...</div>}

      {data && (
        <>
          <div className="card">
            <h2 style={{ marginTop: 0, fontSize: 16 }}>Active Organization</h2>
            <div className="grid grid-3">
              <div>
                <div className="label">Name</div>
                <div>{data.organization.name}</div>
              </div>
              <div>
                <div className="label">Slug</div>
                <div className="mono">{data.organization.slug}</div>
              </div>
              <div>
                <div className="label">Your Role</div>
                <span className="badge">{data.organization.role}</span>
              </div>
            </div>
          </div>

          <div className="grid grid-3" style={{ marginBottom: 18 }}>
            {Object.entries(data.metrics).map(([key, value]) => (
              <div className="card" key={key} style={{ marginBottom: 0 }}>
                <div className="label">{key.replace(/_/g, " ")}</div>
                <div style={{ fontSize: 28, fontWeight: 700 }}>{value}</div>
              </div>
            ))}
          </div>

          <div className="card">
            <h2 style={{ marginTop: 0, fontSize: 16 }}>Core Infrastructure</h2>
            <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
              {Object.entries(data.infrastructure).map(([service, ok]) => (
                <span
                  key={service}
                  className={`badge ${ok ? "badge-ok" : "badge-danger"}`}
                >
                  {service}: {ok ? "connected" : "unavailable"}
                </span>
              ))}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
