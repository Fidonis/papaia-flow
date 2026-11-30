// Canvas nodes: steps, insertion points, branch pills (with their condition),
// collapsed blocks, the trigger slot and the end marker. State that changes
// often (selection, test run, drag) comes from a context so that the
// computed layout stays stable.

import { Handle, Position, type NodeProps } from "@xyflow/react";
import { createContext, useContext, useEffect, useRef, useState } from "react";
import { blockOf } from "./catalogue";
import { Icon } from "./Icon";
import type { BranchNodeData, DropNodeData, NoteNodeData, StepNodeData, SummaryNodeData } from "./layout";
import type { TestState } from "./logic";
import type { Slot } from "./model";
import { setupProgress, stepLabel } from "./model";
import { changedOptions } from "./settings";
import type { Step, StickyNote } from "./types";

export type DragItem = { type: "block"; kind: string } | { type: "step"; id: string } | { type: "branch"; stepId: string; index: number };

export type MenuAction = "duplicate" | "move" | "disable" | "delete" | "wrap" | "test" | "focus" | "collapse" | "note";

export interface TestOut {
  line: string;
  input: { label: string; value: string }[];
  output: { label: string; value: string }[];
}

export interface CanvasCtx {
  selected: string | null;
  select: (id: string | null, branch?: number) => void;
  problems: Record<string, number>;
  showAll: boolean;
  test: Record<string, TestState>;
  testOut: Record<string, TestOut>;
  drag: DragItem | null;
  setDrag: (d: DragItem | null) => void;
  canDrop: (slot: Slot) => boolean;
  drop: (slot: Slot, from?: { kind?: string; stepId?: string }) => void;
  dropTrigger: (kind: string) => void;
  openInsert: (slot: Slot | "trigger") => void;
  summary: (id: string) => string;
  collapsed: Set<string>;
  action: (id: string, a: MenuAction) => void;
  health: Record<string, { ok: boolean; text: string }>;
  reorder: (stepId: string, from: number, to: number) => void;
  moving: string | null;
  notes: Record<string, StickyNote>;
  updateNote: (id: string, patch: Partial<StickyNote> | null) => void;
}

export const Canvas = createContext<CanvasCtx | null>(null);
const useCanvas = () => {
  const c = useContext(Canvas);
  if (!c) throw new Error("canvas context missing");
  return c;
};

const hidden = { opacity: 0, pointerEvents: "none" as const };

const TEST_LABEL: Record<TestState, string> = {
  wartet: "wartet",
  läuft: "läuft gerade",
  erledigt: "erledigt",
  übersprungen: "übersprungen",
};

const ends = (lr: boolean) => ({ in: lr ? Position.Left : Position.Top, out: lr ? Position.Right : Position.Bottom });

function useOutside(open: boolean, close: () => void) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const on = (e: MouseEvent) => !ref.current?.contains(e.target as Node) && close();
    window.addEventListener("mousedown", on);
    return () => window.removeEventListener("mousedown", on);
  }, [open, close]);
  return ref;
}

function NodeMenu({ step, trigger }: { step: Step; trigger: boolean }) {
  const c = useCanvas();
  const [open, setOpen] = useState(false);
  const ref = useOutside(open, () => setOpen(false));
  const b = blockOf(step.kind);
  const items: [MenuAction, string, boolean][] = trigger
    ? [
        ["test", "Diesen Schritt testen", true],
        ["note", "Notiz anheften", true],
        ["delete", "Auslöser entfernen", true],
      ]
    : [
        ["test", "Diesen Schritt testen", !b.container],
        ["duplicate", "Duplizieren", true],
        ["move", "Verschieben …", true],
        ["disable", step.disabled ? "Wieder aktivieren" : "Deaktivieren", true],
        ["wrap", "In „Bei Fehler absichern“ einpacken", b.kind !== "absichern"],
        ["focus", "Nur diesen Bereich zeigen", !!b.container],
        ["note", "Notiz anheften", true],
        ["delete", "Löschen", true],
      ];
  return (
    <div className="node-menu nodrag" ref={ref}>
      <button
        type="button"
        className="node-menu__btn"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`Aktionen für „${stepLabel(step)}“`}
        onClick={(e) => (e.stopPropagation(), setOpen((o) => !o))}
      >
        <span aria-hidden="true">⋯</span>
      </button>
      {open && (
        <div
          className="menu"
          role="menu"
          onKeyDown={(e) => {
            const list = [...(ref.current?.querySelectorAll<HTMLButtonElement>("[role=menuitem]") ?? [])];
            const i = list.indexOf(document.activeElement as HTMLButtonElement);
            if (e.key === "ArrowDown") (e.preventDefault(), list[(i + 1) % list.length]?.focus());
            if (e.key === "ArrowUp") (e.preventDefault(), list[(i - 1 + list.length) % list.length]?.focus());
            if (e.key === "Escape") (e.preventDefault(), setOpen(false));
          }}
        >
          {items
            .filter(([, , on]) => on)
            .map(([a, label], i) => (
              <button
                key={a}
                type="button"
                role="menuitem"
                autoFocus={i === 0}
                className={`menu__item${a === "delete" ? " menu__item--danger" : ""}`}
                onClick={(e) => {
                  e.stopPropagation();
                  setOpen(false);
                  c.action(step.id, a);
                }}
              >
                {label}
              </button>
            ))}
        </div>
      )}
    </div>
  );
}

function TestChip({ id }: { id: string }) {
  const c = useCanvas();
  const out = c.testOut[id];
  const [open, setOpen] = useState(false);
  const ref = useOutside(open, () => setOpen(false));
  if (!out) return null;
  return (
    <div className="test-chip nodrag" ref={ref}>
      <button type="button" className="test-chip__btn" aria-expanded={open} onClick={(e) => (e.stopPropagation(), setOpen((o) => !o))}>
        <span aria-hidden="true">✓</span> {out.line}
      </button>
      {open && (
        <div className="popover test-pop" role="dialog" aria-label="Ein- und Ausgang im Test">
          <h4>Eingang</h4>
          {out.input.length ? (
            <dl>
              {out.input.map((x, i) => (
                <div key={i}>
                  <dt>{x.label}</dt>
                  <dd>{x.value}</dd>
                </div>
              ))}
            </dl>
          ) : (
            <p className="muted small">Nichts aus früheren Schritten.</p>
          )}
          <h4>Ausgang</h4>
          {out.output.length ? (
            <dl>
              {out.output.map((x, i) => (
                <div key={i}>
                  <dt>{x.label}</dt>
                  <dd>{x.value}</dd>
                </div>
              ))}
            </dl>
          ) : (
            <p className="muted small">Liefert keine Werte.</p>
          )}
        </div>
      )}
    </div>
  );
}

export function StepNode({ data }: NodeProps) {
  const { step, trigger, lr } = data as StepNodeData;
  const c = useCanvas();
  const b = blockOf(step.kind);
  const n = c.problems[step.id] ?? 0;
  const t = c.test[step.id];
  const sel = c.selected === step.id;
  const label = stepLabel(step);
  const sum = c.summary(step.id);
  const prog = setupProgress(step);
  const power = changedOptions(step);
  const health = c.health[step.id];
  const e = ends(lr);
  const isCollapsed = c.collapsed.has(step.id);
  const err = c.showAll && n > 0;
  return (
    <div
      className={`node tone-${b.group}${sel ? " is-selected" : ""}${err ? " has-error" : ""}${t ? ` test-${t}` : ""}${
        step.disabled ? " is-disabled" : ""
      }${c.moving === step.id ? " is-moving" : ""}`}
      data-testid={`step-${step.id}`}
    >
      {!trigger && <Handle type="target" position={e.in} isConnectable={false} style={hidden} />}
      <button
        type="button"
        className="node__main"
        onClick={() => c.select(step.id)}
        aria-pressed={sel}
        aria-label={`${trigger ? "Auslöser: " : ""}${label}${sum ? `, ${sum}` : ""}${
          prog.done < prog.total ? `, Einrichten ${prog.done} von ${prog.total}` : ""
        }${step.disabled ? ", deaktiviert" : ""}${t ? `, Testlauf: ${TEST_LABEL[t]}` : ""}`}
      >
        <span className={`node-icon tone-${b.group}`}>
          <Icon name={b.icon} size={17} />
        </span>
        <span className="node__text">
          <span className="node__title">{label}</span>
          <span className="node__sub">{step.disabled
              ? "deaktiviert, wird übersprungen"
              : sum || (b.container === "decision" ? `${step.branches?.length ?? 0} Wege` : b.label)}</span>
        </span>
      </button>
      <div className="node__badges">
        {prog.total > 0 && prog.done < prog.total && (
          <span className={`setup-chip${err ? " setup-chip--error" : ""}`}>
            {err ? <Icon name="warn" size={12} /> : null} Einrichten · {prog.done} von {prog.total}
          </span>
        )}
        {step.review && <span className="badge badge--info">bitte prüfen</span>}
        {power.length > 0 && (
          <span className="power" title={`Angepasst: ${power.join(", ")}`} aria-label={`Angepasste Einstellungen: ${power.join(", ")}`}>
            <Icon name="sliders" size={12} />
          </span>
        )}
        {health && !t && (
          <span className={`health ${health.ok ? "ok" : "bad"}`} title={health.text} aria-label={health.text}>
            <span className="health__dot" />
          </span>
        )}
        <TestChip id={step.id} />
      </div>
      {b.container && (
        <button
          type="button"
          className="node__collapse nodrag"
          aria-expanded={!isCollapsed}
          aria-label={isCollapsed ? `„${label}“ aufklappen` : `„${label}“ einklappen`}
          onClick={(ev) => (ev.stopPropagation(), c.action(step.id, "collapse"))}
        >
          <Icon name={isCollapsed ? "chevronRight" : "chevronDown"} size={14} />
        </button>
      )}
      <NodeMenu step={step} trigger={trigger} />
      {t === "erledigt" && !c.testOut[step.id] && <span className="node__tick" aria-hidden="true">✓</span>}
      <Handle type="source" position={e.out} isConnectable={false} style={hidden} />
    </div>
  );
}

export function DropNode({ data }: NodeProps) {
  const { slot, persistent } = data as DropNodeData;
  const c = useCanvas();
  const [over, setOver] = useState(false);
  const blockDrag = c.drag?.type === "block" && !blockOf(c.drag.kind).trigger;
  const valid = (blockDrag || c.drag?.type === "step" || !!c.moving) && c.canDrop(slot);
  const armed = valid;
  return (
    <div className={`drop-wrap${persistent ? " is-persistent" : ""}${armed ? " is-armed" : ""}`}>
      <button
        type="button"
        className={`drop nodrag${armed ? " armed" : ""}${over ? " over" : ""}`}
        aria-label={c.moving ? "Schritt hierher verschieben" : "Hier einen Schritt einfügen"}
        title={c.moving ? "Hierher verschieben" : "Hier einfügen"}
        data-testid={`drop-${slot.seq}@${slot.index}`}
        onClick={() => (c.moving ? valid && c.drop(slot) : c.openInsert(slot))}
        onDragOver={(e) => {
          // The drag data decides, not only React state: the first dragover
          // can arrive before the state of dragstart is rendered.
          const types = [...e.dataTransfer.types];
          const carries = types.includes("application/x-flow-block") || types.includes("application/x-flow-step");
          if (!valid && !(carries && c.canDrop(slot))) return;
          e.preventDefault();
          e.dataTransfer.dropEffect = types.includes("application/x-flow-step") ? "move" : "copy";
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          e.stopPropagation();
          setOver(false);
          const kind = e.dataTransfer.getData("application/x-flow-block") || undefined;
          const stepId = e.dataTransfer.getData("application/x-flow-step") || undefined;
          if (valid || kind || stepId) c.drop(slot, { kind, stepId });
        }}
      >
        <Icon name="plus" size={15} />
      </button>
    </div>
  );
}

export function TriggerSlotNode({ data }: NodeProps) {
  const { lr } = data as { lr: boolean };
  const c = useCanvas();
  const [over, setOver] = useState(false);
  const accepts = c.drag?.type === "block" && blockOf(c.drag.kind).trigger;
  return (
    <div className="slot-wrap">
      <button
        type="button"
        className={`trigger-slot nodrag${accepts ? " armed" : ""}${over ? " over" : ""}`}
        data-testid="trigger-slot"
        onClick={() => c.openInsert("trigger")}
        onDragOver={(e) => {
          if (!accepts) return;
          e.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          e.stopPropagation();
          setOver(false);
          if (c.drag?.type === "block") c.dropTrigger(c.drag.kind);
        }}
      >
        <strong>Wann soll es losgehen?</strong>
        <span>Auslöser hierher ziehen oder klicken</span>
      </button>
      <Handle type="source" position={ends(lr).out} isConnectable={false} style={hidden} />
    </div>
  );
}

export function BranchNode({ data }: NodeProps) {
  const d = data as BranchNodeData;
  const c = useCanvas();
  const [over, setOver] = useState(false);
  const e = ends(d.lr);
  const canReorder = (d.container === "decision" || d.container === "parallel") && !d.otherwise;
  const accepts = c.drag?.type === "branch" && c.drag.stepId === d.stepId && c.drag.index !== d.index && !d.otherwise;
  return (
    <div className={`pill-wrap${accepts ? " is-armed" : ""}${over ? " is-over" : ""}`}>
      <Handle type="target" position={e.in} isConnectable={false} style={hidden} />
      <button
        type="button"
        className={`pill-node nodrag${d.otherwise ? " is-otherwise" : ""}${d.condition ? "" : d.container === "decision" && !d.otherwise ? " is-open" : ""}`}
        draggable={canReorder}
        onDragStart={(ev) => {
          ev.dataTransfer.setData("application/x-flow-branch", `${d.stepId}#${d.index}`);
          c.setDrag({ type: "branch", stepId: d.stepId, index: d.index });
        }}
        onDragEnd={() => c.setDrag(null)}
        onDragOver={(ev) => {
          if (!accepts) return;
          ev.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(ev) => {
          ev.preventDefault();
          setOver(false);
          if (c.drag?.type === "branch") c.reorder(d.stepId, c.drag.index, d.index);
          c.setDrag(null);
        }}
        onClick={() => c.select(d.stepId, d.index)}
        title={canReorder ? "Klicken zum Bearbeiten, ziehen zum Umsortieren" : "Klicken zum Bearbeiten"}
        aria-label={`Weg „${d.label}“${d.condition ? `: ${d.condition}` : d.otherwise ? ": sonst" : ""}. Bedingung bearbeiten`}
      >
        <span className="pill-node__label">{d.label}</span>
        {d.condition && <span className="pill-node__cond">{d.condition}</span>}
        {!d.condition && d.container === "decision" && !d.otherwise && <span className="pill-node__cond">Bedingung festlegen</span>}
      </button>
      <Handle type="source" position={e.out} isConnectable={false} style={hidden} />
    </div>
  );
}

export function SummaryNode({ data }: NodeProps) {
  const d = data as SummaryNodeData;
  const c = useCanvas();
  const e = ends(d.lr);
  return (
    <div className="summary-wrap">
      <Handle type="target" position={e.in} isConnectable={false} style={hidden} />
      <button type="button" className="summary-node nodrag" onClick={() => c.action(d.stepId, "collapse")}>
        {d.count} {d.count === 1 ? "Schritt" : "Schritte"} in {d.ways} {d.ways === 1 ? "Bereich" : "Wegen"} · aufklappen
      </button>
      <Handle type="source" position={e.out} isConnectable={false} style={hidden} />
    </div>
  );
}

export function EndNode({ data }: NodeProps) {
  const { lr } = data as { lr: boolean };
  return (
    <div className="end-pill">
      <Handle type="target" position={ends(lr).in} isConnectable={false} style={hidden} />
      Ende
    </div>
  );
}

const NOTE_COLOURS: StickyNote["colour"][] = ["gelb", "blau", "gruen", "rosa", "grau"];

/** Minimal markdown: **fett**, *kursiv*, Zeilen mit "- " als Liste. */
const renderNote = (text: string) => {
  const inline = (t: string, k: number) =>
    t.split(/(\*\*[^*]+\*\*|\*[^*]+\*)/g).map((part, i) =>
      part.startsWith("**") && part.endsWith("**") ? <strong key={`${k}-${i}`}>{part.slice(2, -2)}</strong> : part.startsWith("*") && part.endsWith("*") && part.length > 2 ? <em key={`${k}-${i}`}>{part.slice(1, -1)}</em> : part,
    );
  const lines = text.split("\n");
  const out: React.ReactNode[] = [];
  let list: React.ReactNode[] = [];
  lines.forEach((l, i) => {
    if (l.startsWith("- ")) list.push(<li key={i}>{inline(l.slice(2), i)}</li>);
    else {
      if (list.length) out.push(<ul key={`u${i}`}>{list}</ul>), (list = []);
      out.push(l ? <p key={i}>{inline(l, i)}</p> : <br key={i} />);
    }
  });
  if (list.length) out.push(<ul key="u-end">{list}</ul>);
  return out;
};

const COLOUR_NAME: Record<string, string> = { gelb: "Gelb", blau: "Blau", gruen: "Grün", rosa: "Rosa", grau: "Grau", yellow: "Gelb", blue: "Blau", green: "Grün", pink: "Rosa", grey: "Grau" };

export function NoteNode({ data, selected }: NodeProps) {
  const { id } = data as NoteNodeData;
  const c = useCanvas();
  const n = c.notes[id];
  const [edit, setEdit] = useState(!n?.text);
  if (!n) return null;
  return (
    <div className={`note note--${n.colour}${selected ? " is-selected" : ""}`} data-testid={`note-${id}`}>
      <div className="note__bar">
        <span className="note__grip">
          <Icon name="sticky" size={12} /> Notiz
        </span>
        <span className="note__tools nodrag">
          {NOTE_COLOURS.map((col) => (
            <button key={col} type="button" className={`swatch swatch--${col}${n.colour === col ? " is-on" : ""}`} aria-label={`Farbe ${COLOUR_NAME[col] ?? col}`} aria-pressed={n.colour === col} onClick={() => c.updateNote(id, { colour: col })} />
          ))}
          <button type="button" className="note__btn" aria-label={edit ? "Fertig" : "Bearbeiten"} onClick={() => setEdit((e) => !e)}>
            <Icon name={edit ? "check" : "pencil"} size={12} />
          </button>
          <button type="button" className="note__btn" aria-label="Notiz löschen" onClick={() => c.updateNote(id, null)}>
            <Icon name="trash" size={12} />
          </button>
        </span>
      </div>
      {edit ? (
        <textarea
          className="note__text nodrag nowheel"
          autoFocus
          aria-label="Text der Notiz"
          value={n.text}
          placeholder="Notiz für das Team"
          onChange={(e) => c.updateNote(id, { text: e.target.value })}
          onBlur={() => n.text && setEdit(false)}
        />
      ) : (
        <div className="note__body nowheel" onDoubleClick={() => setEdit(true)}>
          {renderNote(n.text)}
        </div>
      )}
    </div>
  );
}

export const nodeTypes = {
  note: NoteNode,
  step: StepNode,
  drop: DropNode,
  triggerSlot: TriggerSlotNode,
  branch: BranchNode,
  summary: SummaryNode,
  end: EndNode,
};
