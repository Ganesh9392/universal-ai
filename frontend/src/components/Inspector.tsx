import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, type RunEvent } from "../api";
import type { Json, TaskBundle } from "../types";
import { Markdown } from "./Markdown";
import { Badge, Button, Empty, ErrorNote, JsonView, KV, Section, fmtTime } from "./ui";
import { WorkflowGraph } from "./WorkflowGraph";

const TABS = ["Understanding", "Contract", "Capabilities", "Workflow", "Approvals", "Execution", "Evidence", "Results"] as const;
type Tab = (typeof TABS)[number];

export function Inspector({ bundle, events, loading }: { bundle: TaskBundle | undefined; events: RunEvent[]; loading: boolean }) {
  const [tab, setTab] = useState<Tab>("Understanding");
  const pending = bundle?.approvals.filter((a) => a.status === "pending").length ?? 0;
  return (
    <aside className="flex h-full w-[30rem] shrink-0 flex-col border-l border-slate-200 bg-white" aria-label="Execution inspector">
      <div className="flex h-12 items-center justify-between border-b border-slate-200 px-3">
        <div className="min-w-0">
          <div className="truncate text-sm font-semibold">{bundle ? bundle.task.title : "Execution inspector"}</div>
          {bundle && <div className="text-[11px] text-slate-500">{bundle.task.id}</div>}
        </div>
        {bundle && <div className="flex gap-1"><Badge value={bundle.task.state} />{bundle.task.final_status && <Badge value={bundle.task.final_status} />}</div>}
      </div>
      <div className="scroll-thin flex shrink-0 overflow-x-auto border-b border-slate-200 text-xs" role="tablist">
        {TABS.map((t) => (
          <button key={t} role="tab" aria-selected={tab === t} onClick={() => setTab(t)}
            className={`border-b-2 px-2.5 py-2 whitespace-nowrap ${tab === t ? "tab-active" : "border-transparent text-slate-500 hover:text-slate-800"}`}>
            {t}{t === "Approvals" && pending > 0 && <span className="ml-1 rounded-full bg-violet-600 px-1.5 text-[10px] text-white">{pending}</span>}
          </button>
        ))}
      </div>
      <div className="scroll-thin flex-1 overflow-y-auto p-3">
        {!bundle ? <Empty>{loading ? "Loading..." : "Select or start a task to inspect how it was understood, planned, executed and verified."}</Empty> : (
          <>
            {tab === "Understanding" && <Understanding b={bundle} />}
            {tab === "Contract" && <Contract b={bundle} />}
            {tab === "Capabilities" && <Capabilities b={bundle} />}
            {tab === "Workflow" && <Workflow b={bundle} />}
            {tab === "Approvals" && <Approvals b={bundle} />}
            {tab === "Execution" && <Execution b={bundle} events={events} />}
            {tab === "Evidence" && <Evidence b={bundle} />}
            {tab === "Results" && <Results b={bundle} />}
          </>
        )}
      </div>
    </aside>
  );
}

function Understanding({ b }: { b: TaskBundle }) {
  const c = b.contract;
  if (!c) return <Empty>No contract yet.</Empty>;
  const interp = c.interpretation ?? {};
  return (
    <>
      <Section title="Interpreted request">
        <KV rows={[
          ["Objective", c.objective], ["Category", c.task_category], ["Domain", c.domain],
          ["Sensitivity", <Badge value={c.data_sensitivity} />],
          ["Interpreter", <span>{interp.method ?? "-"}{interp.method === "rules" && <span className="ml-1 text-[11px] text-slate-500">(deterministic rules engine, not an LLM)</span>}</span>],
          ["External writes", c.side_effect_policy?.allow_external_writes ? "Allowed with approval" : "Not allowed"],
        ]} />
      </Section>
      <Section title="Expected outcomes">
        <ul className="space-y-1 text-sm">{c.expected_outcomes.map((o: Json) => <li key={o.outcome_type}><code className="text-xs">{o.outcome_type}</code> - {o.description}</li>)}</ul>
      </Section>
      <Section title="Inputs available">
        <div className="space-y-1">
          {Object.entries(c.available_inputs ?? {}).map(([k, v]: [string, Json]) => (
            <div key={k} className="rounded border border-slate-200 p-1.5 text-xs">
              <div className="flex items-center gap-1"><span className="font-medium">{k}</span><Badge value={v.status} /></div>
              <div className="break-words text-slate-700">{typeof v.value === "string" ? v.value : JSON.stringify(v.value)}</div>
              {v.note && <div className="text-slate-500">{v.note}</div>}
            </div>
          ))}
        </div>
      </Section>
      <Section title="Assumptions">{c.assumptions?.length ? <ul className="list-disc space-y-0.5 pl-4 text-sm">{c.assumptions.map((a: string) => <li key={a}>{a}</li>)}</ul> : <Empty>None.</Empty>}</Section>
      <Section title="Open questions">{c.open_questions?.length ? <ul className="list-disc pl-4 text-sm">{c.open_questions.map((q: Json) => <li key={q.question}>{q.question}</li>)}</ul> : <Empty>None.</Empty>}</Section>
    </>
  );
}

function Contract({ b }: { b: TaskBundle }) {
  return (
    <>
      <Section title="Versions">
        <ul className="text-sm">{b.contract_versions.map((v) => <li key={v.id}>v{v.version} - {fmtTime(v.created_at)} {v.revision_note && <span className="text-slate-500">({v.revision_note})</span>}</li>)}</ul>
      </Section>
      {b.contract && <>
        <Section title="Permissions & approvals">
          <KV rows={[
            ["Required permissions", b.contract.required_permissions?.join(", ")],
            ["Approvals", (b.contract.approval_requirements ?? []).map((a: Json) => a.policy ?? JSON.stringify(a)).join(", ") || "none"],
            ["Prohibited", b.contract.prohibited_capabilities?.join(", ") || "none"],
            ["Max retries", b.contract.recovery_policy?.max_retries],
          ]} />
        </Section>
        <Section title="Outcome Contract (JSON)"><JsonView value={b.contract} maxHeight="32rem" /></Section>
      </>}
    </>
  );
}

function Capabilities({ b }: { b: TaskBundle }) {
  const wf = b.workflow;
  if (!wf) return <Empty>Not compiled yet.</Empty>;
  return (
    <>
      <Section title="Selected capabilities">
        {wf.selected_capabilities.length ? (
          <ul className="space-y-1.5">{wf.selected_capabilities.map((s: Json) => (
            <li key={s.node_id} className="rounded border border-slate-200 p-2 text-sm">
              <div className="flex items-center justify-between"><span className="font-medium">{s.name}</span><span className="text-[11px] text-slate-500">{s.node_id}</span></div>
              <div className="text-xs text-slate-600"><code>{s.capability_id}@{s.version}</code></div>
              <div className="mt-0.5 flex flex-wrap gap-1 text-[11px]">
                {s.permissions?.map((p: string) => <span key={p} className="rounded bg-slate-100 px-1">{p}</span>)}
                {s.side_effects?.external && s.side_effects?.writes_data && <span className="rounded bg-orange-100 px-1 text-orange-800">external write</span>}
                {s.approval !== "none" && <span className="rounded bg-violet-100 px-1 text-violet-800">approval: {s.approval}</span>}
                {s.connector && <span className="rounded bg-slate-100 px-1">connector: {s.connector}</span>}
              </div>
            </li>))}
          </ul>) : <Empty>No capabilities selected.</Empty>}
      </Section>
      {wf.graph?.composition_trace && <Section title="Composition trace">
        <ol className="list-decimal space-y-0.5 pl-4 text-xs text-slate-700">{wf.graph.composition_trace.map((t: string, i: number) => <li key={i}>{t}</li>)}</ol>
      </Section>}
      <Section title="Capability gaps">
        {wf.gaps.length ? wf.gaps.map((g: Json) => (
          <div key={g.missing_type} className="mb-2 rounded border border-amber-200 bg-amber-50 p-2 text-sm">
            <div className="font-medium">Missing: {g.missing_type}</div>
            <div className="text-xs">{g.reason}</div>
            <div className="mt-1 text-xs font-medium">Suggested capability specification</div>
            <JsonView value={g.suggested_capability} maxHeight="12rem" />
          </div>)) : <Empty>No gaps.</Empty>}
      </Section>
    </>
  );
}

function Workflow({ b }: { b: TaskBundle }) {
  const qc = useQueryClient();
  const [sel, setSel] = useState<string | null>(null);
  const run = useMutation({ mutationFn: () => api.post(`/tasks/${b.task.id}/run`), onSuccess: () => qc.invalidateQueries({ queryKey: ["task", b.task.id] }) });
  const cancel = useMutation({ mutationFn: () => api.post(`/tasks/${b.task.id}/cancel`), onSuccess: () => qc.invalidateQueries({ queryKey: ["task", b.task.id] }) });
  const g = b.workflow?.graph;
  if (!b.workflow) return <Empty>Not compiled yet.</Empty>;
  const states = Object.fromEntries(b.nodes.map((n) => [n.node_id, n.state]));
  const node = g?.nodes.find((n) => n.node_id === sel);
  const nr = b.nodes.find((n) => n.node_id === sel);
  const terminal = ["COMPLETED", "PARTIALLY_COMPLETED", "FAILED", "CANCELLED", "REJECTED"].includes(b.task.state);
  return (
    <>
      <div className="mb-2 flex items-center gap-2">
        {b.task.state === "PLAN_READY" && <Button onClick={() => run.mutate()} disabled={run.isPending}>Run plan</Button>}
        {!terminal && <Button variant="secondary" onClick={() => cancel.mutate()} disabled={cancel.isPending}>Cancel</Button>}
        <span className="text-xs text-slate-500">v{b.workflow.version} - {b.workflow.source} - {b.workflow.compiled_ok ? "validated" : "invalid"}</span>
      </div>
      <ErrorNote error={run.error ?? cancel.error} />
      {g ? <WorkflowGraph nodes={g.nodes} states={states} selected={sel} onSelect={setSel} /> : <Empty>No graph (compilation failed).</Empty>}
      {node && (
        <Section title={`Node ${node.node_id}`}>
          <KV rows={[["Title", node.title], ["Purpose", node.purpose], ["Capability", node.capability_id ? `${node.capability_id}@${node.capability_version}` : node.node_type],
            ["State", <Badge value={nr?.state} />], ["Attempts", nr?.attempts], ["Inputs", node.input_mapping.map((m: Json) => `${m.slot} <- ${m.source === "task" ? "task" : m.node_id}.${m.semantic_type}`).join("; ") || "-"],
            ["Outputs", node.output_mapping.join(", ")], ["Side effects", node.external_system ? `${node.side_effects?.writes_data ? "writes" : "reads"} ${node.external_system}` : "none"],
            ["Retry", node.retry_policy?.strategy ?? "-"], ["Timeout", `${node.timeout_seconds}s`], ["Verification", <Badge value={nr?.verification?.status} />]]} />
          {nr?.error && Object.keys(nr.error).length > 0 && <div className="mt-2"><JsonView value={nr.error} maxHeight="8rem" /></div>}
          {nr?.output && <details className="mt-2"><summary className="cursor-pointer text-xs text-slate-600">Output</summary><JsonView value={nr.output} /></details>}
        </Section>
      )}
      {b.workflow.issues.length > 0 && <Section title="Validation issues"><ul className="text-sm">{b.workflow.issues.map((i: Json, k: number) => <li key={k}><Badge value={i.severity} /> {i.message}</li>)}</ul></Section>}
      {b.workflow.preflight?.checks && <Section title="Policy preflight">
        <ul className="space-y-0.5 text-xs">{b.workflow.preflight.checks.map((c: Json, k: number) => <li key={k}><span className={c.passed ? "text-emerald-700" : "text-rose-700"}>{c.passed ? "pass" : "deny"}</span> {c.name}: {c.detail}</li>)}</ul>
        {b.workflow.preflight.model_routing && <details className="mt-1 text-xs"><summary>Model routing</summary><JsonView value={b.workflow.preflight.model_routing} maxHeight="10rem" /></details>}
      </Section>}
    </>
  );
}

function Approvals({ b }: { b: TaskBundle }) {
  const qc = useQueryClient();
  const [note, setNote] = useState("");
  const decide = useMutation({
    mutationFn: ({ id, approve }: { id: string; approve: boolean }) => api.post(`/tasks/${b.task.id}/approvals/${id}/${approve ? "approve" : "reject"}`, { note: note || null }),
    onSuccess: () => { setNote(""); qc.invalidateQueries({ queryKey: ["task", b.task.id] }); },
  });
  if (!b.approvals.length) return <Empty>No approvals requested for this run. Approval gates appear before any step that changes an external system.</Empty>;
  return (
    <>
      <ErrorNote error={decide.error} />
      {b.approvals.map((a) => (
        <div key={a.id} className={`mb-3 rounded border p-3 ${a.status === "pending" ? "border-violet-300 bg-violet-50" : "border-slate-200"}`} data-testid="approval-card">
          <div className="mb-1 flex items-center justify-between"><span className="text-sm font-semibold">{a.summary}</span><Badge value={a.status} /></div>
          <p className="mb-2 text-sm">{a.side_effect_description}</p>
          <div className="mb-1 text-xs font-medium text-slate-600">Exact parameters you are approving</div>
          <JsonView value={a.parameters} maxHeight="14rem" />
          <div className="mt-1 text-[11px] text-slate-500">Policy: {a.policy} - requires {a.required_permission} - parameter hash {a.params_hash.slice(0, 12)}... (any change invalidates this approval)</div>
          {a.status === "pending" ? (
            <div className="mt-2 space-y-2">
              <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Optional note" className="w-full rounded border border-slate-300 px-2 py-1 text-sm" />
              <div className="flex gap-2">
                <Button onClick={() => decide.mutate({ id: a.id, approve: true })} disabled={decide.isPending}>Approve</Button>
                <Button variant="danger" onClick={() => decide.mutate({ id: a.id, approve: false })} disabled={decide.isPending}>Reject</Button>
              </div>
            </div>
          ) : <div className="mt-1 text-xs text-slate-500">Decided by {a.decided_by} at {fmtTime(a.decided_at)}</div>}
        </div>
      ))}
    </>
  );
}

function Execution({ b, events }: { b: TaskBundle; events: RunEvent[] }) {
  if (!b.run) return <Empty>Not started.</Empty>;
  return (
    <>
      <Section title="Run">
        <KV rows={[["Run", b.run.id], ["State", <Badge value={b.run.state} />], ["Started", fmtTime(b.run.started_at)], ["Finished", fmtTime(b.run.finished_at)],
          ["Checkpoints", b.checkpoints], ["Retries", b.retries.length], ["Compensations", b.compensations.length]]} />
      </Section>
      <Section title="Steps">
        <table className="w-full text-xs"><thead><tr className="text-left text-slate-500"><th>Node</th><th>State</th><th>Attempts</th><th>Verification</th></tr></thead>
          <tbody>{b.nodes.map((n) => <tr key={n.node_id} className="border-t border-slate-100"><td className="py-1">{n.node_id}</td><td><Badge value={n.state} /></td><td>{n.attempts}</td><td><Badge value={n.verification?.status} /></td></tr>)}</tbody></table>
      </Section>
      {b.retries.length > 0 && <Section title="Retries"><JsonView value={b.retries} maxHeight="10rem" /></Section>}
      {b.compensations.length > 0 && <Section title="Compensations"><JsonView value={b.compensations} maxHeight="10rem" /></Section>}
      <Section title={`Event timeline (${events.length})`}>
        <ol className="space-y-1 text-xs" data-testid="timeline">
          {events.map((e) => (
            <li key={e.id} className="flex gap-2"><span className="shrink-0 text-slate-400">{new Date(e.created_at).toLocaleTimeString()}</span>
              <span className="font-medium">{e.type}</span>{e.node_id && <span className="text-slate-500">{e.node_id}</span>}
              {typeof e.data?.to === "string" && <span className="text-slate-500">-&gt; {e.data.to}</span>}</li>))}
        </ol>
      </Section>
    </>
  );
}

function Evidence({ b }: { b: TaskBundle }) {
  if (!b.evidence.length && !b.external_operations.length) return <Empty>No evidence yet. Every executed step produces an evidence receipt with input/output hashes and its verification result.</Empty>;
  return (
    <>
      <Section title="Evidence receipts">
        {b.evidence.map((e: Json) => (
          <details key={e.id} className="mb-1.5 rounded border border-slate-200 p-2 text-sm">
            <summary className="flex cursor-pointer items-center gap-2"><span className="font-medium">{e.node_id}</span><span className="text-xs text-slate-500">{e.capability_id}@{e.capability_version}</span><Badge value={e.verification_status} /></summary>
            <KV rows={[["Status", e.execution_status], ["Started", fmtTime(e.started_at)], ["Completed", fmtTime(e.completed_at)],
              ["Input", e.input_reference], ["Input hash", <code className="text-[10px]">{e.input_hash}</code>], ["Output", e.output_reference],
              ["Output hash", <code className="text-[10px]">{e.output_hash}</code>], ["External op", e.external_operation_id]]} />
            {e.evidence_references?.length > 0 && <JsonView value={e.evidence_references} maxHeight="10rem" />}
          </details>
        ))}
      </Section>
      <Section title="Verification results">
        {b.verifications.map((v: Json) => (
          <details key={v.id} className="mb-1 text-sm"><summary className="cursor-pointer">{v.node_id} <Badge value={v.status} /> <span className="text-xs text-slate-500">{v.strategy}</span></summary>
            {v.summary && <p className="pl-4 text-xs text-slate-600">{v.summary}</p>}
            <ul className="pl-4 text-xs">{(v.checks ?? []).map((c: Json, i: number) => <li key={i} className={c.passed ? "text-emerald-700" : c.severity === "warning" ? "text-amber-700" : "text-rose-700"}>{c.passed ? "pass" : c.severity} - {c.name}: {c.detail}</li>)}</ul></details>
        ))}
      </Section>
      {b.external_operations.length > 0 && <Section title="External operations"><JsonView value={b.external_operations} maxHeight="12rem" /></Section>}
    </>
  );
}

function Results({ b }: { b: TaskBundle }) {
  const fr = b.run?.final_result;
  return (
    <>
      {b.task.final_status && <Section title="Final status"><Badge value={b.task.final_status} /></Section>}
      {fr?.text && <Section title="Result"><div className="text-sm"><Markdown text={fr.text} /></div></Section>}
      {fr?.outcomes && <Section title="Outcome evaluation">
        <p className="mb-1 text-xs text-slate-500">{fr.summary}</p>
        <ul className="space-y-1 text-sm">{fr.outcomes.map((o: Json) => <li key={o.outcome_type}><code className="text-xs">{o.outcome_type}</code> {o.produced ? "produced" : "not produced"} <Badge value={o.verification} />{o.note && <span className="text-xs text-slate-500"> {o.note}</span>}</li>)}</ul>
      </Section>}
      <Section title="Files">
        {b.artifacts.length ? b.artifacts.map((a) => (
          <div key={a.id} className="flex items-center justify-between border-b border-slate-100 py-1 text-sm">
            <span>{a.filename} <span className="text-xs text-slate-500">({a.kind}, {Math.round(a.size_bytes / 1024)} KB)</span></span>
            <button className="text-xs text-indigo-700 hover:underline" onClick={() => api.download(`/files/${a.id}/download`, a.filename)}>Download</button>
          </div>)) : <Empty>No files.</Empty>}
      </Section>
      {fr?.data && <Section title="Structured result"><JsonView value={fr.data} maxHeight="30rem" /></Section>}
    </>
  );
}
