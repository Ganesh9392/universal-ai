"""report.generate: write validated records (Excel) or other structured results (JSON) to an artifact."""
from __future__ import annotations

import io
import json

from app.capabilities.base import CapabilityHandler, ExecutionContext
from app.contracts.evidence import Check, VerificationResult
from app.core.util import sha256_of
from app.files.service import read_bytes, store_generated
from app.persistence.models import Artifact


class ReportHandler(CapabilityHandler):
    key = "report.generate"
    description = "Generates an Excel workbook (records + provenance sheets) or a JSON report artifact."

    def execute(self, ctx: ExecutionContext, inputs: dict) -> dict:
        content, typ = inputs["content"], inputs.get("content__type")
        if typ == "validated_records":
            data, fname, ctype, rows = self._xlsx(content), f"{content['schema_id']}_report.xlsx", \
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", len(content["records"])
            fmt = "xlsx"
        else:
            data = json.dumps(content, indent=2, default=str).encode()
            fname, ctype, rows, fmt = f"{typ}_report.json", "application/json", None, "json"
        art = store_generated(ctx.db, org_id=ctx.org_id, user_id=ctx.principal.user_id, task_id=ctx.task_id,
                              run_id=ctx.run_id, filename=fname, content_type=ctype, data=data,
                              meta={"source_type": typ, "rows": rows})
        ctx.db.flush()
        return {"report_file": {"artifact_id": art.id, "filename": fname, "format": fmt, "rows": rows,
                                "sha256": art.sha256, "content_sha256": sha256_of(content)}}

    @staticmethod
    def _xlsx(content: dict) -> bytes:
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.title = "records"
        records = content["records"]
        fields = list(records[0]["data"]) if records else []
        ws.append(["record_id", "source"] + fields)
        for r in records:
            row = [r["record_id"], (r.get("source") or {}).get("filename") or (r.get("source") or {}).get("kind")]
            for f in fields:
                v = r["data"].get(f)
                row.append(json.dumps(v) if isinstance(v, (list, dict)) else v)
            ws.append(row)
        pv = wb.create_sheet("provenance")
        pv.append(["record_id", "field", "method", "status", "quote", "uncertain"])
        for r in records:
            for f, p in r["provenance"].items():
                pv.append([r["record_id"], f, p.get("method"), p.get("status"), p.get("quote"), p.get("uncertain")])
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    def verify(self, ctx: ExecutionContext, inputs: dict, outputs: dict) -> VerificationResult:
        rep = outputs["report_file"]
        art = ctx.db.get(Artifact, rep["artifact_id"])
        checks = [Check(name="artifact_exists", passed=art is not None)]
        if art is not None:
            data = read_bytes(art)
            import hashlib
            checks.append(Check(name="artifact_hash_matches", passed=hashlib.sha256(data).hexdigest() == rep["sha256"]))
            if rep["format"] == "xlsx":
                from openpyxl import load_workbook
                wb = load_workbook(io.BytesIO(data), read_only=True)
                n = sum(1 for _ in wb["records"].iter_rows()) - 1
                checks.append(Check(name="row_count_matches_records", passed=n == rep["rows"], detail=f"{n} rows"))
        return VerificationResult.from_checks("artifact_integrity", checks, [{"artifact_id": rep["artifact_id"]}])
