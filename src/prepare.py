"""Reproducible data preparation. Reads the read-only data room and emits a
normalized catalog plus a data-quality report. Originals are never modified.
"""
from __future__ import annotations

import csv
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, List

from .normalize import normalize_email, parse_money_to_cents, utc_now_iso


def _read_csv(path: Path) -> List[dict]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _parse_policy_header(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    header = next((line for line in lines if "Document:" in line), lines[0] if lines else "")
    doc = re.search(r"Document:\s*([^|]+)", header)
    version = re.search(r"Version\s*([^|]+)", header)
    effective = re.search(r"(?:Effective|Published)\s*([^|]+)", header)
    owner = re.search(r"Owner:\s*([^|]+)", header)
    name = path.name.lower()
    if "refund_policy" in name:
        role = "governing"
    elif "help_centre" in name:
        role = "superseded"
    else:
        role = "out_of_scope"
    return {
        "document": path.name,
        "document_id": (doc.group(1).strip() if doc else path.stem),
        "version": (version.group(1).strip() if version else ""),
        "effective": (effective.group(1).strip() if effective else ""),
        "owner": (owner.group(1).strip() if owner else ""),
        "role": role,
        "in_scope": role == "governing",
    }


def build_catalog(data_dir: Path) -> tuple[dict, dict]:
    data_dir = Path(data_dir)
    raw_customers = _read_csv(data_dir / "data" / "customers.csv")
    raw_orders = _read_csv(data_dir / "data" / "orders.csv")
    raw_items = _read_csv(data_dir / "data" / "order_items.csv")
    raw_shipments = _read_csv(data_dir / "data" / "shipments.csv")
    raw_refunds = _read_csv(data_dir / "data" / "refunds.csv")

    for customer in raw_customers:
        customer["email_norm"] = normalize_email(customer.get("email"))

    order_ids = [o["order_id"] for o in raw_orders]
    duplicate_orders = {k: v for k, v in Counter(order_ids).items() if v > 1}
    orders: Dict[str, dict] = {}
    for order in raw_orders:
        oid = order["order_id"]
        if oid in orders:
            continue
        orders[oid] = {
            "order_id": oid,
            "customer_id": order["customer_id"],
            "order_date": order["order_date"],
            "status": order["status"],
            "total_cents": parse_money_to_cents(order.get("Order Total")),
            "shipping_fee_cents": parse_money_to_cents(order.get("shipping_fee")),
            "currency": order.get("currency", "USD"),
            "payment_method": order.get("payment_method", ""),
        }

    items: Dict[str, List[dict]] = defaultdict(list)
    for item in raw_items:
        items[item["order_id"]].append(
            {
                "line_no": item["line_no"],
                "sku": item["sku"],
                "product_name": item["product_name"],
                "qty": int(item["qty"]),
                "unit_price_cents": parse_money_to_cents(item["unit_price"]),
            }
        )
    for order_lines in items.values():
        order_lines.sort(key=lambda line: int(line["line_no"]))

    shipments: Dict[str, dict] = {}
    for shipment in raw_shipments:
        shipments.setdefault(
            shipment["order_id"],
            {
                "shipment_id": shipment["shipment_id"],
                "order_id": shipment["order_id"],
                "carrier": shipment["carrier"],
                "tracking_no": shipment["tracking_no"],
                "status": shipment["status"],
                "shipped_at": shipment["shipped_at"],
                "delivered_at": shipment["delivered_at"],
                "last_event_at": shipment["last_event_at"],
            },
        )

    refunds = [
        {
            "refund_id": refund["refund_id"],
            "order_id": refund["order_id"],
            "line_no": refund["line_no"],
            "amount_cents": parse_money_to_cents(refund["amount"]),
            "status": refund["status"],
            "requested_at": refund["requested_at"],
            "approved_by": refund["approved_by"],
        }
        for refund in raw_refunds
    ]

    policies = [_parse_policy_header(p) for p in sorted((data_dir / "policies").glob("*.md"))]

    customer_ids = {c["customer_id"] for c in raw_customers}
    order_ids_set = set(orders)
    item_order_ids = {i["order_id"] for i in raw_items}
    shipment_order_ids = set(shipments)
    refund_order_ids = {r["order_id"] for r in refunds}

    # Reconcile order total against line sum.
    line_sums: Dict[str, int] = defaultdict(int)
    for item in raw_items:
        line_sums[item["order_id"]] += int(item["qty"]) * parse_money_to_cents(item["unit_price"])
    reconcile_mismatches = [
        {
            "order_id": oid,
            "total_cents": order["total_cents"],
            "line_sum_cents": line_sums[oid],
        }
        for oid, order in orders.items()
        if order["total_cents"] != line_sums.get(oid, 0)
    ]

    missing_range = [
        f"LF-{n}" for n in range(100200, 100248) if f"LF-{n}" not in order_ids_set
    ]

    catalog = {
        "meta": {"generated_at": utc_now_iso(), "source": str(data_dir)},
        "customers": raw_customers,
        "orders": list(orders.values()),
        "order_items": {oid: lines for oid, lines in items.items()},
        "shipments": shipments,
        "refunds": refunds,
        "policies": policies,
    }

    report = {
        "generated_at": utc_now_iso(),
        "raw_counts": {
            "customers": len(raw_customers),
            "orders": len(raw_orders),
            "order_items": len(raw_items),
            "shipments": len(raw_shipments),
            "refunds": len(raw_refunds),
        },
        "unique_counts": {
            "customers": len(customer_ids),
            "orders": len(order_ids_set),
            "shipment_orders": len(shipment_order_ids),
        },
        "duplicate_order_ids": duplicate_orders,
        "missing_orders_in_range": missing_range,
        "customers_with_no_orders": sorted(customer_ids - {o["customer_id"] for o in raw_orders}),
        "orders_without_shipment": sorted(order_ids_set - shipment_order_ids),
        "orders_without_items": sorted(order_ids_set - item_order_ids),
        "refunds_with_unknown_order": sorted(refund_order_ids - order_ids_set),
        "referential_integrity_clean": all(
            [
                customer_ids.issuperset({o["customer_id"] for o in raw_orders}),
                order_ids_set.issuperset(item_order_ids),
                order_ids_set.issuperset(shipment_order_ids),
                order_ids_set.issuperset(refund_order_ids),
                not (order_ids_set - shipment_order_ids),
                not (order_ids_set - item_order_ids),
            ]
        ),
        "dirty_money_formats": sorted(
            {o.get("Order Total", "") for o in raw_orders if re.search(r"[A-Za-z$]", o.get("Order Total", ""))}
        ),
        "slash_order_dates": sorted({o["order_date"] for o in raw_orders if "/" in o["order_date"]}),
        "order_status_counts": dict(Counter(o["status"] for o in raw_orders)),
        "shipment_status_counts": dict(Counter(s["status"] for s in shipments.values())),
        "duplicate_customer_names": sorted(
            {k for k, v in Counter(c["name"] for c in raw_customers).items() if v > 1}
        ),
        "total_reconcile_mismatches": reconcile_mismatches,
        "refund_lines": [
            {"order_id": r["order_id"], "line_no": r["line_no"], "amount_cents": r["amount_cents"]}
            for r in refunds
        ],
        "policies": policies,
    }

    tickets_dir = data_dir / "tickets"
    inbox = json.loads((tickets_dir / "support_inbox_export.json").read_text())
    labelled = json.loads((tickets_dir / "eval_seed_labelled.json").read_text())
    public = json.loads((data_dir / "inbox" / "public_tickets.json").read_text())
    report["ticket_counts"] = {
        "inbox": len(inbox),
        "labelled": len(labelled),
        "public": len(public),
    }
    return catalog, report


def write_outputs(data_dir: Path, catalog_path: Path, report_path: Path) -> dict:
    catalog, report = build_catalog(data_dir)
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    catalog_path.write_text(json.dumps(catalog, indent=2), encoding="utf-8")
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report
