"""Dynamic batcher: groups concurrent single requests into small batches
for kernel.batch_predict.

BentoML native batchable targets tensor inputs; this implementation works
with arbitrary pydantic JSON contracts.
"""
from __future__ import annotations

import asyncio
from typing import Awaitable, Callable, Generic, TypeVar

from pydantic import BaseModel

ReqT = TypeVar("ReqT", bound=BaseModel)
RespT = TypeVar("RespT", bound=BaseModel)


class BackpressureError(RuntimeError):
    """Batch queue is full; caller should return 429/503."""


class DynamicBatcher(Generic[ReqT, RespT]):
    def __init__(
        self,
        batch_fn: Callable[[list[ReqT]], list[RespT]],
        max_batch: int = 16,
        max_delay_ms: int = 50,
        max_queue: int = 256,
    ) -> None:
        self._batch_fn = batch_fn
        self._max_batch = max(1, max_batch)
        self._max_delay_s = max_delay_ms / 1000.0
        self._queue: asyncio.Queue[tuple[ReqT, asyncio.Future]] = asyncio.Queue(maxsize=max_queue)
        self._worker_task: asyncio.Task | None = None

    async def submit(self, req: ReqT) -> RespT:
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.get_running_loop().create_task(self._worker())
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        try:
            self._queue.put_nowait((req, fut))
        except asyncio.QueueFull as e:
            raise BackpressureError(f"batch queue full (maxsize={self._queue.maxsize})") from e
        return await fut

    async def _worker(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            batch: list[tuple[ReqT, asyncio.Future]] = [await self._queue.get()]
            deadline = loop.time() + self._max_delay_s
            while len(batch) < self._max_batch:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    break
                try:
                    batch.append(await asyncio.wait_for(self._queue.get(), timeout=remaining))
                except asyncio.TimeoutError:
                    break
            try:
                results = await asyncio.to_thread(self._batch_fn, [req for req, _ in batch])
                for (_, fut), resp in zip(batch, results):
                    if not fut.done():
                        fut.set_result(resp)
            except Exception as e:  # noqa: BLE001 - batch failure propagates to every request
                for _, fut in batch:
                    if not fut.done():
                        fut.set_exception(e)
