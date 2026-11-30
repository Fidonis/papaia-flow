// Editor prototype for spike (d). Keyboard map (also shown on screen):
//   Tab / Shift+Tab   move focus between steps (React Flow node focus)
//   a                 insert a step (after the focused step, or inside it)
//   t                 add a trigger
//   r                 rename the focused step
//   e                 edit the `when` expression of the focused step
//   f                 set a field of the focused step
//   Alt+ArrowUp/Down  move the focused step within its list
//   Ctrl+S            save: show the text and the digest from the API
import { Background, ReactFlow, type Edge, type Node } from "@xyflow/react";
import { useEffect, useMemo, useRef, useState } from "react";
import { findStep, flatten, load, steps, type Path, type StepRef } from "./doc";
import { derive, layout } from "./graph";
import {
  addKeyText, insertAnywhereText, moveStepText, renameStepText, setScalarText, setStepFieldText,
} from "./textedit";

const DIGEST_API = "http://127.0.0.1:56401";
const files = import.meta.glob(["../corpus/*.yaml", "../fixtures/*.yaml"], {
  query: "?raw", import: "default", eager: true,
}) as Record<string, string>;

const STEP_TYPES = ["llm@1", "switch@1", "mail/move@1", "mail/send@1", "end@1", "mcp@1", "approval@1", "block@1", "log@1"];

type Dialog =
  | { kind: "insert"; anchor?: string }
  | { kind: "trigger" }
  | { kind: "rename"; id: string }
  | { kind: "when"; id: string; caseOf?: string }
  | { kind: "field"; id: string };

function initialText(): string {
  const name = new URLSearchParams(location.search).get("file") ?? "r1";
  const hit = Object.entries(files).find(([k]) => k.endsWith(`/${name}.yaml`));
  return hit ? hit[1] : files["../corpus/r1.yaml"]!;
}

export function App() {
  const [text, setText] = useState(initialText);
  const [error, setError] = useState<string>();
  const [dialog, setDialog] = useState<Dialog>();
  const [focusId, setFocusId] = useState<string>();
  const [digest, setDigest] = useState<string>();
  const [status, setStatus] = useState("");
  const paneRef = useRef<HTMLDivElement>(null);

  const model = useMemo(() => steps(load(text)), [text]);
  const graph = useMemo(() => {
    const t0 = performance.now();
    const g = derive(model);
    const placed = layout(g.nodes, g.edges);
    (window as unknown as { lastLayoutMs: number }).lastLayoutMs = performance.now() - t0;
    return { nodes: placed, edges: g.edges };
  }, [model]);

  const nodes: Node[] = graph.nodes.map((n) => ({
    id: n.id,
    position: { x: n.x, y: n.y },
    data: { label: `${n.label} · ${n.type}` },
    ariaLabel: `Step ${n.label}, type ${n.type}`,
    draggable: false,
    connectable: false,
  }));
  const edges: Edge[] = graph.edges.map((e) => ({ ...e, label: e.label }));

  // Move focus to the new or edited step once React Flow has rendered it; with
  // no target, focus returns to the pane so the keyboard user is never lost.
  const [focusTick, setFocusTick] = useState(0);
  useEffect(() => {
    if (dialog) return; // an open dialog owns the focus
    let frames = 0;
    let handle = 0;
    const tryFocus = () => {
      const el = focusId
        ? document.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(focusId)}"]`)
        : paneRef.current;
      if (el && el.getBoundingClientRect().width > 0) {
        el.focus();
        if (document.activeElement === el) return;
      }
      if (frames++ < 60) handle = requestAnimationFrame(tryFocus);
    };
    handle = requestAnimationFrame(tryFocus);
    return () => cancelAnimationFrame(handle);
  }, [focusId, focusTick, text, dialog]);

  const apply = (fn: (t: string) => string, message: string, nextFocus?: string) => {
    try {
      setText(fn(text));
      setError(undefined);
      setStatus(message);
      setFocusId(nextFocus);
      setFocusTick((n) => n + 1);
    } catch (e) {
      setError(String(e));
    }
  };

  const focusedStep = (): StepRef | undefined => {
    const id = (document.activeElement as HTMLElement | null)?.closest<HTMLElement>(".react-flow__node")?.dataset.id;
    return id ? flatten(model).find((s) => s.id === id) : undefined;
  };

  const onKeyDown = async (ev: React.KeyboardEvent) => {
    if (dialog) return;
    const step = focusedStep();
    if ((ev.ctrlKey || ev.metaKey) && ev.key === "s") {
      ev.preventDefault();
      const res = await fetch(`${DIGEST_API}/digest`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }),
      });
      const body = (await res.json()) as { digest?: string; error?: string };
      setDigest(body.digest ?? `error: ${body.error}`);
      setStatus("saved");
      return;
    }
    if (ev.altKey && (ev.key === "ArrowUp" || ev.key === "ArrowDown") && step) {
      ev.preventDefault();
      const to = step.index + (ev.key === "ArrowUp" ? -1 : 1);
      if (to < 0) return;
      apply((t) => moveStepText(t, step.seqPath, step.index, to), `moved ${step.id}`, step.id);
      return;
    }
    if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
    const open = (d: Dialog) => {
      ev.preventDefault();
      setDialog(d);
    };
    if (ev.key === "a") open({ kind: "insert", anchor: step?.id });
    else if (ev.key === "t") open({ kind: "trigger" });
    else if (ev.key === "r" && step) open({ kind: "rename", id: step.id });
    else if (ev.key === "e" && step) open({ kind: "when", id: step.id });
    else if (ev.key === "f" && step) open({ kind: "field", id: step.id });
  };

  const close = () => {
    setDialog(undefined);
    setFocusTick((n) => n + 1);
  };

  return (
    <div className="app" style={{ display: "grid", gridTemplateColumns: "2fr 1fr", height: "100vh", font: "14px system-ui" }}>
      <div
        ref={paneRef}
        tabIndex={0}
        role="application"
        aria-label="Flow editor. Press a to insert a step, t to add a trigger."
        onKeyDown={onKeyDown}
        data-testid="pane"
        style={{ position: "relative" }}
      >
        <ReactFlow nodes={nodes} edges={edges} fitView nodesDraggable={false} nodesConnectable={false} edgesFocusable={false}>
          <Background />
        </ReactFlow>
        {dialog && (
          <DialogView
            key={JSON.stringify(dialog)}
            dialog={dialog}
            model={model}
            onCancel={close}
            onDone={(fn, msg, next) => {
              setDialog(undefined);
              apply(fn, msg, next);
            }}
            onSwitchCreated={(id) => setDialog({ kind: "when", id, caseOf: id })}
          />
        )}
      </div>
      <aside style={{ overflow: "auto", borderLeft: "1px solid #ccc", padding: 8 }}>
        <p role="status" aria-live="polite" data-testid="status">{error ? `Error: ${error}` : status}</p>
        <p>Digest (from API): <code data-testid="digest">{digest ?? "-"}</code></p>
        <p style={{ fontSize: 12 }}>Keys: a insert, t trigger, r rename, e expression, f field, Alt+Up/Down move, Ctrl+S save.</p>
        <textarea aria-label="Definition text" data-testid="text" readOnly value={text} style={{ width: "100%", height: "70vh", font: "12px monospace" }} />
      </aside>
    </div>
  );
}

function DialogView(props: {
  dialog: Dialog;
  model: StepRef[];
  onCancel: () => void;
  onDone: (fn: (t: string) => string, message: string, nextFocus?: string) => void;
  onSwitchCreated: (id: string) => void;
}) {
  const { dialog, model, onCancel, onDone } = props;
  const [type, setType] = useState(0);
  const [values, setValues] = useState<string[]>(["", "", ""]);
  const [position, setPosition] = useState("after");
  const first = useRef<HTMLElement>(null);
  useEffect(() => first.current?.focus(), []);
  const anchor = dialog.kind === "insert" && dialog.anchor ? flatten(model).find((s) => s.id === dialog.anchor) : undefined;
  const set = (i: number, v: string) => setValues((old) => old.map((o, j) => (i === j ? v : o)));

  const submit = () => {
    const [a = "", b = "", c = ""] = values;
    switch (dialog.kind) {
      case "insert": {
        const stepType = STEP_TYPES[type]!;
        const id = a || stepType.split(/[@/]/)[0]!;
        const fields: Record<string, unknown> = { id, type: stepType };
        if (stepType === "switch@1") fields.cases = [{ when: "${true}", steps: [] }];
        let seqPath: Path = ["spec", "steps"];
        let index = Number.MAX_SAFE_INTEGER;
        if (anchor && position.startsWith("inside")) {
          const caseIndex = Number(position.split(":")[1] ?? 0);
          seqPath = anchor.childSeqPaths[caseIndex]!;
          index = Number.MAX_SAFE_INTEGER;
        } else if (anchor) {
          seqPath = anchor.seqPath;
          index = anchor.index + 1;
        }
        onDone((t) => insertAnywhereText(t, seqPath, index, fields), `inserted ${id}`, id);
        if (stepType === "switch@1") props.onSwitchCreated(id);
        return;
      }
      case "trigger":
        onDone((t) => {
          const doc = load(t);
          const trig = { id: b || "trigger", type: a, ...(c ? { connection: c } : {}) };
          const triggers = doc.getIn(["spec", "triggers"], true) as { items?: unknown[] } | undefined;
          return triggers?.items?.length === 0
            ? insertAnywhereText(t, ["spec", "triggers"], 0, trig)
            : triggers ? insertAnywhereText(t, ["spec", "triggers"], Number.MAX_SAFE_INTEGER, trig)
              : addKeyText(t, ["spec"], "triggers", [trig]);
        }, `trigger ${b || "trigger"} added`);
        return;
      case "rename":
        onDone((t) => renameStepText(t, dialog.id, a), `renamed to ${a}`, a);
        return;
      case "when":
        onDone((t) => {
          if (dialog.caseOf) {
            return setScalarText(t, [...findStep(load(t), dialog.caseOf).path, "cases", 0, "when"], a);
          }
          return setStepFieldText(t, dialog.id, "when", a);
        }, `expression set on ${dialog.id}`, dialog.id);
        return;
      case "field":
        onDone((t) => setStepFieldText(t, dialog.id, a, b), `field ${a} set on ${dialog.id}`, dialog.id);
    }
  };

  const inputs: [string, string][] =
    dialog.kind === "insert" ? [["Step id", "id"]]
      : dialog.kind === "trigger" ? [["Trigger type", "type"], ["Trigger id", "id"], ["Connection", "connection"]]
        : dialog.kind === "rename" ? [["New id", "id"]]
          : dialog.kind === "when" ? [[dialog.caseOf ? "Condition of case 1" : "Expression (when)", "when"]]
            : [["Field name", "key"], ["Field value", "value"]];

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={`${dialog.kind} dialog`}
      onKeyDown={(e) => {
        if (e.key === "Escape") onCancel();
        if (e.key === "Enter" && (e.target as HTMLElement).tagName !== "UL") {
          e.preventDefault();
          submit();
        }
      }}
      style={{ position: "absolute", top: 20, left: 20, zIndex: 10, background: "#fff", border: "1px solid #333", padding: 12, minWidth: 320 }}
    >
      {dialog.kind === "insert" && (
        <ul
          role="listbox"
          aria-label="Step type"
          tabIndex={0}
          ref={first as React.RefObject<HTMLUListElement>}
          aria-activedescendant={`opt-${type}`}
          onKeyDown={(e) => {
            if (e.key === "ArrowDown") setType((t) => Math.min(t + 1, STEP_TYPES.length - 1));
            if (e.key === "ArrowUp") setType((t) => Math.max(t - 1, 0));
            if (e.key === "Enter") {
              e.preventDefault();
              (e.currentTarget.parentElement!.querySelector("input") as HTMLInputElement).focus();
            }
          }}
          style={{ listStyle: "none", padding: 0, margin: "0 0 8px" }}
        >
          {STEP_TYPES.map((t, i) => (
            <li key={t} id={`opt-${i}`} role="option" aria-selected={i === type} style={{ background: i === type ? "#cde" : undefined }}>
              {t}
            </li>
          ))}
        </ul>
      )}
      {inputs.map(([label, name], i) => (
        <label key={name} style={{ display: "block" }}>
          {label}{" "}
          <input
            name={name}
            value={values[i]}
            onChange={(e) => set(i, e.target.value)}
            ref={i === 0 && dialog.kind !== "insert" ? (first as React.RefObject<HTMLInputElement>) : undefined}
          />
        </label>
      ))}
      {anchor && anchor.childSeqPaths.length > 0 && (
        <fieldset>
          <legend>Position</legend>
          {["after", ...anchor.childSeqPaths.map((_, i) => `inside:${i}`)].map((v, i) => (
            <label key={v} style={{ display: "block" }}>
              <input type="radio" name="position" value={v} checked={position === v} onChange={() => setPosition(v)} />
              {i === 0 ? `after ${anchor.id}` : `inside ${anchor.id}, list ${i}`}
            </label>
          ))}
        </fieldset>
      )}
      <p style={{ fontSize: 12 }}>Enter to confirm, Escape to cancel.</p>
    </div>
  );
}
