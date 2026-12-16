# Architecture

Meridian is a single, self-hosted execution platform. A user describes an outcome in chat. The platform turns that into a typed **Outcome Contract** and compiles it into a typed, statically validated **Workflow IR** built only from published capabilities. It then runs the workflow on one persistent runtime, with approval gates and verification, and reports a final status computed from evidence.

```
 chat message
     |
     v
 Interpreter (LLM via model gateway, or labelled rules engine)   app/intelligence/interpreter.py
     |  structured interpretation (validated, allowlisted values only)
     v
 Contract generator  -> OutcomeContract (versioned, persisted)    app/intelligence/contract_generator.py
     |
     v
 Workflow compiler (backward chaining over semantic types)        app/compiler/compiler.py
     |  capability discovery + hard filters                       app/capabilities/discovery.py
     |  approval gates + final verification node inserted
     v
 Static validator (26 rule codes)                                 app/compiler/validator.py
     |
     v
 Policy preflight (independent of any model)                      app/policy/engine.py
     |
     v
 Runtime (DB-persisted state machine, leases, checkpoints)        app/runtime/engine.py
     |  capability handlers (code allowlist)                      app/capabilities/handlers/*
     |  connectors (sandbox booking, storage, vector store)       app/integrations/*
     v
 Verification per node + outcome evaluation -> final status       app/runtime/outcome.py
```

## Components

| Layer | Module | Responsibility |
|---|---|---|
| API | `app/main.py`, `app/api/*` | FastAPI app under `/api/v1`: JWT auth, correlation IDs, error mapping, SSE event stream |
| Identity | `app/identity/principal.py` | Roles to permissions (RBAC) plus user attributes (ABAC, e.g. `patient_access`) |
| Contracts | `app/contracts/*` | Pydantic models: semantic types, Outcome Contract, capability manifest, Workflow IR, execution states, evidence |
| Intelligence | `app/intelligence/*` | Model gateway (provider-independent routing by data sensitivity), interpreter, contract generator |
| Capabilities | `app/capabilities/*` | Registry with lifecycle, manifest JSON files, discovery, handler implementations |
| Compiler | `app/compiler/*` | Contract to Workflow IR, plus static validation |
| Policy | `app/policy/engine.py` | Preflight: tenant scope, permissions, approval authority, collection and patient access, model routes |
| Runtime | `app/runtime/*` | Run state machine, node execution, retries, approvals, clarifications, recovery, compensation, finalization |
| Extraction | `app/extraction/*` | Schema-driven extraction (JSON schema files), normalization, grounding of LLM output, validation rules |
| Knowledge | `app/knowledge/*` | Chunking, hashing embedder, hybrid retrieval (BM25 + vectors), authorization filters, grounded answers, version comparison |
| Files | `app/files/*` | Upload validation (size, extension, magic bytes), text extraction, tenant-checked access |
| Evaluation | `app/evaluation/*` | Dataset-driven regression runner over the real pipeline |
| Frontend | `frontend/src` | React workbench: sidebar, chat, execution inspector (8 tabs), admin screens |

## Three capability families on one core

* **Booking:** prepare_request, search, select, create (approval, idempotent, compensation = cancel), verify (read-back), parse_reference, cancel and reschedule. The sandbox connector serves the florist, clinic and freight domains and is labelled SANDBOX everywhere.
* **Extraction:** document.parse, extraction.structured, extraction.validate (clarification loop) and report.generate. Schemas cover medical_patient, logistics_shipment, invoice, florist_order, doctor_appointment, freight_booking and booking_reference.
* **Knowledge:** knowledge.retrieve, knowledge.retrieve_policy, knowledge.answer, knowledge.compare_versions and logistics.policy_check.

Mixed workflows need no special code. The compiler chains capabilities across families through semantic types. For example, an extracted shipment yields `validated_records`, which feeds the policy check (`policy_assessment`), which feeds the freight booking.

## Run lifecycle

Task and run states are a closed transition table in `app/contracts/execution.py`:

* **Pre-run:** CREATED, UNDERSTANDING, NEEDS_CLARIFICATION, CONTRACT_READY, PLANNING, PLAN_READY, POLICY_CHECKING
* **During the run:** RUNNING, AWAITING_APPROVAL, PAUSED, RECOVERING, VERIFYING
* **Terminal:** COMPLETED, PARTIALLY_COMPLETED, FAILED, CANCELLED, REJECTED

Node states are pending, running, waiting_input, waiting_approval, completed, skipped, failed, rejected, cancelled and needs_reconciliation.

The **final status** is VERIFIED_SUCCESS, PARTIALLY_VERIFIED, UNVERIFIED, FAILED, REJECTED or REQUIRES_USER_ACTION. It is computed from the verification evidence of the nodes that produced the contract's expected outcomes, never from the model's own claims.

## Workers

`Worker` (in `app/runtime/engine.py`) polls for runs with `wake_requested` and claims each with a DB lease, so two workers never drive the same run. It can run inside the API process (`RUN_WORKER_IN_API=true`, local default) or as separate processes (`python -m app.worker`, the Compose default). On startup, `recover_runs()` resets nodes left `running` by a dead worker. Before any re-execution, nodes that write externally reconcile with the connector by idempotency key.
