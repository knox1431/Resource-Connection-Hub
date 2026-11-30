from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class StoreCredentialRequest(BaseModel):
    """Store or rotate encrypted credentials for a connection. Secrets are NEVER returned."""

    # API key (and optional api_secret / username for providers like ERPNext or Odoo)
    api_key: str | None = None
    api_secret: str | None = None
    api_key_header: str = "X-API-Key"
    api_key_in: str = Field(default="header", pattern=r"^(header|query)$")
    api_key_query_param: str | None = None

    # Bearer token
    bearer_token: str | None = None

    # Basic auth
    username: str | None = None
    password: str | None = None

    # OAuth 2.0 (Client Credentials or Auth Code + PKCE config)
    client_id: str | None = None
    client_secret: str | None = None
    authorize_url: str | None = None
    token_url: str | None = None
    revoke_url: str | None = None
    redirect_uri: str | None = None
    scopes: list[str] = Field(default_factory=list)
    acquire_token_immediately: bool = True


class CredentialSummaryResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    connection_id: uuid.UUID
    version: int
    status: str
    auth_method: str
    encryption_key_version: str
    scopes: list[str]
    token_expires_at: datetime | None
    last_refreshed_at: datetime | None
    revoked_at: datetime | None
    metadata_safe: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class OAuthStartRequest(BaseModel):
    authorize_url: str = Field(min_length=8, max_length=1024)
    token_url: str = Field(min_length=8, max_length=1024)
    revoke_url: str | None = None
    client_id: str = Field(min_length=1, max_length=256)
    client_secret: str | None = None
    redirect_uri: str = Field(min_length=8, max_length=1024)
    scopes: list[str] = Field(min_length=1)


class OAuthStartResponse(BaseModel):
    authorization_url: str
    state: str
    code_challenge_method: str = "S256"
    expires_at: datetime


class OAuthCallbackRequest(BaseModel):
    code: str = Field(min_length=1, max_length=1024)
    state: str = Field(min_length=8, max_length=256)


class HealthCheckRequest(BaseModel):
    resource_name: str | None = None
    probe_path: str | None = None
    probe_method: str | None = Field(default=None, pattern=r"^(GET|HEAD|POST)$")


class HealthCheckItem(BaseModel):
    status: str  # passed | failed | pending | not_applicable | not_tested
    detail: str | None = None


class HealthCheckResponse(BaseModel):
    connection_id: uuid.UUID
    healthy: bool
    health_status: str
    http_status: int | None = None
    error_category: str | None = None
    message: str
    checked_at: datetime
    checks: dict[str, HealthCheckItem] = Field(default_factory=dict)
