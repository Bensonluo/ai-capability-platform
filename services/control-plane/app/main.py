"""Application factory."""

import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware

from app.api.auth import router as auth_router
from app.api.backends import router as backends_router
from app.api.capabilities import router as capabilities_router
from app.api.catalog import router as catalog_router
from app.api.dashboard import router as dashboard_router
from app.api.health import router as health_router
from app.api.jobs import router as jobs_router
from app.api.keys import router as keys_router
from app.api.ops import router as ops_router
from app.api.subscriptions import router as subscriptions_router
from app.api.tasks import router as tasks_router
from app.api.tenants import router as tenants_router
from app.api.tenants import workspaces_router
from app.api.uploads import router as uploads_router
from app.api.usage import router as usage_router
from app.config import get_settings

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Startup reconcile: re-push routes + consumers to the gateway.

    Covers etcd loss / deleted CRs; failure does not block startup
    (retry via POST /api/v1/ops/reconcile).
    """
    try:
        from app.api.deps import get_gateway_provider
        from app.db import get_session_factory
        from app.services.keys import KeyCipher
        from app.usage.reconcile import reconcile_gateway

        async with get_session_factory()() as session:
            result = await reconcile_gateway(
                session,
                get_gateway_provider(),
                KeyCipher(get_settings().key_encryption_secret),
            )
        logger.info(
            "startup reconcile done: keys_synced=%d keys_skipped=%d routes_synced=%d",
            result.keys_synced,
            result.keys_skipped,
            result.routes_synced,
        )
    except Exception:
        logger.warning(
            "startup reconcile failed (retry via POST /api/v1/ops/reconcile)",
            exc_info=True,
        )
    # async-job worker: in-process loop, optimistic-lock claiming
    import asyncio

    from app.config import get_settings as _settings
    from app.db import get_session_factory
    from app.services.backends import backend_prober_loop
    from app.services.job_worker import worker_loop

    factory = get_session_factory()
    worker_task = asyncio.create_task(worker_loop(factory, interval_s=2.0))
    prober_task = asyncio.create_task(
        backend_prober_loop(factory, interval_s=float(_settings().prober_interval_s))
    )
    # Application loggers (worker, backends, usage) have no handler under
    # uvicorn; route them to stderr so claims, completions and reclaims are
    # visible. uvicorn's own loggers do not propagate, so nothing is doubled.
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    try:
        yield
    finally:
        worker_task.cancel()
        prober_task.cancel()
        # Let the worker finish its shutdown handling (cancel children, requeue
        # their jobs) before the process goes away.
        with contextlib.suppress(asyncio.CancelledError):
            await worker_task
        with contextlib.suppress(asyncio.CancelledError):
            await prober_task


def create_app() -> FastAPI:
    app = FastAPI(
        title="AI 原子能力平台 Control Plane",
        version="0.1.0",
        docs_url="/docs",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    origins = [o.strip() for o in get_settings().cors_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(catalog_router)
    app.include_router(jobs_router)
    app.include_router(tasks_router)
    app.include_router(uploads_router)
    app.include_router(backends_router)
    app.include_router(keys_router)
    app.include_router(usage_router)
    app.include_router(subscriptions_router)
    app.include_router(tenants_router)
    app.include_router(workspaces_router)
    app.include_router(capabilities_router)
    app.include_router(ops_router)
    app.include_router(dashboard_router)

    @app.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        try:
            from app.metrics import metrics_response

            body, content_type = metrics_response()
        except ImportError:
            body, content_type = b"", "text/plain"
        return Response(content=body, media_type=content_type)

    return app


app = create_app()
