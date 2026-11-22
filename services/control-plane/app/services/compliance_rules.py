"""Compliance checkpoint rules (CP-16/17/18).

Pure functions over extracted fields; explainable, testable,
explicit failure reasons. No free-text generation.

CP-16: all three documents extracted. CP-17: amounts within 0.01.
CP-18: invoice date <= pay date <= trade date.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

INVOICE = "invoice"
BANK_SLIP = "bank_slip"
PAYMENT_VOUCHER = "payment_voucher"
TE_SCENARIO = [INVOICE, BANK_SLIP, PAYMENT_VOUCHER]


@dataclass
class Finding:
    cp: str
    verdict: str  # pass | fail | needs_review
    detail: str
    evidence: dict[str, Any] = field(default_factory=dict)


def _field(extracted: dict | None, name: str) -> str | None:
    if not extracted:
        return None
    for f in extracted.get("fields", []):
        if f.get("name") == name:
            return f.get("value")
    return None


def _date(s: str | None) -> date | None:
    if not s:
        return None
    from datetime import datetime

    try:
        return datetime.strptime(s.split()[0], "%Y-%m-%d").date()
    except ValueError:
        return None


def _amount(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def check_cp16(extractions: dict[str, dict | None]) -> Finding:
    """CP-16: all three documents have valid extractions."""
    missing = [t for t in TE_SCENARIO if t not in extractions or not extractions[t] or extractions[t].get("doc_type") == "unknown"]
    if missing:
        return Finding("CP-16", "fail", f"missing: {', '.join(missing)}",
                       {"missing": missing, "provided": list(extractions.keys())})
    return Finding("CP-16", "pass", "all documents present", {})


def check_cp17(extractions: dict[str, dict | None], tolerance: float = 0.01) -> Finding:
    """CP-17: total_amount within tolerance across documents."""
    amounts = {}
    for mat, key in [(INVOICE, "total_amount"), (BANK_SLIP, "total_amount"), (PAYMENT_VOUCHER, "total_amount")]:
        v = _amount(_field(extractions.get(mat), key))
        if v is not None:
            amounts[mat] = v
    if len(amounts) < len(TE_SCENARIO):
        missing = [t for t in TE_SCENARIO if t not in amounts]
        return Finding("CP-17", "needs_review", f"amount missing: {', '.join(missing)}",
                       {"amounts": amounts, "missing": missing})
    vals = list(amounts.values())
    if max(vals) - min(vals) <= tolerance:
        return Finding("CP-17", "pass", f"amounts consistent (delta {max(vals)-min(vals):.2f})", {"amounts": amounts})
    return Finding("CP-17", "fail", f"amount mismatch: {amounts}", {"amounts": amounts})


def check_cp18(extractions: dict[str, dict | None]) -> Finding:
    """CP-18: invoice date <= pay date <= trade date."""
    issue_date = _date(_field(extractions.get(INVOICE), "issue_date"))
    pay_date = _date(_field(extractions.get(PAYMENT_VOUCHER), "pay_time"))
    trade_date = _date(_field(extractions.get(BANK_SLIP), "trade_date"))
    if not all([issue_date, pay_date, trade_date]):
        missing = [n for n, v in [("issue_date", issue_date), ("pay_time", pay_date), ("trade_date", trade_date)] if not v]
        return Finding("CP-18", "needs_review", f"dates missing: {', '.join(missing)}", {"missing": missing})
    if issue_date <= pay_date and pay_date <= trade_date:
        return Finding("CP-18", "pass", f"order valid: {issue_date} <= {pay_date} <= {trade_date}",
                       {"issue_date": str(issue_date), "pay_time": str(pay_date), "trade_date": str(trade_date)})
    detail = f"invoice {issue_date} / pay {pay_date} / trade {trade_date}"
    return Finding("CP-18", "fail", f"order violation: {detail}", {"dates": detail})


def run_te_checks(extractions: dict[str, dict | None]) -> list[Finding]:
    """Run CP-16 + CP-17 + CP-18 for T&E."""
    findings = []
    cp16 = check_cp16(extractions)
    findings.append(cp16)
    if cp16.verdict == "pass":
        findings.append(check_cp17(extractions))
        findings.append(check_cp18(extractions))
    else:
        for cp in ["CP-17", "CP-18"]:
            findings.append(Finding(cp, "needs_review", "skipped: CP-16 not passed"))
    return findings


def findings_to_dicts(findings: list[Finding]) -> list[dict]:
    return [{"cp": f.cp, "verdict": f.verdict, "detail": f.detail, "evidence": f.evidence} for f in findings]
