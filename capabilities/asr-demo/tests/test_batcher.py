"""Dynamic batcher tests: correctness, batching behavior, error propagation, backpressure."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from framework.batcher import BackpressureError, DynamicBatcher


def test_batches_and_returns() -> None:
    async def run() -> None:
        seen_batches: list[int] = []

        def fake_batch(reqs: list[int]) -> list[int]:
            seen_batches.append(len(reqs))
            return [r * 2 for r in reqs]

        batcher = DynamicBatcher(fake_batch, max_batch=8, max_delay_ms=30)  # type: ignore[arg-type]
        results = await asyncio.gather(*(batcher.submit(i) for i in range(50)))
        assert results == [i * 2 for i in range(50)]
        assert max(seen_batches) <= 8
        # Concurrent submits should produce at least one real batch (>1)
        assert any(b > 1 for b in seen_batches), seen_batches

    asyncio.run(run())


def test_error_propagates_to_callers() -> None:
    async def run() -> None:
        def boom(reqs: list[int]) -> list[int]:
            raise RuntimeError("gpu oom")

        batcher = DynamicBatcher(boom, max_batch=4, max_delay_ms=10)  # type: ignore[arg-type]
        results = await asyncio.gather(batcher.submit(1), batcher.submit(2), return_exceptions=True)
        assert all(isinstance(r, RuntimeError) for r in results)

    asyncio.run(run())


def test_backpressure_when_queue_full() -> None:
    async def run() -> None:
        import time

        def slow_batch(reqs: list[int]) -> list[int]:
            time.sleep(0.2)  # slow batch: worker busy, new requests queue up
            return reqs

        batcher = DynamicBatcher(slow_batch, max_batch=2, max_delay_ms=10, max_queue=1)  # type: ignore[arg-type]
        t1 = asyncio.create_task(batcher.submit(1))  # taken by worker; slow batch starts
        await asyncio.sleep(0.05)
        t2 = asyncio.create_task(batcher.submit(2))  # fills the last queue slot
        await asyncio.sleep(0.05)
        with pytest.raises(BackpressureError):
            await batcher.submit(3)                  # queue full -> immediate backpressure
        assert await t1 == 1
        assert await t2 == 2

    asyncio.run(run())
