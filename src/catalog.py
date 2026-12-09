"""In-process, read-only index over the prepared catalog."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional

from .config import Config
from .normalize import normalize_email
from .prepare import write_outputs


class Catalog:
    def __init__(self, data: dict):
        self.data = data
        self.customers_by_id: Dict[str, dict] = {c["customer_id"]: c for c in data["customers"]}
        self.customers_by_email: Dict[str, dict] = {
            normalize_email(c["email"]): c for c in data["customers"]
        }
        self.orders: Dict[str, dict] = {o["order_id"]: o for o in data["orders"]}
        self.items: Dict[str, List[dict]] = defaultdict(list)
        for oid, lines in data["order_items"].items():
            self.items[oid] = lines
        self.shipments: Dict[str, dict] = data["shipments"]
        self.refunds: List[dict] = data["refunds"]
        self.refunds_by_line: Dict[tuple, int] = defaultdict(int)
        self.refunds_by_order: Dict[str, List[dict]] = defaultdict(list)
        for refund in self.refunds:
            self.refunds_by_line[(refund["order_id"], refund["line_no"])] += refund["amount_cents"]
            self.refunds_by_order[refund["order_id"]].append(refund)
        self.policies: List[dict] = data.get("policies", [])

    @classmethod
    def load(cls, path: Path) -> "Catalog":
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def get_order(self, order_id: Optional[str]) -> Optional[dict]:
        return self.orders.get(order_id) if order_id else None

    def get_customer(self, customer_id: Optional[str]) -> Optional[dict]:
        return self.customers_by_id.get(customer_id) if customer_id else None

    def customer_for_email(self, email: str) -> Optional[dict]:
        return self.customers_by_email.get(normalize_email(email))

    def lines_for(self, order_id: str) -> List[dict]:
        return list(self.items.get(order_id, []))

    def shipment_for(self, order_id: str) -> Optional[dict]:
        return self.shipments.get(order_id)

    def refunded_cents(self, order_id: str, line_no: str) -> int:
        return int(self.refunds_by_line.get((order_id, line_no), 0))

    def order_has_refunds(self, order_id: str) -> bool:
        return bool(self.refunds_by_order.get(order_id))

    def known_products(self) -> List[str]:
        names = set()
        for lines in self.items.values():
            for line in lines:
                names.add(line["product_name"])
        return sorted(names)

    def policy_version(self, file_name: str) -> str:
        for policy in self.policies:
            if policy["document"] == file_name:
                return policy.get("version", "")
        return ""

    def governing_policy_document(self) -> str:
        for policy in self.policies:
            if policy["document"] == "refund_policy_RP-3.2.md":
                return policy["document"]
        return "refund_policy_RP-3.2.md"


def ensure_catalog(config: Config) -> Catalog:
    """Load the catalog, building it reproducibly if it is missing."""
    if not config.catalog_path.exists():
        report_path = config.catalog_path.parent / "prep_report.json"
        write_outputs(config.data_dir, config.catalog_path, report_path)
    return Catalog.load(config.catalog_path)
