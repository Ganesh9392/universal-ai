import { useState } from "react";
import { useAuth } from "../auth";
import { ErrorNote } from "../components/ui";

export function Login() {
  const { login } = useAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  return (
    <div className="flex h-full items-center justify-center">
      <form className="w-80 rounded-lg border border-slate-200 bg-white p-6 shadow-sm" onSubmit={async (e) => {
        e.preventDefault(); setBusy(true); setError(null);
        try { await login(username, password); } catch (err) { setError(err); } finally { setBusy(false); }
      }}>
        <h1 className="text-lg font-semibold">Meridian Execution Platform</h1>
        <p className="mb-4 text-xs text-slate-500">Sign in to continue.</p>
        <label className="mb-1 block text-sm" htmlFor="u">Username</label>
        <input id="u" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} className="mb-3 w-full rounded border border-slate-300 px-2 py-1.5 text-sm" />
        <label className="mb-1 block text-sm" htmlFor="p">Password</label>
        <input id="p" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} className="mb-3 w-full rounded border border-slate-300 px-2 py-1.5 text-sm" />
        <ErrorNote error={error} />
        <button disabled={busy || !username || !password} className="mt-2 w-full rounded bg-indigo-600 py-1.5 text-sm font-medium text-white disabled:opacity-50">{busy ? "Signing in..." : "Sign in"}</button>
        <p className="mt-4 text-[11px] text-slate-500">Demo accounts (seeded): admin, ops, clinician, archivist, viewer, globex. The password is the SEED_PASSWORD configured for the backend.</p>
      </form>
    </div>
  );
}
