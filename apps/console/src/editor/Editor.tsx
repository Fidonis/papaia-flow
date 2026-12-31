// The editor of a workflow draft (FL-04, oberflaeche 6.1): canvas with insert
// points, block choice by keyboard, menu per step (move, note, delete), undo and
// redo. Every change goes through `structure.ts` and is handed to `onChange`;
// saving the draft and checking the rights to its blocks is the server's (FL-04
// no. 14, FLO-04-A4). While another person edits the draft the editor only shows it.

import type { UsableConnection } from "../adminApi";
import "./compact.css";
import { branchDraft } from "./BranchFields";
import { EXPERT_NAMES, expertDraft } from "./ExpertFields";
import { stopsOf, takesTestData, testDataOf, withTestData } from "./testData";
import { carryArmed, carryIn, carryOut } from "./carry";
import { readFolds, unfoldAround, writeFolds } from "./folds";
import { StepFinder, type FoundStep } from "./StepFinder";
import { contextOf, type Evaluate } from "./livePreview";
import { WorkflowSettings } from "./WorkflowSettings";
import { ComplianceFields } from "./ComplianceFields";
import { complianceField, fitPanel, flash, IDENTITY_CODES, isCompliance, JUMP_EVENT, type JumpRequest } from "./jump";
import { useCallback, useEffect, useId, useMemo, useRef, useState, type FormEvent, type ReactElement, type ReactNode } from "react";
import { flushSync } from "react-dom";
import { classes, type Language } from "@papaia/kit";
import { text, type TextKey } from "../i18n";
import { Alert, Dialog, Message } from "../kit";
import { Confirm } from "../Confirm";
import { arrowKeys, Canvas, type CanvasActions, type LaneChoice, type LaneEndActions, type StepLook, type TrialMark } from "./Canvas";
import { FOCUS_ZOOM } from "./refit";
import { STEP_W } from "./layout";
import { flowNeighbours, walkOrder } from "./inspector/neighbours";
import { conditionRule, failureRule, onlySteers } from "./inspector/rules";
import { laneText } from "./lanes";
import { subjectName } from "./branch";
import { laneName } from "./layout";
import { groupBlocks, searchBlocks, type Hidden } from "./catalog";
import { groupOf, symbolOf } from "./look";
import { Icon } from "./Icon";
import { TrialPanel, trialMarks, type TrialShown } from "./TrialPanel";
import { checkDefinition, fieldsOf, outputsOf, ownTriggerSources, propertyTitles, sentBy, settingsKey, triggerFieldName, settingsOf, stepPath, valuesBefore, withValues, type Problem } from "./form";
import { isSchedule, ruleText } from "./schedule";
import { valuesAt } from "./place";
import { begin, record, redo, undo, type History } from "./history";
import { fitting, type Later } from "./fitting";
import { Palette, sourceHeading } from "./Palette";
import { Problems, StepForm, type FormHandle, type Neighbour } from "./StepForm";
import { formOf, FormPreview } from "./FormPreview";
import { Outline } from "./Outline";
import { SourceView } from "./SourceView";
import {
  EditError,
  endLane,
  findStep,
  goOnStep,
  guardOf,
  honoursOnError,
  onlyGoesOn,
  guardSteps,
  setContinue,
  ifElseLane,
  insideBatch,
  rejoinLater,
  rejoinTargets,
  unreachableSteps,
  unwrap,
  forStorage,
  withElse,
  wrapInTry,
  stepIds,
  insertPoints,
  insertStep,
  insertTrigger,
  MAIN,
  moveStep,
  noteOf,
  NOTE_MAX,
  PROVIDER_TYPE_PATTERN,
  removeStep,
  removeTrigger,
  replaceTrigger,
  setNote,
  stepFromBlock,
  TRIGGERS,
  triggersOf,
  updateStep,
  type BlockChoice,
  type BrokenRead,
  type Definition,
  type InsertPoint,
} from "./structure";
import { useWide } from "./wide";

export interface EditorProps {
  readonly lang: Language;
  readonly initial: Definition;
  /** Blocks the person may insert (the catalog palette narrows them further). */
  readonly blocks: readonly BlockChoice[];
  /** Blocks the catalogue lists but locks, counted per reason. */
  readonly hidden?: readonly Hidden[];
  /** Service accounts the person may name as the identity of the workflow. */
  readonly accounts?: readonly string[];
  readonly onChange: (definition: Definition) => void;
  /** Name of the person who edits the draft now; the editor is then read-only. */
  readonly lockedBy: string | null;
  /** Address of the link back in a window too narrow to build; the library by default. */
  readonly back?: string;
  /** Connections the person may choose for a step (FLO-12-A1), with their
      provider; a bare name is offered to every step of a provider. */
  readonly connections?: readonly (string | UsableConnection)[];
  /** The person manages connections: a step without a matching one links to them. */
  readonly manageConnections?: boolean;
  /** Actions of the draft beyond editing (its submission): at the end of the
      toolbar, so the canvas keeps its height in the window (FLO-13-A3). */
  readonly draftActions?: ReactNode;
  /** Findings of flow-api about the draft the editor cannot see itself: who
      decides an approval, checked against the installation (FLO-30). */
  readonly remoteProblems?: readonly Problem[];
  /**
   * The codes of the findings for which flow-api refused the last save: a
   * finding the editor shows as a warning (it cannot know the installation's
   * settings) blocks then, as flow-api says.
   */
  readonly refusedCodes?: readonly string[];
  /** Where flow-api's first finding of the refused save points (a JSON pointer into the definition). */
  readonly refusedAt?: string;
  /** Told whether a finding that blocks the submission is open: the submission follows the list. */
  readonly onBlocking?: (blocking: boolean) => void;
  /** Saving state of the draft, shown beside its title. */
  readonly saveState?: ReactNode;
  /** The last save was refused (ADR 0166): the findings say the change is not saved, as the status line does. */
  readonly unsaved?: boolean;
  /** The test run shown on the canvas (FLO-06), or null. */
  readonly trial?: TrialShown | null;
  /** Workflows of the library a subflow step may run (ADR 0064), offered by name. */
  readonly workflows?: readonly Workflow[];
  readonly onCloseTrial?: () => void;
  /** Runs the shown test run again with its input, without the form. */
  readonly onRerun?: () => void;
  /** Starts a test run that stops after the step ("Bis hier testen"). */
  readonly onTestUntil?: (id: string) => void;
  /** Keeps the undo history across the sign-in of a test run; `restore` when
   * the page comes back from one. */
  readonly carry?: { readonly workflow: string; readonly restore: boolean };
  /** Evaluates a text over a sample context for the live preview (#63); without it the preview is local. */
  readonly evaluate?: Evaluate;
  /** The step whose settings are open from the start (`?step=` of the run view); it must exist. */
  readonly startAt?: string | null;
}

export interface Workflow {
  readonly workflow: string;
  readonly title: string;
  /** The state in the library; a subflow runs only a released workflow. */
  readonly status?: string;
}

/** The workflow a subflow step runs, or undefined for any other step. */
function callsOf(step: Readonly<Record<string, unknown>> | undefined, workflows: readonly Workflow[]): Workflow | undefined {
  if (typeof step?.type !== "string" || !step.type.startsWith("subflow@") || typeof step.workflow !== "string" || step.workflow === "") {
    return undefined;
  }
  const name = step.workflow;
  const found = workflows.find((w) => w.workflow === name);
  return { workflow: name, title: found?.title || name, ...(found?.status === undefined ? {} : { status: found.status }) };
}

const NO_WORKFLOWS: readonly Workflow[] = [];

const PALETTE_KEY = "flow.editor.palette";
// The compact editor (feedback 2026-12-25 and 2026-12-29): less room, less ornament, for those who click through fast.
const COMPACT_KEY = "flow.editor.compact";

function remembered(key: string, fallback: boolean): boolean {
  try {
    const value = window.localStorage.getItem(key);
    return value === null ? fallback : value === "1";
  } catch {
    return fallback;
  }
}

function remember(key: string, value: boolean): void {
  try {
    window.localStorage.setItem(key, value ? "1" : "0");
  } catch {
    // Without storage the choice lasts as long as the page.
  }
}

const FOCUS_TRIES = 20;
/** The least width of the context column that shows a card at the readable scale of the focus view. */
const CONTEXT_MIN = Math.ceil(STEP_W * FOCUS_ZOOM) + 8;
const NO_PROBLEMS: readonly Problem[] = [];

function isTyping(target: EventTarget | null): boolean {
  return (
    target instanceof HTMLElement &&
    (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName))
  );
}

/** The workflow's name in its definition, for the file of a download. */
function nameOf(definition: Definition): string {
  const meta = definition.metadata;
  const name = meta !== null && typeof meta === "object" && !Array.isArray(meta) ? (meta as Record<string, unknown>).name : undefined;
  return typeof name === "string" && /^[A-Za-z0-9._-]{1,128}$/.test(name) ? name : "workflow";
}

function inside(point: InsertPoint, own: string): boolean {
  return point.list === own || point.list.startsWith(`${own}/`);
}

export function Editor({
  lang,
  initial,
  blocks,
  hidden = [],
  accounts = [],
  onChange,
  lockedBy,
  back = "/workflows",
  connections = [],
  manageConnections = false,
  draftActions,
  remoteProblems = NO_PROBLEMS,
  refusedCodes = NO_CODES,
  refusedAt = "",
  onBlocking,
  saveState,
  unsaved = false,
  trial = null,
  onCloseTrial,
  onRerun,
  onTestUntil,
  carry,
  workflows = NO_WORKFLOWS,
  evaluate,
  startAt = null,
}: EditorProps): ReactElement {
  const [history, setHistory] = useState<History<Definition>>(() => {
    const opened = withElse(initial);
    return (carry?.restore === true ? carryIn(carry.workflow, opened) : null) ?? begin(opened);
  });
  const [status, setStatus] = useState("");
  const [chooser, setChooser] = useState<InsertPoint | null>(null);
  // The trigger the block choice replaces ("Auslöser ersetzen …").
  const [replacing, setReplacing] = useState<string | null>(null);
  // A removal or replacement of a trigger that waits for the person's answer.
  const [asking, setAsking] = useState<TriggerChange | null>(null);
  const [menu, setMenu] = useState<string | null>(null);
  const [moving, setMoving] = useState<string | null>(null);
  const [noting, setNoting] = useState<string | null>(null);
  const [focus, setFocus] = useState<string | null>(null);
  // The step whose settings fill the focus view (ADR 0213), and the field to go to.
  // `seq` tells the form to go to the field again; `mount` opens the form afresh.
  const [configuring, setConfiguring] = useState<{ id: string; field: string | null; seq?: number; mount?: number } | null>(() =>
    startAt === null ? null : { id: startAt, field: null },
  );
  const seq = useRef(0);
  // Asked before the focus view leaves a form with changes: where to, and what then.
  const [leaving, setLeaving] = useState<Leave | null>(null);
  const formHandle = useRef<FormHandle | null>(null);
  const afterApply = useRef<Leave | null>(null);
  // The palette over the context column while the focus view is open.
  const [paletteOver, setPaletteOver] = useState(false);
  const paletteOverBox = useRef<HTMLDivElement>(null);
  // The palette over the context column takes the focus when it opens.
  useEffect(() => {
    if (paletteOver) {
      paletteOverBox.current?.querySelector<HTMLElement>("input, button, [tabindex]")?.focus();
    }
  }, [paletteOver]);
  /** Closes the palette over the context column; the focus goes back to the rail's button. */
  const closePaletteOver = (): void => {
    setPaletteOver(false);
    root.current?.querySelector<HTMLElement>('[aria-controls="flow-editor-palette-over"], .flow-editor-rail button')?.focus();
  };
  const [compact, setCompact] = useState(() => remembered(COMPACT_KEY, false));
  // Lanes folded to one line: a view of this browser, per workflow (folds.ts).
  const flowName = nameOf(initial) === "workflow" ? "" : nameOf(initial);
  const [folded, setFolded] = useState(() => readFolds(flowName));
  const keepFolds = (next: ReadonlySet<string>) => {
    setFolded(next);
    writeFolds(flowName, next);
  };
  // The definition as text (JSON, which is YAML too), for those who write it.
  const [source, setSource] = useState(false);
  // The focus view gives the form the whole width; the steps around the open
  // one show beside it on demand.
  const [contextShown, setContextShown] = useState(false);
  // The drawing behind a whole-width form is out of reach, its cards included.
  const drawingHidden = configuring !== null && lockedBy === null && !contextShown;
  useEffect(() => {
    view.current?.querySelectorAll(":scope > .flow-editor-canvas, :scope > .flow-editor-outline").forEach((el) => el.toggleAttribute("inert", drawingHidden));
  });
  const [paletteOpen, setPaletteOpen] = useState(() => remembered(PALETTE_KEY, true));
  const [moreOpen, setMoreOpen] = useState(false);
  // The step whose result of the test run is open, and the replay's position.
  const [inspected, setInspected] = useState<string | null>(null);
  const [replay, setReplay] = useState<number | null>(null);
  // The end of an if/else lane being dragged, and the lane whose menu is open.
  const [laneDrag, setLaneDrag] = useState<string | null>(null);
  const [laneMenu, setLaneMenu] = useState<string | null>(null);
  // The step "Bei Fehler absichern …" asks about, and the try step whose removal waits for an answer.
  const [guarding, setGuarding] = useState<string | null>(null);
  const [unguarding, setUnguarding] = useState<string | null>(null);
  const wide = useWide();
  const root = useRef<HTMLDivElement>(null);
  const current = useRef(history);
  current.current = history;
  // The page leaves for the sign-in of a test run: the history goes along.
  const carried = carry?.workflow;
  useEffect(() => {
    if (carried === undefined) {
      return undefined;
    }
    const keep = () => {
      if (carryArmed(carried)) {
        carryOut(carried, current.current);
      }
    };
    window.addEventListener("pagehide", keep);
    return () => window.removeEventListener("pagehide", keep);
  }, [carried]);
  const definition = history.present;
  // The blocks that fit the workflow as it stands; the others are listed last with what is missing.
  const fit = useMemo(() => fitting(blocks, definition), [blocks, definition]);
  const readOnly = lockedBy !== null;
  // The triggers of the last state that had any: after a removal the
  // findings still name a field by its label.
  const former = useMemo(() => [...history.past].reverse().map(triggersOf).find((t) => t.length > 0) ?? [], [history.past]);
  const problems = useMemo(() => {
    const own = [
      ...checkDefinition(definition, blocks, lang, former),
      ...remoteProblems,
      // flow-api checks the length of a person's run only where the
      // installation does not continue such runs (delegated_person_runs),
      // which the editor cannot know: named only once a save was refused for it.
      ...(refusedCodes.includes(SECTION_TOO_LONG) && !remoteProblems.some((p) => p.code === SECTION_TOO_LONG)
        ? [{ code: SECTION_TOO_LONG, step: "", field: "", values: {} } satisfies Problem]
        : []),
    ].map((p): Problem => {
      if (p.warning === true && refusedCodes.includes(p.code)) {
        const { warning: _warning, ...refused } = p;
        return refused;
      }
      return p;
    });
    return [...own, ...refusedUnseen(definition, refusedCodes, refusedAt, own, blocks, lang)];
  }, [definition, blocks, lang, former, remoteProblems, refusedCodes, refusedAt]);
  // The submission is blocked exactly while the list shows a finding that blocks.
  const blocking = problems.some((p) => p.warning !== true);
  useEffect(() => onBlocking?.(blocking), [blocking, onBlocking]);
  const unreachable = useMemo(() => unreachableSteps(definition), [definition]);
  const closeTrial = () => {
    setInspected(null);
    setReplay(null);
    onCloseTrial?.();
  };
  // The steps a test run can stop after ("Bis hier testen").
  const stopIds = useMemo(() => new Set(stopsOf(definition).map((s) => s.id)), [definition]);
  const endBlock = blocks.find((b) => b.type === "end@1" && b.kind === "step");
  const tryBlock = blocks.find((b) => b.type === "try@1" && b.kind === "step");

  // The canvas draws its nodes after the definition changed: the focus waits
  // a few turns for the element it should go to.
  useEffect(() => {
    if (focus === null) {
      return undefined;
    }
    let tries = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const attempt = (): void => {
      const target = root.current?.querySelector<HTMLElement>(`[data-focus="${CSS.escape(focus)}"]`);
      if (target) {
        target.focus();
        setFocus(null);
      } else if (tries < FOCUS_TRIES) {
        tries += 1;
        timer = setTimeout(attempt, 0);
      } else {
        setFocus(null);
      }
    };
    attempt();
    return () => clearTimeout(timer);
  }, [focus, history]);

  const label = useCallback(
    (id: string): string => {
      const step = findStep(definition, id)?.step ?? triggersOf(definition).find((t) => t.id === id);
      const title = typeof step?.title === "string" ? readableTitle(step.title.trim(), definition, lang) : "";
      if (title !== "") {
        return title;
      }
      // A try step without a title is named by the step it guards.
      const inner = typeof step?.type === "string" && step.type.startsWith("try@") && Array.isArray(step.steps) && step.steps.length === 1 ? step.steps[0] : undefined;
      if (isRecordValue(inner)) {
        const innerTitle = typeof inner.title === "string" ? inner.title.trim() : "";
        const innerName = innerTitle !== "" ? innerTitle : (blocks.find((b) => b.type === inner.type)?.name ?? String(inner.id ?? ""));
        return text(lang, "editor.guardedName", { step: innerName });
      }
      return blocks.find((b) => b.type === step?.type)?.name ?? id;
    },
    [definition, blocks, lang],
  );

  const commit = (next: Definition, message: string, focusOn: string | null): void => {
    if (next === current.current.present) {
      return;
    }
    const updated = record(current.current, next);
    current.current = updated;
    setHistory(updated);
    onChange(next);
    setStatus(message);
    setFocus(focusOn);
  };

  /** Goes where a leave of the focus view leads: another step, or back to the canvas. */
  const arrive = (target: Leave): void => {
    setLeaving(null);
    setPaletteOver(false);
    if (target.to === null) {
      const from = configuring?.id;
      setConfiguring(null);
      if (target.focus !== undefined) {
        setFocus(target.focus);
      } else if (from !== undefined) {
        setFocus(`actions:${from}`);
      }
    } else {
      seq.current += 1;
      setConfiguring({ id: target.to, field: target.field ?? null, seq: seq.current, mount: seq.current });
    }
    target.then?.();
  };

  /**
   * Leaves the open step for another one or for the canvas; with changes
   * not applied yet the person is asked first: "Änderungen übernehmen?".
   */
  const leave = (target: Leave): void => {
    if (configuring !== null && formHandle.current?.dirty() === true) {
      setLeaving(target);
      return;
    }
    arrive(target);
  };

  /**
   * The one way into the focus view and between its steps: a field of the
   * open step is gone to without a new form; another step is opened after
   * the question when the open one holds changes.
   */
  const goTo = (id: string, field: string | null = null): void => {
    // A step in a folded lane is shown again.
    const shown = unfoldAround(definition, folded, id);
    if (shown !== folded) {
      keepFolds(shown);
    }
    seq.current += 1;
    if (configuring !== null && configuring.id === id) {
      // The same form: only the focus moves.
      setConfiguring({ ...configuring, field, seq: seq.current });
      return;
    }
    if (configuring === null) {
      setSource(false);
      setConfiguring({ id, field, seq: seq.current });
      return;
    }
    leave({ to: id, field });
  };

  /**
   * Runs an action that changes settings of the open step itself (not its
   * steps inside): with changes in its form, "Änderungen übernehmen?" first;
   * the form then opens afresh on the changed step.
   */
  const askingFor = (id: string, action: () => void): void => {
    if (configuring !== null && configuring.id === id && formHandle.current?.dirty() === true) {
      leave({ to: id, then: action });
      return;
    }
    action();
  };

  /** Opens a step in the focus view, asking first when the open one holds changes. */
  const openStep = (id: string): void => {
    if (configuring?.id !== id) {
      goTo(id);
    }
  };

  // The open step as stored. A change from the canvas (a step inside it
  // removed, a lane ended or rejoined, an undo) keeps what the form holds:
  // a form without changes opens afresh on the changed step, a form with
  // changes keeps them and writes only its own settings when applied.
  const openStored =
    configuring === null ? null : JSON.stringify(findStep(definition, configuring.id)?.step ?? triggersOf(definition).find((t) => t.id === configuring.id) ?? null);
  const seen = useRef<{ id: string; stored: string } | null>(null);
  useEffect(() => {
    if (configuring === null || openStored === null) {
      seen.current = null;
      return;
    }
    if (openStored === "null") {
      // The step is gone.
      setConfiguring(null);
      return;
    }
    const before = seen.current;
    seen.current = { id: configuring.id, stored: openStored };
    if (before !== null && before.id === configuring.id && before.stored !== openStored && formHandle.current?.dirty() !== true) {
      seq.current += 1;
      // "" opens the form without taking the focus from the canvas.
      setConfiguring({ id: configuring.id, field: "", seq: seq.current, mount: seq.current });
    }
    // Only a change of the stored step matters here.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openStored, configuring?.id]);

  /** "Absicherung aufheben" from the guarded step or from its try step: the guard is the same. */
  const unguardFrom = (id: string): void => {
    const guarded = guardOf(definition, id);
    const target = guarded?.kind === "try" ? guarded.id : id;
    const step = findStep(definition, target)?.step;
    if (guarded?.kind === "try" && step !== undefined && guardSteps(step) > 0 && !onlyGoesOn(step)) {
      setMenu(null);
      setUnguarding(target);
    } else {
      unguard(target);
    }
  };
  // Asked first while the open step held changes: runs after the editor
  // shows the applied or discarded form, so it works on that state.
  const [unguardLater, setUnguardLater] = useState<string | null>(null);
  const unguardLatest = useRef(unguardFrom);
  unguardLatest.current = unguardFrom;
  useEffect(() => {
    if (unguardLater !== null) {
      setUnguardLater(null);
      unguardLatest.current(unguardLater);
    }
  }, [unguardLater]);

  /** Undo and redo from the canvas: with changes in the open form, "Änderungen übernehmen?" first. */
  const travelAsking = (back: boolean): void => {
    if (configuring !== null && formHandle.current?.dirty() === true) {
      leave({ to: configuring.id, discardOnly: true, then: () => travel(back) });
      return;
    }
    travel(back);
  };

  const travel = (back: boolean): void => {
    const before = current.current;
    const after = back ? undo(before) : redo(before);
    if (after === before) {
      return;
    }
    current.current = after;
    setHistory(after);
    setMenu(null);
    setMoving(null);
    setChooser(null);
    setNoting(null);
    // The focus view stays on its step while the step is there; a change of
    // the step itself starts its form afresh from the restored step.
    if (configuring !== null && findStep(after.present, configuring.id) === null && !triggersOf(after.present).some((t) => t.id === configuring.id)) {
      setConfiguring(null);
    }
    setReplacing(null);
    setAsking(null);
    setLaneMenu(null);
    setLaneDrag(null);
    setGuarding(null);
    setUnguarding(null);
    setLeaving(null);
    setPaletteOver(false);
    onChange(after.present);
    setStatus(text(lang, back ? "editor.undone" : "editor.redone"));
  };

  const place = (point: InsertPoint): string => {
    if (point.after !== null) {
      return text(lang, "editor.place.after", { step: label(point.after) });
    }
    if (point.owner !== null) {
      return text(lang, "editor.place.branch", { n: String(point.branch), step: label(point.owner) });
    }
    return text(lang, "editor.place.start");
  };

  const pointKey = (point: InsertPoint): string => `point:${point.list}:${point.index}`;

  const insert = (point: InsertPoint, block: BlockChoice): void => {
    const wanted = point.list === TRIGGERS ? "trigger" : "step";
    if (block.kind !== wanted || !blocks.includes(block)) {
      return;
    }
    // The trigger's insert point is drawn only while there is none; a choice
    // left open from before replaces the one trigger, never one of several.
    const present = triggersOf(definition);
    if (point.list === TRIGGERS && present.length > 0) {
      setChooser(null);
      if (present.length > 1) {
        setStatus(text(lang, "editor.triggerWhich", { step: block.name }));
      } else {
        askTrigger({ id: String(present[0]?.id ?? ""), block });
      }
      return;
    }
    const step = stepFromBlock(definition, block);
    let next: Definition;
    try {
      next = point.list === TRIGGERS ? insertTrigger(definition, step) : insertStep(definition, point.list, point.index, step);
    } catch (error) {
      if (!(error instanceof EditError)) {
        throw error;
      }
      setChooser(null);
      setStatus(text(lang, "editor.insertFailed", { step: block.name }));
      setFocus(pointKey(point));
      return;
    }
    const id = String(step.id);
    const branch = block.type.startsWith("switch@");
    setChooser(null);
    commit(
      next,
      text(lang, "editor.inserted", { step: block.name }),
      // A new branch hands the focus to its condition in the settings.
      point.list === TRIGGERS ? "point:/spec/steps:0" : branch ? null : `actions:${id}`,
    );
    // A new block opens its settings at once, so its fields are filled in
    // before anything else; a new branch asks for its condition ("Wenn …").
    goTo(id, branch ? "case-0" : null);
  };

  // A value a condition reads is named like in the value picker: a trigger field by its label.
  const subjectLabel = (subject: string): string => {
    const field = /^trigger\.data\.([A-Za-z0-9_]+)$/.exec(subject)?.[1];
    if (field !== undefined) {
      return triggerFieldName(definition, blocks, lang, field);
    }
    // A value of a step's result by the title its block gives it, else its key.
    const read = /^steps(?:\.([a-z][a-z0-9_-]*)|\['([a-z][a-z0-9_-]*)'\])\.output\.([A-Za-z0-9_]+)$/.exec(subject);
    if (read !== null) {
      const step = findStep(definition, read[1] ?? read[2] ?? "")?.step;
      const output = blocks.find((b) => b.type === step?.type)?.output;
      const props = isRecordValue(output) && isRecordValue(output.properties) ? output.properties : {};
      const prop = props[read[3] ?? ""];
      const titles = isRecordValue(prop) && isRecordValue(prop["x-title"]) ? prop["x-title"] : {};
      const title = typeof titles[lang] === "string" ? titles[lang] : isRecordValue(prop) && typeof prop.title === "string" ? prop.title : "";
      if (title !== "") {
        return title;
      }
    }
    return subjectName(subject);
  };

  /** "Zweig „Sonst“": the name of an if/else lane in a sentence. */
  const laneTitle = (list: string): string => {
    const lane = ifElseLane(definition, list);
    const owner = lane === null ? undefined : findStep(definition, lane.owner);
    if (lane === null || owner === null || owner === undefined) {
      return "";
    }
    return text(lang, "editor.laneNamed", { lane: laneText(lang, laneName(owner.step, `${owner.list}/${owner.index}`, list), subjectLabel) });
  };

  /** The steps a rejoin at the point skips: those between the branch and the point. */
  const skipped = (list: string, index: number): string[] => {
    const lane = ifElseLane(definition, list);
    if (lane === null) {
      return [];
    }
    return insertPoints(definition)
      .filter((p) => p.list === lane.parent && p.index > lane.index + 1 && p.index <= index && p.after !== null)
      .map((p) => label(p.after ?? ""));
  };

  /** The words of a read a rejoin would break: who reads what, and where it does not run. */
  const readsWords = (broken: BrokenRead): Record<string, string> => {
    const owner = /^(.*)\/(cases\/0\/steps|default)$/.exec(broken.missing)?.[1] ?? "";
    const found = stepIds(definition).map((id) => findStep(definition, id)).find((f) => f !== null && `${f.list}/${f.index}` === owner);
    const lane = found === undefined || found === null ? "" : laneText(lang, laneName(found.step, owner, broken.missing), subjectLabel);
    return { reader: label(broken.reader), read: label(broken.read), lane };
  };

  const rejoinText = (list: string, index: number): string => {
    const steps = skipped(list, index);
    return text(lang, "editor.rejoinAfter", { step: steps.at(-1) ?? "", steps: steps.map((s) => `„${s}“`).join(", ") });
  };

  const rejoin = (list: string, index: number): void => {
    const lane = ifElseLane(definition, list);
    if (lane === null || !rejoinTargets(definition, list).points.some((p) => p.index === index)) {
      setStatus(text(lang, "editor.rejoinRefused"));
      return;
    }
    const steps = skipped(list, index);
    const other = lane.lane === "case" ? `${lane.parent}/${lane.index}/default` : `${lane.parent}/${lane.index}/cases/0/steps`;
    const next = rejoinLater(definition, list, index);
    setLaneMenu(null);
    commit(
      next,
      text(lang, steps.length === 1 ? "editor.rejoinedOne" : "editor.rejoinedMany", {
        steps: steps.map((s) => `„${s}“`).join(", "),
        lane: laneText(lang, laneName(findStep(next, lane.owner)?.step ?? {}, `${lane.parent}/${lane.index}`, other), subjectLabel),
      }),
      `lane-end:${list}`,
    );
  };

  const endHere = (list: string, outcome: "succeeded" | "failed"): void => {
    if (endBlock === undefined || insideBatch(definition, list)) {
      return;
    }
    let next: Definition;
    try {
      next = endLane(definition, list, outcome, endBlock);
    } catch (error) {
      if (!(error instanceof EditError)) {
        throw error;
      }
      return;
    }
    const added = stepIds(next).find((id) => findStep(definition, id) === null) ?? "";
    setLaneMenu(null);
    // With a failure the settings take the focus, on the message; else the new end's menu.
    commit(next, text(lang, outcome === "failed" ? "editor.endedFailed" : "editor.endedSucceeded", { lane: laneTitle(list) }), outcome === "failed" ? null : `actions:${added}`);
    // A failure says why: its message is asked for at once.
    if (outcome === "failed") {
      goTo(added, "message");
    }
  };

  const guard = (id: string, mode: GuardMode): void => {
    const found = findStep(definition, id);
    if (found === null || tryBlock === undefined) {
      return;
    }
    // Going on after a failure: a step whose failure the planner handles
    // lets the run go on itself (on_error: continue); any other (a branch, a
    // loop, a value) goes on only in a try step, whose error path then only
    // goes on (one step without values: an error path is never empty).
    if (mode === "continue" && honoursOnError(found.step)) {
      setGuarding(null);
      commit(setContinue(definition, id, true), text(lang, "editor.guardedContinue", { step: label(id) }), `actions:${id}`);
      return;
    }
    const ends = mode === "ends";
    const wrapper = stepFromBlock(definition, tryBlock);
    if (mode === "continue") {
      setGuarding(null);
      commit(wrapInTry(definition, id, { ...wrapper, catch: [goOnStep(definition, text(lang, "editor.goOn"))] }), text(lang, "editor.guardedContinue", { step: label(id) }), `actions:${String(wrapper.id)}`);
      return;
    }
    let next = wrapInTry(definition, id, { ...wrapper, catch: [] });
    const catchList = `${found.list}/${found.index}/catch`;
    if (ends && endBlock !== undefined) {
      next = endLane(next, catchList, "failed", endBlock);
    }
    setGuarding(null);
    commit(next, text(lang, ends ? "editor.guardedEnds" : "editor.guardedOn", { step: label(id) }), ends ? `actions:${String(wrapper.id)}` : `point:${catchList}:0`);
  };

  /** What a guard does, on the card: going on after a failure, or the error path of a try step. */
  const guardNote = (step: Readonly<Record<string, unknown>> | undefined): string | null => {
    if (step === undefined || typeof step.type !== "string") {
      return null;
    }
    if (step.type.startsWith("try@")) {
      const caught = Array.isArray(step.catch) ? step.catch : [];
      if (onlyGoesOn(step)) {
        return text(lang, "editor.guardNote.tryGoesOn");
      }
      const last = caught.at(-1);
      return text(lang, isRecordValue(last) && typeof last.type === "string" && last.type.startsWith("end@") ? "editor.guardNote.ends" : "editor.guardNote.path");
    }
    return step.on_error === "continue" && honoursOnError(step) ? text(lang, "editor.guardNote.goesOn") : null;
  };

  /** The name of what a try step guards: its one step, else its own name. */
  const guardedLabel = (id: string): string => {
    const step = findStep(definition, id)?.step;
    const inner = Array.isArray(step?.steps) && step.steps.length === 1 && isRecordValue(step.steps[0]) ? String(step.steps[0].id ?? "") : "";
    return inner === "" ? label(id) : label(inner);
  };

  const unguard = (id: string): void => {
    const found = findStep(definition, id);
    if (found === null) {
      return;
    }
    setUnguarding(null);
    setMenu(null);
    if (found.step.on_error === "continue" && honoursOnError(found.step)) {
      commit(setContinue(definition, id, false), text(lang, "editor.unguarded", { step: label(id) }), `actions:${id}`);
      return;
    }
    const inner = Array.isArray(found.step.steps) && isRecordValue(found.step.steps[0]) ? String(found.step.steps[0].id ?? "") : null;
    commit(unwrap(definition, id), text(lang, "editor.unguarded", { step: guardedLabel(id) }), inner === null ? `point:${found.list}:${found.index}` : `actions:${inner}`);
  };

  // Whatever shows the trigger is closed with it.
  const forget = (id: string): void => {
    setMenu(null);
    setNoting(null);
    setReplacing(null);
    setAsking(null);
    if (configuring?.id === id) {
      setConfiguring(null);
    }
  };

  /** The definition after the removal or replacement, with its status and focus; null when it cannot be done. */
  const planTrigger = (change: TriggerChange): { next: Definition; message: string; focusOn: string } | null => {
    const { id, block } = change;
    const name = label(id);
    if (block === undefined) {
      return { next: removeTrigger(definition, id), message: text(lang, "editor.triggerRemoved", { step: name }), focusOn: `point:${TRIGGERS}:0` };
    }
    const old = triggersOf(definition).find((t) => t.id === id);
    const fresh = stepFromBlock(removeTrigger(definition, id), block);
    if (carriesFields(old, block.type) && old?.input_schema !== undefined) {
      fresh.input_schema = structuredClone(old.input_schema);
    }
    try {
      return {
        next: replaceTrigger(definition, id, fresh),
        message: text(lang, "editor.triggerReplaced", { old: name, step: block.name }),
        focusOn: `actions:${String(fresh.id)}`,
      };
    } catch (error) {
      if (!(error instanceof EditError)) {
        throw error;
      }
      return null;
    }
  };

  /**
   * What the change loses: the steps whose reads of the trigger's data break
   * (the check's own findings, so the question and the list agree), the start
   * fields that do not move along, the trigger's own settings, and the
   * identity of the workflow the new trigger needs.
   */
  const losses = (change: TriggerChange, next: Definition): Losses => {
    const found = (def: Definition) => checkDefinition(def, blocks, lang, triggersOf(definition));
    const key = (p: Problem) => `${p.code}:${p.step}:${p.field}:${p.values.read ?? ""}`;
    const before = new Set(found(definition).map(key));
    const added = found(next).filter((p) => !before.has(key(p)));
    const reads = added.filter((p) => (p.code === "FLOW-REF-MISSING" || p.code === "FLOW-TRIGGER-FIELD-UNKNOWN") && p.values.read !== undefined);
    const trigger = triggersOf(definition).find((t) => t.id === change.id);
    const schema = trigger?.input_schema;
    const own = schema !== null && typeof schema === "object" && Object.keys((schema as Record<string, unknown>).properties ?? {}).length > 0;
    const carried = change.block !== undefined && carriesFields(trigger, change.block.type);
    const identity = added.find((p) => IDENTITY_CODES.has(p.code))?.code;
    const first = reads[0]?.values.read;
    return {
      steps: new Set(reads.map((p) => p.step)).size,
      example: first === undefined ? "" : triggerFieldName(definition, blocks, lang, first),
      fields: own && !carried,
      // A removal was asked for as such; a replacement drops the settings unasked.
      settings: change.block !== undefined && hasSettings(trigger),
      identity: identity === undefined ? null : identity === "FLOW-IDENTITY-WEBHOOK-PERSON" ? "person" : "service",
    };
  };

  const changeTrigger = (change: TriggerChange): void => {
    const plan = planTrigger(change);
    forget(change.id);
    if (plan === null) {
      setStatus(text(lang, "editor.insertFailed", { step: change.block?.name ?? "" }));
      setFocus(`actions:${change.id}`);
      return;
    }
    commit(plan.next, plan.message, plan.focusOn);
  };

  // The person is asked first only when something is lost (ADR 0211).
  const askTrigger = (change: TriggerChange): void => {
    if (change.block !== undefined && (change.block.kind !== "trigger" || !blocks.includes(change.block))) {
      return;
    }
    // The same block again would only reset the trigger's settings.
    if (change.block !== undefined && triggersOf(definition).find((t) => t.id === change.id)?.type === change.block.type) {
      setMenu(null);
      setReplacing(null);
      setStatus(text(lang, "editor.triggerSame", { step: label(change.id) }));
      setFocus(`actions:${change.id}`);
      return;
    }
    const plan = planTrigger(change);
    const lost = plan === null ? null : losses(change, plan.next);
    if (lost !== null && (lost.steps > 0 || lost.fields || lost.settings || lost.identity !== null)) {
      setMenu(null);
      setReplacing(null);
      setAsking(change);
    } else {
      changeTrigger(change);
    }
  };

  const move = (id: string, point: InsertPoint): void => {
    const found = findStep(definition, id);
    if (found === null || point.list === TRIGGERS || inside(point, `${found.list}/${found.index}`)) {
      return;
    }
    setMoving(null);
    const next = moveStep(definition, id, point.list, point.index);
    if (next === definition) {
      setFocus(`actions:${id}`);
      return;
    }
    commit(next, text(lang, "editor.moved", { step: label(id) }), `actions:${id}`);
  };

  const ownOfMoving = useMemo(() => {
    const found = moving === null ? null : findStep(definition, moving);
    return found === null ? null : `${found.list}/${found.index}`;
  }, [definition, moving]);

  const marks = useMemo<ReadonlyMap<string, TrialMark> | null>(
    () => (trial === null ? null : trialMarks(lang, trial.trial, replay, inspected)),
    [lang, trial, replay, inspected],
  );

  const laneActions: LaneEndActions = {
    name: laneTitle,
    choices: (list) => {
      const { points, blocked, reads } = rejoinTargets(definition, list);
      const choices: LaneChoice[] = points.map((p) => ({ key: `rejoin:${p.index}`, label: rejoinText(list, p.index), choose: () => rejoin(list, p.index) }));
      if (endBlock !== undefined && !insideBatch(definition, list)) {
        choices.push(
          { key: "end:succeeded", label: text(lang, "editor.endHereSucceeded"), choose: () => endHere(list, "succeeded") },
          { key: "end:failed", label: text(lang, "editor.endHereFailed"), choose: () => endHere(list, "failed") },
        );
      }
      const note =
        blocked === "otherEnds"
          ? text(lang, "editor.rejoinOtherEnds")
          : blocked === "nothingAfter"
            ? text(lang, "editor.rejoinNothingAfter")
            : reads !== null
              ? text(lang, blocked === "reads" ? "editor.rejoinReads" : "editor.rejoinReadsFurther", readsWords(reads))
              : null;
      return { choices, note };
    },
    dragging: readOnly || trial !== null ? null : laneDrag,
    drag: (list) => setLaneDrag(list),
    rejoinLabel: (point) => {
      if (laneDrag === null || !rejoinTargets(definition, laneDrag).points.some((p) => p.list === point.list && p.index === point.index)) {
        return null;
      }
      return rejoinText(laneDrag, point.index);
    },
    dropRejoin: (list, point) => {
      if (!readOnly && trial === null && ifElseLane(definition, list) !== null && point.list === ifElseLane(definition, list)?.parent) {
        rejoin(list, point.index);
      }
    },
    dropEnd: (list, outcome) => {
      if (!readOnly && trial === null && ifElseLane(definition, list) !== null) {
        endHere(list, outcome);
      }
    },
    canEnd: (list) => endBlock !== undefined && !insideBatch(definition, list),
    menu: laneMenu,
    openMenu: (list) => {
      setMenu(null);
      setChooser(null);
      setLaneMenu(list);
    },
  };

  const actions: CanvasActions = {
    lang,
    subjectLabel,
    // While a test run is shown the canvas shows its result and builds nothing.
    readOnly: readOnly || trial !== null,
    menu,
    label,
    note: (id) => noteOf(definition, id),
    pointLabel: (point) => {
      if (readOnly || trial !== null) {
        return null;
      }
      if (moving !== null) {
        if (point.list === TRIGGERS || ownOfMoving === null || inside(point, ownOfMoving)) {
          return null;
        }
        return text(lang, "editor.moveHere", { step: label(moving), place: place(point) });
      }
      return point.list === TRIGGERS
        ? text(lang, "editor.insertTrigger")
        : text(lang, "editor.insertStep", { place: place(point) });
    },
    activate: (point) => {
      if (moving !== null) {
        move(moving, point);
      } else {
        setMenu(null);
        setChooser(point);
      }
    },
    drop: (point, kind, value) => {
      if (readOnly) {
        return;
      }
      try {
        if (kind === "step") {
          move(value, point);
        } else {
          const block = blocks.find((b) => b.type === value);
          if (block !== undefined) {
            insert(point, block);
          }
        }
      } catch (error) {
        if (!(error instanceof EditError)) {
          throw error;
        }
      }
    },
    openMenu: (id) => {
      setChooser(null);
      setReplacing(null);
      setLaneMenu(null);
      setMenu(id);
    },
    replaceTrigger: (id) => {
      setMenu(null);
      setChooser(null);
      // A new block for the open trigger: its form would no longer fit.
      askingFor(id, () => setReplacing(id));
    },
    dropOnTrigger: (id, type) => {
      const block = blocks.find((b) => b.type === type);
      if (readOnly || block === undefined) {
        return;
      }
      if (block.kind === "trigger") {
        askTrigger({ id, block });
      } else {
        setStatus(text(lang, "editor.notATrigger", { step: block.name }));
      }
    },
    startMove: (id) => {
      setMenu(null);
      setMoving(id);
      setStatus(text(lang, "editor.moving", { step: label(id) }));
      setFocus("move-cancel");
    },
    startNote: (id) => {
      setMenu(null);
      setNoting(id);
    },
    selected: configuring?.id ?? null,
    configure: (id) => {
      setMenu(null);
      // From a shown test run the settings open on the draft again.
      if (trial !== null) {
        closeTrial();
      }
      openStep(id);
    },
    trialMenu: trial !== null && !readOnly && onCloseTrial !== undefined,
    folds: {
      folded,
      toggle: (key: string) => {
        const next = new Set(folded);
        if (!next.delete(key)) {
          next.add(key);
        }
        keepFolds(next);
      },
    },
    hasForm: (id) => formOf(definition, id) !== null,
    // The preview of a form is a part of its focus view; a second press closes it again.
    preview: (id) => {
      setMenu(null);
      if (configuring?.id === id) {
        leave({ to: null });
      } else {
        openStep(id);
      }
    },
    problems: (id) => problems.filter((p) => p.step === id && p.warning !== true).length,
    hints: (id) => problems.filter((p) => p.step === id && p.warning === true).length,
    look: (id) => {
      const step = findStep(definition, id)?.step ?? triggersOf(definition).find((t) => t.id === id);
      const block = blocks.find((b) => b.type === step?.type);
      const calls = callsOf(step, workflows);
      const ends = typeof step?.type === "string" && step.type.startsWith("end@");
      // A schedule says its rule on its card, so "Mo 08:00" shows without opening it.
      const config = step?.config !== null && typeof step?.config === "object" ? (step.config as Record<string, unknown>) : {};
      const rule = typeof step?.type === "string" && isSchedule(step.type) ? ruleText(lang, config) : null;
      return {
        group: groupOf(block),
        symbol: symbolOf(block),
        block: block?.name ?? "",
        ...(typeof step?.type === "string" ? { type: step.type } : {}),
        ...(step !== undefined && guardOf(definition, id) !== null ? { guarded: true } : {}),
        ...(guardNote(step) === null ? {} : { note: guardNote(step) ?? "" }),
        ...(ends
          ? {
              end: {
                outcome: typeof step?.outcome === "string" ? step.outcome : "",
                message: typeof step?.message === "string" ? step.message : "",
                when: typeof step?.when === "string" ? step.when.trim() : "",
              },
            }
          : {}),
        ...(block?.platform === true ? { platform: true } : {}),
        ...(calls === undefined ? {} : { calls }),
        ...(rule === null ? {} : { rule }),
      };
    },
    trial: (id) => marks?.get(id) ?? null,
    unreachable: (id) => unreachable.has(id),
    ...(onTestUntil === undefined || readOnly
      ? {}
      : {
          testUntil: (id: string) => {
            setMenu(null);
            onTestUntil(id);
          },
          stops: (id: string) => stopIds.has(id),
        }),
    ...(tryBlock === undefined
      ? {}
      : {
          guard: (id: string) => {
            setMenu(null);
            // Going on after a failure is a setting of the open form too.
            askingFor(id, () => setGuarding(id));
          },
          unguard: (id: string) => {
            // Taking the guard away changes the open step itself (its
            // on_error or its try step): with changes in its form, ask first,
            // and take it away once the editor shows the applied state.
            const guarded = guardOf(definition, id);
            const target = guarded?.kind === "try" ? guarded.id : id;
            const inner = findStep(definition, target)?.step.steps;
            const involved = new Set([id, target, ...(Array.isArray(inner) ? inner.map((s) => String((s as Record<string, unknown>).id ?? "")) : [])]);
            if (configuring !== null && involved.has(configuring.id) && formHandle.current?.dirty() === true) {
              setMenu(null);
              leave({ to: configuring.id, then: () => setUnguardLater(id) });
              return;
            }
            unguardFrom(id);
          },
        }),
    lanes: laneActions,
    open: (id) => {
      if (trial !== null) {
        setInspected(id);
        setReplay(null);
      } else if (!readOnly) {
        setMenu(null);
        openStep(id);
      }
    },
    remove: (id) => {
      if (triggersOf(definition).some((t) => t.id === id)) {
        askTrigger({ id });
        return;
      }
      const found = findStep(definition, id);
      if (found === null) {
        return;
      }
      setMenu(null);
      commit(removeStep(definition, id), text(lang, "editor.removed", { step: label(id) }), `point:${found.list}:${found.index}`);
    },
  };

  // Undo and redo with Ctrl/Cmd+Z and Shift+Ctrl/Cmd+Z; Escape closes what is open.
  const keys = useRef<(event: KeyboardEvent) => void>(() => undefined);
  keys.current = (event: KeyboardEvent) => {
    if (readOnly || !wide) {
      return;
    }
    if (event.key === "Escape") {
      // The key is used here: the browser must not take it as well, or it
      // would at once cancel a dialog this opens ("Änderungen übernehmen?").
      if (leaving === null && (paletteOver || moreOpen || laneMenu !== null || asking !== null || replacing !== null || chooser !== null || menu !== null || moving !== null || noting !== null || configuring !== null)) {
        event.preventDefault();
      }
      if (leaving !== null) {
        setLeaving(null);
      } else if (paletteOver) {
        closePaletteOver();
      } else if (moreOpen) {
        setMoreOpen(false);
        root.current?.querySelector<HTMLElement>('[aria-controls="flow-editor-more-body"]')?.focus();
      } else if (laneMenu !== null) {
        setLaneMenu(null);
        setFocus(`lane-end:${laneMenu}`);
      } else if (asking !== null) {
        setAsking(null);
        setFocus(`actions:${asking.id}`);
      } else if (replacing !== null) {
        setReplacing(null);
        setFocus(`actions:${replacing}`);
      } else if (chooser !== null) {
        setChooser(null);
        setFocus(pointKey(chooser));
      } else if (menu !== null) {
        setMenu(null);
        setFocus(`actions:${menu}`);
      } else if (moving !== null) {
        setMoving(null);
        setFocus(`actions:${moving}`);
      } else if (noting !== null) {
        setNoting(null);
        setFocus(`actions:${noting}`);
      } else if (configuring !== null) {
        // The focus view closes; the focus goes back to the step's card.
        leave({ to: null });
      }
      return;
    }
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z" && !isTyping(event.target)) {
      event.preventDefault();
      travelAsking(!event.shiftKey);
    }
  };
  useEffect(() => {
    const listener = (event: KeyboardEvent) => keys.current(event);
    document.addEventListener("keydown", listener);
    return () => document.removeEventListener("keydown", listener);
  }, []);

  /**
   * A block picked in the palette: a step goes to the end of the main list,
   * in the focus view right after the open step, which then opens the new
   * one; a trigger replaces the one trigger.
   */
  const pickNow = (block: BlockChoice, after: string | null): void => {
    const present = triggersOf(definition);
    if (block.kind === "trigger" && present.length > 1) {
      // Which one is meant only its card can tell: its menu or a drop on it.
      setStatus(text(lang, "editor.triggerWhich", { step: block.name }));
      return;
    }
    if (block.kind === "trigger" && present[0] !== undefined) {
      askTrigger({ id: String(present[0].id ?? ""), block });
      return;
    }
    const points = insertPoints(definition);
    const own = after === null ? null : findStep(definition, after);
    const point =
      block.kind === "trigger"
        ? points.find((p) => p.list === TRIGGERS)
        : after !== null && own !== null
          ? points.find((p) => p.list === own.list && p.index === own.index + 1)
          : after !== null && present.some((t) => t.id === after)
            ? points.find((p) => p.list === MAIN && p.index === 0)
            : points.filter((p) => p.list === MAIN).at(-1);
    if (point === undefined) {
      setStatus(text(lang, "editor.insertFailed", { step: block.name }));
    } else {
      insert(point, block);
    }
  };
  // A pick that waited for the open step to be left runs on the definition after it.
  const [pending, setPending] = useState<{ readonly block: BlockChoice; readonly after: string } | null>(null);
  useEffect(() => {
    if (pending !== null) {
      setPending(null);
      pickNow(pending.block, pending.after);
    }
    // pickNow reads the definition of this render, which is the one after the leave.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pending]);
  const pickBlock = (block: BlockChoice): void => {
    if (configuring !== null && !readOnly && trial === null) {
      const after = configuring.id;
      leave({ to: null, then: () => setPending({ block, after }) });
      return;
    }
    pickNow(block, null);
  };

  // The width of the canvas's box: in the focus view a column too narrow for
  // cards at a readable scale shows the steps as a list instead.
  const view = useRef<HTMLDivElement>(null);
  const [viewWidth, setViewWidth] = useState(0);
  useEffect(() => {
    const element = view.current;
    if (element === null || typeof ResizeObserver === "undefined") {
      return undefined;
    }
    const observer = new ResizeObserver(([entry]) => setViewWidth(Math.round(entry?.contentRect.width ?? 0)));
    observer.observe(element);
    return () => observer.disconnect();
  }, [wide]);
  const narrowContext = viewWidth > 0 && viewWidth < CONTEXT_MIN;
  const aroundOf = (id: string): string[] => {
    const around = flowNeighbours(definition, id);
    return [around.before, around.after].filter((x): x is string => x !== null);
  };

  /** Opens "Weitere Einstellungen" and takes the person to one of its fields. */
  const toSetting = (field: string): void => {
    leave({
      to: null,
      focus: null,
      then: () => {
        // The panel shows at once, so its field can take the focus.
        flushSync(() => setMoreOpen(true));
        flash(root.current?.querySelector<HTMLElement>(`#${field}`));
      },
    });
  };
  // A reason of the release check beside the submission asks for its place (feedback 2026-12-30).
  const jumpTo = useRef<(request: JumpRequest) => void>(() => undefined);
  jumpTo.current = (request: JumpRequest): void => {
    if (isCompliance(request)) {
      toSetting(complianceField(request));
    } else if (IDENTITY_CODES.has(request.code)) {
      toSetting("flow-identity");
    } else {
      const found = refusedUnseen(definition, [request.code], request.path, [], blocks, lang)[0];
      if (found !== undefined && found.step !== "") {
        goTo(found.step, found.field === "" ? null : found.field);
      }
    }
  };
  useEffect(() => {
    const at = root.current;
    if (at === null) {
      return undefined;
    }
    const heard = (event: Event): void => jumpTo.current((event as CustomEvent<JumpRequest>).detail);
    at.addEventListener(JUMP_EVENT, heard);
    return () => at.removeEventListener(JUMP_EVENT, heard);
  }, []);
  // The panel stays inside the window, also beside a button at its right edge (feedback 2026-12-30).
  const morePanel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const panel = morePanel.current;
    if (!moreOpen || panel === null) {
      return undefined;
    }
    const place = (): void => fitPanel(panel, window.innerWidth);
    place();
    window.addEventListener("resize", place);
    return () => window.removeEventListener("resize", place);
  }, [moreOpen]);

  const meta = (definition.metadata ?? {}) as Record<string, unknown>;
  const title = typeof meta.title === "string" && meta.title.trim() !== "" ? meta.title : String(meta.name ?? "");
  const togglePalette = (open: boolean): void => {
    setPaletteOpen(open);
    remember(PALETTE_KEY, open);
  };
  const spec = (definition.spec ?? {}) as Record<string, unknown>;
  // "Weitere Einstellungen" of the workflow: a real button whose name is its
  // visible text, and the panel it opens below it.
  const more = (
    <div className="flow-editor-more">
      <button
        type="button"
        className={`${classes.btn} flow-editor-tool`}
        data-pk-variant="ghost"
        aria-expanded={moreOpen}
        aria-controls="flow-editor-more-body"
        title={text(lang, "editor.more")}
        onClick={() => setMoreOpen(!moreOpen)}
      >
        <Icon name="settings" size="sm" />
        <span className="flow-editor-tool-label">{text(lang, "editor.more")}</span>
      </button>
      <div id="flow-editor-more-body" ref={morePanel} className="flow-editor-more-body" hidden={!moreOpen}>
        <IdentityField
          lang={lang}
          definition={definition}
          accounts={accounts}
          readOnly={readOnly}
          onChoose={(next, who) => commit(next, text(lang, "editor.identityChanged", { who }), null)}
        />
        <WorkflowSettings
          key={JSON.stringify([spec.on_failure, spec.timeout, spec.concurrency, spec.ui, (definition.metadata as Record<string, unknown> | undefined)?.labels])}
          lang={lang}
          definition={definition}
          workflows={workflows}
          readOnly={readOnly}
          onApply={(next) => commit(next, text(lang, "settings.changed"), null)}
        />
        <ComplianceFields lang={lang} definition={definition} readOnly={readOnly} onApply={(next) => commit(next, text(lang, "compliance.changed"), null)} />
      </div>
    </div>
  );

  // The steps for the step finder: the triggers, then the steps in their order.
  const foundSteps = (): FoundStep[] =>
    [...triggersOf(definition).map((t) => String(t.id ?? "")), ...stepIds(definition)]
      .filter((id) => id !== "")
      .map((id) => ({ id, title: label(id), block: actions.look?.(id)?.block ?? "", problems: actions.problems(id) }));

  // The toolbar holds the actions of the draft in both layouts at the same
  // place of the tree: a change of the width keeps them (and an open dialog of
  // theirs, which returns the focus to its opener) mounted.
  const toolbar = (
    <div className="flow-editor-toolbar">
      <div className="flow-editor-title">
        <span className="flow-editor-title-symbol">
          <Icon name="flow" />
        </span>
        <div className="flow-editor-title-text">
          <h2 className="truncate">{title}</h2>
          {saveState}
        </div>
      </div>
      <div className="flow-editor-tools">
        {wide && <StepFinder lang={lang} steps={foundSteps} onPick={(id) => actions.configure(id)} />}
        {wide && !readOnly && (
          <>
            <button
              type="button"
              className={`${classes.btn} flow-editor-tool`}
              data-pk-variant="ghost"
              disabled={history.past.length === 0}
              aria-keyshortcuts="Control+Z Meta+Z"
              title={text(lang, "editor.undo")}
              onClick={() => travelAsking(true)}
            >
              <Icon name="undo-2" size="sm" />
              <span className="flow-editor-tool-label" data-symbol-only="">{text(lang, "editor.undo")}</span>
            </button>
            <button
              type="button"
              className={`${classes.btn} flow-editor-tool`}
              data-pk-variant="ghost"
              disabled={history.future.length === 0}
              aria-keyshortcuts="Control+Shift+Z Meta+Shift+Z"
              title={text(lang, "editor.redo")}
              onClick={() => travelAsking(false)}
            >
              <span className="flow-editor-redo-icon">
                <Icon name="undo-2" size="sm" />
              </span>
              <span className="flow-editor-tool-label" data-symbol-only="">{text(lang, "editor.redo")}</span>
            </button>
          </>
        )}
        {wide && (
          <button
            type="button"
            className={`${classes.btn} flow-editor-tool`}
            data-pk-variant="ghost"
            aria-pressed={compact}
            title={text(lang, "editor.compact")}
            onClick={() => {
              remember(COMPACT_KEY, !compact);
              setCompact(!compact);
            }}
          >
            <Icon name="menu" size="sm" />
            <span className="flow-editor-tool-label">{text(lang, "editor.compact")}</span>
          </button>
        )}
        {wide && (
          <button
            type="button"
            className={`${classes.btn} flow-editor-tool`}
            data-pk-variant="ghost"
            aria-pressed={source}
            title={text(lang, "editor.source")}
            onClick={() => {
              // The source shows the whole definition: an open step is left first.
              const show = () => setSource(!source);
              if (configuring !== null) {
                leave({ to: null, then: show });
              } else {
                show();
              }
            }}
          >
            <Icon name="code" />
            <span className="flow-editor-tool-label">{text(lang, "editor.source")}</span>
          </button>
        )}
        {wide && more}
        {wide && !readOnly && moving !== null && (
          <button type="button" className={classes.btn} data-focus="move-cancel" onClick={() => {
            setFocus(`actions:${moving}`);
            setMoving(null);
          }}>
            {text(lang, "editor.moveCancel")}
          </button>
        )}
      </div>
      {draftActions}
    </div>
  );

  // Below the width of the editor the fixed sentence and a link back replace a
  // layout that cannot be operated; the draft and its history stay in place.
  if (!wide) {
    return (
      <div className="flow-editor flow-editor-narrow" ref={root}>
        {/* The place of the wide layout's warning: the toolbar stays second. */}
        {null}
        {toolbar}
        <Alert tone="info">
          <Message>{text(lang, "editor.narrow")}</Message>
        </Alert>
        <p>
          <a href={back}>{text(lang, "editor.back")}</a>
        </p>
      </div>
    );
  }

  // The focus view (ADR 0213): the settings of one step take most of the
  // window; the canvas narrows to a column of context beside them and the
  // palette folds to its rail, without changing the folding the person chose.
  const focusing = configuring !== null && !readOnly;
  const order = walkOrder(definition);
  const near = (id: string | null): Neighbour | null => (id === null || id === "" ? null : { id, label: label(id) });
  const side = focusing ? (
    <div className="flow-editor-side">
      <button
        type="button"
        className={`${classes.btn} flow-editor-context-toggle`}
        data-pk-variant="ghost"
        aria-pressed={contextShown}
        onClick={() => setContextShown(!contextShown)}
      >
        <Icon name={contextShown ? "sidebar-collapse" : "sidebar-expand"} size="sm" />
        {text(lang, contextShown ? "editor.contextHide" : "editor.contextShow")}
      </button>
      <Configure
        // A change of the step itself (an undo) starts the form afresh; a note does not.
        key={`${configuring.id}:${configuring.mount ?? 0}`}
        lang={lang}
        definition={definition}
        blocks={blocks}
        connections={connections}
        manageConnections={manageConnections}
        problems={problems}
        workflows={workflows.filter((w) => w.workflow !== meta.name)}
        target={configuring}
        label={label(configuring.id)}
        look={actions.look?.(configuring.id)}
        neighbours={(() => {
          const around = flowNeighbours(definition, configuring.id);
          return { before: near(around.before), after: near(around.after) };
        })()}
        nav={(() => {
          const at = order.indexOf(configuring.id);
          return { prev: near(at > 0 ? (order[at - 1] ?? null) : null), next: near(at >= 0 ? (order[at + 1] ?? null) : null) };
        })()}
        subjectLabel={subjectLabel}
        caseName={(() => {
          const list = findStep(definition, configuring.id)?.list ?? "";
          return ifElseLane(definition, list) !== null || /\/(cases\/\d+\/steps|default)$/.test(list) ? laneTitle(list) || undefined : undefined;
        })()}
        handle={formHandle}
        evaluate={evaluate}
        input={trial?.input ?? null}
        onGo={(id) => leave({ to: id })}
        onNote={() => setNoting(configuring.id)}
        onApply={(next) => {
          const id = configuring.id;
          const then = afterApply.current;
          afterApply.current = null;
          commit(next, text(lang, "editor.settingsSaved", { step: label(id) }), then === null ? `actions:${id}` : null);
          if (then === null) {
            setConfiguring(null);
            if (next === definition) {
              setFocus(`actions:${id}`);
            }
          } else {
            arrive(then);
          }
        }}
        onCancel={() => {
          setFocus(`actions:${configuring.id}`);
          setConfiguring(null);
        }}
      />
    </div>
  ) : null;

  return (
    <div className="flow-editor" ref={root} data-trial={trial === null ? undefined : ""} data-compact={compact ? "" : undefined}>
      {lockedBy !== null && (
        <Alert tone="warning">
          <Message>{text(lang, "editor.lockedBy", { name: lockedBy })}</Message>
        </Alert>
      )}
      {toolbar}
      <p role="status" className={classes.srOnly}>{status}</p>
      <div className="flow-editor-body" data-palette={!readOnly && paletteOpen && !focusing ? "open" : "closed"} data-focus={focusing ? "" : undefined}>
        {!readOnly &&
          trial === null &&
          (paletteOpen && !focusing ? (
            <Palette lang={lang} blocks={fit.now} later={fit.later} hidden={hidden} onHide={() => togglePalette(false)} onPick={pickBlock} />
          ) : (
            <div className="flow-editor-rail">
              <button
                type="button"
                className={`${classes.btn} flow-editor-icon-btn`}
                data-pk-variant="primary"
                aria-label={text(lang, "editor.paletteShow")}
                title={text(lang, "editor.paletteShow")}
                aria-expanded={focusing ? paletteOver : undefined}
                aria-controls={focusing && paletteOver ? "flow-editor-palette-over" : undefined}
                // In the focus view the palette lies over the context column
                // for a while; the folding the person chose stays as it is.
                onClick={() => (focusing ? setPaletteOver(!paletteOver) : togglePalette(true))}
              >
                <Icon name="plus" />
              </button>
            </div>
          ))}
        {focusing && paletteOver && (
          <div id="flow-editor-palette-over" className="flow-editor-palette-over" ref={paletteOverBox}>
            <Palette lang={lang} blocks={fit.now} later={fit.later} hidden={hidden} onHide={closePaletteOver} onPick={pickBlock} />
          </div>
        )}
        <div className="flow-editor-stage" data-side={side === null ? undefined : "focus"} data-context={side !== null && contextShown ? "shown" : undefined}>
          <div className="flow-editor-view" ref={view}>
          {source ? (
            <SourceView
              lang={lang}
              definition={forStorage(definition)}
              name={nameOf(definition)}
              onApply={
                readOnly || trial !== null
                  ? undefined
                  : (next) => {
                      // A text that still has problems is taken, but never reported as a success.
                      const taken = withElse(next);
                      const open = checkDefinition(taken, blocks, lang, former).some((p) => p.warning !== true);
                      commit(taken, text(lang, open ? "source.appliedProblems" : "source.applied"), null);
                    }
              }
            />
          ) : focusing && narrowContext ? (
            // A context column too narrow for readable cards shows the steps as a list.
            <Outline definition={definition} actions={actions} />
          ) : (
            <Canvas definition={definition} actions={actions} dense={compact} focus={focusing ? { id: configuring.id, around: aroundOf(configuring.id) } : null} />
          )}
          {chooser !== null && (
            <Chooser
              lang={lang}
              blocks={fit.now.filter((b) => b.kind === (chooser.list === TRIGGERS ? "trigger" : "step"))}
              later={chooser.list === TRIGGERS ? [] : fit.later}
              onChoose={(block) => insert(chooser, block)}
              onClose={() => {
                setChooser(null);
                setFocus(pointKey(chooser));
              }}
            />
          )}
          {replacing !== null && (
            <Chooser
              lang={lang}
              title={text(lang, "editor.replaceTriggerTitle", { step: label(replacing) })}
              // The trigger in place is no choice: it would only lose its settings.
              blocks={blocks.filter((b) => b.kind === "trigger" && b.type !== triggersOf(definition).find((t) => t.id === replacing)?.type)}
              onChoose={(block) => askTrigger({ id: replacing, block })}
              onClose={() => {
                setFocus(`actions:${replacing}`);
                setReplacing(null);
              }}
            />
          )}
          {asking !== null && (
            <ConfirmTrigger
              lang={lang}
              name={label(asking.id)}
              block={asking.block?.name ?? null}
              lost={losses(asking, planTrigger(asking)?.next ?? definition)}
              onConfirm={() => changeTrigger(asking)}
              onCancel={() => {
                setFocus(`actions:${asking.id}`);
                setAsking(null);
              }}
            />
          )}
          {guarding !== null && (
            <GuardForm
              lang={lang}
              step={label(guarding)}
              canEnd={endBlock !== undefined && !insideBatch(definition, findStep(definition, guarding)?.list ?? "")}
              onConfirm={(mode) => guard(guarding, mode)}
              onCancel={() => {
                setFocus(`actions:${guarding}`);
                setGuarding(null);
              }}
            />
          )}
          {unguarding !== null && (
            <Confirm
              lang={lang}
              action="editor.unguard"
              title={text(lang, "editor.unguardAsk", { step: guardedLabel(unguarding) })}
              confirm={text(lang, "editor.unguardConfirm")}
              onConfirm={() => unguard(unguarding)}
              onCancel={() => {
                setFocus(`actions:${unguarding}`);
                setUnguarding(null);
              }}
            >
              <p>{guardSteps(findStep(definition, unguarding)?.step ?? {}) === 1 ? text(lang, "editor.unguardLosesOne") : text(lang, "editor.unguardLoses", { n: String(guardSteps(findStep(definition, unguarding)?.step ?? {})) })}</p>
              <p>{text(lang, "editor.undoPossible")}</p>
            </Confirm>
          )}
          {leaving !== null && configuring !== null && (
            <LeaveDialog
              lang={lang}
              step={label(configuring.id)}
              onApply={() => {
                // The form applies its changes and the editor then goes on; a form that refuses stays.
                afterApply.current = leaving.discardOnly === true ? { to: leaving.to, ...(leaving.field === undefined ? {} : { field: leaving.field }) } : leaving;
                setLeaving(null);
                if (formHandle.current?.apply() !== true) {
                  afterApply.current = null;
                }
              }}
              onDiscard={() => arrive(leaving)}
              onBack={() => setLeaving(null)}
            />
          )}
          {noting !== null && (
            <NoteForm
              lang={lang}
              step={label(noting)}
              initial={noteOf(definition, noting)}
              onSave={(note) => {
                setNoting(null);
                commit(setNote(definition, noting, note), text(lang, "editor.noteSaved", { step: label(noting) }), `actions:${noting}`);
              }}
              onCancel={() => {
                setNoting(null);
                setFocus(`actions:${noting}`);
              }}
            />
          )}
          </div>
          <div className="flow-editor-problems-dock">
            <Problems
              lang={lang}
              problems={problems}
              unsaved={unsaved}
              onJump={(p: Problem) => {
                // Without a trigger the way out is the block choice at its insert point.
                // Every way out of an open step asks first when it holds changes.
                if (p.code === "FLOW-TRIGGER-MISSING") {
                  leave({ to: null, focus: null, then: () => setChooser(insertPoints(definition).find((point) => point.list === TRIGGERS) ?? null) });
                } else if (IDENTITY_CODES.has(p.code)) {
                  // The identity is a setting of the workflow, not of the trigger.
                  toSetting("flow-identity");
                } else if (p.field.startsWith("lane:")) {
                  // An empty lane: the way out is its insert point.
                  leave({ to: null, focus: `point:${p.field.slice("lane:".length)}:0` });
                } else {
                  goTo(p.step, p.field);
                }
              }}
            />
          </div>
          {side}
        </div>
      </div>
      {trial !== null && (
        <TrialPanel
          lang={lang}
          shown={trial}
          label={label}
          inspected={inspected}
          onInspect={setInspected}
          replay={replay}
          onReplay={setReplay}
          onKeep={readOnly ? undefined : (step, output) => commit(withTestData(definition, step, output), text(lang, "trial.kept"), null)}
          keeps={(step) => takesTestData(findStep(definition, step)?.step)}
          onClose={closeTrial}
          onEdit={readOnly ? undefined : (id) => {
            closeTrial();
            openStep(id);
          }}
          {...(onRerun === undefined || readOnly ? {} : { onRerun })}
        />
      )}
    </div>
  );
}

/** The value of the field: `caller`, `owner` or the account of a service run. */
function identityOf(definition: Definition): string {
  const spec = (definition.spec ?? {}) as Record<string, unknown>;
  const runAs = (spec.run_as ?? {}) as Record<string, unknown>;
  if (runAs.mode === "owner") {
    return "owner";
  }
  return runAs.mode === "service" && typeof runAs.identity === "string" ? runAs.identity : "caller";
}

/** A top-level block that runs as the declared account (AR-06, ADR 0092). */
function hasServiceSection(spec: Record<string, unknown>): boolean {
  const steps = Array.isArray(spec.steps) ? (spec.steps as unknown[]) : [];
  return steps.some((step) => {
    const s = (step ?? {}) as Record<string, unknown>;
    return typeof s.type === "string" && s.type.split("@")[0] === "block" && s.as === "service";
  });
}

/** `run_as` with only mode and identity changed. The starting person keeps
 * the account of a following 'service' section and names none without one. */
function withIdentity(definition: Definition, value: string): Definition {
  const spec = (definition.spec ?? {}) as Record<string, unknown>;
  const runAs = { ...((spec.run_as ?? {}) as Record<string, unknown>) };
  if (value === "caller") {
    runAs.mode = "caller";
    if (!hasServiceSection(spec)) {
      delete runAs.identity;
    }
  } else if (value === "owner") {
    // The owner's own account, also for a schedule or an event (ADR 0214).
    runAs.mode = "owner";
    delete runAs.identity;
  } else {
    runAs.mode = "service";
    runAs.identity = value;
  }
  return { ...definition, spec: { ...spec, run_as: runAs } };
}

// "Weitere Einstellungen › Identität" (FL-14, oberflaeche 6.1; ADR 0169): the
// person who starts the run or one of the accounts flow-api offers the person.
// An account the draft names that the person may not use stays visible but
// cannot be chosen (FLO-27-A5); flow-api refuses it on save all the same.
function IdentityField(props: {
  readonly lang: Language;
  readonly definition: Definition;
  readonly accounts: readonly string[];
  readonly readOnly: boolean;
  readonly onChoose: (next: Definition, who: string) => void;
}): ReactElement {
  const { lang, definition, accounts, readOnly, onChoose } = props;
  const current = identityOf(definition);
  const named = (value: string): string =>
    value === "caller"
      ? text(lang, "editor.identityPerson")
      : value === "owner"
        ? text(lang, "editor.identityOwner")
        : text(lang, "editor.identityAccount", { account: value });
  const foreign = current !== "caller" && current !== "owner" && !accounts.includes(current);
  return (
    <div className={classes.field}>
      <label htmlFor="flow-identity">{text(lang, "editor.identity")}</label>
      <select
        id="flow-identity"
        aria-describedby="flow-identity-hint"
        value={current}
        disabled={readOnly}
        onChange={(event) => {
          const value = event.target.value;
          onChoose(withIdentity(definition, value), named(value));
        }}
      >
        <option value="caller">{named("caller")}</option>
        <option value="owner">{named("owner")}</option>
        {foreign && (
          <option value={current} disabled>
            {text(lang, "editor.identityForeign", { account: current })}
          </option>
        )}
        {accounts.map((account) => (
          <option key={account} value={account}>
            {named(account)}
          </option>
        ))}
      </select>
      <p id="flow-identity-hint">{text(lang, "editor.identityHint")}</p>
      {current === "owner" && (
        <p>
          {text(lang, "editor.identityOwnerGrant")} <a href="/delegation">{text(lang, "editor.identityOwnerLink")}</a>
        </p>
      )}
    </div>
  );
}

/** The preview of the form of a form trigger or form step (FLO-10-A1); nothing for other steps. */
function Preview(props: { readonly lang: Language; readonly definition: Definition; readonly id: string }): ReactElement | null {
  const form = formOf(props.definition, props.id);
  // A new form starts the preview afresh: values typed into another form do not carry over.
  return form === null ? null : <FormPreview key={`${props.id}:${JSON.stringify(form.schema)}`} lang={props.lang} form={form} />;
}

/** Where the focus view goes when the open step is left: another step, or the canvas; then what follows. */
interface Leave {
  readonly to: string | null;
  /** The field of the step `to` to go to. */
  readonly field?: string | null;
  /** Where the focus goes back on the canvas; null for none (`then` places it), else the card of the step left. */
  readonly focus?: string | null;
  readonly then?: () => void;
  /** `then` runs only when the changes are discarded (an undo after "Übernehmen" would take back that change). */
  readonly discardOnly?: true;
}

function Configure(props: {
  readonly lang: Language;
  readonly definition: Definition;
  readonly blocks: readonly BlockChoice[];
  readonly connections: readonly (string | UsableConnection)[];
  readonly manageConnections?: boolean;
  readonly problems: readonly Problem[];
  readonly workflows: readonly Workflow[];
  readonly target: { readonly id: string; readonly field: string | null; readonly seq?: number | undefined };
  readonly label: string;
  readonly evaluate?: Evaluate | undefined;
  /** The input of the last trial run, the trigger data of the preview. */
  readonly input?: Readonly<Record<string, unknown>> | null;
  readonly look?: StepLook | undefined;
  readonly neighbours: { readonly before: Neighbour | null; readonly after: Neighbour | null };
  readonly nav: { readonly prev: Neighbour | null; readonly next: Neighbour | null };
  readonly subjectLabel: (subject: string) => string;
  readonly caseName?: string | undefined;
  readonly handle: { current: FormHandle | null };
  readonly onGo: (id: string) => void;
  readonly onNote: () => void;
  readonly onApply: (next: Definition) => void;
  readonly onCancel: () => void;
}): ReactElement | null {
  const { id } = props.target;
  const ask = props.evaluate;
  const step = findStep(props.definition, id)?.step ?? triggersOf(props.definition).find((t) => t.id === id);
  const block = props.blocks.find((b) => b.type === step?.type);
  if (step === undefined) {
    return null;
  }
  const key = block === undefined ? "input" : settingsKey(block);
  const fields = block === undefined ? [] : fieldsOf(block.schema, props.lang);
  // A trigger's own data is not offered for its own settings.
  const timed = block !== undefined && isSchedule(block.type);
  const isBranch = typeof step.type === "string" && step.type.startsWith("switch@");
  // A branch also asks for the decision of an approval before it.
  const decisions = isBranch
    ? stepIds(props.definition)
        .map((other) => findStep(props.definition, other)?.step)
        .filter((other) => other !== undefined && typeof other.type === "string" && other.type.startsWith("approval@"))
        .map((other) => ({
          reference: `\${${stepPath(String(other?.id ?? ""))}.output.decision}`,
          label: text(props.lang, "branch.decision", { step: typeof other?.title === "string" && other.title !== "" ? other.title : String(other?.id ?? "") }),
          sample: Array.isArray(other?.outcomes) && typeof other.outcomes[0] === "string" ? other.outcomes[0] : "approve",
        }))
    : [];
  const isTrigger = triggersOf(props.definition).some((t) => t.id === id);
  // The values of the trigger and of the steps that run before this one.
  const before = isTrigger ? [] : valuesBefore(props.definition, id, props.blocks, props.lang);
  const offered = new Set(decisions.map((d) => d.reference));
  const sources = before.filter((s) => !offered.has(s.reference));
  const outputs = isTrigger ? undefined : outputsOf(props.definition, id, props.blocks, props.lang);
  // A step of a provider or link may name a connection (its account or
  // secret, e.g. a signed webhook), and only one of that provider: the
  // release refuses another (FLOW-REL-CONNECTION-PROVIDER). A built-in
  // block and the schedule have none.
  const stored = typeof step.connection === "string" ? step.connection : "";
  const typeName = String(step.type ?? "");
  const connects = PROVIDER_TYPE_PATTERN.test(typeName) && !timed;
  const provider = typeName.split("/", 1)[0] ?? "";
  const options = props.connections.flatMap((c) => (typeof c === "string" ? [c] : c.provider === "" || c.provider === provider ? [c.name] : []));
  // A block that acts through a connection says so when the folder has none of its provider.
  const choice = !connects || (options.length === 0 && stored === "" && block?.connects !== true) ? null : { options, value: stored, manage: props.manageConnections === true };
  const located = findStep(props.definition, id);
  const condition = conditionRule({ type: String(step.type ?? ""), stored: step.when !== undefined, trigger: isTrigger, list: located?.list ?? TRIGGERS });
  const failure = failureRule({ type: String(step.type ?? ""), trigger: isTrigger, effect: block?.effect });
  const look = props.look;
  const sender = /^llm(\.tools)?@/.test(typeName) ? sentBy(props.definition, id, props.blocks) : null;
  // Who may start a trigger a person starts names the fields the start asks for (spec E Q1).
  const asksStart = isTrigger && typeof step.type === "string" && /^(manual|api|mcp)@\d+$/.test(step.type);
  return (
    <StepForm
      handle={props.handle}
      head={{
        symbol: look?.symbol ?? symbolOf(block),
        group: look?.group ?? groupOf(block),
        block: block?.name ?? (look?.block !== undefined && look.block !== "" ? look.block : String(step.type ?? "")),
        description: block?.description,
        neighbours: props.neighbours,
      }}
      nav={props.nav}
      onGo={props.onGo}
      onNote={props.onNote}
      condition={condition}
      caseName={condition.inCase === true ? props.caseName : undefined}
      failure={failure}
      guarded={look?.guarded === true && step.on_error !== "continue"}
      // A trigger with fields of its own (a form) would show the catalogue's example of other fields.
      example={isTrigger && ownFields(step.input_schema) ? undefined : block?.example}
      steers={typeof step.type === "string" && onlySteers(step.type)}
      subjectLabel={props.subjectLabel}
      preview={<Preview lang={props.lang} definition={props.definition} id={id} />}
      startFields={asksStart ? { schema: step.input_schema } : undefined}
      connection={choice}
      lang={props.lang}
      step={props.label}
      title={typeof step.title === "string" ? step.title : ""}
      titleHint={typeName === "approval@1" ? text(props.lang, "editor.approvalTitleHint") : undefined}
      fields={fields}
      values={settingsOf(step, key)}
      problems={props.problems.filter((p) => p.step === id)}
      focus={props.target.field}
      focusSeq={props.target.seq}
      sources={[...decisions, ...sources]}
      outputs={outputs}
      outputTitles={propertyTitles(block?.output, props.lang)}
      outputsFrom={typeof block?.output?.["x-properties-from"] === "string" ? block.output["x-properties-from"] : undefined}
      schedule={timed}
      suggestions={block?.type.startsWith("subflow@") === true ? { workflow: props.workflows.map((w) => ({ value: w.workflow, label: w.title })) } : undefined}
      remarks={sender === null ? undefined : { company_memory: text(props.lang, "editor.companyMemorySent", { step: sender }) }}
      branch={isBranch ? branchDraft(step) : undefined}
      expert={block?.kind === "trigger" || isTrigger ? undefined : expertDraft(step)}
      start={isTrigger ? { when: step.when, sources: ownTriggerSources(props.definition, id, props.blocks, props.lang) } : undefined}
      testData={block?.kind === "trigger" || isTrigger || !takesTestData(step) ? undefined : { value: testDataOf(step) }}
      evaluate={ask === undefined ? undefined : (template) => ask(template, contextOf(props.definition, sources, props.input ?? null))}
      onApply={(title, values, connection, extras) => {
        const cases = extras?.branch;
        const expert = extras?.expert;
        const start = extras?.start;
        const starting = extras?.startFields;
        const base = extras?.testData === undefined ? props.definition : withTestData(props.definition, id, extras.testData.value);
        const named = updateStep(base, id, (s) => {
          if (title === "") {
            delete s.title;
          } else {
            s.title = title;
          }
          if (choice !== null) {
            if (connection === "") {
              delete s.connection;
            } else {
              s.connection = connection;
            }
          }
          if (expert !== undefined) {
            for (const name of EXPERT_NAMES) {
              delete s[name];
            }
            Object.assign(s, structuredClone(expert));
          }
          if (starting !== undefined) {
            if (starting.schema === undefined) {
              delete s.input_schema;
            } else {
              s.input_schema = structuredClone(starting.schema);
            }
          }
          if (start !== undefined) {
            if (start.when === undefined) {
              delete s.when;
            } else {
              s.when = start.when;
            }
          }
          // The cases keep their steps; "Sonst" keeps its steps while it stays.
          if (cases !== undefined) {
            // The steps of a case come from the stored step, so a change on the
            // canvas while the form was open stays; a new case brings its own.
            const stored = Array.isArray(s.cases) ? s.cases : [];
            s.cases = cases.cases.map((c) => {
              const was = c.origin === undefined ? undefined : stored[c.origin];
              const steps = was !== null && typeof was === "object" && Array.isArray((was as Record<string, unknown>).steps) ? (was as Record<string, unknown>).steps : c.steps;
              return { when: c.when, steps: structuredClone(steps) };
            });
            // "Sonst" goes only with the steps it had when the form opened:
            // steps moved into it on the canvas meanwhile keep it.
            const opened = new Set(cases.otherwiseIds ?? []);
            const keptOtherwise = Array.isArray(s.default) && s.default.some((st) => !opened.has(String((st as Record<string, unknown> | null)?.id ?? "")));
            if (!cases.otherwise && !keptOtherwise) {
              delete s.default;
            } else if (!Array.isArray(s.default)) {
              s.default = [];
            }
          }
        });
        // Only the block's own fields are written, on the step never its id or type.
        const names = [...fields.map((f) => f.name), ...(timed ? ["cron", "timezone"] : [])];
        props.onApply(Object.keys(values).length === 0 ? named : withValues(named, id, key, values, names));
      }}
      onCancel={props.onCancel}
    />
  );
}

// Up to this many blocks the chooser is a plain list, without search and groups.
const CHOOSER_PLAIN = 8;

function Chooser(props: {
  readonly lang: Language;
  /** The name of the dialog, shown as its heading; "Baustein wählen" (not shown) by default. */
  readonly title?: string;
  readonly blocks: readonly BlockChoice[];
  /** Blocks that need something the workflow does not bring yet; listed last, with what is missing. */
  readonly later?: readonly Later[];
  readonly onChoose: (block: BlockChoice) => void;
  readonly onClose: () => void;
}): ReactElement {
  const box = useRef<HTMLDivElement>(null);
  const heading = useId();
  const [query, setQuery] = useState("");
  // Many blocks are searched and grouped as in the palette; a few stay a plain list.
  const later = props.later ?? [];
  const searchable = props.blocks.length + later.length > CHOOSER_PLAIN;
  const laterHits = searchBlocks(later.map((l) => l.block), query);
  useEffect(() => box.current?.querySelector<HTMLElement>("input, button")?.focus(), []);
  const named = props.title === undefined ? { "aria-label": text(props.lang, "editor.chooseBlock") } : { "aria-labelledby": heading };
  const groups = searchable ? groupBlocks(searchBlocks(props.blocks, query)) : [{ group: "", source: undefined, blocks: props.blocks }];
  const hits = groups.flatMap((g) => g.blocks);
  const choice = (block: BlockChoice) => (
    <li key={block.type}>
      <button type="button" className={`${classes.btn} flow-editor-choice`} title={block.description} onClick={() => props.onChoose(block)}>
        <Icon name={symbolOf(block)} />
        {block.name}
      </button>
    </li>
  );
  return (
    <div ref={box} className="flow-editor-popover" role="dialog" {...named} onKeyDown={arrowKeys}>
      {props.title !== undefined && <h2 id={heading}>{props.title}</h2>}
      {searchable && (
        <div className={classes.field}>
          <label htmlFor={`${heading}-search`}>{text(props.lang, "editor.search")}</label>
          <input
            id={`${heading}-search`}
            type="search"
            maxLength={100}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              // Enter takes the first hit.
              const first = hits[0];
              if (e.key === "Enter" && first !== undefined) {
                e.preventDefault();
                props.onChoose(first);
              }
            }}
          />
        </div>
      )}
      {props.blocks.length === 0 && later.length === 0 ? (
        <p>{text(props.lang, "editor.noBlocks")}</p>
      ) : hits.length === 0 && laterHits.length === 0 ? (
        <p role="status">{text(props.lang, "editor.noHits")}</p>
      ) : searchable ? (
        groups.map(({ group, source, blocks }) => (
          <section key={`${group}-${source ?? ""}`} aria-labelledby={`${heading}-${group}-${source ?? ""}`}>
            <h3 id={`${heading}-${group}-${source ?? ""}`}>{source === undefined ? text(props.lang, `editor.group.${group}` as TextKey) : sourceHeading(props.lang, source)}</h3>
            <ul>{blocks.map(choice)}</ul>
          </section>
        ))
      ) : (
        <ul>{props.blocks.map(choice)}</ul>
      )}
      {laterHits.length > 0 && (
        <details className="flow-editor-palette-later" open={query.trim() !== "" ? true : undefined}>
          <summary>{text(props.lang, "editor.later.title", { n: String(laterHits.length) })}</summary>
          {(["file", "data"] as const)
            .filter((need) => later.some((l) => l.need === need && laterHits.includes(l.block)))
            .map((need) => (
              <section key={need} aria-labelledby={`${heading}-later-${need}`}>
                <p id={`${heading}-later-${need}`}>{text(props.lang, `editor.later.${need}` as TextKey)}</p>
                <ul>{later.filter((l) => l.need === need && laterHits.includes(l.block)).map((l) => choice(l.block))}</ul>
              </section>
            ))}
        </details>
      )}
      <button type="button" className={classes.btn} onClick={props.onClose}>
        {text(props.lang, "editor.close")}
      </button>
    </div>
  );
}

// "Änderungen übernehmen?" (ADR 0213): the focus view is left with changes
// not applied yet. Nothing is lost without the person's choice; "Zurück"
// has the default focus and Escape means it too.
function LeaveDialog(props: {
  readonly lang: Language;
  readonly step: string;
  readonly onApply: () => void;
  readonly onDiscard: () => void;
  readonly onBack: () => void;
}): ReactElement {
  const back = useRef<HTMLButtonElement>(null);
  const heading = useId();
  useEffect(() => back.current?.focus(), []);
  return (
    <Dialog labelledBy={heading} onCancel={props.onBack} testId="leave-backdrop">
      <h2 id={heading}>{text(props.lang, "inspector.leaveTitle")}</h2>
      <p>{text(props.lang, "inspector.leaveText", { step: props.step })}</p>
      <div className={classes.dialogActions}>
        <button ref={back} type="button" className={classes.btn} data-pk-variant="secondary" onClick={props.onBack}>
          {text(props.lang, "inspector.leaveBack")}
        </button>
        <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={props.onDiscard}>
          {text(props.lang, "inspector.leaveDiscard")}
        </button>
        <button type="button" className={classes.btn} data-pk-variant="primary" onClick={props.onApply}>
          {text(props.lang, "inspector.leaveApply")}
        </button>
      </div>
    </Dialog>
  );
}

function NoteForm(props: {
  readonly lang: Language;
  readonly step: string;
  readonly initial: string;
  readonly onSave: (note: string) => void;
  readonly onCancel: () => void;
}): ReactElement {
  const [note, setNote] = useState(props.initial);
  const field = useRef<HTMLTextAreaElement>(null);
  useEffect(() => field.current?.focus(), []);
  const save = (event: FormEvent) => {
    event.preventDefault();
    props.onSave(note);
  };
  const title = text(props.lang, "editor.noteTitle", { step: props.step });
  return (
    <form className="flow-editor-popover" role="dialog" aria-label={title} onSubmit={save}>
      <div className={classes.field}>
        <label htmlFor="flow-editor-note">{text(props.lang, "editor.noteLabel")}</label>
        <textarea
          id="flow-editor-note"
          ref={field}
          maxLength={NOTE_MAX}
          rows={4}
          value={note}
          onChange={(event) => setNote(event.target.value)}
        />
      </div>
      <div className={classes.formActions}>
        <button type="submit" className={classes.btn}>
          {text(props.lang, "editor.noteSave")}
        </button>
        <button type="button" className={classes.btn} onClick={props.onCancel}>
          {text(props.lang, "editor.cancel")}
        </button>
      </div>
    </form>
  );
}

function isRecordValue(value: unknown): value is Readonly<Record<string, unknown>> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/**
 * "Bei Fehler absichern …": the step goes into an error path. After the error
 * path the run goes on, unless it ends there; the person chooses which.
 */
type GuardMode = "ends" | "continue" | "own";

function GuardForm(props: {
  readonly lang: Language;
  readonly step: string;
  readonly canEnd: boolean;
  readonly onConfirm: (mode: GuardMode) => void;
  readonly onCancel: () => void;
}): ReactElement {
  const { lang } = props;
  const [mode, setMode] = useState<GuardMode>(props.canEnd ? "ends" : "continue");
  return (
    <Confirm
      lang={lang}
      action="editor.guard"
      title={text(lang, "editor.guardAsk", { step: props.step })}
      confirm={text(lang, "editor.guardConfirm")}
      onConfirm={() => props.onConfirm(mode)}
      onCancel={props.onCancel}
    >
      <fieldset className="flow-editor-guard">
        <legend>{text(lang, "editor.guardWhat")}</legend>
        {props.canEnd && (
          <label>
            <input type="radio" name="flow-guard" checked={mode === "ends"} onChange={() => setMode("ends")} /> {text(lang, "editor.guardEnds")}
          </label>
        )}
        <label>
          <input type="radio" name="flow-guard" checked={mode === "continue"} onChange={() => setMode("continue")} /> {text(lang, "editor.guardContinue")}
        </label>
        <label>
          <input type="radio" name="flow-guard" checked={mode === "own"} onChange={() => setMode("own")} /> {text(lang, "editor.guardOn")}
        </label>
      </fieldset>
      <p>{text(lang, mode === "own" ? "editor.guardOwnHint" : "editor.guardHint")}</p>
    </Confirm>
  );
}

/** A removal (no block) or replacement of a trigger. */
interface TriggerChange {
  readonly id: string;
  readonly block?: BlockChoice;
}

/** Triggers a person starts: their start fields mean the same in each (ADR 0202). */
const PERSON_TRIGGERS = new Set(["manual@1", "api@1", "mcp@1", "form@1", "webhook@1"]);

/** Whether the start fields of the trigger move along to a trigger of this type. */
function carriesFields(trigger: Readonly<Record<string, unknown>> | undefined, type: string): boolean {
  return typeof trigger?.type === "string" && PERSON_TRIGGERS.has(trigger.type) && PERSON_TRIGGERS.has(type);
}

/** What removing or replacing a trigger loses (ADR 0211). */
interface Losses {
  /** Steps whose reads of the trigger's data break, and the plain name of one field read. */
  readonly steps: number;
  readonly example: string;
  /** Start fields that do not move along. */
  readonly fields: boolean;
  /** Settings of the trigger itself: its name, condition, connection, configuration. */
  readonly settings: boolean;
  /** The identity the workflow then needs: a service account, or the starting person. */
  readonly identity: "service" | "person" | null;
}

/** The findings of the identity a trigger needs (flow-api's check of `run_as`). */
const SECTION_TOO_LONG = "FLOW-IDENTITY-SECTION-TOO-LONG";

const NO_CODES: readonly string[] = [];

/** The settings a trigger keeps besides its id and type; a new trigger starts without them. */
const TRIGGER_SETTINGS = ["title", "description", "examples", "config", "when", "connection", "answer", "signal"] as const;

function hasSettings(trigger: Readonly<Record<string, unknown>> | undefined): boolean {
  return (
    trigger !== undefined &&
    TRIGGER_SETTINGS.some((name) => {
      const value = trigger[name];
      return typeof value === "string" ? value.trim() !== "" : Array.isArray(value) ? value.length > 0 : value !== null && typeof value === "object" && Object.keys(value).length > 0;
    })
  );
}

/** The question before a trigger is removed or replaced when that loses something (ADR 0211). */
function ConfirmTrigger(props: {
  readonly lang: Language;
  readonly name: string;
  readonly block: string | null;
  readonly lost: Losses;
  readonly onConfirm: () => void;
  readonly onCancel: () => void;
}): ReactElement {
  const { lang, name, block, lost } = props;
  const many = lost.steps !== 1;
  const reads =
    block === null
      ? text(lang, many ? "editor.triggerReadsMany" : "editor.triggerReadsOne", { n: String(lost.steps), field: lost.example })
      : text(lang, many ? "editor.replaceReadsMany" : "editor.replaceReadsOne", { n: String(lost.steps), field: lost.example, name: block });
  return (
    <Confirm
      lang={lang}
      action={block !== null ? "editor.replaceTrigger" : "editor.removeTrigger"}
      title={block !== null ? text(lang, "editor.replaceTriggerAsk", { step: name, name: block }) : text(lang, "editor.removeTriggerAsk", { step: name })}
      confirm={text(lang, block !== null ? "editor.replaceTriggerConfirm" : "editor.removeTriggerConfirm")}
      onConfirm={props.onConfirm}
      onCancel={props.onCancel}
    >
      {lost.steps > 0 && <p>{reads}</p>}
      {lost.fields && <p>{text(lang, "editor.triggerFieldsLost")}</p>}
      {lost.settings && <p>{text(lang, "editor.triggerSettingsLost")}</p>}
      {lost.identity !== null && block !== null && (
        <p>{text(lang, lost.identity === "person" ? "editor.triggerNeedsPerson" : "editor.triggerNeedsAccount", { name: block })}</p>
      )}
      <p>{text(lang, "editor.undoPossible")}</p>
    </Confirm>
  );
}

/**
 * flow-api refused the last save for a finding the editor's own checks do not
 * know (e.g. the form of an outcome): named in the list at the place flow-api
 * points to, so the list never stays empty while saving and submitting are
 * blocked.
 */
export function refusedUnseen(
  definition: Definition,
  codes: readonly string[],
  pointer: string,
  shown: readonly Problem[],
  blocks: readonly BlockChoice[],
  lang: Language,
): Problem[] {
  if (codes.length === 0 || shown.some((p) => p.warning !== true)) {
    return [];
  }
  const parts = pointer.split("/").slice(1).map((p) => p.replace(/~1/g, "/").replace(/~0/g, "~"));
  let at: unknown = definition;
  let step = "";
  let field = "";
  for (const [n, part] of parts.entries()) {
    at = Array.isArray(at) ? at[Number(part)] : at !== null && typeof at === "object" ? (at as Record<string, unknown>)[part] : undefined;
    if (at === undefined) {
      break;
    }
    const node = at !== null && typeof at === "object" && !Array.isArray(at) ? (at as Record<string, unknown>) : null;
    if (node !== null && typeof node.id === "string" && typeof node.type === "string") {
      step = node.id;
      const rest = parts.slice(n + 1);
      field = (rest[0] === "input" || rest[0] === "config" ? rest[1] : rest[0]) ?? "";
    }
  }
  // The code comes from flow-api; its text is the catalogue's (or the general one for an unknown code).
  return [{ code: codes[0] as Problem["code"], step, field, values: valuesAt(definition, pointer, blocks, lang), ...(step === "" ? { nowhere: true as const } : {}) }];
}

/**
 * A title that holds expressions (`Rechnung ${trigger.data.invoice_no}`) as
 * the person reads it on the canvas: a field of the trigger by its label in
 * guillemets ("Rechnung «Rechnungsnummer»"), any other expression as "«…»".
 * The stored title stays as it is; the run fills it in.
 */
export function readableTitle(title: string, definition: Definition, lang: Language): string {
  if (!title.includes("${")) {
    return title;
  }
  const labels: Record<string, string> = {};
  for (const trigger of triggersOf(definition)) {
    const schema = isRecordValue(trigger.input_schema) ? trigger.input_schema : undefined;
    Object.assign(labels, propertyTitles(schema as Parameters<typeof propertyTitles>[0], lang));
  }
  return title.replace(/\$\{\s*([^}]*?)\s*\}/g, (_all, expr: string) => {
    const field = /^trigger\.data\.([A-Za-z_][A-Za-z0-9_]*)$/.exec(expr)?.[1];
    return field === undefined ? "«…»" : `«${labels[field] ?? field}»`;
  });
}

/** Whether a trigger's input schema names fields of its own. */
function ownFields(schema: unknown): boolean {
  return isRecordValue(schema) && isRecordValue(schema.properties) && Object.keys(schema.properties).length > 0;
}
