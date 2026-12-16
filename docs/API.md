# API

Base path `/api/v1`. Interactive OpenAPI docs: `http://localhost:8000/api/docs` (machine-readable at `/api/openapi.json`).

## Conventions

* **Auth:** `POST /auth/login` returns a JWT (HS256, `JWT_TTL_MINUTES`). Send it as `Authorization: Bearer <token>` on every other call.
* **Errors:** `{"error": {"code", "message", "details", "retryable"}, "correlation_id"}`. Statuses: 401 unauthenticated, 403 missing permission, 404 not found, including other tenants' resources (no existence leak), 409 conflict / illegal state, 422 invalid input, 500 internal (details are logged, not returned).
* **Correlation:** send `X-Request-ID` or one is generated; it is echoed back and written to logs and audit events.
* **Live updates:** `GET /tasks/{id}/stream?after=<event id>` is a `text/event-stream` of persisted run events (`event: run_event`), ending with `event: end` once the task is terminal. Reconnect with the last ID to resume. `GET /tasks/{id}/events?after=` returns the same events as JSON.
* **Typical flow:** `POST /files` (optional), then `POST /messages`. If the response says PLAN_READY, call `POST /tasks/{id}/run`. Watch the stream. Answer clarifications with `POST /messages` in the same conversation. If AWAITING_APPROVAL, call `POST /tasks/{id}/approvals/{approval_id}/approve` or `.../reject`. Finally, `GET /tasks/{id}` returns the contract, plan, run, nodes, approvals, evidence, verifications, external operations, retries, compensations and artifacts.

## Endpoints

Generated from the application's route table.

| Method | Path | Notes |
|---|---|---|
| GET | `/api/v1/health/live` |  |
| GET | `/api/v1/health/ready` |  |
| POST | `/api/v1/auth/login` |  |
| GET | `/api/v1/auth/me` |  |
| POST | `/api/v1/messages` | Send a chat message. Routing (new task / clarification / revision / correction) is decided server-side. |
| GET | `/api/v1/conversations` |  |
| GET | `/api/v1/conversations/{conversation_id}` |  |
| PATCH | `/api/v1/conversations/{conversation_id}` |  |
| DELETE | `/api/v1/conversations/{conversation_id}` | Soft delete: hidden from the user; runs, evidence and audit records are retained for accountability. |
| GET | `/api/v1/tasks/{task_id}` |  |
| GET | `/api/v1/tasks/{task_id}/contract/{version}` |  |
| POST | `/api/v1/tasks/{task_id}/run` | 'Run plan': the user has reviewed the plan. Re-validates and re-runs preflight before starting. |
| POST | `/api/v1/tasks/{task_id}/plan/validate` |  |
| PUT | `/api/v1/tasks/{task_id}/plan` |  |
| GET | `/api/v1/tasks/{task_id}/capabilities` |  |
| POST | `/api/v1/tasks/{task_id}/approvals/{approval_id}/approve` |  |
| POST | `/api/v1/tasks/{task_id}/approvals/{approval_id}/reject` |  |
| POST | `/api/v1/tasks/{task_id}/cancel` |  |
| POST | `/api/v1/tasks/{task_id}/resume` |  |
| GET | `/api/v1/tasks/{task_id}/events` |  |
| GET | `/api/v1/tasks/{task_id}/stream` | Server-sent events backed by the persisted run_events table (so reconnects resume from `after`). |
| POST | `/api/v1/files` |  |
| GET | `/api/v1/files/{artifact_id}` |  |
| GET | `/api/v1/files/{artifact_id}/download` |  |
| DELETE | `/api/v1/files/{artifact_id}` |  |
| GET | `/api/v1/capabilities` |  |
| GET | `/api/v1/capabilities/search` |  |
| GET | `/api/v1/capabilities/types` |  |
| GET | `/api/v1/capabilities/handlers` |  |
| GET | `/api/v1/capabilities/{capability_id}` |  |
| POST | `/api/v1/capabilities/validate` |  |
| POST | `/api/v1/capabilities` |  |
| POST | `/api/v1/capabilities/{capability_id}/{version}/test` |  |
| POST | `/api/v1/capabilities/{capability_id}/{version}/status` |  |
| GET | `/api/v1/knowledge/collections` |  |
| GET | `/api/v1/knowledge/collections/{collection_id}/documents` |  |
| POST | `/api/v1/knowledge/collections/{collection_id}/search` |  |
| POST | `/api/v1/knowledge/collections/{collection_id}/documents` |  |
| GET | `/api/v1/models/profiles` |  |
| PATCH | `/api/v1/models/profiles/{profile_id}` |  |
| POST | `/api/v1/models/profiles/{profile_id}/health` | Real configuration/connectivity check (no generation request is made). |
| GET | `/api/v1/audit` |  |
| GET | `/api/v1/admin/users` |  |
| GET | `/api/v1/approvals` |  |
| GET | `/api/v1/workflow-patterns` |  |
| POST | `/api/v1/workflow-patterns/{pattern_id}/status` | Patterns are only ever promoted by an administrator; the platform never self-publishes them. |
| GET | `/api/v1/evaluations/suites` |  |
| GET | `/api/v1/evaluations` |  |
| GET | `/api/v1/evaluations/{evaluation_id}` |  |
| POST | `/api/v1/evaluations/{suite}/run` | Runs synchronously (the core suite takes a few seconds with the rules provider). |
