import { useMemo } from "react";
import { Background, Controls, MarkerType, ReactFlow, type Edge, type Node } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import type { WorkflowNode } from "../types";

const BORDER: Record<string, string> = {
  completed: "#10b981", running: "#3b82f6", failed: "#e11d48", rejected: "#e11d48", waiting_input: "#0ea5e9",
  waiting_approval: "#8b5cf6", skipped: "#94a3b8", cancelled: "#94a3b8", pending: "#cbd5e1", needs_reconciliation: "#f97316",
};

export function WorkflowGraph({ nodes, states, selected, onSelect }: {
  nodes: WorkflowNode[]; states: Record<string, string>; selected: string | null; onSelect: (id: string) => void;
}) {
  const { rfNodes, rfEdges } = useMemo(() => {
    const depth: Record<string, number> = {};
    const byId = Object.fromEntries(nodes.map((n) => [n.node_id, n]));
    const d = (id: string, seen = new Set<string>()): number => {
      if (depth[id] !== undefined) return depth[id];
      if (seen.has(id)) return 0;
      seen.add(id);
      const deps = byId[id]?.dependencies ?? [];
      return (depth[id] = deps.length ? Math.max(...deps.map((x) => d(x, seen))) + 1 : 0);
    };
    nodes.forEach((n) => d(n.node_id));
    const lanes: Record<number, number> = {};
    const rfNodes: Node[] = nodes.map((n) => {
      const lvl = depth[n.node_id];
      const lane = (lanes[lvl] = (lanes[lvl] ?? -1) + 1);
      const st = states[n.node_id] ?? "pending";
      const kind = n.node_type === "approval" ? "Approval gate" : n.node_type === "verification" ? "Outcome verification" : n.capability_id;
      return {
        id: n.node_id,
        position: { x: lane * 230, y: lvl * 95 },
        data: {
          label: (
            <div className="text-left">
              <div className="text-[10px] uppercase tracking-wide text-slate-400">{n.node_id} - {st.replaceAll("_", " ")}</div>
              <div className="text-xs font-semibold leading-tight">{n.title}</div>
              <div className="truncate text-[10px] text-slate-500">{kind}</div>
              {n.external_system && (n.side_effects?.writes_data
                ? <div className="mt-0.5 text-[10px] font-medium text-orange-700">writes: {n.external_system}</div>
                : <div className="mt-0.5 text-[10px] text-slate-500">reads: {n.external_system}</div>)}
            </div>
          ),
        },
        style: {
          width: 200, borderRadius: 8, padding: 8, borderWidth: n.node_id === selected ? 3 : 2,
          borderColor: BORDER[st] ?? "#cbd5e1", background: n.node_type === "approval" ? "#f5f3ff" : n.node_type === "verification" ? "#f0fdf4" : "#fff",
        },
      };
    });
    const rfEdges: Edge[] = nodes.flatMap((n) => n.dependencies.map((dep) => ({
      id: `${dep}->${n.node_id}`, source: dep, target: n.node_id, markerEnd: { type: MarkerType.ArrowClosed },
      animated: states[n.node_id] === "running",
    })));
    return { rfNodes, rfEdges };
  }, [nodes, states, selected]);

  return (
    <div className="h-[34rem] rounded border border-slate-200" data-testid="workflow-graph">
      <ReactFlow nodes={rfNodes} edges={rfEdges} fitView fitViewOptions={{ padding: 0.05 }} nodesDraggable={false} nodesConnectable={false}
        onNodeClick={(_, n) => onSelect(n.id)} proOptions={{ hideAttribution: true }}>
        <Background gap={16} />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}
