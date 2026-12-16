# Capability contracts

## Outcome Contract (`app/contracts/outcome.py`)

Created for every task and versioned (`outcome_contracts` table, one row per version). Its key fields are:

* **Purpose:** `objective`, `task_category` (action/extraction/knowledge/mixed/unsupported), `domain`.
* **Inputs and outcomes:** `expected_outcomes[]` (semantic types), `required_inputs[]`, `available_inputs{}`.
  * Each available input has a status: `confirmed` (stated by the user), `assumed` or `derived`. For example, the reference date for "tomorrow" is derived from the message timestamp.
  * `input_schemas` and `output_schemas` hold the input and output schemas.
* **Permissions and safety:**
  * `required_permissions`, `data_sensitivity` (public/internal/confidential/restricted).
  * `side_effect_policy`: `allow_external_writes` is set only for bookings; payments, deletes and communications are never allowed.
  * `approval_requirements`, `allowed_capabilities`, `prohibited_capabilities`.
* **Verification and recovery:** `evidence_requirements`, `verification_requirements`, `recovery_policy` (max_retries, compensation), `budget`.
* **Interpretation trace:** `assumptions[]` (e.g. SANDBOX connector, administrative-only medical booking), `open_questions[]` (contract-level clarification), `parameters{}` (schema_id, booking_domain, collection, operation...), and `interpretation` (method `rules` or the model profile used).

Values the user did not provide are never invented. They become `open_questions` (before planning) or node clarification questions (during the run).

## Semantic types (`app/contracts/types.py`)

Each type has a JSON Schema validated on every node output and on every node input binding.

* **Provided by the platform:** `user_request` and `uploaded_files`.
* **Implemented (produced by published capabilities):** document_texts, extracted_records, validated_records, retrieved_passages, policy_passages, grounded_answer, version_comparison, policy_assessment, booking_request, booking_offers, booking_selection, booking_confirmation, booking_reference, booking_change, booking_verification and report_file.
* **Recognised but not producible:** translated_text, outbound_message, payment_receipt, sql_result and data_analysis. Requests for these return a **Capability Gap Report** with a suggested capability specification. No ad-hoc execution path is improvised.

## Capability manifest (`app/contracts/capability.py`)

Example (abridged) from `app/capabilities/manifests/booking.create.json`:

```json
{
  "id": "booking.create", "version": "1.0.0", "name": "Booking Creator", "category": "action",
  "handler": "booking.create", "connector": "sandbox-booking-v1",
  "consumes": [{"name": "selection", "types": ["booking_selection"], "required": true}],
  "produces": ["booking_confirmation"],
  "permissions": ["booking.create"], "domains": ["florist", "clinic", "freight"],
  "side_effects": {"external": true, "writes_data": true, "charges_payment": false, "deletes_data": false,
                   "sends_communication": false, "reversible": true},
  "approval": "confirm", "idempotent": true, "compensation_capability": "booking.cancel",
  "verification": "connector_read_back",
  "execution": {"timeout_seconds": 30, "retry": {"strategy": "safe_retry", "max_attempts": 3}}
}
```

Rules enforced when a manifest is parsed:

* Payments need `approval: payment`, and deletes need `high_risk`.
* External writes need an approval policy.
* Non-idempotent writers cannot use `safe_retry`.
* `produces` must be known types, and `handler` must be a key in the code allowlist `HANDLERS`.

`match_parameters` lets two capabilities share a type but serve different contract parameters. For example, `booking.cancel` and `booking.reschedule` both produce `booking_change`, keyed by `operation`.

## Lifecycle

```
DRAFT -> TESTING -> VALIDATED -> PUBLISHED -> DEPRECATED / DISABLED
```

* Built-in manifests are synchronised at startup and published only if their self-tests pass.
* Registering through the API (`POST /capabilities`) always creates a DRAFT. Publishing requires `test_status=passed` and `capability.manage`.
* Only PUBLISHED versions are discoverable. The runtime re-checks the published status before executing each node, so disabling a capability stops in-flight use.

## Adding a capability

1. Implement a `CapabilityHandler` subclass (`execute`, and optionally `verify`, `compensate`, `reconcile`, `self_test`) in `app/capabilities/handlers/`.
2. Add it to `HANDLERS` in `app/capabilities/registry.py` (code review is the control point).
3. Add the manifest JSON in `app/capabilities/manifests/`, plus a semantic type in `types.py` if needed.
4. Add tests, then restart. The manifest is validated, self-tested and published.
