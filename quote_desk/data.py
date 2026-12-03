"""Reference data loaded once from the repo-root CSVs.

list_price is deliberately not loaded, so it can never leak into outputs.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True, slots=True)
class Product:
    part_number: str
    description: str
    category: str
    unit: str  # catalog units include FT/RL beyond the RFQ unit set
    status: str  # "active" | "discontinued"
    replaced_by: str | None


@dataclass(frozen=True, slots=True)
class CrossRef:
    competitor: str
    competitor_part_number: str
    ridgeline_part_number: str
    notes: str | None
    last_verified: str | None


@dataclass(frozen=True, slots=True)
class Customer:
    customer_id: str
    name: str
    region: str


@dataclass(frozen=True, slots=True)
class RefData:
    products: dict[str, Product]  # by part_number
    # by competitor_part_number (upper); a tuple because a competitor part can map
    # to more than one Ridgeline part (e.g. NF-610338) -- callers should flag that.
    cross_refs: dict[str, tuple[CrossRef, ...]]
    customers: dict[str, Customer]  # by customer_id


def _rows(name: str) -> list[dict[str, str]]:
    with open(ROOT / name, newline="", encoding="utf-8-sig") as f:
        return [{k: (v or "").strip() for k, v in r.items()} for r in csv.DictReader(f)]


def _opt(s: str) -> str | None:
    return s or None


@lru_cache(maxsize=1)
def load() -> RefData:
    products = {
        r["part_number"]: Product(
            part_number=r["part_number"],
            description=r["description"],
            category=r["category"],
            unit=r["unit"],
            status=r["status"],
            replaced_by=_opt(r["replaced_by"]),
        )
        for r in _rows("products.csv")
    }
    cross_refs: dict[str, tuple[CrossRef, ...]] = {}
    for r in _rows("cross_reference.csv"):
        ref = CrossRef(
            competitor=r["competitor"],
            competitor_part_number=r["competitor_part_number"],
            ridgeline_part_number=r["ridgeline_part_number"],
            notes=_opt(r["notes"]),
            last_verified=_opt(r["last_verified"]),
        )
        key = ref.competitor_part_number.upper()
        cross_refs[key] = cross_refs.get(key, ()) + (ref,)
    customers = {
        r["customer_id"]: Customer(customer_id=r["customer_id"], name=r["name"], region=r["region"])
        for r in _rows("customers.csv")
    }
    return RefData(products, cross_refs, customers)
