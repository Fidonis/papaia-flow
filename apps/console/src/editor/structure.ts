// Structural editing of a workflow definition (FL-04, oberflaeche 6.1 no. 3-5).
//
// The editor changes a definition only through these functions. Each returns a
// new definition and leaves its input untouched, so the undo history can keep
// every state. Steps are placed only at insert points; the definition never
// holds a coordinate, and the edges follow from the order of the step lists.
// Notes live in `spec.ui.notes`, which is outside the behaviour digest.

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
    items.forEach((item, index) => {
      if (!isRecord(item)) {
        return;
      }
      const id = String(item.id ?? "");
      nestedLists(item, `${list}/${index}`).forEach(([nested, pointer], n) => visit(nested, pointer, id, n + 1));
      out.push({ list, index: index + 1, after: id, owner, branch });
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
  return { ...structuredClone(block.template ?? {}), id, type: block.type };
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

/** Sets the trigger of a workflow that has none yet. */
export function insertTrigger(definition: Definition, trigger: Readonly<Record<string, unknown>>): Definition {
  if (triggersOf(definition).length > 0) {
    throw new EditError("the workflow has a trigger");
  }
  checkNew(definition, trigger);
  const next = copy(definition);
  listAt(next, TRIGGERS).push(structuredClone(trigger));
  return next;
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
  return next;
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
  return note === "" ? next : setNote(next, String(trigger.id), note);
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
