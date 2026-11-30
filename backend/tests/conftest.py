from __future__ import annotations

import importlib.util
import os
import socket
import threading
import time
import uuid
from collections.abc import Generator

import httpx
import pytest
import uvicorn
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.core.config import get_settings
from app.core.database import Base, get_engine, reset_engine
from app.main import create_app


def _ensure_test_database(test_db_url: str) -> None:
    """Create the PostgreSQL test database if it does not already exist."""
    base_url, db_name = test_db_url.rsplit("/", 1)
    admin_url = f"{base_url}/postgres"
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with admin_engine.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": db_name}
            ).scalar()
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{db_name}"'))
    finally:
        admin_engine.dispose()


@pytest.fixture(scope="session")
def test_db_url() -> str:
    url = os.environ.get(
        "TEST_DATABASE_URL",
        "postgresql+psycopg://rch:rch_dev_password_change_me@localhost:5432/rch_test",
    )
    os.environ["DATABASE_URL"] = url
    os.environ["RCH_ENV"] = "test"
    os.environ["RCH_SYNC_INLINE_IN_TESTS"] = "true"
    os.environ["RCH_ALLOW_LOOPBACK_TEST_PROVIDER"] = "true"
    os.environ["RCH_ALLOWED_TEST_HOSTS"] = "127.0.0.1,localhost,test-provider"
    get_settings.cache_clear()
    reset_engine()
    _ensure_test_database(url)

    alembic_cfg = Config(os.path.join(os.path.dirname(__file__), "..", "alembic.ini"))
    alembic_cfg.set_main_option(
        "script_location", os.path.join(os.path.dirname(__file__), "..", "alembic")
    )
    alembic_cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(alembic_cfg, "head")
    return url


@pytest.fixture(autouse=True)
def clean_database(test_db_url: str) -> Generator[None, None, None]:
    engine = get_engine()
    table_names = [table.name for table in reversed(Base.metadata.sorted_tables)]
    if table_names:
        with engine.begin() as conn:
            conn.execute(
                text(f"TRUNCATE TABLE {', '.join(table_names)} RESTART IDENTITY CASCADE")
            )
    yield


@pytest.fixture()
def client(test_db_url: str) -> Generator[TestClient, None, None]:
    app = create_app()
    with TestClient(app) as tc:
        yield tc


@pytest.fixture(scope="session")
def _test_provider_server() -> Generator[str, None, None]:
    """Start the Generic Local Test Provider on a real ephemeral local port."""
    test_provider_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "test_provider", "app.py")
    )
    spec = importlib.util.spec_from_file_location("rch_test_provider_app", test_provider_path)
    assert spec is not None and spec.loader is not None
    test_provider_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(test_provider_module)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    config = uvicorn.Config(
        test_provider_module.app,
        host="127.0.0.1",
        port=port,
        log_level="error",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 10.0
    while time.time() < deadline:
        try:
            r = httpx.get(f"{base_url}/health", timeout=1.0)
            if r.status_code == 200:
                break
        except Exception:
            time.sleep(0.1)
    else:
        raise RuntimeError("Generic Local Test Provider failed to start")

    yield base_url
    server.should_exit = True
    thread.join(timeout=3)


@pytest.fixture()
def test_provider_url(_test_provider_server: str) -> str:
    httpx.post(f"{_test_provider_server}/__test__/reset", timeout=5.0)
    return _test_provider_server


def register_tenant(
    client: TestClient,
    *,
    email: str | None = None,
    password: str = "StrongPass123!",
    org_name: str = "Alpha Logistics",
    org_slug: str | None = None,
) -> dict:
    suffix = uuid.uuid4().hex[:8]
    resp = client.post(
        "/api/v1/auth/register",
        json={
            "email": email or f"owner-{suffix}@example.com",
            "full_name": "Tenant Owner",
            "password": password,
            "organization_name": org_name,
            "organization_slug": org_slug or f"org-{suffix}",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def auth_headers(token: str, org_id: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {token}"}
    if org_id:
        headers["X-Organization-ID"] = org_id
    return headers


def ensure_test_field_mapping(
    db: Any,
    *,
    organization_id: Any,
    connection_id: Any,
    external_resource: str,
    canonical_entity_type: str,
    rules: list[dict[str, Any]] | None = None,
) -> Any:
    """Create or return an active FieldMapping for sync tests (no raw fallback)."""
    import uuid as _uuid
    from sqlalchemy import select as _select
    from app.modules.mapping_engine.canonical_schemas import CANONICAL_ENTITY_SCHEMAS
    from app.modules.mapping_engine.models import FieldMapping

    org_uuid = _uuid.UUID(str(organization_id))
    conn_uuid = _uuid.UUID(str(connection_id))
    existing = db.execute(
        _select(FieldMapping).where(
            FieldMapping.organization_id == org_uuid,
            FieldMapping.connection_id == conn_uuid,
            FieldMapping.external_resource == external_resource,
            FieldMapping.canonical_entity_type == canonical_entity_type,
            FieldMapping.status == "active",
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    if rules is None:
        schema = CANONICAL_ENTITY_SCHEMAS[canonical_entity_type]
        rules = []
        for fname, meta in schema["fields"].items():
            ftype = meta.get("type", "string")
            if ftype == "number":
                tr = "to_number"
            elif ftype == "integer":
                tr = "to_int"
            elif ftype == "email":
                tr = "trim"
            else:
                tr = "none"
            rules.append(
                {
                    "source_field": fname,
                    "target_field": fname,
                    "transform": tr,
                    "transform_args": {},
                }
            )
        for ext_name in ("email_verified", "tax_id", "template_id", "tax_id_verified"):
            rules.append(
                {
                    "source_field": f"extensions.{ext_name}",
                    "target_field": f"extensions.{ext_name}",
                    "transform": "none",
                    "transform_args": {},
                }
            )

    schema_meta = CANONICAL_ENTITY_SCHEMAS.get(canonical_entity_type, {})
    m = FieldMapping(
        organization_id=org_uuid,
        connection_id=conn_uuid,
        external_resource=external_resource,
        canonical_entity_type=canonical_entity_type,
        version=1,
        status="active",
        origin="manual",
        is_high_impact=bool(schema_meta.get("high_impact", False)),
        requires_review=False,
        rules=rules,
        validation_errors=[],
        is_valid=True,
    )
    db.add(m)
    db.flush()
    return m
