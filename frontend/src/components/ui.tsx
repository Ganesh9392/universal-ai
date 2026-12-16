import type { ReactNode } from "react";

const STATE_COLORS: Record<string, string> = {
  COMPLETED: "bg-emerald-100 text-emerald-800", VERIFIED_SUCCESS: "bg-emerald-100 text-emerald-800",
  PARTIALLY_COMPLETED: "bg-amber-100 text-amber-800", PARTIALLY_VERIFIED: "bg-amber-100 text-amber-800",
  UNVERIFIED: "bg-amber-100 text-amber-800", REQUIRES_USER_ACTION: "bg-amber-100 text-amber-800",
  FAILED: "bg-rose-100 text-rose-800", REJECTED: "bg-rose-100 text-rose-800", CANCELLED: "bg-slate-200 text-slate-700",
  AWAITING_APPROVAL: "bg-violet-100 text-violet-800", NEEDS_CLARIFICATION: "bg-sky-100 text-sky-800",
  PLAN_READY: "bg-indigo-100 text-indigo-800", RUNNING: "bg-blue-100 text-blue-800", VERIFYING: "bg-blue-100 text-blue-800",
  RECOVERING: "bg-orange-100 text-orange-800",
  completed: "bg-emerald-100 text-emerald-800", verified: "bg-emerald-100 text-emerald-800", passed: "bg-emerald-100 text-emerald-800",
  approved: "bg-emerald-100 text-emerald-800", published: "bg-emerald-100 text-emerald-800", PUBLISHED: "bg-emerald-100 text-emerald-800",
  running: "bg-blue-100 text-blue-800", pending: "bg-slate-100 text-slate-700",
  waiting_input: "bg-sky-100 text-sky-800", waiting_approval: "bg-violet-100 text-violet-800",
  failed: "bg-rose-100 text-rose-800", rejected: "bg-rose-100 text-rose-800", skipped: "bg-slate-200 text-slate-600",
  cancelled: "bg-slate-200 text-slate-600", partially_verified: "bg-amber-100 text-amber-800",
  needs_reconciliation: "bg-orange-100 text-orange-800", DISABLED: "bg-slate-200 text-slate-600",
  DEPRECATED: "bg-slate-200 text-slate-600", DRAFT: "bg-slate-100 text-slate-700", TESTING: "bg-sky-100 text-sky-800",
  VALIDATED: "bg-indigo-100 text-indigo-800", unverifiable: "bg-amber-100 text-amber-800",
};

export function Badge({ value, title }: { value: string | null | undefined; title?: string }) {
  if (!value) return null;
  return (
    <span title={title} className={`inline-flex items-center rounded px-1.5 py-0.5 text-[11px] font-medium whitespace-nowrap ${STATE_COLORS[value] ?? "bg-slate-100 text-slate-700"}`}>
      {value.replaceAll("_", " ")}
    </span>
  );
}

export function Section({ title, children, right }: { title: string; children: ReactNode; right?: ReactNode }) {
  return (
    <section className="mb-4">
      <div className="mb-1.5 flex items-center justify-between">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">{title}</h3>
        {right}
      </div>
      {children}
    </section>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="rounded border border-dashed border-slate-300 p-3 text-sm text-slate-500">{children}</p>;
}

export function KV({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[max-content_1fr] gap-x-3 gap-y-1 text-sm">
      {rows.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-slate-500">{k}</dt>
          <dd className="min-w-0 break-words">{v ?? <span className="text-slate-400">-</span>}</dd>
        </div>
      ))}
    </dl>
  );
}

export function JsonView({ value, maxHeight = "20rem" }: { value: unknown; maxHeight?: string }) {
  return (
    <pre className="scroll-thin overflow-auto rounded bg-slate-900 p-2 text-[11px] leading-snug text-slate-100" style={{ maxHeight }}>
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

export function Button({ children, onClick, variant = "primary", disabled, type = "button", title }: {
  children: ReactNode; onClick?: () => void; variant?: "primary" | "secondary" | "danger" | "ghost"; disabled?: boolean; type?: "button" | "submit"; title?: string;
}) {
  const styles = {
    primary: "bg-indigo-600 text-white hover:bg-indigo-700",
    secondary: "border border-slate-300 bg-white text-slate-800 hover:bg-slate-50",
    danger: "bg-rose-600 text-white hover:bg-rose-700",
    ghost: "text-slate-600 hover:bg-slate-100",
  }[variant];
  return (
    <button type={type} title={title} disabled={disabled} onClick={onClick}
      className={`inline-flex items-center gap-1 rounded px-3 py-1.5 text-sm font-medium disabled:cursor-not-allowed disabled:opacity-50 ${styles}`}>
      {children}
    </button>
  );
}

export function ErrorNote({ error }: { error: unknown }) {
  if (!error) return null;
  const msg = error instanceof Error ? error.message : String(error);
  return <p className="rounded border border-rose-200 bg-rose-50 px-2 py-1 text-sm text-rose-800">{msg}</p>;
}

export const fmtTime = (s?: string | null) => (s ? new Date(s).toLocaleString() : "-");
