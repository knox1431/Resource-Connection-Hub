"use client";

import React, { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  ConnectionItem,
  DiscoveredCapabilityItem,
  FieldMappingItem,
  RchApiError,
  apiRequest,
} from "@/lib/api";
import {
  AlertBanner,
  Button,
  CollapsiblePanel,
  EmptyState,
  FormField,
  LoadingState,
  PageHeader,
  SectionCard,
  StatusBadge,
  StepProgress,
  TableWrap,
  statusTone,
} from "@/components/ui";
import {
  getActiveRole,
  isAdminRole,
  isApproverRole,
  isOperatorRole,
} from "@/lib/rbac";

type TransformValue =
  | "none"
  | "trim"
  | "lower"
  | "upper"
  | "to_number"
  | "to_int"
  | "to_string"
  | "to_bool"
  | "prefix"
  | "suffix"
  | "map_enum"
  | "false_to_null"
  | "array_index"
  | "iso_datetime";

interface MappingRuleRow {
  id: string;
  source_field: string;
  target_field: string;
  transform: TransformValue;
  transform_args?: Record<string, unknown>;
  default_value?: string;
  required?: boolean;
}

interface CanonicalFieldDef {
  name: string;
  type: string;
  required: boolean;
}

interface CanonicalEntityDef {
  label: string;
  highImpact: boolean;
  fields: CanonicalFieldDef[];
}

const CANONICAL_SCHEMAS: Record<string, CanonicalEntityDef> = {
  customer: {
    label: "Customer",
    highImpact: false,
    fields: [
      { name: "customer_code", type: "string", required: false },
      { name: "name", type: "string", required: true },
      { name: "email", type: "email", required: false },
      { name: "currency", type: "string", required: false },
      { name: "status", type: "string", required: false },
    ],
  },
  contact: {
    label: "Contact",
    highImpact: false,
    fields: [
      { name: "customer_ext_id", type: "string", required: false },
      { name: "first_name", type: "string", required: false },
      { name: "last_name", type: "string", required: false },
      { name: "full_name", type: "string", required: false },
      { name: "email", type: "email", required: false },
      { name: "phone", type: "string", required: false },
      { name: "job_title", type: "string", required: false },
      { name: "status", type: "string", required: false },
    ],
  },
  product: {
    label: "Product",
    highImpact: false,
    fields: [
      { name: "sku", type: "string", required: true },
      { name: "name", type: "string", required: true },
      { name: "description", type: "string", required: false },
      { name: "product_type", type: "string", required: false },
      { name: "uom", type: "string", required: false },
      { name: "unit_cost", type: "number", required: false },
      { name: "sales_price", type: "number", required: false },
      { name: "currency", type: "string", required: false },
      { name: "status", type: "string", required: false },
    ],
  },
  inventory_balance: {
    label: "Inventory Balance",
    highImpact: true,
    fields: [
      { name: "product_ext_id", type: "string", required: true },
      { name: "location_code", type: "string", required: true },
      { name: "on_hand_qty", type: "number", required: true },
      { name: "reserved_qty", type: "number", required: false },
      { name: "available_qty", type: "number", required: false },
      { name: "uom", type: "string", required: false },
    ],
  },
  sales_order: {
    label: "Sales Order",
    highImpact: true,
    fields: [
      { name: "order_number", type: "string", required: true },
      { name: "customer_ext_id", type: "string", required: false },
      { name: "status", type: "string", required: true },
      { name: "total_amount", type: "number", required: true },
      { name: "currency", type: "string", required: false },
    ],
  },
  sales_order_line: {
    label: "Sales Order Line",
    highImpact: true,
    fields: [
      { name: "sales_order_ext_id", type: "string", required: false },
      { name: "order_number", type: "string", required: false },
      { name: "sales_order_id", type: "string", required: false },
      { name: "product_ext_id", type: "string", required: false },
      { name: "sku", type: "string", required: true },
      { name: "quantity", type: "number", required: true },
      { name: "unit_price", type: "number", required: true },
      { name: "line_number", type: "integer", required: false },
      { name: "uom", type: "string", required: false },
    ],
  },
  vendor: {
    label: "Vendor",
    highImpact: false,
    fields: [
      { name: "vendor_code", type: "string", required: true },
      { name: "name", type: "string", required: true },
      { name: "contact_email", type: "email", required: false },
      { name: "phone", type: "string", required: false },
      { name: "address", type: "string", required: false },
      { name: "currency", type: "string", required: false },
      { name: "payment_terms", type: "string", required: false },
      { name: "status", type: "string", required: false },
    ],
  },
  purchase_request: {
    label: "Purchase Request",
    highImpact: true,
    fields: [
      { name: "request_number", type: "string", required: true },
      { name: "status", type: "string", required: true },
      { name: "total_estimated_amount", type: "number", required: true },
      { name: "currency", type: "string", required: false },
    ],
  },
  inventory_location: {
    label: "Inventory Location",
    highImpact: false,
    fields: [
      { name: "code", type: "string", required: true },
      { name: "name", type: "string", required: true },
      { name: "location_type", type: "string", required: false },
      { name: "warehouse_code", type: "string", required: false },
      { name: "company_code", type: "string", required: false },
    ],
  },
  purchase_order_reference: {
    label: "Purchase Order",
    highImpact: true,
    fields: [
      { name: "po_number", type: "string", required: true },
      { name: "external_po_id", type: "string", required: false },
      { name: "vendor_ext_id", type: "string", required: false },
      { name: "status", type: "string", required: true },
      { name: "currency", type: "string", required: false },
      { name: "total_amount", type: "number", required: false },
      { name: "approval_status", type: "string", required: false },
      { name: "expected_delivery_at", type: "datetime", required: false },
      { name: "company_code", type: "string", required: false },
    ],
  },
  purchase_order_line: {
    label: "Purchase Order Line",
    highImpact: true,
    fields: [
      { name: "purchase_order_ext_id", type: "string", required: false },
      { name: "po_number", type: "string", required: false },
      { name: "sku", type: "string", required: false },
      { name: "description", type: "string", required: false },
      { name: "quantity", type: "number", required: true },
      { name: "uom", type: "string", required: false },
      { name: "unit_price", type: "number", required: true },
      { name: "line_total", type: "number", required: false },
    ],
  },
  goods_receipt: {
    label: "Goods Receipt",
    highImpact: true,
    fields: [
      { name: "receipt_number", type: "string", required: true },
      { name: "external_receipt_id", type: "string", required: false },
      { name: "po_number", type: "string", required: false },
      { name: "purchase_order_ext_id", type: "string", required: false },
      { name: "location_code", type: "string", required: false },
      { name: "status", type: "string", required: true },
      { name: "received_at", type: "datetime", required: false },
      { name: "company_code", type: "string", required: false },
      { name: "notes", type: "string", required: false },
    ],
  },
  goods_receipt_line: {
    label: "Goods Receipt Line",
    highImpact: true,
    fields: [
      { name: "goods_receipt_ext_id", type: "string", required: false },
      { name: "receipt_number", type: "string", required: false },
      { name: "purchase_order_line_ext_id", type: "string", required: false },
      { name: "sku", type: "string", required: false },
      { name: "received_quantity", type: "number", required: true },
      { name: "accepted_quantity", type: "number", required: false },
      { name: "rejected_quantity", type: "number", required: false },
      { name: "damaged_quantity", type: "number", required: false },
      { name: "uom", type: "string", required: false },
    ],
  },
};

const TRANSFORM_OPTIONS: Array<{
  value: TransformValue;
  label: string;
  sampleIn: string;
  preview: (input: string, args?: Record<string, unknown>) => string;
}> = [
  { value: "none", label: "Direct (no change)", sampleIn: "Acme Corp", preview: (v) => v },
  { value: "trim", label: "Trim whitespace", sampleIn: "  Acme Corp  ", preview: (v) => v.trim() },
  { value: "lower", label: "Lowercase", sampleIn: "OPS@ACME.COM", preview: (v) => v.toLowerCase() },
  { value: "upper", label: "Uppercase", sampleIn: "usd", preview: (v) => v.toUpperCase() },
  { value: "to_number", label: "Convert to number", sampleIn: "42.50", preview: (v) => String(Number(v) || 0) },
  { value: "to_int", label: "Convert to integer", sampleIn: "10", preview: (v) => String(parseInt(v, 10) || 0) },
  { value: "to_string", label: "Convert to string", sampleIn: "1001", preview: (v) => String(v) },
  { value: "to_bool", label: "Convert to boolean", sampleIn: "true", preview: (v) => (["true", "1", "yes"].includes(v.toLowerCase()) ? "true" : "false") },
  { value: "prefix", label: "Add prefix", sampleIn: "1042", preview: (v, a) => `${String(a?.prefix ?? "")}${v}` },
  { value: "suffix", label: "Add suffix", sampleIn: "1042", preview: (v, a) => `${v}${String(a?.suffix ?? "")}` },
  { value: "map_enum", label: "Map enum values", sampleIn: "confirmed", preview: (v) => v },
  { value: "false_to_null", label: "Odoo false → null", sampleIn: "false", preview: (v) => (v === "false" ? "null" : v) },
  { value: "array_index", label: "Extract array element", sampleIn: "[42, 'USD']", preview: () => "42" },
  { value: "iso_datetime", label: "Normalize ISO datetime", sampleIn: "2026-11-30 10:00:00", preview: (v) => v.replace(" ", "T") },
];

interface DryRunResult {
  valid?: boolean;
  canonical_output?: Record<string, unknown>;
  errors?: string[];
  unknown_fields?: Record<string, unknown>;
}

function makeRuleId() {
  return Math.random().toString(36).slice(2, 10);
}

function defaultRulesForEntity(entity: string): MappingRuleRow[] {
  const schema = CANONICAL_SCHEMAS[entity];
  if (!schema) return [];
  return schema.fields
    .filter((f) => f.required)
    .map((f) => ({
      id: makeRuleId(),
      source_field: f.name,
      target_field: f.name,
      transform: "trim" as TransformValue,
      required: true,
    }));
}

export default function FieldMappingPage() {
  const role = getActiveRole();
  const canOperate = isOperatorRole(role);
  const canApprove = isApproverRole(role);
  const canAdmin = isAdminRole(role);

  const wizardRef = useRef<HTMLDivElement>(null);
  const versionsRef = useRef<HTMLDivElement>(null);

  const [connections, setConnections] = useState<ConnectionItem[]>([]);
  const [mappings, setMappings] = useState<FieldMappingItem[]>([]);
  const [capabilities, setCapabilities] = useState<DiscoveredCapabilityItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadingCaps, setLoadingCaps] = useState(false);

  // Guided 6-step wizard state
  const [step, setStep] = useState<1 | 2 | 3 | 4 | 5 | 6>(1);
  const [connectionId, setConnectionId] = useState("");
  const [externalResource, setExternalResource] = useState("customers");
  const [canonicalEntity, setCanonicalEntity] = useState("customer");
  const [origin, setOrigin] = useState<"manual" | "assisted_suggestion">("manual");
  const [rules, setRules] = useState<MappingRuleRow[]>(() =>
    defaultRulesForEntity("customer")
  );
  const [rawJsonOpen, setRawJsonOpen] = useState(false);
  const [rawJsonDraft, setRawJsonDraft] = useState("");
  const [fieldSearch, setFieldSearch] = useState("");

  // Persisted draft / saved mapping state for Steps 4-6
  const [activeDraft, setActiveDraft] = useState<FieldMappingItem | null>(null);
  const [samplePayloadJson, setSamplePayloadJson] = useState(
    JSON.stringify({ name: "Acme Industrial Supply", customer_code: "CUST-001", email: "ops@acme.test" }, null, 2)
  );
  const [dryRunResult, setDryRunResult] = useState<DryRunResult | null>(null);
  const [reviewNotes, setReviewNotes] = useState("");
  const [expandedErrorsId, setExpandedErrorsId] = useState<string | null>(null);

  // Busy / feedback states
  const [suggesting, setSuggesting] = useState(false);
  const [savingDraft, setSavingDraft] = useState(false);
  const [testingDryRun, setTestingDryRun] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [errorDismissed, setErrorDismissed] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  async function loadAll() {
    setLoading(true);
    setError(null);
    setErrorDismissed(false);
    try {
      const [cData, mData] = await Promise.all([
        apiRequest<ConnectionItem[]>("/api/v1/connections"),
        apiRequest<FieldMappingItem[]>("/api/v1/mappings"),
      ]);
      setConnections(cData);
      setMappings(mData);
      if (!connectionId && cData.length > 0) {
        setConnectionId(cData[0].id);
      }
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Failed to load mappings.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadAll();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!connectionId) {
      setCapabilities([]);
      return;
    }
    let cancelled = false;
    setLoadingCaps(true);
    apiRequest<DiscoveredCapabilityItem[]>(`/api/v1/connections/${connectionId}/capabilities`)
      .then((caps) => {
        if (!cancelled) {
          setCapabilities(caps);
          if (caps.length > 0 && !caps.some((c) => c.resource_name === externalResource)) {
            setExternalResource(caps[0].resource_name);
          }
        }
      })
      .catch(() => {
        if (!cancelled) setCapabilities([]);
      })
      .finally(() => {
        if (!cancelled) setLoadingCaps(false);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [connectionId]);

  const selectedConnection = useMemo(
    () => connections.find((c) => c.id === connectionId) || null,
    [connections, connectionId]
  );

  const selectedCapability = useMemo(
    () => capabilities.find((c) => c.resource_name === externalResource) || null,
    [capabilities, externalResource]
  );

  const discoveredFields = useMemo(() => {
    if (!selectedCapability?.fields) return [] as Array<{ name: string; type: string }>;
    return selectedCapability.fields.map((f) => ({
      name: String(f.name || ""),
      type: String(f.type || "string"),
    })).filter((f) => f.name);
  }, [selectedCapability]);

  const entitySchema = CANONICAL_SCHEMAS[canonicalEntity] || CANONICAL_SCHEMAS.customer;

  // Compute real required-field completeness from actual mapping rules
  const requiredFields = useMemo(
    () => entitySchema.fields.filter((f) => f.required).map((f) => f.name),
    [entitySchema]
  );
  const mappedTargets = useMemo(
    () => new Set(rules.filter((r) => r.source_field.trim() && r.target_field.trim()).map((r) => r.target_field)),
    [rules]
  );
  const mappedRequiredCount = useMemo(
    () => requiredFields.filter((rf) => mappedTargets.has(rf)).length,
    [requiredFields, mappedTargets]
  );
  const unmappedRequiredFields = useMemo(
    () => requiredFields.filter((rf) => !mappedTargets.has(rf)),
    [requiredFields, mappedTargets]
  );
  const requiredCompletenessPct = useMemo(() => {
    if (requiredFields.length === 0) return 100;
    return Math.round((mappedRequiredCount / requiredFields.length) * 100);
  }, [requiredFields.length, mappedRequiredCount]);

  // Detect duplicate canonical targets
  const duplicateTargets = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const r of rules) {
      if (r.target_field) counts[r.target_field] = (counts[r.target_field] || 0) + 1;
    }
    return new Set(Object.keys(counts).filter((k) => counts[k] > 1));
  }, [rules]);

  const step1Valid = Boolean(connectionId && externalResource.trim() && canonicalEntity);
  const step2Valid =
    rules.length > 0 &&
    rules.every((r) => r.source_field.trim() && r.target_field.trim()) &&
    unmappedRequiredFields.length === 0 &&
    duplicateTargets.size === 0;
  const step3Valid = step2Valid;
  const step4Valid = Boolean(activeDraft && activeDraft.is_valid && dryRunResult?.valid);
  const reviewRequired = Boolean(activeDraft?.requires_review);
  const reviewApproved = Boolean(activeDraft?.reviewed_at);
  const step5Valid = Boolean(activeDraft && activeDraft.is_valid && (!reviewRequired || reviewApproved));
  const step6Done = activeDraft?.status === "active";

  // Actual workflow progress %
  const workflowProgressPct = useMemo(() => {
    let score = 0;
    if (step1Valid) score += 16;
    if (step2Valid) score += 20;
    if (activeDraft) score += 14;
    if (step4Valid) score += 20;
    if (step5Valid) score += 15;
    if (step6Done) score += 15;
    return Math.min(100, score);
  }, [step1Valid, step2Valid, activeDraft, step4Valid, step5Valid, step6Done]);

  function invalidateDownstream() {
    setActiveDraft(null);
    setDryRunResult(null);
  }

  function startNewMapping() {
    setStep(1);
    setOrigin("manual");
    setRules(defaultRulesForEntity(canonicalEntity));
    invalidateDownstream();
    setNotice(null);
    setError(null);
    setErrorDismissed(false);
    wizardRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function seedSampleFromRules(nextRules: MappingRuleRow[]) {
    const sample: Record<string, unknown> = {};
    for (const r of nextRules) {
      if (!r.source_field.trim()) continue;
      const opt = TRANSFORM_OPTIONS.find((t) => t.value === r.transform);
      sample[r.source_field] = opt ? opt.sampleIn : "sample-value";
    }
    setSamplePayloadJson(JSON.stringify(sample, null, 2));
  }

  async function handleSuggest() {
    if (!connectionId) return;
    setError(null);
    setErrorDismissed(false);
    setNotice(null);
    setSuggesting(true);
    try {
      const res = await apiRequest<{
        is_high_impact: boolean;
        requires_review_before_activation: boolean;
        suggested_rules: Array<{
          source_field?: string | null;
          target_field: string;
          transform?: TransformValue;
          transform_args?: Record<string, unknown>;
          default_value?: unknown;
          required?: boolean;
        }>;
        unmatched_canonical_required_fields: string[];
      }>("/api/v1/mappings/suggest", {
        method: "POST",
        body: {
          connection_id: connectionId,
          external_resource: externalResource,
          canonical_entity_type: canonicalEntity,
          sample_fields: discoveredFields.map((f) => f.name),
        },
      });
      const mapped: MappingRuleRow[] = res.suggested_rules.map((r) => ({
        id: makeRuleId(),
        source_field: r.source_field || "",
        target_field: r.target_field,
        transform: (r.transform || "none") as TransformValue,
        transform_args: r.transform_args,
        default_value: r.default_value != null ? String(r.default_value) : undefined,
        required: Boolean(r.required),
      }));
      setRules(mapped.length > 0 ? mapped : defaultRulesForEntity(canonicalEntity));
      setOrigin("assisted_suggestion");
      invalidateDownstream();
      setNotice(
        res.requires_review_before_activation
          ? "Assisted suggestions loaded. Explicit review approval will be required in Step 5."
          : "Assisted suggestions loaded."
      );
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Failed to generate suggestions.");
    } finally {
      setSuggesting(false);
    }
  }

  async function saveMappingDraft(): Promise<FieldMappingItem | null> {
    if (!step2Valid) {
      setError("Complete all required field mappings and resolve duplicate targets before saving.");
      setErrorDismissed(false);
      return null;
    }
    setSavingDraft(true);
    setError(null);
    setErrorDismissed(false);
    try {
      const payloadRules = rules.map((r) => ({
        source_field: r.source_field.trim(),
        target_field: r.target_field.trim(),
        transform: r.transform,
        transform_args: r.transform_args || {},
        default_value: r.default_value !== undefined && r.default_value !== "" ? r.default_value : null,
        required: entitySchema.fields.find((f) => f.name === r.target_field)?.required || false,
      }));
      const created = await apiRequest<FieldMappingItem>("/api/v1/mappings", {
        method: "POST",
        body: {
          connection_id: connectionId,
          external_resource: externalResource.trim(),
          canonical_entity_type: canonicalEntity,
          origin,
          rules: payloadRules,
        },
      });
      setActiveDraft(created);
      seedSampleFromRules(rules);
      await loadAll();
      return created;
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Failed to save mapping version.");
      return null;
    } finally {
      setSavingDraft(false);
    }
  }

  async function handleDryRun() {
    let target = activeDraft;
    if (!target) {
      target = await saveMappingDraft();
      if (!target) return;
    }
    let sampleObj: Record<string, unknown>;
    try {
      sampleObj = JSON.parse(samplePayloadJson);
    } catch {
      setError("Sample record JSON is invalid. Fix JSON syntax and retry.");
      setErrorDismissed(false);
      return;
    }
    setTestingDryRun(true);
    setError(null);
    setErrorDismissed(false);
    try {
      const res = await apiRequest<DryRunResult>(`/api/v1/mappings/${target.id}/test`, {
        method: "POST",
        body: { sample_payload: sampleObj },
      });
      setDryRunResult(res);
      if (res.valid) {
        setNotice(`Dry-run passed for v${target.version}.`);
      } else {
        setError(`Dry-run validation failed: ${(res.errors || []).join("; ")}`);
      }
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Dry-run test failed.");
    } finally {
      setTestingDryRun(false);
    }
  }

  async function handleReviewApprove() {
    if (!activeDraft) return;
    setBusyAction("review");
    setError(null);
    setErrorDismissed(false);
    try {
      const updated = await apiRequest<FieldMappingItem>(
        `/api/v1/mappings/${activeDraft.id}/review`,
        { method: "POST", body: { notes: reviewNotes.trim() || null } }
      );
      setActiveDraft(updated);
      setNotice(`Mapping v${updated.version} approved for activation.`);
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Review approval failed.");
    } finally {
      setBusyAction(null);
    }
  }

  async function handleActivate(mappingId?: string) {
    const id = mappingId || activeDraft?.id;
    if (!id) return;
    setBusyAction(`activate-${id}`);
    setError(null);
    setErrorDismissed(false);
    try {
      const updated = await apiRequest<FieldMappingItem>(
        `/api/v1/mappings/${id}/activate`,
        { method: "POST", body: {} }
      );
      if (activeDraft?.id === updated.id) {
        setActiveDraft(updated);
      }
      setNotice(`Mapping v${updated.version} (${updated.external_resource} → ${updated.canonical_entity_type}) is now active.`);
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Activation failed.");
    } finally {
      setBusyAction(null);
    }
  }

  async function handleDeactivate(mappingId: string) {
    setBusyAction(`deactivate-${mappingId}`);
    setError(null);
    setErrorDismissed(false);
    try {
      const updated = await apiRequest<FieldMappingItem>(
        `/api/v1/mappings/${mappingId}/deactivate`,
        { method: "POST", body: {} }
      );
      if (activeDraft?.id === updated.id) {
        setActiveDraft(updated);
      }
      setNotice(`Mapping v${updated.version} deactivated.`);
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Deactivation failed.");
    } finally {
      setBusyAction(null);
    }
  }

  function loadVersionIntoWizard(m: FieldMappingItem) {
    setConnectionId(m.connection_id);
    setExternalResource(m.external_resource);
    setCanonicalEntity(m.canonical_entity_type);
    setOrigin(m.origin === "assisted_suggestion" ? "assisted_suggestion" : "manual");
    const parsed: MappingRuleRow[] = m.rules.map((r) => ({
      id: makeRuleId(),
      source_field: String(r.source_field || ""),
      target_field: String(r.target_field || ""),
      transform: (r.transform || "none") as TransformValue,
      transform_args: (r.transform_args as Record<string, unknown>) || {},
      default_value: r.default_value != null ? String(r.default_value) : undefined,
      required: Boolean(r.required),
    }));
    setRules(parsed);
    setActiveDraft(m);
    setDryRunResult(null);
    seedSampleFromRules(parsed);
    if (!m.is_valid) {
      setStep(2);
    } else if (m.status === "active") {
      setStep(6);
    } else if (m.requires_review && !m.reviewed_at) {
      setStep(5);
    } else {
      setStep(4);
    }
    wizardRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  const stepperItems = [
    {
      label: "Connection",
      state: (step === 1 ? "active" : step1Valid ? "done" : "pending") as "active" | "done" | "pending" | "failed",
    },
    {
      label: "Field Mapping",
      state: (step === 2 ? "active" : step > 2 && !step2Valid ? "failed" : step2Valid && step > 2 ? "done" : "pending") as "active" | "done" | "pending" | "failed",
    },
    {
      label: "Transformations",
      state: (step === 3 ? "active" : activeDraft ? "done" : "pending") as "active" | "done" | "pending" | "failed",
    },
    {
      label: "Validation",
      state: (step === 4 ? "active" : dryRunResult && !dryRunResult.valid ? "failed" : step4Valid ? "done" : "pending") as "active" | "done" | "pending" | "failed",
    },
    {
      label: "Review",
      state: (step === 5 ? "active" : step5Valid && step > 5 ? "done" : "pending") as "active" | "done" | "pending" | "failed",
    },
    {
      label: "Activation",
      state: (step6Done ? "done" : step === 6 ? "active" : "pending") as "active" | "done" | "pending" | "failed",
    },
  ];

  const filteredRules = useMemo(() => {
    const q = fieldSearch.trim().toLowerCase();
    if (!q) return rules;
    return rules.filter(
      (r) =>
        r.source_field.toLowerCase().includes(q) ||
        r.target_field.toLowerCase().includes(q)
    );
  }, [rules, fieldSearch]);

  return (
    <div className="stack" style={{ maxWidth: 1120, margin: "0 auto", gap: 20 }}>
      <PageHeader
        eyebrow="Operations"
        title="Field Mapping"
        subtitle="Define, validate and activate how external business data maps to RCH canonical records."
        actions={
          <div className="row" style={{ gap: 10 }}>
            <Button
              type="button"
              variant="secondary"
              onClick={() => versionsRef.current?.scrollIntoView({ behavior: "smooth" })}
            >
              View Mapping Versions
            </Button>
            {canOperate && (
              <Button type="button" onClick={startNewMapping}>
                Create Mapping
              </Button>
            )}
          </div>
        }
      />

      {error && !errorDismissed && (
        <AlertBanner
          tone="error"
          title="Action failed"
          message={error}
          onDismiss={() => setErrorDismissed(true)}
        />
      )}
      {notice && <AlertBanner tone="success" title="Updated" message={notice} />}

      {loading ? (
        <LoadingState label="Loading connections and mapping versions..." />
      ) : (
        <>
          <div ref={wizardRef}>
            <SectionCard
              title="Guided Mapping Workflow"
              subtitle="Follow each step in order. Progress updates as each stage is validated."
              actions={
                <div className="row" style={{ gap: 8 }}>
                  {activeDraft && (
                    <StatusBadge tone={statusTone(activeDraft.status)}>
                      Draft v{activeDraft.version} ({activeDraft.status})
                    </StatusBadge>
                  )}
                  <StatusBadge tone="info">{workflowProgressPct}% complete</StatusBadge>
                </div>
              }
            >
              <div className="stack" style={{ gap: 18 }}>
                <StepProgress steps={stepperItems} />

                {/* Clickable step switcher + real progress bar */}
                <div className="stack" style={{ gap: 8 }}>
                  <div
                    style={{
                      height: 6,
                      width: "100%",
                      borderRadius: 999,
                      background: "var(--surface-2)",
                      overflow: "hidden",
                    }}
                  >
                    <div
                      style={{
                        height: "100%",
                        width: `${workflowProgressPct}%`,
                        background: step6Done ? "var(--ok)" : "var(--accent)",
                        transition: "width 200ms ease",
                      }}
                    />
                  </div>
                  <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                    {([1, 2, 3, 4, 5, 6] as const).map((n) => (
                      <Button
                        key={n}
                        type="button"
                        size="sm"
                        variant={step === n ? "primary" : "secondary"}
                        disabled={
                          (n === 2 && !step1Valid) ||
                          (n === 3 && !step2Valid) ||
                          (n >= 4 && !activeDraft) ||
                          (n >= 5 && !activeDraft?.is_valid) ||
                          (n === 6 && !step5Valid)
                        }
                        onClick={() => setStep(n)}
                      >
                        Step {n}
                      </Button>
                    ))}
                  </div>
                </div>

                {/* STEP 1 — SELECT CONNECTION & RESOURCE */}
                {step === 1 && (
                  <div className="stack" style={{ gap: 16 }}>
                    <AlertBanner
                      tone="info"
                      title="Step 1 — Select Connection & Resource"
                      message="Select the connected business system and the resource you want to synchronize with RCH. RCH will use this information to identify the external fields that need mapping."
                    />
                    {connections.length === 0 ? (
                      <EmptyState
                        title="No connected systems found"
                        description="Connect a business system in Connected Systems before creating a field mapping."
                        action={
                          <Link href="/connections" className="btn btn-primary">
                            Go to Connected Systems
                          </Link>
                        }
                      />
                    ) : (
                      <>
                        <div className="grid grid-3">
                          <FormField id="map-conn" label="Connection" required>
                            <select
                              id="map-conn"
                              className="select"
                              value={connectionId}
                              onChange={(e) => {
                                setConnectionId(e.target.value);
                                invalidateDownstream();
                              }}
                            >
                              {connections.map((c) => (
                                <option key={c.id} value={c.id}>
                                  {c.name} ({c.status})
                                </option>
                              ))}
                            </select>
                          </FormField>

                          <FormField
                            id="map-res"
                            label="External Resource"
                            required
                            hint={loadingCaps ? "Loading discovered resources..." : `${capabilities.length} discovered resource(s)`}
                          >
                            {capabilities.length > 0 ? (
                              <select
                                id="map-res"
                                className="select"
                                value={externalResource}
                                onChange={(e) => {
                                  setExternalResource(e.target.value);
                                  invalidateDownstream();
                                }}
                              >
                                {capabilities.map((cap) => (
                                  <option key={cap.id} value={cap.resource_name}>
                                    {cap.resource_name} ({cap.fields?.length || 0} fields)
                                  </option>
                                ))}
                              </select>
                            ) : (
                              <input
                                id="map-res"
                                className="input mono"
                                value={externalResource}
                                onChange={(e) => {
                                  setExternalResource(e.target.value);
                                  invalidateDownstream();
                                }}
                                placeholder="e.g. customers, products"
                              />
                            )}
                          </FormField>

                          <FormField id="map-ent" label="Canonical RCH Entity" required>
                            <select
                              id="map-ent"
                              className="select"
                              value={canonicalEntity}
                              onChange={(e) => {
                                const nextEnt = e.target.value;
                                setCanonicalEntity(nextEnt);
                                setRules(defaultRulesForEntity(nextEnt));
                                invalidateDownstream();
                              }}
                            >
                              {Object.entries(CANONICAL_SCHEMAS).map(([key, def]) => (
                                <option key={key} value={key}>
                                  {def.label} ({key}){def.highImpact ? " — Review Required" : ""}
                                </option>
                              ))}
                            </select>
                          </FormField>
                        </div>

                        {selectedConnection && (
                          <div className="panel" style={{ padding: 14 }}>
                            <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
                              <div className="row" style={{ gap: 10 }}>
                                <strong>{selectedConnection.name}</strong>
                                <StatusBadge tone={statusTone(selectedConnection.health_status)}>
                                  Health: {selectedConnection.health_status}
                                </StatusBadge>
                                <StatusBadge tone="neutral">
                                  Auth: {selectedConnection.auth_method}
                                </StatusBadge>
                                {selectedCapability && (
                                  <StatusBadge tone="info">
                                    {discoveredFields.length} discovered fields
                                  </StatusBadge>
                                )}
                              </div>
                              {entitySchema.highImpact && (
                                <StatusBadge tone="warn">
                                  High-impact entity: requires explicit review
                                </StatusBadge>
                              )}
                            </div>
                          </div>
                        )}

                        <div className="form-footer" style={{ justifyContent: "flex-end" }}>
                          <Button
                            type="button"
                            disabled={!step1Valid}
                            onClick={() => setStep(2)}
                          >
                            Continue to Field Mapping &rarr;
                          </Button>
                        </div>
                      </>
                    )}
                  </div>
                )}

                {/* STEP 2 — MAP FIELDS */}
                {step === 2 && (
                  <div className="stack" style={{ gap: 16 }}>
                    <AlertBanner
                      tone="info"
                      title="Step 2 — Map Fields"
                      message="Connect each external field to the corresponding RCH field. Required fields must be mapped before the mapping can be validated."
                    />

                    <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 12 }}>
                      <div className="row" style={{ gap: 10, flexWrap: "wrap" }}>
                        <StatusBadge tone={unmappedRequiredFields.length === 0 ? "ok" : "warn"}>
                          {mappedRequiredCount} of {requiredFields.length} required fields mapped — {requiredCompletenessPct}%
                        </StatusBadge>
                        {duplicateTargets.size > 0 && (
                          <StatusBadge tone="danger">
                            Duplicate target(s): {Array.from(duplicateTargets).join(", ")}
                          </StatusBadge>
                        )}
                      </div>
                      <div className="row" style={{ gap: 8 }}>
                        <input
                          className="input"
                          style={{ width: 200 }}
                          placeholder="Filter fields..."
                          value={fieldSearch}
                          onChange={(e) => setFieldSearch(e.target.value)}
                        />
                        {canOperate && (
                          <Button
                            type="button"
                            variant="secondary"
                            loading={suggesting}
                            onClick={handleSuggest}
                          >
                            Auto-Suggest Rules
                          </Button>
                        )}
                        <Button
                          type="button"
                          variant="secondary"
                          onClick={() => {
                            setRules((prev) => [
                              ...prev,
                              {
                                id: makeRuleId(),
                                source_field: "",
                                target_field: entitySchema.fields[0]?.name || "",
                                transform: "none",
                              },
                            ]);
                            invalidateDownstream();
                          }}
                        >
                          + Add Rule
                        </Button>
                      </div>
                    </div>

                    {unmappedRequiredFields.length > 0 && (
                      <AlertBanner
                        tone="warning"
                        title="Unmapped required RCH fields"
                        message={`Map these required fields to proceed: ${unmappedRequiredFields.join(", ")}`}
                      />
                    )}

                    <datalist id="discovered-ext-fields">
                      {discoveredFields.map((df) => (
                        <option key={df.name} value={df.name}>
                          {df.name} ({df.type})
                        </option>
                      ))}
                    </datalist>

                    <TableWrap>
                      <table className="table">
                        <thead>
                          <tr>
                            <th style={{ width: "26%" }}>External Field</th>
                            <th style={{ width: "26%" }}>Canonical RCH Field</th>
                            <th style={{ width: "18%" }}>Transformation</th>
                            <th style={{ width: "10%" }}>Required</th>
                            <th style={{ width: "12%" }}>Status</th>
                            <th style={{ width: "8%" }}>Action</th>
                          </tr>
                        </thead>
                        <tbody>
                          {filteredRules.map((row) => {
                            const fieldMeta = entitySchema.fields.find((f) => f.name === row.target_field);
                            const isDup = duplicateTargets.has(row.target_field);
                            const isValidRow = Boolean(row.source_field.trim() && row.target_field.trim() && !isDup);
                            return (
                              <tr key={row.id}>
                                <td>
                                  <input
                                    className="input mono"
                                    list="discovered-ext-fields"
                                    placeholder="e.g. ext_id"
                                    value={row.source_field}
                                    onChange={(e) => {
                                      const val = e.target.value;
                                      setRules((prev) =>
                                        prev.map((r) => (r.id === row.id ? { ...r, source_field: val } : r))
                                      );
                                      invalidateDownstream();
                                    }}
                                  />
                                </td>
                                <td>
                                  <select
                                    className="select mono"
                                    value={row.target_field}
                                    onChange={(e) => {
                                      const val = e.target.value;
                                      setRules((prev) =>
                                        prev.map((r) => (r.id === row.id ? { ...r, target_field: val } : r))
                                      );
                                      invalidateDownstream();
                                    }}
                                  >
                                    {entitySchema.fields.map((cf) => (
                                      <option key={cf.name} value={cf.name}>
                                        {cf.name} ({cf.type}){cf.required ? " *" : ""}
                                      </option>
                                    ))}
                                  </select>
                                </td>
                                <td className="mono" style={{ fontSize: 12, color: "var(--text-muted)" }}>
                                  {TRANSFORM_OPTIONS.find((t) => t.value === row.transform)?.label || row.transform}
                                </td>
                                <td>
                                  <StatusBadge tone={fieldMeta?.required ? "warn" : "neutral"}>
                                    {fieldMeta?.required ? "Required" : "Optional"}
                                  </StatusBadge>
                                </td>
                                <td>
                                  <StatusBadge tone={isValidRow ? "ok" : "danger"}>
                                    {isDup ? "Duplicate" : isValidRow ? "Valid" : "Incomplete"}
                                  </StatusBadge>
                                </td>
                                <td>
                                  <Button
                                    type="button"
                                    size="sm"
                                    variant="ghost"
                                    disabled={rules.length <= 1}
                                    onClick={() => {
                                      setRules((prev) => prev.filter((r) => r.id !== row.id));
                                      invalidateDownstream();
                                    }}
                                  >
                                    Remove
                                  </Button>
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </TableWrap>

                    <CollapsiblePanel
                      title="Advanced: Edit Raw Rules JSON"
                      subtitle="Optional JSON view for bulk rule inspection."
                      defaultOpen={false}
                    >
                      <div className="stack" style={{ gap: 8 }}>
                        <textarea
                          className="textarea mono"
                          rows={6}
                          value={rawJsonOpen ? rawJsonDraft : JSON.stringify(rules, null, 2)}
                          onFocus={() => {
                            setRawJsonOpen(true);
                            setRawJsonDraft(JSON.stringify(rules, null, 2));
                          }}
                          onChange={(e) => setRawJsonDraft(e.target.value)}
                        />
                        {rawJsonOpen && (
                          <div className="row" style={{ gap: 8 }}>
                            <Button
                              type="button"
                              size="sm"
                              variant="secondary"
                              onClick={() => {
                                try {
                                  const parsed = JSON.parse(rawJsonDraft);
                                  if (Array.isArray(parsed)) {
                                    setRules(
                                      parsed.map((r) => ({
                                        id: makeRuleId(),
                                        source_field: String(r.source_field || ""),
                                        target_field: String(r.target_field || ""),
                                        transform: (r.transform || "none") as TransformValue,
                                      }))
                                    );
                                    setRawJsonOpen(false);
                                    invalidateDownstream();
                                  }
                                } catch {
                                  setError("Invalid JSON in raw rules editor.");
                                }
                              }}
                            >
                              Apply JSON
                            </Button>
                            <Button type="button" size="sm" variant="ghost" onClick={() => setRawJsonOpen(false)}>
                              Cancel
                            </Button>
                          </div>
                        )}
                      </div>
                    </CollapsiblePanel>

                    <div className="form-footer" style={{ justifyContent: "space-between" }}>
                      <Button type="button" variant="secondary" onClick={() => setStep(1)}>
                        &larr; Back to Connection
                      </Button>
                      <div className="row" style={{ gap: 10 }}>
                        {!step2Valid && (
                          <span className="section-subtitle">
                            Map all required fields and resolve duplicates to continue.
                          </span>
                        )}
                        <Button
                          type="button"
                          disabled={!step2Valid}
                          onClick={() => setStep(3)}
                        >
                          Continue to Transformations &rarr;
                        </Button>
                      </div>
                    </div>
                  </div>
                )}

                {/* STEP 3 — CONFIGURE TRANSFORMATIONS */}
                {step === 3 && (
                  <div className="stack" style={{ gap: 16 }}>
                    <AlertBanner
                      tone="info"
                      title="Step 3 — Configure Transformations"
                      message="Transformations ensure that data received from different business systems follows the format expected by RCH. If no transformation is required, continue with Direct mapping."
                    />

                    <TableWrap>
                      <table className="table">
                        <thead>
                          <tr>
                            <th>Source Field</th>
                            <th>Target Field</th>
                            <th>Transformation</th>
                            <th>Example Input</th>
                            <th>Expected Output</th>
                            <th>Status</th>
                          </tr>
                        </thead>
                        <tbody>
                          {rules.map((row) => {
                            const tMeta = TRANSFORM_OPTIONS.find((t) => t.value === row.transform) || TRANSFORM_OPTIONS[0];
                            return (
                              <tr key={row.id}>
                                <td className="mono">{row.source_field}</td>
                                <td className="mono">{row.target_field}</td>
                                <td>
                                  <select
                                    className="select"
                                    value={row.transform}
                                    onChange={(e) => {
                                      const val = e.target.value as TransformValue;
                                      setRules((prev) =>
                                        prev.map((r) => (r.id === row.id ? { ...r, transform: val } : r))
                                      );
                                      invalidateDownstream();
                                    }}
                                  >
                                    {TRANSFORM_OPTIONS.map((opt) => (
                                      <option key={opt.value} value={opt.value}>
                                        {opt.label}
                                      </option>
                                    ))}
                                  </select>
                                </td>
                                <td className="mono" style={{ fontSize: 12 }}>
                                  {tMeta.sampleIn}
                                </td>
                                <td className="mono" style={{ fontSize: 12, color: "var(--ok)" }}>
                                  {tMeta.preview(tMeta.sampleIn, row.transform_args)}
                                </td>
                                <td>
                                  <StatusBadge tone="ok">Ready</StatusBadge>
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </TableWrap>

                    <div className="form-footer" style={{ justifyContent: "space-between" }}>
                      <Button type="button" variant="secondary" onClick={() => setStep(2)}>
                        &larr; Back to Field Mapping
                      </Button>
                      <Button
                        type="button"
                        loading={savingDraft}
                        disabled={!step3Valid || !canOperate}
                        onClick={async () => {
                          const saved = activeDraft || (await saveMappingDraft());
                          if (saved) setStep(4);
                        }}
                      >
                        Save Draft &amp; Continue to Validation &rarr;
                      </Button>
                    </div>
                  </div>
                )}

                {/* STEP 4 — TEST & VALIDATE */}
                {step === 4 && activeDraft && (
                  <div className="stack" style={{ gap: 16 }}>
                    <AlertBanner
                      tone="info"
                      title="Step 4 — Test & Validate"
                      message="RCH will test your mapping against a sample record without activating it or performing a production synchronization."
                    />

                    {!activeDraft.is_valid && activeDraft.validation_errors.length > 0 && (
                      <AlertBanner
                        tone="error"
                        title="Backend schema validation failed"
                        message={activeDraft.validation_errors.join(" | ")}
                      />
                    )}

                    <FormField
                      id="dryrun-sample"
                      label="Sample External Record (JSON)"
                      hint="Keys should match your external source fields from Step 2."
                    >
                      <textarea
                        id="dryrun-sample"
                        className="textarea mono"
                        rows={7}
                        value={samplePayloadJson}
                        onChange={(e) => setSamplePayloadJson(e.target.value)}
                      />
                    </FormField>

                    <div className="row" style={{ gap: 10 }}>
                      <Button
                        type="button"
                        loading={testingDryRun}
                        disabled={!canOperate}
                        onClick={handleDryRun}
                      >
                        Test Dry-Run
                      </Button>
                      <Button type="button" variant="secondary" onClick={() => setStep(2)}>
                        Edit Field Rules
                      </Button>
                    </div>

                    {dryRunResult && (
                      <div className="panel" style={{ padding: 16 }}>
                        <div className="stack" style={{ gap: 10 }}>
                          <div className="row" style={{ justifyContent: "space-between" }}>
                            <strong>Dry-Run Result</strong>
                            <StatusBadge tone={dryRunResult.valid ? "ok" : "danger"}>
                              {dryRunResult.valid ? "Mapped Successfully" : "Validation Failed"}
                            </StatusBadge>
                          </div>
                          {dryRunResult.errors && dryRunResult.errors.length > 0 && (
                            <AlertBanner
                              tone="error"
                              title="Field-level errors"
                              message={dryRunResult.errors.join(" | ")}
                            />
                          )}
                          {dryRunResult.canonical_output && (
                            <div>
                              <div className="section-subtitle" style={{ marginBottom: 6 }}>
                                Canonical Output Preview
                              </div>
                              <pre className="code-block">
                                {JSON.stringify(dryRunResult.canonical_output, null, 2)}
                              </pre>
                            </div>
                          )}
                        </div>
                      </div>
                    )}

                    <div className="form-footer" style={{ justifyContent: "space-between" }}>
                      <Button type="button" variant="secondary" onClick={() => setStep(3)}>
                        &larr; Back to Transformations
                      </Button>
                      <div className="row" style={{ gap: 10 }}>
                        {!step4Valid && (
                          <span className="section-subtitle">
                            Run a passing dry-run test before proceeding.
                          </span>
                        )}
                        <Button
                          type="button"
                          disabled={!step4Valid}
                          onClick={() => setStep(5)}
                        >
                          Continue to Review &rarr;
                        </Button>
                      </div>
                    </div>
                  </div>
                )}

                {/* STEP 5 — REVIEW & APPROVE */}
                {step === 5 && activeDraft && (
                  <div className="stack" style={{ gap: 16 }}>
                    <AlertBanner
                      tone="info"
                      title="Step 5 — Review & Approve"
                      message="Some mapping suggestions can affect how business data is interpreted. Review and approve these rules before activating the mapping."
                    />

                    <div className="panel" style={{ padding: 16 }}>
                      <div className="grid grid-3" style={{ gap: 12 }}>
                        <div>
                          <div className="section-subtitle">Connection</div>
                          <strong>{selectedConnection?.name || activeDraft.connection_id}</strong>
                        </div>
                        <div>
                          <div className="section-subtitle">External Resource → Entity</div>
                          <strong className="mono">
                            {activeDraft.external_resource} &rarr; {activeDraft.canonical_entity_type}
                          </strong>
                        </div>
                        <div>
                          <div className="section-subtitle">Mapping Rules &amp; Origin</div>
                          <strong>
                            {activeDraft.rules.length} rules ({activeDraft.origin})
                          </strong>
                        </div>
                        <div>
                          <div className="section-subtitle">Required Fields Mapped</div>
                          <strong>
                            {mappedRequiredCount} of {requiredFields.length}
                          </strong>
                        </div>
                        <div>
                          <div className="section-subtitle">Dry-Run Validation</div>
                          <StatusBadge tone={activeDraft.is_valid ? "ok" : "danger"}>
                            {activeDraft.is_valid ? "Passed" : "Failed"}
                          </StatusBadge>
                        </div>
                        <div>
                          <div className="section-subtitle">Review Requirement</div>
                          <StatusBadge
                            tone={
                              !reviewRequired
                                ? "neutral"
                                : reviewApproved
                                  ? "ok"
                                  : "warn"
                            }
                          >
                            {!reviewRequired
                              ? "Review not required"
                              : reviewApproved
                                ? "Review approved"
                                : "Review pending"}
                          </StatusBadge>
                        </div>
                      </div>
                    </div>

                    {reviewRequired && !reviewApproved && (
                      <div className="panel" style={{ padding: 16 }}>
                        <div className="stack" style={{ gap: 12 }}>
                          <FormField
                            id="review-notes"
                            label="Approval Notes (optional)"
                            hint="Recorded in the mapping audit log."
                          >
                            <input
                              id="review-notes"
                              className="input"
                              placeholder="Verified field accuracy and transforms..."
                              value={reviewNotes}
                              onChange={(e) => setReviewNotes(e.target.value)}
                            />
                          </FormField>
                          <div className="row" style={{ gap: 10 }}>
                            <Button
                              type="button"
                              loading={busyAction === "review"}
                              disabled={!canApprove}
                              onClick={handleReviewApprove}
                            >
                              Approve Mapping for Activation
                            </Button>
                            {!canApprove && (
                              <span className="section-subtitle">
                                Approver, Admin, or Owner role required to approve mappings.
                              </span>
                            )}
                          </div>
                        </div>
                      </div>
                    )}

                    <div className="form-footer" style={{ justifyContent: "space-between" }}>
                      <Button type="button" variant="secondary" onClick={() => setStep(4)}>
                        &larr; Back to Validation
                      </Button>
                      <div className="row" style={{ gap: 10 }}>
                        {!step5Valid && (
                          <span className="section-subtitle">
                            Approve the pending review before proceeding to activation.
                          </span>
                        )}
                        <Button
                          type="button"
                          disabled={!step5Valid}
                          onClick={() => setStep(6)}
                        >
                          Continue to Activation &rarr;
                        </Button>
                      </div>
                    </div>
                  </div>
                )}

                {/* STEP 6 — ACTIVATE MAPPING */}
                {step === 6 && activeDraft && (
                  <div className="stack" style={{ gap: 16 }}>
                    <AlertBanner
                      tone={step6Done ? "success" : "info"}
                      title={step6Done ? "Mapping Activated" : "Step 6 — Activate Mapping"}
                      message="Activating this mapping makes the approved field relationships available to the synchronization engine. Activation does not itself guarantee that a synchronization has completed."
                    />

                    <div className="panel" style={{ padding: 16 }}>
                      <div className="grid grid-3" style={{ gap: 12 }}>
                        <div>
                          <div className="section-subtitle">Version</div>
                          <strong className="mono">v{activeDraft.version}</strong>
                        </div>
                        <div>
                          <div className="section-subtitle">Connection &amp; Resource</div>
                          <strong className="mono">
                            {selectedConnection?.name || activeDraft.connection_id} / {activeDraft.external_resource}
                          </strong>
                        </div>
                        <div>
                          <div className="section-subtitle">Canonical Entity</div>
                          <strong className="mono">{activeDraft.canonical_entity_type}</strong>
                        </div>
                        <div>
                          <div className="section-subtitle">Validation</div>
                          <StatusBadge tone={activeDraft.is_valid ? "ok" : "danger"}>
                            {activeDraft.is_valid ? "Valid" : "Invalid"}
                          </StatusBadge>
                        </div>
                        <div>
                          <div className="section-subtitle">Review</div>
                          <StatusBadge tone={!reviewRequired || reviewApproved ? "ok" : "warn"}>
                            {!reviewRequired ? "Not Required" : reviewApproved ? "Approved" : "Pending"}
                          </StatusBadge>
                        </div>
                        <div>
                          <div className="section-subtitle">Activation Status</div>
                          <StatusBadge tone={statusTone(activeDraft.status)}>
                            {activeDraft.status}
                          </StatusBadge>
                        </div>
                      </div>
                    </div>

                    <div className="form-footer" style={{ justifyContent: "space-between" }}>
                      <Button type="button" variant="secondary" onClick={() => setStep(5)}>
                        &larr; Back to Review
                      </Button>
                      <div className="row" style={{ gap: 10 }}>
                        {!step6Done ? (
                          <>
                            {!canAdmin && (
                              <span className="section-subtitle">
                                Admin or Owner role required to activate mappings.
                              </span>
                            )}
                            <Button
                              type="button"
                              loading={busyAction === `activate-${activeDraft.id}`}
                              disabled={!canAdmin || !step5Valid}
                              onClick={() => handleActivate(activeDraft.id)}
                            >
                              Activate Mapping
                            </Button>
                          </>
                        ) : (
                          <Link href="/sync" className="btn btn-primary">
                            Proceed to Synchronization &rarr;
                          </Link>
                        )}
                      </div>
                    </div>
                  </div>
                )}
              </div>
            </SectionCard>
          </div>

          {/* SECTION C — EXISTING MAPPING VERSIONS */}
          <div ref={versionsRef}>
            <SectionCard
              title="Existing Mapping Versions"
              subtitle="Review saved versions, inspect validation errors, or load a version into the guided workflow."
              count={mappings.length}
            >
              {mappings.length === 0 ? (
                <EmptyState
                  title="No mapping versions created yet"
                  description="Use the Guided Mapping Workflow above to create and validate your first field mapping."
                />
              ) : (
                <TableWrap>
                  <table className="table">
                    <thead>
                      <tr>
                        <th style={{ width: "18%" }}>Source Resource</th>
                        <th style={{ width: "16%" }}>Canonical Entity</th>
                        <th style={{ width: "8%" }}>Version</th>
                        <th style={{ width: "14%" }}>Origin</th>
                        <th style={{ width: "14%" }}>Validation</th>
                        <th style={{ width: "12%" }}>Review</th>
                        <th style={{ width: "10%" }}>Status</th>
                        <th style={{ width: "18%" }}>Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {mappings.map((m) => {
                        const hasErrors = !m.is_valid && m.validation_errors.length > 0;
                        const isExpanded = expandedErrorsId === m.id;
                        return (
                          <React.Fragment key={m.id}>
                            <tr>
                              <td className="mono">{m.external_resource}</td>
                              <td className="mono">{m.canonical_entity_type}</td>
                              <td className="mono">v{m.version}</td>
                              <td>{m.origin === "assisted_suggestion" ? "Assisted" : "Manual"}</td>
                              <td>
                                <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                                  <StatusBadge tone={m.is_valid ? "ok" : "danger"}>
                                    {m.is_valid ? "Valid" : "Invalid"}
                                  </StatusBadge>
                                  {hasErrors && (
                                    <Button
                                      type="button"
                                      size="sm"
                                      variant="ghost"
                                      onClick={() =>
                                        setExpandedErrorsId(isExpanded ? null : m.id)
                                      }
                                    >
                                      {isExpanded ? "Hide" : `Errors (${m.validation_errors.length})`}
                                    </Button>
                                  )}
                                </div>
                              </td>
                              <td>
                                <StatusBadge
                                  tone={
                                    !m.requires_review
                                      ? "neutral"
                                      : m.reviewed_at
                                        ? "ok"
                                        : "warn"
                                  }
                                >
                                  {!m.requires_review
                                    ? "Not required"
                                    : m.reviewed_at
                                      ? "Approved"
                                      : "Pending"}
                                </StatusBadge>
                              </td>
                              <td>
                                <StatusBadge tone={statusTone(m.status)}>{m.status}</StatusBadge>
                              </td>
                              <td>
                                <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                                  <Button
                                    type="button"
                                    size="sm"
                                    variant="secondary"
                                    onClick={() => loadVersionIntoWizard(m)}
                                  >
                                    Open
                                  </Button>
                                  {canAdmin && m.status === "active" && (
                                    <Button
                                      type="button"
                                      size="sm"
                                      variant="ghost"
                                      loading={busyAction === `deactivate-${m.id}`}
                                      onClick={() => handleDeactivate(m.id)}
                                    >
                                      Deactivate
                                    </Button>
                                  )}
                                </div>
                              </td>
                            </tr>
                            {isExpanded && hasErrors && (
                              <tr>
                                <td colSpan={8}>
                                  <AlertBanner
                                    tone="error"
                                    title={`Validation errors for v${m.version}`}
                                    message={m.validation_errors.join(" | ")}
                                  />
                                </td>
                              </tr>
                            )}
                          </React.Fragment>
                        );
                      })}
                    </tbody>
                  </table>
                </TableWrap>
              )}
            </SectionCard>
          </div>
        </>
      )}
    </div>
  );
}
