# Decisions

Each entry records a choice made where the specification allowed alternatives, so it can be reviewed.

1. **One runtime, no LangGraph/Temporal.** The specification asks for one authoritative execution runtime. A purpose-built DB-backed state machine keeps approvals, clarifications, checkpoints and evidence in the same transactional store as the rest of the domain. Temporal could replace the worker loop later without changing the IR.
2. **DB-backed run queue instead of Redis/Celery.** Runs are claimed with row leases (`lease_owner`, `lease_expires_at`). This removes a second source of truth for run state. Redis is in Compose and reported in health only. It is not on the critical path.
3. **SQLite fallback for local development and tests; PostgreSQL for Compose/production.** JSON columns use `JSON().with_variant(JSONB, "postgresql")`. Alembic manages the PostgreSQL schema. The Docker daemon was not available during development, so PostgreSQL is verified only at DDL level (see IMPLEMENTATION_STATUS).
4. **Vector store interface with two adapters.** `SqlVectorStore` (vectors stored with chunks, filtered by authorized chunk IDs) is the default; `QdrantVectorStore` is the replaceable alternative. Authorization is always computed in SQL first. The vector index only ranks already-authorized chunks.
5. **`HashingEmbedder` (256-dim feature hashing) is lexical, not semantic.** It needs no model download or external call, and it is labelled with its name in every retrieval result. A semantic embedder can be plugged into `get_embedder()`.
6. **The deterministic rules engine is a first-class, labelled provider.** Without API keys the platform still works end-to-end. Every output it produces carries `method=rules` (or `extractive.rules`) and is never presented as LLM output.
7. **Model routing by data sensitivity.** Claude (`claude-opus-5-5`, profile `mp_claude`) is approved up to CONFIDENTIAL. The self-hosted OpenAI-compatible server (vLLM) and the rules engine are approved for RESTRICTED (e.g. HSS charts). Anthropic calls use adaptive thinking, structured JSON output (`output_config` json_schema) and server-side refusal fallbacks (`fallbacks="default"`, beta `server-side-fallback-2026-07-01`).
8. **Capabilities are manifests plus handler allowlist.** A manifest can only name a handler key that exists in code (`HANDLERS`). New behaviour requires reviewed code, so a model or an admin cannot register executable code through the API.
9. **Approvals bind to a hash of the exact resolved inputs.** If any parameter changes after approval, the runtime refuses to execute and asks for a new approval. A chat message such as "yes" is never treated as approval.
10. **Clarifications are replayed, not mutated.** Answers are stored per node (`provided_inputs`) and replayed deterministically on re-execution, bounded by `max_clarification_rounds`. Corrections after completion create a revision task that keeps per-field history.
11. **Retries only when safe.** A node is retried only for retryable errors, with strategy `safe_retry`, and only if the capability is idempotent or does not write. The manifest validator rejects `safe_retry` on non-idempotent writers.
12. **Soft delete for conversations and files.** Runs, evidence and audit remain for accountability.
13. **Abstention uses IDF-weighted query coverage (threshold 0.5).** The evaluation suite showed plain term coverage answered questions about things the sources never mention (generic terms like "bridge" matched). Terms absent from the authorized corpus now carry the highest weight.
14. **Frontend tokens in sessionStorage; SSE over `fetch`.** The bearer token is sent as a header and never put in a URL.
15. **DB sessions commit before the HTTP response.** `Depends(get_db, scope="function")`. Found by the browser test: without it a client could read before the write committed.
16. **Product name "Meridian Execution Platform"** with neutral demo organisations; all demo data is synthetic.
