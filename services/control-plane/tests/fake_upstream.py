"""In-process stand-in for a capability backend: a real HTTP server.

Worker tests point a backend row at it instead of monkeypatching the HTTP
seam, so the worker's real client, URL, timeouts and cancellation run.
"""

import asyncio

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


class FakeUpstream:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.in_flight = 0
        self.max_in_flight = 0
        self.delay = 0.0
        self.status_code = 200
        # when set, every request blocks until the event is released
        self.gate: asyncio.Event | None = None
        self.port: int | None = None

        app = FastAPI()

        @app.post("/predict")
        async def predict(request: Request):
            self.requests.append(
                {
                    "path": request.url.path,
                    "body": await request.json(),
                    "consumer": request.headers.get("x-consumer-name"),
                }
            )
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            try:
                if self.gate is not None:
                    await self.gate.wait()
                elif self.delay:
                    await asyncio.sleep(self.delay)
                return JSONResponse(
                    status_code=self.status_code,
                    content={"ok": self.status_code < 400, "served": len(self.requests)},
                )
            finally:
                self.in_flight -= 1

        self.app = app
        self._server: uvicorn.Server | None = None
        self._task: asyncio.Task | None = None

    async def start(self) -> "FakeUpstream":
        config = uvicorn.Config(
            self.app,
            host="127.0.0.1",
            port=0,
            log_level="warning",
            lifespan="off",
            timeout_graceful_shutdown=2,
        )
        self._server = uvicorn.Server(config)
        self._task = asyncio.create_task(self._server.serve())
        while not self._server.started:
            await asyncio.sleep(0.01)
        assert self._server.servers
        self.port = self._server.servers[0].sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        if self.gate is not None:
            self.gate.set()  # release a blocked request so the server can exit
        if self._server is not None:
            self._server.should_exit = True
        if self._task is not None:
            await self._task
