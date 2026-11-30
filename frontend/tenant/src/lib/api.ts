const configuredApiBaseUrl = process.env.NEXT_PUBLIC_API_BASE_URL;
if (process.env.NODE_ENV === "production" && !configuredApiBaseUrl) {
  throw new Error("NEXT_PUBLIC_API_BASE_URL must be set for production builds.");
}
const developmentApiBaseUrl =
  process.env.NODE_ENV === "development" ? "http://localhost:8000" : "";
export const API_BASE_URL = configuredApiBaseUrl || developmentApiBaseUrl;

export interface RchApiErrorPayload {
  error?: {
    category?: string;
    code?: string;
    message?: string;
    remediation?: string | null;
    correlation_id?: string;
    details?: Record<string, unknown>;
  };
  detail?: string;
}

export class RchApiError extends Error {
  status: number;
  category: string;
  code: string;
  remediation?: string | null;
  correlationId?: string;

  constructor(status: number, payload: RchApiErrorPayload) {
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

export interface OrganizationSummary {
  id: string;
  name: string;
  slug: string;
  is_active: boolean;
  role?: string | null;
  created_at: string;
}

export interface UserSummary {
  id: string;
  email: string;
  full_name: string;
  is_active: boolean;
  is_platform_admin?: boolean;
}

export interface AuthSession {
  accessToken: string;
  activeOrganizationId: string;
  user: UserSummary;
  organizations: OrganizationSummary[];
}

const STORAGE_KEY = "rch_auth_session_v1";
export const SESSION_EXPIRED_EVENT = "rch:session-expired";

export function loadSession(): AuthSession | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    return JSON.parse(raw) as AuthSession;
  } catch {
    return null;
  }
}

export function saveSession(session: AuthSession | null): void {
  if (typeof window === "undefined") return;
  if (!session) {
    window.localStorage.removeItem(STORAGE_KEY);
    return;
  }
  window.localStorage.setItem(STORAGE_KEY, JSON.stringify(session));
}

let inFlightRefresh: Promise<AuthSession | null> | null = null;

function notifySessionExpired(): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent(SESSION_EXPIRED_EVENT));
  }
}

async function performRefreshRequest(
  failedToken: string | undefined
): Promise<AuthSession | null> {
  const current = loadSession();
  // Another tab may have already rotated & saved a newer access token
  if (
    current?.accessToken &&
    failedToken &&
    current.accessToken !== failedToken
  ) {
    return current;
  }

  const headers: Record<string, string> = {
    Accept: "application/json",
    "Content-Type": "application/json",
  };
  if (current?.activeOrganizationId) {
    headers["X-Organization-ID"] = current.activeOrganizationId;
  }

  try {
    const res = await fetch(`${API_BASE_URL}/api/v1/auth/refresh`, {
      method: "POST",
      headers,
      credentials: "include",
      body: JSON.stringify({}),
      cache: "no-store",
    });

    if (!res.ok) {
      saveSession(null);
      notifySessionExpired();
      return null;
    }

    const data = (await res.json()) as {
      access_token: string;
      user: UserSummary;
      active_organization: OrganizationSummary;
      organizations: OrganizationSummary[];
    };

    const nextSession: AuthSession = {
      accessToken: data.access_token,
      activeOrganizationId:
        current?.activeOrganizationId || data.active_organization.id,
      user: data.user,
      organizations: data.organizations,
    };
    saveSession(nextSession);
    return nextSession;
  } catch {
    return null;
  }
}

export async function refreshSession(
  failedToken?: string
): Promise<AuthSession | null> {
  if (inFlightRefresh) {
    return inFlightRefresh;
  }
  const run = async (): Promise<AuthSession | null> => {
    if (typeof navigator !== "undefined" && navigator.locks?.request) {
      return navigator.locks.request("rch_auth_refresh_lock", () =>
        performRefreshRequest(failedToken)
      );
    }
    return performRefreshRequest(failedToken);
  };

  inFlightRefresh = run().finally(() => {
    inFlightRefresh = null;
  });
  return inFlightRefresh;
}

export async function logoutSession(): Promise<void> {
  try {
    await fetch(`${API_BASE_URL}/api/v1/auth/logout`, {
      method: "POST",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
      },
      credentials: "include",
      body: JSON.stringify({}),
      cache: "no-store",
    });
  } catch {
    // Best-effort server revocation
  } finally {
    saveSession(null);
  }
}

export async function apiRequest<T>(
  path: string,
  options: {
    method?: string;
    body?: unknown;
    token?: string | null;
    organizationId?: string | null;
    _retried?: boolean;
  } = {}
): Promise<T> {
  const session = loadSession();
  const token = options.token !== undefined ? options.token : session?.accessToken;
  const orgId =
    options.organizationId !== undefined
      ? options.organizationId
      : session?.activeOrganizationId;

  const headers: Record<string, string> = {
    Accept: "application/json",
  };
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }
  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  }
  if (orgId) {
    headers["X-Organization-ID"] = orgId;
  }

  const response = await fetch(`${API_BASE_URL}${path}`, {
    method: options.method || "GET",
    headers,
    credentials: "include",
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    cache: "no-store",
  });

  const isAuthBypassPath =
    path.startsWith("/api/v1/auth/login") ||
    path.startsWith("/api/v1/auth/register") ||
    path.startsWith("/api/v1/auth/refresh") ||
    path.startsWith("/api/v1/auth/logout");

  if (
    response.status === 401 &&
    !options._retried &&
    options.token === undefined &&
    !isAuthBypassPath
  ) {
    const refreshed = await refreshSession(token || undefined);
    if (refreshed?.accessToken) {
      return apiRequest<T>(path, {
        ...options,
        _retried: true,
      });
    }
  }

  const text = await response.text();
  let parsed: unknown = {};
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = { detail: text };
    }
  }

  if (!response.ok) {
    throw new RchApiError(response.status, parsed as RchApiErrorPayload);
  }
  return parsed as T;
}

export interface OverviewResponse {
  organization: {
    id: string;
    name: string;
    slug: string;
    role: string;
  };
  metrics: Record<string, number>;
  infrastructure: {
    postgres: boolean;
    redis: boolean;
    rabbitmq: boolean;
  };
}

export interface AuditEventItem {
  id: string;
  organization_id: string;
  actor_user_id: string | null;
  connection_id: string | null;
  connector_id: string | null;
  sync_run_id: string | null;
  event_id: string | null;
  workflow_execution_id: string | null;
  correlation_id: string;
  operation: string;
  result: string;
  error_category: string | null;
  message: string | null;
  details: Record<string, unknown>;
  created_at: string;
}

export interface AuditEventListResponse {
  items: AuditEventItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface MembershipItem {
  id: string;
  organization_id: string;
  user_id: string;
  email: string;
  full_name: string;
  role: string;
  is_active: boolean;
  created_at: string;
}

export interface ConnectorManifestItem {
  id: string;
  organization_id: string;
  connector_key: string;
  provider_name: string;
  product_name: string;
  product_version: string;
  connector_version: string;
  status: "draft" | "active" | "deprecated";
  is_test_provider: boolean;
  description: string | null;
  auth_methods: string[];
  supported_resources: Array<{
    name: string;
    operations: string[];
    supports_read: boolean;
    supports_write: boolean;
    supports_delete: boolean;
    supports_compensation: boolean;
    notes?: string | null;
  }>;
  supported_operations: string[];
  read_write_capabilities: Record<
    string,
    { read: boolean; write: boolean; delete: boolean; compensate: boolean }
  >;
  pagination_capabilities: {
    strategies: string[];
    max_page_size: number;
    default_page_size: number;
  };
  webhook_capabilities: {
    supported: boolean;
    signature_verification: boolean;
    signature_header: string | null;
    event_types: string[];
  };
  polling_capabilities: {
    supported: boolean;
    min_interval_seconds: number;
    supports_incremental_cursor: boolean;
  };
  rate_limit_behavior: {
    requests_per_minute: number;
    burst_limit: number;
    respects_retry_after: boolean;
    rate_limit_headers: string[];
  };
  known_restrictions: string[];
  manifest_checksum: string;
  created_at: string;
  updated_at: string;
}

export interface ConnectionItem {
  id: string;
  organization_id: string;
  connector_manifest_id: string;
  name: string;
  status: string;
  auth_method: string;
  base_url: string;
  is_test_provider: boolean;
  timeout_seconds: number;
  max_response_bytes: number;
  rate_limit_rpm: number;
  max_retries: number;
  health_status: string;
  last_health_check_at: string | null;
  last_error_message: string | null;
  extra_config: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface IntegrationDefinitionItem {
  id: string;
  organization_id: string;
  connection_id: string;
  version: number;
  status: string;
  base_url: string;
  default_headers: Record<string, string>;
  default_query_params: Record<string, string>;
  auth_reference: Record<string, unknown>;
  resources: Array<{
    name: string;
    method: string;
    path: string;
    headers?: Record<string, string>;
    query_params?: string[];
    request_schema?: Record<string, unknown>;
    response_schema?: Record<string, unknown>;
  }>;
  pagination_rules: Record<string, unknown>;
  rate_limit_settings: Record<string, unknown>;
  timeout_settings: Record<string, unknown>;
  error_mappings: Record<string, string>;
  openapi_source_checksum: string | null;
  is_validated: boolean;
  validation_errors: string[];
  created_at: string;
  updated_at: string;
}

export interface ExecuteRequestResponse {
  status_code: number;
  pages_fetched: number;
  items: unknown[] | null;
  data: unknown;
  headers_redacted: Record<string, string>;
  correlation_id: string;
}

export interface CredentialSummaryItem {
  id: string;
  organization_id: string;
  connection_id: string;
  version: number;
  status: string;
  auth_method: string;
  encryption_key_version: string;
  scopes: string[];
  token_expires_at: string | null;
  last_refreshed_at: string | null;
  revoked_at: string | null;
  metadata_safe: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface HealthCheckStepItem {
  status: "passed" | "failed" | "pending" | "not_applicable" | "not_tested";
  detail?: string | null;
}

export interface HealthCheckResult {
  connection_id: string;
  healthy: boolean;
  health_status: string;
  http_status: number | null;
  error_category: string | null;
  message: string;
  checked_at: string;
  checks?: Record<string, HealthCheckStepItem>;
}

export interface DiscoveredCapabilityItem {
  id: string;
  organization_id: string;
  connection_id: string;
  resource_name: string;
  discovery_source: string;
  metadata_available: boolean;
  endpoint_path: string | null;
  fields: Array<{
    name: string;
    type: string;
    required: boolean;
    read_only: boolean;
  }>;
  relationships: Array<{ field: string; target_resource: string }>;
  supported_operations: string[];
  unsupported_operations: string[];
  supports_read: boolean;
  supports_write: boolean;
  supports_delete: boolean;
  discovered_at: string;
}

export interface FieldMappingItem {
  id: string;
  organization_id: string;
  connection_id: string;
  external_resource: string;
  canonical_entity_type: string;
  version: number;
  status: string;
  origin: string;
  is_high_impact: boolean;
  requires_review: boolean;
  reviewed_by_user_id: string | null;
  reviewed_at: string | null;
  rules: Array<Record<string, unknown>>;
  validation_errors: string[];
  is_valid: boolean;
  created_at: string;
}

export interface SyncRunItem {
  id: string;
  connection_id: string;
  mode: string;
  external_resource: string;
  canonical_entity_type: string;
  status: string;
  delivery_guarantee: string;
  events_enqueued: number;
  events_deduplicated: number;
  events_processed: number;
  events_failed: number;
  events_dead_lettered: number;
  cursor_after: string | null;
  correlation_id: string;
  started_at: string;
  completed_at: string | null;
  error_message: string | null;
}

export interface SyncEventItem {
  id: string;
  connection_id: string;
  source_mode: string;
  dedup_key: string;
  external_resource: string;
  canonical_entity_type: string;
  external_record_id: string;
  status: string;
  attempt_count: number;
  max_attempts: number;
  replay_count: number;
  last_error_category: string | null;
  last_error_message: string | null;
  correlation_id: string;
  created_at: string;
}

export interface OwnershipPolicyItem {
  id: string;
  entity_type: string;
  field_name: string;
  strategy: string;
  authoritative_connection_id: string | null;
  priority_connection_ids: string[];
  merge_rule: string | null;
  require_reliable_timestamp: boolean;
  block_silent_overwrite: boolean;
  updated_at: string;
}

export interface OwnershipConflictItem {
  id: string;
  entity_type: string;
  entity_id: string;
  field_name: string;
  existing_value: unknown;
  incoming_value: unknown;
  policy_strategy: string;
  reason: string;
  status: string;
  resolution_action: string | null;
  resolved_value: unknown;
  created_at: string;
}

export interface WorkflowStepItem {
  id: string;
  step_index: number;
  step_name: string;
  step_type: string;
  status: string;
  attempt_count: number;
  max_attempts: number;
  idempotency_key: string;
  external_operation_ref: string | null;
  output_payload: Record<string, unknown>;
  error_category: string | null;
  error_message: string | null;
}

export interface WorkflowExecutionItem {
  id: string;
  workflow_key: string;
  status: string;
  idempotency_key: string;
  checkpoint_step_index: number;
  context_payload: Record<string, unknown>;
  correlation_id: string;
  started_at: string;
  completed_at: string | null;
  error_message: string | null;
  steps: WorkflowStepItem[];
}

export interface IdentityAmbiguityItem {
  id: string;
  organization_id: string;
  connection_id: string;
  canonical_entity_type: string;
  external_resource: string;
  external_record_id: string;
  candidate_entity_ids: string[];
  incoming_payload_summary: Record<string, unknown>;
  match_reason: string;
  status: string;
  resolved_canonical_entity_id: string | null;
  resolved_by_user_id: string | null;
  resolved_at: string | null;
  resolution_reason: string | null;
  created_at: string;
  updated_at: string;
}

export interface IdentityAmbiguityListResponse {
  items: IdentityAmbiguityItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface ResolveAmbiguityResponse {
  ambiguity: IdentityAmbiguityItem;
  external_link_id: string | null;
  canonical_entity_id: string | null;
  replayed_event_ids: string[];
  replay_statuses: Record<string, string>;
}

export interface ExternalRecordLinkItem {
  id: string;
  organization_id: string;
  connection_id: string;
  canonical_entity_type: string;
  canonical_entity_id: string;
  external_resource: string;
  external_record_id: string;
  provider_reference: string | null;
  last_synced_hash: string | null;
  last_synced_at: string;
}
