"""Routing tests: fixed AS_OF, stubbed stock client, synthetic reporting data.

Run: python -m pytest -q
"""
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from app import duplicates, process, reporting, routing, settings, stock_client

AS_OF = "2026-10-12T09:30:00-05:00"
TODAY = date(2026, 10, 12)
OUT = dict(out_of_office_from=date(2026, 10, 12), out_of_office_to=date(2026, 10, 16))


def approver(approver_id, role, region, backup="", **ooo):
    return reporting.Approver(approver_id, approver_id, role, region, backup,
                              ooo.get("out_of_office_from"), ooo.get("out_of_office_to"))


@pytest.fixture(autouse=True)
def fixed_now_and_stock(monkeypatch):
    """AS_OF fixed; every part in stock with a fresh reading (no stock flags)."""
    monkeypatch.setenv("AS_OF", AS_OF)
    calls = []

    def fake_fetch(part_numbers, *args, **kwargs):
        calls.append(list(part_numbers))
        fresh = datetime.fromisoformat("2026-10-12T08:00:00-05:00")
        return {p: stock_client.StockResult(p, stock_client.FOUND, {"DAL": 10}, fresh)
                for p in part_numbers}

    monkeypatch.setattr(process.stock_client, "fetch_stock", fake_fetch)
    return calls


@pytest.fixture
def stock_calls(fixed_now_and_stock):
    return fixed_now_and_stock


@pytest.fixture
def rules():
    return routing.load_rules(process.CONFIG_PATH)


@pytest.fixture
def data():
    """products, contracts, customers, approvers (Central manager out today)."""
    product = reporting.Product("P1", "Test part", "Test", "EA", Decimal("100.00"),
                                "active", "", "DAL")
    return {
        "products": {"P1": product},
        "contracts": {},
        "customers": {
            "C_WEST": reporting.Customer("C_WEST", "West Co", "West", "standard"),
            "C_CENTRAL": reporting.Customer("C_CENTRAL", "Central Co", "Central", "standard"),
        },
        "approvers": {a.approver_id: a for a in [
            approver("MGR_W", "regional_manager", "West", "DIR"),
            approver("MGR_C", "regional_manager", "Central", "DIR", **OUT),
            approver("DIR", "sales_operations_director", "ALL", "VP"),
            approver("VP", "vp_sales", "ALL"),
            approver("S01", "quote_specialist", "ALL", "S02"),
        ]},
    }


def make_draft(draft_id="DQ-1", rfq_id="RFQ-1", customer_id="C_WEST", quantity=10,
               discount=0, confidence=0.97, created_at="2026-10-12T08:00:00-05:00"):
    """One line of part P1 (list price 100.00)."""
    return {"draft_id": draft_id, "rfq_id": rfq_id, "customer_id": customer_id,
            "created_at": created_at, "proposed_discount_pct": discount,
            "lines": [{"line": 1, "part_number": "P1", "quantity": quantity, "unit": "EA",
                       "extraction_confidence": confidence}]}


def run(draft, rules, data, dup_of=None):
    return process.process_draft(draft, dup_of, rules, data["products"], data["contracts"],
                                 data["customers"], data["approvers"], settings.as_of(),
                                 reporting_stale=False)


def reasons(result):
    return [f["reason"] for f in result["flags"]]


# --- one test per tier ------------------------------------------------------

def test_specialist_only_tier(rules, data):
    r = run(make_draft(quantity=10, discount=10), rules, data)  # 10%, net 900
    assert r["status"] == "pending_specialist"
    assert r["route"] == "specialist_only"
    assert r["approver_id"] is None
    assert r["effective_discount_pct"] == 10.0 and r["net_total"] == 900.0
    assert r["flags"] == []


def test_regional_manager_tier(rules, data):
    r = run(make_draft(discount=20), rules, data)  # 20%: over 15, up to 25
    assert r["route"] == "approver_required"
    assert r["approver_id"] == "MGR_W" and r["approver_role"] == "regional_manager"


def test_vp_tier(rules, data):
    r = run(make_draft(discount=30), rules, data)  # over 25%
    assert r["route"] == "approver_required"
    assert r["approver_id"] == "VP" and r["approver_role"] == "vp_sales"


# --- boundaries -------------------------------------------------------------

def test_discount_exactly_15_stays_specialist_only(rules, data):
    r = run(make_draft(quantity=10, discount=15), rules, data)  # net 850, under 25,000
    assert r["effective_discount_pct"] == 15.0
    assert r["route"] == "specialist_only"
    assert r["approver_id"] is None


def test_net_total_exactly_25000_goes_to_manager(rules, data):
    r = run(make_draft(quantity=250, discount=0), rules, data)  # 250 x 100 = 25,000.00
    assert r["net_total"] == 25000.0
    assert r["effective_discount_pct"] == 0.0  # discount alone would be specialist only
    assert r["route"] == "approver_required"
    assert r["approver_id"] == "MGR_W"


# --- approver availability --------------------------------------------------

def test_backup_approver_when_manager_is_out(rules, data):
    r = run(make_draft(customer_id="C_CENTRAL", discount=20), rules, data)
    assert data["approvers"]["MGR_C"].out_of_office_on(TODAY)
    assert r["approver_id"] == "DIR"  # MGR_C's backup
    assert "no available approver" not in reasons(r)


def test_no_available_approver(rules, data):
    # Manager out, and the backup chain ends at someone who is also out.
    data["approvers"]["DIR"] = replace(data["approvers"]["DIR"], backup_approver_id="", **OUT)
    r = run(make_draft(customer_id="C_CENTRAL", discount=20), rules, data)
    assert r["route"] == "approver_required"
    assert r["approver_id"] is None
    assert "no available approver" in reasons(r)


def test_backup_loop_does_not_hang(rules, data):
    # Manager and backup are both out and point at each other.
    data["approvers"]["MGR_C"] = replace(data["approvers"]["MGR_C"], backup_approver_id="DIR")
    data["approvers"]["DIR"] = replace(data["approvers"]["DIR"], backup_approver_id="MGR_C", **OUT)
    r = run(make_draft(customer_id="C_CENTRAL", discount=20), rules, data)
    assert r["approver_id"] is None
    assert "no available approver" in reasons(r)


# --- flags and duplicates ---------------------------------------------------

def test_low_confidence_line_is_flagged(rules, data):
    r = run(make_draft(confidence=0.62), rules, data)
    assert r["flags"] == [{"line": 1, "reason": "extraction confidence 0.62"}]
    assert r["status"] == "pending_specialist"  # flagged for the specialist, not blocked


def test_confidence_exactly_at_limit_is_not_flagged(rules, data):
    assert run(make_draft(confidence=0.85), rules, data)["flags"] == []


def test_duplicate_is_detected_and_gets_no_approval(rules, data, stock_calls):
    detector = duplicates.DuplicateDetector(timedelta(hours=24))
    first = make_draft("DQ-1", "RFQ-9", created_at="2026-10-12T08:00:00-05:00")
    resend = make_draft("DQ-2", "RFQ-9", created_at="2026-10-12T09:25:00-05:00")

    assert detector.check(first) is None
    dup_of = detector.check(resend)
    assert dup_of == "DQ-1"

    calls_before = len(stock_calls)
    r = run(resend, rules, data, dup_of=dup_of)
    assert r["status"] == "duplicate" and r["duplicate_of"] == "DQ-1"
    assert r["route"] is None and r["approver_id"] is None
    assert len(stock_calls) == calls_before  # no stock call for a duplicate


def test_output_format_matches_deliverable_1(rules, data):
    """routing_results.json items: status is the routing outcome, flags renamed."""
    specialist = run(make_draft("DQ-1", discount=10, confidence=0.62), rules, data)
    manager = run(make_draft("DQ-2", discount=20), rules, data)
    duplicate = run(make_draft("DQ-3"), rules, data, dup_of="DQ-2")

    out = [process.to_output(r) for r in (specialist, manager, duplicate)]
    assert [o["status"] for o in out] == ["specialist_only", "approver_required", "duplicate"]
    assert all("route" not in o and "flags" not in o for o in out)
    assert out[0]["specialist_review_flags"] == [{"line": 1, "reason": "extraction confidence 0.62"}]
    assert out[1]["approver_id"] == "MGR_W"
    assert out[2]["duplicate_of"] == "DQ-2"
    # The internal lifecycle status used by SQLite is unchanged.
    assert specialist["status"] == "pending_specialist" and duplicate["status"] == "duplicate"


def test_different_lines_or_old_draft_is_not_a_duplicate():
    detector = duplicates.DuplicateDetector(timedelta(hours=24))
    assert detector.check(make_draft("DQ-1", "RFQ-9", quantity=10)) is None
    assert detector.check(make_draft("DQ-2", "RFQ-9", quantity=11)) is None  # different set
    assert detector.check(make_draft("DQ-3", "RFQ-9", quantity=10,
                                     created_at="2026-10-13T09:00:00-05:00")) is None  # >24h later
