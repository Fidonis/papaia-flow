// The run tree (FL-07, FLOW-066): the steps of the run's version on the
// computed canvas of the editor, each with the state it has in this run. The
// layout is the editor's (`editor/layout.ts`), so a run looks like the
// workflow its author built; the canvas here is read only: no insert point,
// no menu, nothing to drag. A step the run did not pass (a branch not taken,
// an error path that was not needed) says so; the list of steps below the
// tree stays the accessible view of the same run.

import "@xyflow/react/dist/base.css";
import "./editor/canvas.css";
import { createContext, useContext, useMemo, type ReactElement, type ReactNode } from "react";
import { Handle, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import type { Language } from "@papaia/kit";
import { text } from "./i18n";
import { layout } from "./editor/layout";
import { useRefit } from "./editor/refit";
import { stepTitles, treeDefinition, type RunTree as Tree } from "./runs";

export interface RunTreeProps {
  readonly lang: Language;
  readonly tree: Tree;
  /** The state badge of a step of the run, or null when the run did not pass it. */
  readonly badge: (stepId: string) => ReactNode | null;
  /** The name of each step by its id (title, else the block's name); the titles of the tree without. */
  readonly names?: ReadonlyMap<string, string> | undefined;
}

interface Shown {
  readonly lang: Language;
  readonly names: ReadonlyMap<string, string>;
  readonly badge: (stepId: string) => ReactNode | null;
}

const Context = createContext<Shown | null>(null);

type StepData = { readonly stepId: string; readonly trigger: boolean };

function StepNode({ data }: NodeProps<Node<StepData>>): ReactElement {
  const shown = useContext(Context);
  if (shown === null) {
    throw new Error("the run tree's nodes need the run tree");
  }
  const badge = data.trigger ? null : shown.badge(data.stepId);
  return (
    <div className="flow-editor-step flow-run-tree-step" data-step={data.stepId}>
      <Handle type="target" position={Position.Top} isConnectable={false} />
      <span className="flow-editor-step-name">{shown.names.get(data.stepId) ?? data.stepId}</span>
      {data.trigger ? null : (badge ?? <span className="flow-run-tree-skipped">{text(shown.lang, "tree.notRun")}</span>)}
      <Handle type="source" position={Position.Bottom} isConnectable={false} />
    </div>
  );
}

/** A joint between two steps: where the editor offers an insert point, the run tree draws nothing. */
function JointNode(): ReactElement {
  return (
    <>
      <Handle type="target" position={Position.Top} isConnectable={false} />
      <span aria-hidden="true" />
      <Handle type="source" position={Position.Bottom} isConnectable={false} />
    </>
  );
}

/**
 * The height of the box by the height of the drawing, so that the steps are
 * drawn at about their size in the editor: a short workflow gets a short box,
 * a long one a tall box up to the last size, which then scales the drawing
 * down. The sizes are those of canvas.css (rem of 16 px).
 */
const SIZES: readonly (readonly [string, number])[] = [
  ["s", 320],
  ["m", 448],
  ["l", 576],
  ["xl", 704],
];

export function treeSize(height: number): string {
  return (SIZES.find(([, px]) => px >= height) ?? SIZES[SIZES.length - 1]!)[0];
}

/** The run tree is fitted into its box again when the box changes. */
const REFIT = { padding: 0.1 } as const;

const NODE_TYPES = { step: StepNode, joint: JointNode };

export function RunTree({ lang, tree, badge, names }: RunTreeProps): ReactElement {
  const shown = useMemo<Shown>(() => ({ lang, names: names ?? stepTitles(tree), badge }), [lang, tree, badge, names]);
  const { nodes, edges, size } = useMemo(() => {
    const computed = layout(treeDefinition(tree));
    const flowNodes: Node[] = computed.nodes.map((n) => ({
      id: n.key,
      type: n.kind === "insert" ? "joint" : "step",
      position: { x: n.x, y: n.y },
      width: n.width,
      height: n.height,
      draggable: false,
      selectable: false,
      connectable: false,
      focusable: false,
      data: n.kind === "insert" ? {} : { stepId: n.stepId ?? "", trigger: n.kind === "trigger" },
    }));
    const flowEdges: Edge[] = computed.edges.map((e) => ({
      id: e.key,
      source: e.from,
      target: e.to,
      type: "smoothstep",
      focusable: false,
      selectable: false,
    }));
    const top = Math.min(0, ...computed.nodes.map((n) => n.y));
    const bottom = Math.max(0, ...computed.nodes.map((n) => n.y + n.height));
    // The padding of the fit on both sides and room for the state of each step.
    return { nodes: flowNodes, edges: flowEdges, size: treeSize((bottom - top) * 1.25 + 32) };
  }, [tree]);
  const { box, onInit } = useRefit<HTMLElement>(REFIT);
  return (
    <Context.Provider value={shown}>
      <section ref={box} className="flow-editor-canvas flow-run-tree" data-size={size} aria-label={text(lang, "tree.title")}>
        <ReactFlow
          onInit={onInit}
          nodes={nodes}
          edges={edges}
          nodeTypes={NODE_TYPES}
          nodesDraggable={false}
          nodesConnectable={false}
          nodesFocusable={false}
          edgesFocusable={false}
          elementsSelectable={false}
          deleteKeyCode={null}
          selectionKeyCode={null}
          multiSelectionKeyCode={null}
          disableKeyboardA11y
          zoomOnDoubleClick={false}
          fitView
          minZoom={0.4}
          maxZoom={1}
          proOptions={{ hideAttribution: true }}
        />
      </section>
    </Context.Provider>
  );
}
