"""doc-extractor contract: document field extraction.

Normalized 0-1 bboxes match the cv-order-recognizer box shape. doc_type
covers the three-document set (invoice | bank_slip | payment_voucher);
extraction failure is reported as doc_type="unknown" with empty fields.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ExtractedField(BaseModel):
    """One extracted field: value, confidence, normalized 0-1 bbox."""

    name: str = Field(examples=["invoice_no"])
    value: str = Field(examples=["60227680402501652580"])
    confidence: float = Field(ge=0, le=1, examples=[0.99])
    x: float = Field(ge=0, le=1, description="框左上角 x(归一化)")
    y: float = Field(ge=0, le=1)
    w: float = Field(ge=0, le=1)
    h: float = Field(ge=0, le=1)


class DocExtractRequest(BaseModel):
    image_b64: str = Field(min_length=8, description="单据图片,base64 编码(JPEG/PNG)")
    doc_type: Literal["invoice", "bank_slip", "payment_voucher"] = Field(
        default="invoice",
        description="材料类型:T&E 三单体系 —— invoice 发票 / bank_slip 银行水单 /"
        " payment_voucher 支付凭证(0.2.0 起三类型全实现)",
    )
    locale: str = Field(default="zh-CN", description="语言/地区,影响识别策略")


class DocExtractResponse(BaseModel):
    doc_type: str = Field(description="判定结果:invoice 或 unknown(特征不足,拒绝猜测)")
    fields: list[ExtractedField] = Field(default_factory=list)
    model_version: str
    latency_ms: float
