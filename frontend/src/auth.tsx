import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api, setUnauthorizedHandler, token } from "./api";
import type { User } from "./types";

interface AuthCtx { user: User | null; ready: boolean; login: (u: string, p: string) => Promise<void>; logout: () => void; can: (perm: string) => boolean }
const Ctx = createContext<AuthCtx | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [ready, setReady] = useState(false);
  const qc = useQueryClient();

  const logout = useCallback(() => { token.clear(); setUser(null); qc.clear(); }, [qc]);

  useEffect(() => {
    setUnauthorizedHandler(logout);
    if (!token.get()) { setReady(true); return; }
    api.get<User>("/auth/me").then(setUser).catch(() => token.clear()).finally(() => setReady(true));
  }, [logout]);

  const login = async (username: string, password: string) => {
    const r = await api.post<{ access_token: string; user: User }>("/auth/login", { username, password });
    token.set(r.access_token);
    setUser(await api.get<User>("/auth/me"));
  };
  const can = (perm: string) => !!user?.permissions.includes(perm);
  return <Ctx.Provider value={{ user, ready, login, logout, can }}>{children}</Ctx.Provider>;
}

export const useAuth = () => {
  const c = useContext(Ctx);
  if (!c) throw new Error("AuthProvider missing");
  return c;
};
