from __future__ import annotations

import base64
import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode, urljoin

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret_dict, encrypt_secret_dict
from app.core.database import utcnow
from app.core.errors import NotFoundError, RCHError
from app.core.redaction import redact_data
from app.core.security import TenantContext
from app.modules.audit.service import record_audit_event
from app.modules.auth_manager.models import ConnectionCredential, OAuthAuthState
from app.modules.auth_manager.schemas import (
    CredentialSummaryResponse,
    HealthCheckItem,
    HealthCheckRequest,
    HealthCheckResponse,
    OAuthCallbackRequest,
    OAuthStartRequest,
    OAuthStartResponse,
    StoreCredentialRequest,
)
from app.modules.connector_registry.models import ConnectorManifest
from app.modules.integration_engine.adapters import (
    get_provider_adapter,
    resolve_adapter_for_connector_key,
)
from app.modules.integration_engine.models import IntegrationConnection, IntegrationDefinition
from app.modules.integration_engine.ssrf import validate_outbound_url

TOKEN_EXPIRY_SKEW_SECONDS = 30


def _to_summary(cred: ConnectionCredential) -> CredentialSummaryResponse:
    return CredentialSummaryResponse(
        id=cred.id,
        organization_id=cred.organization_id,
        connection_id=cred.connection_id,
        version=cred.version,
        status=cred.status,
        auth_method=cred.auth_method,
        encryption_key_version=cred.encryption_key_version,
        scopes=cred.scopes,
        token_expires_at=cred.token_expires_at,
        last_refreshed_at=cred.last_refreshed_at,
        revoked_at=cred.revoked_at,
        metadata_safe=redact_data(cred.metadata_safe),
        created_at=cred.created_at,
        updated_at=cred.updated_at,
    )


def _get_connection(
    db: Session, organization_id: uuid.UUID, connection_id: uuid.UUID
) -> IntegrationConnection:
    conn = db.execute(
        select(IntegrationConnection).where(
            IntegrationConnection.id == connection_id,
            IntegrationConnection.organization_id == organization_id,
        )
    ).scalar_one_or_none()
    if conn is None:
        raise NotFoundError("IntegrationConnection", connection_id)
    return conn


def _next_credential_version(db: Session, connection_id: uuid.UUID) -> int:
    max_v = db.execute(
        select(func.max(ConnectionCredential.version)).where(
            ConnectionCredential.connection_id == connection_id
        )
    ).scalar_one()
    return (max_v or 0) + 1


def _mark_previous_rotated(db: Session, connection_id: uuid.UUID) -> None:
    actives = (
        db.execute(
            select(ConnectionCredential).where(
                ConnectionCredential.connection_id == connection_id,
                ConnectionCredential.status == "active",
            )
        )
        .scalars()
        .all()
    )
    for c in actives:
        c.status = "rotated"


def _exchange_oauth_token(
    *,
    token_url: str,
    form_data: dict[str, str],
    allow_test_provider_host: bool,
    timeout_seconds: int = 15,
) -> dict[str, Any]:
    validated = validate_outbound_url(
        token_url,
        allow_test_provider_host=allow_test_provider_host,
        resolve_dns=True,
    )
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout_seconds), follow_redirects=False) as client:
            resp = client.post(
                validated,
                data=form_data,
                headers={"Accept": "application/json"},
            )
    except httpx.TimeoutException as exc:
        raise RCHError(
            status_code=504,
            error_category="timeout",
            code="oauth_token_timeout",
            message="Timed out contacting OAuth token endpoint.",
        ) from exc
    except httpx.HTTPError as exc:
        raise RCHError(
            status_code=502,
            error_category="authentication_error",
            code="oauth_token_network_error",
            message=f"Network error contacting OAuth token endpoint: {exc}",
        ) from exc

    if resp.status_code >= 400:
        raise RCHError(
            status_code=502,
            error_category="authentication_error",
            code=f"oauth_token_http_{resp.status_code}",
            message=f"OAuth token endpoint rejected request with HTTP {resp.status_code}.",
            remediation="Verify OAuth client credentials, scopes, and token URL.",
            details={"upstream_status": resp.status_code, "upstream_body": resp.text[:300]},
        )

    try:
        data = resp.json()
    except Exception as exc:
        raise RCHError(
            status_code=502,
            error_category="malformed_response",
            code="oauth_token_invalid_json",
            message="OAuth token endpoint returned malformed JSON.",
        ) from exc

    if not isinstance(data, dict) or not data.get("access_token"):
        raise RCHError(
            status_code=502,
            error_category="authentication_error",
            code="oauth_missing_access_token",
            message="OAuth token response did not include an access_token.",
        )
    return data


def store_or_rotate_credentials(
    db: Session,
    ctx: TenantContext,
    connection_id: uuid.UUID,
    payload: StoreCredentialRequest,
) -> CredentialSummaryResponse:
    conn = _get_connection(db, ctx.organization_id, connection_id)
    manifest = db.get(ConnectorManifest, conn.connector_manifest_id)
    explicit_adapter = (
        get_provider_adapter(manifest.connector_key) if manifest is not None else None
    )
    method = conn.auth_method

    if explicit_adapter is not None and method in ("api_key", "bearer_token", "basic"):
        cred_check = explicit_adapter.validate_credentials(
            auth_method=method,
            credential_payload=payload.model_dump(exclude_none=True),
            extra_config=conn.extra_config,
        )
        if not cred_check.valid:
            raise RCHError(
                status_code=400,
                error_category="validation_error",
                code="adapter_credentials_invalid",
                message="; ".join(cred_check.errors),
                details={
                    "adapter_key": explicit_adapter.adapter_key(),
                    "errors": cred_check.errors,
                },
            )

    secret_dict: dict[str, Any] = {}
    safe_meta: dict[str, Any] = {}
    expires_at: datetime | None = None
    last_refreshed: datetime | None = None

    if method == "api_key":
        if not payload.api_key:
            raise RCHError(
                status_code=400,
                error_category="validation_error",
                code="missing_api_key",
                message="api_key is required for api_key authentication.",
            )
        secret_dict = {"api_key": payload.api_key}
        if payload.api_secret or payload.password:
            secret_dict["api_secret"] = payload.api_secret or payload.password
        if payload.username:
            secret_dict["username"] = payload.username
        safe_meta = {
            "api_key_in": payload.api_key_in,
            "api_key_header": payload.api_key_header,
            "api_key_query_param": payload.api_key_query_param or "api_key",
            "has_api_secret": bool(payload.api_secret or payload.password),
            "username": payload.username,
        }
    elif method == "bearer_token":
        if not payload.bearer_token:
            raise RCHError(
                status_code=400,
                error_category="validation_error",
                code="missing_bearer_token",
                message="bearer_token is required for bearer_token authentication.",
            )
        secret_dict = {"bearer_token": payload.bearer_token}
    elif method == "basic":
        if not payload.username or not payload.password:
            raise RCHError(
                status_code=400,
                error_category="validation_error",
                code="missing_basic_credentials",
                message="username and password are required for basic authentication.",
            )
        secret_dict = {"username": payload.username, "password": payload.password}
        safe_meta = {"username": payload.username}
    elif method == "oauth2_client_credentials":
        if not payload.client_id or not payload.client_secret or not payload.token_url:
            raise RCHError(
                status_code=400,
                error_category="validation_error",
                code="missing_oauth_client_credentials",
                message="client_id, client_secret, and token_url (from actual provider docs) are required.",
            )
        validate_outbound_url(
            payload.token_url,
            allow_test_provider_host=conn.is_test_provider,
            resolve_dns=True,
        )
        secret_dict = {
            "client_id": payload.client_id,
            "client_secret": payload.client_secret,
            "token_url": payload.token_url,
            "revoke_url": payload.revoke_url,
        }
        safe_meta = {
            "client_id": payload.client_id,
            "token_url": payload.token_url,
            "revoke_url": payload.revoke_url,
        }
        if payload.acquire_token_immediately:
            token_data = _exchange_oauth_token(
                token_url=payload.token_url,
                form_data={
                    "grant_type": "client_credentials",
                    "client_id": payload.client_id,
                    "client_secret": payload.client_secret,
                    "scope": " ".join(payload.scopes) if payload.scopes else "read:all",
                },
                allow_test_provider_host=conn.is_test_provider,
                timeout_seconds=conn.timeout_seconds,
            )
            secret_dict["access_token"] = token_data["access_token"]
            expires_in = int(token_data.get("expires_in", 3600))
            expires_at = utcnow() + timedelta(seconds=expires_in)
            last_refreshed = utcnow()
    else:
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="use_oauth_pkce_flow",
            message=f"For auth method '{method}', use the OAuth 2.0 PKCE authorize/callback endpoints.",
        )

    key_ver, ciphertext = encrypt_secret_dict(secret_dict)
    _mark_previous_rotated(db, conn.id)
    cred = ConnectionCredential(
        organization_id=ctx.organization_id,
        connection_id=conn.id,
        version=_next_credential_version(db, conn.id),
        status="active",
        auth_method=method,
        encryption_key_version=key_ver,
        encrypted_payload=ciphertext,
        scopes=payload.scopes,
        token_expires_at=expires_at,
        last_refreshed_at=last_refreshed,
        metadata_safe=safe_meta,
    )
    db.add(cred)
    if conn.status == "revoked":
        conn.status = "active"
    db.flush()

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=conn.id,
        operation="auth_manager.credential.store",
        result="success",
        message=f"Stored encrypted credentials v{cred.version} ({method}).",
        details={
            "credential_id": str(cred.id),
            "version": cred.version,
            "auth_method": method,
            "scopes": payload.scopes,
            "encryption_key_version": key_ver,
        },
    )
    db.commit()
    db.refresh(cred)
    return _to_summary(cred)


def start_oauth_pkce(
    db: Session,
    ctx: TenantContext,
    connection_id: uuid.UUID,
    payload: OAuthStartRequest,
) -> OAuthStartResponse:
    conn = _get_connection(db, ctx.organization_id, connection_id)
    if conn.auth_method != "oauth2_auth_code_pkce":
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="connection_not_oauth_pkce",
            message="Connection auth_method is not 'oauth2_auth_code_pkce'.",
        )

    validate_outbound_url(
        payload.authorize_url,
        allow_test_provider_host=conn.is_test_provider,
        resolve_dns=True,
    )
    validate_outbound_url(
        payload.token_url,
        allow_test_provider_host=conn.is_test_provider,
        resolve_dns=True,
    )
    if payload.revoke_url:
        validate_outbound_url(
            payload.revoke_url,
            allow_test_provider_host=conn.is_test_provider,
            resolve_dns=True,
        )

    state_token = secrets.token_urlsafe(32)
    code_verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")

    pkce_secrets = {
        "code_verifier": code_verifier,
        "client_id": payload.client_id,
        "client_secret": payload.client_secret,
        "token_url": payload.token_url,
        "authorize_url": payload.authorize_url,
        "revoke_url": payload.revoke_url,
    }
    key_ver, encrypted_pkce = encrypt_secret_dict(pkce_secrets)
    expires_at = utcnow() + timedelta(minutes=10)

    state_row = OAuthAuthState(
        organization_id=ctx.organization_id,
        connection_id=conn.id,
        state_token=state_token,
        encryption_key_version=key_ver,
        encrypted_pkce_payload=encrypted_pkce,
        redirect_uri=payload.redirect_uri,
        scopes=payload.scopes,
        expires_at=expires_at,
    )
    db.add(state_row)

    query = urlencode(
        {
            "response_type": "code",
            "client_id": payload.client_id,
            "redirect_uri": payload.redirect_uri,
            "scope": " ".join(payload.scopes),
            "state": state_token,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
    )
    sep = "&" if "?" in payload.authorize_url else "?"
    auth_url = f"{payload.authorize_url}{sep}{query}"

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=conn.id,
        operation="auth_manager.oauth.start",
        result="success",
        message="Initiated OAuth 2.0 Authorization Code + PKCE flow.",
        details={"scopes": payload.scopes, "redirect_uri": payload.redirect_uri},
    )
    db.commit()

    return OAuthStartResponse(
        authorization_url=auth_url,
        state=state_token,
        code_challenge_method="S256",
        expires_at=expires_at,
    )


def complete_oauth_pkce_callback(
    db: Session,
    ctx: TenantContext,
    connection_id: uuid.UUID,
    payload: OAuthCallbackRequest,
) -> CredentialSummaryResponse:
    conn = _get_connection(db, ctx.organization_id, connection_id)

    state_row = db.execute(
        select(OAuthAuthState).where(
            OAuthAuthState.state_token == payload.state,
            OAuthAuthState.connection_id == conn.id,
            OAuthAuthState.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if state_row is None:
        record_audit_event(
            db,
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            connection_id=conn.id,
            operation="auth_manager.oauth.callback",
            result="failure",
            error_category="authentication_error",
            message="OAuth CSRF state validation failed (unknown or cross-tenant state).",
        )
        db.commit()
        raise RCHError(
            status_code=400,
            error_category="authentication_error",
            code="invalid_oauth_state",
            message="OAuth state parameter is invalid or does not belong to this connection/organization.",
        )

    if state_row.consumed_at is not None or state_row.expires_at <= utcnow():
        raise RCHError(
            status_code=400,
            error_category="authentication_error",
            code="expired_or_reused_oauth_state",
            message="OAuth state has expired or was already consumed.",
        )

    pkce_data = decrypt_secret_dict(
        state_row.encrypted_pkce_payload, key_version=state_row.encryption_key_version
    )
    form_data: dict[str, str] = {
        "grant_type": "authorization_code",
        "client_id": pkce_data["client_id"],
        "code": payload.code,
        "redirect_uri": state_row.redirect_uri,
        "code_verifier": pkce_data["code_verifier"],
    }
    if pkce_data.get("client_secret"):
        form_data["client_secret"] = pkce_data["client_secret"]

    token_data = _exchange_oauth_token(
        token_url=pkce_data["token_url"],
        form_data=form_data,
        allow_test_provider_host=conn.is_test_provider,
        timeout_seconds=conn.timeout_seconds,
    )

    state_row.consumed_at = utcnow()
    expires_in = int(token_data.get("expires_in", 3600))
    expires_at = utcnow() + timedelta(seconds=expires_in)

    secret_dict = {
        "client_id": pkce_data["client_id"],
        "client_secret": pkce_data.get("client_secret"),
        "token_url": pkce_data["token_url"],
        "authorize_url": pkce_data.get("authorize_url"),
        "revoke_url": pkce_data.get("revoke_url"),
        "access_token": token_data["access_token"],
        "refresh_token": token_data.get("refresh_token"),
    }
    key_ver, ciphertext = encrypt_secret_dict(secret_dict)
    _mark_previous_rotated(db, conn.id)

    cred = ConnectionCredential(
        organization_id=ctx.organization_id,
        connection_id=conn.id,
        version=_next_credential_version(db, conn.id),
        status="active",
        auth_method="oauth2_auth_code_pkce",
        encryption_key_version=key_ver,
        encrypted_payload=ciphertext,
        scopes=state_row.scopes,
        token_expires_at=expires_at,
        last_refreshed_at=utcnow(),
        metadata_safe={
            "client_id": pkce_data["client_id"],
            "token_url": pkce_data["token_url"],
            "revoke_url": pkce_data.get("revoke_url"),
            "has_refresh_token": bool(token_data.get("refresh_token")),
        },
    )
    db.add(cred)
    if conn.status in ("draft", "revoked", "error"):
        conn.status = "active"
    db.flush()

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=conn.id,
        operation="auth_manager.oauth.callback",
        result="success",
        message=f"Completed OAuth 2.0 PKCE token exchange (credential v{cred.version}).",
        details={
            "credential_id": str(cred.id),
            "version": cred.version,
            "scopes": state_row.scopes,
            "has_refresh_token": bool(token_data.get("refresh_token")),
        },
    )
    db.commit()
    db.refresh(cred)
    return _to_summary(cred)


def refresh_credentials(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    actor_user_id: uuid.UUID | None = None,
) -> CredentialSummaryResponse:
    conn = _get_connection(db, organization_id, connection_id)
    cred = db.execute(
        select(ConnectionCredential).where(
            ConnectionCredential.organization_id == organization_id,
            ConnectionCredential.connection_id == conn.id,
            ConnectionCredential.status == "active",
        )
    ).scalar_one_or_none()
    if cred is None:
        raise RCHError(
            status_code=400,
            error_category="authentication_error",
            code="no_active_credentials",
            message="No active credentials exist for this connection.",
        )

    secrets_dict = decrypt_secret_dict(
        cred.encrypted_payload, key_version=cred.encryption_key_version
    )

    if cred.auth_method == "oauth2_auth_code_pkce":
        if not secrets_dict.get("refresh_token") or not secrets_dict.get("token_url"):
            raise RCHError(
                status_code=400,
                error_category="authentication_error",
                code="refresh_token_unavailable",
                message="Active OAuth credential does not have a refresh token; reconnect required.",
            )
        form = {
            "grant_type": "refresh_token",
            "client_id": secrets_dict["client_id"],
            "refresh_token": secrets_dict["refresh_token"],
        }
        if secrets_dict.get("client_secret"):
            form["client_secret"] = secrets_dict["client_secret"]
        token_data = _exchange_oauth_token(
            token_url=secrets_dict["token_url"],
            form_data=form,
            allow_test_provider_host=conn.is_test_provider,
            timeout_seconds=conn.timeout_seconds,
        )
        new_secrets = dict(secrets_dict)
        new_secrets["access_token"] = token_data["access_token"]
        if token_data.get("refresh_token"):
            new_secrets["refresh_token"] = token_data["refresh_token"]
    elif cred.auth_method == "oauth2_client_credentials":
        token_data = _exchange_oauth_token(
            token_url=secrets_dict["token_url"],
            form_data={
                "grant_type": "client_credentials",
                "client_id": secrets_dict["client_id"],
                "client_secret": secrets_dict["client_secret"],
                "scope": " ".join(cred.scopes) if cred.scopes else "read:all",
            },
            allow_test_provider_host=conn.is_test_provider,
            timeout_seconds=conn.timeout_seconds,
        )
        new_secrets = dict(secrets_dict)
        new_secrets["access_token"] = token_data["access_token"]
    else:
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="refresh_not_applicable",
            message=f"Token refresh is not supported for auth method '{cred.auth_method}'. Rotate credentials instead.",
        )

    expires_in = int(token_data.get("expires_in", 3600))
    new_expires_at = utcnow() + timedelta(seconds=expires_in)
    key_ver, new_ciphertext = encrypt_secret_dict(new_secrets)

    cred.status = "rotated"
    new_cred = ConnectionCredential(
        organization_id=organization_id,
        connection_id=conn.id,
        version=_next_credential_version(db, conn.id),
        status="active",
        auth_method=cred.auth_method,
        encryption_key_version=key_ver,
        encrypted_payload=new_ciphertext,
        scopes=cred.scopes,
        token_expires_at=new_expires_at,
        last_refreshed_at=utcnow(),
        metadata_safe={
            **cred.metadata_safe,
            "rotated_refresh_token": bool(
                token_data.get("refresh_token")
                and token_data.get("refresh_token") != secrets_dict.get("refresh_token")
            ),
        },
    )
    db.add(new_cred)
    db.flush()

    record_audit_event(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        connection_id=conn.id,
        operation="auth_manager.credential.refresh",
        result="success",
        message=f"Refreshed credentials -> v{new_cred.version}.",
        details={
            "previous_version": cred.version,
            "new_version": new_cred.version,
            "rotated_refresh_token": new_cred.metadata_safe.get("rotated_refresh_token", False),
        },
    )
    db.commit()
    db.refresh(new_cred)
    return _to_summary(new_cred)


def revoke_credentials(
    db: Session,
    ctx: TenantContext,
    connection_id: uuid.UUID,
) -> CredentialSummaryResponse:
    conn = _get_connection(db, ctx.organization_id, connection_id)
    cred = db.execute(
        select(ConnectionCredential).where(
            ConnectionCredential.organization_id == ctx.organization_id,
            ConnectionCredential.connection_id == conn.id,
            ConnectionCredential.status == "active",
        )
    ).scalar_one_or_none()
    if cred is None:
        raise NotFoundError("ActiveConnectionCredential", connection_id)

    secrets_dict = decrypt_secret_dict(
        cred.encrypted_payload, key_version=cred.encryption_key_version
    )
    remote_revoked = False
    revoke_url = secrets_dict.get("revoke_url")
    token_to_revoke = secrets_dict.get("refresh_token") or secrets_dict.get("access_token")
    if revoke_url and token_to_revoke:
        try:
            validated = validate_outbound_url(
                revoke_url,
                allow_test_provider_host=conn.is_test_provider,
                resolve_dns=True,
            )
            with httpx.Client(timeout=httpx.Timeout(10.0), follow_redirects=False) as client:
                r = client.post(validated, data={"token": token_to_revoke})
                remote_revoked = r.status_code < 400
        except Exception:
            remote_revoked = False

    cred.status = "revoked"
    cred.revoked_at = utcnow()
    conn.status = "revoked"
    conn.health_status = "revoked"

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=conn.id,
        operation="auth_manager.credential.revoke",
        result="success",
        message=f"Revoked credential v{cred.version} (remote_revoked={remote_revoked}).",
        details={"credential_id": str(cred.id), "remote_revoked": remote_revoked},
    )
    db.commit()
    db.refresh(cred)
    return _to_summary(cred)


def list_credentials(
    db: Session, ctx: TenantContext, connection_id: uuid.UUID
) -> list[CredentialSummaryResponse]:
    _get_connection(db, ctx.organization_id, connection_id)
    rows = (
        db.execute(
            select(ConnectionCredential)
            .where(
                ConnectionCredential.organization_id == ctx.organization_id,
                ConnectionCredential.connection_id == connection_id,
            )
            .order_by(ConnectionCredential.version.desc())
        )
        .scalars()
        .all()
    )
    return [_to_summary(r) for r in rows]


def resolve_auth_material(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    actor_user_id: uuid.UUID | None = None,
    auto_refresh: bool = True,
) -> tuple[dict[str, str], dict[str, str]]:
    """Decrypt active credentials (auto-refreshing expired OAuth tokens) into (headers, query_params)."""
    cred = db.execute(
        select(ConnectionCredential).where(
            ConnectionCredential.organization_id == organization_id,
            ConnectionCredential.connection_id == connection_id,
            ConnectionCredential.status == "active",
        )
    ).scalar_one_or_none()
    if cred is None:
        return {}, {}

    now = utcnow()
    if (
        cred.token_expires_at is not None
        and cred.token_expires_at <= now + timedelta(seconds=TOKEN_EXPIRY_SKEW_SECONDS)
    ):
        if auto_refresh and cred.auth_method in ("oauth2_auth_code_pkce", "oauth2_client_credentials"):
            refresh_credentials(
                db,
                organization_id=organization_id,
                connection_id=connection_id,
                actor_user_id=actor_user_id,
            )
            cred = db.execute(
                select(ConnectionCredential).where(
                    ConnectionCredential.organization_id == organization_id,
                    ConnectionCredential.connection_id == connection_id,
                    ConnectionCredential.status == "active",
                )
            ).scalar_one()
        else:
            cred.status = "expired"
            db.commit()
            raise RCHError(
                status_code=401,
                error_category="authentication_error",
                code="credential_token_expired",
                message="Connection access token has expired and could not be refreshed.",
                remediation="Refresh or reconnect the integration credentials.",
            )

    secrets_dict = decrypt_secret_dict(
        cred.encrypted_payload, key_version=cred.encryption_key_version
    )
    conn = db.get(IntegrationConnection, connection_id)
    manifest = db.get(ConnectorManifest, conn.connector_manifest_id) if conn is not None else None
    adapter = (
        resolve_adapter_for_connector_key(manifest.connector_key)
        if manifest is not None
        else resolve_adapter_for_connector_key("generic-rest")
    )
    return adapter.build_auth_headers_and_query(
        auth_method=cred.auth_method,
        secrets_dict=secrets_dict,
        metadata_safe=cred.metadata_safe,
        extra_config=conn.extra_config if conn is not None else {},
    )


def run_connection_health_check(
    db: Session,
    ctx: TenantContext,
    connection_id: uuid.UUID,
    payload: HealthCheckRequest,
) -> HealthCheckResponse:
    conn = _get_connection(db, ctx.organization_id, connection_id)
    checked_at = utcnow()
    try:
        auth_headers, auth_query = resolve_auth_material(
            db,
            organization_id=ctx.organization_id,
            connection_id=conn.id,
            actor_user_id=ctx.user_id,
            auto_refresh=True,
        )
        probe_path = payload.probe_path or (conn.extra_config or {}).get("health_check_path")
        probe_method = (
            payload.probe_method
            or (conn.extra_config or {}).get("health_check_method")
            or "GET"
        ).upper()
        if probe_method not in {"GET", "HEAD", "POST"}:
            probe_method = "GET"
        if not probe_path:
            active_def = db.execute(
                select(IntegrationDefinition).where(
                    IntegrationDefinition.organization_id == ctx.organization_id,
                    IntegrationDefinition.connection_id == conn.id,
                    IntegrationDefinition.status == "active",
                )
            ).scalar_one_or_none()
            if active_def and active_def.resources:
                if payload.resource_name:
                    res = next(
                        (r for r in active_def.resources if r.get("name") == payload.resource_name),
                        None,
                    )
                else:
                    res = next((r for r in active_def.resources if r.get("method") == "GET"), None)
                if res:
                    probe_path = str(res["path"])
        manifest = db.get(ConnectorManifest, conn.connector_manifest_id)
        adapter = (
            resolve_adapter_for_connector_key(manifest.connector_key)
            if manifest is not None
            else resolve_adapter_for_connector_key("generic-rest")
        )
        if adapter.adapter_key() == "odoo-ims":
            healthy, http_status, err_cat, msg = adapter.execute_health_check(  # type: ignore[attr-defined]
                base_url=conn.base_url,
                auth_headers=auth_headers,
                extra_config=conn.extra_config,
                timeout_seconds=float(conn.timeout_seconds),
                allow_test_provider_host=conn.is_test_provider,
            )
            err_msg = None if healthy else msg
            conn.health_status = "healthy" if healthy else "unhealthy"
            conn.last_health_check_at = checked_at
            conn.last_error_message = err_msg
            if healthy and conn.status == "error":
                conn.status = "active"
            elif not healthy:
                conn.status = "error"
            record_audit_event(
                db,
                organization_id=ctx.organization_id,
                actor_user_id=ctx.user_id,
                connection_id=conn.id,
                operation="auth_manager.connection.health_check",
                result="success" if healthy else "failure",
                error_category=err_cat,
                message=f"Odoo JSON-RPC health check: {msg}",
                details={"probe_path": "/jsonrpc", "http_status": http_status},
            )
            db.commit()
            is_https = conn.base_url.lower().startswith("https://")
            odoo_checks = {
                "dns_resolution": HealthCheckItem(status="passed", detail="Hostname resolved"),
                "network_connection": HealthCheckItem(
                    status="passed" if http_status is not None else "failed",
                    detail=f"HTTP {http_status}" if http_status is not None else msg,
                ),
                "tls_verification": HealthCheckItem(
                    status="not_applicable" if not is_https else ("passed" if http_status is not None else "failed"),
                    detail="HTTP local/test transport" if not is_https else ("TLS handshake verified" if http_status is not None else msg),
                ),
                "authentication": HealthCheckItem(
                    status="passed" if healthy else ("failed" if http_status is not None else "not_tested"),
                    detail=msg,
                ),
                "capabilities": HealthCheckItem(
                    status="passed" if healthy else "not_tested",
                    detail="Odoo JSON-RPC models reachable" if healthy else "Requires valid authentication",
                ),
            }
            return HealthCheckResponse(
                connection_id=conn.id,
                healthy=healthy,
                health_status=conn.health_status,
                http_status=http_status,
                error_category=err_cat,
                message=msg,
                checked_at=checked_at,
                checks=odoo_checks,
            )
        if not probe_path:
            probe_path = adapter.resolve_health_probe_path()
        target_url = urljoin(conn.base_url.rstrip("/") + "/", probe_path.lstrip("/"))
        validated = validate_outbound_url(
            target_url,
            allow_test_provider_host=conn.is_test_provider,
            resolve_dns=True,
        )
        is_https = validated.lower().startswith("https://")
        with httpx.Client(
            timeout=httpx.Timeout(float(conn.timeout_seconds)),
            follow_redirects=False,
        ) as client:
            if probe_method == "HEAD":
                resp = client.head(validated, headers=auth_headers, params=auth_query)
            elif probe_method == "POST":
                resp = client.post(validated, headers=auth_headers, params=auth_query)
            else:
                resp = client.get(validated, headers=auth_headers, params=auth_query)

        healthy = 200 <= resp.status_code < 300
        err_cat: str | None = None
        err_msg: str | None = None
        if not healthy:
            norm = adapter.normalize_error(
                status_code=resp.status_code,
                body_text=resp.text[:500] if resp.text else "",
                headers={k: v for k, v in resp.headers.items()},
            )
            err_cat = norm.error_category
            err_msg = norm.message

        conn.health_status = "healthy" if healthy else "unhealthy"
        conn.last_health_check_at = checked_at
        conn.last_error_message = None if healthy else err_msg
        if healthy and conn.status == "error":
            conn.status = "active"
        elif not healthy:
            conn.status = "error"

        record_audit_event(
            db,
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            connection_id=conn.id,
            operation="auth_manager.connection.health_check",
            result="success" if healthy else "failure",
            error_category=err_cat,
            message=f"Health probe {probe_path} returned HTTP {resp.status_code}.",
            details={"probe_path": probe_path, "http_status": resp.status_code},
        )
        db.commit()
        from app.modules.telegram.service import notify_tenant_event

        notify_tenant_event(
            db,
            organization_id=ctx.organization_id,
            category="connection_events",
            title="Connection Healthy" if healthy else "Connection Health Check Failed",
            message=f"Connection '{conn.name}' ({conn.id}) status: {conn.health_status} (HTTP {resp.status_code}).",
        )
        db.commit()
        auth_failed = resp.status_code in {401, 403} or err_cat in {"authentication_error", "authorization_error"}
        is_no_auth = conn.auth_method == "none"
        checks = {
            "dns_resolution": HealthCheckItem(status="passed", detail="Outbound hostname resolved"),
            "network_connection": HealthCheckItem(
                status="passed",
                detail=f"{probe_method} {probe_path} connected (HTTP {resp.status_code})",
            ),
            "tls_verification": HealthCheckItem(
                status="passed" if is_https else "not_applicable",
                detail="TLS certificate verified" if is_https else "HTTP local/test transport",
            ),
            "authentication": HealthCheckItem(
                status="not_applicable"
                if (is_no_auth and not auth_failed)
                else ("passed" if healthy else ("failed" if auth_failed else "not_tested")),
                detail="No authentication configured (public API)"
                if (is_no_auth and not auth_failed)
                else ("Credentials accepted" if healthy else (err_msg or f"HTTP {resp.status_code}")),
            ),
            "capabilities": HealthCheckItem(
                status="passed" if healthy else ("not_tested" if auth_failed else "failed"),
                detail=f"{probe_method} {probe_path} returned HTTP {resp.status_code}"
                if healthy
                else (err_msg or f"Endpoint {probe_method} {probe_path} returned HTTP {resp.status_code}"),
            ),
        }
        return HealthCheckResponse(
            connection_id=conn.id,
            healthy=healthy,
            health_status=conn.health_status,
            http_status=resp.status_code,
            error_category=err_cat,
            message="Connected" if healthy else (err_msg or f"Probe {probe_path} returned HTTP {resp.status_code}."),
            checked_at=checked_at,
            checks=checks,
        )
    except RCHError as exc:
        conn.health_status = "unhealthy"
        conn.last_health_check_at = checked_at
        conn.last_error_message = exc.message
        conn.status = "error"
        record_audit_event(
            db,
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            connection_id=conn.id,
            operation="auth_manager.connection.health_check",
            result="failure",
            error_category=exc.error_category,
            message=exc.message,
        )
        db.commit()
        from app.modules.telegram.service import notify_tenant_event

        notify_tenant_event(
            db,
            organization_id=ctx.organization_id,
            category="connection_events",
            title="Connection Health Check Failed",
            message=f"Connection '{conn.name}' ({conn.id}) status: unhealthy ({exc.message}).",
        )
        db.commit()
        is_dns_or_ssrf = exc.error_category == "ssrf_blocked" or "DNS" in exc.message or "Placeholder" in exc.message
        is_auth_err = exc.error_category in {"authentication_error", "authorization_error"}
        err_checks = {
            "dns_resolution": HealthCheckItem(
                status="failed" if is_dns_or_ssrf else "not_tested",
                detail=exc.message if is_dns_or_ssrf else "Not reached due to prior error",
            ),
            "network_connection": HealthCheckItem(status="not_tested", detail="Blocked before network request"),
            "tls_verification": HealthCheckItem(
                status="not_applicable" if not conn.base_url.lower().startswith("https://") else "not_tested",
                detail="Not reached",
            ),
            "authentication": HealthCheckItem(
                status="failed" if is_auth_err else "not_tested",
                detail=exc.message if is_auth_err else "Not reached",
            ),
            "capabilities": HealthCheckItem(status="not_tested", detail="Not reached"),
        }
        return HealthCheckResponse(
            connection_id=conn.id,
            healthy=False,
            health_status="unhealthy",
            error_category=exc.error_category,
            message=exc.message,
            checked_at=checked_at,
            checks=err_checks,
        )
    except httpx.TimeoutException as exc:
        msg = f"Connection timed out after {conn.timeout_seconds}s while reaching provider."
        conn.health_status = "unhealthy"
        conn.last_health_check_at = checked_at
        conn.last_error_message = msg
        conn.status = "error"
        db.commit()
        return HealthCheckResponse(
            connection_id=conn.id,
            healthy=False,
            health_status="unhealthy",
            error_category="timeout_error",
            message=msg,
            checked_at=checked_at,
            checks={
                "dns_resolution": HealthCheckItem(status="passed", detail="Hostname resolved"),
                "network_connection": HealthCheckItem(status="failed", detail=msg),
                "tls_verification": HealthCheckItem(
                    status="not_applicable" if not conn.base_url.lower().startswith("https://") else "not_tested",
                    detail="Connection timed out",
                ),
                "authentication": HealthCheckItem(status="not_tested", detail="Connection timed out"),
                "capabilities": HealthCheckItem(status="not_tested", detail="Connection timed out"),
            },
        )
    except Exception as exc:
        err_text = str(exc)
        is_tls = any(k in err_text.lower() for k in ("ssl", "tls", "certificate", "handshake"))
        msg = f"TLS verification failed: {err_text}" if is_tls else f"Health check failed: {err_text}"
        conn.health_status = "unhealthy"
        conn.last_health_check_at = checked_at
        conn.last_error_message = msg
        conn.status = "error"
        db.commit()
        from app.modules.telegram.service import notify_tenant_event

        notify_tenant_event(
            db,
            organization_id=ctx.organization_id,
            category="connection_events",
            title="Connection Health Check Failed",
            message=f"Connection '{conn.name}' ({conn.id}) status: unhealthy ({msg}).",
        )
        db.commit()
        return HealthCheckResponse(
            connection_id=conn.id,
            healthy=False,
            health_status="unhealthy",
            error_category="tls_error" if is_tls else "network_error",
            message=msg,
            checked_at=checked_at,
            checks={
                "dns_resolution": HealthCheckItem(status="passed", detail="Hostname resolved"),
                "network_connection": HealthCheckItem(
                    status="passed" if is_tls else "failed",
                    detail="TCP connected; TLS handshake failed" if is_tls else err_text,
                ),
                "tls_verification": HealthCheckItem(
                    status="failed" if is_tls else ("not_applicable" if not conn.base_url.lower().startswith("https://") else "not_tested"),
                    detail=err_text if is_tls else "Network connection failed",
                ),
                "authentication": HealthCheckItem(status="not_tested", detail="Connection did not complete"),
                "capabilities": HealthCheckItem(status="not_tested", detail="Connection did not complete"),
            },
        )
