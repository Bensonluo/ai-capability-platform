"""Receipt field extraction rules (anchor + regex); confidence comes from
the supporting OCR line; missing fields stay missing.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from kernel.ocr import OcrLine

_NORMALIZE = str.maketrans({"：": ":", "（": "(", "）": ")", " ": "", "　": ""})

RE_ORDER_NO = re.compile(r"订单编号:(OD\d{10,18}|\d{10,20})")
RE_DATE = re.compile(r"下单日期:(\d{4})年(\d{1,2})月(\d{1,2})日")
RE_VENDOR = re.compile(r"商户名称:(\S+)")
# primary total anchor; the loose variant is a fallback
RE_TOTAL = re.compile(r"实付金额:[¥￥]?(\d[\d,]*(?:\.\d{1,2})?)")
RE_TOTAL_LOOSE = re.compile(r"实付:[¥￥]?(\d[\d,]*(?:\.\d{1,2})?)")


@dataclass(frozen=True, slots=True)
class FieldHit:
    name: str
    value: str
    confidence: float
    line: OcrLine


def _norm(text: str) -> str:
    return text.translate(_NORMALIZE)


def _first(lines: list[OcrLine], pattern: re.Pattern) -> FieldHit | None:
    for line in lines:
        m = pattern.search(_norm(line.text))
        if m:
            return FieldHit("value", m.group(1), line.score, line)
    return None


def _order_date(lines: list[OcrLine]) -> FieldHit | None:
    hit = _first(lines, RE_DATE)
    if hit is None:
        return None
    m = RE_DATE.search(_norm(hit.line.text))
    y, mo, d = m.groups()
    return FieldHit("value", f"{y}-{int(mo):02d}-{int(d):02d}", hit.confidence, hit.line)


def extract_receipt_fields(lines: list[OcrLine], page_w: int, page_h: int) -> list[FieldHit]:
    """Extract order_no/order_date/vendor/total_amount from OCR lines."""
    hits: list[FieldHit] = []
    for name, fn in (
        ("order_no", lambda: _first(lines, RE_ORDER_NO)),
        ("order_date", lambda: _order_date(lines)),
        ("vendor", lambda: _first(lines, RE_VENDOR)),
        ("total_amount", lambda: _first(lines, RE_TOTAL) or _first(lines, RE_TOTAL_LOOSE)),
    ):
        hit = fn()
        if hit:
            hits.append(FieldHit(name, hit.value, hit.confidence, hit.line))
    hits.sort(key=lambda h: (round(h.line.y0 / 8), h.line.x0))
    return hits
