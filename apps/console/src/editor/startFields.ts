// The start fields of a trigger a person starts (manual@1, api@1, mcp@1):
// the properties of its `input_schema`, as a list a person edits without the
// source view (spec E Q1). A start by hand is checked against this schema
// (ADR 0202), the start form of the console renders it (`fieldRules.ts`
// `fieldsOf`) and flow-api derives the same kinds (`forms.py`): text, number,
// integer, date, yes/no and a choice of texts. Only those are written; a
// property the list cannot show as one of them (a nested object, a list, a
// choice of numbers, a format other than a date, a translated label in
// `x-title`, …) is kept exactly as stored and shown read-only.
//
// An unchanged list writes back the schema it was read from, deep-equal: each
// field starts from its stored property and changes only what was edited.

/** The kinds of a start field; "long" is a text meant to be long (`maxLength` from LONG_TEXT on). */
export const START_KINDS = ["text", "long", "number", "integer", "date", "boolean", "choice"] as const;
export type StartKind = (typeof START_KINDS)[number];

/** From this `maxLength` on a text is a long text, as the step form reads it. */
export const LONG_TEXT = 4000;

/** The name of a field in the data of the start, as steps read it: `${trigger.data.<key>}`. */
export const KEY = /^[a-z][a-z0-9_]{0,62}$/;
const MAX_FIELDS = 50;
const MAX_LABEL = 200;

export interface StartField {
  /** Stable within one editing session; not stored. */
  readonly uid: string;
  readonly key: string;
  /** The key follows the label until the person types a key (new fields only). */
  readonly keyTyped: boolean;
  readonly label: string;
  readonly kind: StartKind;
  readonly required: boolean;
  readonly help: string;
  /** The example as typed; written as `examples: [value]` in the field's type. */
  readonly example: string;
  /** The choices of a choice, one per entry. */
  readonly options: readonly string[];
  /** The property as stored (undefined for a new field), the base of what is written. */
  readonly original?: Readonly<Record<string, unknown>>;
  /** The key it was stored under (undefined for a new field). */
  readonly originalKey?: string;
  /** Shown read-only and written back unchanged: the list cannot represent it. */
  readonly kept: boolean;
}

export interface StartFields {
  readonly fields: readonly StartField[];
  /** Was the schema stored at all; without one and without fields none is written. */
  readonly present: boolean;
}

export type StartProblem = "startFields.labelMissing" | "startFields.keyInvalid" | "startFields.keyTaken" | "startFields.optionsMissing" | "startFields.exampleInvalid";

type Schema = Readonly<Record<string, unknown>>;

function isRecord(value: unknown): value is Schema {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

let counter = 0;
function uid(): string {
  counter += 1;
  return `sf${counter}`;
}

/** Keywords a field of each kind may carry besides title, description and examples. */
const OWN: Readonly<Record<StartKind, readonly string[]>> = {
  text: ["type", "minLength", "maxLength", "pattern", "writeOnly"],
  long: ["type", "minLength", "maxLength", "pattern", "writeOnly"],
  number: ["type", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"],
  integer: ["type", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"],
  date: ["type", "format"],
  boolean: ["type"],
  choice: ["type", "enum"],
};
const COMMON = new Set(["title", "description", "examples", "default"]);

/** The kind of a stored property, or null when the list cannot show it. */
export function kindOf(prop: unknown): StartKind | null {
  if (!isRecord(prop)) {
    return null;
  }
  let kind: StartKind | null;
  if (Array.isArray(prop.enum)) {
    const strings = prop.enum.length > 0 && prop.enum.every((v) => typeof v === "string");
    kind = strings && (prop.type === undefined || prop.type === "string") ? "choice" : null;
  } else if (prop.type === "string") {
    if (prop.format !== undefined) {
      kind = prop.format === "date" ? "date" : null;
    } else {
      kind = typeof prop.maxLength === "number" && prop.maxLength >= LONG_TEXT ? "long" : "text";
    }
  } else if (prop.type === "number" || prop.type === "integer" || prop.type === "boolean") {
    kind = prop.type;
  } else {
    kind = null;
  }
  if (kind === null) {
    return null;
  }
  const allowed = new Set([...OWN[kind], ...COMMON]);
  if (Object.keys(prop).some((k) => !allowed.has(k))) {
    return null;
  }
  if (prop.title !== undefined && typeof prop.title !== "string") {
    return null;
  }
  if (prop.description !== undefined && typeof prop.description !== "string") {
    return null;
  }
  if (prop.examples !== undefined && !(Array.isArray(prop.examples) && prop.examples.length <= 1 && prop.examples.every((v) => ["string", "number", "boolean"].includes(typeof v)))) {
    return null;
  }
  return kind;
}

function exampleText(prop: Schema): string {
  const first: unknown = Array.isArray(prop.examples) ? prop.examples[0] : undefined;
  return first === undefined ? "" : String(first);
}

/** The start fields of a trigger's `input_schema`; undefined or a non-object reads as none. */
export function readStartFields(schema: unknown): StartFields {
  if (!isRecord(schema)) {
    return { fields: [], present: schema !== undefined };
  }
  const props = isRecord(schema.properties) ? schema.properties : {};
  const required = new Set(Array.isArray(schema.required) ? schema.required.filter((r): r is string => typeof r === "string") : []);
  const fields: StartField[] = Object.entries(props).map(([key, prop]) => {
    const kind = kindOf(prop);
    const record = isRecord(prop) ? prop : {};
    return {
      uid: uid(),
      key,
      keyTyped: true,
      label: typeof record.title === "string" ? record.title : "",
      kind: kind ?? "text",
      required: required.has(key),
      help: typeof record.description === "string" ? record.description : "",
      example: exampleText(record),
      options: kind === "choice" ? (record.enum as string[]) : [],
      original: record,
      originalKey: key,
      kept: kind === null || !KEY.test(key),
    };
  });
  return { fields, present: true };
}

/** A key from a label: lower case, umlauts spelt out, other signs as `_`. */
export function keyFromLabel(label: string, taken: ReadonlySet<string>): string {
  const plain = label
    .toLowerCase()
    .replace(/ä/g, "ae")
    .replace(/ö/g, "oe")
    .replace(/ü/g, "ue")
    .replace(/ß/g, "ss")
    .normalize("NFKD")
    .replace(/[̀-ͯ]/g, "")
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
  let stem = (/^[a-z]/.test(plain) ? plain : `feld_${plain}`).replace(/_+$/, "").slice(0, 56);
  if (stem === "feld" || stem === "") {
    stem = "feld";
  }
  let key = stem;
  for (let n = 2; taken.has(key); n += 1) {
    key = `${stem}_${n}`;
  }
  return key;
}

/** A new, empty field of kind text with a key not yet taken. */
export function newField(taken: ReadonlySet<string>): StartField {
  return { uid: uid(), key: keyFromLabel("", taken), keyTyped: false, label: "", kind: "text", required: false, help: "", example: "", options: [], kept: false };
}

/** The example as a value of the field's type, or undefined when it does not fit. */
function exampleValue(field: StartField): string | number | boolean | undefined {
  const raw = field.example.trim();
  switch (field.kind) {
    case "number":
      return raw !== "" && Number.isFinite(Number(raw)) ? Number(raw) : undefined;
    case "integer":
      return /^-?\d+$/.test(raw) ? Number(raw) : undefined;
    case "boolean":
      return raw === "true" ? true : raw === "false" ? false : undefined;
    case "date": {
      const day = new Date(`${raw}T00:00:00Z`);
      return /^\d{4}-\d{2}-\d{2}$/.test(raw) && !Number.isNaN(day.getTime()) && day.toISOString().slice(0, 10) === raw ? raw : undefined;
    }
    case "choice":
      return field.options.includes(field.example) ? field.example : undefined;
    default:
      return field.example;
  }
}

/** The problems of each field by its uid; empty when the list can be applied. */
export function startFieldProblems(fields: readonly StartField[]): ReadonlyMap<string, readonly StartProblem[]> {
  const out = new Map<string, StartProblem[]>();
  const seen = new Map<string, number>();
  for (const f of fields) {
    seen.set(f.key, (seen.get(f.key) ?? 0) + 1);
  }
  for (const f of fields) {
    if (f.kept) {
      continue;
    }
    const found: StartProblem[] = [];
    // A stored field keeps what it had: flow-api accepted it (a label is not required there).
    const original = f.original ?? {};
    const storedLabel = f.original !== undefined && f.label === (typeof original.title === "string" ? original.title : "");
    const storedExample = f.original !== undefined && kindOf(f.original) === f.kind && f.example === exampleText(original);
    if (f.label.trim() === "" && !storedLabel) {
      found.push("startFields.labelMissing");
    }
    if (!KEY.test(f.key)) {
      found.push("startFields.keyInvalid");
    } else if ((seen.get(f.key) ?? 0) > 1) {
      found.push("startFields.keyTaken");
    }
    if (f.kind === "choice" && f.options.filter((o) => o.trim() !== "").length === 0) {
      found.push("startFields.optionsMissing");
    }
    if (f.example.trim() !== "" && !storedExample && exampleValue(f) === undefined) {
      found.push("startFields.exampleInvalid");
    }
    if (found.length > 0) {
      out.set(f.uid, found);
    }
  }
  return out;
}

function same(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

/** The property of an edited field: its stored property with only the edits applied. */
function propertyOf(field: StartField): Record<string, unknown> {
  if (field.kept && field.original !== undefined) {
    return structuredClone(field.original) as Record<string, unknown>;
  }
  const original = field.original ?? {};
  const before = field.original === undefined ? null : kindOf(field.original);
  const prop: Record<string, unknown> = structuredClone(original) as Record<string, unknown>;
  if (before !== field.kind) {
    // Another kind: the keywords of the old kind go, the new kind's type is set.
    const keep = new Set([...OWN[field.kind], ...COMMON]);
    for (const k of Object.keys(prop)) {
      if (!keep.has(k) || k === "type" || k === "enum" || k === "format" || k === "maxLength" || k === "examples" || k === "default") {
        delete prop[k];
      }
    }
    switch (field.kind) {
      case "text":
        prop.type = "string";
        break;
      case "long":
        Object.assign(prop, { type: "string", maxLength: LONG_TEXT });
        break;
      case "date":
        Object.assign(prop, { type: "string", format: "date" });
        break;
      case "choice":
        Object.assign(prop, { type: "string" });
        break;
      default:
        prop.type = field.kind;
    }
  }
  if (field.label !== (typeof original.title === "string" ? original.title : "")) {
    prop.title = field.label.trim().slice(0, MAX_LABEL);
  }
  if (field.help !== (typeof original.description === "string" ? original.description : "")) {
    if (field.help.trim() === "") {
      delete prop.description;
    } else {
      prop.description = field.help.trim();
    }
  }
  if (field.kind === "choice") {
    const options = field.options.map((o) => o.trim()).filter((o, i, all) => o !== "" && all.indexOf(o) === i);
    if (!same(options, prop.enum)) {
      prop.enum = options;
    }
  }
  const untouched = before === field.kind && field.example === exampleText(original);
  const example = field.example.trim() === "" ? undefined : exampleValue(field);
  if (!untouched) {
    if (example === undefined) {
      delete prop.examples;
    } else {
      prop.examples = [example];
    }
  }
  return prop;
}

/**
 * The `input_schema` of the fields: the stored schema with its properties
 * and `required` written again; undefined when there was none and is none.
 */
export function writeStartFields(fields: readonly StartField[], original: unknown): Record<string, unknown> | undefined {
  if (!isRecord(original) && fields.length === 0) {
    return original === undefined ? undefined : (structuredClone(original) as Record<string, unknown>);
  }
  const base: Record<string, unknown> = isRecord(original) ? (structuredClone(original) as Record<string, unknown>) : { type: "object" };
  const properties: Record<string, unknown> = {};
  for (const field of fields.slice(0, MAX_FIELDS)) {
    properties[field.key] = propertyOf(field);
  }
  const oldRequired = Array.isArray(base.required) ? base.required : [];
  const renamed = new Map(fields.filter((f) => f.originalKey !== undefined).map((f) => [f.originalKey ?? "", f]));
  const wanted = new Set(fields.filter((f) => f.required).map((f) => f.key));
  // The stored order first; a name no field stands for stays as it was.
  const required: unknown[] = [];
  for (const name of oldRequired) {
    const field = typeof name === "string" ? renamed.get(name) : undefined;
    if (field === undefined) {
      // A name of a removed field goes; one the schema never had a field for stays.
      const removed = typeof name === "string" && isRecord(base.properties) && name in base.properties;
      if (!removed && (typeof name !== "string" || !fields.some((f) => f.key === name))) {
        required.push(name);
      }
    } else if (field.required && !required.includes(field.key)) {
      required.push(field.key);
    }
  }
  for (const f of fields) {
    if (f.required && !required.includes(f.key)) {
      required.push(f.key);
    }
  }
  for (const name of [...required]) {
    if (typeof name === "string" && properties[name] !== undefined && !wanted.has(name)) {
      required.splice(required.indexOf(name), 1);
    }
  }
  if (fields.length > 0 || base.properties !== undefined) {
    base.properties = properties;
  }
  if (!same(required, oldRequired)) {
    if (required.length > 0) {
      base.required = required;
    } else {
      delete base.required;
    }
  }
  if (!isRecord(original)) {
    base.type = "object";
  }
  return base;
}
