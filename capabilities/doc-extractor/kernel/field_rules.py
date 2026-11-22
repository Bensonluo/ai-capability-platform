"""Document field extraction rules, dispatched by doc_type.

Each document type (invoice | bank_slip | payment_voucher) has its own
anchor+regex field table. Rules are deterministic and explainable; each
hit carries (value, confidence, bbox) where confidence is the supporting
OCR line score. doc_type requires both key features to match; otherwise
"unknown" with empty fields (declared failure, never fabricated).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from kernel.ocr import OcrLine

# normalize fullwidth colons/whitespace before applying rules
_NORMALIZE = str.maketrans({"：": ":", "（": "(", "）": ")", " ": "", "　": ""})
_MONEY_TRANS = str.maketrans({"，": "", "￥": "¥"})

RE_INVOICE_NO = re.compile(r"发票号码:(\d{8,20})")
RE_BARE_20D = re.compile(r"\b(\d{20})\b")
RE_DATE = re.compile(r"开票日期:(\d{4})年(\d{1,2})月(\d{1,2})日")
# the currency symbol is OCR-unstable; allow any non-digit there
RE_TOTAL_XIAOXIE = re.compile(r"价税合计\(小写\):?\D{0,2}([\d,]+(?:\.\d{1,2})?)")
RE_ITEM_NAME = re.compile(r"项目名称:(.+?)\(")
RE_TAX_NO = re.compile(r"(?:统一社会信用代码/纳税人识别号|纳税人识别号|统一社会信用代码):([0-9A-Z]{18})")
RE_PARTY_NAME = re.compile(r"(购买方|销售方)名称:(\S+)")
PARTY_EN = {"购买方": "buyer", "销售方": "seller"}
RE_SECTION = re.compile(r"(购买方|销售方)")


@dataclass(frozen=True, slots=True)
class FieldHit:
    name: str
    value: str
    confidence: float
    line: OcrLine  # supporting line (bbox source)


def _norm(text: str) -> str:
    return text.translate(_NORMALIZE)


def _bbox(line: OcrLine, page_w: int, page_h: int) -> tuple[float, float, float, float]:
    """Absolute coords -> normalized 0-1 (preprocess scales proportionally)."""
    return (
        max(0.0, line.x0 / page_w),
        max(0.0, line.y0 / page_h),
        min(1.0, (line.x1 - line.x0) / page_w),
        min(1.0, (line.y1 - line.y0) / page_h),
    )


def _first_hit(lines: list[OcrLine], pattern: re.Pattern, group: int = 1) -> FieldHit | None:
    for line in lines:
        m = pattern.search(_norm(line.text))
        if m:
            return FieldHit("value", m.group(group), line.score, line)
    return None


def _invoice_no(lines: list[OcrLine]) -> FieldHit | None:
    hit = _first_hit(lines, RE_INVOICE_NO)
    if hit:
        return hit
    # variant: the number on its own line (20 digits); require high confidence
    for line in lines:
        m = RE_BARE_20D.search(_norm(line.text))
        if m and line.score > 0.8:
            return FieldHit("value", m.group(1), line.score, line)
    return None


def _issue_date(lines: list[OcrLine]) -> FieldHit | None:
    hit = _first_hit(lines, RE_DATE)
    if hit is None:
        return None
    m = RE_DATE.search(_norm(hit.line.text))
    y, mo, d = m.groups()
    normalized = FieldHit(
        name="value",
        value=f"{y}-{int(mo):02d}-{int(d):02d}",
        confidence=hit.confidence,
        line=hit.line,
    )
    return normalized


def _total_amount(lines: list[OcrLine]) -> FieldHit | None:
    for line in lines:
        m = RE_TOTAL_XIAOXIE.search(_norm(line.text).translate(_MONEY_TRANS))
        if m:
            value = m.group(1).replace(",", "")
            return FieldHit("value", f"{float(value):.2f}", line.score, line)
    return None


def _tax_numbers(lines: list[OcrLine]) -> list[FieldHit]:
    hits: list[FieldHit] = []
    # scan top-down; a tax number belongs to the nearest party anchor above
    current_party = ""
    for line in lines:
        norm = _norm(line.text)
        sec = RE_SECTION.search(norm)
        if sec and "名称" not in norm.split(":")[0]:
            current_party = sec.group(1)
        m = RE_TAX_NO.search(norm)
        if m:
            party = current_party or ("购买方" if len(hits) == 0 else "销售方")
            hits.append(FieldHit(f"{PARTY_EN.get(party, party)}_tax_no", m.group(1), line.score, line))
    return hits


def _party_names(lines: list[OcrLine]) -> list[FieldHit]:
    hits: list[FieldHit] = []
    for line in lines:
        m = RE_PARTY_NAME.search(_norm(line.text))
        if m:
            hits.append(FieldHit(f"{PARTY_EN[m.group(1)]}_name", m.group(2), line.score, line))
    return hits


def _item_name(lines: list[OcrLine]) -> FieldHit | None:
    """Item name: cut before the unit parenthesis."""
    hit = _first_hit(lines, RE_ITEM_NAME)
    if hit is None:
        return None
    m = RE_ITEM_NAME.search(_norm(hit.line.text))
    return FieldHit("value", m.group(1).strip(), hit.confidence, hit.line)


def extract_fields(lines: list[OcrLine], page_w: int, page_h: int) -> tuple[str, list[dict]]:
    """Main entry: OCR lines -> (doc_type, fields), reading-order sorted."""
    singles = {
        "invoice_no": _invoice_no(lines),
        "issue_date": _issue_date(lines),
        "total_amount": _total_amount(lines),
        "item_name": _item_name(lines),
    }
    if singles["invoice_no"] is None or singles["total_amount"] is None:
        return "unknown", []

    fields: list[dict] = []
    for name, hit in singles.items():
        if hit is None:
            continue
        x, y, w, h = _bbox(hit.line, page_w, page_h)
        fields.append(
            {"name": name, "value": hit.value, "confidence": round(hit.confidence, 4),
             "x": x, "y": y, "w": w, "h": h}
        )
    for hit in _tax_numbers(lines) + _party_names(lines):
        x, y, w, h = _bbox(hit.line, page_w, page_h)
        fields.append(
            {"name": hit.name, "value": hit.value, "confidence": round(hit.confidence, 4),
             "x": x, "y": y, "w": w, "h": h}
        )
    fields.sort(key=lambda f: (f["y"], f["x"]))
    return "invoice", fields

# ---- bank_slip -----------------------------------------------------------

RE_TRADE_DATE = re.compile(r"交易日期:(\d{4})-(\d{1,2})-(\d{1,2})")
RE_PAYER = re.compile(r"付款人:(\S+)")
RE_PAYEE = re.compile(r"收款人:(\S+)")
RE_SERIAL = re.compile(r"交易流水号:(\d{16,40})")
RE_AMOUNT_LABELED = re.compile(r"交易金额:[¥￥]?\D{0,2}([\d,]+(?:\.\d{1,2})?)")


def _trade_date(lines: list[OcrLine]) -> FieldHit | None:
    hit = _first_hit(lines, RE_TRADE_DATE)
    if hit is None:
        return None
    m = RE_TRADE_DATE.search(_norm(hit.line.text))
    y, mo, d = m.groups()
    return FieldHit("value", f"{y}-{int(mo):02d}-{int(d):02d}", hit.confidence, hit.line)


def _bank_slip_fields(lines: list[OcrLine], page_w: int, page_h: int) -> tuple[str, list[dict]]:
    singles = {
        "trade_date": _trade_date(lines),
        "payer": _first_hit(lines, RE_PAYER),
        "payee": _first_hit(lines, RE_PAYEE),
        "total_amount": _first_hit(lines, RE_AMOUNT_LABELED),
        "serial_no": _first_hit(lines, RE_SERIAL),
    }
    # gate: serial + amount must both match; otherwise unknown
    if singles["serial_no"] is None or singles["total_amount"] is None:
        return "unknown", []
    return "bank_slip", _materialize(singles, page_w, page_h)


# ---- payment_voucher -----------------------------------------------------

RE_PAY_TIME = re.compile(r"支付时间:(\d{4})-(\d{1,2})-(\d{1,2})((\d{1,2}):(\d{1,2}))?")
RE_MERCHANT = re.compile(r"商户全称:(\S+)")
RE_VOUCHER_NO = re.compile(r"交易单号:(\d{16,40})")
RE_PAY_CHANNEL = re.compile(r"支付方式:(\S+)")
RE_STANDALONE_AMOUNT = re.compile(r"^[¥￥]\s*([\d,]+(?:\.\d{1,2})?)$")


def _voucher_total(lines: list[OcrLine]) -> FieldHit | None:
    # voucher layout: the amount is a standalone line with no label anchor
    for line in lines:
        m = RE_STANDALONE_AMOUNT.match(_norm(line.text).translate(_MONEY_TRANS))
        if m:
            return FieldHit("value", f"{float(m.group(1).replace(',', '')):.2f}", line.score, line)
    return None


def _pay_time(lines: list[OcrLine]) -> FieldHit | None:
    """Pay time: date plus optional hh:mm captured as groups."""
    hit = _first_hit(lines, RE_PAY_TIME)
    if hit is None:
        return None
    m = RE_PAY_TIME.search(_norm(hit.line.text))
    y, mo, d, _whole, hh, mm = m.groups()
    value = f"{y}-{int(mo):02d}-{int(d):02d}"
    if hh is not None and mm is not None:
        value += f" {int(hh):02d}:{int(mm):02d}"
    return FieldHit("value", value, hit.confidence, hit.line)


def _payment_voucher_fields(lines: list[OcrLine], page_w: int, page_h: int) -> tuple[str, list[dict]]:
    singles = {
        "pay_time": _pay_time(lines),
        "merchant": _first_hit(lines, RE_MERCHANT),
        "total_amount": _voucher_total(lines),
        "voucher_no": _first_hit(lines, RE_VOUCHER_NO),
        "pay_channel": _first_hit(lines, RE_PAY_CHANNEL),
    }
    if singles["voucher_no"] is None or singles["total_amount"] is None:
        return "unknown", []
    return "payment_voucher", _materialize(singles, page_w, page_h)


def _materialize(singles: dict, page_w: int, page_h: int) -> list[dict]:
    fields: list[dict] = []
    for name, hit in singles.items():
        if hit is None:
            continue
        x, y, w, h = _bbox(hit.line, page_w, page_h)
        fields.append(
            {"name": name, "value": hit.value, "confidence": round(hit.confidence, 4),
             "x": x, "y": y, "w": w, "h": h}
        )
    fields.sort(key=lambda f: (f["y"], f["x"]))
    return fields


# ---- doc_type registry ---------------------------------------------------

EXTRACTORS = {
    "invoice": extract_fields,
    "bank_slip": _bank_slip_fields,
    "payment_voucher": _payment_voucher_fields,
}

