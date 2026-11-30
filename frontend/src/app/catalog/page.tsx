"use client";

import React, { useCallback, useEffect, useState } from "react";
import { RchApiError, apiRequest } from "@/lib/api";
import { getActiveRole, isOperatorRole } from "@/lib/rbac";
import {
  AlertBanner,
  Button,
  EmptyState,
  LoadingState,
  PageHeader,
  SectionCard,
  StatusBadge,
  TableWrap,
} from "@/components/ui";

interface CatalogTab {
  slug: string;
  label: string;
  writable: boolean;
  columns: string[];
}

const CATALOG_TABS: CatalogTab[] = [
  { slug: "customers", label: "Customers", writable: true, columns: ["customer_code", "name", "email", "currency", "status"] },
  { slug: "contacts", label: "Contacts", writable: false, columns: ["full_name", "email", "phone", "job_title", "status"] },
  { slug: "products", label: "Products", writable: true, columns: ["sku", "name", "product_type", "uom", "unit_cost", "currency", "status"] },
  { slug: "inventory-locations", label: "Inventory locations", writable: true, columns: ["code", "name", "location_type", "warehouse_code"] },
  { slug: "inventory-balances", label: "Inventory balances", writable: true, columns: ["product_id", "location_id", "on_hand_qty", "reserved_qty", "available_qty", "uom"] },
  { slug: "vendors", label: "Vendors", writable: true, columns: ["vendor_code", "name", "contact_email", "currency", "status"] },
  { slug: "sales-orders", label: "Sales orders", writable: false, columns: ["order_number", "customer_id", "status", "total_amount", "currency", "ordered_at"] },
  { slug: "purchase-order-references", label: "Purchase orders", writable: false, columns: ["po_number", "status", "total_amount", "currency", "approval_status"] },
  { slug: "purchase-order-lines", label: "Purchase order lines", writable: false, columns: ["purchase_order_id", "sku", "quantity", "uom", "unit_price", "line_total"] },
  { slug: "goods-receipts", label: "Goods receipts", writable: false, columns: ["receipt_number", "status", "received_at", "company_code"] },
  { slug: "goods-receipt-lines", label: "Goods receipt lines", writable: false, columns: ["goods_receipt_id", "sku", "received_quantity", "accepted_quantity", "rejected_quantity"] },
];

export default function CanonicalCatalogPage() {
  const role = getActiveRole();
  const canWrite = isOperatorRole(role);

  const [activeTab, setActiveTab] = useState<CatalogTab>(CATALOG_TABS[0]);
  const [rows, setRows] = useState<Array<Record<string, unknown>>>([]);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Create/Upsert form fields for supported POST/PUT endpoints
  const [fCode, setFCode] = useState("");
  const [fName, setFName] = useState("");
  const [fEmail, setFEmail] = useState("");
  const [fNumber, setFNumber] = useState("0");
  const [fExtraId, setFExtraId] = useState("");

  const loadRows = useCallback(async (slug: string) => {
    setLoading(true);
    setError(null);
    try {
      const data = await apiRequest<Array<Record<string, unknown>>>(
        `/api/v1/canonical/${slug}`
      );
      setRows(data);
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : `Failed to load ${slug}.`);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const tabParam = new URLSearchParams(window.location.search).get("tab");
    if (tabParam) {
      const matched = CATALOG_TABS.find((t) => t.slug === tabParam);
      if (matched) setActiveTab(matched);
    }
  }, []);

  useEffect(() => {
    loadRows(activeTab.slug);
  }, [activeTab.slug, loadRows]);

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      let method = "POST";
      let body: Record<string, unknown> = {};
      if (activeTab.slug === "customers") {
        body = { customer_code: fCode || null, name: fName, email: fEmail || null };
      } else if (activeTab.slug === "products") {
        body = { sku: fCode, name: fName, unit_cost: Number(fNumber || 0) };
      } else if (activeTab.slug === "inventory-locations") {
        body = { code: fCode, name: fName, location_type: fEmail || "warehouse" };
      } else if (activeTab.slug === "inventory-balances") {
        method = "PUT";
        body = {
          product_id: fCode,
          location_id: fExtraId,
          on_hand_qty: Number(fNumber || 0),
          reserved_qty: 0,
        };
      } else if (activeTab.slug === "vendors") {
        body = { vendor_code: fCode, name: fName, contact_email: fEmail || null };
      }

      await apiRequest(`/api/v1/canonical/${activeTab.slug}`, { method, body });
      setNotice(`Saved ${activeTab.label.toLowerCase()} record.`);
      setFCode("");
      setFName("");
      setFEmail("");
      setFExtraId("");
      await loadRows(activeTab.slug);
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Save failed.");
    } finally {
      setSaving(false);
    }
  }

  const filtered = rows.filter((r) => {
    if (!search.trim()) return true;
    return JSON.stringify(r).toLowerCase().includes(search.trim().toLowerCase());
  });

  return (
    <div>
      <PageHeader
        eyebrow="My Business"
        title={
          activeTab.slug === "inventory-balances" ||
          activeTab.slug === "inventory-locations"
            ? "Inventory"
            : "Business Records"
        }
        subtitle="View customers, products, inventory, vendors, and purchasing records."
        actions={
          <Button variant="secondary" loading={loading} onClick={() => loadRows(activeTab.slug)}>
            Refresh
          </Button>
        }
      />

      {error && (
        <AlertBanner tone="error" title="Catalog error" message={error} onDismiss={() => setError(null)} />
      )}
      {notice && (
        <AlertBanner tone="success" message={notice} onDismiss={() => setNotice(null)} />
      )}

      <div className="row" style={{ flexWrap: "wrap", marginBottom: 16 }}>
        {CATALOG_TABS.map((tab) => (
          <Button
            key={tab.slug}
            size="sm"
            variant={activeTab.slug === tab.slug ? "primary" : "secondary"}
            onClick={() => {
              setActiveTab(tab);
              setSearch("");
              setError(null);
              if (typeof window !== "undefined") {
                const url = new URL(window.location.href);
                url.searchParams.set("tab", tab.slug);
                window.history.replaceState({}, "", url.toString());
              }
            }}
          >
            {tab.label}
          </Button>
        ))}
      </div>

      <SectionCard
        title={activeTab.label}
        subtitle={
          activeTab.writable
            ? "Supports canonical inspection and operator creation/upsert."
            : "Read-only canonical view populated via sync materialization."
        }
        count={filtered.length}
        actions={
          <div className="row" style={{ gap: 8 }}>
            {!activeTab.writable && (
              <StatusBadge tone="neutral">Read-only</StatusBadge>
            )}
            <input
              className="input"
              aria-label="Filter canonical records"
              placeholder="Filter records..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              style={{ width: 220 }}
            />
          </div>
        }
      >
        {loading ? (
          <LoadingState label={`Loading ${activeTab.label.toLowerCase()}...`} />
        ) : filtered.length === 0 ? (
          <EmptyState
            title={`No ${activeTab.label.toLowerCase()} found`}
            description="Records appear here after provider synchronization or manual creation."
          />
        ) : (
          <TableWrap>
            <table>
              <thead>
                <tr>
                  <th>ID</th>
                  {activeTab.columns.map((col) => (
                    <th key={col}>{col}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {filtered.slice(0, 100).map((r) => (
                  <tr key={String(r.id)}>
                    <td className="mono">{String(r.id || "").slice(0, 8)}</td>
                    {activeTab.columns.map((col) => (
                      <td key={col} className={col.includes("id") || col.includes("sku") || col.includes("code") ? "mono" : ""}>
                        {r[col] === null || r[col] === undefined ? "—" : String(r[col])}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        )}
      </SectionCard>

      {activeTab.writable && canWrite && (
        <div style={{ marginTop: 16 }}>
          <SectionCard
            title={
              activeTab.slug === "inventory-balances"
                ? "Upsert inventory balance"
                : `Create ${activeTab.label.slice(0, -1).toLowerCase()}`
            }
            subtitle="Requires Operator, Admin, or Owner role."
          >
            <form onSubmit={handleCreate} className="grid grid-3">
              <div className="field">
                <label className="label" htmlFor="cat-code">
                  {activeTab.slug === "inventory-balances"
                    ? "Product UUID"
                    : activeTab.slug === "products"
                      ? "SKU"
                      : activeTab.slug === "vendors"
                        ? "Vendor code"
                        : activeTab.slug === "inventory-locations"
                          ? "Location code"
                          : "Customer code"}
                </label>
                <input
                  id="cat-code"
                  className="input mono"
                  required={activeTab.slug !== "customers"}
                  value={fCode}
                  onChange={(e) => setFCode(e.target.value)}
                />
              </div>

              {activeTab.slug === "inventory-balances" ? (
                <div className="field">
                  <label className="label" htmlFor="cat-loc">Location UUID</label>
                  <input
                    id="cat-loc"
                    className="input mono"
                    required
                    value={fExtraId}
                    onChange={(e) => setFExtraId(e.target.value)}
                  />
                </div>
              ) : (
                <div className="field">
                  <label className="label" htmlFor="cat-name">Name</label>
                  <input
                    id="cat-name"
                    className="input"
                    required
                    value={fName}
                    onChange={(e) => setFName(e.target.value)}
                  />
                </div>
              )}

              {(activeTab.slug === "products" || activeTab.slug === "inventory-balances") ? (
                <div className="field">
                  <label className="label" htmlFor="cat-num">
                    {activeTab.slug === "products" ? "Unit cost" : "On-hand qty"}
                  </label>
                  <input
                    id="cat-num"
                    type="number"
                    step="0.0001"
                    className="input mono"
                    required
                    value={fNumber}
                    onChange={(e) => setFNumber(e.target.value)}
                  />
                </div>
              ) : (
                <div className="field">
                  <label className="label" htmlFor="cat-email">
                    {activeTab.slug === "inventory-locations" ? "Location type" : "Email (optional)"}
                  </label>
                  <input
                    id="cat-email"
                    className="input"
                    value={fEmail}
                    onChange={(e) => setFEmail(e.target.value)}
                    placeholder={activeTab.slug === "inventory-locations" ? "warehouse" : "ops@example.com"}
                  />
                </div>
              )}

              <div className="row" style={{ alignItems: "flex-end" }}>
                <Button type="submit" loading={saving}>
                  {activeTab.slug === "inventory-balances" ? "Upsert balance" : "Create"}
                </Button>
              </div>
            </form>
          </SectionCard>
        </div>
      )}
    </div>
  );
}
