// The block palette from the catalogue of usable types (FL-04, oberflaeche 6.1
// no. 2; GET /api/v1/catalogue, ADR 0115). The server decides which blocks a
// definition may use and refuses the others when it is saved; the palette only
// offers what the catalogue lists and counts what it locks.

import type { Language } from "@papaia/kit";
import { isBlockType, type BlockChoice, type BlockError, type BlockExample } from "./structure";

export class CatalogueError extends Error {}

export interface CatalogEntry {
  readonly type: string;
  readonly kind: "trigger" | "action";
  readonly origin: "builtin" | "provider" | "link";
  readonly group: string;
  readonly title: Readonly<Record<Language, string>>;
  readonly description: Readonly<Partial<Record<Language, string>>>;
  readonly link: string;
  /** The name a person knows the source by: the add-on's, else the provider's. */
  readonly source: string;
  readonly schema: Readonly<Record<string, unknown>> | undefined;
  /** Where the settings live: on the step itself (built-in blocks) or in `input`/`config`. */
  readonly settings: "step" | "own";
  /** Data a trigger brings or an action passes on (output schema), for the value picker. */
  readonly output: Readonly<Record<string, unknown>> | undefined;
  readonly locked: Readonly<Record<Language, string>> | null;
  /** An action of a link that stores knowledge in its system (ADR 0194). */
  readonly knowledge?: boolean;
  /** An example of the block per language; absent when the catalogue has none or it is malformed. */
  readonly example?: Readonly<Record<Language, BlockExample>>;
  readonly effect?: "read" | "write" | "send";
  readonly repeatability?: "safe" | "idempotent" | "at_most_once";
  /** Errors of the block per language. */
  readonly errors?: Readonly<Record<Language, readonly BlockError[]>>;
}

/** The tag of a link action that stores knowledge (ADR 0194). */
export const KNOWLEDGE_TAG = "knowledge.store";

/** Groups of the palette in the order it shows them. */
export const GROUPS = ["triggers", "connections", "knowledge", "decisions", "control", "data"] as const;
export type Group = (typeof GROUPS)[number];

export interface Hidden {
  readonly count: number;
  readonly reason: string;
}

const MAX_ENTRIES = 2000;
const MAX_TEXT = 200;
const MAX_DESCRIPTION = 500;
// An example is shown as a table of names and values: small and plain JSON only.
const MAX_EXAMPLE = 4000;
const MAX_ERRORS = 20;
const EFFECTS = new Set(["read", "write", "send"]);
const REPEATABILITY = new Set(["safe", "idempotent", "at_most_once"]);
const NAME = /^[a-z][a-z0-9_.-]{0,62}$/;
const DECISIONS = new Set(["approval", "switch", "validate"]);
// Built-in blocks that work through the papaia platform: its language models,
// its tools and the assistant's answer.
const PLATFORM = new Set(["llm", "mcp", "answer"]);
const CONTROL = new Set(["for", "repeat", "parallel", "try", "block", "batch", "wait", "wait_signal", "subflow", "end"]);
// Container blocks start with their empty step lists, so they get insert points.
const TEMPLATES: Readonly<Record<string, Readonly<Record<string, unknown>>>> = {
  "parallel@1": { branches: [{ steps: [] }, { steps: [] }] },
  "for@1": { steps: [] },
  "repeat@1": { steps: [] },
  "block@1": { steps: [] },
  "batch@1": { steps: [] },
  "try@1": { steps: [], catch: [] },
  // A new branch is "Wenn … / Sonst": one case whose condition is still open, and "Sonst".
  "switch@1": { cases: [{ when: "", steps: [] }], default: [] },
  // An end without a choice ends the run as succeeded.
  "end@1": { outcome: "succeeded" },
};

function isRecord(value: unknown): value is Readonly<Record<string, unknown>> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function line(value: unknown, max: number): string | null {
  return typeof value === "string" && value.trim() !== "" && value.length <= max && !/[\x00-\x1f\x7f]/.test(value)
    ? value.trim()
    : null;
}

function languages(value: unknown, max: number): Partial<Record<Language, string>> | null {
  if (!isRecord(value)) {
    return null;
  }
  const out: Partial<Record<Language, string>> = {};
  for (const lang of ["de", "en"] as const) {
    if (value[lang] !== undefined) {
      const text = line(value[lang], max);
      if (text === null) {
        return null;
      }
      out[lang] = text;
    }
  }
  return out;
}

function bothLanguages(value: Partial<Record<Language, string>>): Partial<Record<Language, string>> {
  const de = value.de ?? value.en;
  const en = value.en ?? value.de;
  return { ...(de === undefined ? {} : { de }), ...(en === undefined ? {} : { en }) };
}

/** A plain JSON object of at most MAX_EXAMPLE characters, else undefined. */
function plainObject(value: unknown): Readonly<Record<string, unknown>> | undefined {
  if (!isRecord(value)) {
    return undefined;
  }
  try {
    const written = JSON.stringify(value);
    return written.length <= MAX_EXAMPLE ? (JSON.parse(written) as Record<string, unknown>) : undefined;
  } catch {
    return undefined;
  }
}

/** The example of an entry per language; undefined when absent or malformed in any part. */
function exampleOf(value: unknown): Readonly<Record<Language, BlockExample>> | undefined {
  if (!isRecord(value)) {
    return undefined;
  }
  const title = languages(value.title, MAX_DESCRIPTION);
  const input = value.input === undefined ? undefined : plainObject(value.input);
  const output = value.output === undefined ? undefined : plainObject(value.output);
  if (title === null || title.en === undefined || (value.input !== undefined && input === undefined) || (value.output !== undefined && output === undefined)) {
    return undefined;
  }
  const make = (text: string): BlockExample => ({ title: text, ...(input === undefined ? {} : { input }), ...(output === undefined ? {} : { output }) });
  return { de: make(title.de ?? title.en), en: make(title.en) };
}

/** The errors of an entry per language; entries that are not plain are left out. */
function errorsOf(value: unknown): Readonly<Record<Language, readonly BlockError[]>> | undefined {
  if (!Array.isArray(value) || value.length === 0) {
    return undefined;
  }
  const out: Record<Language, BlockError[]> = { de: [], en: [] };
  for (const raw of value.slice(0, MAX_ERRORS)) {
    const code = isRecord(raw) ? line(raw.code, 100) : null;
    const title = isRecord(raw) ? languages(raw.title, MAX_DESCRIPTION) : null;
    const next = isRecord(raw) ? languages(raw.next, MAX_DESCRIPTION) : null;
    if (code === null || title?.en === undefined || next?.en === undefined) {
      continue;
    }
    out.de.push({ code, title: title.de ?? title.en, next: next.de ?? next.en });
    out.en.push({ code, title: title.en, next: next.en });
  }
  return out.en.length === 0 ? undefined : out;
}

function entry(raw: unknown): CatalogEntry | null {
  if (!isRecord(raw) || !isBlockType(raw.type)) {
    return null;
  }
  const { kind, origin } = raw;
  if ((kind !== "trigger" && kind !== "action") || (origin !== "builtin" && origin !== "provider" && origin !== "link")) {
    return null;
  }
  const title = languages(raw.title, MAX_TEXT);
  const description = raw.description === undefined ? {} : languages(raw.description, MAX_DESCRIPTION);
  const locked = isRecord(raw.locked) ? languages(raw.locked.reason, MAX_TEXT) : {};
  // The provider and link contracts require only `en` in a title ($defs/title);
  // the other language falls back to it, as for the reason of a lock.
  if (title?.en === undefined || description === null || locked === null) {
    return null;
  }
  const link = [raw.addon, raw.provider].find((name) => typeof name === "string" && NAME.test(name));
  const schema = kind === "trigger" ? raw.config_schema : raw.input_schema;
  const example = exampleOf(raw.example);
  const errors = errorsOf(raw.errors);
  return {
    ...(example === undefined ? {} : { example }),
    ...(errors === undefined ? {} : { errors }),
    ...(typeof raw.effect === "string" && EFFECTS.has(raw.effect) ? { effect: raw.effect as NonNullable<CatalogEntry["effect"]> } : {}),
    ...(typeof raw.repeatability === "string" && REPEATABILITY.has(raw.repeatability) ? { repeatability: raw.repeatability as NonNullable<CatalogEntry["repeatability"]> } : {}),
    settings: raw.settings === "step" ? "step" : "own",
    // What the block hands on: the data of a trigger, the output of an action.
    output: isRecord(raw.output_schema) ? raw.output_schema : undefined,
    type: raw.type,
    kind,
    origin,
    group: typeof raw.group === "string" ? raw.group : kind,
    title: { de: title.de ?? title.en, en: title.en },
    description: bothLanguages(description),
    link: typeof link === "string" ? link : "",
    source: typeof raw.addon === "string" && raw.addon.trim() !== "" && raw.addon.length <= 64 ? raw.addon.trim() : typeof link === "string" ? link : "",
    schema: isRecord(schema) ? schema : undefined,
    locked: isRecord(raw.locked) ? { de: locked.de ?? locked.en ?? "", en: locked.en ?? locked.de ?? "" } : null,
    // Only a writing action of a link stores knowledge, whatever else it says.
    knowledge: origin === "link" && kind === "action" && raw.effect === "write" && Array.isArray(raw.tags) && raw.tags.includes(KNOWLEDGE_TAG),
  };
}

/** The answer of GET /catalogue; entries the console does not understand are left out. */
export function readCatalogue(value: unknown): CatalogEntry[] {
  if (!isRecord(value) || !Array.isArray(value.entries) || value.entries.length > MAX_ENTRIES) {
    throw new CatalogueError("the catalogue is an object with at most 2000 entries");
  }
  return value.entries.map(entry).filter((e): e is CatalogEntry => e !== null);
}

/** The defaults of the block's schema, where its settings live (`step`: on the step). */
function defaults(entry: CatalogEntry): Readonly<Record<string, unknown>> {
  const props = isRecord(entry.schema?.properties) ? entry.schema.properties : {};
  const out: Record<string, unknown> = {};
  for (const [name, prop] of Object.entries(props)) {
    if (isRecord(prop) && prop.default !== undefined && /^[A-Za-z][A-Za-z0-9_]{0,62}$/.test(name)) {
      out[name] = structuredClone(prop.default);
    }
  }
  if (Object.keys(out).length === 0 || entry.settings === "step") {
    return out;
  }
  return { [entry.kind === "trigger" ? "config" : "input"]: out };
}

function groupOf(entry: CatalogEntry): Group {
  const name = entry.type.split("@")[0] ?? "";
  // "Wissen ablegen": the actions of linked systems that store knowledge.
  if (entry.knowledge === true) {
    return "knowledge";
  }
  // A connected source shows its triggers and actions together.
  if (entry.origin !== "builtin") {
    return "connections";
  }
  if (entry.kind === "trigger") {
    return "triggers";
  }
  if (DECISIONS.has(name)) {
    return "decisions";
  }
  return CONTROL.has(name) || entry.group === "control" ? "control" : "data";
}

/** An app of the suite through its add-on link, or a built-in block of the platform. */
function onPlatform(entry: CatalogEntry): boolean {
  return entry.origin === "link" || (entry.origin === "builtin" && PLATFORM.has(entry.type.split("@")[0] ?? ""));
}

/** The blocks the person may insert, and the locked ones counted per reason. */
export function choicesOf(entries: readonly CatalogEntry[], lang: Language): { blocks: BlockChoice[]; hidden: Hidden[] } {
  const blocks: BlockChoice[] = [];
  const hidden = new Map<string, number>();
  for (const e of entries) {
    if (e.locked !== null) {
      hidden.set(e.locked[lang], (hidden.get(e.locked[lang]) ?? 0) + 1);
      continue;
    }
    const preset = { ...defaults(e), ...(TEMPLATES[e.type] ?? {}) };
    const template = Object.keys(preset).length === 0 ? undefined : preset;
    const description = e.description[lang];
    blocks.push({
      type: e.type,
      kind: e.kind === "trigger" ? "trigger" : "step",
      name: e.title[lang],
      group: groupOf(e),
      ...(description === undefined ? {} : { description }),
      ...(e.link === "" ? {} : { link: e.link }),
      ...(e.source === "" ? {} : { source: e.source }),
      ...(e.schema === undefined ? {} : { schema: e.schema }),
      ...(e.settings === "step" ? { settings: "step" as const } : {}),
      ...(e.output === undefined ? {} : { output: e.output }),
      ...(template === undefined ? {} : { template }),
      ...(onPlatform(e) ? { platform: true as const } : {}),
      ...(e.example === undefined ? {} : { example: e.example[lang] }),
      ...(e.effect === undefined ? {} : { effect: e.effect }),
      ...(e.repeatability === undefined ? {} : { repeatability: e.repeatability }),
      ...(e.errors === undefined ? {} : { errors: e.errors[lang] }),
    });
  }
  return { blocks, hidden: [...hidden].map(([reason, count]) => ({ count, reason })) };
}

function fold(value: string): string {
  return value.normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase();
}

/** Blocks whose name, description or link holds every word of the query. */
export function searchBlocks(blocks: readonly BlockChoice[], query: string): BlockChoice[] {
  const words = fold(query).split(/\s+/).filter((w) => w !== "");
  return blocks.filter((b) => {
    const haystack = fold([b.name, b.description ?? "", b.link ?? ""].join(" "));
    return words.every((w) => haystack.includes(w));
  });
}

export function groupBlocks(blocks: readonly BlockChoice[]): { group: Group; source?: string; blocks: BlockChoice[] }[] {
  const out: { group: Group; source?: string; blocks: BlockChoice[] }[] = [];
  for (const group of GROUPS) {
    const found = blocks.filter((b) => (b.group ?? "data") === group);
    if (group !== "connections") {
      out.push({ group, blocks: found });
      continue;
    }
    // One section per connected source, named after it; its triggers first.
    const sources = [...new Set(found.map((b) => b.source ?? b.link ?? ""))].sort((a, b) => a.localeCompare(b));
    for (const source of sources) {
      const own = found.filter((b) => (b.source ?? b.link ?? "") === source).sort((a, b) => Number(b.kind === "trigger") - Number(a.kind === "trigger"));
      out.push(source === "" ? { group, blocks: own } : { group, source, blocks: own });
    }
  }
  return out.filter((g) => g.blocks.length > 0);
}
