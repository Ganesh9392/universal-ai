import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, streamTaskEvents, type RunEvent } from "./api";
import { useAuth } from "./auth";
import { Chat } from "./components/Chat";
import { Inspector } from "./components/Inspector";
import { Sidebar, type View } from "./components/Sidebar";
import { Login } from "./pages/Login";
import { AdminPage } from "./pages/Admin";
import type { ConversationDetail, TaskBundle } from "./types";

const ACTIVE = new Set(["CREATED", "UNDERSTANDING", "PLANNING", "POLICY_CHECKING", "RUNNING", "VERIFYING", "RECOVERING", "CONTRACT_READY"]);

export function App() {
  const { user, ready } = useAuth();
  if (!ready) return <div className="p-6 text-sm text-slate-500">Loading...</div>;
  return user ? <Workbench /> : <Login />;
}

function Workbench() {
  const qc = useQueryClient();
  const [view, setView] = useState<View>("chat");
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [taskId, setTaskId] = useState<string | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);

  const conv = useQuery({
    queryKey: ["conversation", conversationId],
    queryFn: () => api.get<ConversationDetail>(`/conversations/${conversationId}`),
    enabled: !!conversationId,
  });
  // default the inspector to the latest task of the conversation
  useEffect(() => {
    const tasks = conv.data?.tasks ?? [];
    if (tasks.length && (!taskId || !tasks.some((t) => t.id === taskId))) setTaskId(tasks[tasks.length - 1].id);
  }, [conv.data, taskId]);

  const bundle = useQuery({
    queryKey: ["task", taskId],
    queryFn: () => api.get<TaskBundle>(`/tasks/${taskId}`),
    enabled: !!taskId,
    refetchInterval: (q) => (q.state.data && ACTIVE.has(q.state.data.task.state) ? 1500 : false),
  });

  // live updates: persisted run events streamed over SSE; each event refreshes the task and conversation
  useEffect(() => {
    setEvents([]);
    if (!taskId) return;
    let timer: number | undefined;
    const refresh = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        qc.invalidateQueries({ queryKey: ["task", taskId] });
        qc.invalidateQueries({ queryKey: ["conversation"] });
        qc.invalidateQueries({ queryKey: ["conversations"] });
      }, 150);
    };
    const stop = streamTaskEvents(taskId, (e) => { setEvents((cur) => (cur.some((x) => x.id === e.id) ? cur : [...cur, e])); refresh(); }, refresh);
    return () => { stop(); window.clearTimeout(timer); };
  }, [taskId, qc, bundle.data?.task.current_run_id]);

  return (
    <div className="flex h-full">
      <Sidebar conversationId={conversationId} view={view} setView={setView}
        onSelect={(id) => { setConversationId(id); setTaskId(null); }}
        onNew={() => { setConversationId(null); setTaskId(null); }} />
      {view === "chat" ? (
        <>
          <Chat conversation={conv.data} conversationId={conversationId} onConversation={setConversationId}
            selectedTask={taskId} onSelectTask={setTaskId} />
          <Inspector bundle={bundle.data} events={events} loading={bundle.isLoading && !!taskId} />
        </>
      ) : (
        <AdminPage view={view} onOpenTask={(conv, task) => { setView("chat"); setConversationId(conv); setTaskId(task); }} />
      )}
    </div>
  );
}
