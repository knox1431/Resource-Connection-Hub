from __future__ import annotations

from typing import Any

# Canonical schema registry used for mapping validation & assisted suggestions.
CANONICAL_ENTITY_SCHEMAS: dict[str, dict[str, Any]] = {
    "customer": {
        "high_impact": False,
        "fields": {
            "customer_code": {"type": "string", "required": False, "aliases": ["ext_id", "code", "id", "account_number"]},
            "name": {"type": "string", "required": True, "aliases": ["company_name", "customer_name", "title", "full_name"]},
            "email": {"type": "email", "required": False, "aliases": ["contact_email", "email_address", "mail"]},
            "currency": {"type": "string", "required": False, "aliases": ["currency_code", "iso_currency"]},
            "status": {"type": "string", "required": False, "aliases": ["state", "account_status"]},
        },
    },
    "product": {
        "high_impact": False,
        "fields": {
            "sku": {"type": "string", "required": True, "aliases": ["sku_code", "item_code", "product_code"]},
            "name": {"type": "string", "required": True, "aliases": ["title", "product_name", "description"]},
            "unit_cost": {"type": "number", "required": False, "aliases": ["cost", "price", "unit_price"]},
            "currency": {"type": "string", "required": False, "aliases": ["currency_code"]},
            "status": {"type": "string", "required": False, "aliases": ["state"]},
        },
    },
    "inventory_balance": {
        "high_impact": True,
        "fields": {
            "product_ext_id": {"type": "string", "required": True, "aliases": ["product_id", "sku_code", "sku"]},
            "location_code": {"type": "string", "required": True, "aliases": ["warehouse_code", "location", "site_code"]},
            "on_hand_qty": {"type": "number", "required": True, "aliases": ["on_hand", "qty_on_hand", "stock_qty"]},
            "reserved_qty": {"type": "number", "required": False, "aliases": ["reserved", "allocated_qty"]},
            "available_qty": {"type": "number", "required": False, "aliases": ["available", "free_qty"]},
        },
    },
    "sales_order": {
        "high_impact": True,
        "fields": {
            "order_number": {"type": "string", "required": True, "aliases": ["ext_id", "order_no", "number", "po_ref"]},
            "customer_ext_id": {"type": "string", "required": False, "aliases": ["customer_id", "buyer_id"]},
            "status": {"type": "string", "required": True, "aliases": ["order_status", "state"]},
            "total_amount": {"type": "number", "required": True, "aliases": ["total", "grand_total", "amount"]},
            "currency": {"type": "string", "required": False, "aliases": ["currency_code"]},
        },
    },
    "vendor": {
        "high_impact": False,
        "fields": {
            "vendor_code": {"type": "string", "required": True, "aliases": ["ext_id", "supplier_code", "code"]},
            "name": {"type": "string", "required": True, "aliases": ["vendor_name", "supplier_name", "company_name"]},
            "contact_email": {"type": "email", "required": False, "aliases": ["email"]},
            "status": {"type": "string", "required": False, "aliases": ["state"]},
        },
    },
    "purchase_request": {
        "high_impact": True,
        "fields": {
            "request_number": {"type": "string", "required": True, "aliases": ["pr_number", "reference_number"]},
            "status": {"type": "string", "required": True, "aliases": ["state"]},
            "total_estimated_amount": {"type": "number", "required": True, "aliases": ["total", "amount"]},
            "currency": {"type": "string", "required": False, "aliases": ["currency_code"]},
        },
    },
}
