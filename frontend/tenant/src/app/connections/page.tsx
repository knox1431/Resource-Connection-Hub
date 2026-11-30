"use client";

import React, { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { AnimatePresence, motion } from "motion/react";
import gsap from "gsap";
import {
  ConnectionItem,
  ConnectorManifestItem,
  DiscoveredCapabilityItem,
  HealthCheckResult,
  IntegrationDefinitionItem,
  RchApiError,
  SyncRunItem,
  apiRequest,
} from "@/lib/api";
import {
  AlertBanner,
  Button,
  CollapsiblePanel,
  ConfirmDialog,
  EmptyState,
  FormField,
  LoadingState,
  PageHeader,
  SectionCard,
  StatusBadge,
  StepProgress,
  TableWrap,
  Tooltip,
  statusTone,
} from "@/components/ui";
import { getActiveRole, isAdminRole, isOperatorRole } from "@/lib/rbac";

const WIZARD_STORAGE_KEY = "rch_conn_wizard_v2";

const LOCAL_TEST_PROVIDER_TEMPLATE = {
  connector_key: "generic-local-test-provider",
  provider_name: "RCH Local Test Harness (Non-Production)",
  product_name: "Generic Local Test Provider",
  product_version: "1.0",
  connector_version: "1.0.0",
  is_test_provider: true,
  description:
    "Generic local test provider strictly for validating RCH connector, sync, and workflow behaviors. Not a real external integration.",
  auth_methods: [
    "oauth2_auth_code_pkce",
    "oauth2_client_credentials",
    "api_key",
    "bearer_token",
    "basic",
  ],
  supported_resources: [
    {
      name: "customers",
      operations: ["read", "list", "create"],
      supports_read: true,
      supports_write: true,
      supports_delete: false,
      supports_compensation: false,
    },
    {
      name: "products",
      operations: ["read", "list"],
      supports_read: true,
      supports_write: false,
      supports_delete: false,
      supports_compensation: false,
    },
    {
      name: "inventory",
      operations: ["read", "list"],
      supports_read: true,
      supports_write: false,
      supports_delete: false,
      supports_compensation: false,
      notes: "Read-only stock balances",
    },
    {
      name: "orders",
      operations: ["read", "list", "create"],
      supports_read: true,
      supports_write: true,
      supports_delete: false,
      supports_compensation: false,
    },
    {
      name: "reservations",
      operations: ["read", "list", "create", "delete", "compensate"],
      supports_read: true,
      supports_write: true,
      supports_delete: true,
      supports_compensation: true,
    },
    {
      name: "purchase_orders",
      operations: ["read", "list", "create"],
      supports_read: true,
      supports_write: true,
      supports_delete: false,
      supports_compensation: false,
    },
  ],
  supported_operations: ["read", "list", "create", "delete", "compensate"],
  pagination_capabilities: {
    strategies: ["cursor", "offset"],
    max_page_size: 200,
    default_page_size: 50,
  },
  webhook_capabilities: {
    supported: true,
    signature_verification: true,
    replay_protection: true,
  },
};

interface ProviderAdapterResource {
  name?: string;
  resource_name?: string;
  operations?: string[];
  supports_read?: boolean;
  supports_write?: boolean;
  supports_delete?: boolean;
  supports_compensation?: boolean;
}

interface ProviderAdapterItem {
  adapter_key: string;
  provider_name: string;
  product_name: string;
  system_category: string;
  supported_versions: string[];
  adapter_version: string;
  is_test_provider: boolean;
  implementation_stage: string;
  description: string;
  supported_auth_methods: string[];
  resources: ProviderAdapterResource[];
  pagination_strategies: string[];
  supports_webhooks: boolean;
  webhook_signature_header: string | null;
  supports_polling: boolean;
  manifest_template?: Record<string, unknown>;
}

function buildManifestFromAdapter(adapter: ProviderAdapterItem): Record<string, unknown> {
  if (adapter.manifest_template) {
    return adapter.manifest_template;
  }
  const resources =
    adapter.resources && adapter.resources.length > 0
      ? adapter.resources.map((r) => {
          const ops =
            r.operations && r.operations.length > 0 ? r.operations : ["read", "list"];
          const hasRead = ops.some((o) => o === "read" || o === "list");
          const hasWrite = ops.some((o) => o === "create" || o === "update" || o === "reserve");
          const hasDelete = ops.includes("delete");
          const hasComp = ops.includes("compensate");
          return {
            name: r.name || r.resource_name || "records",
            operations: ops,
            supports_read: r.supports_read ?? hasRead,
            supports_write: r.supports_write ?? hasWrite,
            supports_delete: r.supports_delete ?? hasDelete,
            supports_compensation: r.supports_compensation ?? hasComp,
          };
        })
      : [
          {
            name: "records",
            operations: ["read", "list"],
            supports_read: true,
            supports_write: false,
            supports_delete: false,
            supports_compensation: false,
          },
        ];

  const allOps = Array.from(new Set(resources.flatMap((r) => r.operations)));
  const strategies =
    adapter.pagination_strategies && adapter.pagination_strategies.length > 0
      ? adapter.pagination_strategies
      : ["offset"];

  return {
    connector_key: adapter.adapter_key,
    provider_name: adapter.provider_name,
    product_name: adapter.product_name,
    product_version: adapter.supported_versions?.[0] || "1.0",
    connector_version: adapter.adapter_version || "1.0.0",
    is_test_provider: adapter.is_test_provider,
    description: adapter.description,
    auth_methods:
      adapter.supported_auth_methods && adapter.supported_auth_methods.length > 0
        ? adapter.supported_auth_methods
        : ["api_key"],
    supported_resources: resources,
    supported_operations: allOps.length > 0 ? allOps : ["read", "list"],
    pagination_capabilities: {
      strategies,
      max_page_size: 100,
      default_page_size: 50,
    },
    webhook_capabilities: {
      supported: Boolean(adapter.supports_webhooks),
      signature_verification: Boolean(
        adapter.supports_webhooks && adapter.webhook_signature_header
      ),
      signature_header: adapter.supports_webhooks
        ? adapter.webhook_signature_header
        : null,
      event_types: [],
    },
    polling_capabilities: {
      supported: Boolean(adapter.supports_polling),
      min_interval_seconds: 60,
      supports_incremental_cursor: false,
    },
    rate_limit_behavior: {
      requests_per_minute: 60,
      burst_limit: 10,
      respects_retry_after: true,
      rate_limit_headers: [],
    },
  };
}

function providerMetaByKey(
  key: string,
  opts?: { isTest?: boolean; productName?: string; description?: string; authMethods?: string[] }
) {
  if (key === "hubspot-crm") {
    return {
      title: "HubSpot",
      category: "CRM",
      group: "native" as const,
      summary: "Manages customers, contacts, deals, and line items.",
      defaultUrl: "https://api.hubapi.com",
      placeholderUrl: "https://api.hubapi.com",
      defaultAuth: "bearer_token",
      credHint: "Found in HubSpot Settings → Integrations → Private Apps.",
      badge: "HS",
    };
  }
  if (key === "odoo-ims") {
    return {
      title: "Odoo",
      category: "ERP / Inventory",
      group: "native" as const,
      summary: "Manages products, warehouse locations, and stock quantities.",
      defaultUrl: "",
      placeholderUrl: "https://your-odoo-instance.com",
      defaultAuth: "api_key",
      credHint: "Found in Odoo Preferences → Account Security → API Keys.",
      badge: "OD",
    };
  }
  if (key === "erpnext-vms") {
    return {
      title: "ERPNext",
      category: "ERP / Vendor Management",
      group: "native" as const,
      summary: "Manages vendors, purchasing records, and item inventory.",
      defaultUrl: "",
      placeholderUrl: "https://your-company.erpnext.com",
      defaultAuth: "api_key",
      credHint: "Found in ERPNext User Settings → API Access → Generate Keys.",
      badge: "EN",
    };
  }
  if (key === "generic-rest") {
    return {
      title: "Generic REST API",
      category: "REST Protocol",
      group: "generic" as const,
      summary: "Connect any JSON/REST service with configurable endpoints and auth.",
      defaultUrl: "",
      placeholderUrl: "https://api.your-service.com",
      defaultAuth: "bearer_token",
      credHint: "Provide your REST API bearer token, API key, or Basic credentials.",
      badge: "RS",
    };
  }
  if (key === "generic-graphql") {
    return {
      title: "Generic GraphQL",
      category: "GraphQL Protocol",
      group: "generic" as const,
      summary: "Connect any GraphQL endpoint with schema introspection and queries.",
      defaultUrl: "",
      placeholderUrl: "https://api.your-service.com/graphql",
      defaultAuth: "bearer_token",
      credHint: "Provide your GraphQL endpoint bearer token or API key.",
      badge: "GQ",
    };
  }
  if (key === "generic-soap") {
    return {
      title: "Generic SOAP / XML",
      category: "SOAP Protocol",
      group: "generic" as const,
      summary: "Connect legacy WSDL/SOAP XML enterprise services.",
      defaultUrl: "",
      placeholderUrl: "https://api.your-service.com/soap",
      defaultAuth: "basic",
      credHint: "Provide Basic auth or WS-Security credentials for your SOAP service.",
      badge: "SP",
    };
  }
  return {
    title: opts?.isTest
      ? "Local Test Provider"
      : opts?.productName || key,
    category: opts?.isTest ? "NON-PRODUCTION" : "Connector",
    group: opts?.isTest ? ("demo" as const) : ("generic" as const),
    summary:
      opts?.description ||
      "Practice test system for validating connections and workflows safely.",
    defaultUrl: opts?.isTest ? "http://test-provider:8100" : "",
    placeholderUrl: opts?.isTest ? "http://test-provider:8100" : "https://your-api-host.com",
    defaultAuth: opts?.authMethods?.[0] || "api_key",
    credHint:
      "Use the Local Test Provider API key or token configured in your test environment.",
    badge: "TP",
  };
}

function providerMeta(manifest: ConnectorManifestItem) {
  return providerMetaByKey(manifest.connector_key, {
    isTest: manifest.is_test_provider,
    productName: manifest.product_name,
    description: manifest.description ?? undefined,
    authMethods: manifest.auth_methods,
  });
}

function friendlyStatus(c: ConnectionItem): {
  key: "connected" | "draft" | "unhealthy";
  label: string;
  tone: "ok" | "warn" | "danger";
} {
  if (c.health_status === "healthy" && c.status === "active") {
    return { key: "connected", label: "Connected", tone: "ok" };
  }
  if (c.health_status === "unhealthy" || c.status === "error") {
    return { key: "unhealthy", label: "Unhealthy", tone: "danger" };
  }
  return { key: "draft", label: "Draft / Needs Check", tone: "warn" };
}

function isValidHttpUrl(val: string): boolean {
  try {
    const u = new URL(val.trim());
    return u.protocol === "http:" || u.protocol === "https:";
  } catch {
    return false;
  }
}

function isPlaceholderUrl(val: string): boolean {
  try {
    const host = new URL(val.trim()).hostname.toLowerCase();
    return (
      host === "example.com" ||
      host.endsWith(".example.com") ||
      host === "example.org" ||
      host.endsWith(".example.org") ||
      host === "example.net" ||
      host.endsWith(".example.net") ||
      host.endsWith(".invalid") ||
      host === "your-company.erpnext.com" ||
      host === "api.your-service.com" ||
      host === "your-odoo-instance.com"
    );
  } catch {
    return false;
  }
}

function friendlyVerifyError(err: unknown): string {
  if (err instanceof RchApiError) {
    if (err.category === "authentication_error" || err.status === 401) {
      return `Authentication failed: ${err.message}. Check your credentials and try again.`;
    }
    if (err.category === "authorization_error" || err.status === 403) {
      return `Permission denied: ${err.message}. Verify the account or token scopes.`;
    }
    return `${err.message}${err.remediation ? ` — ${err.remediation}` : ""}`;
  }
  return "Could not reach or verify the provider. Check the URL and credentials and retry.";
}

export default function ConnectionsPage() {
  const role = getActiveRole();
  const canAdmin = isAdminRole(role);
  const canOperate = isOperatorRole(role);

  const [manifests, setManifests] = useState<ConnectorManifestItem[]>([]);
  const [connections, setConnections] = useState<ConnectionItem[]>([]);
  const [capsByConn, setCapsByConn] = useState<
    Record<string, DiscoveredCapabilityItem[]>
  >({});
  const [lastSyncByConn, setLastSyncByConn] = useState<Record<string, string>>(
    {}
  );
  const [adapters, setAdapters] = useState<ProviderAdapterItem[]>([]);
  const [adaptersError, setAdaptersError] = useState<string | null>(null);
  const [selectingAdapterKey, setSelectingAdapterKey] = useState<string | null>(
    null
  );
  const [hubspotTemplate, setHubspotTemplate] = useState<Record<
    string,
    unknown
  > | null>(null);
  const [erpnextTemplate, setErpnextTemplate] = useState<Record<
    string,
    unknown
  > | null>(null);
  const [odooTemplate, setOdooTemplate] = useState<Record<
    string,
    unknown
  > | null>(null);

  // Overview search & filters
  const [searchQuery, setSearchQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [testingConnId, setTestingConnId] = useState<string | null>(null);
  const [disconnectTarget, setDisconnectTarget] =
    useState<ConnectionItem | null>(null);
  const [disconnecting, setDisconnecting] = useState(false);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // 5-Step Guided Wizard State
  const [wizardOpen, setWizardOpen] = useState(false);
  const [wizardStep, setWizardStep] = useState<1 | 2 | 3 | 4 | 5>(1);
  const [selectedManifestId, setSelectedManifestId] = useState("");
  const [connName, setConnName] = useState("");
  const [connBaseUrl, setConnBaseUrl] = useState("http://test-provider:8100");
  const [connAuthMethod, setConnAuthMethod] = useState("api_key");
  const [healthCheckMethod, setHealthCheckMethod] = useState<"GET" | "HEAD" | "POST">("GET");
  const [healthCheckPath, setHealthCheckPath] = useState("");
  const [odooDatabase, setOdooDatabase] = useState("");
  const [odooHostingType, setOdooHostingType] = useState(
    "self_hosted_community"
  );

  // Step 2 secret inputs (never persisted to sessionStorage/localStorage)
  const [apiKeyInput, setApiKeyInput] = useState("");
  const [apiSecretInput, setApiSecretInput] = useState("");
  const [usernameInput, setUsernameInput] = useState("");
  const [apiKeyHeader, setApiKeyHeader] = useState("X-API-Key");
  const [bearerInput, setBearerInput] = useState("");
  const [basicUser, setBasicUser] = useState("");
  const [basicPass, setBasicPass] = useState("");
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [tokenUrl, setTokenUrl] = useState("");
  const [scopesInput, setScopesInput] = useState("read:all");

  // Step 3-5 state
  const [createdConnId, setCreatedConnId] = useState<string | null>(null);
  const [configSaved, setConfigSaved] = useState(false);
  const [credsSaved, setCredsSaved] = useState(false);
  const [configCheckError, setConfigCheckError] = useState<string | null>(null);
  const [credsCheckError, setCredsCheckError] = useState<string | null>(null);
  const [showStep2Errors, setShowStep2Errors] = useState(false);
  const [verifying, setVerifying] = useState(false);
  const [verifyPhase, setVerifyPhase] = useState<string | null>(null);
  const [healthResult, setHealthResult] = useState<HealthCheckResult | null>(
    null
  );
  const [discovering, setDiscovering] = useState(false);
  const [discoveredCaps, setDiscoveredCaps] = useState<
    DiscoveredCapabilityItem[]
  >([]);
  const [selectedResources, setSelectedResources] = useState<string[]>([]);
  const [syncDirection, setSyncDirection] = useState<
    "read_only" | "read_write"
  >("read_only");
  const [confirmWriteAck, setConfirmWriteAck] = useState(false);
  const [activating, setActivating] = useState(false);
  const [activatedDef, setActivatedDef] =
    useState<IntegrationDefinitionItem | null>(null);

  // Admin manifest controls
  const [manifestJson, setManifestJson] = useState(
    JSON.stringify(LOCAL_TEST_PROVIDER_TEMPLATE, null, 2)
  );
  const [registeringManifest, setRegisteringManifest] = useState(false);
  const [registeringHubSpot, setRegisteringHubSpot] = useState(false);
  const [registeringErpNext, setRegisteringErpNext] = useState(false);
  const [registeringOdoo, setRegisteringOdoo] = useState(false);
  const [updatingManifestId, setUpdatingManifestId] = useState<string | null>(
    null
  );
  const [confirmDeprecate, setConfirmDeprecate] =
    useState<ConnectorManifestItem | null>(null);

  const wizardContainerRef = useRef<HTMLDivElement>(null);

  async function loadAll() {
    setLoading(true);
    setError(null);
    setAdaptersError(null);
    try {
      const [mData, cData, adaptersData, syncRuns] = await Promise.all([
        apiRequest<ConnectorManifestItem[]>("/api/v1/connectors"),
        apiRequest<ConnectionItem[]>("/api/v1/connections"),
        apiRequest<ProviderAdapterItem[]>("/api/v1/integrations/adapters").catch(
          (err) => {
            setAdaptersError(
              err instanceof RchApiError
                ? err.message
                : "Failed to load connector provider catalog."
            );
            return [] as ProviderAdapterItem[];
          }
        ),
        apiRequest<SyncRunItem[]>("/api/v1/sync/runs").catch(() => []),
      ]);
      setAdapters(adaptersData);
      const hs = adaptersData.find((a) => a.adapter_key === "hubspot-crm");
      if (hs) setHubspotTemplate(buildManifestFromAdapter(hs));
      const erp = adaptersData.find((a) => a.adapter_key === "erpnext-vms");
      if (erp) setErpnextTemplate(buildManifestFromAdapter(erp));
      const odoo = adaptersData.find((a) => a.adapter_key === "odoo-ims");
      if (odoo) setOdooTemplate(buildManifestFromAdapter(odoo));

      setManifests(mData);
      setConnections(cData);

      const syncMap: Record<string, string> = {};
      for (const run of syncRuns) {
        if (
          run.status === "completed" &&
          run.completed_at &&
          !syncMap[run.connection_id]
        ) {
          syncMap[run.connection_id] = run.completed_at;
        }
      }
      setLastSyncByConn(syncMap);

      const capEntries = await Promise.all(
        cData.map(async (conn) => {
          const caps = await apiRequest<DiscoveredCapabilityItem[]>(
            `/api/v1/connections/${conn.id}/capabilities`
          ).catch(() => [] as DiscoveredCapabilityItem[]);
          return [conn.id, caps] as const;
        })
      );
      setCapsByConn(Object.fromEntries(capEntries));
    } catch (err) {
      setError(
        err instanceof RchApiError
          ? err.message
          : "Failed to load connected systems."
      );
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadAll();
    if (typeof window === "undefined") return;
    try {
      const raw = window.sessionStorage.getItem(WIZARD_STORAGE_KEY);
      if (raw) {
        const s = JSON.parse(raw);
        if (s.wizardOpen) setWizardOpen(true);
        if (s.wizardStep) setWizardStep(s.wizardStep);
        if (s.selectedManifestId) setSelectedManifestId(s.selectedManifestId);
        if (s.connName) setConnName(s.connName);
        if (s.connBaseUrl) setConnBaseUrl(s.connBaseUrl);
        if (s.connAuthMethod) setConnAuthMethod(s.connAuthMethod);
        if (s.odooDatabase) setOdooDatabase(s.odooDatabase);
        if (s.createdConnId) setCreatedConnId(s.createdConnId);
        if (s.configSaved) setConfigSaved(true);
        if (s.credsSaved) setCredsSaved(true);
        if (s.healthResult) setHealthResult(s.healthResult);
        if (Array.isArray(s.selectedResources))
          setSelectedResources(s.selectedResources);
      }
    } catch {
      // Ignore invalid stored state
    }
  }, []);

  useEffect(() => {
    if (typeof window === "undefined") return;
    if (!wizardOpen) {
      window.sessionStorage.removeItem(WIZARD_STORAGE_KEY);
      return;
    }
    window.sessionStorage.setItem(
      WIZARD_STORAGE_KEY,
      JSON.stringify({
        wizardOpen,
        wizardStep,
        selectedManifestId,
        connName,
        connBaseUrl,
        connAuthMethod,
        odooDatabase,
        createdConnId,
        configSaved,
        credsSaved,
        healthResult,
        selectedResources,
      })
    );
  }, [
    wizardOpen,
    wizardStep,
    selectedManifestId,
    connName,
    connBaseUrl,
    connAuthMethod,
    odooDatabase,
    createdConnId,
    configSaved,
    credsSaved,
    healthResult,
    selectedResources,
  ]);

  // Subtle GSAP wizard step orchestration respecting reduced-motion
  useEffect(() => {
    if (!wizardOpen || !wizardContainerRef.current || typeof window === "undefined")
      return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const ctx = gsap.context(() => {
      gsap.fromTo(
        ".wizard-step-body",
        { opacity: 0, y: 6 },
        {
          opacity: 1,
          y: 0,
          duration: 0.24,
          ease: "power2.out",
          clearProps: "transform,opacity",
        }
      );
    }, wizardContainerRef);
    return () => ctx.revert();
  }, [wizardOpen, wizardStep]);

  const activeManifests = useMemo(
    () => manifests.filter((m) => m.status === "active"),
    [manifests]
  );
  const manifestMap = useMemo(() => {
    const m = new Map<string, ConnectorManifestItem>();
    for (const item of manifests) m.set(item.id, item);
    return m;
  }, [manifests]);

  const selectedManifest = activeManifests.find(
    (m) => m.id === selectedManifestId
  );

  useEffect(() => {
    if (!loading && wizardOpen && wizardStep > 1 && !selectedManifest) {
      setWizardStep(1);
      setSelectedManifestId("");
    }
  }, [loading, wizardOpen, wizardStep, selectedManifest]);

  function openFreshWizard() {
    resetWizard();
    setWizardOpen(true);
    setWizardStep(1);
    setTimeout(() => {
      wizardContainerRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    }, 50);
  }

  const filteredConnections = useMemo(() => {
    return connections.filter((c) => {
      const st = friendlyStatus(c);
      if (statusFilter && st.key !== statusFilter) return false;
      if (searchQuery.trim()) {
        const q = searchQuery.trim().toLowerCase();
        const man = manifestMap.get(c.connector_manifest_id);
        const pTitle = man ? providerMeta(man).title : "";
        if (!`${c.name} ${pTitle} ${c.base_url}`.toLowerCase().includes(q)) {
          return false;
        }
      }
      return true;
    });
  }, [connections, manifestMap, searchQuery, statusFilter]);

  function resetWizard() {
    setWizardOpen(false);
    setWizardStep(1);
    setSelectedManifestId("");
    setConnName("");
    setConnBaseUrl("http://test-provider:8100");
    setConnAuthMethod("api_key");
    setHealthCheckMethod("GET");
    setHealthCheckPath("");
    setOdooDatabase("");
    setApiKeyInput("");
    setApiSecretInput("");
    setUsernameInput("");
    setBearerInput("");
    setBasicUser("");
    setBasicPass("");
    setClientId("");
    setClientSecret("");
    setTokenUrl("");
    setCreatedConnId(null);
    setConfigSaved(false);
    setCredsSaved(false);
    setHealthResult(null);
    setDiscoveredCaps([]);
    setSelectedResources([]);
    setSyncDirection("read_only");
    setConfirmWriteAck(false);
    setActivatedDef(null);
    setError(null);
  }

  function selectProvider(m: ConnectorManifestItem) {
    const meta = providerMeta(m);
    setSelectedManifestId(m.id);
    setConnBaseUrl(meta.defaultUrl);
    setConnAuthMethod(
      m.auth_methods.includes(meta.defaultAuth)
        ? meta.defaultAuth
        : m.auth_methods[0] || "api_key"
    );
    setError(null);
    setWizardStep(2);
  }

  async function selectAdapterCard(adapter: ProviderAdapterItem) {
    setError(null);
    const existingActive = activeManifests.find(
      (m) => m.connector_key === adapter.adapter_key
    );
    if (existingActive) {
      selectProvider(existingActive);
      return;
    }
    setSelectingAdapterKey(adapter.adapter_key);
    try {
      const created = await apiRequest<ConnectorManifestItem>(
        "/api/v1/connectors",
        {
          method: "POST",
          body: buildManifestFromAdapter(adapter),
        }
      );
      setManifests((prev) => [created, ...prev]);
      selectProvider(created);
    } catch (err) {
      setError(friendlyVerifyError(err));
    } finally {
      setSelectingAdapterKey(null);
    }
  }

  function getConnNameError(force = showStep2Errors): string | null {
    const v = connName.trim();
    if (!v) return force ? "Connection name is required." : null;
    if (v.length < 2) return "Connection name must be at least 2 characters.";
    return null;
  }

  function getConnBaseUrlError(force = showStep2Errors): string | null {
    const v = connBaseUrl.trim();
    if (!v) return force ? "Instance / API URL is required." : null;
    if (!isValidHttpUrl(v)) {
      return "Enter a valid URL starting with https:// (or http:// for Local Test Provider).";
    }
    if (!selectedManifest?.is_test_provider && !v.toLowerCase().startsWith("https://")) {
      return "External integrations require a secure https:// URL.";
    }
    if (isPlaceholderUrl(v)) {
      return "Replace this placeholder domain with your real system's URL.";
    }
    return null;
  }

  function getHealthCheckPathError(): string | null {
    const v = healthCheckPath.trim();
    if (selectedManifest?.connector_key === "generic-rest" && v && !v.startsWith("/")) {
      return "Health check path must start with '/' (for example /posts/1).";
    }
    return null;
  }

  function getOdooDbError(force = showStep2Errors): string | null {
    if (selectedManifest?.connector_key === "odoo-ims" && !odooDatabase.trim()) {
      return force ? "Odoo database name is required." : null;
    }
    return null;
  }

  function getBearerError(force = showStep2Errors): string | null {
    if (connAuthMethod === "bearer_token" && !credsSaved && !bearerInput.trim()) {
      return force ? "Access token is required." : null;
    }
    return null;
  }

  function getApiKeyError(force = showStep2Errors): string | null {
    if (connAuthMethod === "api_key" && !credsSaved && !apiKeyInput.trim()) {
      return force ? "API key is required." : null;
    }
    return null;
  }

  function getBasicUserError(force = showStep2Errors): string | null {
    if (connAuthMethod === "basic" && !basicUser.trim()) {
      return force ? "Username is required." : null;
    }
    return null;
  }

  function getBasicPassError(force = showStep2Errors): string | null {
    if (connAuthMethod === "basic" && !credsSaved && !basicPass.trim()) {
      return force ? "Password is required." : null;
    }
    return null;
  }

  function getClientIdError(force = showStep2Errors): string | null {
    if (connAuthMethod === "oauth2_client_credentials" && !clientId.trim()) {
      return force ? "Client ID is required." : null;
    }
    return null;
  }

  function getClientSecretError(force = showStep2Errors): string | null {
    if (connAuthMethod === "oauth2_client_credentials" && !credsSaved && !clientSecret.trim()) {
      return force ? "Client Secret is required." : null;
    }
    return null;
  }

  function getTokenUrlError(force = showStep2Errors): string | null {
    if (connAuthMethod !== "oauth2_client_credentials") return null;
    const v = tokenUrl.trim();
    if (!v) return force ? "Token URL is required." : null;
    if (!isValidHttpUrl(v)) return "Enter a valid http:// or https:// Token URL.";
    if (isPlaceholderUrl(v)) return "Replace this placeholder domain with your real Token URL.";
    return null;
  }

  function isStep2Valid(): boolean {
    if (getConnNameError(true)) return false;
    if (getConnBaseUrlError(true)) return false;
    if (getHealthCheckPathError()) return false;
    if (getOdooDbError(true)) return false;
    if (connAuthMethod === "none" || connAuthMethod === "oauth2_auth_code_pkce") return true;
    if (getApiKeyError(true)) return false;
    if (getBearerError(true)) return false;
    if (getBasicUserError(true) || getBasicPassError(true)) return false;
    if (getClientIdError(true) || getClientSecretError(true) || getTokenUrlError(true)) return false;
    return true;
  }

  async function runVerifyStep() {
    if (!selectedManifest) return;
    if (!isStep2Valid()) {
      setShowStep2Errors(true);
      setError("Please fix the highlighted fields before continuing.");
      return;
    }
    setError(null);
    setConfigCheckError(null);
    setCredsCheckError(null);
    setVerifying(true);
    setHealthResult(null);

    let targetId = createdConnId;
    if (!targetId) {
      setVerifyPhase("Saving connection configuration...");
      try {
        const extraConfig: Record<string, unknown> = {};
        if (selectedManifest.connector_key === "odoo-ims") {
          extraConfig.database = odooDatabase.trim();
          extraConfig.hosting_type = odooHostingType;
        }
        if (selectedManifest.connector_key === "generic-rest") {
          extraConfig.health_check_method = healthCheckMethod;
          if (healthCheckPath.trim()) {
            extraConfig.health_check_path = healthCheckPath.trim();
          }
        }
        const created = await apiRequest<ConnectionItem>("/api/v1/connections", {
          method: "POST",
          body: {
            connector_manifest_id: selectedManifest.id,
            name: connName.trim(),
            auth_method: connAuthMethod,
            base_url: connBaseUrl.trim(),
            extra_config: extraConfig,
          },
        });
        targetId = created.id;
        setCreatedConnId(created.id);
        setConfigSaved(true);
      } catch (err) {
        const msg = friendlyVerifyError(err);
        setConfigSaved(false);
        setConfigCheckError(msg);
        setVerifyPhase(null);
        setError(msg);
        setVerifying(false);
        return;
      }
    }

    if (
      connAuthMethod !== "oauth2_auth_code_pkce" &&
      connAuthMethod !== "none" &&
      (!credsSaved ||
        apiKeyInput.trim() ||
        bearerInput.trim() ||
        basicPass.trim() ||
        clientSecret.trim())
    ) {
      setVerifyPhase("Encrypting and storing credentials...");
      try {
        const credBody: Record<string, unknown> = {
          scopes: scopesInput
            .split(",")
            .map((s) => s.trim())
            .filter(Boolean),
        };
        if (connAuthMethod === "api_key") {
          credBody.api_key = apiKeyInput;
          credBody.api_key_header = apiKeyHeader;
          if (usernameInput.trim()) credBody.username = usernameInput.trim();
          if (apiSecretInput.trim()) credBody.api_secret = apiSecretInput.trim();
        } else if (connAuthMethod === "bearer_token") {
          credBody.bearer_token = bearerInput;
        } else if (connAuthMethod === "basic") {
          credBody.username = basicUser;
          credBody.password = basicPass;
        } else if (connAuthMethod === "oauth2_client_credentials") {
          credBody.client_id = clientId;
          credBody.client_secret = clientSecret;
          credBody.token_url = tokenUrl;
        }
        await apiRequest(`/api/v1/connections/${targetId}/credentials`, {
          method: "POST",
          body: credBody,
        });
        setCredsSaved(true);
        setApiKeyInput("");
        setApiSecretInput("");
        setBearerInput("");
        setBasicPass("");
        setClientSecret("");
      } catch (err) {
        const msg = friendlyVerifyError(err);
        setCredsSaved(false);
        setCredsCheckError(msg);
        setVerifyPhase(null);
        setError(msg);
        setVerifying(false);
        return;
      }
    }

    try {
      setVerifyPhase("Running DNS, network, TLS, and authentication checks...");
      const hc = await apiRequest<HealthCheckResult>(
        `/api/v1/connections/${targetId}/health-check`,
        {
          method: "POST",
          body: {
            probe_method: selectedManifest.connector_key === "generic-rest" ? healthCheckMethod : undefined,
            probe_path:
              selectedManifest.connector_key === "generic-rest" && healthCheckPath.trim()
                ? healthCheckPath.trim()
                : undefined,
          },
        }
      );
      setHealthResult(hc);
      setVerifyPhase(null);
      await loadAll();
    } catch (err) {
      setVerifyPhase(null);
      setError(friendlyVerifyError(err));
    } finally {
      setVerifying(false);
    }
  }

  async function runDiscoveryForStep4() {
    if (!createdConnId) return;
    setError(null);
    setDiscovering(true);
    try {
      const discRes = await apiRequest<{
        metadata_supported: boolean;
        discovery_source: string;
        message: string;
        capabilities: DiscoveredCapabilityItem[];
      }>(`/api/v1/connections/${createdConnId}/discover`, {
        method: "POST",
        body: { metadata_path: "/meta/schema" },
      });
      setDiscoveredCaps(discRes.capabilities);
      if (selectedResources.length === 0) {
        setSelectedResources(
          discRes.capabilities.map((c) => c.resource_name)
        );
      }
      await loadAll();
    } catch (err) {
      setError(friendlyVerifyError(err));
    } finally {
      setDiscovering(false);
    }
  }

  async function handleActivateConnection() {
    if (!createdConnId) return;
    setError(null);
    setActivating(true);
    try {
      const def = await apiRequest<IntegrationDefinitionItem>(
        `/api/v1/connections/${createdConnId}/definitions/from-adapter`,
        { method: "POST" }
      );
      const verifiedConn = await apiRequest<ConnectionItem>(
        `/api/v1/connections/${createdConnId}`
      );
      setActivatedDef(def);
      await loadAll();
      setNotice(
        `${verifiedConn.name} is now ${verifiedConn.status} (definition v${def.version} activated).`
      );
      resetWizard();
    } catch (err) {
      setError(friendlyVerifyError(err));
    } finally {
      setActivating(false);
    }
  }

  async function handleQuickTest(conn: ConnectionItem) {
    setError(null);
    setNotice(null);
    setTestingConnId(conn.id);
    try {
      const res = await apiRequest<HealthCheckResult>(
        `/api/v1/connections/${conn.id}/health-check`,
        { method: "POST", body: {} }
      );
      if (res.healthy) {
        setNotice(`${conn.name}: Connection verified.`);
      } else {
        setError(`${conn.name}: ${res.message}`);
      }
      await loadAll();
    } catch (err) {
      setError(friendlyVerifyError(err));
    } finally {
      setTestingConnId(null);
    }
  }

  async function handleConfirmDisconnect() {
    if (!disconnectTarget) return;
    setDisconnecting(true);
    setError(null);
    setNotice(null);
    try {
      await apiRequest(
        `/api/v1/connections/${disconnectTarget.id}/credentials/revoke`,
        { method: "POST" }
      );
      setNotice(
        `Disconnected ${disconnectTarget.name}. Active credentials were revoked; existing business records and audit history remain intact.`
      );
      setDisconnectTarget(null);
      await loadAll();
    } catch (err) {
      setError(friendlyVerifyError(err));
    } finally {
      setDisconnecting(false);
    }
  }

  async function handleRegisterManifest(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    let parsed: unknown;
    try {
      parsed = JSON.parse(manifestJson);
    } catch {
      setError("Manifest JSON is invalid.");
      return;
    }
    setRegisteringManifest(true);
    try {
      const created = await apiRequest<ConnectorManifestItem>(
        "/api/v1/connectors",
        { method: "POST", body: parsed }
      );
      setNotice(
        `Registered ${created.connector_key}@${created.connector_version}.`
      );
      await loadAll();
    } catch (err) {
      setError(friendlyVerifyError(err));
    } finally {
      setRegisteringManifest(false);
    }
  }

  async function handleQuickRegister(
    template: Record<string, unknown> | null,
    setter: (v: boolean) => void
  ) {
    if (!template) return;
    setError(null);
    setNotice(null);
    setter(true);
    try {
      const created = await apiRequest<ConnectorManifestItem>(
        "/api/v1/connectors",
        { method: "POST", body: template }
      );
      setNotice(
        `Enabled ${created.connector_key}@${created.connector_version}.`
      );
      await loadAll();
    } catch (err) {
      setError(friendlyVerifyError(err));
    } finally {
      setter(false);
    }
  }

  async function handleStatusChange(
    manifestId: string,
    status: "active" | "deprecated"
  ) {
    setError(null);
    setNotice(null);
    setUpdatingManifestId(manifestId);
    try {
      const updated = await apiRequest<ConnectorManifestItem>(
        `/api/v1/connectors/${manifestId}/status`,
        { method: "PATCH", body: { status } }
      );
      setNotice(
        `Updated ${updated.connector_key}@${updated.connector_version} to ${updated.status}.`
      );
      setConfirmDeprecate(null);
      await loadAll();
    } catch (err) {
      setError(friendlyVerifyError(err));
    } finally {
      setUpdatingManifestId(null);
    }
  }

  const providerSupportsWrite = discoveredCaps.some((c) => c.supports_write);
  const providerSupportsWebhooks = Boolean(
    (selectedManifest?.webhook_capabilities as { supported?: boolean } | undefined)
      ?.supported
  );

  return (
    <div>
      <PageHeader
        eyebrow="Integrations"
        title="Connected Systems"
        subtitle="Connect your CRM, inventory, or vendor systems and monitor their health."
        actions={
          <>
            {canAdmin && !wizardOpen && (
              <Button
                onClick={() => {
                  setError(null);
                  setNotice(null);
                  setWizardOpen(true);
                  setWizardStep(1);
                }}
              >
                Connect a system
              </Button>
            )}
            <Button variant="secondary" loading={loading} onClick={loadAll}>
              Refresh
            </Button>
          </>
        }
      />

      {error && (
        <AlertBanner
          tone="error"
          title="Action needed"
          message={error}
          onDismiss={() => setError(null)}
        />
      )}
      {notice && (
        <AlertBanner
          tone="success"
          message={notice}
          onDismiss={() => setNotice(null)}
        />
      )}

      {/* 5-STEP GUIDED WIZARD */}
      <AnimatePresence>
        {wizardOpen && canAdmin && (
          <motion.div
            ref={wizardContainerRef}
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -4 }}
            transition={{ duration: 0.22, ease: "easeOut" }}
            style={{ marginBottom: 24 }}
          >
            <SectionCard
              title="Connect a system"
              subtitle="Complete each step to securely link and verify your business application."
              actions={
                <Button variant="ghost" size="sm" onClick={resetWizard}>
                  Cancel
                </Button>
              }
            >
              <StepProgress
                steps={[
                  {
                    label: "Choose system",
                    state:
                      wizardStep === 1
                        ? "active"
                        : wizardStep > 1
                          ? "done"
                          : "pending",
                  },
                  {
                    label: "Connect securely",
                    state:
                      wizardStep === 2
                        ? "active"
                        : wizardStep > 2
                          ? "done"
                          : "pending",
                  },
                  {
                    label: "Verify",
                    state:
                      wizardStep === 3
                        ? healthResult && !healthResult.healthy
                          ? "failed"
                          : "active"
                        : wizardStep > 3
                          ? "done"
                          : "pending",
                  },
                  {
                    label: "Sync preferences",
                    state:
                      wizardStep === 4
                        ? "active"
                        : wizardStep > 4
                          ? "done"
                          : "pending",
                  },
                  {
                    label: "Review & activate",
                    state: wizardStep === 5 ? "active" : "pending",
                  },
                ]}
              />

              <div className="wizard-step-body">
                {/* STEP 1: CHOOSE YOUR SYSTEM */}
                {wizardStep === 1 && (
                  <div className="stack">
                    {adaptersError && (
                      <AlertBanner
                        tone="error"
                        title="Could not load connector providers"
                        message={adaptersError}
                      />
                    )}
                    {adapters.length === 0 && activeManifests.length === 0 && !adaptersError ? (
                      <EmptyState
                        title="No connector providers available"
                        description="Check backend adapter registration or open Advanced settings below."
                      />
                    ) : (
                      (() => {
                        const catalogCards: Array<{
                          key: string;
                          adapter?: ProviderAdapterItem;
                          manifest?: ConnectorManifestItem;
                          meta: ReturnType<typeof providerMetaByKey>;
                          authMethods: string[];
                          webhooksSupported: boolean;
                          isTest: boolean;
                        }> =
                          adapters.length > 0
                            ? adapters.map((adapter) => {
                                const matchingManifest = activeManifests.find(
                                  (m) => m.connector_key === adapter.adapter_key
                                );
                                return {
                                  key: adapter.adapter_key,
                                  adapter,
                                  manifest: matchingManifest,
                                  meta: providerMetaByKey(adapter.adapter_key, {
                                    isTest: adapter.is_test_provider,
                                    productName: adapter.product_name,
                                    description: adapter.description,
                                    authMethods: adapter.supported_auth_methods,
                                  }),
                                  authMethods: adapter.supported_auth_methods,
                                  webhooksSupported: adapter.supports_webhooks,
                                  isTest: adapter.is_test_provider,
                                };
                              })
                            : activeManifests.map((m) => ({
                                key: m.id,
                                manifest: m,
                                meta: providerMeta(m),
                                authMethods: m.auth_methods,
                                webhooksSupported: Boolean(
                                  (
                                    m.webhook_capabilities as
                                      | { supported?: boolean }
                                      | undefined
                                  )?.supported
                                ),
                                isTest: m.is_test_provider,
                              }));

                        const groups: Array<{
                          id: "native" | "generic" | "demo";
                          heading: string;
                        }> = [
                          { id: "native", heading: "Native Integrations" },
                          { id: "generic", heading: "Generic Protocol Adapters" },
                          { id: "demo", heading: "Development & Demo" },
                        ];

                        return (
                          <div className="stack" style={{ gap: 18 }}>
                            {groups.map((grp) => {
                              const items = catalogCards.filter(
                                (c) => c.meta.group === grp.id
                              );
                              if (items.length === 0) return null;
                              return (
                                <div key={grp.id} className="stack" style={{ gap: 10 }}>
                                  <div
                                    style={{
                                      fontSize: 12,
                                      fontWeight: 600,
                                      textTransform: "uppercase",
                                      letterSpacing: "0.06em",
                                      color: "var(--text-muted)",
                                    }}
                                  >
                                    {grp.heading}
                                  </div>
                                  <div className="wizard-choice-grid">
                                    {items.map((item) => {
                                      const isSelected = Boolean(
                                        item.manifest &&
                                          selectedManifestId === item.manifest.id
                                      );
                                      const isBusy =
                                        selectingAdapterKey === item.key;
                                      return (
                                        <motion.button
                                          key={item.key}
                                          type="button"
                                          disabled={Boolean(selectingAdapterKey)}
                                          whileHover={{ y: -2 }}
                                          whileTap={{ scale: 0.99 }}
                                          transition={{ duration: 0.14 }}
                                          className={`wizard-choice ${isSelected ? "selected" : ""}`}
                                          onClick={() => {
                                            if (item.adapter) {
                                              selectAdapterCard(item.adapter);
                                            } else if (item.manifest) {
                                              selectProvider(item.manifest);
                                            }
                                          }}
                                        >
                                          <div
                                            className="row"
                                            style={{
                                              justifyContent: "space-between",
                                              width: "100%",
                                            }}
                                          >
                                            <div className="row" style={{ gap: 10 }}>
                                              <span
                                                className="brand-mark"
                                                style={{
                                                  width: 28,
                                                  height: 28,
                                                  fontSize: 11,
                                                }}
                                              >
                                                {item.meta.badge}
                                              </span>
                                              <span
                                                style={{
                                                  fontSize: 15,
                                                  fontWeight: 600,
                                                  color: "var(--text-primary)",
                                                }}
                                              >
                                                {item.meta.title}
                                              </span>
                                            </div>
                                            <StatusBadge
                                              tone={item.isTest ? "warn" : "info"}
                                            >
                                              {item.meta.category}
                                            </StatusBadge>
                                          </div>
                                          <span className="section-subtitle">
                                            {item.meta.summary}
                                          </span>
                                          <div
                                            className="row"
                                            style={{
                                              flexWrap: "wrap",
                                              gap: 6,
                                              marginTop: 4,
                                            }}
                                          >
                                            <StatusBadge tone="neutral">
                                              Auth:{" "}
                                              {item.authMethods[0] || "api_key"}
                                            </StatusBadge>
                                            {item.webhooksSupported && (
                                              <StatusBadge tone="neutral">
                                                Webhooks
                                              </StatusBadge>
                                            )}
                                            <StatusBadge
                                              tone={
                                                item.manifest ? "ok" : "neutral"
                                              }
                                            >
                                              {isBusy
                                                ? "Enabling..."
                                                : item.manifest
                                                  ? "Ready"
                                                  : "Available"}
                                            </StatusBadge>
                                          </div>
                                        </motion.button>
                                      );
                                    })}
                                  </div>
                                </div>
                              );
                            })}
                          </div>
                        );
                      })()
                    )}
                  </div>
                )}

                {/* FALLBACK IF NO MANIFEST SELECTED */}
                {wizardStep > 1 && !selectedManifest && (
                  <EmptyState
                    title="No provider selected"
                    description="Choose a business system in Step 1 to configure your connection."
                    action={
                      <Button type="button" onClick={() => setWizardStep(1)}>
                        Choose a system
                      </Button>
                    }
                  />
                )}

                {/* STEP 2: CONNECT SECURELY */}
                {wizardStep === 2 && selectedManifest && (
                  <div className="stack">
                    <div className="row" style={{ gap: 8 }}>
                      <StatusBadge tone="info">
                        {providerMeta(selectedManifest).title} —{" "}
                        {providerMeta(selectedManifest).category}
                      </StatusBadge>
                      {selectedManifest.is_test_provider && (
                        <StatusBadge tone="warn">NON-PRODUCTION</StatusBadge>
                      )}
                    </div>

                    <div className="grid grid-2">
                      <FormField
                        id="wiz-name"
                        label="Connection Name"
                        required
                        error={getConnNameError()}
                        hint="A recognizable name for your team."
                      >
                        <input
                          id="wiz-name"
                          className="input"
                          required
                          disabled={configSaved}
                          placeholder={`e.g. ${providerMeta(selectedManifest).title} Production`}
                          value={connName}
                          onBlur={() => setShowStep2Errors(true)}
                          onChange={(e) => setConnName(e.target.value)}
                        />
                      </FormField>

                      <FormField
                        id="wiz-url"
                        label="Instance / API URL"
                        required
                        error={getConnBaseUrlError()}
                        hint={
                          selectedManifest.is_test_provider
                            ? "Docker Compose URL: http://test-provider:8100"
                            : "Enter your real system's HTTPS API endpoint."
                        }
                      >
                        <input
                          id="wiz-url"
                          className="input mono"
                          required
                          disabled={configSaved}
                          placeholder={providerMeta(selectedManifest).placeholderUrl}
                          value={connBaseUrl}
                          onBlur={() => setShowStep2Errors(true)}
                          onChange={(e) => setConnBaseUrl(e.target.value)}
                        />
                      </FormField>

                      {(selectedManifest.auth_methods.length > 1 ||
                        selectedManifest.connector_key === "generic-rest") && (
                        <FormField
                          id="wiz-auth"
                          label="Authentication Method"
                          required
                          hint={providerMeta(selectedManifest).credHint}
                        >
                          <select
                            id="wiz-auth"
                            className="select"
                            disabled={configSaved}
                            value={connAuthMethod}
                            onChange={(e) => setConnAuthMethod(e.target.value)}
                          >
                            {Array.from(
                              new Set(
                                selectedManifest.connector_key === "generic-rest"
                                  ? ["none", ...selectedManifest.auth_methods]
                                  : selectedManifest.auth_methods
                              )
                            ).map((method) => (
                              <option key={method} value={method}>
                                {method === "none" ? "No Authentication (Public API)" : method}
                              </option>
                            ))}
                          </select>
                        </FormField>
                      )}

                      {selectedManifest.connector_key === "generic-rest" && (
                        <>
                          <FormField
                            id="wiz-hc-method"
                            label="Health Check Method"
                            hint="HTTP method used to verify this REST API."
                          >
                            <select
                              id="wiz-hc-method"
                              className="select"
                              disabled={configSaved}
                              value={healthCheckMethod}
                              onChange={(e) =>
                                setHealthCheckMethod(e.target.value as "GET" | "HEAD" | "POST")
                              }
                            >
                              <option value="GET">GET</option>
                              <option value="HEAD">HEAD</option>
                              <option value="POST">POST</option>
                            </select>
                          </FormField>
                          <FormField
                            id="wiz-hc-path"
                            label="Health Check Path"
                            error={
                              healthCheckPath.trim() && !healthCheckPath.trim().startsWith("/")
                                ? "Path must start with '/' (e.g. /posts/1)."
                                : null
                            }
                            hint="Relative endpoint path to probe (e.g. /posts/1 or /health)."
                          >
                            <input
                              id="wiz-hc-path"
                              className="input mono"
                              disabled={configSaved}
                              placeholder="/posts/1"
                              value={healthCheckPath}
                              onChange={(e) => setHealthCheckPath(e.target.value)}
                            />
                          </FormField>
                        </>
                      )}

                      {selectedManifest.connector_key === "odoo-ims" && (
                        <FormField
                          id="wiz-odoo-db"
                          label="Odoo Database Name"
                          required
                          error={getOdooDbError()}
                          hint="Exact database name from your Odoo instance."
                        >
                          <input
                            id="wiz-odoo-db"
                            className="input mono"
                            required
                            disabled={configSaved}
                            placeholder="e.g. company_prod"
                            value={odooDatabase}
                            onBlur={() => setShowStep2Errors(true)}
                            onChange={(e) => setOdooDatabase(e.target.value)}
                          />
                        </FormField>
                      )}
                    </div>

                    {connAuthMethod === "bearer_token" && (
                      <FormField
                        id="wiz-bearer"
                        label="Private App / Access Token"
                        required={!credsSaved}
                        error={getBearerError()}
                        hint={
                          credsSaved
                            ? "Encrypted token already stored. Enter a new token only to replace."
                            : providerMeta(selectedManifest).credHint
                        }
                      >
                        <input
                          id="wiz-bearer"
                          type="password"
                          autoComplete="new-password"
                          className="input mono"
                          placeholder="Paste access token"
                          value={bearerInput}
                          onBlur={() => setShowStep2Errors(true)}
                          onChange={(e) => setBearerInput(e.target.value)}
                        />
                      </FormField>
                    )}

                    {connAuthMethod === "none" && (
                      <AlertBanner
                        tone="info"
                        title="No Authentication"
                        message="No API key or token is required for this public REST API."
                      />
                    )}

                    {connAuthMethod === "api_key" && (
                      <div className="grid grid-2">
                        <FormField
                          id="wiz-apikey"
                          label="API Key"
                          required={!credsSaved}
                          error={getApiKeyError()}
                          hint={
                            credsSaved
                              ? "Encrypted key stored. Enter a new key only to replace."
                              : providerMeta(selectedManifest).credHint
                          }
                        >
                          <input
                            id="wiz-apikey"
                            type="password"
                            autoComplete="new-password"
                            className="input mono"
                            placeholder="Enter API key"
                            value={apiKeyInput}
                            onBlur={() => setShowStep2Errors(true)}
                            onChange={(e) => setApiKeyInput(e.target.value)}
                          />
                        </FormField>
                        {selectedManifest.connector_key === "erpnext-vms" && (
                          <FormField
                            id="wiz-apisecret"
                            label="API Secret"
                            hint="Generated alongside your ERPNext API Key."
                          >
                            <input
                              id="wiz-apisecret"
                              type="password"
                              autoComplete="new-password"
                              className="input mono"
                              placeholder="Enter API secret"
                              value={apiSecretInput}
                              onChange={(e) =>
                                setApiSecretInput(e.target.value)
                              }
                            />
                          </FormField>
                        )}
                        {selectedManifest.connector_key === "odoo-ims" && (
                          <FormField
                            id="wiz-odoo-user"
                            label="Odoo Username / Email"
                            hint="Account tied to your Odoo API key."
                          >
                            <input
                              id="wiz-odoo-user"
                              className="input"
                              placeholder="admin@company.com"
                              value={usernameInput}
                              onChange={(e) => setUsernameInput(e.target.value)}
                            />
                          </FormField>
                        )}
                      </div>
                    )}

                    {connAuthMethod === "basic" && (
                      <div className="grid grid-2">
                        <FormField id="wiz-basic-user" label="Username" required error={getBasicUserError()}>
                          <input
                            id="wiz-basic-user"
                            className="input"
                            value={basicUser}
                            onBlur={() => setShowStep2Errors(true)}
                            onChange={(e) => setBasicUser(e.target.value)}
                          />
                        </FormField>
                        <FormField
                          id="wiz-basic-pass"
                          label="Password"
                          required={!credsSaved}
                          error={getBasicPassError()}
                        >
                          <input
                            id="wiz-basic-pass"
                            type="password"
                            autoComplete="new-password"
                            className="input"
                            value={basicPass}
                            onBlur={() => setShowStep2Errors(true)}
                            onChange={(e) => setBasicPass(e.target.value)}
                          />
                        </FormField>
                      </div>
                    )}

                    {connAuthMethod === "oauth2_client_credentials" && (
                      <div className="grid grid-3">
                        <FormField id="wiz-cid" label="Client ID" required error={getClientIdError()}>
                          <input
                            id="wiz-cid"
                            className="input mono"
                            value={clientId}
                            onBlur={() => setShowStep2Errors(true)}
                            onChange={(e) => setClientId(e.target.value)}
                          />
                        </FormField>
                        <FormField
                          id="wiz-csec"
                          label="Client Secret"
                          required={!credsSaved}
                          error={getClientSecretError()}
                        >
                          <input
                            id="wiz-csec"
                            type="password"
                            autoComplete="new-password"
                            className="input mono"
                            value={clientSecret}
                            onBlur={() => setShowStep2Errors(true)}
                            onChange={(e) => setClientSecret(e.target.value)}
                          />
                        </FormField>
                        <FormField
                          id="wiz-turl"
                          label="Token URL"
                          required
                          error={getTokenUrlError()}
                        >
                          <input
                            id="wiz-turl"
                            className="input mono"
                            placeholder="https://..."
                            value={tokenUrl}
                            onBlur={() => setShowStep2Errors(true)}
                            onChange={(e) => setTokenUrl(e.target.value)}
                          />
                        </FormField>
                      </div>
                    )}

                    <CollapsiblePanel
                      title="Advanced configuration"
                      subtitle="Optional custom header, hosting type, and permission scopes."
                      defaultOpen={false}
                    >
                      <div className="grid grid-2">
                        {connAuthMethod === "none" && (
                      <AlertBanner
                        tone="info"
                        title="No Authentication"
                        message="No API key or token is required for this public REST API."
                      />
                    )}

                    {connAuthMethod === "api_key" && (
                          <FormField id="wiz-header" label="API Key Header">
                            <input
                              id="wiz-header"
                              className="input mono"
                              value={apiKeyHeader}
                              onChange={(e) => setApiKeyHeader(e.target.value)}
                            />
                          </FormField>
                        )}
                        {selectedManifest.connector_key === "odoo-ims" && (
                          <FormField
                            id="wiz-odoo-host"
                            label="Odoo Hosting Type"
                          >
                            <select
                              id="wiz-odoo-host"
                              className="select"
                              disabled={configSaved}
                              value={odooHostingType}
                              onChange={(e) =>
                                setOdooHostingType(e.target.value)
                              }
                            >
                              <option value="self_hosted_community">
                                Self-hosted Community
                              </option>
                              <option value="self_hosted_enterprise">
                                Self-hosted Enterprise
                              </option>
                              <option value="odoo_sh">Odoo.sh</option>
                              <option value="odoo_online_custom">
                                Odoo Online Custom
                              </option>
                            </select>
                          </FormField>
                        )}
                        <FormField
                          id="wiz-scopes"
                          label="Scopes (comma-separated)"
                        >
                          <input
                            id="wiz-scopes"
                            className="input mono"
                            value={scopesInput}
                            onChange={(e) => setScopesInput(e.target.value)}
                          />
                        </FormField>
                      </div>
                    </CollapsiblePanel>

                    <div
                      className="form-footer"
                      style={{ justifyContent: "space-between" }}
                    >
                      <Button
                        type="button"
                        variant="secondary"
                        disabled={configSaved}
                        onClick={() => setWizardStep(1)}
                      >
                        &larr; Back
                      </Button>
                      <Button
                        type="button"
                        disabled={!isStep2Valid()}
                        onClick={() => {
                          setWizardStep(3);
                          runVerifyStep();
                        }}
                      >
                        Save &amp; Test Connection &rarr;
                      </Button>
                    </div>
                  </div>
                )}

                {/* STEP 3: VERIFY CONNECTION */}
                {wizardStep === 3 && (
                  <div className="stack">
                    <div className="stack-sm">
                      <div className="infra-item">
                        <div>
                          <span className="infra-name">1. Configuration saved</span>
                          {configCheckError && (
                            <div className="section-subtitle" style={{ color: "var(--danger)" }}>
                              {configCheckError}
                            </div>
                          )}
                        </div>
                        <StatusBadge
                          tone={
                            configCheckError
                              ? "danger"
                              : configSaved
                                ? "ok"
                                : verifying
                                  ? "info"
                                  : "neutral"
                          }
                          dot
                        >
                          {configCheckError
                            ? "Failed"
                            : configSaved
                              ? "Passed"
                              : verifying
                                ? "Testing..."
                                : "Pending"}
                        </StatusBadge>
                      </div>
                      <div className="infra-item">
                        <div>
                          <span className="infra-name">
                            2. Credentials securely stored
                          </span>
                          {credsCheckError && (
                            <div className="section-subtitle" style={{ color: "var(--danger)" }}>
                              {credsCheckError}
                            </div>
                          )}
                        </div>
                        <StatusBadge
                          tone={
                            credsCheckError
                              ? "danger"
                              : credsSaved
                                ? "ok"
                                : configCheckError
                                  ? "neutral"
                                  : connAuthMethod === "oauth2_auth_code_pkce" ||
                                      connAuthMethod === "none"
                                    ? "neutral"
                                    : verifying
                                      ? "info"
                                      : "neutral"
                          }
                          dot
                        >
                          {credsCheckError
                            ? "Failed"
                            : credsSaved
                              ? "Passed"
                              : connAuthMethod === "oauth2_auth_code_pkce" ||
                                  connAuthMethod === "none"
                                ? "Not applicable"
                                : configCheckError
                                  ? "Not tested"
                                  : verifying
                                    ? "Testing..."
                                    : "Pending"}
                        </StatusBadge>
                      </div>
                      {(
                        [
                          ["dns_resolution", "3. DNS resolution"],
                          ["network_connection", "4. Network connection"],
                          ["tls_verification", "5. TLS verification"],
                          ["authentication", "6. Authentication"],
                          ["capabilities", "7. Required API capabilities"],
                        ] as const
                      ).map(([checkKey, label]) => {
                        const stepState = healthResult?.checks?.[checkKey];
                        const status = stepState?.status
                          ? stepState.status
                          : verifying
                            ? "pending"
                            : configCheckError || credsCheckError
                              ? "not_tested"
                              : "pending";
                        const tone =
                          status === "passed"
                            ? "ok"
                            : status === "failed"
                              ? "danger"
                              : status === "pending" && verifying
                                ? "info"
                                : "neutral";
                        const text =
                          status === "passed"
                            ? "Passed"
                            : status === "failed"
                              ? "Failed"
                              : status === "not_applicable"
                                ? "Not applicable"
                                : status === "not_tested"
                                  ? "Not tested"
                                  : verifying
                                    ? "Testing..."
                                    : "Pending";
                        return (
                          <div key={checkKey} className="infra-item">
                            <div>
                              <span className="infra-name">{label}</span>
                              {stepState?.detail && (
                                <div
                                  className="section-subtitle"
                                  style={
                                    status === "failed"
                                      ? { color: "var(--danger)" }
                                      : undefined
                                  }
                                >
                                  {stepState.detail}
                                </div>
                              )}
                            </div>
                            <StatusBadge tone={tone} dot>
                              {text}
                            </StatusBadge>
                          </div>
                        );
                      })}
                    </div>

                    {verifying && (
                      <LoadingState
                        label={verifyPhase || "Running health check..."}
                      />
                    )}

                    {!verifying && healthResult && (
                      <AlertBanner
                        tone={healthResult.healthy ? "success" : "error"}
                        title={
                          healthResult.healthy
                            ? "Connection verified"
                            : "Health check failed"
                        }
                        message={
                          healthResult.healthy
                            ? `${connName} authenticated and responded normally (${new Date(healthResult.checked_at).toLocaleTimeString()}).`
                            : `${healthResult.message}${healthResult.http_status ? ` (HTTP ${healthResult.http_status})` : ""}. Update your credentials or retry.`
                        }
                      />
                    )}

                    <div
                      className="form-footer"
                      style={{ justifyContent: "space-between" }}
                    >
                      <Button
                        type="button"
                        variant="secondary"
                        disabled={verifying}
                        onClick={() => setWizardStep(2)}
                      >
                        &larr; Back to credentials
                      </Button>
                      <div className="row">
                        <Button
                          type="button"
                          disabled={
                            !configSaved ||
                            (!credsSaved &&
                              connAuthMethod !== "oauth2_auth_code_pkce" &&
                              connAuthMethod !== "none") ||
                            !healthResult?.healthy ||
                            verifying
                          }
                          onClick={() => {
                            setWizardStep(4);
                            runDiscoveryForStep4();
                          }}
                        >
                          Continue to Preferences &rarr;
                        </Button>
                      </div>
                    </div>
                  </div>
                )}

                {/* STEP 4: CHOOSE SYNCHRONIZATION PREFERENCES */}
                {wizardStep === 4 && (
                  <div className="stack">
                    {discovering ? (
                      <LoadingState label="Checking what records and actions this system supports..." />
                    ) : (
                      <>
                        <div>
                          <div className="label" style={{ marginBottom: 8 }}>
                            Record categories discovered
                          </div>
                          {discoveredCaps.length === 0 ? (
                            <EmptyState
                              title="No capabilities discovered yet"
                              description="Click Re-check Capabilities to inspect supported records."
                              action={
                                <Button
                                  size="sm"
                                  variant="secondary"
                                  onClick={runDiscoveryForStep4}
                                >
                                  Re-check Capabilities
                                </Button>
                              }
                            />
                          ) : (
                            <div
                              className="row"
                              style={{ flexWrap: "wrap", gap: 10 }}
                            >
                              {discoveredCaps.map((cap) => {
                                const checked = selectedResources.includes(
                                  cap.resource_name
                                );
                                return (
                                  <label
                                    key={cap.id}
                                    className="checkbox-row"
                                    style={{
                                      padding: "8px 12px",
                                      borderRadius: "var(--radius-md)",
                                      border: "1px solid var(--border-subtle)",
                                      background: "var(--bg-surface-2)",
                                    }}
                                  >
                                    <input
                                      type="checkbox"
                                      checked={checked}
                                      onChange={(e) => {
                                        if (e.target.checked) {
                                          setSelectedResources((prev) => [
                                            ...prev,
                                            cap.resource_name,
                                          ]);
                                        } else {
                                          setSelectedResources((prev) =>
                                            prev.filter(
                                              (r) => r !== cap.resource_name
                                            )
                                          );
                                        }
                                      }}
                                    />
                                    <span>{cap.resource_name}</span>
                                    <StatusBadge
                                      tone={cap.supports_write ? "info" : "neutral"}
                                    >
                                      {cap.supports_write
                                        ? "Read & Write"
                                        : "Read-Only"}
                                    </StatusBadge>
                                  </label>
                                );
                              })}
                            </div>
                          )}
                        </div>

                        <div className="grid grid-2">
                          <FormField
                            id="wiz-dir"
                            label="Synchronization Direction"
                            hint={
                              providerSupportsWrite
                                ? "This connector supports reading and test writes."
                                : "This provider adapter is strictly read-only."
                            }
                          >
                            <select
                              id="wiz-dir"
                              className="select"
                              value={
                                providerSupportsWrite
                                  ? syncDirection
                                  : "read_only"
                              }
                              onChange={(e) => {
                                setSyncDirection(
                                  e.target.value as "read_only" | "read_write"
                                );
                                setConfirmWriteAck(false);
                              }}
                            >
                              <option value="read_only">
                                Read from provider (Recommended)
                              </option>
                              {providerSupportsWrite && (
                                <option value="read_write">
                                  Read &amp; Write to provider (Test Harness)
                                </option>
                              )}
                            </select>
                          </FormField>

                          <div className="field">
                            <span className="label">
                              Webhooks &amp; Polling
                            </span>
                            <div
                              className="row"
                              style={{ flexWrap: "wrap", gap: 6, marginTop: 6 }}
                            >
                              <StatusBadge
                                tone={providerSupportsWebhooks ? "ok" : "neutral"}
                              >
                                {providerSupportsWebhooks
                                  ? "Webhooks supported"
                                  : "No webhooks"}
                              </StatusBadge>
                              <StatusBadge tone="neutral">
                                Manual sync runs (scheduled polling pending)
                              </StatusBadge>
                            </div>
                          </div>
                        </div>

                        {syncDirection === "read_write" &&
                          providerSupportsWrite && (
                            <AlertBanner
                              tone="warning"
                              title="Explicit confirmation required for writes"
                              message="Confirm below that you want to allow outbound writes on this connection."
                            />
                          )}

                        {syncDirection === "read_write" &&
                          providerSupportsWrite && (
                            <label className="checkbox-row">
                              <input
                                type="checkbox"
                                checked={confirmWriteAck}
                                onChange={(e) =>
                                  setConfirmWriteAck(e.target.checked)
                                }
                              />
                              I confirm outbound write operations may be
                              executed on this connection.
                            </label>
                          )}
                      </>
                    )}

                    <div
                      className="form-footer"
                      style={{ justifyContent: "space-between" }}
                    >
                      <Button
                        type="button"
                        variant="secondary"
                        disabled={discovering}
                        onClick={() => setWizardStep(3)}
                      >
                        &larr; Back
                      </Button>
                      <Button
                        type="button"
                        disabled={
                          discovering ||
                          (syncDirection === "read_write" &&
                            providerSupportsWrite &&
                            !confirmWriteAck)
                        }
                        onClick={() => setWizardStep(5)}
                      >
                        Review &amp; Activate &rarr;
                      </Button>
                    </div>
                  </div>
                )}

                {/* STEP 5: REVIEW AND ACTIVATE */}
                {wizardStep === 5 && (
                  <div className="stack">
                    <div className="grid grid-3">
                      <div className="metric-card">
                        <div className="metric-label">Provider</div>
                        <div className="cell-primary" style={{ marginTop: 6 }}>
                          {selectedManifest
                            ? providerMeta(selectedManifest).title
                            : "Connected System"}
                        </div>
                        <div className="section-subtitle">{connName}</div>
                      </div>
                      <div className="metric-card">
                        <div className="metric-label">Health &amp; Auth</div>
                        <div style={{ marginTop: 8 }}>
                          <StatusBadge
                            tone={healthResult?.healthy ? "ok" : "warn"}
                            dot
                          >
                            {healthResult?.healthy
                              ? "Verified Connected"
                              : "Needs Check"}
                          </StatusBadge>
                        </div>
                      </div>
                      <div className="metric-card">
                        <div className="metric-label">Permissions &amp; Mode</div>
                        <div style={{ marginTop: 8 }}>
                          <StatusBadge
                            tone={
                              syncDirection === "read_write" ? "info" : "neutral"
                            }
                          >
                            {syncDirection === "read_write"
                              ? "Read & Write"
                              : "Read-Only"}
                          </StatusBadge>
                        </div>
                        <div
                          className="section-subtitle"
                          style={{ marginTop: 4 }}
                        >
                          {selectedResources.length} resource(s) selected
                        </div>
                      </div>
                    </div>

                    <AlertBanner
                      tone="info"
                      title="Ready to activate"
                      message="Activating will generate and enable the validated integration rules on the backend."
                    />

                    {activatedDef && (
                      <AlertBanner
                        tone="success"
                        message={`Activated rules v${activatedDef.version}.`}
                      />
                    )}

                    <div
                      className="form-footer"
                      style={{ justifyContent: "space-between" }}
                    >
                      <Button
                        type="button"
                        variant="secondary"
                        disabled={activating}
                        onClick={() => setWizardStep(4)}
                      >
                        &larr; Back
                      </Button>
                      <Button
                        type="button"
                        loading={activating}
                        onClick={handleActivateConnection}
                      >
                        Activate connection
                      </Button>
                    </div>
                  </div>
                )}
              </div>
            </SectionCard>
          </motion.div>
        )}
      </AnimatePresence>

      {/* EXISTING CONNECTIONS OVERVIEW */}
      <SectionCard
        title="Existing connections"
        count={filteredConnections.length}
        subtitle="Test connectivity, manage credentials, or inspect capabilities."
        actions={
          <div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
            <input
              className="input"
              aria-label="Search connections"
              placeholder="Search connections..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              style={{ width: 200 }}
            />
            <select
              className="select"
              aria-label="Filter by health status"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
              style={{ width: 160 }}
            >
              <option value="">All statuses</option>
              <option value="connected">Connected</option>
              <option value="draft">Draft / Needs Check</option>
              <option value="unhealthy">Unhealthy</option>
            </select>
          </div>
        }
      >
        {loading && connections.length === 0 ? (
          <LoadingState label="Loading connected systems..." />
        ) : filteredConnections.length === 0 ? (
          <EmptyState
            title={
              connections.length === 0
                ? "No systems connected yet"
                : "No connections match your filter"
            }
            description={
              connections.length === 0
                ? "Click Connect a system to link HubSpot, Odoo, ERPNext, or a local test system."
                : "Clear your search or status filter to view all connections."
            }
            action={
              connections.length === 0 && canAdmin ? (
                <Button onClick={openFreshWizard}>
                  Connect a system
                </Button>
              ) : undefined
            }
          />
        ) : (
          <div className="grid grid-2">
            {filteredConnections.map((c) => {
              const st = friendlyStatus(c);
              const man = manifestMap.get(c.connector_manifest_id);
              const meta = man ? providerMeta(man) : null;
              const caps = capsByConn[c.id] || [];
              const lastSync = lastSyncByConn[c.id];
              return (
                <div className="card" key={c.id} style={{ marginBottom: 0 }}>
                  <div className="card-header">
                    <div>
                      <div className="row" style={{ gap: 8 }}>
                        <h3 className="section-title">{c.name}</h3>
                        {c.is_test_provider && (
                          <StatusBadge tone="warn">NON-PRODUCTION</StatusBadge>
                        )}
                      </div>
                      <p className="section-subtitle">
                        {meta ? `${meta.title} (${meta.category})` : "Provider"}{" "}
                        ·{" "}
                        {lastSync
                          ? `Last sync ${new Date(lastSync).toLocaleDateString()}`
                          : "No syncs yet"}
                      </p>
                    </div>
                    <StatusBadge tone={st.tone} dot>
                      {st.label}
                    </StatusBadge>
                  </div>

                  <div
                    className="row"
                    style={{ flexWrap: "wrap", gap: 6, marginBottom: 14 }}
                  >
                    {caps.slice(0, 4).map((cap) => (
                      <StatusBadge key={cap.id} tone="neutral">
                        {cap.resource_name}
                      </StatusBadge>
                    ))}
                    {caps.length === 0 && (
                      <span className="section-subtitle">
                        Capabilities not yet discovered
                      </span>
                    )}
                  </div>

                  <div
                    className="row"
                    style={{
                      justifyContent: "space-between",
                      flexWrap: "wrap",
                      gap: 8,
                    }}
                  >
                    <div className="row" style={{ gap: 6 }}>
                      {canOperate && (
                        <Button
                          size="sm"
                          variant="secondary"
                          loading={testingConnId === c.id}
                          onClick={() => handleQuickTest(c)}
                        >
                          Test
                        </Button>
                      )}
                      {canAdmin && (
                        <Button
                          size="sm"
                          variant="danger"
                          onClick={() => setDisconnectTarget(c)}
                        >
                          Disconnect
                        </Button>
                      )}
                    </div>
                    <Link
                      className="btn btn-secondary btn-sm"
                      href={`/connections/${c.id}`}
                    >
                      Manage &rarr;
                    </Link>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </SectionCard>

      {/* PRESERVED ADMIN / TECHNICAL SETTINGS */}
      {canAdmin && (
        <div style={{ marginTop: 20 }}>
          <CollapsiblePanel
            title="Advanced settings"
            subtitle="Manage connector manifests and raw JSON templates."
            badge={<StatusBadge tone="neutral">For Administrators</StatusBadge>}
            defaultOpen={false}
          >
            <div className="stack">
              <div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
                {hubspotTemplate &&
                  !manifests.some((m) => m.connector_key === "hubspot-crm") && (
                    <Button
                      size="sm"
                      loading={registeringHubSpot}
                      onClick={() =>
                        handleQuickRegister(
                          hubspotTemplate,
                          setRegisteringHubSpot
                        )
                      }
                    >
                      Enable HubSpot Manifest
                    </Button>
                  )}
                {erpnextTemplate &&
                  !manifests.some((m) => m.connector_key === "erpnext-vms") && (
                    <Button
                      variant="secondary"
                      size="sm"
                      loading={registeringErpNext}
                      onClick={() =>
                        handleQuickRegister(
                          erpnextTemplate,
                          setRegisteringErpNext
                        )
                      }
                    >
                      Enable ERPNext Manifest
                    </Button>
                  )}
                {odooTemplate &&
                  !manifests.some((m) => m.connector_key === "odoo-ims") && (
                    <Button
                      variant="secondary"
                      size="sm"
                      loading={registeringOdoo}
                      onClick={() =>
                        handleQuickRegister(odooTemplate, setRegisteringOdoo)
                      }
                    >
                      Enable Odoo Manifest
                    </Button>
                  )}
              </div>

              {manifests.length > 0 && (
                <TableWrap>
                  <table className="table">
                    <thead>
                      <tr>
                        <th>Connector</th>
                        <th>Auth Methods</th>
                        <th>Status</th>
                        <th>Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {manifests.map((m) => (
                        <tr key={m.id}>
                          <td className="mono cell-primary">
                            {m.connector_key}@{m.connector_version}
                          </td>
                          <td className="mono cell-wrap">
                            {m.auth_methods.join(", ")}
                          </td>
                          <td>
                            <StatusBadge tone={statusTone(m.status)} dot>
                              {m.status}
                            </StatusBadge>
                          </td>
                          <td>
                            {m.status === "active" ? (
                              <Button
                                variant="secondary"
                                size="sm"
                                loading={updatingManifestId === m.id}
                                onClick={() => setConfirmDeprecate(m)}
                              >
                                Deprecate
                              </Button>
                            ) : (
                              <Button
                                size="sm"
                                loading={updatingManifestId === m.id}
                                onClick={() =>
                                  handleStatusChange(m.id, "active")
                                }
                              >
                                Activate
                              </Button>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </TableWrap>
              )}

              <form onSubmit={handleRegisterManifest} className="stack">
                <FormField
                  id="manifest-json"
                  label="Register Connector Manifest (JSON)"
                >
                  <textarea
                    id="manifest-json"
                    className="textarea mono"
                    rows={10}
                    value={manifestJson}
                    onChange={(e) => setManifestJson(e.target.value)}
                  />
                </FormField>
                <div className="form-footer">
                  <Button
                    type="submit"
                    variant="secondary"
                    size="sm"
                    loading={registeringManifest}
                  >
                    Validate &amp; Register Manifest
                  </Button>
                </div>
              </form>
            </div>
          </CollapsiblePanel>
        </div>
      )}

      <ConfirmDialog
        open={Boolean(disconnectTarget)}
        title={`Disconnect ${disconnectTarget?.name || "system"}?`}
        description="Disconnecting revokes the active encrypted credentials so RCH stops calling this provider. Existing canonical business records and audit history are preserved."
        confirmLabel="Revoke & Disconnect"
        confirmTone="danger"
        loading={disconnecting}
        onCancel={() => setDisconnectTarget(null)}
        onConfirm={handleConfirmDisconnect}
      />

      <ConfirmDialog
        open={Boolean(confirmDeprecate)}
        title="Deprecate connector manifest?"
        description={
          confirmDeprecate
            ? `Deprecating ${confirmDeprecate.connector_key}@${confirmDeprecate.connector_version} prevents new connections from selecting this version.`
            : ""
        }
        confirmLabel="Deprecate Manifest"
        confirmTone="danger"
        loading={
          Boolean(confirmDeprecate) &&
          updatingManifestId === confirmDeprecate?.id
        }
        onCancel={() => setConfirmDeprecate(null)}
        onConfirm={() => {
          if (confirmDeprecate) {
            handleStatusChange(confirmDeprecate.id, "deprecated");
          }
        }}
      />
    </div>
  );
}
