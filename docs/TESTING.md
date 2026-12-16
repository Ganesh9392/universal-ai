# Testing

All counts below are from executed runs on the development machine (Windows 11, Python 3.14.4, Node 24.15). No test was marked passing without being run.

## Backend (pytest), 42 tests

```
cd backend
.venv/Scripts/python -m pytest tests -q        # Windows (use .venv/bin/python on Linux/macOS)
```

Each session uses a fresh SQLite database and object store in a temp directory. Runs are driven synchronously (`engine.drain`) and only the deterministic rules provider is active (API keys are blanked).

| File | Covers |
|---|---|
| `test_flows_booking.py` (6) | Florist booking with clarification, explicit approval (a chat "yes" is ignored) and read-back verification; rejecting an approval creates nothing; viewer denied; doctor appointment; flight request leads to a capability gap; cancel an existing booking |
| `test_flows_documents.py` (10) | Logistics extraction complete; missing fields lead to questions, answers, then completion; medical extraction does not invent a diagnosis; HSS cited answer; unauthorized patient not disclosed; HSS denied for archivist; ESS version comparison (approved v2 authoritative); prompt-injection passage flagged and not used; tenant isolation; mixed extract, policy check and freight booking |
| `test_recovery.py` (5) | Crash after the external commit is reconciled on recovery with no duplicate booking; a transient connector failure is retried and recorded; connector idempotency; only authorized users can decide approvals; cancel while awaiting approval |
| `test_security.py` (12) | Upload validation (extension, spoofed PDF, size), filename sanitising, storage path traversal, cross-tenant artifact access, manifest safety rules, arbitrary handler rejected, edited plan without approval gate rejected, unpublished capability rejected, restricted data never routed to an external LLM |
| `test_api.py` (8) | Health, auth failures, full booking over HTTP including cross-tenant denial of an approval, upload and extraction over HTTP, executable upload rejected, admin permission checks, collection visibility |
| `test_evaluation.py` (1) | Runs the `core` evaluation suite and requires 9/9 |

Fault injection: `app.integrations.booking.sandbox.FAULTS` (`{"create": ["crash_after_commit"]}`, `{"search": ["transient"]}`).

## Evaluation suite

`backend/app/evaluation/datasets/core.json` has 9 side-effect-free cases: extraction field accuracy, clarification questions, cited answers, abstention on unanswerable or unauthorized questions, gap detection and policy denial.

* **Last run:** 9/9 passed, mean field accuracy 1.0.
* **How to run:** `python scripts/run_evaluation.py core` from `backend/`, or the Evaluations screen.

The suite drove one real fix: abstention now uses IDF-weighted coverage (DECISIONS #13).

## Frontend

* **Type check:** `cd frontend && npx tsc -b` (passes).
* **Browser end-to-end (Playwright), 3 tests:** `npx playwright test`. Uses the locally installed Microsoft Edge (`PW_CHANNEL=chromium` after `npx playwright install chromium` to use bundled Chromium). The config starts a fresh backend on :8000 and `vite preview` on :4173.
  1. Florist booking through the UI: plan review, graph, Run plan, clarification, approval card with SANDBOX label, Approve, VERIFIED SUCCESS, evidence and timeline.
  2. Clinician asks the HSS question and gets a cited answer `[C1]`.
  3. Viewer: admin navigation hidden; unsupported translation request shows the capability gap.

  This suite found a real bug: requests answered before their DB transaction committed (DECISIONS #15).

## Not tested (environment limits)

* **PostgreSQL / Compose:** the Docker daemon was not running. Verified only that the migration renders valid PostgreSQL DDL (`alembic upgrade head --sql`) and `docker compose config` validates.
* **Real LLM providers:** no `ANTHROPIC_API_KEY` or vLLM server was available. The Anthropic and OpenAI-compatible adapters are implemented but were not exercised against live endpoints.
* **Qdrant and S3/MinIO adapters:** not exercised (default SQL vector store and local object store are tested).
* **OCR:** not configured; scanned documents are marked `needs_ocr`.
* **Load and concurrency:** no load testing. Lease-based claiming has no multi-process test.
