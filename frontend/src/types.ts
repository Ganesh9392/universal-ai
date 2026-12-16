/* eslint-disable @typescript-eslint/no-explicit-any */
export type Json = any;

export interface User { user_id: string; org_id: string; org_name?: string; username: string; display_name: string; roles: string[]; permissions: string[]; patient_access?: string[] }

export interface Conversation { id: string; title: string; archived: boolean; updated_at: string; created_at: string; last_task: { id: string; state: string; category: string | null; final_status: string | null } | null }

export interface Message { id: string; role: "user" | "assistant"; kind: string; content: string; data: Json; task_id: string | null; created_at: string }

export interface Task { id: string; title: string; state: string; category: string | null; domain: string | null; final_status: string | null; conversation_id: string; current_run_id: string | null; created_at: string; attachment_ids: string[] }

export interface ConversationDetail extends Conversation { messages: Message[]; tasks: Task[] }

export interface WorkflowNode { node_id: string; node_type: "capability" | "approval" | "verification"; title: string; purpose: string; capability_id: string | null; capability_version: string | null; dependencies: string[]; input_mapping: Json[]; output_mapping: string[]; params: Json; approval_policy: string | null; guards_node: string | null; external_system: string | null; side_effects: Json; retry_policy: Json; timeout_seconds: number; can_request_input: boolean }

export interface TaskBundle {
  task: Task;
  contract: Json | null;
  contract_versions: { id: string; version: number; revision_note: string | null; created_at: string }[];
  workflow: { id: string; version: number; graph: { nodes: WorkflowNode[]; [k: string]: Json } | null; compiled_ok: boolean; issues: Json[]; gaps: Json[]; selected_capabilities: Json[]; preflight: Json; source: string } | null;
  workflow_versions: { id: string; version: number; source: string; compiled_ok: boolean }[];
  run: { id: string; state: string; final_status: string | null; final_result: Json; error: Json; started_at: string | null; finished_at: string | null } | null;
  nodes: { node_id: string; state: string; attempts: number; output: Json; error: Json; verification: Json; pending_questions: Json[]; started_at: string | null; finished_at: string | null; idempotency_key: string | null }[];
  approvals: { id: string; node_id: string; guards_node: string; policy: string; required_permission: string; summary: string; side_effect_description: string; parameters: Json; params_hash: string; status: string; decided_by: string | null; decided_at: string | null; created_at: string }[];
  evidence: Json[];
  verifications: Json[];
  artifacts: { id: string; filename: string; kind: string; size_bytes: number; sha256: string; content_type: string; processing_status: string }[];
  external_operations: Json[];
  retries: Json[];
  compensations: Json[];
  checkpoints: number;
}
