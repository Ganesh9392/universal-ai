"""Universal execution runtime: the single authoritative engine that executes compiled Workflow IR.

Guarantees:
  * State is database-backed. Every node start/finish is committed with a checkpoint; a restart resumes from the
    database, never from the chat transcript.
  * Only legal state transitions (``assert_transition``); model output cannot change state.
  * Side-effecting nodes run only after an approval bound to the sha256 of their exact resolved inputs.
  * Retries only for transient failures of safe-to-retry capabilities (idempotent or read-only), with
    exponential backoff. Authorization, validation, business-rule and approval failures are never retried.
  * After a crash, external-write nodes are *reconciled* through the connector (idempotency key) before any
    re-execution, so a crash between "external commit" and "platform commit" cannot double-book.
  * Every executed node yields an evidence receipt (input/output hashes, verification status).
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.capabilities.base import ExecutionContext
from app.capabilities.registry import get_handler, published_manifest
from app.contracts.capability import CapabilityManifest
from app.contracts.evidence import VerificationResult
from app.contracts.execution import TERMINAL, TRANSITIONS, ExecState, FinalStatus, NodeState, assert_transition
from app.contracts.outcome import OutcomeContract
from app.contracts.types import validate_value
from app.contracts.workflow_ir import NodeType, WorkflowGraph, WorkflowNode
from app.core.exceptions import (AuthorizationError, ConflictError, InvalidInputError, NeedsInput, NotFoundError,
                                 PlatformError, PolicyViolation)
from app.core.logging import get_logger
from app.core.util import as_utc, new_id, sha256_of, utcnow
from app.extraction.normalization import to_date
from app.identity.principal import Principal, load_principal
from app.integrations.booking.sandbox import SimulatedCrash
from app.persistence.audit import audit, emit
from app.persistence.database import db_session, session_factory
from app.persistence.models import (ApprovalRequest, ConversationMessage, EvidenceReceipt, NodeRun,
                                    OutcomeContractRow, RetryRecord, RunCheckpoint, Task, VerificationResultRow,
                                    WorkflowPattern, WorkflowRun, WorkflowVersion)
from app.runtime.outcome import evaluate_outcomes, render_result

log = get_logger(__name__)
LEASE_SECONDS = 60
_RUNNABLE = {ExecState.RUNNING.value, ExecState.RECOVERING.value, ExecState.VERIFYING.value}
_NODE_TERMINAL = {NodeState.COMPLETED.value, NodeState.SKIPPED.value, NodeState.FAILED.value,
                  NodeState.REJECTED.value, NodeState.CANCELLED.value}


class WorkerCrash(Exception):
    """Propagates a simulated process crash out of the engine (tests)."""


# ===================================================================== loading helpers
def load_run_context(db: Session, run_id: str) -> tuple[WorkflowRun, Task, WorkflowGraph, OutcomeContract]:
    run = db.get(WorkflowRun, run_id)
    if run is None:
        raise NotFoundError("Run not found")
    task = db.get(Task, run.task_id)
    wv = db.get(WorkflowVersion, run.workflow_row_id)
    crow = db.get(OutcomeContractRow, wv.contract_row_id)
    return run, task, WorkflowGraph.model_validate(wv.graph), OutcomeContract.model_validate(crow.body)


def node_runs(db: Session, run_id: str) -> dict[str, NodeRun]:
    return {nr.node_id: nr for nr in db.scalars(select(NodeRun).where(NodeRun.run_id == run_id))}


def set_state(db: Session, run: WorkflowRun, task: Task, target: ExecState, **data: Any) -> None:
    if run.state != target.value:
        run.state = assert_transition(run.state, target).value
        emit(db, task_id=task.id, run_id=run.id, type="run.state", data={"state": target.value, **data})
    if task.current_run_id == run.id and task.state != target.value:
        task.state = assert_transition(task.state, target).value


def post_message(db: Session, task: Task, content: str, kind: str = "text", data: dict | None = None) -> None:
    db.add(ConversationMessage(id=new_id("msg"), conversation_id=task.conversation_id, task_id=task.id,
                               role="assistant", kind=kind, content=content, data=data or {}))


# ===================================================================== run creation
def start_run(db: Session, principal: Principal, task: Task, wv: WorkflowVersion, base_inputs: dict,
              seed_inputs: dict[str, list] | None = None) -> WorkflowRun:
    graph = WorkflowGraph.model_validate(wv.graph)
    run = WorkflowRun(id=new_id("run"), org_id=principal.org_id, user_id=principal.user_id, task_id=task.id,
                      workflow_row_id=wv.id, state=ExecState.RUNNING.value, base_inputs=base_inputs,
                      started_at=utcnow(), wake_requested=True)
    db.add(run)
    db.flush()
    for n in graph.nodes:
        db.add(NodeRun(id=new_id("nr"), run_id=run.id, node_id=n.node_id, state=NodeState.PENDING.value,
                       provided_inputs=(seed_inputs or {}).get(n.node_id, [])))
    task.current_run_id = run.id
    task.state = assert_transition(task.state, ExecState.RUNNING).value
    emit(db, task_id=task.id, run_id=run.id, type="run.created",
         data={"workflow_id": graph.workflow_id, "workflow_version": graph.workflow_version,
               "nodes": [n.node_id for n in graph.nodes]})
    audit(db, org_id=principal.org_id, user_id=principal.user_id, action="run.start", target_type="workflow_run",
          target_id=run.id, detail={"task_id": task.id, "workflow_id": graph.workflow_id})
    return run


# ===================================================================== scheduler
def advance(run_id: str) -> None:
    """Drive a run until it waits (input/approval), finishes, or a crash is simulated."""
    for _ in range(500):  # hard bound against livelock
        with db_session() as db:
            run, task, graph, contract = load_run_context(db, run_id)
            if run.state not in _RUNNABLE:
                return
            if run.state == ExecState.RECOVERING.value:
                set_state(db, run, task, ExecState.RUNNING)
            nrs = node_runs(db, run_id)
            ready = _plan_step(db, run, task, graph, nrs)
            if ready is None:
                return
        if not ready:
            continue
        side_effecting = [n for n in ready if graph.node(n).side_effects.get("writes_data")
                          or graph.node(n).node_type != NodeType.CAPABILITY]
        if len(ready) > 1 and not side_effecting:
            with ThreadPoolExecutor(max_workers=min(4, len(ready))) as pool:
                for f in [pool.submit(execute_node, run_id, nid) for nid in ready]:
                    f.result()
        else:
            for nid in ready:
                execute_node(run_id, nid)


def _plan_step(db: Session, run: WorkflowRun, task: Task, graph: WorkflowGraph,
               nrs: dict[str, NodeRun]) -> list[str] | None:
    """Return ready node ids, [] to loop again, or None when the run must stop (waiting/finished)."""
    changed = False
    ready: list[str] = []
    for nid in graph.topological_order():
        n, nr = graph.node(nid), nrs[nid]
        if nr.state != NodeState.PENDING.value:
            continue
        dep_states = [nrs[d].state for d in n.dependencies]
        if n.node_type == NodeType.VERIFICATION:
            if all(s in _NODE_TERMINAL for s in dep_states):
                ready.append(nid)
            continue
        if any(s in (NodeState.FAILED.value, NodeState.REJECTED.value, NodeState.CANCELLED.value,
                     NodeState.SKIPPED.value) for s in dep_states):
            nr.state = NodeState.SKIPPED.value
            nr.error = {"reason": "an upstream step did not complete"}
            emit(db, task_id=task.id, run_id=run.id, node_id=nid, type="node.skipped", data=nr.error)
            changed = True
            continue
        if all(s == NodeState.COMPLETED.value for s in dep_states):
            if n.condition and not _condition_holds(n.condition.model_dump(), nrs):
                nr.state = NodeState.SKIPPED.value
                nr.error = {"reason": "condition not met"}
                changed = True
                continue
            ready.append(nid)
    if ready or changed:
        return ready
    states = {nr.state for nr in nrs.values()}
    if NodeState.RUNNING.value in states:
        return None  # another worker (or a crashed one awaiting recovery) holds a node
    if NodeState.WAITING_INPUT.value in states:
        set_state(db, run, task, ExecState.NEEDS_CLARIFICATION)
        return None
    if NodeState.WAITING_APPROVAL.value in states:
        set_state(db, run, task, ExecState.AWAITING_APPROVAL)
        return None
    if all(s in _NODE_TERMINAL for s in states):
        if run.state not in {s.value for s in TERMINAL}:
            _finalize(db, run, task, graph, nrs)
        return None
    return None


def _condition_holds(cond: dict, nrs: dict[str, NodeRun]) -> bool:
    node_id, *path = cond["path"].split(".")
    value: Any = (nrs.get(node_id).output if nrs.get(node_id) else None) or {}
    for p in path:
        value = value.get(p) if isinstance(value, dict) else None
    op, ref = cond["op"], cond.get("value")
    return {"exists": value is not None, "not_empty": bool(value), "eq": value == ref, "ne": value != ref,
            "gt": value is not None and value > ref, "lt": value is not None and value < ref,
            "is_true": value is True, "is_false": value is False}[op]


# ===================================================================== node execution
def execute_node(run_id: str, node_id: str) -> None:
    with db_session() as db:
        run, task, graph, contract = load_run_context(db, run_id)
        nr = db.scalar(select(NodeRun).where(NodeRun.run_id == run_id, NodeRun.node_id == node_id))
        if nr.state != NodeState.PENDING.value or run.state not in _RUNNABLE:
            return
        nr.state = NodeState.RUNNING.value
        nr.attempts += 1
        nr.started_at = utcnow()
        node = graph.node(node_id)
        emit(db, task_id=task.id, run_id=run_id, node_id=node_id, type="node.started",
             data={"title": node.title, "node_type": node.node_type.value, "attempt": nr.attempts})
    if node.node_type == NodeType.APPROVAL:
        _exec_approval(run_id, node)
    elif node.node_type == NodeType.VERIFICATION:
        _exec_verification(run_id, node)
    else:
        _exec_capability(run_id, node)


def _resolve_inputs(run: WorkflowRun, node: WorkflowNode, nrs: dict[str, NodeRun]) -> dict[str, Any]:
    inputs: dict[str, Any] = {}
    for b in node.input_mapping:
        if b.source == "task":
            value = run.base_inputs.get(b.semantic_type)
        else:
            value = (nrs[b.node_id].output or {}).get(b.semantic_type)
        inputs[b.slot] = value
        inputs[f"{b.slot}__type"] = b.semantic_type
    return inputs


def _input_errors(node: WorkflowNode, inputs: dict) -> list[str]:
    errs = []
    for b in node.input_mapping:
        if inputs.get(b.slot) is None:
            errs.append(f"{b.slot}: missing value")
        else:
            errs += [f"{b.slot}: {e}" for e in validate_value(b.semantic_type, inputs[b.slot])]
    return errs


def _approval_for(db: Session, run_id: str, gate_id: str) -> ApprovalRequest | None:
    return db.scalars(select(ApprovalRequest).where(ApprovalRequest.run_id == run_id, ApprovalRequest.node_id == gate_id)
                      .order_by(ApprovalRequest.created_at.desc())).first()


def _hash_inputs(inputs: dict) -> str:
    return sha256_of({k: v for k, v in inputs.items() if not k.endswith("__type")})


def _exec_capability(run_id: str, node: WorkflowNode) -> None:
    attempt_cap = None
    while True:
        db = session_factory()()
        abandoned = threading.Event()
        try:
            run, task, graph, contract = load_run_context(db, run_id)
            nrs = node_runs(db, run_id)
            nr = nrs[node.node_id]
            principal = load_principal(db, run.user_id, run.org_id)
            manifest = published_manifest(db, node.capability_id, node.capability_version)
            if manifest is None:
                raise PolicyViolation(f"{node.capability_id}@{node.capability_version} is no longer published")
            if attempt_cap is None:
                attempt_cap = min(node.retry_policy.get("max_attempts", 1), contract.recovery_policy.max_retries + 1)
            missing = [p for p in manifest.permissions if not principal.has(p)]
            if missing:
                raise AuthorizationError("Permission revoked since planning", details={"missing": missing})
            inputs = _resolve_inputs(run, node, nrs)
            errs = _input_errors(node, inputs)
            if errs:
                raise InvalidInputError("Input type check failed", details={"errors": errs})
            gate = next((g for g in graph.nodes if g.node_type == NodeType.APPROVAL and g.guards_node == node.node_id), None)
            approval_ref = None
            if gate is not None:
                appr = _approval_for(db, run_id, gate.node_id)
                if appr is None or appr.status != "approved":
                    raise PolicyViolation("Side-effecting step reached without approval")
                if appr.params_hash != _hash_inputs(inputs):
                    raise PolicyViolation("Parameters changed after approval; re-approval required")
                approval_ref = appr.id
            key = sha256_of([run_id, node.node_id])[:40]
            nr.idempotency_key = key
            ctx = ExecutionContext(
                db=db, principal=principal, task_id=task.id, run_id=run_id, node_id=node.node_id, contract=contract,
                params=dict(node.params), manifest=manifest, clarifications=list(nr.provided_inputs or []),
                idempotency_key=key, reference_date=to_date(run.base_inputs.get("user_request", {}).get("received_at")),
                emit=lambda t, d, _db=db, _task=task: emit(_db, task_id=_task.id, run_id=run_id,
                                                           node_id=node.node_id, type=t, data=d))
            handler = get_handler(manifest.handler)
            outputs = None
            if (nr.error or {}).get("recovered_from_crash") and manifest.side_effects.writes_data:
                outputs = handler.reconcile(ctx, inputs)
                emit(db, task_id=task.id, run_id=run_id, node_id=node.node_id, type="node.reconciled",
                     data={"found_existing_operation": outputs is not None})
            started = time.monotonic()
            if outputs is None:
                outputs = _run_with_timeout(handler.execute, ctx, inputs, node.timeout_seconds, abandoned)
            _check_outputs(manifest, outputs)
            verification = handler.verify(ctx, inputs, outputs)
            _complete(db, run, task, node, nr, manifest, inputs, outputs, verification, approval_ref,
                      int((time.monotonic() - started) * 1000))
            db.commit()
            return
        except NeedsInput as exc:
            db.rollback()
            _waiting_input(run_id, node, exc)
            return
        except SimulatedCrash as exc:
            db.close()
            raise WorkerCrash(str(exc)) from exc
        except PlatformError as exc:
            db.rollback()
            if exc.retryable and _retry_allowed(node) and _attempts(run_id, node) < (attempt_cap or 1):
                delay = _backoff(node, _attempts(run_id, node))
                _record_retry(run_id, node, exc, delay)
                time.sleep(delay)
                continue
            _fail(run_id, node, exc.to_dict())
            return
        except FutureTimeout:
            abandoned.set()
            err = {"code": "timeout", "message": f"Step exceeded its {node.timeout_seconds}s timeout"}
            if _retry_allowed(node) and _attempts(run_id, node) < (attempt_cap or 1):
                delay = _backoff(node, _attempts(run_id, node))
                _record_retry(run_id, node, PlatformError(err["message"]), delay)
                time.sleep(delay)
                continue
            _fail(run_id, node, err)
            return
        except Exception as exc:  # unexpected: permanent, details logged, not leaked
            log.exception("node crashed", extra={"ctx": {"run_id": run_id, "node_id": node.node_id}})
            db.rollback()
            _fail(run_id, node, {"code": "internal_error", "message": f"{type(exc).__name__} in {node.title}"})
            return
        finally:
            if not abandoned.is_set():
                db.close()


def _run_with_timeout(fn, ctx: ExecutionContext, inputs: dict, timeout: float, abandoned: threading.Event):  # noqa: ANN001
    result: dict[str, Any] = {}

    def target():
        try:
            result["value"] = fn(ctx, inputs)
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller thread
            result["error"] = exc
        finally:
            if abandoned.is_set():  # caller gave up: discard this session's work
                ctx.db.rollback()
                ctx.db.close()

    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise FutureTimeout()
    if "error" in result:
        raise result["error"]
    return result["value"]


def _check_outputs(manifest: CapabilityManifest, outputs: dict) -> None:
    unexpected = set(outputs) - set(manifest.produces)
    if unexpected:
        raise InvalidInputError("Capability produced undeclared outputs", details={"types": sorted(unexpected)})
    for t in manifest.produces:
        if t not in outputs:
            raise InvalidInputError(f"Capability did not produce '{t}'")
        errs = validate_value(t, outputs[t])
        if errs:
            raise InvalidInputError(f"Output '{t}' violates its schema", details={"errors": errs})


def _retry_allowed(node: WorkflowNode) -> bool:
    """Safe to retry only if the capability is idempotent or has no write side effects."""
    if node.retry_policy.get("strategy") != "safe_retry":
        return False
    with db_session() as db:
        m = published_manifest(db, node.capability_id, node.capability_version)
    return m is not None and (m.idempotent or not m.side_effects.writes_data)


def _attempts(run_id: str, node: WorkflowNode) -> int:
    with db_session() as db:
        return db.scalar(select(NodeRun.attempts).where(NodeRun.run_id == run_id, NodeRun.node_id == node.node_id))


def _backoff(node: WorkflowNode, attempt: int) -> float:
    rp = node.retry_policy
    return min(5.0, rp.get("initial_backoff_seconds", 0.2) * (rp.get("backoff_multiplier", 2.0) ** (attempt - 1)))


def _record_retry(run_id: str, node: WorkflowNode, exc: PlatformError, delay: float) -> None:
    with db_session() as db:
        nr = db.scalar(select(NodeRun).where(NodeRun.run_id == run_id, NodeRun.node_id == node.node_id))
        db.add(RetryRecord(id=new_id("rty"), run_id=run_id, node_id=node.node_id, attempt=nr.attempts,
                           error=exc.to_dict(), delay_seconds=delay))
        nr.attempts += 1
        run = db.get(WorkflowRun, run_id)
        emit(db, task_id=run.task_id, run_id=run_id, node_id=node.node_id, type="node.retry",
             data={"attempt": nr.attempts, "delay_seconds": round(delay, 2), "error": exc.message})


def _complete(db: Session, run: WorkflowRun, task: Task, node: WorkflowNode, nr: NodeRun, manifest, inputs,  # noqa: ANN001
              outputs: dict, verification: VerificationResult, approval_ref: str | None, duration_ms: int) -> None:
    nr.output = outputs
    nr.input_hash = _hash_inputs(inputs)
    nr.output_hash = sha256_of(outputs)
    nr.verification = verification.model_dump()
    nr.state = NodeState.COMPLETED.value
    nr.finished_at = utcnow()
    nr.pending_questions = []
    nr.error = {}
    ext_id = next((e.get("external_operation_id") for e in verification.evidence_references
                   if e.get("external_operation_id")), None)
    db.add(EvidenceReceipt(
        id=new_id("rcpt"), run_id=run.id, node_id=node.node_id, capability_id=manifest.id,
        capability_version=manifest.version, execution_status="completed", started_at=nr.started_at,
        completed_at=nr.finished_at, input_reference=f"noderun:{nr.id}:inputs", output_reference=f"noderun:{nr.id}:output",
        input_hash=nr.input_hash, output_hash=nr.output_hash, verification_status=verification.status,
        evidence_references=verification.evidence_references + ([{"approval_id": approval_ref}] if approval_ref else []),
        external_operation_id=ext_id))
    db.add(VerificationResultRow(id=new_id("ver"), run_id=run.id, node_id=node.node_id, strategy=verification.strategy,
                                 status=verification.status, checks=[c.model_dump() for c in verification.checks],
                                 summary=verification.summary))
    emit(db, task_id=task.id, run_id=run.id, node_id=node.node_id, type="node.completed",
         data={"verification": verification.status, "summary": verification.summary, "duration_ms": duration_ms,
               "outputs": list(outputs)})
    _checkpoint(db, run.id)


def _checkpoint(db: Session, run_id: str) -> None:
    db.flush()
    states = {nr.node_id: nr.state for nr in db.scalars(select(NodeRun).where(NodeRun.run_id == run_id))}
    seq = len(db.scalars(select(RunCheckpoint.id).where(RunCheckpoint.run_id == run_id)).all()) + 1
    db.add(RunCheckpoint(id=new_id("ckp"), run_id=run_id, seq=seq, snapshot={"node_states": states}))


def _waiting_input(run_id: str, node: WorkflowNode, exc: NeedsInput) -> None:
    with db_session() as db:
        run, task, _, _ = load_run_context(db, run_id)
        nr = db.scalar(select(NodeRun).where(NodeRun.run_id == run_id, NodeRun.node_id == node.node_id))
        nr.state = NodeState.WAITING_INPUT.value
        nr.pending_questions = exc.questions
        if exc.partial_output:
            nr.output = None
            nr.verification = {"partial_output": exc.partial_output}
        emit(db, task_id=task.id, run_id=run_id, node_id=node.node_id, type="clarification.requested",
             data={"questions": exc.questions, "message": exc.message})
        lines = "\n".join(f"- {q['question']}" for q in exc.questions)
        post_message(db, task, f"{exc.message}\n{lines}", kind="clarification",
                     data={"node_id": node.node_id, "questions": exc.questions})
        _checkpoint(db, run_id)


def _fail(run_id: str, node: WorkflowNode, error: dict) -> None:
    with db_session() as db:
        run, task, _, _ = load_run_context(db, run_id)
        nr = db.scalar(select(NodeRun).where(NodeRun.run_id == run_id, NodeRun.node_id == node.node_id))
        nr.state = NodeState.FAILED.value
        nr.error = error
        nr.finished_at = utcnow()
        db.add(EvidenceReceipt(id=new_id("rcpt"), run_id=run_id, node_id=node.node_id, capability_id=node.capability_id,
                               capability_version=node.capability_version, execution_status="failed",
                               started_at=nr.started_at, completed_at=nr.finished_at, verification_status="failed",
                               evidence_references=[{"error_code": error.get("code")}]))
        emit(db, task_id=task.id, run_id=run_id, node_id=node.node_id, type="node.failed", data=error)
        _checkpoint(db, run_id)


# ===================================================================== approvals
def approval_summary(node: WorkflowNode, inputs: dict) -> tuple[str, str, dict]:
    sel = inputs.get("selection")
    if sel:
        o, p = sel["offer"], sel["params"]
        domain = sel["provider_domain"]
        what = {"florist": f"{p.get('quantity')} {p.get('color') or ''} {p.get('product')} bouquet".replace("  ", " "),
                "clinic": f"appointment with {o['name']} ({p.get('specialty')}) for {p.get('patient_name')}",
                "freight": f"{o['name']} for {p.get('weight_kg')} kg {p.get('origin_city')} -> {p.get('destination_city')}"
                }.get(domain, o["name"])
        when = f"{o['date']}{' ' + o['time'] if o.get('time') else ''}"
        price = f"{o['currency']} {o['price_total']:,.2f}" if o.get("price_total") is not None else "price n/a"
        params = {"provider_domain": domain, "item": o["name"], "date": o["date"], "time": o.get("time"),
                  "city": o.get("city"), "price_total": o.get("price_total"), "currency": o.get("currency"),
                  "booking_parameters": p, "sandbox": sel.get("sandbox", True)}
        side = f"Creates a {'SANDBOX ' if sel.get('sandbox', True) else ''}{domain} booking: {what} on {when} ({price}). " \
               f"No payment is charged."
        return f"Create booking: {what} on {when}", side, params
    ref = inputs.get("reference")
    if ref:
        op = node.capability_id.split(".")[-1]
        target = f" to {ref.get('new_date')}{' ' + ref['new_time'] if ref.get('new_time') else ''}" if op == "reschedule" else ""
        cur = ref.get("current") or {}
        return (f"{op.capitalize()} booking {ref['booking_id']}{target}",
                f"{op.capitalize()}s SANDBOX booking {ref['booking_id']} ({cur.get('item_name')}, {cur.get('date')}){target}.",
                {"booking_id": ref["booking_id"], "operation": op, "new_date": ref.get("new_date"),
                 "new_time": ref.get("new_time"), "current": cur})
    return f"Approve: {node.title}", node.purpose, {k: v for k, v in inputs.items() if not k.endswith("__type")}


def _exec_approval(run_id: str, gate: WorkflowNode) -> None:
    with db_session() as db:
        run, task, graph, contract = load_run_context(db, run_id)
        nrs = node_runs(db, run_id)
        nr = nrs[gate.node_id]
        guarded = graph.node(gate.guards_node)
        inputs = _resolve_inputs(run, guarded, nrs)
        h = _hash_inputs(inputs)
        appr = _approval_for(db, run_id, gate.node_id)
        if appr is not None and appr.status == "approved" and appr.params_hash == h:
            nr.state = NodeState.COMPLETED.value
            nr.finished_at = utcnow()
            nr.output = {"approval": {"approval_id": appr.id, "decided_by": appr.decided_by,
                                      "decided_at": appr.decided_at.isoformat(), "params_hash": h}}
            db.add(EvidenceReceipt(id=new_id("rcpt"), run_id=run_id, node_id=gate.node_id, capability_id=None,
                                   capability_version=None, execution_status="approved", started_at=nr.started_at,
                                   completed_at=nr.finished_at, input_hash=h, output_hash=sha256_of(nr.output),
                                   verification_status="verified", evidence_references=[{"approval_id": appr.id}]))
            emit(db, task_id=task.id, run_id=run_id, node_id=gate.node_id, type="node.completed",
                 data={"approval_id": appr.id})
            return
        if appr is not None and appr.status == "rejected":
            nr.state = NodeState.REJECTED.value
            emit(db, task_id=task.id, run_id=run_id, node_id=gate.node_id, type="node.rejected", data={"approval_id": appr.id})
            return
        if appr is not None and appr.status == "pending" and appr.params_hash == h:
            nr.state = NodeState.WAITING_APPROVAL.value
            return
        if appr is not None and appr.status in ("pending", "approved"):
            appr.status = "superseded"  # parameters changed: the old approval no longer applies
        summary, side_effect, params = approval_summary(guarded, inputs)
        from app.policy.engine import APPROVAL_PERMISSION
        req = ApprovalRequest(id=new_id("apr"), org_id=run.org_id, run_id=run_id, task_id=task.id, node_id=gate.node_id,
                              guards_node=guarded.node_id, policy=gate.approval_policy,
                              required_permission=APPROVAL_PERMISSION[gate.approval_policy], summary=summary,
                              side_effect_description=side_effect, parameters=params, params_hash=h)
        db.add(req)
        nr.state = NodeState.WAITING_APPROVAL.value
        emit(db, task_id=task.id, run_id=run_id, node_id=gate.node_id, type="approval.requested",
             data={"approval_id": req.id, "summary": summary})
        post_message(db, task, f"Approval needed: {summary}. {side_effect} Review the details and approve or reject.",
                     kind="approval", data={"approval_id": req.id, "run_id": run_id})
        _checkpoint(db, run_id)


def decide_approval(db: Session, principal: Principal, run_id: str, approval_id: str, approve: bool,
                    note: str | None) -> ApprovalRequest:
    appr = db.get(ApprovalRequest, approval_id)
    if appr is None or appr.run_id != run_id or appr.org_id != principal.org_id:
        raise NotFoundError("Approval request not found")
    if appr.status != "pending":
        raise ConflictError(f"Approval is already {appr.status}")
    principal.require(appr.required_permission)
    run, task, _, _ = load_run_context(db, run_id)
    if run.user_id != principal.user_id and not principal.is_admin:
        raise AuthorizationError("Only the task owner (or an administrator) can decide this approval")
    if run.state != ExecState.AWAITING_APPROVAL.value:
        raise ConflictError(f"Run is {run.state}, not awaiting approval")
    appr.status = "approved" if approve else "rejected"
    appr.decided_by, appr.decided_at, appr.decision_note = principal.user_id, utcnow(), note
    nr = db.scalar(select(NodeRun).where(NodeRun.run_id == run_id, NodeRun.node_id == appr.node_id))
    nr.state = NodeState.PENDING.value
    set_state(db, run, task, ExecState.RUNNING)
    run.wake_requested = True
    emit(db, task_id=task.id, run_id=run_id, node_id=appr.node_id, type="approval.decided",
         data={"approval_id": appr.id, "decision": appr.status})
    audit(db, org_id=principal.org_id, user_id=principal.user_id, action=f"approval.{appr.status}",
          target_type="approval_request", target_id=appr.id, detail={"run_id": run_id, "params_hash": appr.params_hash})
    return appr


# ===================================================================== clarification, cancel, resume
def provide_clarification(db: Session, principal: Principal, task: Task, text: str, message_id: str,
                          record_index: int = 0) -> NodeRun:
    run = db.get(WorkflowRun, task.current_run_id) if task.current_run_id else None
    if run is None or run.state != ExecState.NEEDS_CLARIFICATION.value:
        raise ConflictError("This task is not waiting for clarification")
    if run.user_id != principal.user_id:
        raise AuthorizationError("Only the task owner can answer clarification questions")
    nr = db.scalars(select(NodeRun).where(NodeRun.run_id == run.id,
                                          NodeRun.state == NodeState.WAITING_INPUT.value)).first()
    _, _, graph, _ = load_run_context(db, run.id)
    node = graph.node(nr.node_id)
    if nr.clarification_round >= node.max_clarification_rounds:
        nr.state = NodeState.FAILED.value
        nr.error = {"code": "clarification_limit", "message": "Too many clarification rounds"}
        set_state(db, run, task, ExecState.RUNNING)
        run.wake_requested = True
        return nr
    nr.provided_inputs = list(nr.provided_inputs or []) + [
        {"text": text, "message_id": message_id, "at": utcnow().isoformat(), "record_index": record_index}]
    nr.clarification_round += 1
    nr.state = NodeState.PENDING.value
    nr.pending_questions = []
    set_state(db, run, task, ExecState.RUNNING)
    run.wake_requested = True
    emit(db, task_id=task.id, run_id=run.id, node_id=nr.node_id, type="clarification.received",
         data={"round": nr.clarification_round})
    return nr


def cancel_run(db: Session, principal: Principal, run_id: str) -> WorkflowRun:
    run, task, _, _ = load_run_context(db, run_id)
    if run.org_id != principal.org_id or (run.user_id != principal.user_id and not principal.is_admin):
        raise NotFoundError("Run not found")
    if run.state in {s.value for s in TERMINAL}:
        raise ConflictError(f"Run already {run.state}")
    for nr in node_runs(db, run_id).values():
        if nr.state not in _NODE_TERMINAL:
            nr.state = NodeState.CANCELLED.value
    set_state(db, run, task, ExecState.CANCELLED)
    run.finished_at = utcnow()
    run.final_status = task.final_status = FinalStatus.FAILED.value
    run.error = {"reason": "cancelled by user"}
    for a in db.scalars(select(ApprovalRequest).where(ApprovalRequest.run_id == run_id, ApprovalRequest.status == "pending")):
        a.status = "expired"
    post_message(db, task, "Run cancelled. Completed steps keep their results; external changes already made "
                           "(if any) are not undone automatically.", kind="status")
    audit(db, org_id=principal.org_id, user_id=principal.user_id, action="run.cancel", target_type="workflow_run",
          target_id=run_id)
    return run


def resume_run(db: Session, principal: Principal, run_id: str) -> WorkflowRun:
    run, task, _, _ = load_run_context(db, run_id)
    if run.org_id != principal.org_id or (run.user_id != principal.user_id and not principal.is_admin):
        raise NotFoundError("Run not found")
    if run.state not in (ExecState.PAUSED.value, ExecState.RECOVERING.value, ExecState.RUNNING.value):
        raise ConflictError(f"Run is {run.state}; only paused/recovering runs can be resumed")
    if run.state == ExecState.PAUSED.value:
        set_state(db, run, task, ExecState.RUNNING)
    run.wake_requested = True
    return run


def recover_runs(force: bool = False) -> list[str]:
    """Startup/crash recovery. Nodes left 'running' by a dead worker are reset; external-write nodes are flagged
    so they reconcile with the connector (idempotency key) before any re-execution."""
    recovered = []
    with db_session() as db:
        now = utcnow()
        q = select(WorkflowRun).where(WorkflowRun.state.in_(list(_RUNNABLE)))
        if not force:
            q = q.where(or_(WorkflowRun.lease_expires_at.is_(None), WorkflowRun.lease_expires_at < now))
        for run in db.scalars(q).all():
            task = db.get(Task, run.task_id)
            stuck = db.scalars(select(NodeRun).where(NodeRun.run_id == run.id, NodeRun.state == NodeState.RUNNING.value)).all()
            if not stuck and not run.wake_requested:
                run.wake_requested = True
                continue
            if stuck:
                set_state(db, run, task, ExecState.RECOVERING)
                for nr in stuck:
                    nr.error = {"recovered_from_crash": True, "previous_attempts": nr.attempts}
                    nr.state = NodeState.PENDING.value
                emit(db, task_id=task.id, run_id=run.id, type="run.recovered",
                     data={"reset_nodes": [n.node_id for n in stuck]})
            run.lease_owner, run.lease_expires_at, run.wake_requested = None, None, True
            recovered.append(run.id)
    return recovered


# ===================================================================== verification & finalization
def _exec_verification(run_id: str, node: WorkflowNode) -> None:
    with db_session() as db:
        run, task, graph, contract = load_run_context(db, run_id)
        set_state(db, run, task, ExecState.VERIFYING)
        nrs = node_runs(db, run_id)
        ev = evaluate_outcomes(db, graph, contract, nrs)
        nr = nrs[node.node_id]
        nr.output = {"outcome_evaluation": ev}
        nr.state = NodeState.COMPLETED.value
        nr.finished_at = utcnow()
        nr.verification = {"status": ev["final_status"], "outcomes": ev["outcomes"]}
        db.add(VerificationResultRow(id=new_id("ver"), run_id=run_id, node_id=None, strategy="outcome_contract",
                                     status=ev["final_status"], checks=ev["outcomes"], summary=ev["summary"]))
        db.add(EvidenceReceipt(id=new_id("rcpt"), run_id=run_id, node_id=node.node_id, capability_id=None,
                               capability_version=None, execution_status="completed", started_at=nr.started_at,
                               completed_at=nr.finished_at, output_hash=sha256_of(ev), verification_status=ev["final_status"],
                               evidence_references=[{"outcome": o["outcome_type"], "node_id": o.get("node_id")}
                                                    for o in ev["outcomes"]]))
        emit(db, task_id=task.id, run_id=run_id, node_id=node.node_id, type="node.completed",
             data={"final_status": ev["final_status"]})


def _finalize(db: Session, run: WorkflowRun, task: Task, graph: WorkflowGraph, nrs: dict[str, NodeRun]) -> None:
    _, _, _, contract = load_run_context(db, run.id)
    vnode = nrs.get("verify")
    ev = (vnode.output or {}).get("outcome_evaluation") if vnode else None
    if ev is None:
        ev = evaluate_outcomes(db, graph, contract, nrs)
    compensations = _compensate_if_needed(db, run, task, graph, contract, nrs, ev)
    if compensations:
        ev = evaluate_outcomes(db, graph, contract, node_runs(db, run.id))
        ev["compensations"] = compensations
    final = ev["final_status"]
    target = {FinalStatus.VERIFIED_SUCCESS.value: ExecState.COMPLETED,
              FinalStatus.REJECTED.value: ExecState.REJECTED,
              FinalStatus.FAILED.value: ExecState.FAILED}.get(final)
    if target is None:
        target = ExecState.COMPLETED if ev["all_required_produced"] else ExecState.PARTIALLY_COMPLETED
    if run.state != ExecState.VERIFYING.value and ExecState.VERIFYING in TRANSITIONS[ExecState(run.state)]:
        set_state(db, run, task, ExecState.VERIFYING)
    set_state(db, run, task, target)
    run.final_status = task.final_status = final
    run.finished_at = utcnow()
    text, data = render_result(ev, nrs, contract)
    run.final_result = {**ev, "text": text, "data": data}
    post_message(db, task, text, kind="result", data={"run_id": run.id, "final_status": final, **data})
    emit(db, task_id=task.id, run_id=run.id, type="run.finished", data={"final_status": final, "state": target.value})
    _record_pattern(db, run, graph, contract, final)
    audit(db, org_id=run.org_id, user_id=run.user_id, action="run.finish", target_type="workflow_run",
          target_id=run.id, detail={"final_status": final})


def _compensate_if_needed(db: Session, run: WorkflowRun, task: Task, graph: WorkflowGraph, contract: OutcomeContract,
                          nrs: dict[str, NodeRun], ev: dict) -> list[dict]:
    """If a downstream step failed after an external write succeeded, undo the write when supported."""
    if not contract.recovery_policy.compensate_on_failure:
        return []
    failed = {nid for nid, nr in nrs.items() if nr.state == NodeState.FAILED.value}
    unverified = {o["node_id"] for o in ev["outcomes"] if o.get("verification") == "failed"}
    if not (failed | unverified):
        return []
    from app.persistence.models import CompensationRecord
    done = []
    for n in graph.nodes:
        nr = nrs[n.node_id]
        if n.node_type != NodeType.CAPABILITY or nr.state != NodeState.COMPLETED.value or not n.compensation_handler:
            continue
        downstream = _descendants(graph, n.node_id)
        if not ((failed | unverified) & (downstream | {n.node_id})):
            continue
        manifest = published_manifest(db, n.capability_id, n.capability_version)
        principal = load_principal(db, run.user_id, run.org_id)
        ctx = ExecutionContext(db=db, principal=principal, task_id=task.id, run_id=run.id, node_id=n.node_id,
                               contract=contract, params=dict(n.params), manifest=manifest)
        try:
            res = get_handler(manifest.handler).compensate(ctx, nr.output or {})
            status = "succeeded" if res is not None else "not_supported"
        except PlatformError as exc:
            res, status = {"error": exc.message}, "failed"
        db.add(CompensationRecord(id=new_id("cmp"), run_id=run.id, node_id=n.node_id, capability_id=n.capability_id,
                                  status=status, detail={"result": res}))
        emit(db, task_id=task.id, run_id=run.id, node_id=n.node_id, type="node.compensated", data={"status": status})
        done.append({"node_id": n.node_id, "status": status})
    return done


def _descendants(graph: WorkflowGraph, nid: str) -> set[str]:
    out, frontier = set(), {nid}
    while frontier:
        nxt = {n.node_id for n in graph.nodes if set(n.dependencies) & frontier} - out
        out |= nxt
        frontier = nxt
    return out


def _record_pattern(db: Session, run: WorkflowRun, graph: WorkflowGraph, contract: OutcomeContract, final: str) -> None:
    chain = [f"{n.capability_id}@{n.capability_version}" for n in graph.nodes if n.node_type == NodeType.CAPABILITY]
    sig = f"{contract.task_category.value}|{contract.domain}|{'+'.join(contract.outcome_types())}"
    pat = db.scalar(select(WorkflowPattern).where(WorkflowPattern.signature == sig))
    if pat is None:
        pat = WorkflowPattern(id=new_id("pat"), signature=sig, capability_chain=chain, status="candidate",
                              runs=0, successes=0, failures=0, total_latency_ms=0)
        db.add(pat)
    pat.runs += 1
    pat.successes += int(final == FinalStatus.VERIFIED_SUCCESS.value)
    pat.failures += int(final in (FinalStatus.FAILED.value, FinalStatus.UNVERIFIED.value))
    if run.started_at:
        pat.total_latency_ms += int((utcnow() - as_utc(run.started_at)).total_seconds() * 1000)
    pat.last_run_at = utcnow()
    pat.capability_chain = chain


# ===================================================================== worker loop
class Worker:
    """Background run worker. Claims runs with a lease so two workers never drive the same run."""

    def __init__(self, worker_id: str, poll_seconds: float = 0.5, threads: int = 4):
        self.worker_id = worker_id
        self.poll = poll_seconds
        self.pool = ThreadPoolExecutor(max_workers=threads)
        self._stop = threading.Event()
        self._active: set[str] = set()
        self._lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.last_heartbeat = None

    def start(self) -> None:
        recover_runs()
        self.thread = threading.Thread(target=self._loop, name="run-worker", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.last_heartbeat = utcnow()
            try:
                for run_id in self.claim():
                    self.pool.submit(self._drive, run_id)
            except Exception:  # keep the worker alive; errors are logged
                log.exception("worker loop error")
            self._stop.wait(self.poll)

    def claim(self) -> list[str]:
        claimed = []
        with db_session() as db:
            now = utcnow()
            rows = db.scalars(select(WorkflowRun).where(
                WorkflowRun.wake_requested.is_(True), WorkflowRun.state.in_(list(_RUNNABLE)),
                or_(WorkflowRun.lease_owner.is_(None), WorkflowRun.lease_expires_at < now)).limit(20)).all()
            for run in rows:
                with self._lock:
                    if run.id in self._active:
                        continue
                    self._active.add(run.id)
                run.lease_owner = self.worker_id
                run.lease_expires_at = now + timedelta(seconds=LEASE_SECONDS)
                run.wake_requested = False
                claimed.append(run.id)
        return claimed

    def _drive(self, run_id: str) -> None:
        try:
            advance(run_id)
        except WorkerCrash:
            log.error("simulated crash", extra={"ctx": {"run_id": run_id}})
            return  # lease stays until expiry, like a dead process
        except Exception:
            log.exception("run drive failed", extra={"ctx": {"run_id": run_id}})
        finally:
            with self._lock:
                self._active.discard(run_id)
        with db_session() as db:
            run = db.get(WorkflowRun, run_id)
            if run and run.lease_owner == self.worker_id:
                run.lease_owner, run.lease_expires_at = None, None


def drain(run_id: str) -> None:
    """Synchronously drive one run (tests and CLI). Honors wake flags like the worker."""
    with db_session() as db:
        run = db.get(WorkflowRun, run_id)
        run.wake_requested = False
    advance(run_id)
