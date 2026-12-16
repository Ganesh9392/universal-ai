import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import { useAuth } from "../auth";
import type { Conversation } from "../types";
import { Badge } from "./ui";

export type View = "chat" | "approvals" | "capabilities" | "knowledge" | "models" | "evaluations" | "audit" | "patterns";

export function Sidebar({ conversationId, onSelect, onNew, view, setView }: {
  conversationId: string | null; onSelect: (id: string) => void; onNew: () => void; view: View; setView: (v: View) => void;
}) {
  const { user, logout, can } = useAuth();
  const qc = useQueryClient();
  const [q, setQ] = useState("");
  const [archived, setArchived] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const convs = useQuery({
    queryKey: ["conversations", archived, q],
    queryFn: () => api.get<Conversation[]>(`/conversations?archived=${archived}${q ? `&q=${encodeURIComponent(q)}` : ""}`),
    refetchInterval: 5000,
  });
  const refresh = () => qc.invalidateQueries({ queryKey: ["conversations"] });
  const patch = useMutation({ mutationFn: ({ id, body }: { id: string; body: object }) => api.patch(`/conversations/${id}`, body), onSuccess: refresh });
  const del = useMutation({ mutationFn: (id: string) => api.del(`/conversations/${id}`), onSuccess: (_, id) => { refresh(); if (id === conversationId) onNew(); } });

  const nav: [View, string, boolean][] = [
    ["approvals", "Approvals inbox", true],
    ["capabilities", "Capability registry", true],
    ["knowledge", "Knowledge collections", true],
    ["patterns", "Workflow patterns", true],
    ["models", "Model profiles", can("model.manage")],
    ["evaluations", "Evaluations", can("evaluation.run")],
    ["audit", "Audit log", can("audit.read")],
  ];

  return (
    <aside className="flex h-full w-64 shrink-0 flex-col border-r border-slate-200 bg-slate-50">
      <div className="border-b border-slate-200 p-3">
        <div className="mb-2 text-sm font-semibold text-slate-800">Meridian</div>
        <button onClick={() => { setView("chat"); onNew(); }} className="w-full rounded bg-indigo-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-indigo-700" data-testid="new-chat">
          + New task
        </button>
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search conversations"
          className="mt-2 w-full rounded border border-slate-300 px-2 py-1 text-sm" />
        <label className="mt-1 flex items-center gap-1 text-xs text-slate-500">
          <input type="checkbox" checked={archived} onChange={(e) => setArchived(e.target.checked)} /> Show archived
        </label>
      </div>
      <nav className="scroll-thin flex-1 overflow-y-auto p-2" aria-label="Conversations">
        {convs.data?.length === 0 && <p className="p-2 text-xs text-slate-500">No conversations yet.</p>}
        {convs.data?.map((c) => (
          <div key={c.id} className={`group mb-0.5 rounded px-2 py-1.5 text-sm ${c.id === conversationId && view === "chat" ? "bg-white shadow-sm ring-1 ring-slate-200" : "hover:bg-white"}`}>
            {editing === c.id ? (
              <form onSubmit={(e) => { e.preventDefault(); patch.mutate({ id: c.id, body: { title } }); setEditing(null); }}>
                <input autoFocus value={title} onChange={(e) => setTitle(e.target.value)} onBlur={() => setEditing(null)} className="w-full rounded border px-1 text-sm" />
              </form>
            ) : (
              <button className="block w-full text-left" onClick={() => { setView("chat"); onSelect(c.id); }}>
                <div className="truncate">{c.title}</div>
                <div className="mt-0.5 flex items-center gap-1">
                  {c.last_task && <Badge value={c.last_task.final_status ?? c.last_task.state} />}
                  {c.last_task?.category && <span className="text-[11px] text-slate-400">{c.last_task.category}</span>}
                </div>
              </button>
            )}
            <div className="mt-0.5 hidden gap-2 text-[11px] text-slate-500 group-hover:flex">
              <button onClick={() => { setEditing(c.id); setTitle(c.title); }}>Rename</button>
              <button onClick={() => patch.mutate({ id: c.id, body: { archived: !c.archived } })}>{c.archived ? "Unarchive" : "Archive"}</button>
              <button className="text-rose-600" onClick={() => { if (confirm("Delete this conversation? Run and audit records are retained.")) del.mutate(c.id); }}>Delete</button>
            </div>
          </div>
        ))}
      </nav>
      <div className="border-t border-slate-200 p-2">
        {nav.filter(([, , show]) => show).map(([v, label]) => (
          <button key={v} onClick={() => setView(v)} className={`block w-full rounded px-2 py-1 text-left text-sm ${view === v ? "bg-white font-medium shadow-sm ring-1 ring-slate-200" : "text-slate-600 hover:bg-white"}`}>
            {label}
          </button>
        ))}
      </div>
      <div className="border-t border-slate-200 p-3 text-xs text-slate-600">
        <div className="font-medium text-slate-800">{user?.display_name}</div>
        <div>{user?.org_name} - {user?.roles.join(", ")}</div>
        <button onClick={logout} className="mt-1 text-indigo-700 hover:underline">Sign out</button>
      </div>
    </aside>
  );
}
