# Implementation status

Status legend:

* **Verified:** exercised by executed automated tests.
* **Implemented, untested:** code exists but was not exercised in this environment.
* **Not implemented.**

## Verified

* **Chat to plan:** Outcome Contracts (versioned), compilation to Workflow IR, static validation, policy preflight, plan review ("Run plan"), plan editing with full revalidation.
* **Runtime:**
  * DB-persisted states and checkpoints; approvals bound to parameter hashes; clarification pause/resume with deterministic replay.
  * Safe retries with backoff; crash recovery with connector reconciliation (no duplicates); cancellation; evidence receipts; outcome-based final status.
* **Booking (sandbox):** florist, doctor appointment, freight (in the mixed workflow), cancel. Includes alternatives when no exact slot exists, and read-back verification.
* **Extraction:** logistics and medical documents, the missing-field question loop, no invented values, and post-completion corrections as revision tasks.
* **Knowledge:**
  * HSS (patient ABAC) and ESS (version comparison with authoritative approved version).
  * Cited extractive answers, abstention (IDF-weighted), prompt-injection flagging, tenant isolation.
* **Mixed workflow:** extract, then policy check (logistics policy rules), then approval, then freight booking, then verification.
* **Capability gaps:** reported for unsupported types (translation, flights). Permission-only gaps are reported as denials.
* **API:** auth, conversations, tasks, files, capabilities, knowledge, models, audit, approvals, patterns, evaluations, and the SSE stream (exercised live against uvicorn with the in-process worker).
* **Frontend:** login, sidebar (search, rename, archive, delete), chat with attachments, inspector tabs, approval UI, and admin screens. Type-checked, built and covered by Playwright (Edge).
* **Hosted LLM (Groq, `openai/gpt-oss-120b`):** interpretation, extraction and answers run through it for internal and confidential data. Evaluation passes 9/9 with it. It falls back to the rules engine on errors or rate limits.
* **Persistence:** Alembic migration on SQLite. PostgreSQL DDL renders; there is no model drift.

## Implemented, untested here

* **PostgreSQL runtime** and the **Docker Compose stack** (backend, worker, frontend/nginx, postgres, redis; profiles qdrant, minio, vllm). The Docker daemon was unavailable.
* **Model providers:** the Anthropic adapter (`claude-opus-5-5`, adaptive thinking, structured output, server-side refusal fallbacks; no key available) and a self-hosted vLLM server (none available).
* **Storage adapters:** the Qdrant vector store and S3/MinIO object storage (the S3 adapter needs `boto3`, which is not in `requirements.txt`).
* **Standalone worker** (`python -m app.worker`). The same `Worker` class is tested in-process.
* **Reschedule** capability (shares its code path with cancel; no dedicated test).
* **Invoice extraction** (schema and sum rule present; no automated test).
* **Report generation (xlsx/json)** has no dedicated test.

## Not implemented / missing integrations

* **Integrations:**
  * Real booking providers: only the clearly labelled SANDBOX connector exists.
  * Payments (intentionally prohibited).
  * Outbound email/SMS.
* **Document processing:** OCR for scanned PDFs and images (marked `needs_ocr`), and a semantic embedding model (the `HashingEmbedder` is lexical).
* **Identity:** SSO/OIDC, token revocation/refresh, rate limiting, account lockout.
* **Operations:** metrics export (Prometheus/OpenTelemetry). Only structured JSON logs, the audit log and health endpoints exist; no metrics are fabricated.
* **Learning:** automatic workflow-pattern reuse in the compiler. Patterns are recorded and can be promoted by an admin, but the compiler does not yet consult them.

## Production gaps

1. Run the Compose stack and the full test suite against PostgreSQL. Add a multi-worker concurrency test.
2. Groq's free tier rate-limits within seconds under load. Use a paid tier or self-hosted model for sustained use, and extend the evaluation set beyond 9 cases before relying on model interpretation broadly.
3. Add rate limiting, SSO, a secrets manager, malware scanning and OCR.
4. Replace the sandbox connector with real provider connectors that implement the same interface: search/create/get/find_by_idempotency_key/cancel/reschedule.
5. Add observability metrics and alerting. Define backup and retention for audit and evidence.
