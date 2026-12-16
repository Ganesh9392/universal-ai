"""Knowledge capabilities: retrieval, grounded answers, version comparison, policy checks."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from sqlalchemy import select

from app.capabilities.base import CapabilityHandler, ExecutionContext
from app.contracts.evidence import Check, VerificationResult
from app.extraction.normalization import to_date
from app.intelligence.model_gateway import call_structured
from app.knowledge import service as ks
from app.persistence.models import KnowledgeChunk, KnowledgeDocument

SUMMARY_WORDS = ("summar", "chronolog", "timeline", "history", "overview", "review the chart", "chart review")


def _collection(ctx: ExecutionContext) -> str:
    return ctx.params.get("collection") or ctx.manifest.handler_config.get("collection")


class RetrieveHandler(CapabilityHandler):
    key = "knowledge.retrieve"
    description = "Authorized hybrid retrieval (BM25 + vector, RRF, lexical rerank) from one collection."

    def execute(self, ctx: ExecutionContext, inputs: dict) -> dict:
        produced = ctx.manifest.produces[0]
        q_src, q_type = inputs["query"], inputs.get("query__type")
        if q_type == "validated_records":
            rec = q_src["records"][0]["data"]
            template = ctx.manifest.handler_config.get("query_template", "")
            query = template.format(**{k: ("" if v is None else v) for k, v in rec.items()}) or json.dumps(rec)
        else:
            query = q_src["text"]
        docs = inputs.get("documents")
        if docs is not None:
            res = ks.retrieve_from_texts(query, docs["documents"], k=ctx.params.get("top_k", 6))
        else:
            res = ks.retrieve(ctx.db, ctx.principal, collection_id=_collection(ctx), query=query,
                              k=ctx.params.get("top_k", 6))
        flagged = sum(p["injection_suspected"] for p in res["passages"])
        ctx.emit("capability.note", {"message": f"Retrieved {len(res['passages'])} passage(s) from "
                                                f"{res['collection_name']} ({res['authorized_candidates']} "
                                                f"authorized chunks searched)",
                                     "flagged_injection": flagged})
        return {produced: res}

    def verify(self, ctx: ExecutionContext, inputs: dict, outputs: dict) -> VerificationResult:
        res = next(iter(outputs.values()))
        checks = []
        if res["collection"] == "task_uploads":
            checks.append(Check(name="task_scoped_sources", passed=True, detail="passages from the user's uploads"))
        else:
            for p in res["passages"]:
                checks.append(Check(name=f"source_exists_and_authorized:{p['chunk_id']}",
                                    passed=ks.chunk_still_accessible(ctx.db, ctx.principal, p["chunk_id"])))
            if not res["passages"]:
                checks.append(Check(name="passages_found", passed=False, severity="warning",
                                    detail="no authorized passages matched"))
        for p in res["passages"]:
            if p["injection_suspected"]:
                checks.append(Check(name=f"prompt_injection_flagged:{p['chunk_id']}", passed=False,
                                    severity="warning", detail="instruction-like text quarantined; not used as evidence"))
        return VerificationResult.from_checks("retrieval_authorization", checks,
                                              [{"chunk_id": p["chunk_id"], "document_id": p["document_id"]}
                                               for p in res["passages"]])


class AnswerHandler(CapabilityHandler):
    key = "knowledge.answer"
    description = "Grounded answer/summary with citations from retrieved passages, or explicit abstention."

    def execute(self, ctx: ExecutionContext, inputs: dict) -> dict:
        retrieval = inputs["passages"]
        question = inputs["question"]["text"]
        summary = any(w in question.lower() for w in SUMMARY_WORDS)
        answer = None
        if not retrieval["insufficient_evidence"] and retrieval["passages"]:
            sensitivity = "restricted" if retrieval.get("domain") == "hss" else ctx.contract.data_sensitivity.value
            res, routing = call_structured(ctx.db, purpose="answer", sensitivity=sensitivity,
                                           system=ks.ANSWER_SYSTEM, prompt=ks.llm_answer_prompt(question, retrieval),
                                           schema=ks.ANSWER_SCHEMA, task_id=ctx.task_id, run_id=ctx.run_id)
            if res is not None:
                answer = ks.answer_from_llm(res.data, retrieval)
                answer["model"] = {"provider": res.provider, "model": res.model}
        if answer is None:
            answer = ks.extractive_answer(question, retrieval, summary=summary)
        answer["synthetic_data"] = retrieval.get("synthetic_data", False)
        answer["question"] = question
        return {"grounded_answer": answer}

    def verify(self, ctx: ExecutionContext, inputs: dict, outputs: dict) -> VerificationResult:
        ans = outputs["grounded_answer"]
        retrieved = {p["chunk_id"]: p for p in inputs["passages"]["passages"]}
        checks: list[Check] = []
        if ans["abstained"]:
            should = inputs["passages"]["insufficient_evidence"] or not retrieved
            checks.append(Check(name="abstention_justified", passed=True,
                                detail="insufficient evidence" if should else "no claim could be grounded"))
            return VerificationResult.from_checks("citation_grounding", checks, summary="Abstained: insufficient evidence")
        for c in ans["citations"]:
            in_retrieval = c["chunk_id"] in retrieved
            checks.append(Check(name=f"citation_from_retrieval:{c['citation_id']}", passed=in_retrieval))
            if inputs["passages"]["collection"] != "task_uploads":
                checks.append(Check(name=f"citation_source_accessible:{c['citation_id']}",
                                    passed=ks.chunk_still_accessible(ctx.db, ctx.principal, c["chunk_id"])))
                row = ctx.db.get(KnowledgeChunk, c["chunk_id"])
                meta_ok = row is not None and row.section == c.get("section") and row.page == c.get("page")
                checks.append(Check(name=f"citation_location_matches_source:{c['citation_id']}", passed=meta_ok))
        by_id = {c["citation_id"]: c for c in ans["citations"]}
        for i, claim in enumerate(ans["claims"], start=1):
            texts = [retrieved[by_id[x]["chunk_id"]]["text"] for x in claim["citation_ids"]
                     if x in by_id and by_id[x]["chunk_id"] in retrieved]
            support = ks.claim_support(claim["text"], texts)
            checks.append(Check(name=f"claim_{i}_supported", passed=support >= 0.6,
                                detail=f"{support:.0%} of claim terms found in cited evidence",
                                severity="error" if support < 0.3 else "warning"))
        return VerificationResult.from_checks(
            "citation_grounding", checks, [{"chunk_id": c["chunk_id"], "citation_id": c["citation_id"]}
                                           for c in ans["citations"]],
            summary="Citations validated against retrieval results; claim support measured separately "
                    "from citation validity.")


class CompareVersionsHandler(CapabilityHandler):
    key = "knowledge.compare_versions"
    description = "Lists all versions of a document group with status/dates and diffs two versions with citations."

    def execute(self, ctx: ExecutionContext, inputs: dict) -> dict:
        res = ks.compare_versions(ctx.db, ctx.principal, collection_id=_collection(ctx), query=inputs["query"]["text"])
        return {"version_comparison": res}

    def verify(self, ctx: ExecutionContext, inputs: dict, outputs: dict) -> VerificationResult:
        res = outputs["version_comparison"]
        checks = [Check(name="document_group_found", passed=bool(res["versions"]))]
        for v in res["versions"]:
            doc = ctx.db.get(KnowledgeDocument, v["document_id"])
            checks.append(Check(name=f"version_exists:{v['version_label']}", passed=doc is not None))
        for ch in res["changes"]:
            for cid in ch["before_chunk_ids"] + ch["after_chunk_ids"]:
                checks.append(Check(name=f"change_cites_real_chunk:{cid}",
                                    passed=ks.chunk_still_accessible(ctx.db, ctx.principal, cid)))
        if res["authoritative"] is None:
            checks.append(Check(name="authoritative_version_identified", passed=False, severity="warning",
                                detail="no version is marked approved"))
        return VerificationResult.from_checks("version_provenance", checks)


_RULES_PATH = Path(__file__).resolve().parents[1] / "config" / "logistics_policy_rules.json"


class PolicyCheckHandler(CapabilityHandler):
    key = "policy.rule_check"
    description = "Checks a validated record against declarative policy rules, citing retrieved policy text."

    def execute(self, ctx: ExecutionContext, inputs: dict) -> dict:
        rules = json.loads(Path(ctx.manifest.handler_config.get("rules_file", _RULES_PATH)).read_text("utf-8"))
        record = inputs["record"]["records"][0]["data"]
        passages = inputs["policy"]["passages"]
        ref = ctx.reference_date or date.today()
        findings = []
        for r in rules["rules"]:
            if not _rule_fires(r["when"], record, ref):
                continue
            cite = _best_passage(r["cite_terms"], passages)
            findings.append({"rule_id": r["id"], "severity": r["severity"], "finding": r["finding"],
                             "citation": {"chunk_id": cite["chunk_id"], "title": cite["title"],
                                          "section": cite.get("section"), "quote": cite["text"][:240]}
                             if cite else None})
        compliant = not any(f["severity"] == "blocking" for f in findings)
        return {"policy_assessment": {"compliant": compliant, "findings": findings, "rules_version": rules["version"],
                                      "evaluated_rules": len(rules["rules"])}}

    def verify(self, ctx: ExecutionContext, inputs: dict, outputs: dict) -> VerificationResult:
        res = outputs["policy_assessment"]
        retrieved = {p["chunk_id"] for p in inputs["policy"]["passages"]}
        checks = [Check(name="rules_evaluated", passed=res["evaluated_rules"] > 0)]
        for f in res["findings"]:
            c = f["citation"]
            checks.append(Check(name=f"finding_cited:{f['rule_id']}", passed=c is not None and c["chunk_id"] in retrieved,
                                severity="warning", detail="finding supported by retrieved policy text"
                                if c else "no supporting policy passage retrieved"))
        return VerificationResult.from_checks("policy_citation", checks)


def _rule_fires(when: dict, rec: dict, ref: date) -> bool:
    v = rec.get(when["field"])
    op = when["op"]
    if op == "missing":
        return v in (None, "", [])
    if v is None:
        return False
    if op == "eq":
        return v == when["value"]
    if op == "gt":
        return float(v) > float(when["value"])
    if op == "lead_days_lt":
        d = to_date(v)
        return d is not None and (d - ref).days < when["value"]
    if op == "and_missing":
        return v == when["value"] and rec.get(when["other"]) in (None, "", [])
    if op == "gt_and_not":
        return float(v) > float(when["value"]) and rec.get(when["other"]) is not True
    return False


def _best_passage(terms: list[str], passages: list[dict]) -> dict | None:
    scored = [(sum(t.lower() in p["text"].lower() for t in terms), p) for p in passages if not p["injection_suspected"]]
    scored = [s for s in scored if s[0] > 0]
    return max(scored, key=lambda s: s[0])[1] if scored else None


def ensure_chunk_rows(ctx: ExecutionContext, ids: list[str]) -> int:
    return len(ctx.db.scalars(select(KnowledgeChunk.id).where(KnowledgeChunk.id.in_(ids))).all())
