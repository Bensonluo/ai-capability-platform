"""llm-demo streaming kernel tests."""
from __future__ import annotations

import asyncio

import pytest

from kernel.llm_demo import LlmDemo
from schemas import LlmDemoRequest


@pytest.fixture
def kernel() -> LlmDemo:
    return LlmDemo()


def _frames(kernel, prompt: str, max_tokens: int = 64) -> list[str]:
    async def run() -> list[str]:
        return [f async for f in kernel.stream_predict(LlmDemoRequest(prompt=prompt, max_tokens=max_tokens))]
    return asyncio.run(run())


def test_stream_yields_frames(kernel):
    frames = _frames(kernel, "平台是什么")
    assert len(frames) > 10
    assert all(isinstance(f, str) and f for f in frames)


def test_stream_deterministic(kernel):
    """Same input -> same frames (deterministic mock)."""
    a = "".join(_frames(kernel, "退货政策"))
    b = "".join(_frames(kernel, "退货政策"))
    assert a == b


def test_max_tokens_cap(kernel):
    frames = _frames(kernel, "平台是什么", max_tokens=4)
    assert len("".join(frames)) <= 8  # max_tokens * 2 chars


def test_full_text_coherent(kernel):
    text = "".join(_frames(kernel, "发货时效"))
    assert "平台" in text and "能力" in text
