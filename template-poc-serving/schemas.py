"""Capability contract: the single source of truth for input/output.

OpenAPI docs are generated from this file; validation, eval datasets and
replay tooling all rely on these schemas.
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class Detection(BaseModel):
    label: str = Field(..., description="类别标签")
    score: float = Field(..., ge=0.0, le=1.0, description="置信度")
    box: list[float] = Field(..., min_length=4, max_length=4, description="边界框 [x1, y1, x2, y2]")


class DetectRequest(BaseModel):
    image_b64: str = Field(..., min_length=8, description="Base64 编码的图像数据")
    threshold: float = Field(0.5, ge=0.0, le=1.0, description="置信度过滤阈值")


class DetectResponse(BaseModel):
    detections: list[Detection] = Field(default_factory=list)
    image_width: int = Field(..., ge=0)
    image_height: int = Field(..., ge=0)
    model_version: str = Field(..., description="产生本次结果的模型版本，用于问题追溯")
    latency_ms: float = Field(..., ge=0.0, description="内核推理耗时（不含排队）")
