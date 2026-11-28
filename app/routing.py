"""Approval routing driven by config/approval_rules.json.

Tiers are listed highest first and evaluated in that order; the first tier whose
condition holds wins. A tier with no condition is the default. A tier matches
when the effective discount is over `discount_over_pct` OR the net total is at
least `net_total_at_least` (whichever of the two keys it defines).
"""
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

NO_APPROVER_FLAG = "no available approver"


def load_rules(path: Path) -> dict:
    """Load rules; numbers become Decimal so thresholds compare exactly."""
    with open(path, encoding="utf-8") as f:
        return json.load(f, parse_float=Decimal)


def pick_tier(rules: dict, effective_discount_pct: Decimal, net_total: Decimal) -> dict:
    """First matching tier, from the highest down."""
    for tier in rules["tiers"]:
        over = tier.get("discount_over_pct")
        at_least = tier.get("net_total_at_least")
        if over is None and at_least is None:
            return tier  # default tier
        if (over is not None and effective_discount_pct > over) or \
           (at_least is not None and net_total >= at_least):
            return tier
    raise ValueError("approval_rules.json has no default tier")


def resolve_approver(role: str, customer_region: str, approvers: dict, today: date):
    """The approver for `role` (regional manager: the customer's region).

    If they are out of office today, follow backup_approver_id. Visited ids are
    tracked so a loop (or a missing backup) ends in None, never a hang.
    """
    candidates = [a for a in approvers.values()
                  if a.role == role and a.region in (customer_region, "ALL")]
    current = candidates[0] if candidates else None
    visited = set()
    while current is not None:
        if current.approver_id in visited:
            return None
        visited.add(current.approver_id)
        if not current.out_of_office_on(today):
            return current
        current = approvers.get(current.backup_approver_id)
    return None


def route(rules: dict, effective_discount_pct: Decimal, net_total: Decimal,
          customer_region: str, approvers: dict, today: date) -> dict:
    """Return {"route", "tier", "approver" (Approver or None), "flags"}."""
    tier = pick_tier(rules, effective_discount_pct, net_total)
    if tier["approver_role"] is None:
        return {"route": "specialist_only", "tier": tier["name"], "approver": None, "flags": []}
    approver = resolve_approver(tier["approver_role"], customer_region, approvers, today)
    return {"route": "approver_required", "tier": tier["name"], "approver": approver,
            "flags": [] if approver else [NO_APPROVER_FLAG]}
