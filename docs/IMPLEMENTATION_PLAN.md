# Implementation plan (phases 0-11)

| Phase | Scope | Status |
|---|---|---|
| 0 | Inspect environment, choose defaults (see DECISIONS) | Done |
| 1 | Core contracts: semantic types, Outcome Contract, manifests, Workflow IR, execution states, evidence | Done |
| 2 | Persistence (models, Alembic), identity (RBAC/ABAC), audit, storage, file processing | Done |
| 3 | Capability registry + lifecycle, discovery, compiler, static validator, policy preflight | Done |
| 4 | Runtime: state machine, approvals bound to parameter hashes, clarifications, retries, timeouts, crash recovery, reconciliation, compensation, evidence, outcome verification | Done |
| 5 | Booking family on sandbox connector (florist, clinic, freight; create/verify/cancel/reschedule) | Done |
| 6 | Extraction family (7 schemas, normalization, grounding, validation, clarification loop, xlsx/json report) | Done |
| 7 | Knowledge family (chunking, hybrid retrieval, ABAC filtering, grounded answers with abstention, version comparison, policy check) | Done |
| 8 | Model gateway (Anthropic, OpenAI-compatible/vLLM, labelled rules engine; sensitivity routing) | Done (live providers untested) |
| 9 | FastAPI API, SSE, worker process, evaluation runner | Done |
| 10 | React workbench (3 panels, 8 inspector tabs, admin screens), Playwright | Done |
| 11 | Docker Compose, docs, final report | Done (Compose not run: no Docker daemon) |

Suggested next steps are listed under "Production gaps" in IMPLEMENTATION_STATUS.md.
