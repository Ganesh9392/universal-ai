from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_principal, require
from app.api.serialize import row, rows
from app.core.exceptions import NotFoundError
from app.evaluation.runner import list_suites, run_suite
from app.identity.principal import Principal, load_principal
from app.persistence.audit import audit
from app.persistence.models import (ApprovalRequest, AuditEvent, EvaluationResult, EvaluationRun, Task, User,
                                    WorkflowPattern)

router = APIRouter(tags=["admin"])


@router.get("/audit")
def audit_log(action: str | None = Query(default=None, max_length=80), limit: int = Query(default=200, le=1000),
              p: Principal = Depends(require("audit.read")), db: Session = Depends(get_db, scope="function")) -> list[dict]:
    q = select(AuditEvent).where(AuditEvent.org_id == p.org_id)
    if action:
        q = q.where(AuditEvent.action.like(f"{action}%"))
    return rows(db.scalars(q.order_by(AuditEvent.created_at.desc()).limit(limit)))


@router.get("/admin/users")
def users(p: Principal = Depends(require("admin.users")), db: Session = Depends(get_db, scope="function")) -> list[dict]:
    out = []
    for u in db.scalars(select(User).where(User.org_id == p.org_id)):
        pu = load_principal(db, u.id)
        out.append({**row(u), "roles": pu.roles, "permissions": sorted(pu.permissions)})
    return out


@router.get("/approvals")
def my_pending_approvals(p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> list[dict]:
    q = (select(ApprovalRequest, Task).join(Task, Task.id == ApprovalRequest.task_id)
         .where(ApprovalRequest.org_id == p.org_id, ApprovalRequest.status == "pending"))
    if not p.is_admin:
        q = q.where(Task.user_id == p.user_id)
    return [{**row(a), "task_title": t.title, "conversation_id": t.conversation_id} for a, t in db.execute(q)]


@router.get("/workflow-patterns")
def patterns(p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> list[dict]:
    out = []
    for w in db.scalars(select(WorkflowPattern).order_by(WorkflowPattern.runs.desc())):
        d = row(w)
        d["success_rate"] = round(w.successes / w.runs, 3) if w.runs else None
        d["avg_latency_ms"] = round(w.total_latency_ms / w.runs) if w.runs else None
        out.append(d)
    return out


class PatternStatus(BaseModel):
    status: str


@router.post("/workflow-patterns/{pattern_id}/status")
def pattern_status(pattern_id: str, body: PatternStatus, p: Principal = Depends(require("capability.manage")),
                   db: Session = Depends(get_db, scope="function")) -> dict:
    """Patterns are only ever promoted by an administrator; the platform never self-publishes them."""
    w = db.get(WorkflowPattern, pattern_id)
    if w is None:
        raise NotFoundError("Pattern not found")
    if body.status not in ("candidate", "published", "retired"):
        raise NotFoundError("Unknown status")
    w.status = body.status
    audit(db, org_id=p.org_id, user_id=p.user_id, action="pattern.status", target_type="workflow_pattern",
          target_id=w.id, detail={"status": body.status})
    return row(w)


@router.get("/evaluations/suites")
def suites(p: Principal = Depends(require("evaluation.run"))) -> list[dict]:
    return list_suites()


@router.get("/evaluations")
def evaluations(p: Principal = Depends(require("evaluation.run")), db: Session = Depends(get_db, scope="function")) -> list[dict]:
    return rows(db.scalars(select(EvaluationRun).order_by(EvaluationRun.started_at.desc()).limit(50)))


@router.get("/evaluations/{evaluation_id}")
def evaluation(evaluation_id: str, p: Principal = Depends(require("evaluation.run")),
               db: Session = Depends(get_db, scope="function")) -> dict:
    ev = db.get(EvaluationRun, evaluation_id)
    if ev is None:
        raise NotFoundError("Evaluation not found")
    return {**row(ev), "results": rows(db.scalars(select(EvaluationResult)
                                                  .where(EvaluationResult.evaluation_run_id == ev.id)))}


@router.post("/evaluations/{suite}/run")
def run_evaluation(suite: str, p: Principal = Depends(require("evaluation.run"))) -> dict:
    """Runs synchronously (the core suite takes a few seconds with the rules provider)."""
    try:
        return run_suite(suite)
    except KeyError:
        raise NotFoundError(f"Unknown suite '{suite}'")
