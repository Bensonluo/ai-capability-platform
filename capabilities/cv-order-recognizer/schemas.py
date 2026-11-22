"""Order receipt recognition contract.

Input: a receipt image (base64). Output: order number, total amount,
structured fields and normalized bounding boxes.
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class RecognizedField(BaseModel):
    """One recognized key-value field."""

    name: str = Field(examples=["total_amount"])
    value: str = Field(examples=["123.45"])
    confidence: float = Field(ge=0, le=1, examples=[0.97])


class OrderRecognizeRequest(BaseModel):
    image_b64: str = Field(min_length=8, description="订单/小票图片，base64 编码")
    locale: str = Field(default="zh-CN", description="语言/地区，影响字段解析策略")


class DetectedBox(BaseModel):
    """Normalized 0-1 bbox for front-end overlay."""

    label: str = Field(examples=["order_no"])
    x: float = Field(ge=0, le=1, description="框左上角 x（归一化）")
    y: float = Field(ge=0, le=1, description="框左上角 y（归一化）")
    w: float = Field(ge=0, le=1, description="框宽（归一化）")
    h: float = Field(ge=0, le=1, description="框高（归一化）")
    confidence: float = Field(ge=0, le=1, examples=[0.93])


class OrderRecognizeResponse(BaseModel):
    order_no: str = Field(description="订单号（识别不到时为空串）")
    total_amount: float = Field(ge=0, description="订单总金额（元）")
    currency: str = Field(default="CNY")
    fields: list[RecognizedField] = Field(default_factory=list, description="其余结构化字段")
    boxes: list[DetectedBox] = Field(
        default_factory=list, description="关键信息定位框（归一化坐标，供前端画框）"
    )
    model_version: str
    latency_ms: float
