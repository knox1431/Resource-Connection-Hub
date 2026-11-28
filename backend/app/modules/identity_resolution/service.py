"""Tenant-scoped deterministic cross-provider identity resolution service (Phase 5D.2)."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.redaction import redact_data
from app.modules.audit.service import record_audit_event
from app.modules.canonical_model.models import (
    Customer,
    Contact,
    ExternalRecordLink,
    IdentityAmbiguity,
    Product,
    Vendor,
)

ResolutionOutcomeType = Literal["matched", "no_match", "ambiguous", "deferred"]

_SAFE_SUMMARY_FIELDS: dict[str, tuple[str, ...]] = {
    "customer": ("customer_code", "name", "email", "currency", "status"),
    "contact": ("customer_ext_id", "first_name", "last_name", "full_name", "email", "phone", "job_title", "status"),
    "product": ("sku", "name", "product_type", "uom", "currency", "status"),
    "vendor": ("vendor_code", "name", "contact_email", "phone", "currency", "status"),
    "inventory_balance": ("product_ext_id", "sku", "location_code", "uom"),
}


@dataclass
class ResolutionOutcome:
    """Explicit outcome returned by cross-provider identity resolution."""

    outcome: ResolutionOutcomeType
    canonical_entity_id: uuid.UUID | None = None
    external_link: ExternalRecordLink | None = None
    ambiguity_id: uuid.UUID | None = None
    match_reason: str | None = None
    candidate_entity_ids: list[uuid.UUID] = field(default_factory=list)
    normalized_identifiers: dict[str, Any] = field(default_factory=dict)


def normalize_code(value: Any) -> str | None:
    """Normalize business codes/SKUs with trim + uppercase."""
    if value is None:
        return None
    cleaned = str(value).strip().upper()
    if not cleaned or cleaned.startswith("UNMAPPED:"):
        return None
    return cleaned


def normalize_email(value: Any) -> str | None:
    """Normalize email addresses with trim + lowercase."""
    if value is None:
        return None
    cleaned = str(value).strip().lower()
    return cleaned or None


def normalize_text(value: Any) -> str | None:
    """Normalize general text values with trim."""
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None


def is_email_verified(
    canonical_data: dict[str, Any],
    extensions: dict[str, Any] | None = None,
    unknown_fields: dict[str, Any] | None = None,
    *,
    trusted_verification_provenance: dict[str, Any] | None = None,
) -> bool:
    """Return True only when server-side/connection-level trusted provenance establishes verification.

    Provider-controlled Booleans in canonical_data, extensions, or unknown_fields are never trusted alone.
    """
    prov = trusted_verification_provenance or {}
    if prov.get("verified") is True:
        return True
    if prov.get("trusted_email_verification") is True:
        ext = extensions or {}
        unk = unknown_fields or {}
        for container in (canonical_data, ext, unk):
            if container.get("email_verified") is True or container.get("verified_email") is True:
                return True
            status = str(container.get("email_verification_status") or "").strip().lower()
            if status == "verified":
                return True
    return False


def _get_connection_verification_provenance(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
) -> dict[str, Any]:
    """Read server-side IntegrationConnection.extra_config for trusted verification capability."""
    from app.modules.integration_engine.models import IntegrationConnection

    conn = db.execute(
        select(IntegrationConnection).where(
            IntegrationConnection.id == connection_id,
            IntegrationConnection.organization_id == organization_id,
        )
    ).scalar_one_or_none()
    if conn is None or not isinstance(conn.extra_config, dict):
        return {}
    return {
        "trusted_email_verification": conn.extra_config.get("trusted_email_verification") is True,
    }


def _extract_verified_tax_id(
    canonical_data: dict[str, Any],
    extensions: dict[str, Any] | None = None,
    unknown_fields: dict[str, Any] | None = None,
) -> str | None:
    """Return normalized tax/VAT identifier only when explicitly verified."""
    ext = extensions or {}
    unk = unknown_fields or {}
    verified = any(
        container.get("tax_id_verified") is True or container.get("vat_verified") is True
        for container in (canonical_data, ext, unk)
    )
    if not verified:
        return None
    for container in (canonical_data, ext, unk):
        raw = container.get("tax_id") or container.get("vat")
        norm = normalize_code(raw)
        if norm:
            return norm
    return None


def _extract_variant_identity(
    canonical_data: dict[str, Any],
    extensions: dict[str, Any] | None = None,
) -> str | None:
    """Extract normalized product template/variant identity if present."""
    ext = extensions or {}
    for key in ("variant_id", "product_tmpl_id", "template_id", "variant_key"):
        val = canonical_data.get(key) if canonical_data.get(key) is not None else ext.get(key)
        norm = normalize_text(val)
        if norm:
            return norm
    return None


def check_product_compatibility(
    *,
    candidate: Product,
    canonical_data: dict[str, Any],
    extensions: dict[str, Any] | None = None,
) -> tuple[bool, str | None]:
    """Verify UoM, product_type, and variant/template compatibility before SKU matching."""
    inc_uom = normalize_code(canonical_data.get("uom"))
    cand_uom = normalize_code(candidate.uom)
    if inc_uom and cand_uom and inc_uom != cand_uom:
        return False, "uom_mismatch"

    inc_type = normalize_code(canonical_data.get("product_type"))
    cand_type = normalize_code(candidate.product_type)
    if inc_type and cand_type and inc_type != cand_type:
        return False, "product_type_mismatch"

    inc_var = _extract_variant_identity(canonical_data, extensions)
    cand_var = _extract_variant_identity({}, candidate.extensions or {})
    if inc_var and cand_var and inc_var != cand_var:
        return False, "variant_identity_mismatch"

    return True, None


def sanitize_payload_summary(
    *,
    canonical_entity_type: str,
    canonical_data: dict[str, Any],
    extensions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a sanitized business-field summary without secrets, tokens, or auth headers."""
    allowed = _SAFE_SUMMARY_FIELDS.get(canonical_entity_type, ())
    summary: dict[str, Any] = {}
    for field_name in allowed:
        val = canonical_data.get(field_name)
        if val is not None and val != "":
            summary[field_name] = val
    if extensions:
        safe_ext: dict[str, Any] = {}
        for k in ("email_verified", "tax_id_verified", "vat_verified", "variant_id", "template_id", "product_tmpl_id"):
            if k in extensions and extensions[k] is not None:
                safe_ext[k] = extensions[k]
        if safe_ext:
            summary["extensions"] = safe_ext
    return redact_data(summary)


def queue_identity_ambiguity(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    canonical_entity_type: str,
    external_resource: str,
    external_record_id: str,
    candidate_entity_ids: list[uuid.UUID],
    incoming_payload_summary: dict[str, Any],
    match_reason: str,
    sync_run_id: uuid.UUID | None = None,
    sync_event_id: uuid.UUID | None = None,
    correlation_id: str | None = None,
) -> IdentityAmbiguity:
    """Create or safely deduplicate an open IdentityAmbiguity record with audit logging."""
    candidate_strs = [str(cid) for cid in candidate_entity_ids]
    existing = db.execute(
        select(IdentityAmbiguity).where(
            IdentityAmbiguity.organization_id == organization_id,
            IdentityAmbiguity.connection_id == connection_id,
            IdentityAmbiguity.external_resource == external_resource,
            IdentityAmbiguity.external_record_id == external_record_id,
            IdentityAmbiguity.status == "open",
        )
    ).scalar_one_or_none()

    if existing is not None:
        existing.candidate_entity_ids = candidate_strs
        existing.incoming_payload_summary = incoming_payload_summary
        existing.match_reason = match_reason
        db.flush()
        return existing

    row = IdentityAmbiguity(
        organization_id=organization_id,
        connection_id=connection_id,
        canonical_entity_type=canonical_entity_type,
        external_resource=external_resource,
        external_record_id=external_record_id,
        candidate_entity_ids=candidate_strs,
        incoming_payload_summary=incoming_payload_summary,
        match_reason=match_reason,
        status="open",
    )
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError:
        existing_after_race = db.execute(
            select(IdentityAmbiguity).where(
                IdentityAmbiguity.organization_id == organization_id,
                IdentityAmbiguity.connection_id == connection_id,
                IdentityAmbiguity.external_resource == external_resource,
                IdentityAmbiguity.external_record_id == external_record_id,
                IdentityAmbiguity.status == "open",
            )
        ).scalar_one_or_none()
        if existing_after_race is None:
            raise
        existing_after_race.candidate_entity_ids = candidate_strs
        existing_after_race.incoming_payload_summary = incoming_payload_summary
        existing_after_race.match_reason = match_reason
        db.flush()
        return existing_after_race

    record_audit_event(
        db,
        organization_id=organization_id,
        connection_id=connection_id,
        sync_run_id=sync_run_id,
        event_id=sync_event_id,
        correlation_id=correlation_id,
        operation="identity.ambiguity.queued",
        result="success",
        message=f"Queued identity ambiguity for {canonical_entity_type} ({external_resource}:{external_record_id}).",
        details={
            "ambiguity_id": str(row.id),
            "canonical_entity_type": canonical_entity_type,
            "external_resource": external_resource,
            "external_record_id": external_record_id,
            "match_reason": match_reason,
            "candidate_count": len(candidate_strs),
        },
    )
    return row


def _find_existing_link(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    external_resource: str,
    external_record_id: str,
) -> ExternalRecordLink | None:
    return db.execute(
        select(ExternalRecordLink).where(
            ExternalRecordLink.organization_id == organization_id,
            ExternalRecordLink.connection_id == connection_id,
            ExternalRecordLink.external_resource == external_resource,
            ExternalRecordLink.external_record_id == external_record_id,
        )
    ).scalar_one_or_none()


def resolve_customer_identity(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    external_resource: str,
    external_record_id: str,
    canonical_data: dict[str, Any],
    extensions: dict[str, Any] | None = None,
    unknown_fields: dict[str, Any] | None = None,
    sync_run_id: uuid.UUID | None = None,
    sync_event_id: uuid.UUID | None = None,
    correlation_id: str | None = None,
) -> ResolutionOutcome:
    link = _find_existing_link(
        db,
        organization_id=organization_id,
        connection_id=connection_id,
        external_resource=external_resource,
        external_record_id=external_record_id,
    )
    if link is not None:
        existing = db.get(Customer, link.canonical_entity_id)
        if existing is not None and existing.organization_id == organization_id:
            return ResolutionOutcome(
                outcome="matched",
                canonical_entity_id=existing.id,
                external_link=link,
                match_reason="existing_external_record_link",
            )

    norm_code = normalize_code(canonical_data.get("customer_code"))
    norm_email = normalize_email(canonical_data.get("email"))
    prov = _get_connection_verification_provenance(
        db, organization_id=organization_id, connection_id=connection_id
    )
    email_verified = is_email_verified(
        canonical_data, extensions, unknown_fields, trusted_verification_provenance=prov
    )
    summary = sanitize_payload_summary(
        canonical_entity_type="customer", canonical_data=canonical_data, extensions=extensions
    )

    # 1. Exact normalized customer_code (unique within organization)
    if norm_code:
        code_matches = (
            db.execute(
                select(Customer).where(
                    Customer.organization_id == organization_id,
                    func.upper(func.trim(Customer.customer_code)) == norm_code,
                )
            )
            .scalars()
            .all()
        )
        if len(code_matches) == 1:
            return ResolutionOutcome(
                outcome="matched",
                canonical_entity_id=code_matches[0].id,
                match_reason="normalized_customer_code",
                normalized_identifiers={"customer_code": norm_code, "email": norm_email},
            )
        if len(code_matches) > 1:
            amb = queue_identity_ambiguity(
                db,
                organization_id=organization_id,
                connection_id=connection_id,
                canonical_entity_type="customer",
                external_resource=external_resource,
                external_record_id=external_record_id,
                candidate_entity_ids=[c.id for c in code_matches],
                incoming_payload_summary=summary,
                match_reason="cross_provider_candidate_conflict",
                sync_run_id=sync_run_id,
                sync_event_id=sync_event_id,
                correlation_id=correlation_id,
            )
            return ResolutionOutcome(
                outcome="ambiguous",
                ambiguity_id=amb.id,
                match_reason="cross_provider_candidate_conflict",
                candidate_entity_ids=[c.id for c in code_matches],
            )

    # 2. Exact normalized email ONLY if explicitly verified & unique
    if norm_email:
        email_matches = (
            db.execute(
                select(Customer).where(
                    Customer.organization_id == organization_id,
                    func.lower(func.trim(Customer.email)) == norm_email,
                )
            )
            .scalars()
            .all()
        )
        if not email_verified:
            if email_matches:
                amb = queue_identity_ambiguity(
                    db,
                    organization_id=organization_id,
                    connection_id=connection_id,
                    canonical_entity_type="customer",
                    external_resource=external_resource,
                    external_record_id=external_record_id,
                    candidate_entity_ids=[c.id for c in email_matches],
                    incoming_payload_summary=summary,
                    match_reason="unverified_email_match",
                    sync_run_id=sync_run_id,
                    sync_event_id=sync_event_id,
                    correlation_id=correlation_id,
                )
                return ResolutionOutcome(
                    outcome="ambiguous",
                    ambiguity_id=amb.id,
                    match_reason="unverified_email_match",
                    candidate_entity_ids=[c.id for c in email_matches],
                )
        else:
            if len(email_matches) == 1:
                cand = email_matches[0]
                cand_code = normalize_code(cand.customer_code)
                if norm_code and cand_code and norm_code != cand_code:
                    amb = queue_identity_ambiguity(
                        db,
                        organization_id=organization_id,
                        connection_id=connection_id,
                        canonical_entity_type="customer",
                        external_resource=external_resource,
                        external_record_id=external_record_id,
                        candidate_entity_ids=[cand.id],
                        incoming_payload_summary=summary,
                        match_reason="cross_provider_candidate_conflict",
                        sync_run_id=sync_run_id,
                        sync_event_id=sync_event_id,
                        correlation_id=correlation_id,
                    )
                    return ResolutionOutcome(
                        outcome="ambiguous",
                        ambiguity_id=amb.id,
                        match_reason="cross_provider_candidate_conflict",
                        candidate_entity_ids=[cand.id],
                    )
                return ResolutionOutcome(
                    outcome="matched",
                    canonical_entity_id=cand.id,
                    match_reason="verified_unique_email",
                    normalized_identifiers={"customer_code": norm_code, "email": norm_email},
                )
            if len(email_matches) > 1:
                amb = queue_identity_ambiguity(
                    db,
                    organization_id=organization_id,
                    connection_id=connection_id,
                    canonical_entity_type="customer",
                    external_resource=external_resource,
                    external_record_id=external_record_id,
                    candidate_entity_ids=[c.id for c in email_matches],
                    incoming_payload_summary=summary,
                    match_reason="ambiguous_email_match",
                    sync_run_id=sync_run_id,
                    sync_event_id=sync_event_id,
                    correlation_id=correlation_id,
                )
                return ResolutionOutcome(
                    outcome="ambiguous",
                    ambiguity_id=amb.id,
                    match_reason="ambiguous_email_match",
                    candidate_entity_ids=[c.id for c in email_matches],
                )

    return ResolutionOutcome(
        outcome="no_match",
        normalized_identifiers={"customer_code": norm_code, "email": norm_email},
    )


def resolve_contact_identity(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    external_resource: str,
    external_record_id: str,
    canonical_data: dict[str, Any],
    incoming_customer_id: uuid.UUID | None = None,
    extensions: dict[str, Any] | None = None,
    unknown_fields: dict[str, Any] | None = None,
    sync_run_id: uuid.UUID | None = None,
    sync_event_id: uuid.UUID | None = None,
    correlation_id: str | None = None,
) -> ResolutionOutcome:
    link = _find_existing_link(
        db,
        organization_id=organization_id,
        connection_id=connection_id,
        external_resource=external_resource,
        external_record_id=external_record_id,
    )
    if link is not None:
        existing = db.get(Contact, link.canonical_entity_id)
        if existing is not None and existing.organization_id == organization_id:
            return ResolutionOutcome(
                outcome="matched",
                canonical_entity_id=existing.id,
                external_link=link,
                match_reason="existing_external_record_link",
            )

    norm_email = normalize_email(canonical_data.get("email"))
    prov = _get_connection_verification_provenance(
        db, organization_id=organization_id, connection_id=connection_id
    )
    email_verified = is_email_verified(
        canonical_data, extensions, unknown_fields, trusted_verification_provenance=prov
    )
    summary = sanitize_payload_summary(
        canonical_entity_type="contact", canonical_data=canonical_data, extensions=extensions
    )

    if norm_email:
        email_matches = (
            db.execute(
                select(Contact).where(
                    Contact.organization_id == organization_id,
                    func.lower(func.trim(Contact.email)) == norm_email,
                )
            )
            .scalars()
            .all()
        )
        if not email_verified:
            if email_matches:
                amb = queue_identity_ambiguity(
                    db,
                    organization_id=organization_id,
                    connection_id=connection_id,
                    canonical_entity_type="contact",
                    external_resource=external_resource,
                    external_record_id=external_record_id,
                    candidate_entity_ids=[c.id for c in email_matches],
                    incoming_payload_summary=summary,
                    match_reason="unverified_email_match",
                    sync_run_id=sync_run_id,
                    sync_event_id=sync_event_id,
                    correlation_id=correlation_id,
                )
                return ResolutionOutcome(
                    outcome="ambiguous",
                    ambiguity_id=amb.id,
                    match_reason="unverified_email_match",
                    candidate_entity_ids=[c.id for c in email_matches],
                )
        else:
            if len(email_matches) == 1:
                cand = email_matches[0]
                if (
                    incoming_customer_id is not None
                    and cand.customer_id is not None
                    and incoming_customer_id != cand.customer_id
                ):
                    amb = queue_identity_ambiguity(
                        db,
                        organization_id=organization_id,
                        connection_id=connection_id,
                        canonical_entity_type="contact",
                        external_resource=external_resource,
                        external_record_id=external_record_id,
                        candidate_entity_ids=[cand.id],
                        incoming_payload_summary=summary,
                        match_reason="cross_provider_candidate_conflict",
                        sync_run_id=sync_run_id,
                        sync_event_id=sync_event_id,
                        correlation_id=correlation_id,
                    )
                    return ResolutionOutcome(
                        outcome="ambiguous",
                        ambiguity_id=amb.id,
                        match_reason="cross_provider_candidate_conflict",
                        candidate_entity_ids=[cand.id],
                    )
                return ResolutionOutcome(
                    outcome="matched",
                    canonical_entity_id=cand.id,
                    match_reason="verified_unique_email",
                    normalized_identifiers={"email": norm_email},
                )
            if len(email_matches) > 1:
                amb = queue_identity_ambiguity(
                    db,
                    organization_id=organization_id,
                    connection_id=connection_id,
                    canonical_entity_type="contact",
                    external_resource=external_resource,
                    external_record_id=external_record_id,
                    candidate_entity_ids=[c.id for c in email_matches],
                    incoming_payload_summary=summary,
                    match_reason="ambiguous_email_match",
                    sync_run_id=sync_run_id,
                    sync_event_id=sync_event_id,
                    correlation_id=correlation_id,
                )
                return ResolutionOutcome(
                    outcome="ambiguous",
                    ambiguity_id=amb.id,
                    match_reason="ambiguous_email_match",
                    candidate_entity_ids=[c.id for c in email_matches],
                )

    return ResolutionOutcome(
        outcome="no_match",
        normalized_identifiers={"email": norm_email},
    )


def resolve_product_identity(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    external_resource: str,
    external_record_id: str,
    canonical_data: dict[str, Any],
    extensions: dict[str, Any] | None = None,
    sync_run_id: uuid.UUID | None = None,
    sync_event_id: uuid.UUID | None = None,
    correlation_id: str | None = None,
) -> ResolutionOutcome:
    link = _find_existing_link(
        db,
        organization_id=organization_id,
        connection_id=connection_id,
        external_resource=external_resource,
        external_record_id=external_record_id,
    )
    if link is not None:
        existing = db.get(Product, link.canonical_entity_id)
        if existing is not None and existing.organization_id == organization_id:
            return ResolutionOutcome(
                outcome="matched",
                canonical_entity_id=existing.id,
                external_link=link,
                match_reason="existing_external_record_link",
                normalized_identifiers={"sku": normalize_code(existing.sku)},
            )

    norm_sku = normalize_code(canonical_data.get("sku"))
    summary = sanitize_payload_summary(
        canonical_entity_type="product", canonical_data=canonical_data, extensions=extensions
    )

    if not norm_sku:
        amb = queue_identity_ambiguity(
            db,
            organization_id=organization_id,
            connection_id=connection_id,
            canonical_entity_type="product",
            external_resource=external_resource,
            external_record_id=external_record_id,
            candidate_entity_ids=[],
            incoming_payload_summary=summary,
            match_reason="manual_review_required",
            sync_run_id=sync_run_id,
            sync_event_id=sync_event_id,
            correlation_id=correlation_id,
        )
        return ResolutionOutcome(
            outcome="deferred",
            ambiguity_id=amb.id,
            match_reason="manual_review_required",
        )

    sku_matches = (
        db.execute(
            select(Product).where(
                Product.organization_id == organization_id,
                func.upper(func.trim(Product.sku)) == norm_sku,
            )
        )
        .scalars()
        .all()
    )
    if len(sku_matches) > 1:
        amb = queue_identity_ambiguity(
            db,
            organization_id=organization_id,
            connection_id=connection_id,
            canonical_entity_type="product",
            external_resource=external_resource,
            external_record_id=external_record_id,
            candidate_entity_ids=[p.id for p in sku_matches],
            incoming_payload_summary=summary,
            match_reason="ambiguous_sku_match",
            sync_run_id=sync_run_id,
            sync_event_id=sync_event_id,
            correlation_id=correlation_id,
        )
        return ResolutionOutcome(
            outcome="ambiguous",
            ambiguity_id=amb.id,
            match_reason="ambiguous_sku_match",
            candidate_entity_ids=[p.id for p in sku_matches],
        )

    if len(sku_matches) == 1:
        cand = sku_matches[0]
        ok, compat_reason = check_product_compatibility(
            candidate=cand, canonical_data=canonical_data, extensions=extensions
        )
        if not ok:
            summary_with_reason = {**summary, "incompatibility": compat_reason}
            amb = queue_identity_ambiguity(
                db,
                organization_id=organization_id,
                connection_id=connection_id,
                canonical_entity_type="product",
                external_resource=external_resource,
                external_record_id=external_record_id,
                candidate_entity_ids=[cand.id],
                incoming_payload_summary=summary_with_reason,
                match_reason="ambiguous_sku_match",
                sync_run_id=sync_run_id,
                sync_event_id=sync_event_id,
                correlation_id=correlation_id,
            )
            return ResolutionOutcome(
                outcome="ambiguous",
                ambiguity_id=amb.id,
                match_reason="ambiguous_sku_match",
                candidate_entity_ids=[cand.id],
            )
        return ResolutionOutcome(
            outcome="matched",
            canonical_entity_id=cand.id,
            match_reason="normalized_sku",
            normalized_identifiers={"sku": norm_sku},
        )

    return ResolutionOutcome(
        outcome="no_match",
        normalized_identifiers={"sku": norm_sku},
    )


def resolve_vendor_identity(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    external_resource: str,
    external_record_id: str,
    canonical_data: dict[str, Any],
    extensions: dict[str, Any] | None = None,
    unknown_fields: dict[str, Any] | None = None,
    sync_run_id: uuid.UUID | None = None,
    sync_event_id: uuid.UUID | None = None,
    correlation_id: str | None = None,
) -> ResolutionOutcome:
    link = _find_existing_link(
        db,
        organization_id=organization_id,
        connection_id=connection_id,
        external_resource=external_resource,
        external_record_id=external_record_id,
    )
    if link is not None:
        existing = db.get(Vendor, link.canonical_entity_id)
        if existing is not None and existing.organization_id == organization_id:
            return ResolutionOutcome(
                outcome="matched",
                canonical_entity_id=existing.id,
                external_link=link,
                match_reason="existing_external_record_link",
                normalized_identifiers={"vendor_code": normalize_code(existing.vendor_code)},
            )

    norm_vcode = normalize_code(canonical_data.get("vendor_code"))
    norm_email = normalize_email(canonical_data.get("contact_email") or canonical_data.get("email"))
    prov = _get_connection_verification_provenance(
        db, organization_id=organization_id, connection_id=connection_id
    )
    email_verified = is_email_verified(
        canonical_data, extensions, unknown_fields, trusted_verification_provenance=prov
    )
    verified_tax_id = _extract_verified_tax_id(canonical_data, extensions, unknown_fields)
    summary = sanitize_payload_summary(
        canonical_entity_type="vendor", canonical_data=canonical_data, extensions=extensions
    )

    # 1. Exact normalized vendor_code
    if norm_vcode:
        code_matches = (
            db.execute(
                select(Vendor).where(
                    Vendor.organization_id == organization_id,
                    func.upper(func.trim(Vendor.vendor_code)) == norm_vcode,
                )
            )
            .scalars()
            .all()
        )
        if len(code_matches) == 1:
            return ResolutionOutcome(
                outcome="matched",
                canonical_entity_id=code_matches[0].id,
                match_reason="normalized_vendor_code",
                normalized_identifiers={"vendor_code": norm_vcode},
            )
        if len(code_matches) > 1:
            amb = queue_identity_ambiguity(
                db,
                organization_id=organization_id,
                connection_id=connection_id,
                canonical_entity_type="vendor",
                external_resource=external_resource,
                external_record_id=external_record_id,
                candidate_entity_ids=[v.id for v in code_matches],
                incoming_payload_summary=summary,
                match_reason="ambiguous_vendor_code_match",
                sync_run_id=sync_run_id,
                sync_event_id=sync_event_id,
                correlation_id=correlation_id,
            )
            return ResolutionOutcome(
                outcome="ambiguous",
                ambiguity_id=amb.id,
                match_reason="ambiguous_vendor_code_match",
                candidate_entity_ids=[v.id for v in code_matches],
            )
        return ResolutionOutcome(
            outcome="no_match",
            normalized_identifiers={"vendor_code": norm_vcode},
        )

    # 2. Trusted verified business identifier (e.g. verified tax_id / vat) when vendor_code is absent
    if verified_tax_id:
        all_vendors = (
            db.execute(select(Vendor).where(Vendor.organization_id == organization_id))
            .scalars()
            .all()
        )
        tax_matches = [
            v
            for v in all_vendors
            if normalize_code((v.extensions or {}).get("tax_id") or (v.extensions or {}).get("vat")) == verified_tax_id
        ]
        if len(tax_matches) == 1:
            return ResolutionOutcome(
                outcome="matched",
                canonical_entity_id=tax_matches[0].id,
                match_reason="verified_tax_id",
            )
        if len(tax_matches) > 1:
            amb = queue_identity_ambiguity(
                db,
                organization_id=organization_id,
                connection_id=connection_id,
                canonical_entity_type="vendor",
                external_resource=external_resource,
                external_record_id=external_record_id,
                candidate_entity_ids=[v.id for v in tax_matches],
                incoming_payload_summary=summary,
                match_reason="cross_provider_candidate_conflict",
                sync_run_id=sync_run_id,
                sync_event_id=sync_event_id,
                correlation_id=correlation_id,
            )
            return ResolutionOutcome(
                outcome="ambiguous",
                ambiguity_id=amb.id,
                match_reason="cross_provider_candidate_conflict",
                candidate_entity_ids=[v.id for v in tax_matches],
            )

    # 3. Verified email supporting signal when vendor_code is absent
    if norm_email:
        email_matches = (
            db.execute(
                select(Vendor).where(
                    Vendor.organization_id == organization_id,
                    func.lower(func.trim(Vendor.contact_email)) == norm_email,
                )
            )
            .scalars()
            .all()
        )
        if not email_verified:
            if email_matches:
                amb = queue_identity_ambiguity(
                    db,
                    organization_id=organization_id,
                    connection_id=connection_id,
                    canonical_entity_type="vendor",
                    external_resource=external_resource,
                    external_record_id=external_record_id,
                    candidate_entity_ids=[v.id for v in email_matches],
                    incoming_payload_summary=summary,
                    match_reason="unverified_email_match",
                    sync_run_id=sync_run_id,
                    sync_event_id=sync_event_id,
                    correlation_id=correlation_id,
                )
                return ResolutionOutcome(
                    outcome="ambiguous",
                    ambiguity_id=amb.id,
                    match_reason="unverified_email_match",
                    candidate_entity_ids=[v.id for v in email_matches],
                )
        else:
            if len(email_matches) == 1:
                return ResolutionOutcome(
                    outcome="matched",
                    canonical_entity_id=email_matches[0].id,
                    match_reason="verified_unique_email",
                )
            if len(email_matches) > 1:
                amb = queue_identity_ambiguity(
                    db,
                    organization_id=organization_id,
                    connection_id=connection_id,
                    canonical_entity_type="vendor",
                    external_resource=external_resource,
                    external_record_id=external_record_id,
                    candidate_entity_ids=[v.id for v in email_matches],
                    incoming_payload_summary=summary,
                    match_reason="ambiguous_email_match",
                    sync_run_id=sync_run_id,
                    sync_event_id=sync_event_id,
                    correlation_id=correlation_id,
                )
                return ResolutionOutcome(
                    outcome="ambiguous",
                    ambiguity_id=amb.id,
                    match_reason="ambiguous_email_match",
                    candidate_entity_ids=[v.id for v in email_matches],
                )

    # Cannot create Vendor without a valid vendor_code under existing NOT NULL schema
    amb = queue_identity_ambiguity(
        db,
        organization_id=organization_id,
        connection_id=connection_id,
        canonical_entity_type="vendor",
        external_resource=external_resource,
        external_record_id=external_record_id,
        candidate_entity_ids=[],
        incoming_payload_summary=summary,
        match_reason="manual_review_required",
        sync_run_id=sync_run_id,
        sync_event_id=sync_event_id,
        correlation_id=correlation_id,
    )
    return ResolutionOutcome(
        outcome="deferred",
        ambiguity_id=amb.id,
        match_reason="manual_review_required",
    )
