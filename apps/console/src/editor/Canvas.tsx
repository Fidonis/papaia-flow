// The canvas of the editor (FL-04, oberflaeche 6.1 no. 3, 4, 9): React Flow
// draws the computed layout (ADR 0003). Nodes cannot be dragged to a position,
// connected or selected; the person edits only at insert points, by keyboard,
// by menu, or by dropping a block or a step on an insert point. The end of an
// if/else lane is dropped on a later insert point or on the end of the main
// line; its menu offers the same. A drop anywhere else changes nothing, so the
// step returns to its place.

import "@xyflow/react/dist/base.css";
import "./canvas.css";
import "./bigFlows.css";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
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
  type NodeHandle,
  type NodeProps,
} from "@xyflow/react";
import { classes, type Language } from "@papaia/kit";
import { text } from "../i18n";
import { layout, type LaneName, type LayoutNode } from "./layout";
import { conditionShort, conditionWords, laneText, type SubjectLabel } from "./lanes";
import { Icon } from "./Icon";
import { useRefit } from "./refit";
import { MAIN, TRIGGERS, type Definition, type InsertPoint } from "./structure";

/** Drag data of a catalog block (its type) and of a step on the canvas (its id). */
export const BLOCK_TYPE = "application/x-papaia-flow-block";
export const STEP_TYPE = "application/x-papaia-flow-step";
/** Drag data of the end of an if/else lane (the lane's list). */
export const LANE_END_TYPE = "application/x-papaia-flow-lane-end";

/** What the menu at the end of an if/else lane offers. */
export interface LaneChoice {
  readonly key: string;
  readonly label: string;
  readonly choose: () => void;
}

/** The end of an if/else lane: where it goes on, by drag and drop or by its menu. */
export interface LaneEndActions {
  /** "Zweig „Sonst“", the lane's name in a sentence. */
  readonly name: (list: string) => string;
  /** The choices of its menu, and a sentence when it cannot rejoin later. */
  readonly choices: (list: string) => { readonly choices: readonly LaneChoice[]; readonly note: string | null };
  /** The lane being dragged, or null. */
  readonly dragging: string | null;
  readonly drag: (list: string | null) => void;
  /** The name of an insert point as a place to rejoin for the dragged lane, or null. */
  readonly rejoinLabel: (point: InsertPoint) => string | null;
  /** The dragged lane dropped on an insert point or an end. */
  readonly dropRejoin: (list: string, point: InsertPoint) => void;
  readonly dropEnd: (list: string, outcome: "succeeded" | "failed") => void;
  /** Whether the dragged lane may end the run (not inside a batch, an end block is offered). */
  readonly canEnd: (list: string) => boolean;
  /** The lane whose menu is open. */
  readonly menu: string | null;
  readonly openMenu: (list: string | null) => void;
}

export interface CanvasActions {
  readonly lang: Language;
  /** The name of a value a condition reads, e.g. the label of a trigger field. */
  readonly subjectLabel?: SubjectLabel;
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
  /** The open hints of a step: findings that do not block (warnings). */
  readonly hints?: (id: string) => number;
  /** Group, symbol and block name of a step, for its colour and its second line. */
  readonly look?: (id: string) => StepLook;
  /** What the shown test run did at the step, or null without a test run. */
  readonly trial?: (id: string) => TrialMark | null;
  /** Opens the step: its settings, or its result while a test run is shown. */
  readonly open?: (id: string) => void;
  /** Whether no run reaches the step, as a step before it ends the run. */
  readonly unreachable?: (id: string) => boolean;
  /** Puts the step into an error path ("Bei Fehler absichern …"). */
  readonly guard?: (id: string) => void;
  /** Takes the steps of an error path out again ("Absicherung aufheben"). */
  readonly unguard?: (id: string) => void;
  /** Starts a test run that stops after the step ("Bis hier testen"). */
  readonly testUntil?: (id: string) => void;
  /** Whether a test run can stop after the step. */
  readonly stops?: (id: string) => boolean;
  /** Lanes folded to one line (folds.ts): which are, and folding or unfolding one. */
  readonly folds?: { readonly folded: ReadonlySet<string>; readonly toggle: (key: string) => void };
  /** A test run is shown: the canvas is read-only, yet the menu of a step
   * offers its settings (which close the test run) and "Bis hier testen". */
  readonly trialMenu?: boolean;
  /** The ends of if/else lanes. */
  readonly lanes?: LaneEndActions;
}

export interface StepLook {
  readonly group: string;
  readonly symbol: string;
  readonly block: string;
  /** The block works with the papaia platform. */
  readonly platform?: boolean;
  /** The workflow a subflow step runs, with its title when the library knows it. */
  readonly calls?: { readonly workflow: string; readonly title: string; readonly status?: string };
  /** The block's type, e.g. `try@1`. */
  readonly type?: string;
  /** The step is guarded against its failure (a try step, the step in one, or on_error: continue). */
  readonly guarded?: boolean;
  /** What its guard does, as the second line of the card ("Abgesichert: weiter bei Fehler"). */
  readonly note?: string;
  /** The rule of a schedule trigger in one line ("Werktags um 08:00 Uhr (Europe/Berlin)"). */
  readonly rule?: string;
  /** An end (end@1): its outcome, its message and its condition ("" without one). */
  readonly end?: { readonly outcome: string; readonly message: string; readonly when?: string };
}

/** The symbol of an end by its outcome. */
const END_SYMBOL: Readonly<Record<string, string>> = { succeeded: "circle-check", skipped: "info", failed: "circle-x" };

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
/** `alone`: the only point of an empty main list, named beside its "+" like the trigger's. */
type PointData = { readonly point: InsertPoint; readonly join?: boolean; readonly alone?: boolean };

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
  const t = (key: "editor.move" | "editor.note" | "editor.delete" | "editor.configure" | "editor.replaceTrigger" | "editor.removeTrigger" | "editor.guard" | "editor.unguard") => text(actions.lang, key);
  const look = actions.look?.(id);
  const calls = look?.calls;
  const guarded = look?.guarded === true;
  const guards = !trigger && look?.end === undefined && (guarded ? actions.unguard : actions.guard) !== undefined;
  return (
    <div className="flow-editor-menu nodrag nopan" role="menu" aria-label={text(actions.lang, "editor.actions", { step: actions.label(id) })} onKeyDown={arrowKeys}>
      {actions.readOnly ? (
        <>
          <button ref={first} type="button" role="menuitem" className={classes.btn} onClick={() => actions.configure(id)}>
            {t("editor.configure")}
          </button>
          {!trigger && actions.testUntil !== undefined && actions.stops?.(id) === true && (
            <button type="button" role="menuitem" className={classes.btn} onClick={() => actions.testUntil?.(id)}>
              {text(actions.lang, "editor.testUntil")}
            </button>
          )}
        </>
      ) : (
      <>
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
      {guards && (
        <button type="button" role="menuitem" className={classes.btn} onClick={() => (guarded ? actions.unguard?.(id) : actions.guard?.(id))}>
          {t(guarded ? "editor.unguard" : "editor.guard")}
        </button>
      )}
      {!trigger && actions.testUntil !== undefined && actions.stops?.(id) === true && (
        <button type="button" role="menuitem" className={classes.btn} onClick={() => actions.testUntil?.(id)}>
          {text(actions.lang, "editor.testUntil")}
        </button>
      )}
      {calls !== undefined && (
        <a role="menuitem" className={classes.btn} href={`/workflows/${encodeURIComponent(calls.workflow)}/edit`}>
          {text(actions.lang, "editor.openSubflow", { title: calls.title })}
        </a>
      )}
      </>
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
  const hints = actions.hints?.(stepId) ?? 0;
  const look = actions.look?.(stepId);
  const mark = actions.trial?.(stepId) ?? null;
  const editable = !actions.readOnly && !trigger && mark === null;
  const withMenu = !actions.readOnly || actions.trialMenu === true;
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
  const end = look?.end;
  const unreachable = !trigger && actions.unreachable?.(stepId) === true;
  // An end says how the run ends, a step after it that no run gets there.
  const endsText =
    end === undefined ? null : text(actions.lang, end.outcome === "failed" ? "editor.end.failed" : end.outcome === "skipped" ? "editor.end.skipped" : "editor.end.succeeded");
  // An end with a condition ends the run only when it holds; else the run goes on.
  const endWhen = end?.when ?? "";
  const endsFully = endsText === null ? null : endWhen === "" ? endsText : text(actions.lang, "editor.endWhen", { end: endsText, condition: conditionShort(actions.lang, endWhen, actions.subjectLabel) });
  const second =
    unreachable
      ? text(actions.lang, "editor.unreachable")
      : endsFully !== null
        ? end?.outcome === "failed" && end.message !== "" ? `${endsFully}: ${end.message}` : endsFully
        : look?.calls !== undefined
          ? text(actions.lang, "editor.calls", { title: look.calls.title })
          : look?.rule !== undefined
            ? look.rule
          : look?.note !== undefined
            ? look.note
            : look !== undefined && look.block !== name
              ? look.block
              : null;
  // The note is the visible second line unless a finding or a hint takes it.
  const noteShown = look?.note !== undefined && second === look.note && problems === 0 && hints === 0 && !unreleased;
  return (
    <div
      className="flow-editor-step nodrag nopan"
      data-group={look?.group}
      data-trigger={trigger ? "" : undefined}
      data-trial={mark?.state}
      data-current={mark?.current ? "" : undefined}
      data-selected={actions.selected === stepId ? "" : undefined}
      data-problem={problems > 0 ? "" : undefined}
      data-end={end === undefined ? undefined : (["succeeded", "skipped", "failed"].includes(end.outcome) ? end.outcome : "open")}
      data-end-when={endWhen === "" ? undefined : ""}
      data-unreachable={unreachable ? "" : undefined}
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
          <Icon name={end === undefined ? look.symbol : (END_SYMBOL[end.outcome] ?? look.symbol)} />
        </span>
      )}
      <span className="flow-editor-step-text">
        <span className="flow-editor-step-head">
          <span className="flow-editor-step-name" title={name}>
            {name}
          </span>
          {/* Beside the name, never cut off by it, and visible also when a finding takes the next line. */}
          {look?.note !== undefined && (
            <span className="flow-editor-step-guard" title={look.note} data-guard="">
              <Icon name="shield-check" size="sm" />
              {/* Read out once: here only while a finding takes the line that says it. */}
              {!noteShown && <span className={classes.srOnly}>{look.note}</span>}
            </span>
          )}
        </span>
        {problems > 0 ? (
          <span className="flow-editor-step-problem">
            <Icon name="warning" size="sm" />
            {problems === 1 ? text(actions.lang, "editor.problemOne") : text(actions.lang, "editor.problemMany", { n: String(problems) })}
          </span>
        ) : hints > 0 ? (
          <span className="flow-editor-step-problem" data-tone="warning">
            <Icon name="warning" size="sm" />
            {hints === 1 ? text(actions.lang, "editor.hintOne") : text(actions.lang, "editor.hintMany", { n: String(hints) })}
          </span>
        ) : unreleased ? (
          <span className="flow-editor-step-problem" data-tone="warning" title={text(actions.lang, "editor.subflowUnreleasedHint")}>
            <Icon name="warning" size="sm" />
            <span className="flow-editor-step-clip">{text(actions.lang, "editor.callsUnreleased", { title: look?.calls?.title ?? "" })}</span>
          </span>
        ) : (
          (second !== null || look?.platform === true) && (
            <span className="flow-editor-step-kind" title={second ?? undefined}>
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
      {handles && (end === undefined || endWhen !== "") && <Handle type="source" position={Position.Bottom} isConnectable={false} />}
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
  const lanes = actions.lanes;
  // While the end of a lane is dragged, the places where it may rejoin are marked.
  const rejoin = lanes?.dragging == null ? null : lanes.rejoinLabel(point);
  const laneEnd = (event: DragEvent<HTMLButtonElement>) => [...event.dataTransfer.types].includes(LANE_END_TYPE);
  const over = (event: DragEvent<HTMLButtonElement>) => {
    if (laneEnd(event)) {
      if (lanes !== undefined && (lanes.dragging === null || rejoin !== null)) {
        event.preventDefault();
        event.dataTransfer.dropEffect = "move";
      }
      return;
    }
    if (kindOf(event) !== null) {
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
    }
  };
  const drop = (event: DragEvent<HTMLButtonElement>) => {
    if (laneEnd(event)) {
      event.preventDefault();
      lanes?.dropRejoin(event.dataTransfer.getData(LANE_END_TYPE), point);
      lanes?.drag(null);
      return;
    }
    const kind = kindOf(event);
    if (kind !== null) {
      event.preventDefault();
      actions.drop(point, kind[0], event.dataTransfer.getData(kind[1]));
    }
  };
  const shown = rejoin ?? name;
  return (
    <button
      type="button"
      className={`${classes.btn} nodrag nopan ${compact ? "flow-editor-point" : "flow-editor-outline-point"}`}
      data-rejoin={rejoin === null ? undefined : ""}
      {...(compact ? { "aria-label": shown, title: shown } : {})}
      data-focus={`point:${point.list}:${point.index}`}
      onClick={() => actions.activate(point)}
      onDragOver={over}
      onDrop={drop}
    >
      {compact ? "+" : shown}
    </button>
  );
}

/**
 * The end of an if/else lane: a handle that is dragged to where the lane goes
 * on (a later insert point of the branch's list, or an end), and a button with
 * the same choices as a menu for the keyboard (ADR 0154).
 */
export function LaneEndButton({ list, compact }: { readonly list: string; readonly compact: boolean }): ReactElement | null {
  const actions = useActions();
  const lanes = actions.lanes;
  const first = useRef<HTMLDivElement>(null);
  const open = lanes?.menu === list;
  // Without room below the menu inside the canvas it opens upward.
  const [up, setUp] = useState(false);
  useEffect(() => {
    if (!open) {
      setUp(false);
      return;
    }
    const menu = first.current;
    const box = menu?.closest(".flow-editor-canvas")?.getBoundingClientRect();
    const at = menu?.getBoundingClientRect();
    if (box !== undefined && at !== undefined && at.bottom > box.bottom && at.top - at.height - (menu?.parentElement?.getBoundingClientRect().height ?? 0) >= box.top) {
      setUp(true);
    }
    menu?.querySelector<HTMLButtonElement>("button")?.focus();
  }, [open]);
  if (lanes === undefined || actions.readOnly) {
    return null;
  }
  const name = lanes.name(list);
  const label = text(actions.lang, "editor.laneEnd", { lane: name });
  const start = (event: DragEvent<HTMLButtonElement>) => {
    event.dataTransfer.setData(LANE_END_TYPE, list);
    event.dataTransfer.effectAllowed = "move";
    // The marks of the targets come after the drag has started: a change of
    // the page in the same turn would end the drag at once.
    setTimeout(() => lanes.drag(list), 0);
  };
  const { choices, note } = open ? lanes.choices(list) : { choices: [], note: null };
  return (
    <div className="flow-editor-lane-end nodrag nopan">
      <button
        type="button"
        className={`${classes.btn} flow-editor-lane-end-handle`}
        data-pk-variant="ghost"
        draggable
        aria-label={label}
        title={text(actions.lang, "editor.laneEndHint")}
        aria-haspopup="menu"
        aria-expanded={open}
        data-focus={`lane-end:${list}`}
        onDragStart={start}
        onDragEnd={() => lanes.drag(null)}
        onClick={() => lanes.openMenu(open ? null : list)}
      >
        <Icon name="arrow-right" size="sm" />
        {compact ? text(actions.lang, "editor.laneEndShort") : label}
      </button>
      {open && (
        <div ref={first} className="flow-editor-menu" role="menu" aria-label={label} data-up={up ? "" : undefined} onKeyDown={arrowKeys}>
          <p className="flow-editor-menu-note">{text(actions.lang, "editor.laneGoesOn")}</p>
          {choices.map((choice) => (
            <button key={choice.key} type="button" role="menuitem" className={classes.btn} onClick={choice.choose}>
              {choice.label}
            </button>
          ))}
          {note !== null && <p className="flow-editor-menu-note">{note}</p>}
        </div>
      )}
    </div>
  );
}

function LaneEndNode({ data }: NodeProps): ReactElement {
  const list = (data as { lane: string }).lane;
  return (
    <>
      <Handle type="target" position={Position.Top} isConnectable={false} />
      <LaneEndButton list={list} compact />
      <Handle type="source" position={Position.Bottom} isConnectable={false} />
    </>
  );
}

/** A place to drop the end of a lane that ends the run there. */
function EndTarget({ outcome }: { readonly outcome: "succeeded" | "failed" }): ReactElement | null {
  const actions = useActions();
  const lanes = actions.lanes;
  if (lanes === undefined || lanes.dragging === null || !lanes.canEnd(lanes.dragging)) {
    return null;
  }
  const over = (event: DragEvent<HTMLDivElement>) => {
    if ([...event.dataTransfer.types].includes(LANE_END_TYPE)) {
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
    }
  };
  const drop = (event: DragEvent<HTMLDivElement>) => {
    const list = event.dataTransfer.getData(LANE_END_TYPE);
    if (list !== "") {
      event.preventDefault();
      lanes.dropEnd(list, outcome);
      lanes.drag(null);
    }
  };
  return (
    <div className="flow-editor-end-target nodrag nopan" data-end={outcome} onDragOver={over} onDrop={drop}>
      {text(actions.lang, outcome === "failed" ? "editor.endHereFailed" : "editor.endHereSucceeded")}
    </div>
  );
}

/** The end of the main line: where every way ends that does not end before. */
function EndNode(): ReactElement {
  const actions = useActions();
  return (
    <>
      <Handle type="target" position={Position.Top} isConnectable={false} />
      <div className="flow-editor-end" data-end="succeeded">
        <Icon name="circle-check" size="sm" />
        {text(actions.lang, "editor.end.main")}
      </div>
      <div className="flow-editor-end-targets">
        <EndTarget outcome="succeeded" />
        <EndTarget outcome="failed" />
      </div>
    </>
  );
}

/** The way past a branch without "Sonst": when no case applies the run goes on. */
function BypassNode(): ReactElement {
  const actions = useActions();
  return (
    <>
      <Handle type="target" position={Position.Top} isConnectable={false} />
      <span className="flow-editor-bypass">{text(actions.lang, "editor.bypass")}</span>
      <Handle type="source" position={Position.Bottom} isConnectable={false} />
    </>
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
      {data.join === true && <span className="flow-editor-join" title={text(actions.lang, "editor.join")} aria-hidden="true" />}
      {open ? <PointButton point={data.point} compact /> : <span className="flow-editor-joint" aria-hidden="true" />}
      {/* The trigger's point is the first thing of an empty canvas, the
          point of an empty main list the next: their names stand beside them. */}
      {open && (data.point.list === TRIGGERS || data.alone === true) && (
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

/** A frame behind the steps of one lane: a branch, a loop's body, an error path. */
function FrameNode({ data }: NodeProps): ReactElement {
  const name = (data as { name: LaneName }).name;
  return <div className="flow-editor-lane" data-lane={name.kind} />;
}

/**
 * The name of a lane on the top edge of its frame. It is a node of its own
 * above the edges, so an edge into the lane passes behind it and never
 * through its words.
 */
function LaneNameNode({ data }: NodeProps): ReactElement {
  const actions = useContext(Actions);
  const lang = actions?.lang ?? "de";
  const name = (data as { name: LaneName }).name;
  const words = laneText(lang, name, actions?.subjectLabel);
  const full = name.kind === "case" && name.when !== "" && conditionWords(lang, name.when, actions?.subjectLabel) === null ? `${words}: ${name.when}` : words;
  // The name may be cut off on its frame: its full text is its accessible
  // name (a note carries one), the tooltip shows it to the pointer.
  const fold = (data as { fold?: { key: string; folded: boolean } }).fold;
  return (
    <div className="flow-editor-lane-label" data-lane={name.kind}>
      <span className="flow-editor-lane-name" role="note" aria-label={full} title={full}>
        {words}
      </span>
      {fold !== undefined && !fold.folded && actions?.folds !== undefined && (
        <button
          type="button"
          className={`${classes.btn} flow-editor-lane-fold nodrag nopan`}
          data-pk-variant="ghost"
          // The name's node takes no pointer; its button does.
          style={{ pointerEvents: "all" }}
          aria-expanded="true"
          aria-label={text(lang, "editor.foldLane", { lane: full })}
          title={text(lang, "editor.foldLane", { lane: full })}
          onClick={() => actions.folds?.toggle(fold.key)}
        >
          <Icon name="chevron-up" size="sm" />
        </button>
      )}
    </div>
  );
}

/** A folded lane: one line with its name, the number of its steps and their problems. */
function FoldedNode({ data }: NodeProps): ReactElement {
  const actions = useActions();
  const { fold, name, inner } = data as { fold: string; name: LaneName; inner: readonly string[] };
  const words = laneText(actions.lang, name, actions.subjectLabel);
  const problems = inner.reduce((n, id) => n + actions.problems(id), 0);
  const steps = text(actions.lang, inner.length === 1 ? "editor.foldedOne" : "editor.foldedMany", { n: String(inner.length) });
  return (
    <>
    <Handle type="target" position={Position.Top} isConnectable={false} />
    <button
      type="button"
      className={`${classes.btn} flow-editor-folded nodrag nopan`}
      data-problem={problems > 0 ? "" : undefined}
      aria-expanded="false"
      aria-label={text(actions.lang, "editor.unfoldLane", { lane: words, steps })}
      onClick={() => actions.folds?.toggle(fold)}
    >
      <Icon name="chevron-down" size="sm" />
      <span className="flow-editor-folded-name">{words}</span>
      <span className="flow-editor-folded-count">{steps}</span>
      {problems > 0 && (
        <span className="flow-editor-folded-problems">
          <Icon name="warning" size="sm" />
          {problems}
        </span>
      )}
    </button>
    <Handle type="source" position={Position.Bottom} isConnectable={false} />
    </>
  );
}

/** Radius of the corners of an edge. */
const BEND = 8;

/**
 * An edge of the computed layout: straight down, or down, across and down.
 * Out of a step it turns right below the step (its lanes fan out); into a
 * joining point it turns right above that point (the lanes come together).
 */
function LaneEdge({ id, source, sourceX, sourceY, targetX, targetY, data }: EdgeProps): ReactElement {
  const style = (data as { bypass?: boolean } | undefined)?.bypass === true ? { strokeDasharray: "6 4" } : undefined;
  if (Math.abs(sourceX - targetX) < 1) {
    return <BaseEdge id={id} path={`M ${sourceX} ${sourceY} L ${targetX} ${targetY}`} style={style} />;
  }
  // Out of a step the lanes fan out; into a point, a lane's end or the way past they come together.
  const fan = source.startsWith("step:") || source.startsWith("trigger:");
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
  return <BaseEdge id={id} path={path} style={style} />;
}

/**
 * Where the edges of a node meet it: the middle of its top and of its bottom
 * edge, as its <Handle>s are drawn. Given with the node, an edge does not
 * depend on the node being measured again: the nodes are built anew with
 * every change, and React Flow forgets the measured handles of a node object
 * it has not seen, while a node of the same size is not measured again; the
 * edges between such nodes were then not drawn at all.
 */
function handlesOf(n: LayoutNode): NodeHandle[] {
  const x = n.width / 2 - 0.5;
  const target: NodeHandle = { type: "target", position: Position.Top, x, y: 0, width: 1, height: 1 };
  return n.kind === "end" ? [target] : [target, { type: "source", position: Position.Bottom, x, y: n.height - 1, width: 1, height: 1 }];
}

const NODE_TYPES = { step: StepNode, point: PointNode, frame: FrameNode, laneName: LaneNameNode, end: EndNode, laneEnd: LaneEndNode, bypass: BypassNode, folded: FoldedNode };
const EDGE_TYPES = { lane: LaneEdge };

/** The overview map shows from this many nodes (steps and insert points) on. */
const MAP_FROM = 24;

/** Steps are never drawn below 85 % so names and states stay readable. */
const FIT = { padding: 0.15, maxZoom: 1.15, minZoom: 0.85 } as const;

/** The focus view's context: the open step and the steps before and after it (ADR 0213). */
export interface CanvasFocus {
  readonly id: string;
  readonly around: readonly string[];
}

export function Canvas({
  definition,
  actions,
  focus = null,
  dense = false,
}: {
  readonly definition: Definition;
  readonly actions: CanvasActions;
  readonly focus?: CanvasFocus | null;
  readonly dense?: boolean;
}) {
  const { box, onInit, reveal, refit, moved, moveStart, moveEnd, fitted, focusOn } = useRefit<HTMLElement>(FIT);
  const { nodes, edges } = useMemo(() => {
    const computed = layout(definition, dense, actions.folds?.folded);
    const spec = definition.spec as Record<string, unknown> | undefined;
    const mainEmpty = !Array.isArray(spec?.steps) || spec.steps.length === 0;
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
    const nameNodes: Node[] = computed.frames.map((f) => ({
      id: `name:${f.key}`,
      type: "laneName",
      position: { x: f.x, y: f.y },
      width: f.width,
      height: 1,
      draggable: false,
      selectable: false,
      connectable: false,
      focusable: false,
      zIndex: 1,
      style: { pointerEvents: "none" },
      data: { name: f.name, ...(f.fold === undefined ? {} : { fold: f.fold }) },
    }));
    const stepNodes: Node[] = computed.nodes.map((n) => ({
      id: n.key,
      type: n.kind === "insert" ? "point" : n.kind === "trigger" ? "step" : n.kind,
      position: { x: n.x, y: n.y },
      width: n.width,
      height: n.height,
      handles: handlesOf(n),
      draggable: false,
      selectable: false,
      connectable: false,
      focusable: false,
      // The buttons inside take the pointer although the node itself is inert.
      style: { pointerEvents: "all" },
      // A step with its menu open lies above the nodes drawn after it, so the
      // menu is never covered by the next step (FLO-13-A3).
      zIndex: (n.kind === "step" || n.kind === "trigger") && n.stepId === actions.menu ? 1 : n.kind === "laneEnd" && n.lane === actions.lanes?.menu ? 1 : 0,
      data:
        n.kind === "insert"
          ? { point: n.point, join: n.join === true, ...(n.point?.list === MAIN && mainEmpty ? { alone: true } : {}) }
          : n.kind === "laneEnd"
            ? { lane: n.lane }
            : n.kind === "folded"
              ? { fold: n.fold, name: n.name, inner: n.inner }
              : { stepId: n.stepId, trigger: n.kind === "trigger" },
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
        ...(e.variant === "bypass" ? { data: { bypass: true } } : {}),
        ...(passed(from) ? { className: "flow-edge-passed" } : {}),
      };
    });
    return { nodes: [...frameNodes, ...stepNodes, ...nameNodes], edges: flowEdges };
  }, [definition, actions, dense]);
  // The step a test run's list or replay stands at is moved into view, never shrunk.
  const current =
    nodes.map((n) => (n.data as { stepId?: string }).stepId).find((id) => id !== undefined && actions.trial?.(id)?.current === true) ?? null;

  // A change of the structure (a guard, a branch, a rejoin) can grow the
  // canvas past its box: the view fits again, after the new nodes are drawn.
  const shape = nodes.map((n) => n.id).join("|");
  const drawn = useRef("");
  useEffect(() => {
    if (drawn.current === "") {
      drawn.current = shape;
      return undefined;
    }
    if (drawn.current === shape) {
      return undefined;
    }
    drawn.current = shape;
    // Once the new nodes are drawn and measured, and once more when the
    // panels around the canvas have settled.
    const frame = requestAnimationFrame(() => requestAnimationFrame(refit));
    const later = setTimeout(refit, 250);
    return () => {
      cancelAnimationFrame(frame);
      clearTimeout(later);
    };
  }, [shape, refit]);

  // In the focus view the open step and its neighbours fill the column, at a
  // scale where the cards stay readable; back on the canvas the whole workflow.
  const nodeOf = useCallback(
    (id: string): string => (nodes.some((n) => n.id === `trigger:${id}`) ? `trigger:${id}` : `step:${id}`),
    [nodes],
  );
  const focusKey = focus === null ? "" : [focus.id, ...focus.around].map(nodeOf).join("|");
  // Before the browser reports the new size of the column, so the size change
  // fits the focus and not the whole workflow.
  useLayoutEffect(() => {
    focusOn(focusKey === "" ? null : focusKey.split("|"));
  }, [focusKey, focusOn]);

  const selected = actions.selected ?? null;
  useEffect(() => {
    if (focusKey !== "") {
      return undefined;
    }
    if (current === null && selected === null) {
      return undefined;
    }
    const frame = requestAnimationFrame(reveal);
    return () => cancelAnimationFrame(frame);
  }, [current, selected, reveal, focusKey]);
  return (
    <Actions.Provider value={actions}>
      <ReactFlowProvider>
      <section className="flow-editor-canvas" aria-label={text(actions.lang, "editor.canvas")}>
        {/* The zoom buttons have a strip of their own and never lie over a step; the focus view keeps its scale. */}
        <div className="flow-editor-zoom" hidden={focus !== null}>
          <Controls
            showInteractive={false}
            position="bottom-left"
            aria-label={text(actions.lang, "editor.view")}
            onZoomIn={() => moved(true)}
            onZoomOut={() => moved(true)}
            onFitView={fitted}
          />
        </div>
        <div ref={box as RefObject<HTMLDivElement>} className="flow-editor-flow">
        <ReactFlow
          onInit={onInit}
          onMoveStart={moveStart}
          onMoveEnd={moveEnd}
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
          {/* The narrow column of the focus view has no room for the map. */}
          {focus === null && nodes.filter((n) => n.type !== "frame").length > MAP_FROM && (
            <MiniMap position="top-right" pannable zoomable ariaLabel={text(actions.lang, "editor.map")} nodeBorderRadius={6} />
          )}
        </ReactFlow>
        </div>
      </section>
      </ReactFlowProvider>
    </Actions.Provider>
  );
}
