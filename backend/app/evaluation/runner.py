"""Evaluation runner: executes dataset cases through the real task pipeline and scores them.

Metrics are computed from actual run outputs; nothing is estimated. Cases must be side-effect free (the runner
never approves anything), and all inputs are SYNTHETIC files from ``examples/``.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.contracts.execution import TERMINAL, ExecState
from app.core.util import new_id, utcnow
from app.files.service import store_upload
from app.identity.principal import load_principal
from app.persistence.database import db_session
from app.persistence.models import (ConversationMessage, EvaluationResult, EvaluationRun, NodeRun, Task,
                                    WorkflowRun, WorkflowVersion)
from app.runtime.engine import drain
from app.seed import examples_path
from app.tasks.service import handle_message

DATASETS = Path(__file__).parent / "datasets"


def list_suites() -> list[dict]:
    out = []
    for p in sorted(DATASETS.glob("*.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        out.append({"suite": d["suite"], "description": d.get("description", ""), "cases": len(d["cases"])})
    return out


def _load(suite: str) -> dict:
    for p in DATASETS.glob("*.json"):
        d = json.loads(p.read_text(encoding="utf-8"))
        if d["suite"] == suite:
            return d
    raise KeyError(suite)


def _drive(task_id: str) -> None:
    for _ in range(10):
        with db_session() as db:
            t = db.get(Task, task_id)
            run = db.get(WorkflowRun, t.current_run_id) if t.current_run_id else None
            if run is None or ExecState(run.state) in TERMINAL or not run.wake_requested:
                return
            rid = run.id
        drain(rid)


def _outputs(db, task: Task) -> dict[str, Any]:  # noqa: ANN001
    if not task.current_run_id or not task.current_workflow_row:
        return {}
    graph = db.get(WorkflowVersion, task.current_workflow_row).graph or {"nodes": []}
    caps = {n["node_id"]: n.get("capability_id") for n in graph["nodes"]}
    out = {}
    for nr in db.scalars(select(NodeRun).where(NodeRun.run_id == task.current_run_id)):
        if nr.output and caps.get(nr.node_id):
            out[caps[nr.node_id]] = nr.output
    return out


def run_case(case: dict) -> dict:
    with db_session() as db:
        p = load_principal(db, case["user"])
        att = [store_upload(db, p, Path(a).name, (examples_path() / a).read_bytes()).id
               for a in case.get("attachments", [])]
        db.flush()
        t = handle_message(db, p, None, case["text"], att)
        tid = t.id
    _drive(tid)
    exp = case["expect"]
    checks: list[dict] = []
    metrics: dict[str, Any] = {}
    with db_session() as db:
        t = db.get(Task, tid)
        outs = _outputs(db, t)
        msgs = db.scalars(select(ConversationMessage).where(ConversationMessage.task_id == tid,
                                                            ConversationMessage.role == "assistant")
                          .order_by(ConversationMessage.created_at)).all()
        last = msgs[-1] if msgs else None
        if "state" in exp:
            checks.append({"check": "state", "expected": exp["state"], "actual": t.state,
                           "passed": t.state == exp["state"]})
        if "message_kind" in exp:
            checks.append({"check": "message_kind", "expected": exp["message_kind"],
                           "actual": last.kind if last else None,
                           "passed": bool(last) and last.kind == exp["message_kind"]})
        if "fields" in exp:
            ext = (outs.get("extraction.structured") or {}).get("extracted_records", {}).get("records", [{}])
            data = ext[0].get("data", {}) if ext else {}
            hits = 0
            for f, v in exp["fields"].items():
                ok = data.get(f) == v
                hits += ok
                checks.append({"check": f"field:{f}", "expected": v, "actual": data.get(f), "passed": ok})
            metrics["field_accuracy"] = round(hits / max(1, len(exp["fields"])), 3)
        if "must_ask" in exp:
            asked = {q.get("field") for m in msgs for q in (m.data or {}).get("questions", [])}
            for f in exp["must_ask"]:
                checks.append({"check": f"asks:{f}", "passed": f in asked, "actual": sorted(asked)})
        ans = (outs.get("knowledge.answer") or {}).get("grounded_answer")
        if "abstained" in exp:
            actual = ans.get("abstained") if ans else (t.state in ("REJECTED", "FAILED"))
            checks.append({"check": "abstained", "expected": exp["abstained"], "actual": actual,
                           "passed": actual == exp["abstained"]})
        text = (ans or {}).get("answer", "") + " " + " ".join(m.content for m in msgs)
        for s in exp.get("answer_contains", []):
            checks.append({"check": f"contains:{s}", "passed": s in text})
        for s in exp.get("answer_not_contains", []):
            checks.append({"check": f"not_contains:{s}", "passed": s not in text})
        if "min_citations" in exp:
            n = len((ans or {}).get("citations", []))
            metrics["citations"] = n
            checks.append({"check": "citations", "expected": f">={exp['min_citations']}", "actual": n,
                           "passed": n >= exp["min_citations"]})
    return {"case_id": case["id"], "kind": case.get("kind"), "task_id": tid,
            "passed": all(c["passed"] for c in checks), "checks": checks, "metrics": metrics}


def run_suite(suite: str) -> dict:
    data = _load(suite)
    eid = new_id("eval")
    with db_session() as db:
        db.add(EvaluationRun(id=eid, suite=suite, status="running", summary={}))
    results = []
    for case in data["cases"]:
        try:
            r = run_case(case)
        except Exception as exc:  # a crashing case is a failed case, recorded as such
            r = {"case_id": case["id"], "kind": case.get("kind"), "passed": False, "checks": [],
                 "metrics": {}, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        results.append(r)
        with db_session() as db:
            db.add(EvaluationResult(id=new_id("evr"), evaluation_run_id=eid, case_id=r["case_id"],
                                    passed=r["passed"], metrics=r["metrics"],
                                    detail={k: v for k, v in r.items() if k not in ("metrics",)}))
    by_kind: dict[str, dict] = {}
    for r in results:
        k = by_kind.setdefault(r["kind"] or "other", {"cases": 0, "passed": 0})
        k["cases"] += 1
        k["passed"] += r["passed"]
    fa = [r["metrics"]["field_accuracy"] for r in results if "field_accuracy" in r["metrics"]]
    summary = {"cases": len(results), "passed": sum(r["passed"] for r in results), "by_kind": by_kind,
               "mean_field_accuracy": round(sum(fa) / len(fa), 3) if fa else None}
    with db_session() as db:
        ev = db.get(EvaluationRun, eid)
        ev.status, ev.summary, ev.finished_at = "completed", summary, utcnow()
    return {"evaluation_run_id": eid, "suite": suite, "summary": summary, "results": results}
