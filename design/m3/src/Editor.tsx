// The editor: icon rail with blocks on the left, the canvas, and a drawer
// with the form of the selected step. Autosave with undo history, test run
// on the canvas, block search and command palette, structural arrangement
// (move steps, reorder branches, collapse blocks, orientation and density).

import { Background, Controls, MiniMap, ReactFlow, ReactFlowProvider, useReactFlow, type Edge } from "@xyflow/react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { BLOCK, BLOCKS, blockOf, outputsOf, PERSON_TRIGGERS } from "./catalogue";
import { CatalogueRail, visibleBlocks } from "./CataloguePanel";
import { GENERIC_SAMPLE, HEALTH, SAMPLES, TEMPLATES } from "./data";
import { Icon } from "./Icon";
import { StepPanel, WorkflowPanel } from "./Inspector";
import { layout, nodesInside } from "./layout";
import { mailSamples, startVerdict } from "./filter";
import { changes, planTest, risk, stepTest, testResult, toText, type TestPlan, type TestState } from "./logic";
import { Modal } from "./Modal";
import {
  allValues,
  availableAt,
  canMoveTo,
  duplicateStep,
  findStep,
  flatten,
  insertStep,
  isRef,
  moveStep,
  newStep,
  removeStep,
  reorderBranch,
  setTrigger,
  slotAfter,
  stepLabel,
  updateStep,
  validate,
  wrapInTry,
  type Slot,
} from "./model";
import { Canvas, nodeTypes, type CanvasCtx, type DragItem, type MenuAction, type TestOut } from "./Nodes";
import { Palette, type Command } from "./Palette";
import { DEFAULT_VIEW, useLevels, usePref, type ViewPrefs } from "./prefs";
import { PublishedPanel } from "./Forms";
import { META, metaOf, type PublishedForm } from "./libraryData";
import type { ShareTarget } from "./LibraryScreen";
import type { BlockType, Role, Step, StickyNote, Workflow } from "./types";

interface Props {
  initial: Workflow;
  active: Workflow | null;
  role: Role;
  guided: boolean;
  dark: boolean;
  onSave: (wf: Workflow) => void;
  onSubmit: (wf: Workflow) => void;
  onTemplate: (id: string) => void;
  onRestartTour: () => void;
  /** Released form of this flow, if any ("Veröffentlicht"). */
  published?: PublishedForm;
  onShare: (target: ShareTarget) => void;
  /** Read-only review mode for reviewers and the data owner. */
  review?: boolean;
}

export const STATUS = {
  aktiv: { label: "Aktiv", badge: "success" },
  entwurf: { label: "Entwurf", badge: "neutral" },
  pruefung: { label: "In Prüfung", badge: "info" },
} as const;

interface Entry {
  wf: Workflow;
  label: string;
  at: string;
}

interface Test {
  plan: TestPlan;
  state: Record<string, TestState>;
  out: Record<string, TestOut>;
  done: boolean;
  of: Workflow;
  single?: string;
  /** The trigger would not start for this sample: why, in plain words. */
  filtered?: string;
}

const now = () =>
  new Date().toLocaleTimeString("de-DE", {
    hour: "2-digit",
    minute: "2-digit",
  });

export function Editor(props: Props) {
  return (
    <ReactFlowProvider>
      <EditorInner {...props} />
    </ReactFlowProvider>
  );
}

function EditorInner({ initial, active, role, guided, dark, onSave, onSubmit, onTemplate, onRestartTour, published, onShare, review }: Props) {
  const [hist, setHist] = useState<{
    past: Entry[];
    now: Entry;
    future: Entry[];
  }>({
    past: [],
    now: { wf: initial, label: "Geöffnet", at: now() },
    future: [],
  });
  const wf = hist.now.wf;
  const [selected, setSelected] = useState<string | null>(null);
  const [focusBranch, setFocusBranch] = useState<number | undefined>();
  const [drag, setDrag] = useState<DragItem | null>(null);
  const [moving, setMoving] = useState<string | null>(null);
  const [palette, setPalette] = useState<{
    mode: "blocks" | "commands";
    target: Slot | "trigger" | null;
  } | null>(null);
  const [toast, setToast] = useState<{ text: string; undo?: boolean } | null>(null);
  const [dialog, setDialog] = useState<"release" | "text" | "keys" | "published" | null>(null);
  const [menu, setMenu] = useState<"more" | "test" | "history" | null>(null);
  const [test, setTest] = useState<Test | null>(null);
  const [sampleId, setSampleId] = usePref<string>(`sample.${initial.id}`, "");
  const [decision, setDecision] = useState("freigegeben");
  const [passedOnce, setPassedOnce] = useState(false);
  const [celebrate, setCelebrate] = useState(false);
  const [checkedFilter, setCheckedFilter] = useState<string | null>(null);
  const [draftInfo, setDraftInfo] = useState<DraftInfo | null>(null);
  const [viewReady, setViewReady] = useState(false);
  const [touched, setTouched] = useState<Set<string>>(new Set());
  const [showAll, setShowAll] = useState(false);
  const [savedAt, setSavedAt] = useState<string | null>(null);
  const [coachOpen, setCoachOpen] = useState(guided);
  const [view, setView] = usePref<ViewPrefs>("view", DEFAULT_VIEW);
  const [collapsed, setCollapsed] = useState<string[]>([]);
  const timers = useRef<number[]>([]);
  const flow = useReactFlow();
  const levels = useLevels();
  const first = useRef(true);

  const change = useCallback(
    (next: Workflow, label: string) => {
      if (review) return;
      setHist((h) => ({
        past: [...h.past.slice(-50), h.now],
        now: { wf: next, label, at: now() },
        future: [],
      }));
    },
    [review],
  );
  /** Like change, but typing in one note or frame title is one history entry. */
  const changeTyping = useCallback((next: Workflow, label: string) => {
    setHist((h) =>
      h.now.label === label
        ? { ...h, now: { wf: next, label, at: now() } }
        : {
            past: [...h.past.slice(-50), h.now],
            now: { wf: next, label, at: now() },
            future: [],
          },
    );
  }, []);
  const undo = useCallback(
    () =>
      setHist((h) =>
        h.past.length
          ? {
              past: h.past.slice(0, -1),
              now: h.past[h.past.length - 1]!,
              future: [h.now, ...h.future],
            }
          : h,
      ),
    [],
  );
  const redo = useCallback(
    () =>
      setHist((h) =>
        h.future.length
          ? {
              past: [...h.past, h.now],
              now: h.future[0]!,
              future: h.future.slice(1),
            }
          : h,
      ),
    [],
  );
  const jump = (i: number) =>
    setHist((h) => {
      const all = [...h.past, h.now, ...h.future];
      return { past: all.slice(0, i), now: all[i]!, future: all.slice(i + 1) };
    });

  // Autosave: every change is kept as a draft right away.
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    const t = window.setTimeout(() => {
      onSave(wf);
      setSavedAt(now());
    }, 400);
    return () => window.clearTimeout(t);
  }, [wf, onSave]);

  useEffect(() => {
    if (!toast) return;
    const t = window.setTimeout(() => setToast(null), toast.undo ? 7000 : 4500);
    return () => window.clearTimeout(t);
  }, [toast]);

  useEffect(() => () => timers.current.forEach((t) => window.clearTimeout(t)), []);

  const problems = useMemo(() => validate(wf), [wf]);
  const problemCount = useMemo(() => {
    const m: Record<string, number> = {};
    for (const p of problems) m[p.stepId] = (m[p.stepId] ?? 0) + 1;
    return m;
  }, [problems]);
  const values = useMemo(() => allValues(wf), [wf]);
  const labelOf = useCallback((ref: string) => values.find((v) => v.ref === ref)?.output ?? "", [values]);
  const { nodes, edges } = useMemo(
    () =>
      layout(wf, {
        orientation: view.orientation,
        density: view.density,
        collapsed,
        labelOf,
        notes: wf.notes,
      }),
    [wf, view.orientation, view.density, collapsed, labelOf],
  );
  const stepCount = useMemo(() => flatten(wf).length, [wf]);
  const testValid = !!test && test.of === wf && test.done && !test.single && !test.filtered;
  const passed = testValid && problems.length === 0;

  const say = (text: string, undoable = false) => setToast({ text, undo: undoable });

  // --- Inserting -------------------------------------------------------------------

  const addAt = (slot: Slot, kind: string) => {
    const b = blockOf(kind);
    if (b.trigger) return addTrigger(kind);
    if (!b.allowed.includes(role.id)) return;
    const s = newStep(kind, wf);
    change(insertStep(wf, slot, s), `„${b.label}“ eingefügt`);
    setSelected(s.id);
    reveal(s.id);
    setFocusBranch(undefined);
    if (view.panelHidden) setView((v) => ({ ...v, panelHidden: false }));
  };
  const addTrigger = (kind: string) => {
    const b = blockOf(kind);
    if (!b.trigger) return say("Oben gehört ein Auslöser hin: ein Baustein aus „Start“.");
    const had = !!wf.trigger;
    change(setTrigger(wf, newStep(kind, wf)), had ? "Auslöser ersetzt" : "Auslöser gesetzt");
    setSelected("t");
    if (had) say(`Auslöser ersetzt durch „${b.label}“.`, true);
  };
  const defaultSlot = (): Slot => (selected ? slotAfter(wf, selected) : { seq: "root", index: wf.steps.length });
  const pick = (b: BlockType, target?: Slot | "trigger" | null) => {
    if (b.trigger || target === "trigger") return addTrigger(b.kind);
    addAt(target ?? defaultSlot(), b.kind);
  };
  const selectedStep = selected ? findStep(wf, selected) : undefined;
  const insertHint = selectedStep && selected !== "t" ? `nach „${stepLabel(selectedStep)}“` : "ans Ende";

  // --- Step actions ----------------------------------------------------------------

  const remove = (id: string) => {
    const s = findStep(wf, id);
    if (!s) return;
    change(removeStep(wf, id), `„${stepLabel(s)}“ gelöscht`);
    if (selected === id) setSelected(null);
    say(id === "t" ? "Auslöser entfernt" : "Schritt gelöscht", true);
  };
  const orient = useRef(view.orientation);
  orient.current = view.orientation;
  // Open: the whole flow if it stays readable, else its start at a readable size.
  const openView = () =>
    window.requestAnimationFrame(() => {
      // Marks the canvas as settled for automated checks (data-view="ready").
      window.setTimeout(() => setViewReady(true), 0);
      const el = document.querySelector(".canvas");
      const w = el?.clientWidth ?? 900;
      const h = el?.clientHeight ?? 700;
      const ns = flow.getNodes();
      if (!ns.length) return;
      const xs = ns.flatMap((n) => [n.position.x, n.position.x + (n.measured?.width ?? 268)]);
      const ys = ns.flatMap((n) => [n.position.y, n.position.y + (n.measured?.height ?? 76)]);
      const minX = Math.min(...xs);
      const maxX = Math.max(...xs);
      const minY = Math.min(...ys);
      const maxY = Math.max(...ys);
      const zoom = Math.min(1, (w - 80) / (maxX - minX), (h - 60) / (maxY - minY));
      if (zoom >= 0.72) flow.fitView({ padding: 0.15, maxZoom: 1 });
      else if (orient.current === "waagrecht") {
        const z = Math.min(0.85, Math.max(0.72, (h - 60) / (maxY - minY)));
        flow.setViewport({
          x: 28 - minX * z,
          y: h / 2 - ((minY + maxY) / 2) * z,
          zoom: z,
        });
      } else {
        const z = Math.min(0.85, Math.max(0.72, (w - 80) / (maxX - minX)));
        flow.setViewport({
          x: w / 2 - ((minX + maxX) / 2) * z,
          y: 28 - minY * z,
          zoom: z,
        });
      }
    });
  const fit = (ids?: string[]) =>
    window.requestAnimationFrame(() =>
      flow.fitView({
        nodes: ids?.map((id) => ({ id })),
        padding: 0.2,
        maxZoom: 1,
        duration: 350,
      }),
    );
  const action = (id: string, a: MenuAction) => {
    const s = findStep(wf, id);
    if (!s) return;
    switch (a) {
      case "duplicate": {
        const r = duplicateStep(wf, id);
        change(r.wf, `„${stepLabel(s)}“ dupliziert`);
        setSelected(r.id);
        break;
      }
      case "move":
        setMoving(id);
        setSelected(null);
        say("Klicken Sie auf das + an der neuen Stelle. Esc bricht ab.");
        break;
      case "disable":
        change(
          updateStep(wf, id, (x) => (x.disabled ? delete x.disabled : (x.disabled = true))),
          s.disabled ? `„${stepLabel(s)}“ aktiviert` : `„${stepLabel(s)}“ deaktiviert`,
        );
        break;
      case "wrap": {
        const r = wrapInTry(wf, id);
        change(r.wf, `„${stepLabel(s)}“ abgesichert`);
        setSelected(r.id);
        break;
      }
      case "delete":
        remove(id);
        break;
      case "test":
        testStep(id);
        break;
      case "focus":
        fit(nodesInside(s));
        break;
      case "collapse":
        setCollapsed((c) => (c.includes(id) ? c.filter((x) => x !== id) : [...c, id]));
        break;
      case "note": {
        const note: StickyNote = { id: `n${Date.now().toString(36)}`, attachedTo: id, text: "", colour: "gelb" };
        change({ ...wf, notes: [...(wf.notes ?? []), note] }, `Notiz an „${stepLabel(s)}“`);
        break;
      }
    }
  };

  // --- Keeping a box in sight ----------------------------------------------------

  /** After a move a box must stay in sight: pan to it when it ends outside
   * the visible part of the canvas (behind the side panel, above, below). */
  const reveal = (which: string | string[]) =>
    window.setTimeout(() => {
      const ids = typeof which === "string" ? [which] : which;
      const el = document.querySelector(".canvas")?.getBoundingClientRect();
      if (!el) return;
      const right = Math.min(el.right, document.querySelector(".panel")?.getBoundingClientRect().left ?? Infinity);
      const { x: vx, y: vy, zoom } = flow.getViewport();
      for (const id of ids) {
        const n = flow.getNode(id);
        if (!n || !Number.isFinite(n.position.x) || !Number.isFinite(n.position.y)) continue;
        const w = n.measured?.width ?? 268;
        const h = n.measured?.height ?? 76;
        const sx = el.left + vx + n.position.x * zoom;
        const sy = el.top + vy + n.position.y * zoom;
        const inside = sx >= el.left + 8 && sy >= el.top + 8 && sx + w * zoom <= right - 8 && sy + h * zoom <= el.bottom - 8;
        if (!inside) {
          flow.setCenter(n.position.x + w / 2, n.position.y + h / 2, { zoom, duration: 250 });
          return;
        }
      }
    }, 80);

  // --- Test run --------------------------------------------------------------------

  const named = SAMPLES[wf.id] ?? [GENERIC_SAMPLE];
  const samples = wf.trigger?.kind === "mail-eingang" ? mailSamples(SAMPLES[wf.id] ?? []) : named;
  const sample = samples.find((s) => s.id === sampleId) ?? samples[0] ?? GENERIC_SAMPLE;

  const outOf = (s: Step, plan: TestPlan): TestOut => {
    const r = testResult(s, plan);
    const refs = new Set<string>();
    const walk = (v: unknown) => {
      if (isRef(v)) refs.add(v.ref);
      else if (typeof v === "string") for (const m of v.matchAll(/\{\{([a-z0-9-]+\.[a-z0-9-]+)\}\}/g)) refs.add(m[1]!);
      else if (Array.isArray(v)) v.forEach(walk);
    };
    Object.values(s.config).forEach(walk);
    const input = [...refs].map((ref) => ({
      label: labelOf(ref) || ref,
      value: plan.values[ref] ?? "…",
    }));
    const output = outputsOf(s.kind, s.config).map((o) => ({
      label: o.label,
      value: plan.values[`${s.id}.${o.key}`] ?? o.sample,
    }));
    return { line: (r.lines[0] ?? "erledigt").slice(0, 48), input, output };
  };

  const runTest = () => {
    setMenu(null);
    setShowAll(true);
    timers.current.forEach((t) => window.clearTimeout(t));
    const verdict = startVerdict(wf, sample);
    if (verdict && !verdict.ok) {
      // The trigger filters this mail out: nothing runs, and this is no passed test.
      const plan = planTest(wf, sample, decision);
      const state: Record<string, TestState> = { t: "übersprungen" };
      for (const s of flatten(wf)) state[s.id] = "übersprungen";
      setTest({
        plan,
        state,
        out: {},
        done: true,
        of: wf,
        filtered: verdict.because,
      });
      say(`Diese Mail würde den Ablauf nicht starten: ${verdict.because}`);
      return;
    }
    const plan = planTest(wf, sample, decision);
    const state: Record<string, TestState> = {};
    for (const id of plan.skipped) state[id] = "übersprungen";
    const of = wf;
    setTest({ plan, state, out: {}, done: false, of });
    const all = [...(wf.trigger ? [wf.trigger] : []), ...flatten(wf)];
    const fast = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    const tick = fast ? 60 : 520;
    plan.phases.forEach((phase, i) => {
      timers.current.push(
        window.setTimeout(
          () =>
            setTest(
              (t) =>
                t && {
                  ...t,
                  state: {
                    ...t.state,
                    ...Object.fromEntries(phase.map((id) => [id, "läuft" as TestState])),
                  },
                },
            ),
          i * tick,
        ),
        window.setTimeout(
          () => {
            const outs = Object.fromEntries(
              phase.map((id) => {
                const s = all.find((x) => x.id === id);
                return [id, s ? outOf(s, plan) : { line: "erledigt", input: [], output: [] }];
              }),
            );
            setTest(
              (t) =>
                t && {
                  ...t,
                  state: {
                    ...t.state,
                    ...Object.fromEntries(phase.map((id) => [id, "erledigt" as TestState])),
                  },
                  out: { ...t.out, ...outs },
                },
            );
          },
          i * tick + tick * 0.75,
        ),
      );
    });
    timers.current.push(
      window.setTimeout(
        () => {
          setTest((t) => t && { ...t, done: true });
          if (validate(of).length === 0 && !passedOnce) {
            setPassedOnce(true);
            setCelebrate(true);
            timers.current.push(window.setTimeout(() => setCelebrate(false), 1800));
          }
        },
        plan.phases.length * tick + 80,
      ),
    );
  };

  const testStep = (id: string) => {
    const s = findStep(wf, id);
    if (!s) return;
    const plan = stepTest(wf, id, sample);
    setTest({
      plan,
      state: { [id]: "erledigt" },
      out: { [id]: outOf(s, plan) },
      done: true,
      of: wf,
      single: id,
    });
    say(`„${stepLabel(s)}“ mit „${sample.label}“ getestet. Ergebnis am Schritt.`);
  };

  // --- Canvas context ----------------------------------------------------------------

  const ctx: CanvasCtx = {
    selected,
    select: (id, branch) => {
      if (moving) return;
      setSelected(id);
      setFocusBranch(branch);
      if (id && view.panelHidden) setView((v) => ({ ...v, panelHidden: false }));
    },
    problems: problemCount,
    showAll,
    test: test && test.of === wf ? test.state : {},
    testOut: test && test.of === wf ? test.out : {},
    drag,
    setDrag,
    canDrop: (slot) => {
      const id = moving ?? (drag?.type === "step" ? drag.id : null);
      return id ? canMoveTo(wf, id, slot) : true;
    },
    drop: (slot, from) => {
      const id = moving ?? (drag?.type === "step" ? drag.id : (from?.stepId ?? null));
      const kind = drag?.type === "block" ? drag.kind : from?.kind;
      if (id) {
        const s = findStep(wf, id);
        if (canMoveTo(wf, id, slot)) {
          change(moveStep(wf, id, slot), `„${s ? stepLabel(s) : "Schritt"}“ verschoben`);
          const owner = slot.seq.split("#")[0]!;
          setCollapsed((c) => c.filter((x) => x !== owner));
          setSelected(id);
          reveal([id]);
        }
        setMoving(null);
      } else if (kind && BLOCK[kind] && !BLOCK[kind]!.trigger) addAt(slot, kind);
      setDrag(null);
    },
    dropTrigger: (kind) => {
      setDrag(null);
      addTrigger(kind);
    },
    openInsert: (slot) => setPalette({ mode: "blocks", target: slot }),
    summary: (id) => {
      const s = findStep(wf, id);
      if (!s) return "";
      const f = blockOf(s.kind).summary;
      return f ? f(s.config) : "";
    },
    collapsed: new Set(collapsed),
    action,
    health: wf.status === "aktiv" ? (HEALTH[wf.id] ?? {}) : {},
    reorder: (stepId, from, to) => change(reorderBranch(wf, stepId, from, to), "Wege umsortiert"),
    moving,
    notes: Object.fromEntries((wf.notes ?? []).map((n) => [n.id, n])),
    updateNote: (id, patch) =>
      patch === null
        ? (change({ ...wf, notes: (wf.notes ?? []).filter((n) => n.id !== id) }, "Notiz gelöscht"), say("Notiz gelöscht", true))
        : (patch.text !== undefined ? changeTyping : change)(
            { ...wf, notes: (wf.notes ?? []).map((n) => (n.id === id ? { ...n, ...patch } : n)) },
            patch.text !== undefined ? `Notiz ${id} bearbeitet` : "Notiz geändert",
          ),
  };

  // Test pulse along the edges into running steps.
  const shownEdges: Edge[] = useMemo(() => {
    const st = test && test.of === wf ? test.state : {};
    return edges.map((e) => {
      const t = st[(e.data as { target: string }).target];
      return t === "läuft" ? { ...e, animated: true, className: "edge-run" } : t === "erledigt" ? { ...e, className: "edge-done" } : e;
    });
  }, [edges, test, wf]);

  // Drop on the empty canvas: use the nearest insertion point.
  const onPaneDrop = (e: React.DragEvent) => {
    e.preventDefault();
    const d = drag;
    setDrag(null);
    if (!d || d.type === "branch") return;
    if (d.type === "block" && blockOf(d.kind).trigger) return addTrigger(d.kind);
    const p = flow.screenToFlowPosition({ x: e.clientX, y: e.clientY });
    let best: { slot: Slot; d: number } | null = null;
    for (const n of nodes) {
      if (n.type !== "drop") continue;
      const slot = (n.data as { slot: Slot }).slot;
      if (d.type === "step" && !canMoveTo(wf, d.id, slot)) continue;
      const dist = Math.hypot(n.position.x + 14 - p.x, n.position.y + 14 - p.y);
      if (!best || dist < best.d) best = { slot, d: dist };
    }
    if (!best || best.d > 160) return say("Bitte auf eine markierte Stelle ziehen.");
    if (d.type === "block") addAt(best.slot, d.kind);
    else {
      const s = findStep(wf, d.id);
      change(moveStep(wf, d.id, best.slot), `„${s ? stepLabel(s) : "Schritt"}“ verschoben`);
    }
  };

  // The check against the last 20 mails reports that it ran (Inspector).
  useEffect(() => {
    const on = () => setCheckedFilter(filterKey(wf));
    window.addEventListener("flow:mailcheck", on);
    return () => window.removeEventListener("flow:mailcheck", on);
  });

  // --- Keyboard ----------------------------------------------------------------------

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      const typing = !!t.closest("input, textarea, select, [contenteditable=true]");
      const mod = e.metaKey || e.ctrlKey;
      if (mod && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPalette({ mode: "commands", target: null });
        return;
      }
      if (typing) return;
      if (mod && e.key.toLowerCase() === "z") {
        e.preventDefault();
        if (e.shiftKey) redo();
        else undo();
      } else if (e.key === "/" && !mod) {
        e.preventDefault();
        setPalette({ mode: "blocks", target: null });
      } else if (e.key === "Escape" && moving) {
        setMoving(null);
        say("Verschieben abgebrochen.");
      } else if ((e.key === "Delete" || e.key === "Backspace") && selected && !t.closest("[role=menu]")) {
        e.preventDefault();
        remove(selected);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  // --- Panel resize ----------------------------------------------------------------------

  const startResize = (e: React.PointerEvent) => {
    const x0 = e.clientX;
    const w0 = view.panelWidth;
    const move = (ev: PointerEvent) =>
      setView((v) => ({
        ...v,
        panelWidth: Math.min(640, Math.max(320, w0 - (ev.clientX - x0))),
      }));
    const up = () => (window.removeEventListener("pointermove", move), window.removeEventListener("pointerup", up));
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };

  // --- Commands ----------------------------------------------------------------------------

  const toggleAll = (open: boolean) =>
    setCollapsed(
      open
        ? []
        : flatten(wf)
            .filter((s) => blockOf(s.kind).container)
            .map((s) => s.id),
    );
  const commands: Command[] = [
    {
      id: "test",
      label: "Testen",
      hint: `mit „${sample.label}“`,
      icon: "play",
      run: runTest,
    },
    {
      id: "insert",
      label: "Baustein einfügen",
      hint: "/",
      icon: "plus",
      run: () => setPalette({ mode: "blocks", target: null }),
    },
    {
      id: "undo",
      label: "Rückgängig",
      hint: "Strg+Z",
      icon: "undo",
      run: undo,
    },
    {
      id: "fit",
      label: "Ganzen Ablauf zeigen",
      icon: "monitor",
      run: () => fit(),
    },
    ...(selected
      ? [
          {
            id: "zoom",
            label: "Auswahl heranholen",
            icon: "search" as const,
            run: () => fit([selected]),
          },
        ]
      : []),
    {
      id: "orient",
      label: view.orientation === "senkrecht" ? "Von links nach rechts anordnen" : "Von oben nach unten anordnen",
      icon: "arrange",
      run: () => (
        setView((v) => ({
          ...v,
          orientation: v.orientation === "senkrecht" ? "waagrecht" : "senkrecht",
        })),
        window.setTimeout(openView, 80)
      ),
    },
    {
      id: "density",
      label: view.density === "bequem" ? "Kompakte Darstellung" : "Bequeme Darstellung",
      icon: "sliders",
      run: () =>
        setView((v) => ({
          ...v,
          density: v.density === "bequem" ? "kompakt" : "bequem",
        })),
    },
    {
      id: "collapse",
      label: "Alle Blöcke einklappen",
      icon: "chevronRight",
      run: () => toggleAll(false),
    },
    {
      id: "expand",
      label: "Alle Blöcke aufklappen",
      icon: "chevronDown",
      run: () => toggleAll(true),
    },
    {
      id: "text",
      label: "Textansicht",
      hint: "für Fachleute",
      icon: "code",
      run: () => setDialog("text"),
    },
    {
      id: "settings",
      label: "Einstellungen des Ablaufs",
      icon: "settings",
      run: () => setSelected(null),
    },
    {
      id: "tour",
      label: "Erste Schritte wieder anzeigen",
      icon: "help",
      run: onRestartTour,
    },
    {
      id: "keys",
      label: "Tastenkürzel",
      icon: "key",
      run: () => setDialog("keys"),
    },
  ];

  const coach = guided ? coachSteps(wf, passedOnce || testValid) : null;
  const filterKey = (w: Workflow | null) =>
    w?.trigger?.kind === "mail-eingang"
      ? JSON.stringify(["filter", "ohne_auto", "ohne_newsletter", "ohne_team", "nur_pdf", "betrug", "spam_max"].map((k) => w.trigger!.config[k] ?? null))
      : "";
  const filterTouched = filterKey(wf) !== filterKey(initial);
  const filterChecked = checkedFilter === filterKey(wf);
  const goal =
    wf.status === "pruefung"
      ? "Eingereicht. Wartet auf Prüfung"
      : problems.length
        ? `Noch ${problems.length} ${problems.length === 1 ? "Angabe" : "Angaben"}, dann können Sie testen`
        : filterTouched && wf.trigger?.kind === "mail-eingang" && !filterChecked
          ? "Filter geändert. Als Nächstes: mit den letzten 20 Mails prüfen"
          : passed
            ? "Test bestanden. Als Nächstes: einreichen"
            : "Alles eingerichtet. Als Nächstes: testen";
  const minimap = view.minimap === "an" || (view.minimap === "auto" && stepCount > 12);
  const empty = !wf.trigger && wf.steps.length === 0;
  const allEntries = [...hist.past, hist.now, ...hist.future];

  return (
    <Canvas.Provider value={ctx}>
      <div className={`editor${view.panelHidden ? " panel-hidden" : ""}`} style={{ "--panel-w": `${view.panelWidth}px` } as React.CSSProperties}>
        {!review && (
          <CatalogueRail
            role={role.id}
            insertHint={insertHint}
            onPick={(b) => pick(b)}
            onDragKind={(k) => setDrag(k ? { type: "block", kind: k } : null)}
            onSearch={() => setPalette({ mode: "blocks", target: null })}
          />
        )}
        <section className="canvas-area" aria-label="Ablauf">
          <div className="toolbar" role="toolbar" aria-label="Ablauf bearbeiten">
            <div className="toolbar__title">
              <h1 className="truncate">{wf.name}</h1>
              <span className={`badge badge--${STATUS[wf.status].badge}`}>{STATUS[wf.status].label}</span>
              {published && (
                <button type="button" className="btn btn--ghost btn--sm published-btn" onClick={() => setDialog("published")} data-testid="published-btn">
                  <Icon name="globe" size={14} /> Veröffentlicht
                </button>
              )}
              <span className="save-state" aria-live="polite">
                {savedAt ? (
                  <>
                    <Icon name="check" size={14} /> Gespeichert · {savedAt}
                    {active && wf !== active && wf.status !== "pruefung" ? ` · Entwurf, noch nicht aktiv (es läuft Version ${active.version})` : ""}
                  </>
                ) : wf.status === "aktiv" ? (
                  `Version ${wf.version} läuft · Änderungen werden ein Entwurf`
                ) : (
                  "Wird automatisch gespeichert"
                )}
              </span>
            </div>
            <div className="toolbar__actions">
              <button
                type="button"
                className="btn btn--ghost btn--icon"
                onClick={undo}
                disabled={!hist.past.length}
                aria-label="Rückgängig"
                title="Rückgängig (Strg+Z)"
              >
                <Icon name="undo" size={18} />
              </button>
              <button
                type="button"
                className="btn btn--ghost btn--icon"
                onClick={redo}
                disabled={!hist.future.length}
                aria-label="Wiederholen"
                title="Wiederholen (Strg+Umschalt+Z)"
              >
                <Icon name="redo" size={18} />
              </button>
              <div className="menu-anchor">
                <button
                  type="button"
                  className="btn btn--ghost btn--icon"
                  aria-label="Verlauf"
                  title="Verlauf der Änderungen"
                  aria-expanded={menu === "history"}
                  onClick={() => setMenu((m) => (m === "history" ? null : "history"))}
                >
                  <Icon name="history" size={18} />
                </button>
                {menu === "history" && (
                  <Menu onClose={() => setMenu(null)} label="Verlauf">
                    <p className="menu__header small muted">Zu einem früheren Stand springen</p>
                    {allEntries
                      .map((e, i) => ({ e, i }))
                      .reverse()
                      .slice(0, 14)
                      .map(({ e, i }) => (
                        <button
                          key={i}
                          type="button"
                          role="menuitemradio"
                          aria-checked={e === hist.now}
                          className={`menu__item${e === hist.now ? " is-current" : ""}`}
                          onClick={() => (jump(i), setMenu(null))}
                        >
                          <span className="menu__label">{e.label}</span>
                          <span className="muted small tabular">{e.at}</span>
                        </button>
                      ))}
                  </Menu>
                )}
              </div>
              <button
                type="button"
                className={`goal${problems.length ? "" : " ok"}`}
                onClick={() => (setSelected(null), setView((v) => ({ ...v, panelHidden: false })))}
                data-testid="goal"
              >
                {goal}
              </button>
              <div className="split menu-anchor">
                <button
                  type="button"
                  className={`btn ${passed ? "btn--secondary" : "btn--primary"}`}
                  onClick={runTest}
                  data-testid="test-run"
                  disabled={!wf.trigger}
                  title={wf.trigger ? `Mit „${sample.label}“ testen` : "Zuerst einen Auslöser wählen"}
                >
                  <Icon name="play" size={16} /> Testen
                </button>
                <button
                  type="button"
                  className={`btn ${passed ? "btn--secondary" : "btn--primary"} btn--icon split__caret`}
                  aria-label="Beispieldaten für den Test wählen"
                  aria-expanded={menu === "test"}
                  onClick={() => setMenu((m) => (m === "test" ? null : "test"))}
                  data-testid="test-options"
                >
                  <Icon name="chevronDown" size={16} />
                </button>
                {menu === "test" && (
                  <Menu onClose={() => setMenu(null)} label="Testdaten" end>
                    <p className="menu__header small muted">Womit soll der Test starten? Es wird nichts versendet oder geschrieben.</p>
                    {samples.map((s) => (
                      <button
                        key={s.id}
                        type="button"
                        role="menuitemradio"
                        aria-checked={s.id === sample.id}
                        className="menu__item"
                        onClick={() => (setSampleId(s.id), setMenu(null))}
                      >
                        <span className="menu__check">{s.id === sample.id ? <Icon name="check" size={14} /> : null}</span>
                        <span className="menu__text">
                          <span className="menu__label">{s.label}</span>
                          <span className="menu__description">{s.description}</span>
                        </span>
                      </button>
                    ))}
                    {flatten(wf).some((s) => s.kind === "freigabe") && (
                      <div className="menu__section">
                        <span className="small muted">Freigabe im Test:</span>
                        <div className="row">
                          {["freigegeben", "abgelehnt"].map((d) => (
                            <button
                              key={d}
                              type="button"
                              className={`chip chip--toggle${decision === d ? " is-on" : ""}`}
                              aria-pressed={decision === d}
                              onClick={() => setDecision(d)}
                            >
                              {d}
                            </button>
                          ))}
                        </div>
                      </div>
                    )}
                    <button type="button" className="btn btn--primary btn--sm btn--block" onClick={runTest}>
                      <Icon name="play" size={14} /> Jetzt testen
                    </button>
                  </Menu>
                )}
              </div>
              {!review && (
                <button
                  type="button"
                  className="btn btn--ghost"
                  onClick={() =>
                    onShare({
                      kind: "flow",
                      id: wf.id,
                      name: wf.name,
                      path: (META[wf.id] ?? metaOf(wf)).path,
                      shares: (META[wf.id] ?? metaOf(wf)).shares,
                    })
                  }
                  data-testid="editor-share"
                >
                  <Icon name="share" size={16} /> Teilen
                </button>
              )}
              {!review && (
                <button
                  type="button"
                  className={`btn ${passed ? "btn--primary" : "btn--secondary"}`}
                  onClick={() => (setShowAll(true), setDialog("release"))}
                  data-testid="submit"
                  title={passed ? undefined : "Am besten erst testen"}
                >
                  Einreichen
                </button>
              )}
              <div className="menu-anchor">
                <button
                  type="button"
                  className="btn btn--ghost btn--icon"
                  aria-label="Weitere Aktionen"
                  aria-expanded={menu === "more"}
                  onClick={() => setMenu((m) => (m === "more" ? null : "more"))}
                  data-testid="more"
                >
                  <span aria-hidden="true" className="dots">
                    ⋯
                  </span>
                </button>
                {menu === "more" && (
                  <Menu onClose={() => setMenu(null)} label="Weitere Aktionen" end>
                    <button type="button" className="menu__item" role="menuitem" onClick={() => (setDialog("text"), setMenu(null))}>
                      <Icon name="code" size={16} /> Textansicht
                    </button>
                    <div className="menu__separator" role="separator" />
                    <div className="menu__section">
                      <span className="small muted" id="m-orient">
                        Anordnung
                      </span>
                      <Seg
                        label="m-orient"
                        options={[
                          ["senkrecht", "Von oben"],
                          ["waagrecht", "Von links"],
                        ]}
                        value={view.orientation}
                        onChange={(v) => (
                          setView((x) => ({
                            ...x,
                            orientation: v as ViewPrefs["orientation"],
                          })),
                          window.setTimeout(openView, 80)
                        )}
                      />
                      <span className="small muted" id="m-density">
                        Darstellung
                      </span>
                      <Seg
                        label="m-density"
                        options={[
                          ["bequem", "Bequem"],
                          ["kompakt", "Kompakt"],
                        ]}
                        value={view.density}
                        onChange={(v) =>
                          setView((x) => ({
                            ...x,
                            density: v as ViewPrefs["density"],
                          }))
                        }
                      />
                      <span className="small muted" id="m-map">
                        Übersichtskarte
                      </span>
                      <Seg
                        label="m-map"
                        options={[
                          ["auto", "Automatisch"],
                          ["an", "An"],
                          ["aus", "Aus"],
                        ]}
                        value={view.minimap}
                        onChange={(v) =>
                          setView((x) => ({
                            ...x,
                            minimap: v as ViewPrefs["minimap"],
                          }))
                        }
                      />
                    </div>
                    <div className="menu__separator" role="separator" />
                    <button type="button" className="menu__item" role="menuitem" onClick={() => (toggleAll(false), setMenu(null))}>
                      <Icon name="chevronRight" size={16} /> Alle Blöcke einklappen
                    </button>
                    <button type="button" className="menu__item" role="menuitem" onClick={() => (toggleAll(true), setMenu(null))}>
                      <Icon name="chevronDown" size={16} /> Alle Blöcke aufklappen
                    </button>
                    <button type="button" className="menu__item" role="menuitem" onClick={() => (fit(), setMenu(null))}>
                      <Icon name="monitor" size={16} /> Ganzen Ablauf zeigen
                    </button>
                    <button type="button" className="menu__item" role="menuitem" onClick={() => (setDialog("keys"), setMenu(null))}>
                      <Icon name="key" size={16} /> Tastenkürzel
                    </button>
                  </Menu>
                )}
              </div>
              {view.panelHidden && (
                <button
                  type="button"
                  className="btn btn--ghost btn--icon"
                  aria-label="Seitenleiste zeigen"
                  onClick={() => setView((v) => ({ ...v, panelHidden: false }))}
                >
                  <Icon name="panelLeft" size={18} />
                </button>
              )}
            </div>
          </div>
          {coach && coachOpen && (
            <div className="coach" role="region" aria-label="Erste Schritte">
              <Icon name="lightbulb" size={18} />
              <div className="coach__body">
                <p className="coach__step">
                  Erste Schritte · {Math.min(coach.index + 1, coach.steps.length)} von {coach.steps.length}
                </p>
                <p className="coach__text" aria-live="polite">
                  {coach.steps[coach.index] ?? "Geschafft! Ihr Ablauf ist vollständig und getestet. Jetzt können Sie ihn einreichen."}
                </p>
                <ol className="coach__dots" aria-hidden="true">
                  {coach.steps.map((_, i) => (
                    <li key={i} className={i < coach.index ? "done" : i === coach.index ? "now" : ""} />
                  ))}
                </ol>
              </div>
              <button type="button" className="btn btn--ghost btn--sm" onClick={() => setCoachOpen(false)}>
                Ausblenden
              </button>
            </div>
          )}
          {draftInfo && (
            <div className={`banner ${draftInfo.unknown.length ? "banner--warning" : "banner--success"}`} role="status" data-testid="nl-result">
              <Icon name="spark" size={16} />
              <span>
                {draftInfo.recognised} von {draftInfo.total} Teilen erkannt.
                {draftInfo.unknown.length
                  ? ` Nicht erkannt: ${draftInfo.unknown.map((u) => `„${u}“`).join(", ")}. Dafür steht ein Platzhalter im Ablauf; bitte den passenden Baustein wählen.`
                  : " Jeder Schritt ist als „bitte prüfen“ markiert."}
              </span>
              <button type="button" className="btn btn--ghost btn--sm" onClick={() => setDraftInfo(null)}>
                Ausblenden
              </button>
            </div>
          )}
          {moving && (
            <div className="banner banner--info" role="status">
              <Icon name="arrange" size={16} /> „{stepLabel(findStep(wf, moving)!)}“ verschieben: auf ein markiertes + klicken.
              <button type="button" className="btn btn--ghost btn--sm" onClick={() => setMoving(null)}>
                Abbrechen
              </button>
            </div>
          )}
          {test && test.of === wf && !test.single && (
            <div
              className={`banner ${test.filtered ? "banner--warning" : test.done ? (problems.length ? "banner--warning" : "banner--success") : "banner--info"}`}
              role="status"
              data-testid="test-banner"
            >
              <Icon name={test.filtered ? "warn" : test.done ? "circleCheck" : "play"} size={16} />
              {test.filtered ? (
                <span data-testid="test-filtered">
                  Würde nicht starten: „{sample.label}“. {test.filtered}. Der Ablauf läuft für diese Mail nicht; das ist kein bestandener Test.
                </span>
              ) : test.done ? (
                problems.length ? (
                  `Test durchgelaufen mit „${sample.label}“. ${problems.length} Angaben fehlen noch; dort wurden Beispielwerte genommen.`
                ) : (
                  <>
                    {passedOnce && celebrate ? <strong>Erster erfolgreicher Test! </strong> : null}
                    {`Test bestanden mit „${sample.label}“. Ergebnisse stehen an den Schritten; nichts wurde versendet.`}
                  </>
                )
              ) : (
                "Test läuft mit Beispieldaten …"
              )}
              {test.done && !test.filtered && test.plan.skipped.length > 0 && (
                <span className="muted"> {test.plan.skipped.length} Schritte lagen auf einem anderen Weg.</span>
              )}
              <button type="button" className="btn btn--ghost btn--sm" onClick={() => setTest(null)}>
                Ausblenden
              </button>
            </div>
          )}
          <div
            className={`canvas${drag ? " is-dragging" : ""}${moving ? " is-moving" : ""} density-${view.density}`}
            onDragOver={(e) => drag && drag.type !== "branch" && e.preventDefault()}
            onDrop={onPaneDrop}
            data-view={viewReady ? "ready" : "opening"}
          >
            {empty ? (
              <EmptyStart
                role={role}
                onTrigger={(k) => addTrigger(k)}
                onTemplate={onTemplate}
                onDraft={(draft, info) => {
                  change(draft, "Entwurf aus Beschreibung");
                  setDraftInfo(info);
                  setSelected(null);
                  window.setTimeout(openView, 80);
                }}
                wf={wf}
              />
            ) : (
              <>
                {review && (
                  <div className="banner banner--info review-banner" role="status" data-testid="review-banner">
                    <Icon name="eye" size={16} /> Prüfansicht: nur lesen. Hier ändert sich nichts.{" "}
                    <a href="#/aufgaben" className="btn btn--link">
                      Zurück zur Aufgabe
                    </a>
                  </div>
                )}
                <ReactFlow
                  nodes={nodes}
                  edges={shownEdges}
                  nodeTypes={nodeTypes}
                  onInit={() => openView()}
                  colorMode={dark ? "dark" : "light"}
                  panOnScroll
                  zoomOnScroll={false}
                  minZoom={0.25}
                  maxZoom={1.5}
                  nodesDraggable={false}
                  nodesConnectable={false}
                  nodesFocusable={false}
                  edgesFocusable={false}
                  elementsSelectable={false}
                  onPaneClick={() => (moving ? setMoving(null) : setSelected(null))}
                  onNodeClick={() => undefined}
                  aria-label="Ablaufdiagramm"
                  attributionPosition="bottom-center"
                  ariaLabelConfig={{
                    "node.a11yDescription.default": "Mit Enter oder Leertaste auswählen.",
                    "node.a11yDescription.keyboardDisabled": "Mit Enter oder Leertaste auswählen.",
                    "edge.a11yDescription.default": "Verbindung zwischen zwei Schritten.",
                    "controls.ariaLabel": "Ansicht",
                    "controls.zoomIn.ariaLabel": "Vergrößern",
                    "controls.zoomOut.ariaLabel": "Verkleinern",
                    "controls.fitView.ariaLabel": "Ganzen Ablauf zeigen",
                    "controls.interactive.ariaLabel": "Bearbeiten sperren oder freigeben",
                    "minimap.ariaLabel": "Übersichtskarte",
                    "handle.ariaLabel": "Anschluss",
                  }}
                >
                  <Background gap={24} size={1} />
                  <Controls showInteractive={false} position="bottom-left" />
                  {minimap && <MiniMap pannable zoomable position="bottom-right" ariaLabel="Übersichtskarte" nodeStrokeWidth={2} />}
                </ReactFlow>
              </>
            )}
          </div>
          {celebrate && (
            <div className="celebrate" aria-hidden="true">
              {Array.from({ length: 14 }, (_, i) => (
                <span key={i} style={{ "--i": i } as React.CSSProperties} />
              ))}
            </div>
          )}
          {toast && (
            <div className="toasts">
              <div className="toast toast--info" role="status" aria-live="polite">
                <Icon name="info" size={16} className="toast__icon" />
                <div className="toast__body">
                  <p className="toast__message">{toast.text}</p>
                </div>
                {toast.undo && (
                  <button type="button" className="btn btn--link toast__undo" onClick={() => (undo(), setToast(null))}>
                    Rückgängig
                  </button>
                )}
              </div>
            </div>
          )}
        </section>
        {!view.panelHidden && (
          <aside className="panel" aria-label="Angaben" data-testid="panel">
            <div
              className="panel__resize"
              role="separator"
              aria-orientation="vertical"
              aria-label="Breite der Seitenleiste"
              aria-valuemin={320}
              aria-valuemax={640}
              aria-valuenow={view.panelWidth}
              tabIndex={0}
              onPointerDown={startResize}
              onKeyDown={(e) => {
                if (e.key === "ArrowLeft")
                  setView((v) => ({
                    ...v,
                    panelWidth: Math.min(640, v.panelWidth + 24),
                  }));
                if (e.key === "ArrowRight")
                  setView((v) => ({
                    ...v,
                    panelWidth: Math.max(320, v.panelWidth - 24),
                  }));
              }}
            />
            <fieldset className="panel__lock" disabled={review}>
              {selectedStep ? (
                <StepPanel
                  key={selectedStep.id}
                  step={selectedStep}
                  isTrigger={selected === "t"}
                  values={availableAt(wf, selectedStep.id)}
                  problems={problems.filter((p) => p.stepId === selectedStep.id)}
                  touched={touched}
                  touch={(k) => setTouched((t) => (t.has(k) ? t : new Set(t).add(k)))}
                  showAll={showAll}
                  expert={role.expert}
                  onChange={(fn, label) => change(updateStep(wf, selectedStep.id, fn), label)}
                  onClose={() => setView((v) => ({ ...v, panelHidden: true }))}
                  onTestStep={() => testStep(selectedStep.id)}
                  onSuggest={(k) => addAt(slotAfter(wf, selectedStep.id), k)}
                  onFocusBranch={focusBranch}
                  personStart={!wf.trigger || PERSON_TRIGGERS.includes(wf.trigger.kind)}
                />
              ) : (
                <WorkflowPanel
                  wf={wf}
                  passed={passed}
                  problems={problems}
                  showAll={showAll}
                  onChange={(fn, label) => {
                    const next = structuredClone(wf);
                    fn(next);
                    change(next, label);
                  }}
                  onShow={(id) => {
                    setSelected(id === "wf" ? null : id);
                    if (id !== "wf") fit([id]);
                  }}
                  nameOf={(id) => {
                    if (id === "wf") return "Feste Werte";
                    if (id === "t" && !wf.trigger) return "";
                    const s = findStep(wf, id);
                    return s ? stepLabel(s) : "";
                  }}
                  onClose={() => setView((v) => ({ ...v, panelHidden: true }))}
                />
              )}
            </fieldset>
          </aside>
        )}
      </div>
      {palette && (
        <Palette
          title={palette.mode === "commands" ? "Befehle" : palette.target === "trigger" ? "Auslöser wählen" : "Baustein einfügen"}
          commands={palette.mode === "commands" ? commands : []}
          blocks={visibleBlocks(role.id).filter((b) => (palette.target === "trigger" ? b.trigger : palette.mode === "commands" || !b.trigger || !wf.trigger))}
          hiddenNote={BLOCKS.length > visibleBlocks(role.id).length ? "Einige Bausteine sind für Sie nicht freigeschaltet." : undefined}
          onClose={() => setPalette(null)}
          onPick={(b) => pick(b, palette.target)}
        />
      )}
      {dialog === "published" && published && (
        <Modal title={`Formular „${published.title}“`} wide onClose={() => setDialog(null)}>
          <PublishedPanel
            form={published}
            onShare={() => {
              setDialog(null);
              onShare({
                kind: "form",
                id: published.id,
                name: published.title,
                path: published.path,
                shares: [{ principal: "g-alle", role: "ausfuehren" }],
              });
            }}
          />
        </Modal>
      )}
      {dialog === "text" && (
        <Modal title="Textansicht" wide onClose={() => setDialog(null)}>
          <p className="field__hint">Für Fachleute: derselbe Ablauf als Text. Im Produkt lässt er sich auch hier bearbeiten; beide Ansichten bleiben gleich.</p>
          <pre className="code">{toText(wf)}</pre>
        </Modal>
      )}
      {dialog === "keys" && (
        <Modal title="Tastenkürzel" onClose={() => setDialog(null)}>
          <dl className="keys">
            {[
              ["Strg+K", "Befehle"],
              ["/", "Baustein suchen und einfügen"],
              ["Strg+Z", "Rückgängig"],
              ["Strg+Umschalt+Z", "Wiederholen"],
              ["Entf", "Ausgewählten Schritt löschen (mit Rückgängig)"],
              ["Esc", "Verschieben oder Menü abbrechen"],
              ["@", "Im Textfeld: Wert einfügen"],
            ].map(([k, v]) => (
              <div key={k}>
                <dt>
                  <kbd className="kbd">{k}</kbd>
                </dt>
                <dd>{v}</dd>
              </div>
            ))}
          </dl>
        </Modal>
      )}
      {dialog === "release" && (
        <ReleaseDialog
          wf={wf}
          active={active}
          problems={problems.length}
          tested={testValid}
          levels={levels}
          onTest={() => (setDialog(null), runTest())}
          onClose={() => setDialog(null)}
          onSubmit={(cosmetic) => {
            setDialog(null);
            if (cosmetic) {
              change({ ...wf, status: "aktiv" }, "Übernommen");
              say("Übernommen und aktiv: Es haben sich nur Namen oder Notizen geändert, eine neue Freigabe ist nicht nötig.");
            } else {
              const next = { ...wf, status: "pruefung" as const };
              change(next, "Eingereicht");
              onSubmit(next);
              say("Eingereicht. Die Prüfenden sehen den Ablauf jetzt in ihrer Aufgabenliste.");
            }
          }}
        />
      )}
    </Canvas.Provider>
  );
}

// --- Small pieces -----------------------------------------------------------------

function Menu({ children, onClose, label, end }: { children: React.ReactNode; onClose: () => void; label: string; end?: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const on = (e: MouseEvent) => !ref.current?.parentElement?.contains(e.target as Node) && onClose();
    const key = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("mousedown", on);
    window.addEventListener("keydown", key);
    ref.current?.querySelector<HTMLElement>("button")?.focus();
    return () => (window.removeEventListener("mousedown", on), window.removeEventListener("keydown", key));
  }, [onClose]);
  return (
    <div ref={ref} className={`menu menu--wide${end ? " menu--end" : " menu--start"}`} role="menu" aria-label={label}>
      {children}
    </div>
  );
}

function Seg({ label, options, value, onChange }: { label: string; options: [string, string][]; value: string; onChange: (v: string) => void }) {
  return (
    <div className="segmented segmented--sm" role="radiogroup" aria-labelledby={label}>
      {options.map(([v, l]) => (
        <button key={v} type="button" role="radio" aria-checked={value === v} className={value === v ? "is-on" : ""} onClick={() => onChange(v)}>
          {l}
        </button>
      ))}
    </div>
  );
}

// --- Empty state ----------------------------------------------------------------------

// Each part of the description maps to at most one block; the first match
// in this order wins ("Antwort entwerfen" is a draft, not sending).
const DRAFT_RULES: [RegExp, string][] = [
  [/einordn|kategor|sortier/i, "einordnen"],
  [/wissen|unterlagen|wiki|nachschlag/i, "wissen"],
  [/entw(u|ü)rf|formulier|antwort schreib/i, "entwerfen"],
  [/freigab|freigeb|genehmig|absegn|zustimm/i, "freigabe"],
  [/mail an|antwort (send|schick)|send|schick|verschick/i, "mail-senden"],
  [/benachrichtig|bescheid|inform|bestätig/i, "benachrichtigen"],
  [/crm/i, "crm-notiz"],
  [/aufgabe|prüfen lassen|erledig/i, "aufgabe"],
];

const TRIGGER_RULES: [RegExp, string][] = [
  [/formular|antrag|ausfüll/i, "formular-ausloeser"],
  [/mail|postfach/i, "mail-eingang"],
  [/jeden|täglich|wöchentlich|montag|uhr/i, "zeitplan"],
  [/datei|ablage|ordner|scan|rechnung/i, "datei-neu"],
];


export interface DraftInfo {
  total: number;
  recognised: number;
  unknown: string[];
}

/** Draft a flow from a description. Every part is either recognised as a
 * block or kept as a placeholder step that says what was not understood;
 * nothing is dropped silently. */
const draftFrom = (text: string, wf: Workflow, role: Role): { wf: Workflow; info: DraftInfo } => {
  const parts = text
    .replace(/[.!?]+\s*$/, "")
    .split(/,|;|\.\s|\s(?:und|dann|danach|anschließend)\s/i)
    .map((p) => p.trim())
    .filter(Boolean);
  const first = parts[0] ?? "";
  const startsWithWhen = /^(wenn|sobald|falls|bei|jeden|täglich)\b/i.test(first);
  const trigFrom = (t: string) => TRIGGER_RULES.find(([re]) => re.test(t))?.[1];
  const trig = (startsWithWhen && trigFrom(first)) || trigFrom(text) || "von-hand";
  let next: Workflow = { ...structuredClone(wf), description: text.trim() };
  const tk = BLOCK[trig] ? trig : "formular-ausloeser";
  next = setTrigger(next, { ...newStep(tk, next), review: true });
  const rest = /:/.test(first) ? first.split(":").slice(1).join(":").trim() : "";
  const body = startsWithWhen ? [...(rest ? [rest] : []), ...parts.slice(1)] : parts;
  const unknown: string[] = [];
  let recognised = startsWithWhen ? 1 : 0;
  for (const part of body) {
    const k = DRAFT_RULES.find(([re]) => re.test(part))?.[1];
    if (k && BLOCK[k] && BLOCK[k]!.allowed.includes(role.id)) {
      const step = {
        ...newStep(k, next),
        review: true,
        title: part.length <= 40 ? part.replace(/^./, (m) => m.toUpperCase()) : undefined,
      };
      const to = /mail an\s+([^\s,]+@[^\s,]+)/i.exec(part)?.[1];
      if (k === "mail-senden" && to) step.config = { ...step.config, an: to };
      next = insertStep(next, { seq: "root", index: next.steps.length }, step);
      recognised++;
    } else {
      unknown.push(part);
      next = insertStep(
        next,
        { seq: "root", index: next.steps.length },
        {
          ...newStep("aufgabe", next),
          review: true,
          title: `Nicht erkannt: „${part.slice(0, 32)}${part.length > 32 ? "…" : ""}“`,
        },
      );
    }
  }
  const name = text
    .trim()
    .replace(/^(wenn|sobald|falls)\s+/i, "")
    .replace(/[.!?]+$/, "");
  next.name = (name.length > 60 ? `${name.slice(0, 57)}…` : name).replace(/^./, (m) => m.toUpperCase());
  return {
    wf: next,
    info: {
      total: body.length + (startsWithWhen ? 1 : 0),
      recognised,
      unknown,
    },
  };
};

function EmptyStart({
  role,
  wf,
  onTrigger,
  onTemplate,
  onDraft,
}: {
  role: Role;
  wf: Workflow;
  onTrigger: (kind: string) => void;
  onTemplate: (id: string) => void;
  onDraft: (wf: Workflow, info: DraftInfo) => void;
}) {
  const [text, setText] = useState("");
  const triggers = visibleBlocks(role.id).filter((b) => b.trigger);
  return (
    <div className="start">
      <div className="start__card card">
        <h2 className="start__title">Wann soll es losgehen?</h2>
        <p className="muted">Wählen Sie, was den Ablauf startet. Danach fügen Sie Schritt für Schritt hinzu.</p>
        <ul className="tiles">
          {triggers.map((b) => (
            <li key={b.kind}>
              <button type="button" className="tile" onClick={() => onTrigger(b.kind)} data-testid={`start-${b.kind}`}>
                <span className={`node-icon tone-${b.group}`}>
                  <Icon name={b.icon} size={18} />
                </span>
                <span className="tile__label">{b.label}</span>
                <span className="tile__desc">{b.description}</span>
              </button>
            </li>
          ))}
        </ul>
      </div>
      <div className="start__row">
        <div className="start__card card">
          <h2 className="start__title">
            <Icon name="spark" size={18} /> Beschreiben Sie, was passieren soll
          </h2>
          <label htmlFor="nl" className="visually-hidden">
            Beschreibung des Ablaufs
          </label>
          <textarea
            id="nl"
            className="textarea"
            rows={3}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="z. B. Wenn eine Mail im Vertrieb ankommt, einordnen, Antwort entwerfen, freigeben lassen und senden."
          />
          <p className="field__hint">Erstellt einen Entwurf. Jeder Schritt ist als „bitte prüfen“ markiert; nichts läuft, bevor Sie testen und einreichen.</p>
          <button
            type="button"
            className="btn btn--secondary"
            disabled={!text.trim()}
            onClick={() => {
              const d = draftFrom(text, wf, role);
              onDraft(d.wf, d.info);
            }}
            data-testid="nl-draft"
          >
            Entwurf erstellen
          </button>
        </div>
        <div className="start__card card">
          <h2 className="start__title">
            <Icon name="templates" size={18} /> Oder mit einer Vorlage beginnen
          </h2>
          <ul className="tpl-list">
            {TEMPLATES.slice(0, 4).map((t) => (
              <li key={t.id}>
                <button type="button" className="tpl" onClick={() => onTemplate(t.id)}>
                  <span className="tpl__name">{t.workflow.name}</span>
                  <span className="muted small">
                    {t.area} · {t.workflow.steps.length + 1} Schritte · ca. {t.minutes} Min.
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </div>
  );
}

// --- Guided first steps ---------------------------------------------------

const coachSteps = (wf: Workflow, tested: boolean) => {
  const steps = [
    "Wählen Sie in der Mitte „Formular wird abgeschickt“ als Auslöser.",
    "Rechts erscheint das Formular. Geben Sie ihm einen Titel, etwa „Antrag auf Anschaffung“, und legen Sie die Felder „Was“ und „Betrag in Euro“ an.",
    "Klicken Sie unten bei „Häufig danach“ auf „Freigabe einholen“, oder ziehen Sie den Baustein aus „Menschen“ links auf das +.",
    "Wählen Sie, wer entscheidet, etwa „Einkaufsleitung“, und schreiben Sie, was entschieden werden soll. Mit @ übernehmen Sie den Betrag aus dem Formular.",
    "Fügen Sie „Benachrichtigen“ an und schreiben Sie der Person, die den Antrag gestellt hat, das Ergebnis.",
    "Klicken Sie oben auf „Testen“. Die Ergebnisse erscheinen direkt an den Schritten.",
  ];
  const t = wf.trigger;
  const fields = (t?.config.felder as { label: string }[] | undefined) ?? [];
  const all = flatten(wf);
  const approval = all.find((s) => s.kind === "freigabe");
  const notify = all.find((s) => s.kind === "benachrichtigen");
  const done = [
    t?.kind === "formular-ausloeser",
    !!t && !!String(t.config.titel ?? "").trim() && fields.filter((f) => f.label.trim()).length >= 2,
    !!approval,
    !!approval && ((approval.config.wer as string[] | undefined)?.length ?? 0) > 0 && !!String(approval.config.titel ?? "").trim(),
    !!notify && ((notify.config.an as string[] | undefined)?.length ?? 0) > 0 && !!String(notify.config.text ?? "").trim(),
    tested,
  ];
  const index = done.findIndex((d) => !d);
  return { steps, index: index < 0 ? steps.length : index };
};

// --- Release -----------------------------------------------------------------------

const TONE_CLASS = {
  gruen: "success",
  blau: "info",
  gelb: "warning",
  rot: "danger",
  grau: "neutral",
} as const;

function ReleaseDialog({
  wf,
  active,
  problems,
  tested,
  levels,
  onTest,
  onClose,
  onSubmit,
}: {
  wf: Workflow;
  active: Workflow | null;
  problems: number;
  tested: boolean;
  levels: ReturnType<typeof useLevels>;
  onTest: () => void;
  onClose: () => void;
  onSubmit: (cosmetic: boolean) => void;
}) {
  const r = risk(wf);
  const c = changes(active, wf);
  const [fast, setFast] = useState(false);
  const [reason, setReason] = useState("");
  const [note, setNote] = useState("");
  const blocked = problems > 0;
  const lv = levels[r.level];
  return (
    <Modal
      title={c.cosmetic ? "Änderung übernehmen" : "Zur Freigabe einreichen"}
      wide
      onClose={onClose}
      footer={
        <>
          <button type="button" className="btn btn--ghost" onClick={onClose}>
            Abbrechen
          </button>
          <button
            type="button"
            className="btn btn--primary"
            disabled={blocked || (fast && !reason.trim())}
            onClick={() => onSubmit(c.cosmetic)}
            data-testid="submit-confirm"
          >
            {c.cosmetic ? "Übernehmen" : "Einreichen"}
          </button>
        </>
      }
    >
      {blocked && (
        <div className="alert alert--warning" role="alert">
          <Icon name="warn" size={16} className="alert__icon" />
          <div className="alert__body">Erst die {problems} offenen Angaben ergänzen. Sie sind jetzt an den Schritten markiert.</div>
        </div>
      )}
      {!blocked && !tested && (
        <div className="alert alert--info">
          <Icon name="info" size={16} className="alert__icon" />
          <div className="alert__body">
            Noch nicht getestet. Ein Test mit Beispieldaten zeigt, ob alles so läuft wie gedacht.{" "}
            <button type="button" className="btn btn--link" onClick={onTest}>
              Jetzt testen
            </button>
          </div>
        </div>
      )}
      <section className="release-sec">
        <h3>Was hat sich geändert?</h3>
        <ul data-testid="change-lines">
          {c.lines.map((l, i) => (
            <li key={i}>{l}</li>
          ))}
        </ul>
      </section>
      {c.cosmetic ? (
        <p className="field__hint">
          Es haben sich nur Namen oder Notizen geändert. Das ändert nicht, was der Ablauf tut; Sie können die Änderung selbst übernehmen. Das
          wird protokolliert. Sobald ein Schritt an eine andere Stelle im Ablauf rückt, ist eine Prüfung nötig.
        </p>
      ) : (
        <>
          <section className="release-sec">
            <h3>
              Risikostufe{" "}
              <span className={`badge badge--${TONE_CLASS[lv.tone]}`} data-testid="risk-level">
                {lv.label}
              </span>
            </h3>
            <p className="field__hint">Warum diese Stufe? Der Ablauf …</p>
            <ul>
              {r.reasons.map((x, i) => (
                <li key={i}>{x.replace(/^Er /, "").replace(/^./, (m) => m.toLowerCase())}</li>
              ))}
            </ul>
          </section>
          <section className="release-sec">
            <h3>Wer muss zustimmen?</h3>
            {r.slots.length === 0 ? (
              <p>Niemand. Sie können den Ablauf selbst aktivieren, weil er nur Sie betrifft.</p>
            ) : (
              <ol className="slots">
                {r.slots.map((s) => (
                  <li key={s.role}>
                    <strong>{s.role}</strong>: {s.who}. <span className="muted">Sie {s.why}.</span>
                  </li>
                ))}
              </ol>
            )}
            <p className="field__hint">
              Sie können Ihren eigenen Ablauf nicht selbst freigeben (Vier-Augen-Prinzip).{" "}
              {active ? `Bis zur Freigabe läuft Version ${active.version} unverändert weiter.` : ""}
            </p>
          </section>
          <div className="field">
            <label htmlFor="rel-note" className="field__label">
              Hinweis für die Prüfenden (optional)
            </label>
            <textarea id="rel-note" className="textarea" rows={2} value={note} onChange={(e) => setNote(e.target.value)} />
          </div>
          {(r.level === "T" || r.level === "H") && (
            <div className="field">
              <label className="check">
                <input type="checkbox" checked={fast} onChange={(e) => setFast(e.target.checked)} /> Es eilt: Eilweg nutzen
              </label>
              <p className="field__hint">
                Eine prüfende Person gibt sofort frei; die Datenverantwortung prüft innerhalb von 5 Arbeitstagen nach. Ohne Nachprüfung wird der Ablauf danach
                automatisch gestoppt.
              </p>
              {fast && (
                <>
                  <label htmlFor="rel-reason" className="field__label">
                    Warum eilt es? (Pflicht)
                  </label>
                  <input id="rel-reason" className="input" value={reason} onChange={(e) => setReason(e.target.value)} />
                </>
              )}
            </div>
          )}
        </>
      )}
    </Modal>
  );
}
