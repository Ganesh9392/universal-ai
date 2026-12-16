"""Task inspector API: contract, plan, run, approvals, evidence, results, and the live event stream."""
import asyncio
import json
import time

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_principal
from app.api.serialize import row, rows
from app.capabilities.registry import published_manifests
from app.compiler.validator import validate_graph
from app.contracts.execution import TERMINAL, ExecState
from app.contracts.workflow_ir import WorkflowGraph
from app.core.exceptions import NotFoundError
from app.identity.principal import Principal
from app.persistence.database import db_session
from app.persistence.models import (ApprovalRequest, Artifact, CompensationRecord, EvidenceReceipt,
                                    ExternalOperationRecord, NodeRun, OutcomeContractRow, RetryRecord, RunCheckpoint,
                                    RunEvent, Task, VerificationResultRow, WorkflowRun, WorkflowVersion)
from app.policy.engine import preflight
from app.runtime import engine
from app.tasks.service import (current_contract, current_workflow, get_task_checked, run_plan, save_edited_plan)

router = APIRouter(prefix="/tasks", tags=["tasks"])


class PlanEdit(BaseModel):
    graph: dict


class Decision(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


def _bundle(db: Session, p: Principal, task: Task) -> dict:
    contract_rows = db.scalars(select(OutcomeContractRow).where(OutcomeContractRow.task_id == task.id)
                               .order_by(OutcomeContractRow.version)).all()
    wvs = db.scalars(select(WorkflowVersion).where(WorkflowVersion.task_id == task.id)
                     .order_by(WorkflowVersion.created_at)).all()
    run = db.get(WorkflowRun, task.current_run_id) if task.current_run_id else None
    out = {"task": row(task, exclude={"row_version"}),
           "contract": next((r.body for r in contract_rows if r.id == task.current_contract_row), None),
           "contract_versions": [{"id": r.id, "version": r.version, "revision_note": r.revision_note,
                                  "created_at": r.created_at.isoformat()} for r in contract_rows],
           "workflow": row(next((w for w in wvs if w.id == task.current_workflow_row), None)),
           "workflow_versions": [{"id": w.id, "version": w.version, "source": w.source, "compiled_ok": w.compiled_ok,
                                  "created_at": w.created_at.isoformat()} for w in wvs],
           "run": None, "nodes": [], "approvals": [], "evidence": [], "verifications": [], "artifacts": [],
           "external_operations": [], "retries": [], "compensations": [], "checkpoints": 0}
    if run is not None:
        q = lambda m: db.scalars(select(m).where(m.run_id == run.id)).all()  # noqa: E731
        out.update({
            "run": row(run, exclude={"row_version", "lease_owner"}),
            "nodes": rows(q(NodeRun)),
            "approvals": rows(q(ApprovalRequest)),
            "evidence": rows(q(EvidenceReceipt)),
            "verifications": rows(q(VerificationResultRow)),
            "external_operations": rows(q(ExternalOperationRecord), exclude={"request_hash"}),
            "retries": rows(q(RetryRecord)),
            "compensations": rows(q(CompensationRecord)),
            "checkpoints": len(q(RunCheckpoint)),
        })
    arts = db.scalars(select(Artifact).where(Artifact.task_id == task.id, Artifact.deleted_at.is_(None))).all()
    out["artifacts"] = rows(arts)
    return out


@router.get("/{task_id}")
def get_task(task_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> dict:
    return _bundle(db, p, get_task_checked(db, p, task_id))


@router.get("/{task_id}/contract/{version}")
def get_contract_version(task_id: str, version: int, p: Principal = Depends(get_principal),
                         db: Session = Depends(get_db, scope="function")) -> dict:
    task = get_task_checked(db, p, task_id)
    r = db.scalar(select(OutcomeContractRow).where(OutcomeContractRow.task_id == task.id,
                                                   OutcomeContractRow.version == version))
    if r is None:
        raise NotFoundError("Contract version not found")
    return {"version": r.version, "revision_note": r.revision_note, "body": r.body}


@router.post("/{task_id}/run")
def start(task_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> dict:
    """'Run plan': the user has reviewed the plan. Re-validates and re-runs preflight before starting."""
    task = get_task_checked(db, p, task_id)
    r = run_plan(db, p, task)
    return {"run_id": r.id, "state": r.state}


@router.post("/{task_id}/plan/validate")
def validate_plan(task_id: str, body: PlanEdit, p: Principal = Depends(get_principal),
                  db: Session = Depends(get_db, scope="function")) -> dict:
    task = get_task_checked(db, p, task_id)
    contract = current_contract(db, task)
    graph = WorkflowGraph.model_validate(body.graph)
    issues = validate_graph(graph, contract, db)
    pf = preflight(db, p, contract, graph)
    return {"ok": not [i for i in issues if i.severity == "error"] and pf["ok"],
            "issues": [i.model_dump() for i in issues], "preflight": pf}


@router.put("/{task_id}/plan")
def edit_plan(task_id: str, body: PlanEdit, p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> dict:
    task = get_task_checked(db, p, task_id)
    wv = save_edited_plan(db, p, task, body.graph)
    return row(wv)


@router.get("/{task_id}/capabilities")
def plan_capabilities(task_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> dict:
    task = get_task_checked(db, p, task_id)
    wv = current_workflow(db, task)
    return {"selected": wv.selected_capabilities if wv else [], "gaps": wv.gaps if wv else [],
            "published_count": len(published_manifests(db))}


@router.post("/{task_id}/approvals/{approval_id}/approve")
def approve(task_id: str, approval_id: str, body: Decision, p: Principal = Depends(get_principal),
            db: Session = Depends(get_db, scope="function")) -> dict:
    task = get_task_checked(db, p, task_id)
    return row(engine.decide_approval(db, p, task.current_run_id, approval_id, True, body.note))


@router.post("/{task_id}/approvals/{approval_id}/reject")
def reject(task_id: str, approval_id: str, body: Decision, p: Principal = Depends(get_principal),
           db: Session = Depends(get_db, scope="function")) -> dict:
    task = get_task_checked(db, p, task_id)
    return row(engine.decide_approval(db, p, task.current_run_id, approval_id, False, body.note))


@router.post("/{task_id}/cancel")
def cancel(task_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> dict:
    task = get_task_checked(db, p, task_id)
    if task.current_run_id:
        r = engine.cancel_run(db, p, task.current_run_id)
        return {"state": r.state}
    from app.tasks.service import cancel_task
    return {"state": cancel_task(db, p, task).state}


@router.post("/{task_id}/resume")
def resume(task_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> dict:
    task = get_task_checked(db, p, task_id)
    if not task.current_run_id:
        raise NotFoundError("Task has no run")
    return {"state": engine.resume_run(db, p, task.current_run_id).state}


@router.get("/{task_id}/events")
def events_since(task_id: str, after: int = Query(default=0, ge=0), p: Principal = Depends(get_principal),
                 db: Session = Depends(get_db, scope="function")) -> list[dict]:
    get_task_checked(db, p, task_id)
    return rows(db.scalars(select(RunEvent).where(RunEvent.task_id == task_id, RunEvent.id > after)
                           .order_by(RunEvent.id).limit(500)))


@router.get("/{task_id}/stream")
async def stream(task_id: str, request: Request, after: int = Query(default=0, ge=0),
                 p: Principal = Depends(get_principal)) -> StreamingResponse:
    """Server-sent events backed by the persisted run_events table (so reconnects resume from `after`)."""
    with db_session() as db:
        get_task_checked(db, p, task_id)

    async def gen():
        last, idle_since, started = after, time.monotonic(), time.monotonic()
        while time.monotonic() - started < 600:
            if await request.is_disconnected():
                return
            with db_session() as db:
                evs = db.scalars(select(RunEvent).where(RunEvent.task_id == task_id, RunEvent.id > last)
                                 .order_by(RunEvent.id).limit(200)).all()
                payload = [row(e) for e in evs]
                t = db.get(Task, task_id)
                state = t.state if t else None
            for e in payload:
                last = e["id"]
                yield f"id: {e['id']}\nevent: run_event\ndata: {json.dumps(e)}\n\n"
            if payload:
                idle_since = time.monotonic()
            else:
                yield ": keep-alive\n\n"
            if state and ExecState(state) in TERMINAL and time.monotonic() - idle_since > 3:
                yield f"event: end\ndata: {json.dumps({'state': state})}\n\n"
                return
            await asyncio.sleep(0.5)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
