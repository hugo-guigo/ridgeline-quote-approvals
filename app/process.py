"""Process every draft quote in order and write outputs/routing_results.json.

For each draft: duplicate check, pricing, one batch stock call, flags, routing.
Saves each quote in SQLite (data/quotes.db, or $QUOTES_DB). Never writes to SAP
or the reporting database.

Run: python -m app.process
"""
import json
import sys
from datetime import datetime, timedelta
from decimal import Decimal

from app import duplicates, pricing, reporting, routing, settings, stock_client, store

CONFIG_PATH = settings.BASE_DIR / "config" / "approval_rules.json"
OUTPUT_PATH = settings.BASE_DIR / "outputs" / "routing_results.json"


def _flag(reason: str, line=None) -> dict:
    return {"line": line, "reason": reason}


def build_flags(draft: dict, priced: pricing.PricedQuote, stock: dict, rules: dict,
                now: datetime, reporting_stale: bool) -> list:
    """All flag reasons for a quote, using the exact texts from the spec."""
    flags = []
    min_conf = Decimal(str(rules["extraction_confidence_min"]))
    max_stock_age = timedelta(hours=int(rules["stock_max_age_hours"]))

    for raw, line in zip(draft["lines"], priced.lines):
        if Decimal(str(raw["extraction_confidence"])) < min_conf:
            flags.append(_flag(f"extraction confidence {raw['extraction_confidence']}", raw["line"]))
        for reason in line.flags:  # "contract price expired, list price used"
            flags.append(_flag(reason, raw["line"]))

        result = stock[raw["part_number"]]
        if result.status == stock_client.UNAVAILABLE:
            flags.append(_flag("stock unavailable after retries", raw["line"]))
        elif result.status == stock_client.NOT_FOUND:
            flags.append(_flag("part not found in stock API", raw["line"]))
        else:
            if now - result.as_of > max_stock_age:
                flags.append(_flag("stock reading older than 24h", raw["line"]))
            if result.total_quantity == 0:
                flags.append(_flag("out of stock in all warehouses", raw["line"]))

    if reporting_stale:
        flags.append(_flag(reporting.STALE_FLAG))
    return flags


def _money(value: Decimal) -> float:
    return float(pricing.money(value))


def process_draft(draft: dict, dup_of, rules: dict, products: dict, contracts: dict,
                  customers: dict, approvers: dict, now: datetime, reporting_stale: bool) -> dict:
    base = {"draft_id": draft["draft_id"], "rfq_id": draft["rfq_id"],
            "customer_id": draft["customer_id"]}
    if dup_of:
        return {**base, "status": "duplicate", "duplicate_of": dup_of, "route": None,
                "approver_id": None, "approver_role": None, "total_at_list_price": None,
                "net_total": None, "effective_discount_pct": None, "flags": []}

    list_prices = {p: prod.list_price for p, prod in products.items()}
    priced = pricing.price_quote(draft, list_prices, contracts, settings.today())
    stock = stock_client.fetch_stock([l["part_number"] for l in draft["lines"]])
    flags = build_flags(draft, priced, stock, rules, now, reporting_stale)

    discount_pct = priced.effective_discount * 100
    decision = routing.route(rules, discount_pct, priced.net_total,
                             customers[draft["customer_id"]].region, approvers, settings.today())
    flags += [_flag(r) for r in decision["flags"]]
    approver = decision["approver"]
    return {**base, "status": "pending_specialist", "duplicate_of": None,
            "route": decision["route"], "approver_id": approver.approver_id if approver else None,
            "approver_role": approver.role if approver else None,
            "total_at_list_price": _money(priced.list_total), "net_total": _money(priced.net_total),
            "effective_discount_pct": _money(discount_pct), "flags": flags}


def to_output(item: dict) -> dict:
    """Serialize one result for outputs/routing_results.json (Deliverable 1).

    "status" becomes the routing outcome (specialist_only, approver_required or
    duplicate) and "flags" is renamed "specialist_review_flags". The internal
    lifecycle status (pending_specialist, ...) stays in SQLite only.
    """
    if item["status"] == "error":
        return item
    status = "duplicate" if item["status"] == "duplicate" else item["route"]
    out = {}
    for key, value in item.items():
        if key == "route":
            continue
        if key == "status":
            out["status"] = status
        elif key == "flags":
            out["specialist_review_flags"] = value
        else:
            out[key] = value
    return out


def main() -> int:
    rules = routing.load_rules(CONFIG_PATH)
    with open(settings.DRAFTS_PATH, encoding="utf-8") as f:
        drafts = json.load(f)["drafts"]

    products, contracts = reporting.load_products(), reporting.load_contracts()
    customers, approvers = reporting.load_customers(), reporting.load_approvers()
    now = settings.as_of()
    stale = reporting.is_stale(now, timedelta(hours=int(rules["reporting_max_age_hours"])))
    detector = duplicates.DuplicateDetector(timedelta(hours=int(rules["duplicate_window_hours"])))

    results = []
    for draft in drafts:  # in file order
        dup_of = detector.check(draft)
        try:
            item = process_draft(draft, dup_of, rules, products, contracts,
                                 customers, approvers, now, stale)
        except pricing.PricingError as e:
            print(f"{draft['draft_id']}: pricing error: {e}", file=sys.stderr)
            item = {"draft_id": draft["draft_id"], "rfq_id": draft["rfq_id"],
                    "customer_id": draft["customer_id"], "status": "error", "error": str(e)}
        results.append(item)
        print(f"{item['draft_id']}: {item['status']}"
              + (f" of {item['duplicate_of']}" if item.get("duplicate_of") else "")
              + (f", {item['route']} {item['approver_id'] or ''}, "
                 f"{item['effective_discount_pct']}%, {len(item['flags'])} flag(s)"
                 if item.get("route") else ""))

    conn = store.connect()
    store.init_db(conn)
    new = sum(store.save_quote(conn, item) for item in results if item["status"] != "error")
    conn.close()
    print(f"saved {new} new quote(s) to SQLite ({len(results)} processed)")

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump([to_output(item) for item in results], f, indent=2)
        f.write("\n")
    print(f"wrote {OUTPUT_PATH.relative_to(settings.BASE_DIR)} ({len(results)} drafts)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
