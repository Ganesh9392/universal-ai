"""Request dependencies: DB session, authenticated principal, correlation IDs, error mapping."""
from __future__ import annotations

import uuid
from typing import Iterator

from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.exceptions import AuthenticationError, PlatformError
from app.core.logging import correlation_id, get_logger
from app.core.security import decode_access_token
from app.identity.principal import Principal, load_principal
from app.persistence.database import session_factory

log = get_logger("api")
_bearer = HTTPBearer(auto_error=False)


def get_db() -> Iterator[Session]:
    db = session_factory()()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def get_principal(creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
                  db: Session = Depends(get_db, scope="function")) -> Principal:
    if creds is None or creds.scheme.lower() != "bearer":
        raise AuthenticationError("Missing bearer token")
    claims = decode_access_token(creds.credentials)
    return load_principal(db, claims["sub"], claims.get("org"))


def require(*permissions: str):  # noqa: ANN201
    def dep(p: Principal = Depends(get_principal)) -> Principal:
        p.require(*permissions)
        return p
    return dep


class CorrelationMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):  # noqa: ANN001, ANN201
        cid = request.headers.get("x-request-id") or uuid.uuid4().hex
        token = correlation_id.set(cid[:64])
        try:
            response = await call_next(request)
        finally:
            correlation_id.reset(token)
        response.headers["X-Request-ID"] = cid[:64]
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response


async def platform_error_handler(_: Request, exc: PlatformError) -> JSONResponse:
    return JSONResponse(status_code=exc.http_status, content={"error": exc.to_dict(),
                                                              "correlation_id": correlation_id.get()})


async def unhandled_error_handler(_: Request, exc: Exception) -> JSONResponse:
    log.exception("unhandled error")
    return JSONResponse(status_code=500, content={"error": {"code": "internal_error",
                                                            "message": "Internal server error"},
                                                  "correlation_id": correlation_id.get()})
