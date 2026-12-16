# Workflow compiler

`compile_contract(contract, principal, db, has_attachments)` in `app/compiler/compiler.py`.

## Algorithm

1. **Backward chaining.** For each expected outcome type, find producers among PUBLISHED manifests.
   * **Discovery** (`app/capabilities/discovery.py`) first applies hard filters, recording a reason for each rejection:
     * prohibited or not in the allowlist
     * wrong domain
     * `match_parameters` mismatch
     * external writes the contract does not allow
     * missing user permissions
   * It then ranks the remaining candidates by cost hint and relevance.
2. **Inputs.** Each required input slot of a chosen capability is satisfied recursively. Inputs are preferred in this order:
   1. types already produced in the plan
   2. the contract's `preferred_inputs`
   3. base types (`user_request`, `uploaded_files`)
   4. any satisfiable producer

   Optional slots bind only when cheap (already produced, base, or explicitly requested).
3. **Gaps.** If no producer exists, a `CapabilityGap` is returned with the missing type, the reason and a suggested capability specification. If producers exist but the user lacks their permissions, the task is REJECTED as a permission denial rather than reported as a gap.
4. **Approval gates.** Every node whose manifest has `approval != none` gets a preceding `a_<node>` approval node with the manifest's policy.
5. **Final verification.** A `verify` node depends on every capability node and evaluates the outcomes against the contract.
6. **Trace.** `composition_trace`, `data_access_scope` and `selected_capabilities` are stored for the inspector.

## Workflow IR (`app/contracts/workflow_ir.py`, version 1.0)

* **Nodes** have typed `input_mapping`: each slot is bound to a semantic type, either from the task (`source: task`) or from a named node (`source: node`). Nodes also carry `output_mapping`, `params`, `dependencies`, an optional structured `condition` (no `eval`), timeout, retry policy, approval policy and `guards_node`.
* **Side effects and verification:** each node records its side effects, external system, verification handler, compensation handler, `can_request_input` and `max_clarification_rounds`.
* **Graph:** carries the budgets, the expected final outputs and the required approvals.

## Static validation (`app/compiler/validator.py`)

The validator runs after compilation, again before execution (`POST /tasks/{id}/run`), and on every user-edited plan (`PUT /tasks/{id}/plan`). Error codes:

`duplicate_node_id, missing_dependency, cycle, budget_nodes, budget_model_calls, capability_missing, capability_not_published, prohibited_capability, capability_not_allowed, invalid_output_mapping, unknown_input_slot, unknown_type, type_mismatch, unknown_input_source, invalid_task_input, undeclared_dependency, unbound_input, side_effect_not_allowed, approval_missing, approval_too_weak, approval_orphan, payment_not_allowed, delete_not_allowed, verification_missing, outcome_not_produced, final_verification_missing`.

Tests prove that an edited plan which removes an approval gate, or which references an unpublished capability, is rejected (`tests/test_security.py`).
