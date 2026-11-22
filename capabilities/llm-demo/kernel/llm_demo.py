"""llm-demo streaming kernel: a deterministic mock generator.

Replace with a real model behind stream_predict(); the deterministic
variant keeps the demo regression-testable.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import Any

from kernel.base import BaseKernel
from schemas import LlmDemoRequest

ANSWER_TEMPLATE = (
    "根据平台知识库，针对您的问题「{prompt}」的解答如下："
    "本平台提供统一的 AI 能力接入（鉴权、限流、计量、监控），"
    "算法团队按移交规范交付内核，工厂负责工程化与 SLA。"
    "如需进一步帮助，请查阅能力目录中的接口文档。"
)


class LlmDemo(BaseKernel[LlmDemoRequest, None]):
    name = "llm-demo"
    version = "0.1.0"
    RequestModel = LlmDemoRequest

    def load(self) -> None:
        pass  # no weights to load

    def warmup(self, n: int = 1) -> None:
        """No warmup needed (mock has no weights)."""
        pass  # noqa: WPS420

    def sample_input(self) -> dict[str, Any]:
        return {"prompt": "平台是什么"}

    async def stream_predict(self, req: LlmDemoRequest) -> AsyncGenerator[str]:
        """Yield incremental text frames at a fixed cadence."""
        answer = ANSWER_TEMPLATE.format(prompt=req.prompt)
        for i, ch in enumerate(answer[: req.max_tokens * 2]):
            yield ch
            await asyncio.sleep(0.02)

    def predict(self, req: LlmDemoRequest):
        raise NotImplementedError("streaming only; use stream_predict")
