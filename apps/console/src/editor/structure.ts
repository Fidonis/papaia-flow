// Structural editing of a workflow definition (FL-04, oberflaeche 6.1 no. 3-5).
//
// The editor changes a definition only through these functions. Each returns a
// new definition and leaves its input untouched, so the undo history can keep
// every state. Steps are placed only at insert points; the definition never
// holds a coordinate, and the edges follow from the order of the step lists.
// Notes live in `spec.ui.notes`, which is outside the behaviour digest.

import { defaultZone, isSchedule, toConfig } from "./schedule";

export type Definition = Readonly<Record<string, unknown>>;
type Mutable = Record<string, unknown>;

/** A block the person may insert, as the catalog offers it. */
export interface BlockChoice {
  readonly type: string;
  readonly kind: "trigger" | "step";
  /** Plain name shown to the person; never the technical type. */
  readonly name: string;
  /** Initial fields of a container block, e.g. its empty branches. */
  readonly template?: Readonly<Record<string, unknown>>;
  /** Plain short description, searched by the palette. */
  readonly description?: string;
  /** Group of the palette (see `catalog.ts`). */
  readonly group?: string;
  /** Name of the add-on link the block comes from, searched but not shown. */
  readonly link?: string;
  /** The name of the connected source the block comes from, for the palette. */
  readonly source?: string;
  /** JSON Schema of the block's settings (`input` of a step, `config` of a trigger). */
  readonly schema?: Readonly<Record<string, unknown>>;
  /** "step": the settings are fields of the step itself (a built-in block). */
  readonly settings?: "step";
  /** Schema of the data a trigger brings or a step passes on, for the value picker. */
  readonly output?: Readonly<Record<string, unknown>>;
  /** The block works with the papaia platform: an app of the suite through
      its add-on link, or the platform's language models and tools. */
  readonly platform?: true;
  /** An example of the block in the person's language: a sentence, the
      settings of a step (`input`) and what it passes on (`output`). */
  readonly example?: BlockExample;
  /** What the block does to other systems, as the catalogue declares it. */
  readonly effect?: "read" | "write" | "send";
  /** Whether a step of the block may run again after an interruption. */
  readonly repeatability?: "safe" | "idempotent" | "at_most_once";
  /** The block acts through a connection of its provider. */
  readonly connects?: true;
}

export interface BlockExample {
  readonly title: string;
  readonly input?: Readonly<Record<string, unknown>>;
  readonly output?: Readonly<Record<string, unknown>>;
}

/** A place between two steps, at the start or at the end of a step list. */
export interface InsertPoint {
  /** JSON Pointer of the step list (or `/spec/triggers`). */
  readonly list: string;
  readonly index: number;
  /** Id of the step (or trigger) before the point; null at the start of a list. */
  readonly after: string | null;
  /** Id of the step whose nested list holds the point; null in the main list. */
  readonly owner: string | null;
  /** Number of the owner's nested list, from 1; 0 in the main list. */
  readonly branch: number;
}

export interface Located {
  readonly step: Readonly<Record<string, unknown>>;
  readonly list: string;
  readonly index: number;
}

export class EditError extends Error {}

export const TRIGGERS = "/spec/triggers";
export const MAIN = "/spec/steps";
export const NOTE_MAX = 2000;
const ID = /^[a-z][a-z0-9_-]{0,62}$/;
// The two kinds of type the definition schema accepts (workflow-v1beta1, step
// and trigger `type`): a built-in `<name>@<major>` such as `artifact.put@1`, and
// a provider block `<namespace>/<name>@<major>`. A test keeps the provider
// pattern equal to the schema's and checks every built-in type against ours.
export const BUILTIN_TYPE_PATTERN = /^[a-z][a-z0-9_]{0,62}(\.[a-z][a-z0-9_]{0,62})?@[1-9][0-9]*$/;
export const PROVIDER_TYPE_PATTERN = /^[a-z][a-z0-9_-]{0,62}\/[a-z][a-z0-9_-]{0,62}@[1-9][0-9]*$/;

export function isBlockType(type: unknown): type is string {
  return typeof type === "string" && (BUILTIN_TYPE_PATTERN.test(type) || PROVIDER_TYPE_PATTERN.test(type));
}

// Places inside a step that hold nested step lists, as the definition's walk
// knows them; "*" iterates a list.
const NESTED: readonly (readonly string[])[] = [
  ["steps"],
  ["cases", "*", "steps"],
  ["default"],
  ["catch"],
  ["finally"],
  ["branches", "*", "steps"],
  ["compensate"],
];

function isRecord(value: unknown): value is Mutable {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function specOf(definition: Definition): Mutable {
  const spec = definition.spec;
  return isRecord(spec) ? spec : {};
}

function stepsOf(items: unknown): Mutable[] {
  return Array.isArray(items) ? items.filter(isRecord) : [];
}

/** The nested step lists of a step with their pointers, in walk order. */
export function nestedLists(step: Readonly<Record<string, unknown>>, pointer: string): [unknown[], string][] {
  const out: [unknown[], string][] = [];
  const resolve = (node: unknown, at: string, path: readonly string[]): void => {
    const [head, ...rest] = path;
    if (head === undefined) {
      if (Array.isArray(node)) {
        out.push([node, at]);
      }
      return;
    }
    if (head === "*") {
      if (Array.isArray(node)) {
        node.forEach((item, index) => resolve(item, `${at}/${index}`, rest));
      }
      return;
    }
    if (isRecord(node) && head in node) {
      resolve(node[head], `${at}/${head}`, rest);
    }
  };
  for (const path of NESTED) {
    resolve(step, pointer, path);
  }
  return out;
}

/** Every step list of the definition: pointer, items, owner and its list number. */
function stepLists(definition: Definition): { list: string; items: unknown[]; owner: string | null; branch: number }[] {
  const out: { list: string; items: unknown[]; owner: string | null; branch: number }[] = [];
  const main = specOf(definition).steps;
  const visit = (items: unknown[], list: string, owner: string | null, branch: number): void => {
    out.push({ list, items, owner, branch });
    items.forEach((item, index) => {
      if (isRecord(item)) {
        nestedLists(item, `${list}/${index}`).forEach(([nested, pointer], n) =>
          visit(nested, pointer, String(item.id ?? ""), n + 1),
        );
      }
    });
  };
  visit(Array.isArray(main) ? main : [], MAIN, null, 0);
  return out;
}

/** Ids of all steps in document order, nested ones included. */
export function stepIds(definition: Definition): string[] {
  return order(definition);
}

function order(definition: Definition): string[] {
  const out: string[] = [];
  const visit = (items: unknown[], list: string): void => {
    items.forEach((item, index) => {
      if (isRecord(item)) {
        out.push(String(item.id ?? ""));
        nestedLists(item, `${list}/${index}`).forEach(([nested, pointer]) => visit(nested, pointer));
      }
    });
  };
  const main = specOf(definition).steps;
  visit(Array.isArray(main) ? main : [], MAIN);
  return out;
}

export function triggersOf(definition: Definition): Readonly<Record<string, unknown>>[] {
  return stepsOf(specOf(definition).triggers);
}

/** The step with this id and where it is. */
export function findStep(definition: Definition, id: string): Located | null {
  for (const { list, items } of stepLists(definition)) {
    const index = items.findIndex((item) => isRecord(item) && item.id === id);
    const step = items[index];
    if (isRecord(step)) {
      return { step, list, index };
    }
  }
  return null;
}

/** All insert points, in document order. */
export function insertPoints(definition: Definition): InsertPoint[] {
  const triggers = triggersOf(definition);
  const out: InsertPoint[] = [];
  if (triggers.length === 0) {
    out.push({ list: TRIGGERS, index: 0, after: null, owner: null, branch: 0 });
  }
  const lead = triggers.length > 0 ? String(triggers[0]?.id ?? "") : null;
  const visit = (items: unknown[], list: string, owner: string | null, branch: number): void => {
    out.push({ list, index: 0, after: owner === null ? lead : null, owner, branch });
    // Nothing is inserted after a step that ends the run: it would never run.
    const end = endIndex(items);
    items.forEach((item, index) => {
      if (!isRecord(item)) {
        return;
      }
      const id = String(item.id ?? "");
      nestedLists(item, `${list}/${index}`).forEach(([nested, pointer], n) => visit(nested, pointer, id, n + 1));
      if (end < 0 || index < end) {
        out.push({ list, index: index + 1, after: id, owner, branch });
      }
    });
  };
  const main = specOf(definition).steps;
  visit(Array.isArray(main) ? main : [], MAIN, null, 0);
  return out;
}

// -- changes -------------------------------------------------------------------------

function copy(definition: Definition): Mutable {
  return structuredClone(definition) as Mutable;
}

function listAt(definition: Mutable, list: string): unknown[] {
  if (list === MAIN || list === TRIGGERS) {
    const spec = isRecord(definition.spec) ? definition.spec : (definition.spec = {});
    const key = list === MAIN ? "steps" : "triggers";
    const items = spec[key];
    if (Array.isArray(items)) {
      return items;
    }
    const fresh: unknown[] = [];
    spec[key] = fresh;
    return fresh;
  }
  const found = stepLists(definition).find((entry) => entry.list === list);
  if (found === undefined) {
    throw new EditError(`no step list at ${list}`);
  }
  return found.items;
}

function allIds(definition: Definition): Set<string> {
  return new Set([...order(definition), ...triggersOf(definition).map((t) => String(t.id ?? ""))]);
}

function checkNew(definition: Definition, step: Readonly<Record<string, unknown>>): void {
  if (typeof step.id !== "string" || !ID.test(step.id)) {
    throw new EditError("a step id must match ^[a-z][a-z0-9_-]{0,62}$");
  }
  if (!isBlockType(step.type)) {
    throw new EditError("a step type must be <name>@<major> or <namespace>/<name>@<major>");
  }
  if (allIds(definition).has(step.id)) {
    throw new EditError(`the id ${step.id} is taken`);
  }
}

/** A new step of this block with an id not yet taken, derived from its type. */
export function stepFromBlock(definition: Definition, block: BlockChoice): Mutable {
  const stem = block.type.split("@")[0]?.toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^[^a-z]+/, "") ?? "";
  const base = (stem === "" ? "step" : stem).slice(0, 56);
  const taken = allIds(definition);
  let id = base;
  for (let n = 2; taken.has(id); n += 1) {
    id = `${base}-${n}`;
  }
  const step: Mutable = { ...structuredClone(block.template ?? {}), id, type: block.type };
  // A new schedule carries the rule its form shows at first (workdays at
  // 08:00 in the person's zone), so no "missing" finding stands beside it.
  if (isSchedule(block.type)) {
    const config = typeof step.config === "object" && step.config !== null && !Array.isArray(step.config) ? (step.config as Record<string, unknown>) : {};
    if (config.cron === undefined) {
      step.config = { ...config, ...toConfig({ repeat: "weekdays", time: "08:00", timezone: defaultZone() }) };
    }
  }
  return step;
}

export function insertStep(
  definition: Definition,
  list: string,
  index: number,
  step: Readonly<Record<string, unknown>>,
): Definition {
  if (list === TRIGGERS) {
    throw new EditError("triggers are set with insertTrigger");
  }
  checkNew(definition, step);
  const next = copy(definition);
  const items = listAt(next, list);
  if (!Number.isInteger(index) || index < 0 || index > items.length) {
    throw new EditError(`no insert point ${index} in ${list}`);
  }
  items.splice(index, 0, structuredClone(step));
  return next;
}

/** Whether a trigger starts the run by itself: a schedule or an event of a
 * provider (a provider's webhook is called by someone). */
function startsByItself(trigger: unknown): boolean {
  const type = isRecord(trigger) && typeof trigger.type === "string" ? trigger.type : "";
  return PROVIDER_TYPE_PATTERN.test(type) && !type.startsWith("webhook/");
}

/**
 * "Ich, unter meinem Konto" follows the triggers (ADR 0214): `caller` while
 * persons start every run, `owner` as soon as a trigger starts by itself.
 * A run with a section under an account and any other mode stay as they are.
 */
export function withPersonMode(definition: Definition): Definition {
  const spec = specOf(definition);
  const runAs = isRecord(spec.run_as) ? spec.run_as : null;
  if (runAs === null || (runAs.mode !== "caller" && runAs.mode !== "owner")) {
    return definition;
  }
  const steps = Array.isArray(spec.steps) ? spec.steps : [];
  if (steps.some((step) => isRecord(step) && step.as === "service")) {
    return definition;
  }
  const mode = triggersOf(definition).some(startsByItself) ? "owner" : "caller";
  if (runAs.mode === mode) {
    return definition;
  }
  const next = copy(definition);
  (specOf(next).run_as as Record<string, unknown>).mode = mode;
  return next;
}

/** Sets the trigger of a workflow that has none yet. */
export function insertTrigger(definition: Definition, trigger: Readonly<Record<string, unknown>>): Definition {
  if (triggersOf(definition).length > 0) {
    throw new EditError("the workflow has a trigger");
  }
  checkNew(definition, trigger);
  const next = copy(definition);
  listAt(next, TRIGGERS).push(structuredClone(trigger));
  return withPersonMode(next);
}

/** The index of the trigger with this id, or -1. */
function triggerIndex(definition: Definition, id: string): number {
  const items = specOf(definition).triggers;
  return Array.isArray(items) ? items.findIndex((item) => isRecord(item) && item.id === id) : -1;
}

/** Whether the definition has a trigger with this id. */
export function isTrigger(definition: Definition, id: string): boolean {
  return triggerIndex(definition, id) >= 0;
}

/**
 * Removes a trigger and its note. A draft may be left without a trigger, as a
 * new draft starts; the check names the gap and the insert point returns.
 */
export function removeTrigger(definition: Definition, id: string): Definition {
  const index = triggerIndex(definition, id);
  if (index < 0) {
    throw new EditError(`no trigger ${id}`);
  }
  const next = copy(definition);
  listAt(next, TRIGGERS).splice(index, 1);
  dropNotes(next, [id]);
  return withPersonMode(next);
}

/**
 * Puts another trigger in the place of one, in a single change: same index,
 * the note moves to the new id. The new id may reuse the old one.
 */
export function replaceTrigger(definition: Definition, id: string, trigger: Readonly<Record<string, unknown>>): Definition {
  const index = triggerIndex(definition, id);
  if (index < 0) {
    throw new EditError(`no trigger ${id}`);
  }
  const without = removeTrigger(definition, id);
  checkNew(without, trigger);
  const note = noteOf(definition, id);
  const next = copy(without);
  listAt(next, TRIGGERS).splice(index, 0, structuredClone(trigger));
  return withPersonMode(note === "" ? next : setNote(next, String(trigger.id), note));
}

function dropNotes(definition: Mutable, ids: Iterable<string>): void {
  const spec = definition.spec;
  const ui = isRecord(spec) ? spec.ui : undefined;
  const notes = isRecord(ui) ? ui.notes : undefined;
  if (isRecord(notes)) {
    for (const id of ids) {
      delete notes[id];
    }
  }
}

/** Deletes a step with its nested steps and their notes. */
export function removeStep(definition: Definition, id: string): Definition {
  const found = findStep(definition, id);
  if (found === null) {
    throw new EditError(`no step ${id}`);
  }
  const next = copy(definition);
  const [removed] = listAt(next, found.list).splice(found.index, 1);
  const gone = isRecord(removed) ? order({ spec: { steps: [removed] } }) : [id];
  dropNotes(next, gone);
  return next;
}

/** Moves a step to an insert point given in the positions before the move. */
export function moveStep(definition: Definition, id: string, list: string, index: number): Definition {
  const found = findStep(definition, id);
  if (found === null) {
    throw new EditError(`no step ${id}`);
  }
  const own = `${found.list}/${found.index}`;
  if (list === own || list.startsWith(`${own}/`)) {
    throw new EditError("a step cannot move into itself");
  }
  if (list === found.list && (index === found.index || index === found.index + 1)) {
    return definition;
  }
  const next = copy(definition);
  const target = listAt(next, list);
  if (!Number.isInteger(index) || index < 0 || index > target.length) {
    throw new EditError(`no insert point ${index} in ${list}`);
  }
  const source = listAt(next, found.list);
  const [step] = source.splice(found.index, 1);
  target.splice(source === target && found.index < index ? index - 1 : index, 0, step);
  return next;
}

/** Changes one step or trigger through `change`, which edits a copy of it. */
export function updateStep(
  definition: Definition,
  id: string,
  change: (step: Record<string, unknown>) => void,
): Definition {
  const next = copy(definition);
  const found = findStep(next, id);
  const step = found?.step ?? triggersOf(next).find((t) => t.id === id);
  if (step === undefined) {
    throw new EditError(`no step ${id}`);
  }
  change(step as Mutable);
  if (step.id !== id) {
    throw new EditError("the id of a step does not change");
  }
  return JSON.stringify(next) === JSON.stringify(definition) ? definition : next;
}

/** Sets or (with an empty text) removes the note of a step or trigger. */
export function setNote(definition: Definition, id: string, note: string): Definition {
  if (findStep(definition, id) === null && !isTrigger(definition, id)) {
    throw new EditError(`no step ${id}`);
  }
  const text = note.trim();
  if (text.length > NOTE_MAX) {
    throw new EditError(`a note has at most ${NOTE_MAX} characters`);
  }
  if (text === noteOf(definition, id)) {
    return definition;
  }
  const next = copy(definition);
  const spec = next.spec as Mutable;
  const ui = isRecord(spec.ui) ? spec.ui : (spec.ui = {});
  const notes = isRecord(ui.notes) ? ui.notes : (ui.notes = {});
  if (text === "") {
    delete notes[id];
  } else {
    notes[id] = text;
  }
  return next;
}

export function noteOf(definition: Definition, id: string): string {
  const ui = specOf(definition).ui;
  const notes = isRecord(ui) ? ui.notes : undefined;
  const note = isRecord(notes) ? notes[id] : undefined;
  return typeof note === "string" ? note : "";
}

// -- ends, branches that rejoin, error paths ---------------------------------------

/** The outcomes of an end (end@1). */
export type Outcome = "succeeded" | "skipped" | "failed";
export const OUTCOMES: readonly Outcome[] = ["succeeded", "skipped", "failed"];

function typeName(step: Readonly<Record<string, unknown>>): string {
  return typeof step.type === "string" ? (step.type.split("@")[0] ?? "") : "";
}

function itemsOf(value: unknown): unknown[] | null {
  return Array.isArray(value) ? value : null;
}

/** Whether the step runs only when its condition (`when`) holds. */
export function conditional(step: Readonly<Record<string, unknown>>): boolean {
  return typeof step.when === "string" && step.when.trim() !== "";
}

/**
 * Whether no path through the step goes on after it: an end, or a branch,
 * error path or section all of whose ways end. A step with a condition is
 * skipped when it does not hold, so it never ends the run for sure. A loop
 * may run no time, so it never ends the run by itself. Parallel lanes run
 * one after the other (ADR 0030): with `join: all` an end in any lane ends
 * the run; with `join: any` the next lane runs only after a failure, so only
 * an end in every lane does for sure.
 */
export function endsRun(step: Readonly<Record<string, unknown>>): boolean {
  if (conditional(step)) {
    return false;
  }
  switch (typeName(step)) {
    case "end":
      return true;
    case "switch": {
      const cases = Array.isArray(step.cases) ? step.cases.filter(isRecord) : [];
      const other = itemsOf(step.default);
      return cases.length > 0 && other !== null && listEnds(other) && cases.every((c) => listEnds(itemsOf(c.steps) ?? []));
    }
    case "try": {
      const tried = itemsOf(step.steps) ?? [];
      const caught = itemsOf(step.catch);
      const last = itemsOf(step.finally);
      return (last !== null && listEnds(last)) || (listEnds(tried) && (caught === null || listEnds(caught)));
    }
    case "block":
      return listEnds(itemsOf(step.steps) ?? []);
    case "parallel": {
      const lanes = (Array.isArray(step.branches) ? step.branches.filter(isRecord) : []).map((b) => itemsOf(b.steps) ?? []);
      return step.join === "any" ? lanes.length > 0 && lanes.every(listEnds) : lanes.some(listEnds);
    }
    default:
      return false;
  }
}

/** The index of the first step of the list after which the run never goes on, or -1. */
export function endIndex(items: readonly unknown[]): number {
  return items.findIndex((item) => isRecord(item) && endsRun(item));
}

export function listEnds(items: readonly unknown[]): boolean {
  return endIndex(items) >= 0;
}

/** Ids of the steps no run reaches, because a step before them ends the run. */
export function unreachableSteps(definition: Definition): Set<string> {
  const out = new Set<string>();
  for (const { items } of stepLists(definition)) {
    const end = endIndex(items);
    if (end < 0) {
      continue;
    }
    for (const item of items.slice(end + 1)) {
      if (isRecord(item)) {
        for (const id of order({ spec: { steps: [item] } })) {
          out.add(id);
        }
      }
    }
  }
  return out;
}

/** The value at a JSON Pointer of the definition, or undefined. */
function at(definition: Definition, pointer: string): unknown {
  let node: unknown = definition;
  for (const part of pointer.split("/").slice(1)) {
    if (Array.isArray(node)) {
      node = node[Number(part)];
    } else if (isRecord(node)) {
      node = node[part];
    } else {
      return undefined;
    }
  }
  return node;
}

/** Whether the list lies inside a batch, where an end is not allowed (FLOW-BATCH-END). */
export function insideBatch(definition: Definition, list: string): boolean {
  const parts = list.split("/");
  for (let n = 3; n < parts.length; n += 1) {
    const step = at(definition, parts.slice(0, n + 1).join("/"));
    if (/^\d+$/.test(parts[n] ?? "") && isRecord(step) && typeName(step) === "batch" && n + 1 < parts.length) {
      return true;
    }
  }
  return false;
}

/** A lane of an if/else branch: a switch with exactly one case, and "Sonst" or none. */
export interface IfElseLane {
  /** The list of the lane itself. */
  readonly list: string;
  /** Id of the branch step. */
  readonly owner: string;
  /** The list the branch stands in, and its index there. */
  readonly parent: string;
  readonly index: number;
  /** "case" for the lane of the condition ("Wenn"), "default" for "Sonst". */
  readonly lane: "case" | "default";
}

const LANE = /^(.*)\/(\d+)\/(cases\/0\/steps|default)$/;

/** Whether the step is an if/else branch: a switch with one case. */
export function isIfElse(step: Readonly<Record<string, unknown>>): boolean {
  return typeName(step) === "switch" && Array.isArray(step.cases) && step.cases.length === 1;
}

/** The if/else lane at this list, or null for any other list. */
export function ifElseLane(definition: Definition, list: string): IfElseLane | null {
  const match = LANE.exec(list);
  if (match === null) {
    return null;
  }
  const parent = match[1] ?? "";
  const index = Number(match[2]);
  const step = at(definition, `${parent}/${index}`);
  if (!isRecord(step) || !isIfElse(step) || !Array.isArray(at(definition, list))) {
    return null;
  }
  return { list, owner: String(step.id ?? ""), parent, index, lane: match[3] === "default" ? "default" : "case" };
}

// -- reads of steps --------------------------------------------------------------

// A read of another step's output in an expression: `steps.<id>` or `steps['<id>']`.
const EXPRESSION = /\$\{[^}]*\}/g;
const STEP_READ = /\bsteps(?:\.([a-z][a-z0-9_-]{0,62})|\[\s*['"]([a-z][a-z0-9_-]{0,62})['"]\s*\])/g;
// The keys of a step that hold other steps; their expressions are those steps' own.
const NESTED_KEYS = new Set(["steps", "default", "catch", "finally", "compensate", "branches"]);

function textsOf(value: unknown): string[] {
  if (typeof value === "string") {
    return [value];
  }
  if (Array.isArray(value)) {
    return value.flatMap(textsOf);
  }
  return isRecord(value) ? Object.values(value).flatMap(textsOf) : [];
}

/** The steps a step reads in its own fields, its condition and its cases' conditions. */
export function stepReads(step: Readonly<Record<string, unknown>>): Set<string> {
  const texts: string[] = [];
  for (const [key, value] of Object.entries(step)) {
    if (key === "cases") {
      for (const c of Array.isArray(value) ? value.filter(isRecord) : []) {
        texts.push(...textsOf(c.when));
      }
    } else if (!NESTED_KEYS.has(key)) {
      texts.push(...textsOf(value));
    }
  }
  const out = new Set<string>();
  for (const part of texts) {
    for (const expression of part.match(EXPRESSION) ?? []) {
      for (const read of expression.matchAll(STEP_READ)) {
        out.add(read[1] ?? read[2] ?? "");
      }
    }
  }
  out.delete("");
  return out;
}

/** Every step of the items with the steps inside them, in document order. */
function stepsIn(items: readonly unknown[]): Readonly<Record<string, unknown>>[] {
  const out: Readonly<Record<string, unknown>>[] = [];
  const visit = (list: readonly unknown[]): void => {
    for (const item of list) {
      if (isRecord(item)) {
        out.push(item);
        nestedLists(item, "").forEach(([nested]) => visit(nested));
      }
    }
  };
  visit(items);
  return out;
}

/** A read that a change would break: `reader` reads `read`, which does not run in the lane `missing`. */
export interface BrokenRead {
  readonly reader: string;
  readonly read: string;
  readonly missing: string;
}

/** Why a lane cannot rejoin later: it ends itself, the other way ends, or a read would break. */
export type RejoinBlock = "ends" | "otherEnds" | "nothingAfter" | "reads" | null;

/**
 * The insert points further down the branch's own list where an if/else lane
 * may rejoin, with the reason when there are none. Rejoining at a point means
 * the steps between the branch and the point run only on the other way; so
 * neither way may end the run (the steps would never run).
 */
export function rejoinTargets(definition: Definition, list: string): { points: InsertPoint[]; blocked: RejoinBlock; reads: BrokenRead | null } {
  const lane = ifElseLane(definition, list);
  if (lane === null) {
    return { points: [], blocked: null, reads: null };
  }
  const own = itemsOf(at(definition, list)) ?? [];
  if (listEnds(own)) {
    return { points: [], blocked: "ends", reads: null };
  }
  const step = at(definition, `${lane.parent}/${lane.index}`) as Record<string, unknown>;
  const cases = step.cases as unknown[];
  const first = cases[0];
  const other = lane.lane === "case" ? itemsOf(step.default) : itemsOf(isRecord(first) ? first.steps : undefined);
  if (other !== null && listEnds(other)) {
    return { points: [], blocked: "otherEnds", reads: null };
  }
  const parentItems = itemsOf(at(definition, lane.parent)) ?? [];
  const end = endIndex(parentItems);
  const last = end >= 0 ? end : parentItems.length;
  const candidates = insertPoints(definition).filter((p) => p.list === lane.parent && p.index >= lane.index + 2 && p.index <= last);
  if (candidates.length === 0) {
    return { points: [], blocked: "nothingAfter", reads: null };
  }
  const otherList = lane.lane === "case" ? `${lane.parent}/${lane.index}/default` : `${lane.parent}/${lane.index}/cases/0/steps`;
  const points: InsertPoint[] = [];
  let reads: BrokenRead | null = null;
  for (const point of candidates) {
    const broken = brokenByRejoin(definition, lane.parent, parentItems, lane.index, point.index, own, list, otherList);
    if (broken === null) {
      points.push(point);
    } else {
      reads ??= broken;
    }
  }
  return { points, blocked: points.length === 0 ? "reads" : null, reads };
}

/**
 * The steps that run after a list's container, up to the main line: those
 * after the container in its own list, then after that list's container, and
 * so on (a branch inside a block or a loop is followed by the steps after it).
 */
function after(definition: Definition, list: string): unknown[] {
  const out: unknown[] = [];
  let here = list;
  while (here !== MAIN) {
    const owner = /^(.*)\/(\d+)\/(?:steps|cases\/\d+\/steps|default|catch|finally|branches\/\d+\/steps|compensate)$/.exec(here);
    if (owner === null) {
      break;
    }
    const [, outer = MAIN, position = "0"] = owner;
    out.push(...(itemsOf(at(definition, outer)) ?? []).slice(Number(position) + 1));
    here = outer;
  }
  return out;
}

/**
 * The first read a rejoin at `index` would break. The skipped steps then run
 * only on the other way: a skipped step that reads a step of the lane that
 * rejoins later would read a step that did not run (and, moved into the case,
 * one that comes after it in the document: FLOW-EXPR-FORWARD-REFERENCE); a
 * step from the rejoin on that reads a skipped step would read one that did
 * not run when the lane was taken.
 */
function brokenByRejoin(
  definition: Definition,
  parentList: string,
  parent: readonly unknown[],
  branch: number,
  index: number,
  own: readonly unknown[],
  list: string,
  otherList: string,
): BrokenRead | null {
  const moved = stepsIn(parent.slice(branch + 1, index));
  const inLane = new Set(stepsIn(own).map((s) => String(s.id ?? "")));
  for (const step of moved) {
    const read = [...stepReads(step)].find((id) => inLane.has(id));
    if (read !== undefined) {
      return { reader: String(step.id ?? ""), read, missing: otherList };
    }
  }
  const movedIds = new Set(moved.map((s) => String(s.id ?? "")));
  for (const step of stepsIn([...parent.slice(index), ...after(definition, parentList)])) {
    const read = [...stepReads(step)].find((id) => movedIds.has(id));
    if (read !== undefined) {
      return { reader: String(step.id ?? ""), read, missing: list };
    }
  }
  return null;
}

/**
 * Lets an if/else lane rejoin its list at the insert point `index`: the steps
 * between the branch and that point move to the end of the other way ("Sonst"
 * is created when it is missing), ids and notes unchanged.
 */
export function rejoinLater(definition: Definition, list: string, index: number): Definition {
  const lane = ifElseLane(definition, list);
  if (lane === null || !rejoinTargets(definition, list).points.some((p) => p.index === index)) {
    throw new EditError(`the lane ${list} cannot rejoin at ${index}`);
  }
  const next = copy(definition);
  const parent = listAt(next, lane.parent);
  const moved = parent.splice(lane.index + 1, index - lane.index - 1);
  const step = parent[lane.index] as Mutable;
  if (lane.lane === "case") {
    if (!Array.isArray(step.default)) {
      step.default = [];
    }
    (step.default as unknown[]).push(...moved);
  } else {
    const first = (step.cases as Mutable[])[0] as Mutable;
    (first.steps as unknown[]).push(...moved);
  }
  return next;
}

/** Ends a lane: an end with this outcome at its end, from the catalog's end block. */
export function endLane(definition: Definition, list: string, outcome: Outcome, block: BlockChoice): Definition {
  if (insideBatch(definition, list)) {
    throw new EditError("a batch has no end");
  }
  const items = itemsOf(at(definition, list));
  if (items === null || listEnds(items)) {
    throw new EditError(`the lane ${list} ends already`);
  }
  const end = { ...stepFromBlock(definition, block), outcome };
  return insertStep(definition, list, items.length, end);
}

/**
 * Puts a step into an error path ("Bei Fehler absichern"): the given try step
 * takes the step's place and holds it in its steps; its catch stays as given.
 */
export function wrapInTry(definition: Definition, id: string, guard: Readonly<Record<string, unknown>>): Definition {
  const found = findStep(definition, id);
  if (found === null) {
    throw new EditError(`no step ${id}`);
  }
  if (typeName(guard) !== "try") {
    throw new EditError("a step is guarded by a try step");
  }
  checkNew(definition, guard);
  const next = copy(definition);
  const items = listAt(next, found.list);
  const [step] = items.splice(found.index, 1);
  items.splice(found.index, 0, { ...structuredClone(guard), steps: [step] });
  return next;
}

/**
 * Takes the steps out of an error path again ("Absicherung aufheben"): they
 * take the try step's place; its error path and final steps go with their notes.
 */
export function unwrap(definition: Definition, id: string): Definition {
  const found = findStep(definition, id);
  if (found === null || typeName(found.step) !== "try") {
    throw new EditError(`no try step ${id}`);
  }
  const next = copy(definition);
  const items = listAt(next, found.list);
  const [guard] = items.splice(found.index, 1) as Mutable[];
  const kept = itemsOf(guard?.steps) ?? [];
  items.splice(found.index, 0, ...kept);
  const gone = [id, ...order({ spec: { steps: [...(itemsOf(guard?.catch) ?? []), ...(itemsOf(guard?.finally) ?? [])] } })];
  dropNotes(next, gone);
  return next;
}

/** Steps in the error path and the final steps of a try step, which `unwrap` removes. */
export function guardSteps(step: Readonly<Record<string, unknown>>): number {
  return order({ spec: { steps: [...(itemsOf(step.catch) ?? []), ...(itemsOf(step.finally) ?? [])] } }).length;
}

// -- an empty "Sonst" ----------------------------------------------------------------

// The editor keeps an empty "Sonst" of an if/else: there the person adds steps,
// and on the canvas it reads "Sonst: weiter". The definition does not hold it,
// because a step list has at least one step; an if/else without "Sonst" goes on
// after the branch when its condition does not apply, which is the same thing.

function eachSwitch(node: unknown, act: (step: Mutable) => void): void {
  if (Array.isArray(node)) {
    node.forEach((item) => eachSwitch(item, act));
    return;
  }
  if (!isRecord(node)) {
    return;
  }
  if (typeName(node) === "switch") {
    act(node);
  }
  for (const [items] of nestedLists(node, "")) {
    eachSwitch(items, act);
  }
}

/** The definition as the editor shows it: every if/else has its "Sonst", empty or not. */
export function withElse(definition: Definition): Definition {
  const next = copy(definition);
  let changed = false;
  eachSwitch(specOf(next).steps, (step) => {
    if (isIfElse(step) && !("default" in step)) {
      step.default = [];
      changed = true;
    }
  });
  return changed ? next : definition;
}

/** The definition as it is stored: an empty "Sonst" is left out. */
export function forStorage(definition: Definition): Definition {
  const next = copy(definition);
  let changed = false;
  eachSwitch(specOf(next).steps, (step) => {
    if (Array.isArray(step.default) && step.default.length === 0) {
      delete step.default;
      changed = true;
    }
  });
  return changed ? next : definition;
}

// -- reads of later steps ------------------------------------------------------------

/** A read of a step that has not run there: by a step, or at a place outside the steps. */
export interface ForwardRead {
  readonly reader: string;
  readonly read: string;
  /** Outside the steps: "trigger:<id>", "concurrency", "on_failure" or "spec". */
  readonly place?: string;
}

/**
 * The reads of steps that have not run where they are read, as flow-api's
 * check names them (FLOW-EXPR-FORWARD-REFERENCE; validator, walk.py): a step
 * reads an earlier step in document order that is not one of its own
 * ancestors, or a step inside it, and a compensation step also the step it
 * compensates and the steps before that. Reads of unknown steps are left to
 * the check of missing values.
 */
export function forwardReads(definition: Definition): ForwardRead[] {
  interface Ref {
    readonly id: string;
    readonly step: Readonly<Record<string, unknown>>;
    readonly order: number;
    readonly ancestors: readonly string[];
    readonly compensationOf: string | null;
  }
  const refs: Ref[] = [];
  const visit = (items: unknown[], pointer: string, ancestors: readonly string[], compensationOf: string | null): void => {
    items.forEach((item, index) => {
      if (!isRecord(item)) {
        return;
      }
      const id = String(item.id ?? "");
      refs.push({ id, step: item, order: refs.length, ancestors, compensationOf });
      for (const [nested, at] of nestedLists(item, `${pointer}/${index}`)) {
        visit(nested, at, [...ancestors, id], at.endsWith("/compensate") ? id : compensationOf);
      }
    });
  };
  const main = specOf(definition).steps;
  visit(Array.isArray(main) ? main : [], MAIN, [], null);
  const byId = new Map(refs.map((r) => [r.id, r]));
  const out: ForwardRead[] = [];
  // An expression outside the steps belongs to no step: every read of a
  // step there is a forward reference, as in flow-api, with two exceptions
  // it renders after the last step and checks on their own (validator.py,
  // REPLY_POINTER and NOTES_POINTER): spec.conversation.reply (ADR 0150)
  // and spec.notes (ADR 0187). The place is named: a trigger by its id,
  // "concurrency", "on_failure", or "spec" for any other.
  const spec = specOf(definition);
  const places: [string, unknown][] = [];
  for (const [key, value] of Object.entries(spec)) {
    if (key === "steps" || key === "notes") {
      continue;
    }
    if (key === "triggers" && Array.isArray(value)) {
      value.filter(isRecord).forEach((trigger) => places.push([`trigger:${String(trigger.id ?? "")}`, trigger]));
    } else if (key === "conversation" && isRecord(value)) {
      const { reply: _reply, ...rest } = value;
      places.push(["spec", rest]);
    } else {
      places.push([key === "concurrency" || key === "on_failure" ? key : "spec", value]);
    }
  }
  places.push(["spec", definition.metadata]);
  for (const [place, value] of places) {
    for (const read of stepReads({ value })) {
      if (byId.has(read)) {
        out.push({ reader: "", read, place });
      }
    }
  }
  for (const owner of refs) {
    for (const read of stepReads(owner.step)) {
      const target = byId.get(read);
      if (target === undefined) {
        continue;
      }
      const visible = target.order < owner.order && !owner.ancestors.includes(target.id);
      const ownChild = target.ancestors.includes(owner.id);
      const compensated = owner.compensationOf === null ? undefined : byId.get(owner.compensationOf);
      const compensation = compensated !== undefined && (target === compensated || target.order < compensated.order);
      if (!(visible || ownChild || compensation)) {
        out.push({ reader: owner.id, read });
      }
    }
  }
  return out;
}

// -- guards ------------------------------------------------------------------------

/**
 * How a step is guarded against its failure: by the error path of a try step
 * (the try step itself, or the one step inside it), or by `on_error:
 * continue`; null when it is not.
 */
export type Guard = { readonly kind: "try"; readonly id: string } | { readonly kind: "continue" } | null;

/**
 * The steps whose `on_error` the planner does not evaluate: it walks them
 * (`_step_body` of planner.py) without a failure of their own, so a failure
 * inside them ends the run whatever their `on_error` says. `on_error` is read
 * only for effects and waits (`_effect`, `plan_step`), `validate`, `batch`
 * and `llm.tools` (planner.py, `_on_failure` and the checks of
 * `step.get("on_error")`). A step of these kinds goes on after a failure only
 * inside a try step.
 */
const ON_ERROR_IGNORED = new Set(["switch", "for", "repeat", "parallel", "try", "block", "set", "transform", "data", "subflow", "end"]);

/** True when `on_error: continue` on the step lets the run go on after its failure. */
export function honoursOnError(step: Readonly<Record<string, unknown>>): boolean {
  return !ON_ERROR_IGNORED.has(typeName(step));
}

/** The one step of an error path that only goes on: `set@1` without values. */
export function goOnStep(definition: Definition, title: string): Mutable {
  const taken = allIds(definition);
  let id = "go-on";
  for (let n = 2; taken.has(id); n += 1) {
    id = `go-on-${n}`;
  }
  return { id, type: "set@1", title, values: {} };
}

/** True when the error path of a try step only goes on (and nothing runs at its end). */
export function onlyGoesOn(step: Readonly<Record<string, unknown>>): boolean {
  const caught = itemsOf(step.catch) ?? [];
  const only = caught[0];
  return (
    step.finally === undefined &&
    caught.length === 1 &&
    isRecord(only) &&
    only.type === "set@1" &&
    isRecord(only.values) &&
    Object.keys(only.values).length === 0
  );
}

export function guardOf(definition: Definition, id: string): Guard {
  const found = findStep(definition, id);
  if (found === null) {
    return null;
  }
  if (typeName(found.step) === "try") {
    return { kind: "try", id };
  }
  if (found.step.on_error === "continue" && honoursOnError(found.step)) {
    return { kind: "continue" };
  }
  const owner = /^(.*)\/steps$/.exec(found.list)?.[1];
  const wrapper = owner === undefined ? undefined : at(definition, owner);
  if (isRecord(wrapper) && typeName(wrapper) === "try" && Array.isArray(wrapper.steps) && wrapper.steps.length === 1) {
    return { kind: "try", id: String(wrapper.id ?? "") };
  }
  return null;
}

/** Lets the run go on when the step fails (`on_error: continue`), or takes that back. */
export function setContinue(definition: Definition, id: string, on: boolean): Definition {
  const found = findStep(definition, id);
  if (found === null) {
    throw new EditError(`no step ${id}`);
  }
  const next = copy(definition);
  const step = listAt(next, found.list)[found.index] as Mutable;
  if (on) {
    step.on_error = "continue";
  } else {
    delete step.on_error;
  }
  return next;
}
