"""Read-only access to the nightly reporting export (reporting_db/*.csv).

Never writes to the reporting database.

Run: python -m app.reporting
"""
import csv
import json
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from app import settings

STALE_AFTER = timedelta(hours=36)
STALE_FLAG = "reporting data older than 36h"


@dataclass(frozen=True)
class Product:
    part_number: str
    description: str
    category: str
    unit: str
    list_price: Decimal
    status: str
    replaced_by: str
    primary_warehouse: str


@dataclass(frozen=True)
class Customer:
    customer_id: str
    name: str
    region: str
    pricing_tier: str


@dataclass(frozen=True)
class ContractPrice:
    customer_id: str
    part_number: str
    price: Decimal
    valid_from: date
    valid_to: date

    def valid_on(self, day: date) -> bool:
        return self.valid_from <= day <= self.valid_to


@dataclass(frozen=True)
class Approver:
    approver_id: str
    name: str
    role: str
    region: str
    backup_approver_id: str  # "" when none
    out_of_office_from: date | None
    out_of_office_to: date | None

    def out_of_office_on(self, day: date) -> bool:
        return bool(self.out_of_office_from and self.out_of_office_to
                    and self.out_of_office_from <= day <= self.out_of_office_to)


def _rows(name: str):
    with open(settings.REPORTING_DIR / name, newline="", encoding="utf-8") as f:
        yield from csv.DictReader(f)


def _opt_date(value: str) -> date | None:
    return date.fromisoformat(value) if value else None


def load_products() -> dict:
    """{part_number: Product}"""
    return {r["part_number"]: Product(
        r["part_number"], r["description"], r["category"], r["unit"],
        Decimal(r["list_price"]), r["status"], r["replaced_by"], r["primary_warehouse"],
    ) for r in _rows("products.csv")}


def load_customers() -> dict:
    """{customer_id: Customer}"""
    return {r["customer_id"]: Customer(r["customer_id"], r["name"], r["region"], r["pricing_tier"])
            for r in _rows("customers.csv")}


def load_contracts() -> dict:
    """{(customer_id, part_number): [ContractPrice, ...]}"""
    out = {}
    for r in _rows("contract_prices.csv"):
        out.setdefault((r["customer_id"], r["part_number"]), []).append(ContractPrice(
            r["customer_id"], r["part_number"], Decimal(r["contract_price"]),
            date.fromisoformat(r["valid_from"]), date.fromisoformat(r["valid_to"]),
        ))
    return out


def load_approvers() -> dict:
    """{approver_id: Approver}"""
    return {r["approver_id"]: Approver(
        r["approver_id"], r["name"], r["role"], r["region"], r["backup_approver_id"],
        _opt_date(r["out_of_office_from"]), _opt_date(r["out_of_office_to"]),
    ) for r in _rows("approvers.csv")}


def exported_at() -> datetime:
    with open(settings.REPORTING_DIR / "export_metadata.json", encoding="utf-8") as f:
        return datetime.fromisoformat(json.load(f)["exported_at"])


def export_age(now: datetime | None = None) -> timedelta:
    return (now or settings.as_of()) - exported_at()


def is_stale(now: datetime | None = None, limit: timedelta = STALE_AFTER) -> bool:
    """True when the export is older than `limit` (36h by default)."""
    return export_age(now) > limit


def main() -> int:
    now = settings.as_of()
    age = export_age(now)
    print(f"Reporting export: {exported_at().isoformat()} (age {age} at {now.isoformat()})")
    print(f"Stale (> 36h): {is_stale(now)}")
    for label, data in (("products", load_products()), ("customers", load_customers()),
                        ("contract rows", sum(load_contracts().values(), [])),
                        ("approvers", load_approvers())):
        print(f"  {label}: {len(data)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
