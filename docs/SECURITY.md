# Security

## Controls implemented (with where they are enforced and tested)

| Requirement | Implementation | Test |
|---|---|---|
| Authentication | PBKDF2-SHA256 passwords, HS256 JWT with expiry; `get_principal` on every non-health endpoint | `test_api.py::test_login_failure_and_auth_required` |
| Authorization (RBAC + ABAC) | Roles to permissions; `patient_access` attribute filters HSS chart chunks in SQL before ranking | `test_flows_documents.py` (HSS denial, unauthorized patient) |
| Tenant isolation | Every query is filtered by `org_id`; other tenants' resources return 404 | `test_api.py::test_full_booking_over_http`, `test_flows_documents.py::test_tenant_isolation_in_retrieval`, `test_security.py::test_artifact_not_visible_across_tenants` |
| Model cannot grant itself tools or permissions | Interpreter output is schema-validated and allowlisted; permissions come only from the principal; capabilities only from the published registry | compiler and preflight tests |
| Policy independent of the LLM | `policy/engine.py` preflight, revalidated at run start and per node (permissions, publish status, input types, approval hash) | `test_flows_booking.py::test_viewer_cannot_book` |
| Explicit final confirmation for bookings | Approval gate bound to a SHA-256 of the exact inputs; chat text is never approval; owner/admin plus `booking.approve` required | `test_flows_booking.py`, `test_recovery.py::test_only_authorized_users_can_decide_approval` |
| No payments | Contracts never allow `charges_payment`; validator rule `payment_not_allowed`; no payment capability exists | validator |
| Verify before claiming success | Booking success requires an independent connector read-back; final status comes from verification evidence | flow tests |
| Simulated bookings never presented as real | Sandbox connector sets `sandbox: true`; labelled SANDBOX in the approval text, result and UI | `test_florist_booking_requires_clarification_and_approval` |
| Prompt injection / untrusted retrieval | Instruction-like passages are flagged (`injection_suspected`) and never used as claims; LLM answer prompt treats passages as data; uncited LLM claims are dropped | `test_ess_prompt_injection_is_flagged_not_followed` |
| Never invent values | Missing required fields become questions; LLM extraction values whose quote is not in the source are discarded (`ground_llm_values`); diagnosis/medication actions only when explicitly stated | `test_medical_extraction_does_not_invent`, extraction tests |
| Upload validation | Size limit, extension allowlist, magic-byte check, UTF-8 check, safe filenames | `test_security.py` upload tests |
| Path traversal | Object store keys must match `^[a-z0-9_]+/[a-z0-9_]+$` and resolve under the root | `test_storage_rejects_traversal` |
| SSRF / outbound network | No user-supplied URLs are fetched. Outbound calls go only to configured model endpoints (env) and the configured Qdrant/S3 | design |
| No arbitrary SQL / code | No SQL or code execution capability; manifests cannot reference code outside `HANDLERS` | `test_manifest_cannot_name_arbitrary_handler` |
| Secrets | Only from env / `.env` (git-ignored). Model profiles store the env var name (`secret_ref`), never the key; production refuses default JWT secret / seed password | config |
| Logging hygiene | JSON logs with key redaction; documents and patient records are not logged; audit stores hashes and counts, not content | `core/logging.py`, `files/service.py` |
| Audit | Login, uploads/downloads/deletes, task create/denials, approvals, runs, capability and model changes, knowledge search/ingest | `GET /api/v1/audit` |
| Sensitivity-based model routing | RESTRICTED data never routes to an external LLM. Hosted APIs (Claude, Groq) are approved up to CONFIDENTIAL. Requests naming patients or HSS charts are classified RESTRICTED before interpretation | `test_restricted_data_never_routes_to_external_llm`, `test_model_gateway.py` |
| Model output is never trusted blindly | Schema-validated; outcome types decided by the platform; extraction values need verbatim quotes | `test_model_gateway.py` |
| HTTP hardening | `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, CSP (nginx), sandboxed downloads with `Content-Disposition: attachment` | `api/deps.py`, `deploy/nginx.conf` |

## Data

All bundled example data (HSS charts, ESS archive, shipments, invoices, sandbox catalogs) is **synthetic**. Medical booking is administrative scheduling only. The platform does not diagnose or prescribe, and the contract records this as an assumption.

## Known gaps (production hardening still required)

* **Rate limiting and lockout:** no rate limiting and no login lockout.
* **Token lifecycle:** JWTs cannot be revoked before expiry (no refresh/revocation list), and there is no SSO/OIDC integration.
* **Encryption:** no at-rest encryption beyond what the database and storage provide.
* **Uploads:** no malware scanning, and OCR is not configured (scanned images are stored and marked `needs_ocr`).
* **Prompt-injection detection** is heuristic (regex). It is a defence-in-depth layer, not a guarantee. The real control is that retrieved text cannot change permissions, capabilities or approvals.
* **Secrets:** a secrets manager integration (Vault, AWS Secrets Manager) is not wired; secrets come from environment variables.
