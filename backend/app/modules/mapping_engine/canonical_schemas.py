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
    "contact": {
        "high_impact": False,
        "fields": {
            "customer_ext_id": {"type": "string", "required": False, "aliases": ["company_id", "customer_id"]},
            "first_name": {"type": "string", "required": False, "aliases": ["firstname", "given_name"]},
            "last_name": {"type": "string", "required": False, "aliases": ["lastname", "family_name"]},
            "full_name": {"type": "string", "required": False, "aliases": ["name", "display_name"]},
            "email": {"type": "email", "required": False, "aliases": ["contact_email", "email_address"]},
            "phone": {"type": "string", "required": False, "aliases": ["phone_number", "mobile"]},
            "job_title": {"type": "string", "required": False, "aliases": ["jobtitle", "title", "role"]},
            "status": {"type": "string", "required": False, "aliases": ["state"]},
        },
    },
    "product": {
        "high_impact": False,
        "fields": {
            "sku": {"type": "string", "required": True, "aliases": ["sku_code", "item_code", "product_code", "default_code", "hs_sku"]},
            "name": {"type": "string", "required": True, "aliases": ["title", "product_name", "item_name"]},
            "description": {"type": "string", "required": False, "aliases": ["desc", "notes"]},
            "product_type": {"type": "string", "required": False, "aliases": ["type", "item_group"]},
            "uom": {"type": "string", "required": False, "aliases": ["stock_uom", "uom_id", "unit"]},
            "unit_cost": {"type": "number", "required": False, "aliases": ["cost", "standard_price", "valuation_rate"]},
            "sales_price": {"type": "number", "required": False, "aliases": ["list_price", "price", "standard_rate"]},
            "currency": {"type": "string", "required": False, "aliases": ["currency_code"]},
            "status": {"type": "string", "required": False, "aliases": ["state"]},
        },
    },
    "inventory_balance": {
        "high_impact": True,
        "fields": {
            "product_ext_id": {"type": "string", "required": True, "aliases": ["product_id", "sku_code", "sku"]},
            "location_code": {"type": "string", "required": True, "aliases": ["warehouse_code", "location", "site_code"]},
            "on_hand_qty": {"type": "number", "required": True, "aliases": ["on_hand", "qty_on_hand", "stock_qty", "quantity"]},
            "reserved_qty": {"type": "number", "required": False, "aliases": ["reserved", "allocated_qty", "reserved_quantity"]},
            "available_qty": {"type": "number", "required": False, "aliases": ["available", "free_qty", "available_quantity"]},
            "uom": {"type": "string", "required": False, "aliases": ["stock_uom", "unit"]},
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
    "sales_order_line": {
        "high_impact": True,
        "fields": {
            "sales_order_ext_id": {"type": "string", "required": False, "aliases": ["deal_id", "order_id", "parent"]},
            "order_number": {"type": "string", "required": False, "aliases": ["sales_order_number", "dealname"]},
            "sales_order_id": {"type": "string", "required": False, "aliases": []},
            "product_ext_id": {"type": "string", "required": False, "aliases": ["hs_product_id", "product_id"]},
            "sku": {"type": "string", "required": True, "aliases": ["hs_sku", "item_code", "product_code"]},
            "quantity": {"type": "number", "required": True, "aliases": ["qty", "ordered_qty"]},
            "unit_price": {"type": "number", "required": True, "aliases": ["price", "rate"]},
            "line_number": {"type": "integer", "required": False, "aliases": ["line_no", "position"]},
            "uom": {"type": "string", "required": False, "aliases": ["unit", "product_uom"]},
        },
    },
    "vendor": {
        "high_impact": False,
        "fields": {
            "vendor_code": {"type": "string", "required": True, "aliases": ["ext_id", "supplier_code", "code"]},
            "name": {"type": "string", "required": True, "aliases": ["vendor_name", "supplier_name", "company_name"]},
            "contact_email": {"type": "email", "required": False, "aliases": ["email"]},
            "phone": {"type": "string", "required": False, "aliases": ["phone_number", "mobile"]},
            "address": {"type": "string", "required": False, "aliases": ["street", "primary_address"]},
            "currency": {"type": "string", "required": False, "aliases": ["default_currency", "currency_code"]},
            "payment_terms": {"type": "string", "required": False, "aliases": ["payment_terms_template"]},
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
    "inventory_location": {
        "high_impact": False,
        "fields": {
            "code": {"type": "string", "required": True, "aliases": ["location_code", "complete_name", "warehouse_code", "id"]},
            "name": {"type": "string", "required": True, "aliases": ["location_name", "complete_name", "warehouse_name"]},
            "location_type": {"type": "string", "required": False, "aliases": ["usage", "type"]},
            "warehouse_code": {"type": "string", "required": False, "aliases": ["warehouse_id", "warehouse"]},
            "company_code": {"type": "string", "required": False, "aliases": ["company_id", "company"]},
        },
    },
    "purchase_order_reference": {
        "high_impact": True,
        "fields": {
            "po_number": {"type": "string", "required": True, "aliases": ["name", "order_number", "po_no"]},
            "external_po_id": {"type": "string", "required": False, "aliases": ["id", "name", "ext_id"]},
            "vendor_ext_id": {"type": "string", "required": False, "aliases": ["partner_id", "supplier"]},
            "status": {"type": "string", "required": True, "aliases": ["state", "order_status"]},
            "currency": {"type": "string", "required": False, "aliases": ["currency_id", "currency_code"]},
            "total_amount": {"type": "number", "required": False, "aliases": ["amount_total", "grand_total"]},
            "approval_status": {"type": "string", "required": False, "aliases": ["docstatus"]},
            "expected_delivery_at": {"type": "datetime", "required": False, "aliases": ["date_planned", "schedule_date"]},
            "company_code": {"type": "string", "required": False, "aliases": ["company_id", "company"]},
        },
    },
    "purchase_order_line": {
        "high_impact": True,
        "fields": {
            "purchase_order_ext_id": {"type": "string", "required": False, "aliases": ["order_id", "parent"]},
            "po_number": {"type": "string", "required": False, "aliases": ["order_number", "parent"]},
            "sku": {"type": "string", "required": False, "aliases": ["item_code", "product_code"]},
            "description": {"type": "string", "required": False, "aliases": ["name", "item_name"]},
            "quantity": {"type": "number", "required": True, "aliases": ["product_qty", "qty"]},
            "uom": {"type": "string", "required": False, "aliases": ["product_uom", "uom"]},
            "unit_price": {"type": "number", "required": True, "aliases": ["price_unit", "rate"]},
            "line_total": {"type": "number", "required": False, "aliases": ["price_subtotal", "amount"]},
        },
    },
    "goods_receipt": {
        "high_impact": True,
        "fields": {
            "receipt_number": {"type": "string", "required": True, "aliases": ["name", "receipt_no", "reference"]},
            "external_receipt_id": {"type": "string", "required": False, "aliases": ["id", "name"]},
            "po_number": {"type": "string", "required": False, "aliases": ["origin", "purchase_order"]},
            "purchase_order_ext_id": {"type": "string", "required": False, "aliases": ["purchase_id"]},
            "location_code": {"type": "string", "required": False, "aliases": ["location_dest_id", "set_warehouse"]},
            "status": {"type": "string", "required": True, "aliases": ["state"]},
            "received_at": {"type": "datetime", "required": False, "aliases": ["date_done", "posting_date", "scheduled_date"]},
            "company_code": {"type": "string", "required": False, "aliases": ["company_id", "company"]},
            "notes": {"type": "string", "required": False, "aliases": ["origin", "note", "remarks"]},
        },
    },
    "goods_receipt_line": {
        "high_impact": True,
        "fields": {
            "goods_receipt_ext_id": {"type": "string", "required": False, "aliases": ["picking_id", "parent"]},
            "receipt_number": {"type": "string", "required": False, "aliases": ["parent"]},
            "purchase_order_line_ext_id": {"type": "string", "required": False, "aliases": ["purchase_line_id", "purchase_order_item"]},
            "sku": {"type": "string", "required": False, "aliases": ["item_code", "product_code"]},
            "received_quantity": {"type": "number", "required": True, "aliases": ["qty", "quantity", "qty_done"]},
            "accepted_quantity": {"type": "number", "required": False, "aliases": ["accepted_qty"]},
            "rejected_quantity": {"type": "number", "required": False, "aliases": ["rejected_qty"]},
            "damaged_quantity": {"type": "number", "required": False, "aliases": ["damaged_qty"]},
            "uom": {"type": "string", "required": False, "aliases": ["product_uom", "uom"]},
        },
    },
}
