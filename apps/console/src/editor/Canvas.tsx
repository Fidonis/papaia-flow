// The canvas of the editor (FL-04, oberflaeche 6.1 no. 3, 4, 9): React Flow
// draws the computed layout (ADR 0003). Nodes cannot be dragged to a position,
// connected or selected; the person edits only at insert points, by keyboard,
// by menu, or by dropping a block or a step on an insert point. A drop anywhere
// else changes nothing, so the step returns to its place.

import "@xyflow/react/dist/base.css";
import "./canvas.css";
import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  type DragEvent,
  type KeyboardEvent,
  type ReactElement,
  type ReactNode,
} from "react";
import { Handle, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import { classes, type Language } from "@papaia/kit";
import { text } from "../i18n";
import { layout } from "./layout";
import { Icon } from "./Icon";
import type { Definition, InsertPoint } from "./structure";

/** Drag data of a catalog block (its type) and of a step on the canvas (its id). */
export const BLOCK_TYPE = "application/x-papaia-flow-block";
export const STEP_TYPE = "application/x-papaia-flow-step";

export interface CanvasActions {
  readonly lang: Language;
  readonly readOnly: boolean;
  readonly menu: string | null;
  readonly label: (id: string) => string;
  readonly note: (id: string) => string;
  /** Accessible name of the point's button, or null when the point offers nothing now. */
  readonly pointLabel: (point: InsertPoint) => string | null;
  readonly activate: (point: InsertPoint) => void;
  readonly drop: (point: InsertPoint, kind: "block" | "step", value: string) => void;
  readonly openMenu: (id: string | null) => void;
  readonly startMove: (id: string) => void;
  readonly startNote: (id: string) => void;
  readonly remove: (id: string) => void;
  readonly configure: (id: string) => void;
  /** Whether the trigger is a built-in form, which has a preview (FLO-10-A1). */
  readonly hasForm: (id: string) => boolean;
  readonly preview: (id: string) => void;
  /** Number of problems the check found in the step. */
  readonly problems: (id: string) => number;
}

const Actions = createContext<CanvasActions | null>(null);

function useActions(): CanvasActions {
  const actions = useContext(Actions);
  if (actions === null) {
    throw new Error("canvas nodes need the canvas");
  }
  return actions;
}

type StepData = { readonly stepId: string; readonly trigger: boolean };
type PointData = { readonly point: InsertPoint };

/** Moves the focus between the buttons of a menu or list with the arrow keys. */
export function arrowKeys(event: KeyboardEvent<HTMLElement>): void {
  if (event.key !== "ArrowDown" && event.key !== "ArrowUp") {
    return;
  }
  const items = [...event.currentTarget.querySelectorAll<HTMLButtonElement>("button:not(:disabled)")];
  const at = items.indexOf(document.activeElement as HTMLButtonElement);
  const next = items[(at + (event.key === "ArrowDown" ? 1 : items.length - 1)) % items.length];
  if (next !== undefined) {
    event.preventDefault();
    next.focus();
  }
}

/** The menu of a step; a trigger is only configured here (FLO-05-A6). */
function StepMenu({ id, trigger }: { readonly id: string; readonly trigger: boolean }): ReactElement {
  const actions = useActions();
  const first = useRef<HTMLButtonElement>(null);
  useEffect(() => first.current?.focus(), []);
  const t = (key: "editor.move" | "editor.note" | "editor.delete" | "editor.configure") => text(actions.lang, key);
  return (
    <div className="flow-editor-menu nodrag nopan" role="menu" aria-label={text(actions.lang, "editor.actions", { step: actions.label(id) })} onKeyDown={arrowKeys}>
      {!trigger && (
        <>
          <button ref={first} type="button" role="menuitem" className={classes.btn} onClick={() => actions.startMove(id)}>
            {t("editor.move")}
          </button>
          <button type="button" role="menuitem" className={classes.btn} onClick={() => actions.startNote(id)}>
            {t("editor.note")}
          </button>
          <button type="button" role="menuitem" className={classes.btn} onClick={() => actions.remove(id)}>
            {t("editor.delete")}
          </button>
        </>
      )}
      <button ref={trigger ? first : undefined} type="button" role="menuitem" className={classes.btn} onClick={() => actions.configure(id)}>
        {t("editor.configure")}
      </button>
    </div>
  );
}

/**
 * A step with its name, its menu and its note: drawn on the canvas and listed
 * in the outline, with the same button and menu in both views.
 */
export function StepBody({ stepId, trigger, handles = false }: StepData & { readonly handles?: boolean }): ReactElement {
  const actions = useActions();
  const name = actions.label(stepId);
  const note = actions.note(stepId);
  const problems = actions.problems(stepId);
  const editable = !actions.readOnly && !trigger;
  const withMenu = !actions.readOnly;
  const start = (event: DragEvent<HTMLDivElement>) => {
    event.dataTransfer.setData(STEP_TYPE, stepId);
    event.dataTransfer.effectAllowed = "move";
  };
  return (
    <div className="flow-editor-step nodrag nopan" draggable={editable} onDragStart={editable ? start : undefined}>
      {handles && <Handle type="target" position={Position.Top} isConnectable={false} />}
      <span className="flow-editor-step-name">{name}</span>
      {withMenu && (
        <button
          type="button"
          className={classes.btn}
          aria-label={text(actions.lang, "editor.actions", { step: name })}
          aria-haspopup="menu"
          aria-expanded={actions.menu === stepId}
          data-focus={`actions:${stepId}`}
          onClick={() => actions.openMenu(actions.menu === stepId ? null : stepId)}
        >
          ⋯
        </button>
      )}
      {withMenu && actions.menu === stepId && <StepMenu id={stepId} trigger={trigger} />}
      {trigger && !actions.readOnly && actions.hasForm(stepId) && (
        <button
          type="button"
          className={classes.btn}
          aria-label={text(actions.lang, "editor.previewOf", { step: name })}
          data-focus={`preview:${stepId}`}
          onClick={() => actions.preview(stepId)}
        >
          {text(actions.lang, "editor.formPreview")}
        </button>
      )}
      {problems > 0 && (
        <p className="flow-editor-step-problem">
          <Icon name="warning" />
          {problems === 1 ? text(actions.lang, "editor.problemOne") : text(actions.lang, "editor.problemMany", { n: String(problems) })}
        </p>
      )}
      {note !== "" && <p className="flow-editor-note">{note}</p>}
      {handles && <Handle type="source" position={Position.Bottom} isConnectable={false} />}
    </div>
  );
}

function StepNode({ data }: NodeProps<Node<StepData>>): ReactElement {
  return <StepBody stepId={data.stepId} trigger={data.trigger} handles />;
}

function kindOf(event: DragEvent<HTMLElement>): ["block" | "step", string] | null {
  const types = [...event.dataTransfer.types];
  if (types.includes(STEP_TYPE)) {
    return ["step", STEP_TYPE];
  }
  if (types.includes(BLOCK_TYPE)) {
    return ["block", BLOCK_TYPE];
  }
  return null;
}

/**
 * The button of an insert point, or null when the point offers nothing now. On
 * the canvas it shows "+" and carries its name as label; in the outline it
 * shows its name.
 */
export function PointButton({ point, compact }: PointData & { readonly compact: boolean }): ReactElement | null {
  const actions = useActions();
  const name = actions.pointLabel(point);
  if (name === null) {
    return null;
  }
  const over = (event: DragEvent<HTMLButtonElement>) => {
    if (kindOf(event) !== null) {
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
    }
  };
  const drop = (event: DragEvent<HTMLButtonElement>) => {
    const kind = kindOf(event);
    if (kind !== null) {
      event.preventDefault();
      actions.drop(point, kind[0], event.dataTransfer.getData(kind[1]));
    }
  };
  return (
    <button
      type="button"
      className={`${classes.btn} nodrag nopan ${compact ? "flow-editor-point" : "flow-editor-outline-point"}`}
      {...(compact ? { "aria-label": name, title: name } : {})}
      data-focus={`point:${point.list}:${point.index}`}
      onClick={() => actions.activate(point)}
      onDragOver={over}
      onDrop={drop}
    >
      {compact ? "+" : name}
    </button>
  );
}

function PointNode({ data }: NodeProps<Node<PointData>>): ReactElement {
  const actions = useActions();
  if (actions.pointLabel(data.point) === null) {
    return <span aria-hidden="true" />;
  }
  return (
    <>
      <Handle type="target" position={Position.Top} isConnectable={false} />
      <PointButton point={data.point} compact />
      <Handle type="source" position={Position.Bottom} isConnectable={false} />
    </>
  );
}

/** Gives the steps and insert points of a view the editor's actions. */
export function EditorActions({ value, children }: { readonly value: CanvasActions; readonly children: ReactNode }) {
  return <Actions.Provider value={value}>{children}</Actions.Provider>;
}

const NODE_TYPES = { step: StepNode, point: PointNode };

export function Canvas({ definition, actions }: { readonly definition: Definition; readonly actions: CanvasActions }) {
  const { nodes, edges } = useMemo(() => {
    const computed = layout(definition);
    const flowNodes: Node[] = computed.nodes.map((n) => ({
      id: n.key,
      type: n.kind === "insert" ? "point" : "step",
      position: { x: n.x, y: n.y },
      width: n.width,
      height: n.height,
      draggable: false,
      selectable: false,
      connectable: false,
      focusable: false,
      // The buttons inside take the pointer although the node itself is inert.
      style: { pointerEvents: "all" },
      // A step with its menu open lies above the nodes drawn after it, so the
      // menu is never covered by the next step (FLO-13-A3).
      zIndex: n.kind !== "insert" && n.stepId === actions.menu ? 1 : 0,
      data: n.kind === "insert" ? { point: n.point } : { stepId: n.stepId, trigger: n.kind === "trigger" },
    }));
    const flowEdges: Edge[] = computed.edges.map((e) => ({
      id: e.key,
      source: e.from,
      target: e.to,
      type: "smoothstep",
      focusable: false,
      selectable: false,
    }));
    return { nodes: flowNodes, edges: flowEdges };
  }, [definition, actions.menu]);
  return (
    <Actions.Provider value={actions}>
      <section className="flow-editor-canvas" aria-label={text(actions.lang, "editor.canvas")}>
        <ReactFlow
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
          minZoom={0.25}
          maxZoom={1.5}
        />
      </section>
    </Actions.Provider>
  );
}
