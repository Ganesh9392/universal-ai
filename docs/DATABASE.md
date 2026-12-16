# Database

The schema is defined with SQLAlchemy models in `backend/app/persistence/models.py` and migrated with Alembic (`backend/migrations/`, initial revision `8715cffc90ae`). JSON columns are `JSON` on SQLite and `JSONB` on PostgreSQL.

* **Local / tests:** SQLite (`DATABASE_URL` default `backend/data/platform.db`, WAL, foreign keys on). Tables are created on startup.
* **Compose / production:** PostgreSQL. Run `python -m alembic upgrade head` (the backend container does this on start). `alembic check` reports no drift against the models.

## Tables

| Area | Tables |
|---|---|
| Identity | organizations, users (ABAC `attributes`), roles, permissions, role_permissions, user_roles |
| Models | model_profiles (`secret_ref` = env var name), model_usage |
| Capabilities | capability_definitions, capability_versions (manifest, lifecycle status, test report) |
| Conversations | conversations (soft delete, archive), conversation_messages (kind: text/clarification/plan/approval/result/gap/denied/status/error) |
| Tasks & plans | tasks (optimistic `row_version`), outcome_contracts (versioned bodies), workflow_versions (graph, issues, gaps, preflight, source), workflow_patterns |
| Execution | workflow_runs (state, final status/result, base inputs, lease, `row_version`), node_runs (unique run+node; output, verification, pending questions, provided inputs, idempotency key, attempts), run_events (ordered event log behind SSE), run_checkpoints, retry_records, compensation_records |
| Governance | approval_requests (exact parameters + `params_hash`), audit_events, external_operation_records (unique idempotency key) |
| Evidence | artifacts (sha256, storage key, processing status), evidence_receipts (input/output hashes, verification), verification_results |
| Knowledge | knowledge_collections (required permission, patient scoped, synthetic flag), knowledge_documents (doc_group, version label/status, date, patient), knowledge_chunks (section, page, embedding) |
| Sandbox | sandbox_items, sandbox_slots (capacity), sandbox_bookings (unique idempotency key, history) |
| Evaluation | evaluation_runs, evaluation_results |

## Consistency rules

* **Idempotency:** a connector write uses `sha256(run_id, node_id)` as its idempotency key. Both `external_operation_records` and `sandbox_bookings` enforce uniqueness, so a retry or a recovery cannot double-book.
* **Concurrency:** capacity is decremented with an atomic conditional `UPDATE`.
* **Request transactions:** each HTTP request is one transaction, committed before the response is sent.
