"""Task orchestration: message -> interpretation -> Outcome Contract -> compiled plan -> preflight -> run.

This is the only place that moves a task through the pre-execution states. The runtime takes over once a run
starts. Message routing within a conversation:
  * task waiting on a node's clarification   -> the message answers it (runtime replays answers)
  * task waiting on contract-level questions -> the request is re-interpreted with the answer
  * task with a plan awaiting review         -> the message revises the request (new contract version)
  * task awaiting approval                   -> approvals are only accepted through the explicit approval action
  * finished extraction + correction message -> a revision task re-runs validation with the correction
  * otherwise                                -> a new task
"""
from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.compiler.compiler import compile_contract
from app.compiler.validator import validate_graph
from app.contracts.execution import TERMINAL, ExecState, FinalStatus, assert_transition
from app.contracts.outcome import OutcomeContract
from app.contracts.workflow_ir import NodeType, WorkflowGraph
from app.core.exceptions import AuthorizationError, CompilationError, ConflictError, NotFoundError, PolicyViolation
from app.core.util import new_id, utcnow
from app.extraction.engine import extract, get_schema
from app.files.service import get_artifact_checked, read_text
from app.identity.principal import Principal
from app.intelligence.contract_generator import generate_contract
from app.intelligence.interpreter import interpret
from app.persistence.audit import audit, emit
from app.persistence.models import (Conversation, ConversationMessage, KnowledgeCollection, NodeRun,
                                    OutcomeContractRow, Task, WorkflowRun, WorkflowVersion)
from app.policy.engine import preflight
from app.runtime import engine

CORRECTION_CUE = re.compile(r"\b(change|correct|correction|update|actually|should be|is wrong|set|fix|instead)\b", re.I)


# ------------------------------------------------------------------ helpers
def _state(task: Task, target: ExecState) -> None:
    task.state = assert_transition(task.state, target).value


def _say(db: Session, task: Task, content: str, kind: str = "text", data: dict | None = None) -> None:
    db.add(ConversationMessage(id=new_id("msg"), conversation_id=task.conversation_id, task_id=task.id,
                               role="assistant", kind=kind, content=content, data=data or {}))


def get_task_checked(db: Session, principal: Principal, task_id: str) -> Task:
    task = db.get(Task, task_id)
    if task is None or task.org_id != principal.org_id:
        raise NotFoundError("Task not found")
    if task.user_id != principal.user_id and not principal.has("audit.read"):
        raise NotFoundError("Task not found")
    return task


def get_conversation_checked(db: Session, principal: Principal, conversation_id: str) -> Conversation:
    conv = db.get(Conversation, conversation_id)
    if conv is None or conv.org_id != principal.org_id or conv.deleted_at is not None or \
            (conv.user_id != principal.user_id and not principal.has("audit.read")):
        raise NotFoundError("Conversation not found")
    return conv


def current_contract(db: Session, task: Task) -> OutcomeContract | None:
    if not task.current_contract_row:
        return None
    return OutcomeContract.model_validate(db.get(OutcomeContractRow, task.current_contract_row).body)


def current_workflow(db: Session, task: Task) -> WorkflowVersion | None:
    return db.get(WorkflowVersion, task.current_workflow_row) if task.current_workflow_row else None


def _collections(db: Session, principal: Principal) -> dict[str, str]:
    return {c.id: c.name for c in db.scalars(select(KnowledgeCollection).where(
        KnowledgeCollection.org_id == principal.org_id))}


def _attachments(db: Session, principal: Principal, ids: list[str]) -> list[dict]:
    out = []
    for aid in ids:
        art = get_artifact_checked(db, principal, aid)
        out.append({"artifact_id": art.id, "filename": art.filename, "status": art.processing_status, "art": art})
    return out


def _first_user_message(db: Session, task: Task) -> ConversationMessage | None:
    return db.scalars(select(ConversationMessage).where(ConversationMessage.task_id == task.id,
                                                        ConversationMessage.role == "user")
                      .order_by(ConversationMessage.created_at)).first()


# ------------------------------------------------------------------ public API
def create_task(db: Session, principal: Principal, text: str, attachment_ids: list[str],
                conversation_id: str | None = None) -> Task:
    principal.require("task.create")
    if conversation_id:
        conv = get_conversation_checked(db, principal, conversation_id)
    else:
        conv = Conversation(id=new_id("conv"), org_id=principal.org_id, user_id=principal.user_id,
                            title=(text.strip().splitlines() or ["New task"])[0][:120] or "New task")
        db.add(conv)
        db.flush()
    atts = _attachments(db, principal, attachment_ids)
    task = Task(id=new_id("task"), org_id=principal.org_id, user_id=principal.user_id, conversation_id=conv.id,
                title=(text.strip().splitlines() or ["Task"])[0][:120] or "Task", request_text=text,
                state=ExecState.CREATED.value, attachment_ids=[a["artifact_id"] for a in atts])
    db.add(task)
    db.flush()
    for a in atts:
        a["art"].conversation_id, a["art"].task_id = conv.id, task.id
    msg = ConversationMessage(id=new_id("msg"), conversation_id=conv.id, task_id=task.id, role="user", kind="text",
                              content=text, data={"attachments": [{"artifact_id": a["artifact_id"],
                                                                   "filename": a["filename"]} for a in atts]})
    db.add(msg)
    audit(db, org_id=principal.org_id, user_id=principal.user_id, action="task.create", target_type="task",
          target_id=task.id, detail={"attachments": len(atts)})
    emit(db, task_id=task.id, type="task.created", data={"conversation_id": conv.id})
    _state(task, ExecState.UNDERSTANDING)
    db.flush()
    understand_and_plan(db, principal, task, msg)
    return task


def understand_and_plan(db: Session, principal: Principal, task: Task, msg: ConversationMessage,
                        revision_note: str | None = None) -> None:
    atts = _attachments(db, principal, task.attachment_ids or [])
    att_texts = [read_text(a["art"]) for a in atts if a["status"] == "processed"]
    interp = interpret(db, task.request_text, att_texts, _collections(db, principal), task_id=task.id)
    prev = current_contract(db, task)
    first = _first_user_message(db, task) or msg
    contract = generate_contract(interp, task_id=task.id, request_text=task.request_text, message_id=first.id,
                                 received_at=first.created_at, attachments=atts,
                                 contract_id=prev.contract_id if prev else None,
                                 version=(prev.contract_version + 1) if prev else 1)
    row = OutcomeContractRow(id=new_id("ocr"), task_id=task.id, contract_id=contract.contract_id,
                             version=contract.contract_version, body=contract.model_dump(mode="json"),
                             revision_note=revision_note)
    db.add(row)
    db.flush()
    task.current_contract_row = row.id
    task.category, task.domain = contract.task_category.value, contract.domain
    emit(db, task_id=task.id, type="contract.created",
         data={"contract_id": contract.contract_id, "version": contract.contract_version,
               "category": contract.task_category.value, "method": interp.method})
    if contract.open_questions:
        _state(task, ExecState.NEEDS_CLARIFICATION)
        lines = "\n".join(f"- {q['question']}" for q in contract.open_questions)
        _say(db, task, f"Before I can plan this I need a bit more information:\n{lines}", kind="clarification",
             data={"scope": "contract", "questions": contract.open_questions})
        return
    _state(task, ExecState.CONTRACT_READY)
    compile_plan(db, principal, task, contract)


def compile_plan(db: Session, principal: Principal, task: Task, contract: OutcomeContract) -> WorkflowVersion:
    _state(task, ExecState.PLANNING)
    prev = current_workflow(db, task)
    res = compile_contract(contract, principal, db, has_attachments=bool(task.attachment_ids),
                           workflow_id=prev.workflow_id if prev else None,
                           version=(prev.version + 1) if prev else 1)
    row_contract = task.current_contract_row
    wv = WorkflowVersion(id=new_id("wfv"), task_id=task.id, workflow_id=res.graph.workflow_id if res.graph else
                         (prev.workflow_id if prev else new_id("wf")),
                         version=(prev.version + 1) if prev else 1, contract_row_id=row_contract,
                         graph=res.graph.model_dump(mode="json") if res.graph else None, compiled_ok=res.ok,
                         issues=[i.model_dump() for i in res.issues], gaps=[g.model_dump() for g in res.gaps],
                         selected_capabilities=res.selected_capabilities, source="compiler")
    db.add(wv)
    db.flush()
    task.current_workflow_row = wv.id
    emit(db, task_id=task.id, type="plan.compiled", data={"ok": res.ok, "gaps": len(res.gaps),
                                                         "issues": len(res.issues)})
    if not res.ok and res.gaps and all(g.permission_only for g in res.gaps):
        _state(task, ExecState.REJECTED)
        task.final_status = FinalStatus.REJECTED.value
        denied = [g.reason for g in res.gaps]
        audit(db, org_id=principal.org_id, user_id=principal.user_id, action="task.compile_denied",
              target_type="task", target_id=task.id, outcome="denied", detail={"denied": denied})
        _say(db, task, "This request needs capabilities your account is not permitted to use, so nothing was "
             "executed:\n" + "\n".join(f"- {d}" for d in denied), kind="denied", data={"denied": denied})
        return wv
    if not res.ok:
        _state(task, ExecState.FAILED)
        task.final_status = FinalStatus.FAILED.value
        if res.gaps:
            lines = "\n".join(f"- Missing: **{g.missing_type}** (needed for {g.needed_for}). Reason: {g.reason}"
                              for g in res.gaps)
            _say(db, task, "I can't do this yet - the platform has no registered capability for part of the "
                           f"request. Nothing was executed.\n{lines}\nSee the Capabilities tab for the gap report "
                           "and a suggested implementation specification.", kind="gap",
                 data={"gaps": [g.model_dump() for g in res.gaps]})
        else:
            _say(db, task, "The workflow failed static validation and was not executed: "
                 + "; ".join(i.message for i in res.issues if i.severity == "error"), kind="error")
        return wv
    _state(task, ExecState.PLAN_READY)
    pf = preflight(db, principal, contract, res.graph)
    wv.preflight = pf
    if not pf["ok"]:
        _state(task, ExecState.REJECTED)
        task.final_status = FinalStatus.REJECTED.value
        audit(db, org_id=principal.org_id, user_id=principal.user_id, action="task.preflight_denied",
              target_type="task", target_id=task.id, outcome="denied", detail={"denied": pf["denied"]})
        _say(db, task, "This request is not permitted for your account, so nothing was executed:\n"
             + "\n".join(f"- {d}" for d in pf["denied"]), kind="denied", data={"denied": pf["denied"]})
        return wv
    if pf["required_approvals"]:
        steps = [n for n in res.graph.nodes if n.node_type == NodeType.CAPABILITY]
        _say(db, task, f"Plan ready ({len(steps)} steps). It will call an external system "
                       f"({', '.join(sorted({n.external_system for n in steps if n.external_system}))}) and change data "
                       "there, so I'll ask for your explicit approval of the exact parameters before that step. "
                       "Review the plan in the inspector, then press **Run plan**.", kind="plan",
             data={"workflow_row": wv.id})
        return wv
    run_plan(db, principal, task)
    return wv


def run_plan(db: Session, principal: Principal, task: Task, seed_inputs: dict | None = None) -> WorkflowRun:
    if task.user_id != principal.user_id:
        raise AuthorizationError("Only the task owner can start its plan")
    if task.state != ExecState.PLAN_READY.value:
        raise ConflictError(f"Task is {task.state}; a plan can only start from PLAN_READY")
    wv = current_workflow(db, task)
    contract = current_contract(db, task)
    graph = WorkflowGraph.model_validate(wv.graph)
    _state(task, ExecState.POLICY_CHECKING)
    issues = [i for i in validate_graph(graph, contract, db) if i.severity == "error"]
    pf = preflight(db, principal, contract, graph)  # re-checked: permissions/capabilities may have changed
    wv.preflight = pf
    if issues or not pf["ok"]:
        _state(task, ExecState.REJECTED)
        task.final_status = FinalStatus.REJECTED.value
        _say(db, task, "The plan no longer passes validation/policy checks: "
             + "; ".join([i.message for i in issues] + pf["denied"]), kind="denied")
        raise PolicyViolation("Plan failed re-validation", details={"issues": [i.model_dump() for i in issues],
                                                                    "denied": pf["denied"]})
    wv.plan_approved_by, wv.plan_approved_at = principal.user_id, utcnow()
    first = _first_user_message(db, task)
    files = [{"artifact_id": a["artifact_id"], "filename": a["filename"]}
             for a in _attachments(db, principal, task.attachment_ids or [])]
    base = {"user_request": {"text": task.request_text, "message_id": first.id if first else None,
                             "received_at": (first.created_at if first else task.created_at).isoformat()}}
    if files:
        base["uploaded_files"] = {"files": files}
    seeds = {}
    for n in graph.nodes:
        if seed_inputs and n.capability_id in seed_inputs:
            seeds[n.node_id] = seed_inputs[n.capability_id]
    run = engine.start_run(db, principal, task, wv, base, seeds)
    return run


def handle_message(db: Session, principal: Principal, conversation_id: str | None, text: str,
                   attachment_ids: list[str]) -> Task:
    """Route a chat message (see module docstring)."""
    if not conversation_id:
        return create_task(db, principal, text, attachment_ids)
    conv = get_conversation_checked(db, principal, conversation_id)
    if conv.user_id != principal.user_id:
        raise AuthorizationError("You can only write to your own conversations")
    task = db.scalars(select(Task).where(Task.conversation_id == conv.id).order_by(Task.created_at.desc())).first()
    if task is None:
        return create_task(db, principal, text, attachment_ids, conv.id)
    state = ExecState(task.state)

    def user_msg() -> ConversationMessage:
        m = ConversationMessage(id=new_id("msg"), conversation_id=conv.id, task_id=task.id, role="user",
                                kind="text", content=text, data={})
        db.add(m)
        db.flush()
        return m

    if state == ExecState.NEEDS_CLARIFICATION:
        run = db.get(WorkflowRun, task.current_run_id) if task.current_run_id else None
        if run is not None and run.state == ExecState.NEEDS_CLARIFICATION.value:
            m = user_msg()
            engine.provide_clarification(db, principal, task, text, m.id)
            return task
        m = user_msg()
        if attachment_ids:
            task.attachment_ids = list(task.attachment_ids or []) + [a["artifact_id"] for a in
                                                                     _attachments(db, principal, attachment_ids)]
        task.request_text = f"{task.request_text}\n{text}"
        _state(task, ExecState.UNDERSTANDING)
        understand_and_plan(db, principal, task, m, revision_note="clarification")
        return task
    if state == ExecState.PLAN_READY:
        m = user_msg()
        task.request_text = f"{task.request_text}\n{text}"
        _state(task, ExecState.UNDERSTANDING)
        understand_and_plan(db, principal, task, m, revision_note="user revision before execution")
        return task
    if state == ExecState.AWAITING_APPROVAL:
        user_msg()
        _say(db, task, "This step needs an explicit decision on the exact parameters. Please use the Approve or "
                       "Reject buttons in the Approvals panel (a chat reply is not treated as approval).", kind="status")
        return task
    if state not in TERMINAL:
        user_msg()
        _say(db, task, f"I'm still working on the current task (state: {state.value}). You can cancel it or wait "
                       "for it to finish.", kind="status")
        return task
    revision = _maybe_correction(db, principal, task, text)
    if revision is not None:
        return revision
    return create_task(db, principal, text, attachment_ids, conv.id)


def _maybe_correction(db: Session, principal: Principal, task: Task, text: str) -> Task | None:
    contract = current_contract(db, task)
    if contract is None or not contract.parameters.get("schema_id") or not task.current_run_id:
        return None
    if not CORRECTION_CUE.search(text) or contract.side_effect_policy.allow_external_writes:
        return None
    sd = get_schema(contract.parameters["schema_id"])
    probe = extract(sd, text, source={"kind": "message"}, reference_date=utcnow().date(), mode="message")
    if not any(v is not None for v in probe["data"].values()):
        return None
    prev_validate = db.scalars(select(NodeRun).where(NodeRun.run_id == task.current_run_id)).all()
    wv = current_workflow(db, task)
    graph = WorkflowGraph.model_validate(wv.graph)
    vnode = next((n for n in graph.nodes if n.capability_id == "extraction.validate"), None)
    if vnode is None:
        return None
    prior = next((nr.provided_inputs for nr in prev_validate if nr.node_id == vnode.node_id), []) or []
    new = Task(id=new_id("task"), org_id=principal.org_id, user_id=principal.user_id,
               conversation_id=task.conversation_id, title=f"Revision: {task.title}"[:120],
               request_text=task.request_text, state=ExecState.CREATED.value, attachment_ids=task.attachment_ids)
    db.add(new)
    db.flush()
    m = ConversationMessage(id=new_id("msg"), conversation_id=task.conversation_id, task_id=new.id, role="user",
                            kind="text", content=text, data={"revision_of": task.id})
    db.add(m)
    db.flush()
    body = contract.model_dump(mode="json")
    body.update({"contract_id": new_id("oc"), "task_id": new.id, "contract_version": 1,
                 "parameters": {**contract.parameters, "revision_of": task.id}})
    revised = OutcomeContract.model_validate(body)
    row = OutcomeContractRow(id=new_id("ocr"), task_id=new.id, contract_id=revised.contract_id, version=1,
                             body=revised.model_dump(mode="json"), revision_note=f"correction of {task.id}")
    db.add(row)
    db.flush()
    new.current_contract_row, new.category, new.domain = row.id, task.category, task.domain
    _state(new, ExecState.UNDERSTANDING)
    _state(new, ExecState.CONTRACT_READY)
    _say(db, new, f"Applying your correction as a revision of the previous result (task {task.id}). Earlier "
                  "values are kept in each field's history.", kind="status")
    wv_new = compile_plan_for_revision(db, principal, new, revised)
    if wv_new is not None and new.state == ExecState.PLAN_READY.value:
        run_plan(db, principal, new, seed_inputs={"extraction.validate": prior + [
            {"text": text, "message_id": m.id, "at": utcnow().isoformat(), "record_index": 0}]})
    return new


def compile_plan_for_revision(db: Session, principal: Principal, task: Task, contract: OutcomeContract):  # noqa: ANN201
    """Compile without auto-starting (the caller seeds the correction before starting)."""
    _state(task, ExecState.PLANNING)
    res = compile_contract(contract, principal, db, has_attachments=bool(task.attachment_ids))
    wv = WorkflowVersion(id=new_id("wfv"), task_id=task.id, workflow_id=res.graph.workflow_id if res.graph else new_id("wf"),
                         version=1, contract_row_id=task.current_contract_row,
                         graph=res.graph.model_dump(mode="json") if res.graph else None, compiled_ok=res.ok,
                         issues=[i.model_dump() for i in res.issues], gaps=[g.model_dump() for g in res.gaps],
                         selected_capabilities=res.selected_capabilities, source="revision")
    db.add(wv)
    db.flush()
    task.current_workflow_row = wv.id
    if not res.ok:
        _state(task, ExecState.FAILED)
        return None
    _state(task, ExecState.PLAN_READY)
    wv.preflight = preflight(db, principal, contract, res.graph)
    if not wv.preflight["ok"]:
        _state(task, ExecState.REJECTED)
        return None
    return wv


def save_edited_plan(db: Session, principal: Principal, task: Task, graph_body: dict) -> WorkflowVersion:
    """Store a user-edited plan only if it passes the full compiler validation and preflight again."""
    if task.state != ExecState.PLAN_READY.value:
        raise ConflictError("Plans can only be edited before execution (PLAN_READY)")
    contract = current_contract(db, task)
    prev = current_workflow(db, task)
    try:
        graph = WorkflowGraph.model_validate(graph_body)
    except Exception as exc:
        raise CompilationError("Edited plan is not a valid Workflow IR document", details={"error": str(exc)[:500]})
    graph.workflow_id, graph.workflow_version = prev.workflow_id, prev.version + 1
    graph.originating_contract_id = contract.contract_id
    issues = validate_graph(graph, contract, db)
    pf = preflight(db, principal, contract, graph)
    errors = [i for i in issues if i.severity == "error"]
    if errors or not pf["ok"]:
        raise CompilationError("Edited plan rejected", details={"issues": [i.model_dump() for i in issues],
                                                                "denied": pf["denied"]})
    wv = WorkflowVersion(id=new_id("wfv"), task_id=task.id, workflow_id=prev.workflow_id, version=prev.version + 1,
                         contract_row_id=task.current_contract_row, graph=graph.model_dump(mode="json"),
                         compiled_ok=True, issues=[i.model_dump() for i in issues], gaps=[],
                         selected_capabilities=prev.selected_capabilities, preflight=pf, source="user_edit")
    db.add(wv)
    db.flush()
    task.current_workflow_row = wv.id
    emit(db, task_id=task.id, type="plan.edited", data={"version": wv.version})
    return wv


def cancel_task(db: Session, principal: Principal, task: Task) -> Task:
    """Cancel a task that has not started a run (e.g. waiting for plan review or contract clarification)."""
    if task.user_id != principal.user_id and not principal.is_admin:
        raise AuthorizationError("Only the task owner can cancel it")
    if ExecState(task.state) in TERMINAL:
        raise ConflictError(f"Task already {task.state}")
    _state(task, ExecState.CANCELLED)
    _say(db, task, "Task cancelled before execution. Nothing was executed.", kind="status")
    audit(db, org_id=principal.org_id, user_id=principal.user_id, action="task.cancel", target_type="task",
          target_id=task.id)
    return task
