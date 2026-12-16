import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import { useAuth } from "../auth";
import type { View } from "../components/Sidebar";
import { Badge, Button, Empty, ErrorNote, JsonView, Section, fmtTime } from "../components/ui";
import type { Json } from "../types";

export function AdminPage({ view, onOpenTask }: { view: View; onOpenTask: (conversationId: string, taskId: string) => void }) {
  const titles: Record<string, string> = {
    approvals: "Approvals inbox", capabilities: "Capability registry", knowledge: "Knowledge collections", models: "Model profiles",
    evaluations: "Evaluations", audit: "Audit log", patterns: "Workflow patterns (execution knowledge base)",
  };
  return (
    <main className="scroll-thin flex-1 overflow-y-auto bg-white p-6">
      <h1 className="mb-4 text-lg font-semibold">{titles[view]}</h1>
      {view === "approvals" && <ApprovalsInbox onOpenTask={onOpenTask} />}
      {view === "capabilities" && <CapabilityRegistry />}
      {view === "knowledge" && <Knowledge />}
      {view === "models" && <Models />}
      {view === "evaluations" && <Evaluations />}
      {view === "audit" && <Audit />}
      {view === "patterns" && <Patterns />}
    </main>
  );
}

function ApprovalsInbox({ onOpenTask }: { onOpenTask: (c: string, t: string) => void }) {
  const q = useQuery({ queryKey: ["approvals"], queryFn: () => api.get<Json[]>("/approvals"), refetchInterval: 4000 });
  if (!q.data?.length) return <Empty>No pending approvals.</Empty>;
  return (
    <div className="space-y-2">
      {q.data.map((a) => (
        <div key={a.id} className="flex items-center justify-between rounded border border-violet-200 bg-violet-50 p-3">
          <div><div className="text-sm font-medium">{a.summary}</div><div className="text-xs text-slate-600">{a.task_title} - requested {fmtTime(a.created_at)}</div></div>
          <Button variant="secondary" onClick={() => onOpenTask(a.conversation_id, a.task_id)}>Review</Button>
        </div>
      ))}
    </div>
  );
}

function CapabilityRegistry() {
  const { can } = useAuth();
  const qc = useQueryClient();
  const caps = useQuery({ queryKey: ["capabilities"], queryFn: () => api.get<Json[]>("/capabilities") });
  const types = useQuery({ queryKey: ["types"], queryFn: () => api.get<Json[]>("/capabilities/types") });
  const [sel, setSel] = useState<Json | null>(null);
  const [draft, setDraft] = useState("");
  const [result, setResult] = useState<Json>(null);
  const refresh = () => qc.invalidateQueries({ queryKey: ["capabilities"] });
  const act = useMutation({
    mutationFn: ({ path, body }: { path: string; body?: Json }) => api.post<Json>(path, body),
    onSuccess: (r) => { setResult(r); refresh(); if (r?.capability_id) setSel(r); },
  });
  const manage = can("capability.manage");
  return (
    <div className="grid grid-cols-[1fr_1fr] gap-6">
      <div>
        <table className="w-full text-sm">
          <thead><tr className="text-left text-xs text-slate-500"><th>Capability</th><th>Version</th><th>Status</th><th>Tests</th></tr></thead>
          <tbody>{caps.data?.map((c) => (
            <tr key={c.id} onClick={() => setSel(c)} className={`cursor-pointer border-t border-slate-100 hover:bg-slate-50 ${sel?.id === c.id ? "bg-indigo-50" : ""}`}>
              <td className="py-1.5">{c.capability_id}<div className="text-xs text-slate-500">{c.manifest?.name}</div></td><td>{c.version}</td><td><Badge value={c.status} /></td><td><Badge value={c.test_status} /></td>
            </tr>))}</tbody>
        </table>
        <Section title="Semantic types">
          <ul className="text-xs">{types.data?.map((t) => (
            <li key={t.name} className="border-t border-slate-100 py-1"><code>{t.name}</code> - {t.description}
              {t.producers.length ? <span className="text-slate-500"> (by {t.producers.join(", ")})</span> : !t.base_input && <span className="ml-1 rounded bg-amber-100 px-1 text-amber-800">no producer: capability gap</span>}</li>))}</ul>
        </Section>
      </div>
      <div>
        <ErrorNote error={act.error} />
        {sel ? (
          <Section title={`${sel.capability_id}@${sel.version}`} right={manage && (
            <div className="flex gap-1">
              <Button variant="secondary" onClick={() => act.mutate({ path: `/capabilities/${sel.capability_id}/${sel.version}/test` })}>Run tests</Button>
              {["PUBLISHED", "DISABLED", "DEPRECATED"].map((s) => s !== sel.status && (
                <Button key={s} variant={s === "PUBLISHED" ? "primary" : "secondary"} onClick={() => act.mutate({ path: `/capabilities/${sel.capability_id}/${sel.version}/status`, body: { status: s } })}>{s.toLowerCase()}</Button>
              ))}
            </div>)}>
            <p className="mb-2 text-sm">{sel.manifest?.description}</p>
            <JsonView value={sel.manifest} maxHeight="24rem" />
            {sel.test_report?.checks && <ul className="mt-2 text-xs">{sel.test_report.checks.map((c: Json) => <li key={c.name} className={c.passed ? "text-emerald-700" : "text-rose-700"}>{c.passed ? "pass" : "fail"} - {c.name}: {c.detail}</li>)}</ul>}
          </Section>
        ) : <Empty>Select a capability to view its manifest.</Empty>}
        {manage && (
          <Section title="Register a new capability version (DRAFT)">
            <p className="mb-1 text-xs text-slate-500">Manifests can only reference handlers already implemented and reviewed in code; a manifest cannot inject code. New versions start as DRAFT and must pass tests before publishing.</p>
            <textarea value={draft} onChange={(e) => setDraft(e.target.value)} rows={8} placeholder='{"id": "...", "version": "1.1.0", ...}' className="w-full rounded border border-slate-300 p-2 font-mono text-xs" />
            <div className="mt-1 flex gap-2">
              <Button variant="secondary" onClick={() => { try { act.mutate({ path: "/capabilities/validate", body: JSON.parse(draft) }); } catch { setResult({ error: "Invalid JSON" }); } }}>Validate</Button>
              <Button onClick={() => { try { act.mutate({ path: "/capabilities", body: JSON.parse(draft) }); } catch { setResult({ error: "Invalid JSON" }); } }}>Register draft</Button>
              {sel && <Button variant="ghost" onClick={() => setDraft(JSON.stringify(sel.manifest, null, 2))}>Copy selected as template</Button>}
            </div>
            {result && <div className="mt-2"><JsonView value={result} maxHeight="12rem" /></div>}
          </Section>
        )}
      </div>
    </div>
  );
}

function Knowledge() {
  const cols = useQuery({ queryKey: ["collections"], queryFn: () => api.get<Json[]>("/knowledge/collections") });
  const [sel, setSel] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const docs = useQuery({ queryKey: ["docs", sel], queryFn: () => api.get<Json[]>(`/knowledge/collections/${sel}/documents`), enabled: !!sel });
  const search = useMutation({ mutationFn: () => api.post<Json>(`/knowledge/collections/${sel}/search`, { query }) });
  return (
    <div className="grid grid-cols-[18rem_1fr] gap-6">
      <div className="space-y-2">{cols.data?.map((c) => (
        <button key={c.id} disabled={!c.accessible} onClick={() => setSel(c.id)} className={`block w-full rounded border p-2 text-left text-sm disabled:opacity-50 ${sel === c.id ? "border-indigo-400 bg-indigo-50" : "border-slate-200"}`}>
          <div className="font-medium">{c.name}</div>
          <div className="text-xs text-slate-500">{c.domain} - requires {c.required_permission}{c.patient_scoped && " - patient-scoped"}{c.synthetic && " - SYNTHETIC"}</div>
          <div className="text-xs">{c.accessible ? `${c.document_count} documents` : "No access"}</div>
        </button>))}</div>
      <div>
        {!sel ? <Empty>Select a collection.</Empty> : <>
          <Section title="Search (authorized hybrid retrieval)">
            <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); if (query) search.mutate(); }}>
              <input value={query} onChange={(e) => setQuery(e.target.value)} className="flex-1 rounded border border-slate-300 px-2 py-1 text-sm" placeholder="Search this collection" />
              <Button type="submit">Search</Button>
            </form>
            <ErrorNote error={search.error} />
            {search.data && <div className="mt-2 space-y-1">
              <p className="text-xs text-slate-500">Embedder: {search.data.embedder} - {search.data.authorized_candidates} authorized chunks - best coverage {search.data.best_coverage}{search.data.insufficient_evidence && " - insufficient evidence"}</p>
              {search.data.passages.map((p: Json) => (
                <div key={p.chunk_id} className="rounded border border-slate-200 p-2 text-xs">
                  <div className="font-medium">{p.title} {p.version_label && `(${p.version_label}, ${p.version_status})`} {p.doc_date}</div>
                  <div className="text-slate-500">{p.section} - score {p.score} - coverage {p.coverage}{p.injection_suspected && <span className="ml-1 rounded bg-rose-100 px-1 text-rose-800">instruction-like text flagged</span>}</div>
                  <div className="mt-1">{p.text}</div>
                </div>))}
            </div>}
          </Section>
          <Section title="Documents">
            <table className="w-full text-xs"><thead><tr className="text-left text-slate-500"><th>Title</th><th>Group</th><th>Version</th><th>Status</th><th>Date</th><th>Patient</th></tr></thead>
              <tbody>{docs.data?.map((d) => <tr key={d.id} className="border-t border-slate-100"><td className="py-1">{d.title}</td><td>{d.doc_group}</td><td>{d.version_label}</td><td>{d.version_status}</td><td>{d.doc_date}</td><td>{d.patient_id}</td></tr>)}</tbody></table>
          </Section>
        </>}
      </div>
    </div>
  );
}

function Models() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["models"], queryFn: () => api.get<Json[]>("/models/profiles") });
  const [health, setHealth] = useState<Record<string, Json>>({});
  const patch = useMutation({ mutationFn: ({ id, body }: { id: string; body: Json }) => api.patch(`/models/profiles/${id}`, body), onSuccess: () => qc.invalidateQueries({ queryKey: ["models"] }) });
  return (
    <>
      <p className="mb-3 text-sm text-slate-600">Routing tries enabled profiles in priority order, skipping any not approved for the task's data sensitivity. API keys are read from environment variables named by <code>secret_ref</code>; they are never stored in the database. The rules engine is deterministic and is labelled as such wherever it is used.</p>
      <ErrorNote error={patch.error} />
      <table className="w-full text-sm">
        <thead><tr className="text-left text-xs text-slate-500"><th>Profile</th><th>Provider / model</th><th>Max sensitivity</th><th>Priority</th><th>Purposes</th><th>Calls</th><th>Enabled</th><th>Health</th></tr></thead>
        <tbody>{q.data?.map((m) => (
          <tr key={m.id} className="border-t border-slate-100 align-top">
            <td className="py-1.5 font-medium">{m.name}<div className="text-xs text-slate-500">{m.secret_ref ? `key from $${m.secret_ref}` : "no key needed"}</div></td>
            <td>{m.provider}<div className="text-xs text-slate-500">{m.model}</div></td><td><Badge value={m.max_sensitivity} /></td><td>{m.priority}</td>
            <td className="text-xs">{m.purposes.join(", ")}</td><td>{m.usage_calls}</td>
            <td><input type="checkbox" checked={m.enabled} onChange={(e) => patch.mutate({ id: m.id, body: { enabled: e.target.checked } })} aria-label={`Enable ${m.name}`} /></td>
            <td><Button variant="secondary" onClick={async () => { const r = await api.post<Json>(`/models/profiles/${m.id}/health`); setHealth((h) => ({ ...h, [m.id]: r })); }}>Check</Button>
              {health[m.id] && <div className={`mt-1 text-xs ${health[m.id].ok ? "text-emerald-700" : "text-rose-700"}`}>{health[m.id].ok ? "ok" : health[m.id].error}</div>}</td>
          </tr>))}</tbody>
      </table>
    </>
  );
}

function Evaluations() {
  const qc = useQueryClient();
  const suites = useQuery({ queryKey: ["suites"], queryFn: () => api.get<Json[]>("/evaluations/suites") });
  const runs = useQuery({ queryKey: ["evals"], queryFn: () => api.get<Json[]>("/evaluations") });
  const [detail, setDetail] = useState<Json>(null);
  const run = useMutation({ mutationFn: (s: string) => api.post<Json>(`/evaluations/${s}/run`), onSuccess: (r) => { setDetail(r); qc.invalidateQueries({ queryKey: ["evals"] }); } });
  return (
    <>
      <Section title="Suites">
        {suites.data?.map((s) => (
          <div key={s.suite} className="mb-2 flex items-center justify-between rounded border border-slate-200 p-2 text-sm">
            <div><span className="font-medium">{s.suite}</span> - {s.cases} cases<div className="text-xs text-slate-500">{s.description}</div></div>
            <Button onClick={() => run.mutate(s.suite)} disabled={run.isPending}>{run.isPending ? "Running..." : "Run"}</Button>
          </div>))}
        <ErrorNote error={run.error} />
      </Section>
      {detail && <Section title={`Result ${detail.evaluation_run_id}`}>
        <p className="mb-2 text-sm">{detail.summary.passed}/{detail.summary.cases} cases passed{detail.summary.mean_field_accuracy != null && ` - mean field accuracy ${detail.summary.mean_field_accuracy}`}</p>
        <table className="w-full text-xs"><tbody>{detail.results.map((r: Json) => (
          <tr key={r.case_id} className="border-t border-slate-100 align-top"><td className="py-1 font-medium">{r.case_id}</td><td><Badge value={r.passed ? "passed" : "failed"} /></td>
            <td>{r.checks.filter((c: Json) => !c.passed).map((c: Json) => <div key={c.check}>{c.check}: expected {JSON.stringify(c.expected)} got {JSON.stringify(c.actual)}</div>)}{r.error}</td></tr>))}</tbody></table>
      </Section>}
      <Section title="History">
        <table className="w-full text-xs"><tbody>{runs.data?.map((r) => <tr key={r.id} className="border-t border-slate-100"><td className="py-1">{fmtTime(r.started_at)}</td><td>{r.suite}</td><td><Badge value={r.status} /></td><td>{r.summary?.passed}/{r.summary?.cases}</td></tr>)}</tbody></table>
      </Section>
    </>
  );
}

function Audit() {
  const [action, setAction] = useState("");
  const q = useQuery({ queryKey: ["audit", action], queryFn: () => api.get<Json[]>(`/audit${action ? `?action=${encodeURIComponent(action)}` : ""}`) });
  return (
    <>
      <input value={action} onChange={(e) => setAction(e.target.value)} placeholder="Filter by action prefix (e.g. approval, run, file)" className="mb-3 w-96 rounded border border-slate-300 px-2 py-1 text-sm" />
      <table className="w-full text-xs">
        <thead><tr className="text-left text-slate-500"><th>Time</th><th>User</th><th>Action</th><th>Target</th><th>Outcome</th><th>Detail</th></tr></thead>
        <tbody>{q.data?.map((e) => (
          <tr key={e.id} className="border-t border-slate-100 align-top"><td className="py-1 whitespace-nowrap">{fmtTime(e.created_at)}</td><td>{e.user_id}</td><td>{e.action}</td>
            <td>{e.target_type}:{e.target_id}</td><td><Badge value={e.outcome === "success" ? "passed" : e.outcome} /></td><td className="max-w-md truncate" title={JSON.stringify(e.detail)}>{JSON.stringify(e.detail)}</td></tr>))}</tbody>
      </table>
    </>
  );
}

function Patterns() {
  const { can } = useAuth();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["patterns"], queryFn: () => api.get<Json[]>("/workflow-patterns") });
  const set = useMutation({ mutationFn: ({ id, status }: { id: string; status: string }) => api.post(`/workflow-patterns/${id}/status`, { status }), onSuccess: () => qc.invalidateQueries({ queryKey: ["patterns"] }) });
  if (!q.data?.length) return <Empty>No patterns yet. Each finished run records which capability chain served which outcome signature; patterns stay candidates until an administrator promotes them.</Empty>;
  return (
    <table className="w-full text-sm">
      <thead><tr className="text-left text-xs text-slate-500"><th>Signature</th><th>Capability chain</th><th>Runs</th><th>Success</th><th>Avg latency</th><th>Status</th><th /></tr></thead>
      <tbody>{q.data.map((p) => (
        <tr key={p.id} className="border-t border-slate-100 align-top"><td className="py-1.5 text-xs">{p.signature}</td><td className="text-xs">{p.capability_chain.join(" -> ")}</td>
          <td>{p.runs}</td><td>{p.success_rate != null ? `${Math.round(p.success_rate * 100)}%` : "-"}</td><td>{p.avg_latency_ms != null ? `${p.avg_latency_ms} ms` : "-"}</td><td><Badge value={p.status} /></td>
          <td>{can("capability.manage") && p.status !== "published" && <Button variant="secondary" onClick={() => set.mutate({ id: p.id, status: "published" })}>Promote</Button>}</td></tr>))}</tbody>
    </table>
  );
}
