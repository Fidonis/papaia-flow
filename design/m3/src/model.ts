// Operations on the block tree: insert, remove, update, the values available
// at a step (for the value picker) and plain-language validation.

import { BLOCKS, blockOf, KNOWLEDGE_OUTCOMES, outputsOf, slug } from "./catalogue";
import { allRules, emptySet, fromCondition, MAIL_FIELDS, FILE_FIELDS, ruleProblem, type RuleSet } from "./rules";
import { optionProblems } from "./settings";
import type { Branch, Config, DataRef, FormFieldDef, Step, Workflow } from "./types";

let counter = 0;
export const uid = (prefix: string) => `${prefix}-${Date.now().toString(36)}-${(counter++).toString(36)}`;

/** Where a new step goes: a sequence and an index in it. */
export interface Slot {
  /** "root" or "<stepId>#<branchIndex>". */
  seq: string;
  index: number;
}

export const slotKey = (s: Slot) => `${s.seq}@${s.index}`;

export const stepLabel = (s: Step) => s.title?.trim() || blockOf(s.kind).label;

export const isRef = (v: unknown): v is DataRef =>
  !!v && typeof v === "object" && !Array.isArray(v) && "ref" in (v as Record<string, unknown>);

export const newStep = (kind: string, wf?: Workflow): Step => {
  const b = blockOf(kind);
  const config: Config = {};
  for (const f of b.fields) {
    if (f.default !== undefined) config[f.key] = structuredClone(f.default);
    else if ((f.type === "select" || f.type === "duration") && f.options && !f.required) {
      config[f.key] = f.type === "duration" ? (f.options[1] ?? f.options[0]) : f.options[0];
    }
  }
  // Smart defaults: valid on drop where the flow already tells what fits.
  const t = wf?.trigger;
  const mailIn = t?.kind === "mail-eingang";
  if (kind === "mail-senden" && mailIn) {
    config.postfach = t.config.postfach;
    config.an = "{{t.absender}}";
    config.betreff = "Re: {{t.betreff}}";
  }
  if (kind === "einordnen" && mailIn) config.text = "{{t.text}}";
  if (kind === "mail-verschieben" && mailIn) config.ordner = "Erledigt";
  if (kind === "benachrichtigen" && t?.kind === "formular-ausloeser") config.an = ["Person, die den Ablauf gestartet hat"];
  if (kind === "crm-notiz" && mailIn) config.kontakt = "{{t.absender}}";
  const step: Step = { id: uid(kind), kind, config };
  const br = (label: string, extra: Partial<Branch> = {}): Branch => ({ id: uid("w"), label, steps: [], ...extra });
  switch (b.container) {
    case "decision":
      step.branches = [br("Wenn …", { rules: { mode: "alle", rules: [{ id: uid("r"), field: "", op: "ist", values: [] }], except: [] } }), br("Sonst", { otherwise: true })];
      break;
    case "parallel":
      step.branches = [br("Strang 1"), br("Strang 2")];
      break;
    case "loop":
      step.branches = [br("Für jedes Element")];
      break;
    case "try":
      step.branches = [br("Versuchen"), br("Wenn es schiefgeht")];
      break;
    case "outcome":
      step.branches = KNOWLEDGE_OUTCOMES.map((o) => br(o.label, { code: o.code }));
      break;
    default:
      break;
  }
  return step;
};

const clone = <T>(x: T): T => structuredClone(x);

/** Visit every sequence: callback gets the array and its key. */
const eachSeq = (wf: Workflow, fn: (seq: Step[], key: string) => void) => {
  const walk = (seq: Step[], key: string) => {
    fn(seq, key);
    for (const s of seq) s.branches?.forEach((b, i) => walk(b.steps, `${s.id}#${i}`));
  };
  walk(wf.steps, "root");
};

export const findSeq = (wf: Workflow, key: string): Step[] | undefined => {
  let found: Step[] | undefined;
  eachSeq(wf, (seq, k) => {
    if (k === key) found = seq;
  });
  return found;
};

export const findStep = (wf: Workflow, id: string): Step | undefined => {
  if (wf.trigger?.id === id) return wf.trigger;
  let found: Step | undefined;
  eachSeq(wf, (seq) => {
    for (const s of seq) if (s.id === id) found = s;
  });
  return found;
};

export const insertStep = (wf: Workflow, slot: Slot, step: Step): Workflow => {
  const next = clone(wf);
  const seq = findSeq(next, slot.seq);
  if (!seq) return wf;
  seq.splice(Math.min(slot.index, seq.length), 0, step);
  return next;
};

export const setTrigger = (wf: Workflow, step: Step): Workflow => ({ ...clone(wf), trigger: { ...step, id: "t" } });

export const removeStep = (wf: Workflow, id: string): Workflow => {
  const next = clone(wf);
  if (next.trigger?.id === id) {
    next.trigger = null;
    return next;
  }
  eachSeq(next, (seq) => {
    const i = seq.findIndex((s) => s.id === id);
    if (i >= 0) seq.splice(i, 1);
  });
  return next;
};

export const updateStep = (wf: Workflow, id: string, fn: (s: Step) => void): Workflow => {
  const next = clone(wf);
  const s = findStep(next, id);
  if (s) fn(s);
  return next;
};

/** Slot right after a step (used by click and keyboard insert). */
export const slotAfter = (wf: Workflow, id: string | null): Slot => {
  if (!id || id === "t") return { seq: "root", index: 0 };
  let slot: Slot = { seq: "root", index: wf.steps.length };
  eachSeq(wf, (seq, key) => {
    const i = seq.findIndex((s) => s.id === id);
    if (i >= 0) slot = { seq: key, index: i + 1 };
  });
  return slot;
};

// --- Values available at a step -------------------------------------------

export interface Available {
  ref: string;
  step: string;
  output: string;
  sample: string;
}

const outputsAsAvailable = (s: Step): Available[] =>
  outputsOf(s.kind, s.config).map((o) => ({ ref: `${s.id}.${o.key}`, step: stepLabel(s), output: o.label, sample: o.sample }));

/**
 * Values a step can use: the trigger, every earlier step of its sequence and
 * of the enclosing sequences, the loop element of an enclosing loop, and the
 * steps inside an earlier "Gleichzeitig" (all strands have run). Steps inside
 * an earlier decision or try are not certain to have run and are not offered.
 */
export const constantsAsAvailable = (wf: Workflow): Available[] =>
  (wf.constants ?? [])
    .filter((c) => c.name.trim())
    .map((c) => ({ ref: `const.${slug(c.name)}`, step: "Feste Werte", output: c.name, sample: c.value || "…" }));

export const availableAt = (wf: Workflow, id: string): Available[] => {
  const out: Available[] = [...constantsAsAvailable(wf), ...(wf.trigger ? outputsAsAvailable(wf.trigger) : [])];
  if (id === "t") return [];
  const certain = (s: Step): Available[] => {
    const own = outputsAsAvailable(s);
    if (blockOf(s.kind).container === "parallel") {
      const inner = (s.branches ?? []).flatMap((b) => b.steps.flatMap(certain));
      return [...own, ...inner];
    }
    if (blockOf(s.kind).container === "loop") return [];
    return own;
  };
  let result: Available[] | null = null;
  const walk = (seq: Step[], scope: Available[]): boolean => {
    let acc = [...scope];
    for (const s of seq) {
      if (s.id === id) {
        result = acc;
        return true;
      }
      if (s.branches) {
        const inner = blockOf(s.kind).container === "loop" ? [...acc, ...outputsAsAvailable(s)] : acc;
        for (const b of s.branches) if (walk(b.steps, inner)) return true;
      }
      acc = [...acc, ...certain(s)];
    }
    return false;
  };
  walk(wf.steps, out);
  return result ?? out;
};

/** Every value of the whole workflow, to name refs that are out of scope. */
export const allValues = (wf: Workflow): Available[] => {
  const out: Available[] = [...constantsAsAvailable(wf), ...(wf.trigger ? outputsAsAvailable(wf.trigger) : [])];
  eachSeq(wf, (seq) => seq.forEach((s) => out.push(...outputsAsAvailable(s))));
  return out;
};

export const TOKEN = /\{\{([a-z0-9-]+\.[a-z0-9-]+)\}\}/g;

export const tokensIn = (text: string): string[] => [...text.matchAll(TOKEN)].map((m) => m[1]!);

/** "{{t.absender}}" → "«Mail kommt an › Absender»" for display. */
export const toDisplay = (text: string, values: Available[]): string =>
  text.replace(TOKEN, (_, ref: string) => {
    const v = values.find((x) => x.ref === ref);
    return v ? `«${v.step} › ${v.output}»` : "«unbekannter Wert»";
  });

/** Inverse of toDisplay for the labels known at this step. */
export const fromDisplay = (text: string, values: Available[]): string =>
  text.replace(/«([^»]+)»/g, (whole, label: string) => {
    const v = values.find((x) => `${x.step} › ${x.output}` === label);
    return v ? `{{${v.ref}}}` : whole;
  });

// --- Validation ------------------------------------------------------------

export interface Problem {
  stepId: string;
  field?: string;
  message: string;
}

const empty = (v: unknown) =>
  v === undefined ||
  v === null ||
  (typeof v === "string" && !v.trim()) ||
  (Array.isArray(v) && v.length === 0);

export const validate = (wf: Workflow): Problem[] => {
  const problems: Problem[] = [];
  const everything = allValues(wf);
  const nameOf = (ref: string) => {
    const v = everything.find((x) => x.ref === ref);
    return v ? `„${v.step} › ${v.output}“` : "Ein Wert";
  };
  const outOfScope = (ref: string, stepId: string, field: string) => {
    const known = everything.some((x) => x.ref === ref);
    problems.push({
      stepId,
      field,
      message: known
        ? `${nameOf(ref)} steht hier nicht sicher zur Verfügung: Der Schritt liegt in einem Zweig, der nicht in jedem Fall läuft, oder kommt erst später. Bitte einen anderen Wert wählen.`
        : "Hier wird ein Wert aus einem Schritt verwendet, den es nicht mehr gibt. Bitte einen anderen Wert wählen.",
    });
  };

  if (!wf.trigger) {
    problems.push({
      stepId: "t",
      message: "Der Ablauf braucht einen Auslöser: Wählen Sie, womit er starten soll.",
    });
  }
  if (wf.steps.length === 0) {
    problems.push({ stepId: "t", message: "Der Ablauf braucht mindestens einen Schritt nach dem Auslöser." });
  }

  const check = (s: Step) => {
    const b = blockOf(s.kind);
    const scope = availableAt(wf, s.id).map((x) => x.ref);
    if (s.disabled) return;
    for (const f of b.fields) {
      const v = s.config[f.key];
      if (f.required && (empty(v) || (f.type === "formfields" && (v as FormFieldDef[]).every((x) => !x.label.trim())))) {
        problems.push({ stepId: s.id, field: f.key, message: f.missing ?? `Bitte „${f.label}“ ausfüllen.` });
        continue;
      }
      if (isRef(v) && !scope.includes(v.ref)) outOfScope(v.ref, s.id, f.key);
      if (typeof v === "string") for (const t of tokensIn(v)) if (!scope.includes(t)) outOfScope(t, s.id, f.key);
    }
    if (b.container === "decision") {
      for (const br of s.branches ?? []) {
        if (br.otherwise) continue;
        const rules = allRules(rulesOf(br));
        const bad = rules.map(ruleProblem).find(Boolean);
        if (!rules.length || bad) {
          problems.push({
            stepId: s.id,
            field: `branch:${br.id}`,
            message: `Beim Weg „${br.label}“ fehlt noch die Bedingung: ${bad ?? "Welcher Wert soll geprüft werden und womit?"}`,
          });
        } else {
          for (const r of rules) if (!scope.includes(r.field)) outOfScope(r.field, s.id, `branch:${br.id}`);
        }
      }
    }
    for (const f of b.fields.filter((x) => x.type === "rules")) {
      const set = s.config[f.key] as RuleSet | undefined;
      const bad = set ? allRules(set).map(ruleProblem).find(Boolean) : null;
      if (bad) problems.push({ stepId: s.id, field: f.key, message: `Eine Regel ist unvollständig: ${bad}` });
    }
    for (const p of optionProblems(s)) problems.push({ stepId: s.id, field: p.field, message: p.message });
    if (b.container && b.container !== "outcome" && (s.branches ?? []).every((x) => x.steps.length === 0)) {
      problems.push({ stepId: s.id, message: `„${stepLabel(s)}“ enthält noch keine Schritte. Ziehen Sie Bausteine in die Zweige.` });
    }
    s.branches?.forEach((br) => br.steps.forEach(check));
  };
  if (wf.trigger) check(wf.trigger);
  wf.steps.forEach(check);
  const names = (wf.constants ?? []).map((c) => c.name.trim().toLowerCase());
  (wf.constants ?? []).forEach((c, i) => {
    if (!c.name.trim()) problems.push({ stepId: "wf", field: `const:${i}`, message: "Ein fester Wert hat noch keinen Namen." });
    else if (names.indexOf(c.name.trim().toLowerCase()) !== i)
      problems.push({ stepId: "wf", field: `const:${i}`, message: `Den Namen „${c.name}“ gibt es zweimal. Bitte eindeutig benennen.` });
  });
  return problems;
};

export const searchBlocks = (q: string) => {
  const n = q.trim().toLowerCase();
  if (!n) return BLOCKS;
  return BLOCKS.filter((b) => `${b.label} ${b.description}`.toLowerCase().includes(n));
};

/** Steps in display order, for the step list and the test run. */
export const flatten = (wf: Workflow): Step[] => {
  const out: Step[] = [];
  const walk = (seq: Step[]) => seq.forEach((s) => (out.push(s), s.branches?.forEach((b) => walk(b.steps))));
  walk(wf.steps);
  return out;
};

// --- Rules of a branch ---------------------------------------------------------

export const rulesOf = (br: Branch): RuleSet => br.rules ?? (br.condition ? fromCondition(br.condition) : emptySet());

export const ruleFieldsFor = (source: "mail" | "file" | undefined) => (source === "file" ? FILE_FIELDS : MAIL_FIELDS);

// --- Setup progress ("Einrichten · 1 von 2") ------------------------------------

const filled = (v: unknown, type: string) =>
  !empty(v) && !(type === "formfields" && (v as FormFieldDef[]).every((x) => !x.label.trim()));

export const setupProgress = (s: Step): { done: number; total: number } => {
  const req = blockOf(s.kind).fields.filter((f) => f.required);
  let done = req.filter((f) => filled(s.config[f.key], f.type)).length;
  let total = req.length;
  if (blockOf(s.kind).container === "decision") {
    for (const br of s.branches ?? []) {
      if (br.otherwise) continue;
      total++;
      const rules = allRules(rulesOf(br));
      if (rules.length && !rules.some(ruleProblem)) done++;
    }
  }
  return { done, total };
};

// --- Structural edits -------------------------------------------------------------

/** Ids of a step and everything nested in it. */
export const subtreeIds = (s: Step): string[] => [s.id, ...(s.branches ?? []).flatMap((b) => b.steps.flatMap(subtreeIds))];

const reid = (s: Step): Step => ({
  ...s,
  id: uid(s.kind),
  branches: s.branches?.map((b) => ({ ...b, id: uid("w"), steps: b.steps.map(reid) })),
});

/** Copy of a step right after it; refs to the original stay as they are. */
export const duplicateStep = (wf: Workflow, id: string): { wf: Workflow; id: string } => {
  const s = findStep(wf, id);
  if (!s || id === "t") return { wf, id };
  const copy = reid(structuredClone(s));
  copy.title = `${stepLabel(s)} (Kopie)`;
  return { wf: insertStep(wf, slotAfter(wf, id), copy), id: copy.id };
};

/** Where a step sits: its sequence key and index. */
export const slotOf = (wf: Workflow, id: string): Slot | null => {
  let found: Slot | null = null;
  eachSeq(wf, (seq, key) => {
    const i = seq.findIndex((s) => s.id === id);
    if (i >= 0) found = { seq: key, index: i };
  });
  return found;
};

/** Moving into its own inside is not possible. */
export const canMoveTo = (wf: Workflow, id: string, slot: Slot): boolean => {
  const s = findStep(wf, id);
  if (!s || id === "t") return false;
  const inner = subtreeIds(s);
  const owner = slot.seq.split("#")[0]!;
  if (slot.seq !== "root" && inner.includes(owner)) return false;
  const from = slotOf(wf, id);
  if (from && from.seq === slot.seq && (slot.index === from.index || slot.index === from.index + 1)) return false;
  return true;
};

export const moveStep = (wf: Workflow, id: string, slot: Slot): Workflow => {
  if (!canMoveTo(wf, id, slot)) return wf;
  const s = findStep(wf, id)!;
  const from = slotOf(wf, id)!;
  const target = { ...slot };
  if (from.seq === slot.seq && from.index < slot.index) target.index -= 1;
  return insertStep(removeStep(wf, id), target, structuredClone(s));
};

export const wrapInTry = (wf: Workflow, id: string): { wf: Workflow; id: string } => {
  const s = findStep(wf, id);
  const at = slotOf(wf, id);
  if (!s || !at) return { wf, id };
  const box = newStep("absichern");
  box.branches![0]!.steps = [structuredClone(s)];
  const next = removeStep(wf, id);
  return { wf: insertStep(next, at, box), id: box.id };
};

/** Move a branch of a container to another position; "Sonst" stays last. */
export const reorderBranch = (wf: Workflow, stepId: string, from: number, to: number): Workflow =>
  updateStep(wf, stepId, (s) => {
    const list = s.branches ?? [];
    const br = list[from];
    if (!br || br.otherwise || list[to]?.otherwise || from === to) return;
    list.splice(from, 1);
    list.splice(to, 0, br);
  });
