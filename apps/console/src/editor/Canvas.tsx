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
  type RefObject,
  type KeyboardEvent,
  type MouseEvent,
  type ReactElement,
  type ReactNode,
} from "react";
import {
  Background,
  BackgroundVariant,
  BaseEdge,
  Controls,
  Handle,
  MiniMap,
  Position,
  ReactFlow,
  ReactFlowProvider,
  type Edge,
  type EdgeProps,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import { classes, type Language } from "@papaia/kit";
import { text } from "../i18n";
import { layout, type LaneName } from "./layout";
import { readCondition, subjectName } from "./branch";
import { Icon } from "./Icon";
import { useRefit } from "./refit";
import { TRIGGERS, type Definition, type InsertPoint } from "./structure";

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
  /** Removes a step, or the trigger after asking when that loses something. */
  readonly remove: (id: string) => void;
  readonly configure: (id: string) => void;
  /** Opens the block choice that puts another trigger in this trigger's place. */
  readonly replaceTrigger?: (id: string) => void;
  /** A block dropped on the trigger's card: a trigger block replaces it. */
  readonly dropOnTrigger?: (id: string, type: string) => void;
  /** The step whose settings are open, kept in view. */
  readonly selected?: string | null;
  /** Whether the trigger is a built-in form, which has a preview (FLO-10-A1). */
  readonly hasForm: (id: string) => boolean;
  readonly preview: (id: string) => void;
  /** Number of problems the check found in the step. */
  readonly problems: (id: string) => number;
  /** Group, symbol and block name of a step, for its colour and its second line. */
  readonly look?: (id: string) => StepLook;
  /** What the shown test run did at the step, or null without a test run. */
  readonly trial?: (id: string) => TrialMark | null;
  /** Opens the step: its settings, or its result while a test run is shown. */
  readonly open?: (id: string) => void;
}

export interface StepLook {
  readonly group: string;
  readonly symbol: string;
  readonly block: string;
  /** The block works with the papaia platform. */
  readonly platform?: boolean;
  /** The workflow a subflow step runs, with its title when the library knows it. */
  readonly calls?: { readonly workflow: string; readonly title: string; readonly status?: string };
}

/** The state of a step in the test run shown on the canvas. */
export type TrialState = "succeeded" | "would_send" | "no_sample" | "failed" | "not_reached" | "waiting";

export interface TrialMark {
  readonly state: TrialState;
  readonly label: string;
  /** The step the replay stands at, or the one whose result is open. */
  readonly current: boolean;
}

const TRIAL_SYMBOL: Readonly<Record<TrialState, string>> = {
  succeeded: "circle-check",
  would_send: "info",
  no_sample: "clock",
  failed: "circle-x",
  not_reached: "clock",
  waiting: "loader",
};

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

/**
 * The menu of a step. A trigger has its settings, its replacement, a note and
 * its removal; it is not moved, as it always stands at the start (ADR 0211).
 */
function StepMenu({ id, trigger }: { readonly id: string; readonly trigger: boolean }): ReactElement {
  const actions = useActions();
  const first = useRef<HTMLButtonElement>(null);
  useEffect(() => first.current?.focus(), []);
  const t = (key: "editor.move" | "editor.note" | "editor.delete" | "editor.configure" | "editor.replaceTrigger" | "editor.removeTrigger") => text(actions.lang, key);
  const calls = actions.look?.(id).calls;
  return (
    <div className="flow-editor-menu nodrag nopan" role="menu" aria-label={text(actions.lang, "editor.actions", { step: actions.label(id) })} onKeyDown={arrowKeys}>
      {trigger && (
        <>
          <button ref={first} type="button" role="menuitem" className={classes.btn} onClick={() => actions.configure(id)}>
            {t("editor.configure")}
          </button>
          {actions.replaceTrigger !== undefined && (
            <button type="button" role="menuitem" className={classes.btn} onClick={() => actions.replaceTrigger?.(id)}>
              {t("editor.replaceTrigger")}
            </button>
          )}
          <button type="button" role="menuitem" className={classes.btn} onClick={() => actions.startNote(id)}>
            {t("editor.note")}
          </button>
          <button type="button" role="menuitem" className={classes.btn} onClick={() => actions.remove(id)}>
            {t("editor.removeTrigger")}
          </button>
        </>
      )}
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
      {!trigger && (
        <button type="button" role="menuitem" className={classes.btn} onClick={() => actions.configure(id)}>
          {t("editor.configure")}
        </button>
      )}
      {calls !== undefined && (
        <a role="menuitem" className={classes.btn} href={`/workflows/${encodeURIComponent(calls.workflow)}/edit`}>
          {text(actions.lang, "editor.openSubflow", { title: calls.title })}
        </a>
      )}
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
  const look = actions.look?.(stepId);
  const mark = actions.trial?.(stepId) ?? null;
  const editable = !actions.readOnly && !trigger && mark === null;
  const withMenu = !actions.readOnly;
  const start = (event: DragEvent<HTMLDivElement>) => {
    event.dataTransfer.setData(STEP_TYPE, stepId);
    event.dataTransfer.effectAllowed = "move";
  };
  // A block dragged from the palette onto the trigger's card replaces the
  // trigger; whether it is a trigger is known only at the drop.
  const replaceable = trigger && !actions.readOnly && mark === null && actions.dropOnTrigger !== undefined;
  const over = (event: DragEvent<HTMLDivElement>) => {
    if ([...event.dataTransfer.types].includes(BLOCK_TYPE)) {
      event.preventDefault();
      event.dataTransfer.dropEffect = "copy";
    }
  };
  const dropped = (event: DragEvent<HTMLDivElement>) => {
    const type = event.dataTransfer.getData(BLOCK_TYPE);
    if (type !== "") {
      event.preventDefault();
      actions.dropOnTrigger?.(stepId, type);
    }
  };
  // A click on the card opens it; the menu stays the way for the keyboard.
  const open = (event: MouseEvent<HTMLDivElement>) => {
    if (actions.open !== undefined && !(event.target as HTMLElement).closest("button, [role=menu]")) {
      actions.open(stepId);
    }
  };
  // A subflow runs only a workflow that is active; the card says so before the review does.
  const unreleased = look?.calls?.status !== undefined && look.calls.status !== "active";
  const second =
    look?.calls !== undefined
      ? text(actions.lang, "editor.calls", { title: look.calls.title })
      : look !== undefined && look.block !== name
        ? look.block
        : null;
  return (
    <div
      className="flow-editor-step nodrag nopan"
      data-group={look?.group}
      data-trigger={trigger ? "" : undefined}
      data-trial={mark?.state}
      data-current={mark?.current ? "" : undefined}
      data-selected={actions.selected === stepId ? "" : undefined}
      data-problem={problems > 0 ? "" : undefined}
      draggable={editable}
      onDragStart={editable ? start : undefined}
      onDragOver={replaceable ? over : undefined}
      onDrop={replaceable ? dropped : undefined}
      onClick={open}
    >
      {handles && <Handle type="target" position={Position.Top} isConnectable={false} />}
      {trigger && <span className="flow-editor-step-start">{text(actions.lang, "editor.start")}</span>}
      {look !== undefined && (
        <span className="flow-editor-step-symbol">
          <Icon name={look.symbol} />
        </span>
      )}
      <span className="flow-editor-step-text">
        <span className="flow-editor-step-name" title={name}>
          {name}
        </span>
        {problems > 0 ? (
          <span className="flow-editor-step-problem">
            <Icon name="warning" size="sm" />
            {problems === 1 ? text(actions.lang, "editor.problemOne") : text(actions.lang, "editor.problemMany", { n: String(problems) })}
          </span>
        ) : unreleased ? (
          <span className="flow-editor-step-problem" data-tone="warning" title={text(actions.lang, "editor.subflowUnreleasedHint")}>
            <Icon name="warning" size="sm" />
            <span className="flow-editor-step-clip">{text(actions.lang, "editor.callsUnreleased", { title: look?.calls?.title ?? "" })}</span>
          </span>
        ) : (
          (second !== null || look?.platform === true) && (
            <span className="flow-editor-step-kind">
              {look?.platform === true && <span className="flow-editor-step-platform" title={text(actions.lang, "editor.platformHint")}>{text(actions.lang, "editor.platform")}</span>}
              {second}
            </span>
          )
        )}
      </span>
      {mark !== null && (
        <span className="flow-editor-step-trial">
          <Icon name={TRIAL_SYMBOL[mark.state]} size="sm" spin={mark.state === "waiting"} />
          {mark.label}
        </span>
      )}
      {withMenu && (
        <button
          type="button"
          className={`${classes.btn} flow-editor-step-more`}
          data-pk-variant="ghost"
          aria-label={text(actions.lang, "editor.actions", { step: name })}
          aria-haspopup="menu"
          aria-expanded={actions.menu === stepId}
          data-focus={`actions:${stepId}`}
          onClick={() => actions.openMenu(actions.menu === stepId ? null : stepId)}
        >
          <Icon name="ellipsis" />
        </button>
      )}
      {withMenu && actions.menu === stepId && <StepMenu id={stepId} trigger={trigger} />}
      {trigger && !actions.readOnly && actions.hasForm(stepId) && (
        <button
          type="button"
          className={`${classes.btn} flow-editor-step-preview`}
          data-pk-variant="ghost"
          aria-label={text(actions.lang, "editor.previewOf", { step: name })}
          data-focus={`preview:${stepId}`}
          onClick={() => actions.preview(stepId)}
        >
          <Icon name="eye" size="sm" />
          {text(actions.lang, "editor.formPreview")}
        </button>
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
  // Without an insert point (read only, a test run shown) the joint stays, so
  // the line through it is still drawn.
  const name = actions.pointLabel(data.point);
  const open = name !== null;
  return (
    <>
      <Handle type="target" position={Position.Top} isConnectable={false} />
      {open ? <PointButton point={data.point} compact /> : <span className="flow-editor-joint" aria-hidden="true" />}
      {/* The trigger's point is the first thing of an empty canvas: its name stands beside it. */}
      {open && data.point.list === TRIGGERS && (
        <span className="flow-editor-point-name" aria-hidden="true">
          {name}
        </span>
      )}
      <Handle type="source" position={Position.Bottom} isConnectable={false} />
    </>
  );
}

/** Gives the steps and insert points of a view the editor's actions. */
export function EditorActions({ value, children }: { readonly value: CanvasActions; readonly children: ReactNode }) {
  return <Actions.Provider value={value}>{children}</Actions.Provider>;
}

/** The words of a lane's name. */
function laneText(lang: Language, name: LaneName): string {
  switch (name.kind) {
    case "case": {
      // A condition the form can read is named by it: "Entscheidung ist gleich genehmigt",
      // any other value in quotes, so a raw value never reads as a word.
      const condition = readCondition(name.when);
      if (condition === null) {
        return text(lang, "editor.lane.case", { n: String(name.n) });
      }
      const decision = /^steps(?:\.[^.[]+|\['[^']+'\])\.output\.decision$/.test(condition.subject);
      const subject = decision ? text(lang, "branch.decisionShort") : subjectName(condition.subject);
      const known = decision && (condition.value === "approve" || condition.value === "reject");
      const value = condition.value === "" ? "" : known ? text(lang, `branch.decisionValue.${condition.value as "approve" | "reject"}`) : text(lang, "branch.quoted", { value: condition.value });
      return text(lang, "editor.lane.when", {
        subject,
        comparison: text(lang, `branch.op.${condition.comparison}`),
        value,
      }).trim();
    }
    case "branch":
      return text(lang, "editor.lane.branch", { n: String(name.n) });
    default:
      return text(lang, `editor.lane.${name.kind}`);
  }
}

/** A frame behind the steps of one lane: a branch, a loop's body, an error path. */
function FrameNode({ data }: NodeProps): ReactElement {
  const lang = useContext(Actions)?.lang ?? "de";
  const name = (data as { name: LaneName }).name;
  return (
    <div className="flow-editor-lane" data-lane={name.kind}>
      <span className="flow-editor-lane-name" title={name.kind === "case" && name.when !== "" ? name.when : undefined}>
        {laneText(lang, name)}
      </span>
    </div>
  );
}

/** Radius of the corners of an edge. */
const BEND = 8;

/**
 * An edge of the computed layout: straight down, or down, across and down.
 * Out of a step it turns right below the step (its lanes fan out); into a
 * joining point it turns right above that point (the lanes come together).
 */
function LaneEdge({ id, source, sourceX, sourceY, targetX, targetY }: EdgeProps): ReactElement {
  if (Math.abs(sourceX - targetX) < 1) {
    return <BaseEdge id={id} path={`M ${sourceX} ${sourceY} L ${targetX} ${targetY}`} />;
  }
  const fan = !source.startsWith("insert:");
  const turn = fan ? sourceY + Math.min(8, (targetY - sourceY) / 2) : targetY - Math.min(8, (targetY - sourceY) / 2);
  const r = Math.min(BEND, Math.abs(targetX - sourceX) / 2, Math.abs(turn - sourceY), Math.abs(targetY - turn));
  const dir = targetX > sourceX ? 1 : -1;
  const path = [
    `M ${sourceX} ${sourceY}`,
    `L ${sourceX} ${turn - r}`,
    `Q ${sourceX} ${turn} ${sourceX + dir * r} ${turn}`,
    `L ${targetX - dir * r} ${turn}`,
    `Q ${targetX} ${turn} ${targetX} ${turn + r}`,
    `L ${targetX} ${targetY}`,
  ].join(" ");
  return <BaseEdge id={id} path={path} />;
}

const NODE_TYPES = { step: StepNode, point: PointNode, frame: FrameNode };
const EDGE_TYPES = { lane: LaneEdge };

/** The overview map shows from this many nodes (steps and insert points) on. */
const MAP_FROM = 24;

/** Steps are never drawn below 85 % so names and states stay readable. */
const FIT = { padding: 0.15, maxZoom: 1.15, minZoom: 0.85 } as const;

export function Canvas({ definition, actions }: { readonly definition: Definition; readonly actions: CanvasActions }) {
  const { box, onInit, reveal } = useRefit<HTMLElement>(FIT);
  const { nodes, edges } = useMemo(() => {
    const computed = layout(definition);
    // The frames of the lanes lie behind the steps and take no pointer.
    const frameNodes: Node[] = computed.frames.map((f) => ({
      id: f.key,
      type: "frame",
      position: { x: f.x, y: f.y },
      width: f.width,
      height: f.height,
      draggable: false,
      selectable: false,
      connectable: false,
      focusable: false,
      zIndex: -1,
      style: { pointerEvents: "none" },
      data: { name: f.name },
    }));
    const stepNodes: Node[] = computed.nodes.map((n) => ({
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
    const passed = (key: string): boolean => {
      const node = computed.nodes.find((n) => n.key === key);
      const state = node?.stepId === undefined ? undefined : actions.trial?.(node.stepId)?.state;
      return state === "succeeded" || state === "would_send";
    };
    // An edge out of a step the test run passed is drawn as the way it took;
    // an edge out of an insert point follows the edge into that point.
    const into = new Map(computed.edges.map((e) => [e.to, e.from]));
    const flowEdges: Edge[] = computed.edges.map((e) => {
      const from = e.from.startsWith("insert:") ? (into.get(e.from) ?? e.from) : e.from;
      return {
        id: e.key,
        source: e.from,
        target: e.to,
        type: "lane",
        focusable: false,
        selectable: false,
        ...(passed(from) ? { className: "flow-edge-passed" } : {}),
      };
    });
    return { nodes: [...frameNodes, ...stepNodes], edges: flowEdges };
  }, [definition, actions]);
  // The step a test run's list or replay stands at is moved into view, never shrunk.
  const current =
    nodes.map((n) => (n.data as { stepId?: string }).stepId).find((id) => id !== undefined && actions.trial?.(id)?.current === true) ?? null;

  const selected = actions.selected ?? null;
  useEffect(() => {
    if (current === null && selected === null) {
      return undefined;
    }
    const frame = requestAnimationFrame(reveal);
    return () => cancelAnimationFrame(frame);
  }, [current, selected, reveal]);
  return (
    <Actions.Provider value={actions}>
      <ReactFlowProvider>
      <section className="flow-editor-canvas" aria-label={text(actions.lang, "editor.canvas")}>
        {/* The zoom buttons have a strip of their own and never lie over a step. */}
        <div className="flow-editor-zoom">
          <Controls showInteractive={false} position="bottom-left" aria-label={text(actions.lang, "editor.view")} />
        </div>
        <div ref={box as RefObject<HTMLDivElement>} className="flow-editor-flow">
        <ReactFlow
          onInit={onInit}
          nodes={nodes}
          edges={edges}
          nodeTypes={NODE_TYPES}
          edgeTypes={EDGE_TYPES}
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
          minZoom={0.25}
          maxZoom={1.5}
          panOnScroll
          proOptions={{ hideAttribution: true }}
        >
          <Background variant={BackgroundVariant.Dots} gap={20} size={1.5} />
          {nodes.filter((n) => n.type !== "frame").length > MAP_FROM && (
            <MiniMap position="top-right" pannable zoomable ariaLabel={text(actions.lang, "editor.map")} nodeBorderRadius={6} />
          )}
        </ReactFlow>
        </div>
      </section>
      </ReactFlowProvider>
    </Actions.Provider>
  );
}
