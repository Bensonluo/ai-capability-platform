"""llm-demo contract: streaming text generation (SSE/NDJSON frames)."""
from __future__ import annotations

from pydantic import BaseModel, Field


class LlmDemoRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000, description="用户提问")
    max_tokens: int = Field(default=64, ge=1, le=256, description="最大生成帧数")


class LlmDemoStreamFrame(BaseModel):
    """One stream frame: delta text plus its index."""

    delta: str
    index: int
