# Testing

All counts below are from executed runs on the development machine (Windows 11, Python 3.14.4, Node 24.15). No test was marked passing without being run.

## Backend (pytest), 54 tests

```
cd backend
.venv/Scripts/python -m pytest tests -q        # Windows (use .venv/bin/python on Linux/macOS)
```

Each session uses a fresh SQLite database and object store in a temp directory. Runs are driven synchronously (`engine.drain`) and only the deterministic rules provider is active. API keys, including any in `backend/.env`, are blanked, so tests never call a real model.

| File | Covers |
|---|---|
| `test_flows_booking.py` (6) | Florist booking with clarification, explicit approval (a chat "yes" is ignored) and read-back verification; rejecting an approval creates nothing; viewer denied; doctor appointment; flight request leads to a capability gap; cancel an existing booking |
| `test_flows_documents.py` (10) | Logistics extraction complete; missing fields lead to questions, answers, then completion; medical extraction does not invent a diagnosis; HSS cited answer; unauthorized patient not disclosed; HSS denied for archivist; ESS version comparison (approved v2 authoritative); prompt-injection passage flagged and not used; tenant isolation; mixed extract, policy check and freight booking |
| `test_recovery.py` (5) | Crash after the external commit is reconciled on recovery with no duplicate booking; a transient connector failure is retried and recorded; connector idempotency; only authorized users can decide approvals; cancel while awaiting approval |
| `test_security.py` (12) | Upload validation (extension, spoofed PDF, size), filename sanitising, storage path traversal, cross-tenant artifact access, manifest safety rules, arbitrary handler rejected, edited plan without approval gate rejected, unpublished capability rejected, restricted data never routed to an external LLM |
| `test_api.py` (8) | Health, auth failures, full booking over HTTP including cross-tenant denial of an approval, upload and extraction over HTTP, executable upload rejected, admin permission checks, collection visibility |
| `test_model_gateway.py` (12) | Hosted adapter with mocked HTTP: valid output; schema violation, non-JSON and bad key rejected; `json_object` retry; short rate-limit wait; key required; routing prefers hosted for confidential data but never for restricted; failing model falls back to rules; platform-decided outcomes; patient requests restricted; LLM+rules extraction merge never invents values |
| `test_evaluation.py` (1) | Runs the `core` evaluation suite and requires 9/9 |

Fault injection: `app.integrations.booking.sandbox.FAULTS` (`{"create": ["crash_after_commit"]}`, `{"search": ["transient"]}`).

## Evaluation suite

`backend/app/evaluation/datasets/core.json` has 9 side-effect-free cases: extraction field accuracy, clarification questions, cited answers, abstention on unanswerable or unauthorized questions, gap detection and policy denial.

* **Rules engine only:** 9/9 passed, mean field accuracy 1.0.
* **With Groq (`openai/gpt-oss-120b`) active:** the first run passed 7/9. That run exposed the model choosing intermediate outcome types (DECISIONS #18) and dropping fields the rules engine extracts (#19). After those fixes: 9/9 passed, mean field accuracy 1.0. Patient-related requests were handled only by the rules engine, as designed. One Groq call was rate-limited and fell back.
* **How to run:** `python scripts/run_evaluation.py core` from `backend/`, or the Evaluations screen.

The suite drove one real fix: abstention now uses IDF-weighted coverage (DECISIONS #13).

## Frontend

* **Type check:** `cd frontend && npx tsc -b` (passes).
* **Browser end-to-end (Playwright), 3 tests:** `npx playwright test`. Uses the locally installed Microsoft Edge (`PW_CHANNEL=chromium` after `npx playwright install chromium` to use bundled Chromium). The config starts a fresh backend on :8000 (model keys blanked, so the rules engine is used) and `vite preview` on :4173.
  1. Florist booking through the UI: plan review, graph, Run plan, clarification, approval card with SANDBOX label, Approve, VERIFIED SUCCESS, evidence and timeline.
  2. Clinician asks the HSS question and gets a cited answer `[C1]`.
  3. Viewer: admin navigation hidden; unsupported translation request shows the capability gap.

  This suite found a real bug: requests answered before their DB transaction committed (DECISIONS #15).

## Not tested (environment limits)

* **PostgreSQL / Compose:** the Docker daemon was not running. Verified only that the migration renders valid PostgreSQL DDL (`alembic upgrade head --sql`) and `docker compose config` validates.
* **Real LLM providers:** Groq (hosted OpenAI-compatible) was exercised live, via the evaluation suite and live requests through the API. Anthropic (no key) and a self-hosted vLLM server were not.
* **Qdrant and S3/MinIO adapters:** not exercised (default SQL vector store and local object store are tested).
* **OCR:** not configured; scanned documents are marked `needs_ocr`.
* **Load and concurrency:** no load testing. Lease-based claiming has no multi-process test.
