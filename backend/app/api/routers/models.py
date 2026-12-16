"""Model profiles. Secrets are referenced by environment-variable name only; keys are never stored or returned."""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_db, require
from app.api.serialize import row
from app.contracts.outcome import DataSensitivity
from app.core.exceptions import ConfigurationError, NotFoundError
from app.identity.principal import Principal
from app.intelligence.model_gateway import build_provider
from app.persistence.audit import audit
from app.persistence.models import ModelProfile, ModelUsage

router = APIRouter(prefix="/models", tags=["models"])


class ProfilePatch(BaseModel):
    enabled: bool | None = None
    priority: int | None = Field(default=None, ge=0, le=10000)
    max_sensitivity: DataSensitivity | None = None


@router.get("/profiles")
def profiles(p: Principal = Depends(require("model.manage")), db: Session = Depends(get_db, scope="function")) -> list[dict]:
    out = []
    for m in db.scalars(select(ModelProfile).order_by(ModelProfile.priority)):
        calls = db.scalar(select(func.count()).select_from(ModelUsage).where(ModelUsage.profile_id == m.id))
        out.append({**row(m), "usage_calls": calls})
    return out


@router.patch("/profiles/{profile_id}")
def patch_profile(profile_id: str, body: ProfilePatch, p: Principal = Depends(require("model.manage")),
                  db: Session = Depends(get_db, scope="function")) -> dict:
    m = db.get(ModelProfile, profile_id)
    if m is None:
        raise NotFoundError("Model profile not found")
    changes = body.model_dump(exclude_none=True, mode="json")
    for k, v in changes.items():
        setattr(m, k, v)
    audit(db, org_id=p.org_id, user_id=p.user_id, action="model.update", target_type="model_profile",
          target_id=m.id, detail=changes)
    return row(m)


@router.post("/profiles/{profile_id}/health")
def health(profile_id: str, p: Principal = Depends(require("model.manage")), db: Session = Depends(get_db, scope="function")) -> dict:
    """Real configuration/connectivity check (no generation request is made)."""
    m = db.get(ModelProfile, profile_id)
    if m is None:
        raise NotFoundError("Model profile not found")
    try:
        result = build_provider(m).health()
    except ConfigurationError as exc:
        result = {"ok": False, "error": exc.message}
    m.last_health = result
    return result
