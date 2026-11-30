// Derived graph: the format has no free graph (AR-11), so edges follow from the
// block structure, and positions are always computed (FA-13), never stored.
import dagre from "@dagrejs/dagre";
import type { StepRef } from "./doc";

export interface GraphNode {
  id: string;
  label: string;
  type: string;
  depth: number;
  x: number;
  y: number;
}
export interface GraphEdge {
  id: string;
  source: string;
  target: string;
  label?: string;
}

export const NODE_W = 220;
export const NODE_H = 56;

export function derive(list: StepRef[]): { nodes: GraphNode[]; edges: GraphEdge[] } {
  const nodes: GraphNode[] = [];
  const edges: GraphEdge[] = [];
  const edge = (source: string, target: string, label?: string) =>
    edges.push({ id: `${source}->${target}${label ? `:${label}` : ""}`, source, target, label });

  // Returns the ids that leave this list (its exits), so the caller can join them.
  const walk = (items: StepRef[], entry: string[], entryLabel?: string): string[] => {
    let exits = entry;
    items.forEach((step, i) => {
      nodes.push({ id: step.id, label: step.id, type: step.type, depth: step.depth, x: 0, y: 0 });
      for (const e of exits) edge(e, step.id, i === 0 ? entryLabel : undefined);
      if (step.children.length === 0) {
        exits = [step.id];
        return;
      }
      const inner = step.children.flatMap((child, c) =>
        child.length ? walk(child, [step.id], step.type.startsWith("switch") ? `case ${c + 1}` : undefined) : [step.id],
      );
      // A switch without a matching case continues directly.
      exits = step.type.startsWith("switch") ? [...inner, step.id] : inner;
    });
    return exits;
  };
  walk(list, []);
  return { nodes, edges };
}

export function layout(nodes: GraphNode[], edges: GraphEdge[]): GraphNode[] {
  const g = new dagre.graphlib.Graph();
  g.setGraph({ rankdir: "TB", nodesep: 30, ranksep: 40 });
  g.setDefaultEdgeLabel(() => ({}));
  for (const n of nodes) g.setNode(n.id, { width: NODE_W, height: NODE_H });
  for (const e of edges) g.setEdge(e.source, e.target);
  dagre.layout(g);
  return nodes.map((n) => {
    const p = g.node(n.id);
    return { ...n, x: p.x - NODE_W / 2, y: p.y - NODE_H / 2 };
  });
}
