from __future__ import annotations

import httpx
from fastapi.testclient import TestClient

from tests.test_module3_auth_manager import _create_conn_and_active_def


def test_live_metadata_discovery_and_unsupported_capabilities(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="Discovery Live Conn"
    )
    client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=headers,
        json={"api_key": "test-api-key-valid"},
    )

    disc = client.post(
        f"/api/v1/connections/{conn_id}/discover",
        headers=headers,
        json={"metadata_path": "/meta/schema"},
    )
    assert disc.status_code == 200, disc.text
    body = disc.json()
    assert body["metadata_supported"] is True
    assert body["discovery_source"] == "api_metadata"

    caps_by_name = {c["resource_name"]: c for c in body["capabilities"]}
    assert "customers" in caps_by_name
    assert "inventory" in caps_by_name
    assert "reservations" in caps_by_name

    # Inventory is read-only: write & delete MUST be shown as unsupported!
    inv = caps_by_name["inventory"]
    assert inv["supports_read"] is True
    assert inv["supports_write"] is False
    assert "create" in inv["unsupported_operations"]
    assert "delete" in inv["unsupported_operations"]
    assert any(r["target_resource"] == "products" for r in inv["relationships"])

    # Customers supports read & write, but NOT delete
    cust = caps_by_name["customers"]
    assert cust["supports_write"] is True
    assert cust["supports_delete"] is False
    assert "delete" in cust["unsupported_operations"]


def test_discovery_fallback_when_metadata_unavailable(
    client: TestClient, test_provider_url: str
) -> None:
    # Disable metadata discovery on the test provider (returns 404)
    httpx.post(
        f"{test_provider_url}/__test__/config",
        json={"metadata_discovery_enabled": False},
        timeout=5.0,
    )

    headers, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="No Metadata Conn"
    )
    client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=headers,
        json={"api_key": "test-api-key-valid"},
    )

    disc = client.post(
        f"/api/v1/connections/{conn_id}/discover",
        headers=headers,
        json={
            "metadata_path": "/meta/schema",
            "explicit_fallback_resources": [
                {
                    "resource_name": "inventory",
                    "endpoint_path": "/api/inventory",
                    "fields": [
                        {"name": "ext_id", "type": "string", "required": True, "read_only": True},
                        {"name": "on_hand_qty", "type": "number", "required": True, "read_only": True},
                    ],
                    "supported_operations": ["read", "list", "create"],  # 'create' clipped by manifest!
                }
            ],
        },
    )
    assert disc.status_code == 200, disc.text
    body = disc.json()
    assert body["metadata_supported"] is False
    assert body["discovery_source"] == "explicit_config"
    assert len(body["capabilities"]) == 1
    inv = body["capabilities"][0]
    assert inv["metadata_available"] is False
    # Manifest forbids write on inventory, so 'create' MUST be accurately shown as unsupported
    assert inv["supports_write"] is False
    assert "create" in inv["unsupported_operations"]
