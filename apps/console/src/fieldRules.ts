// Fields of a built-in form and their checks (FL-09). The browser checks
// first; flow-api checks again and answers 422 with the same rules per field.
import type { Language } from "@papaia/kit";
import { text } from "./i18n";

export type FieldKind = "text" | "number" | "integer" | "date" | "choice" | "boolean" | "other";

export interface Field {
  readonly name: string;
  readonly label: string;
  readonly kind: FieldKind;
  readonly required: boolean;
  readonly min?: number | undefined;
  readonly max?: number | undefined;
  readonly max_length?: number | undefined;
  readonly options?: readonly (string | number)[] | undefined;
  // "geheim" (FLO-53-A6): masked while filled in; flow-api redacts the value
  // wherever it shows the run.
  readonly secret?: boolean | undefined;
}

export interface FieldError {
  readonly field: string;
  readonly rule: string;
  readonly min?: number | undefined;
  readonly max?: number | undefined;
}

export type Values = Readonly<Record<string, string | boolean>>;

const KINDS: readonly FieldKind[] = ["text", "number", "integer", "date", "choice", "boolean", "other"];
const MAX_FIELDS = 50;
const MAX_LABEL = 200;
const DATE = /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/;

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

function bound(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

/** Fields as flow-api lists them (`GET /api/v1/forms`); anything malformed is left out. */
export function readFields(value: unknown): Field[] {
  if (!Array.isArray(value)) {
    return [];
  }
  const out: Field[] = [];
  for (const raw of value.slice(0, MAX_FIELDS)) {
    const f = record(raw);
    if (f === null || typeof f.name !== "string" || typeof f.label !== "string") {
      continue;
    }
    const kind = KINDS.includes(f.kind as FieldKind) ? (f.kind as FieldKind) : "other";
    const options = Array.isArray(f.options)
      ? f.options.filter((o): o is string | number => typeof o === "string" || typeof o === "number")
      : undefined;
    out.push({
      name: f.name,
      label: f.label.slice(0, MAX_LABEL),
      kind,
      required: f.required === true,
      min: bound(f.min),
      max: bound(f.max),
      max_length: bound(f.max_length),
      options,
      secret: f.secret === true,
    });
  }
  return out;
}

/** Fields of a form step from its JSON schema, as flow-api derives them for a form trigger. */
export function fieldsOf(schema: unknown): Field[] {
  const s = record(schema);
  const props = record(s?.properties) ?? {};
  const required = Array.isArray(s?.required) ? s.required : [];
  return Object.entries(props)
    .slice(0, MAX_FIELDS)
    .map(([name, raw]) => {
      const p = record(raw) ?? {};
      let kind: FieldKind = "other";
      if (Array.isArray(p.enum)) {
        kind = "choice";
      } else if (p.type === "string") {
        kind = p.format === "date" ? "date" : "text";
      } else if (p.type === "number" || p.type === "integer" || p.type === "boolean") {
        kind = p.type;
      }
      return {
        name,
        label: (typeof p.title === "string" ? p.title : name).slice(0, MAX_LABEL),
        kind,
        required: required.includes(name),
        min: bound(p.minimum),
        max: bound(p.maximum),
        max_length: bound(p.maxLength),
        options: Array.isArray(p.enum)
          ? p.enum.filter((o): o is string | number => typeof o === "string" || typeof o === "number")
          : undefined,
        secret: p.writeOnly === true,
      };
    });
}

function validDate(value: string): boolean {
  if (!DATE.test(value)) {
    return false;
  }
  const day = new Date(value + "T00:00:00Z");
  return !Number.isNaN(day.getTime()) && day.toISOString().slice(0, 10) === value;
}

/** The value a field sends: numbers as numbers, empty fields left out. */
export function valuesToSend(fields: readonly Field[], values: Values): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const f of fields) {
    const v = values[f.name];
    if (v === undefined || v === "") {
      continue;
    }
    if (f.kind === "number" || f.kind === "integer") {
      out[f.name] = typeof v === "string" && v.trim() !== "" && !Number.isNaN(Number(v)) ? Number(v) : v;
    } else if (f.kind === "choice" && f.options !== undefined) {
      out[f.name] = f.options.find((o) => String(o) === String(v)) ?? v;
    } else {
      out[f.name] = v;
    }
  }
  return out;
}

/** The errors the browser finds before sending (the server checks again). */
export function checkFields(fields: readonly Field[], values: Values): FieldError[] {
  const errors: FieldError[] = [];
  for (const f of fields) {
    const v = values[f.name];
    if (v === undefined || v === "") {
      if (f.required) {
        errors.push({ field: f.name, rule: "required" });
      }
      continue;
    }
    if (f.kind === "number" || f.kind === "integer") {
      const n = Number(v);
      if (typeof v !== "string" || v.trim() === "" || Number.isNaN(n) || (f.kind === "integer" && !Number.isInteger(n))) {
        errors.push({ field: f.name, rule: "type" });
      } else if ((f.min !== undefined && n < f.min) || (f.max !== undefined && n > f.max)) {
        errors.push({ field: f.name, rule: "range", min: f.min, max: f.max });
      }
    } else if (f.kind === "date" && (typeof v !== "string" || !validDate(v))) {
      errors.push({ field: f.name, rule: "date" });
    } else if (f.kind === "text" && typeof v === "string" && f.max_length !== undefined && v.length > f.max_length) {
      errors.push({ field: f.name, rule: "length", max: f.max_length });
    }
  }
  return errors;
}

/** Errors of a 422 answer of flow-api (`errors`); malformed entries are left out. */
export function readErrors(value: unknown): FieldError[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.flatMap((raw) => {
    const e = record(raw);
    if (e === null || typeof e.field !== "string" || typeof e.rule !== "string") {
      return [];
    }
    return [{ field: e.field, rule: e.rule, min: bound(e.min), max: bound(e.max) }];
  });
}

/** The plain-text message at a field (FL-09 wording). */
export function fieldMessage(lang: Language, error: FieldError, label: string): string {
  switch (error.rule) {
    case "required":
      return text(lang, "form.required", { field: label });
    case "range":
      if (error.min !== undefined && error.max !== undefined) {
        return text(lang, "form.range", { field: label, min: String(error.min), max: String(error.max) });
      }
      return text(lang, "form.invalid", { field: label });
    case "length":
      return error.max !== undefined
        ? text(lang, "form.length", { field: label, max: String(error.max) })
        : text(lang, "form.invalid", { field: label });
    case "date":
      return text(lang, "form.date", { field: label });
    default:
      return text(lang, "form.invalid", { field: label });
  }
}
