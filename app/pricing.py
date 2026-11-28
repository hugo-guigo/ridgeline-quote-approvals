"""Quote pricing: contract price if valid today, else list price, then the
proposed discount on top. All money is Decimal; round only on output.

Run: python -m app.pricing DQ-24101
"""
import json
import sys
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from app import reporting, settings

EXPIRED_CONTRACT_FLAG = "contract price expired, list price used"


class PricingError(Exception):
    pass


@dataclass(frozen=True)
class PricedLine:
    line: int
    part_number: str
    quantity: Decimal
    unit: str
    list_price: Decimal
    price_used: Decimal
    source: str  # "contract" or "list"
    list_total: Decimal
    net_total: Decimal
    flags: list = field(default_factory=list)


@dataclass(frozen=True)
class PricedQuote:
    draft_id: str
    discount_pct: Decimal
    lines: list
    list_total: Decimal
    net_total: Decimal
    effective_discount: Decimal  # fraction, e.g. 0.1234 = 12.34%
    flags: list


def money(value: Decimal) -> Decimal:
    """Round to cents. Use only when producing output."""
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def price_line(line: dict, list_price: Decimal, contracts: list, today: date,
               discount_pct: Decimal) -> PricedLine:
    """Price one line. `contracts` are this customer's rows for this part."""
    valid = [c for c in contracts if c.valid_on(today)]
    flags = []
    if valid:
        # If several are valid, the most recently started one wins.
        price_used, source = max(valid, key=lambda c: c.valid_from).price, "contract"
    else:
        price_used, source = list_price, "list"
        if any(c.valid_to < today for c in contracts):
            flags.append(EXPIRED_CONTRACT_FLAG)

    quantity = Decimal(str(line["quantity"]))
    net_factor = Decimal(1) - discount_pct / Decimal(100)
    return PricedLine(
        line=line["line"],
        part_number=line["part_number"],
        quantity=quantity,
        unit=line["unit"],
        list_price=list_price,
        price_used=price_used,
        source=source,
        list_total=list_price * quantity,
        net_total=price_used * quantity * net_factor,
        flags=flags,
    )


def price_quote(draft: dict, list_prices: dict, contracts: dict, today: date) -> PricedQuote:
    """Price a whole draft.

    list_prices: {part_number: Decimal}
    contracts:   {(customer_id, part_number): [reporting.ContractPrice, ...]}
    """
    discount_pct = Decimal(str(draft["proposed_discount_pct"]))
    lines = []
    for raw in draft["lines"]:
        part = raw["part_number"]
        if part not in list_prices:
            raise PricingError(f"{draft['draft_id']} line {raw['line']}: {part} not in products")
        lines.append(price_line(raw, list_prices[part],
                                contracts.get((draft["customer_id"], part), []),
                                today, discount_pct))

    list_total = sum((l.list_total for l in lines), Decimal(0))
    net_total = sum((l.net_total for l in lines), Decimal(0))
    effective = Decimal(1) - net_total / list_total if list_total else Decimal(0)
    flags = [f for l in lines for f in l.flags]
    return PricedQuote(draft["draft_id"], discount_pct, lines, list_total,
                       net_total, effective, flags)


def main(argv: list) -> int:
    if len(argv) != 1:
        print("usage: python -m app.pricing <draft_id>", file=sys.stderr)
        return 2
    with open(settings.DRAFTS_PATH, encoding="utf-8") as f:
        drafts = {d["draft_id"]: d for d in json.load(f)["drafts"]}
    if argv[0] not in drafts:
        print(f"unknown draft {argv[0]}; known: {', '.join(sorted(drafts))}", file=sys.stderr)
        return 1

    list_prices = {p.part_number: p.list_price for p in reporting.load_products().values()}
    try:
        q = price_quote(drafts[argv[0]], list_prices, reporting.load_contracts(), settings.today())
    except PricingError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    print(f"{q.draft_id}  as of {settings.as_of().isoformat()}  proposed discount {q.discount_pct}%")
    for l in q.lines:
        note = f"  [{'; '.join(l.flags)}]" if l.flags else ""
        print(f"  line {l.line}: {l.part_number}  {l.quantity} {l.unit} x list {money(l.list_price)}"
              f" = {money(l.list_total)}  (priced from {l.source}: {money(l.price_used)}){note}")
    print(f"Total at list price: {money(q.list_total)}")
    print(f"Net total:           {money(q.net_total)}")
    print(f"Effective discount:  {money(q.effective_discount * 100)}%")
    for flag in q.flags:
        print(f"FLAG: {flag}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
