"""document.parse: turn the task's uploaded artifacts into text, with authorization and integrity checks."""
from __future__ import annotations

import hashlib

from app.capabilities.base import CapabilityHandler, ExecutionContext
from app.contracts.evidence import Check, VerificationResult
from app.core.exceptions import BusinessRuleError
from app.files.service import get_artifact_checked, read_text


class DocumentParseHandler(CapabilityHandler):
    key = "document.parse"
    description = "Reads uploaded documents (PDF, DOCX, TXT, CSV, XLSX, HTML, JSON) into text with page offsets."

    def execute(self, ctx: ExecutionContext, inputs: dict) -> dict:
        files = inputs["files"]["files"]
        docs, warnings = [], []
        for f in files:
            art = get_artifact_checked(ctx.db, ctx.principal, f["artifact_id"])
            if art.processing_status != "processed":
                warnings.append(f"{art.filename}: {art.processing_error or art.processing_status}")
                continue
            text = read_text(art)
            docs.append({"artifact_id": art.id, "filename": art.filename, "text": text,
                         "pages": (art.meta or {}).get("pages") or [], "sha256_text":
                         hashlib.sha256(text.encode()).hexdigest(), "untrusted": True})
        if not docs:
            raise BusinessRuleError("None of the uploaded files contain readable text",
                                    details={"warnings": warnings})
        ctx.emit("capability.note", {"message": f"Parsed {len(docs)} document(s)", "warnings": warnings})
        return {"document_texts": {"documents": docs, "warnings": warnings}}

    def verify(self, ctx: ExecutionContext, inputs: dict, outputs: dict) -> VerificationResult:
        checks = []
        for d in outputs["document_texts"]["documents"]:
            art = get_artifact_checked(ctx.db, ctx.principal, d["artifact_id"])
            stored = read_text(art)
            checks.append(Check(name=f"text_integrity:{d['filename']}",
                                passed=hashlib.sha256(stored.encode()).hexdigest() == d["sha256_text"],
                                detail="extracted text matches the stored derivative"))
            checks.append(Check(name=f"non_empty:{d['filename']}", passed=bool(d["text"].strip())))
        for w in outputs["document_texts"]["warnings"]:
            checks.append(Check(name="unreadable_file", passed=False, detail=w, severity="warning"))
        return VerificationResult.from_checks("document_integrity", checks,
                                              [{"artifact_id": d["artifact_id"]} for d in
                                               outputs["document_texts"]["documents"]])
