"""FastAPI application: versioned API under /api/v1, worker lifecycle, error mapping, correlation IDs."""
from __future__ import annotations

import socket
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.deps import CorrelationMiddleware, platform_error_handler, unhandled_error_handler
from app.api.routers import admin, auth, capabilities, conversations, files, health, knowledge, models, tasks
from app.core.config import get_settings
from app.core.exceptions import PlatformError
from app.core.logging import configure_logging, get_logger
from app.persistence.database import Base, db_session, get_engine

log = get_logger("app")


def init_database() -> None:
    """SQLite (local dev/tests) is created directly; PostgreSQL is migrated with Alembic (`alembic upgrade head`)."""
    settings = get_settings()
    if settings.database_url.startswith("sqlite"):
        Base.metadata.create_all(get_engine())
    if settings.seed_on_startup:
        from app.seed import seed_all
        with db_session() as db:
            log.info("seed", extra={"ctx": seed_all(db)})


@asynccontextmanager
async def lifespan(app: FastAPI):  # noqa: ANN201
    configure_logging(get_settings().log_level)
    init_database()
    app.state.worker = None
    if get_settings().run_worker_in_api:
        from app.runtime.engine import Worker
        w = Worker(f"api-{socket.gethostname()}", get_settings().worker_poll_seconds, get_settings().worker_threads)
        w.start()
        app.state.worker = w
    yield
    if app.state.worker:
        app.state.worker.stop()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="Meridian Execution Platform API", version="0.1.0", lifespan=lifespan,
                  docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None)
    app.add_middleware(CorrelationMiddleware)
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origin_list, allow_credentials=False,
                       allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                       allow_headers=["Authorization", "Content-Type", "X-Request-ID"], expose_headers=["X-Request-ID"])
    app.add_exception_handler(PlatformError, platform_error_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)
    for r in (health, auth, conversations, tasks, files, capabilities, knowledge, models, admin):
        app.include_router(r.router, prefix="/api/v1")
    return app


app = create_app()
