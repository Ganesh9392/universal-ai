"""Liveness/readiness. Readiness reports real dependency checks; nothing here is simulated."""
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.core.config import get_settings
from app.integrations.storage import get_store
from app.persistence.database import db_session

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
def live() -> dict:
    return {"status": "ok"}


@router.get("/ready")
def ready(request: Request) -> JSONResponse:
    checks = {}
    try:
        with db_session() as db:
            db.execute(text("SELECT 1"))
        checks["database"] = {"ok": True, "dialect": get_settings().database_url.split(":")[0]}
    except Exception as exc:  # noqa: BLE001
        checks["database"] = {"ok": False, "error": type(exc).__name__}
    try:
        checks["object_storage"] = {"ok": True, **get_store().health()}
    except Exception as exc:  # noqa: BLE001
        checks["object_storage"] = {"ok": False, "error": type(exc).__name__}
    worker = getattr(request.app.state, "worker", None)
    checks["worker"] = {"ok": worker is not None or not get_settings().run_worker_in_api,
                        "in_process": worker is not None,
                        "last_heartbeat": worker.last_heartbeat.isoformat() if worker and worker.last_heartbeat
                        else None}
    ok = all(c["ok"] for c in checks.values())
    return JSONResponse(status_code=200 if ok else 503, content={"status": "ready" if ok else "degraded",
                                                                 "checks": checks})
