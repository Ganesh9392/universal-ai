import { useEffect, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import type { ConversationDetail, Message } from "../types";
import { Markdown } from "./Markdown";
import { Badge, ErrorNote } from "./ui";

interface Uploaded { artifact_id: string; filename: string; processing_status: string; size_bytes: number }

const EXAMPLES = [
  "Book a bouquet of 20 red roses for tomorrow",
  "Book a cardiology appointment in Bengaluru next Monday morning for patient Ravi Kumar, phone 9876543210",
  "What is the latest HbA1c for patient HSS-P1001 in the HSS charts?",
  "Compare the versions of the Riverside bridge design basis in the ESS archive",
];

export function Chat({ conversation, conversationId, onConversation, selectedTask, onSelectTask }: {
  conversation: ConversationDetail | undefined; conversationId: string | null; onConversation: (id: string) => void;
  selectedTask: string | null; onSelectTask: (id: string) => void;
}) {
  const [text, setText] = useState("");
  const [files, setFiles] = useState<Uploaded[]>([]);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<unknown>(null);
  const qc = useQueryClient();
  const bottom = useRef<HTMLDivElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  const send = useMutation({
    mutationFn: () => api.post<{ conversation_id: string; task_id: string }>("/messages", {
      conversation_id: conversationId, text, attachment_ids: files.map((f) => f.artifact_id),
    }),
    onSuccess: (r) => {
      setText(""); setFiles([]);
      onConversation(r.conversation_id);
      onSelectTask(r.task_id);
      qc.invalidateQueries({ queryKey: ["conversation", r.conversation_id] });
      qc.invalidateQueries({ queryKey: ["conversations"] });
      qc.invalidateQueries({ queryKey: ["task", r.task_id] });
    },
  });

  useEffect(() => { bottom.current?.scrollIntoView({ behavior: "smooth" }); }, [conversation?.messages.length]);

  const upload = async (list: FileList | null) => {
    if (!list) return;
    setUploading(true); setUploadError(null);
    try {
      for (const f of Array.from(list)) {
        const form = new FormData();
        form.append("file", f);
        if (conversationId) form.append("conversation_id", conversationId);
        const r = await api.upload<Uploaded>("/files", form);
        setFiles((cur) => [...cur, r]);
      }
    } catch (e) { setUploadError(e); } finally { setUploading(false); if (fileInput.current) fileInput.current.value = ""; }
  };

  const messages = conversation?.messages ?? [];
  return (
    <div className="flex h-full min-w-0 flex-1 flex-col bg-white">
      <header className="flex h-12 items-center border-b border-slate-200 px-4">
        <h1 className="truncate text-sm font-semibold">{conversation?.title ?? "New task"}</h1>
      </header>
      <div className="scroll-thin flex-1 overflow-y-auto px-4 py-4" data-testid="messages">
        {!conversationId && (
          <div className="mx-auto mt-10 max-w-xl text-center">
            <h2 className="text-lg font-semibold">What outcome do you need?</h2>
            <p className="mt-1 text-sm text-slate-500">Describe it in plain language. You'll see how it was understood, the plan and its approvals before anything changes in an external system.</p>
            <div className="mt-4 grid gap-2">
              {EXAMPLES.map((e) => (
                <button key={e} onClick={() => setText(e)} className="rounded border border-slate-200 px-3 py-2 text-left text-sm hover:bg-slate-50">{e}</button>
              ))}
            </div>
          </div>
        )}
        <div className="mx-auto max-w-3xl space-y-3">
          {messages.map((m) => <Bubble key={m.id} m={m} selected={m.task_id === selectedTask} onSelect={() => m.task_id && onSelectTask(m.task_id)} />)}
          {send.isPending && <p className="text-sm text-slate-500">Understanding and planning...</p>}
          <div ref={bottom} />
        </div>
      </div>
      <form className="border-t border-slate-200 p-3" onSubmit={(e) => { e.preventDefault(); if (text.trim()) send.mutate(); }}>
        <div className="mx-auto max-w-3xl">
          <ErrorNote error={send.error ?? uploadError} />
          {files.length > 0 && (
            <div className="mb-2 flex flex-wrap gap-1">
              {files.map((f) => (
                <span key={f.artifact_id} className="flex items-center gap-1 rounded bg-slate-100 px-2 py-0.5 text-xs">
                  {f.filename} <Badge value={f.processing_status} />
                  <button type="button" aria-label={`Remove ${f.filename}`} onClick={() => setFiles((c) => c.filter((x) => x.artifact_id !== f.artifact_id))}>x</button>
                </span>
              ))}
            </div>
          )}
          <div className="flex items-end gap-2 rounded-lg border border-slate-300 p-2 focus-within:ring-2 focus-within:ring-indigo-200">
            <button type="button" onClick={() => fileInput.current?.click()} disabled={uploading} className="rounded px-2 py-1 text-sm text-slate-600 hover:bg-slate-100" title="Attach files (PDF, DOCX, XLSX, CSV, TXT, MD, HTML, JSON, images)">
              {uploading ? "Uploading..." : "Attach"}
            </button>
            <input ref={fileInput} type="file" multiple hidden onChange={(e) => upload(e.target.files)} data-testid="file-input" />
            <textarea value={text} onChange={(e) => setText(e.target.value)} rows={2} placeholder="Describe the outcome you need, answer a question, or correct a value..."
              onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); if (text.trim()) send.mutate(); } }}
              className="flex-1 resize-none border-0 text-sm outline-none" data-testid="composer" />
            <button type="submit" disabled={!text.trim() || send.isPending} className="rounded bg-indigo-600 px-3 py-1.5 text-sm font-medium text-white disabled:opacity-40">Send</button>
          </div>
          <p className="mt-1 text-[11px] text-slate-400">Bookings in this environment use SANDBOX connectors. Approvals are only accepted through the Approve button, never through chat.</p>
        </div>
      </form>
    </div>
  );
}

const KIND_STYLE: Record<string, string> = {
  clarification: "border-sky-200 bg-sky-50", gap: "border-amber-200 bg-amber-50", denied: "border-rose-200 bg-rose-50",
  error: "border-rose-200 bg-rose-50", result: "border-emerald-200 bg-emerald-50", plan: "border-indigo-200 bg-indigo-50",
  approval: "border-violet-200 bg-violet-50",
};

function Bubble({ m, selected, onSelect }: { m: Message; selected: boolean; onSelect: () => void }) {
  if (m.role === "user") {
    return (
      <div className="flex justify-end">
        <div className="max-w-[85%] rounded-lg bg-indigo-600 px-3 py-2 text-sm text-white">
          <div className="whitespace-pre-wrap">{m.content}</div>
          {m.data?.attachments?.length > 0 && <div className="mt-1 text-xs opacity-80">Attached: {m.data.attachments.map((a: { filename: string }) => a.filename).join(", ")}</div>}
        </div>
      </div>
    );
  }
  return (
    <div className={`rounded-lg border px-3 py-2 text-sm ${KIND_STYLE[m.kind] ?? "border-slate-200 bg-white"} ${selected ? "ring-1 ring-indigo-300" : ""}`} onClick={onSelect}>
      <div className="mb-0.5 flex items-center gap-2 text-[11px] uppercase tracking-wide text-slate-500">
        {m.kind !== "text" && <span>{m.kind}</span>}
        <span className="normal-case">{new Date(m.created_at).toLocaleTimeString()}</span>
      </div>
      <Markdown text={m.content} />
    </div>
  );
}
