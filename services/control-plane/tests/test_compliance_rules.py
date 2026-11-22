"""CP-16/17/18 rule function tests."""
from __future__ import annotations

from app.services.compliance_rules import (
    Finding,
    check_cp16,
    check_cp17,
    check_cp18,
    run_te_checks,
)

# three complete extractions (matching doc-extractor output format)
FULL = {
    "invoice": {"doc_type": "invoice", "fields": [
        {"name": "invoice_no", "value": "123"},
        {"name": "issue_date", "value": "2026-01-10"},
        {"name": "total_amount", "value": "267.79"},
    ]},
    "bank_slip": {"doc_type": "bank_slip", "fields": [
        {"name": "trade_date", "value": "2026-01-12"},
        {"name": "payer", "value": "Party A"},
        {"name": "payee", "value": "Party B"},
        {"name": "total_amount", "value": "267.79"},
    ]},
    "payment_voucher": {"doc_type": "payment_voucher", "fields": [
        {"name": "pay_time", "value": "2026-01-11"},
        {"name": "merchant", "value": "Pharmacy"},
        {"name": "total_amount", "value": "267.79"},
    ]},
}


def test_cp16_pass():
    f = check_cp16(FULL)
    assert f.verdict == "pass"


def test_cp16_fail_missing_material():
    f = check_cp16({"invoice": FULL["invoice"]})
    assert f.verdict == "fail"
    assert "bank_slip" in f.evidence["missing"]


def test_cp17_pass_same_amount():
    f = check_cp17(FULL)
    assert f.verdict == "pass"


def test_cp17_fail_amount_mismatch():
    import copy
    m = copy.deepcopy(FULL)
    m["payment_voucher"]["fields"][2]["value"] = "999.99"
    f = check_cp17(m)
    assert f.verdict == "fail"


def test_cp17_needs_review_when_amount_missing():
    import copy
    m = copy.deepcopy(FULL)
    m["bank_slip"]["fields"] = [f for f in m["bank_slip"]["fields"] if f["name"] != "total_amount"]
    f = check_cp17(m)
    assert f.verdict == "needs_review"


def test_cp18_pass_correct_order():
    f = check_cp18(FULL)  # invoice 1/10 <= pay 1/11 <= trade 1/12
    assert f.verdict == "pass"


def test_cp18_fail_wrong_order():
    import copy
    m = copy.deepcopy(FULL)
    m["invoice"]["fields"][1]["value"] = "2026-02-20"  # invoice after pay
    f = check_cp18(m)
    assert f.verdict == "fail"


def test_run_te_checks_full_pass():
    findings = run_te_checks(FULL)
    assert len(findings) == 3
    assert all(f.verdict == "pass" for f in findings)


def test_run_te_checks_cp16_fail_skips_rest():
    findings = run_te_checks({"invoice": None})
    assert findings[0].verdict == "fail"
    assert findings[1].verdict == "needs_review"  # CP-17 skipped
    assert findings[2].verdict == "needs_review"  # CP-18 skipped
