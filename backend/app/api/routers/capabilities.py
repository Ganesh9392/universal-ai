"""Capability registry admin API. New capabilities can only reference handlers already implemented in code."""
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_principal, require
from app.api.serialize import row, rows
from app.capabilities.discovery import search
from app.capabilities.registry import (HANDLERS, get_version, parse_manifest, published_manifests, register,
                                       run_tests, test_version, transition)
from app.contracts.capability import LifecycleStatus
from app.contracts.types import TYPES
from app.identity.principal import Principal
from app.persistence.audit import audit
from app.persistence.models import CapabilityVersion

router = APIRouter(prefix="/capabilities", tags=["capabilities"])


class StatusChange(BaseModel):
    status: LifecycleStatus


@router.get("")
def list_capabilities(p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> list[dict]:
    vs = db.scalars(select(CapabilityVersion).order_by(CapabilityVersion.capability_id, CapabilityVersion.version)).all()
    return rows(vs)


@router.get("/search")
def search_capabilities(q: str = Query(min_length=1, max_length=200), p: Principal = Depends(get_principal),
                        db: Session = Depends(get_db, scope="function")) -> list[dict]:
    return search(published_manifests(db), q)


@router.get("/types")
def semantic_types(p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> list[dict]:
    from app.capabilities.registry import published_manifests as _pm
    return [{"name": t.name, "description": t.description, "base_input": t.base_input, "sensitive": t.sensitive,
             "producers": sorted(m.key for m in _published if t.name in m.produces)}
            for _published in [_pm(db)] for t in TYPES.values()]


@router.get("/handlers")
def handlers(p: Principal = Depends(require("capability.manage"))) -> list[dict]:
    return [{"key": k, "description": h.description} for k, h in sorted(HANDLERS.items())]


@router.get("/{capability_id}")
def get_capability(capability_id: str, version: str | None = None, p: Principal = Depends(get_principal),
                   db: Session = Depends(get_db, scope="function")) -> dict:
    return row(get_version(db, capability_id, version))


@router.post("/validate")
def validate_manifest(manifest: dict, p: Principal = Depends(require("capability.manage"))) -> dict:
    m = parse_manifest(manifest)
    ok, checks = run_tests(m)
    return {"ok": ok, "manifest": m.model_dump(mode="json"), "checks": [c.model_dump() for c in checks]}


@router.post("")
def create_capability(manifest: dict, p: Principal = Depends(require("capability.manage")),
                      db: Session = Depends(get_db, scope="function")) -> dict:
    r = register(db, manifest, p.user_id)
    audit(db, org_id=p.org_id, user_id=p.user_id, action="capability.register", target_type="capability",
          target_id=f"{r.capability_id}@{r.version}")
    return row(r)


@router.post("/{capability_id}/{version}/test")
def test_capability(capability_id: str, version: str, p: Principal = Depends(require("capability.manage")),
                    db: Session = Depends(get_db, scope="function")) -> dict:
    r = test_version(db, get_version(db, capability_id, version))
    audit(db, org_id=p.org_id, user_id=p.user_id, action="capability.test", target_type="capability",
          target_id=f"{capability_id}@{version}", detail={"result": r.test_status})
    return row(r)


@router.post("/{capability_id}/{version}/status")
def change_status(capability_id: str, version: str, body: StatusChange,
                  p: Principal = Depends(require("capability.manage")), db: Session = Depends(get_db, scope="function")) -> dict:
    r = transition(db, get_version(db, capability_id, version), body.status)
    audit(db, org_id=p.org_id, user_id=p.user_id, action="capability.status", target_type="capability",
          target_id=f"{capability_id}@{version}", detail={"status": body.status.value})
    return row(r)
