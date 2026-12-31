// The place a finding of flow-api points at, by the names the person sees.
import type { Language } from "@papaia/kit";
import { text } from "../i18n";
import { fieldsOf } from "./form";
import type { BlockChoice, Definition } from "./structure";

/** A step and one of its fields, by the names the person sees. */
export interface Place {
  readonly step: string;
  readonly field: string;
  readonly trigger: boolean;
}

/**
 * The step and field a finding of flow-api points at (`/spec/steps/1/input/to`),
 * by their names in the editor; null when the pointer names no step.
 */
export function placeOf(definition: Definition, pointer: string, blocks: readonly BlockChoice[], lang: Language): Place | null {
  const parts = pointer.split("/").slice(1).map((p) => p.replace(/~1/g, "/").replace(/~0/g, "~"));
  let at: unknown = definition;
  let step: Readonly<Record<string, unknown>> | null = null;
  let rest: string[] = [];
  for (const [n, part] of parts.entries()) {
    at = Array.isArray(at) ? at[Number(part)] : at !== null && typeof at === "object" ? (at as Record<string, unknown>)[part] : undefined;
    if (at === undefined) {
      break;
    }
    if (at !== null && typeof at === "object" && !Array.isArray(at) && typeof (at as Record<string, unknown>).type === "string" && typeof (at as Record<string, unknown>).id === "string") {
      step = at as Readonly<Record<string, unknown>>;
      rest = parts.slice(n + 1);
    }
  }
  if (step === null) {
    return null;
  }
  const block = blocks.find((b) => b.type === step.type);
  const title = typeof step.title === "string" && step.title.trim() !== "" ? step.title.trim() : (block?.name ?? String(step.id));
  // Settings of a provider live under `input` or `config`; built-in ones on the step.
  const name = (rest[0] === "input" || rest[0] === "config") && block?.settings !== "step" ? (rest[1] ?? "") : (rest[0] ?? "");
  const field = name === "" ? "" : (fieldsOf(block?.schema, lang).find((f) => f.name === name)?.label ?? "");
  return { step: title, field, trigger: parts.includes("triggers") };
}

/** What the sentence of a finding at `pointer` can name (validationMessage); empty when it names no step. */
export function valuesAt(definition: Definition, pointer: string, blocks: readonly BlockChoice[], lang: Language): Readonly<Record<string, string>> {
  const place = placeOf(definition, pointer, blocks, lang);
  if (place === null) {
    return {};
  }
  const kind = text(lang, place.trigger ? "editor.kindTrigger" : "editor.kindStep");
  return { step: place.step, kind, ...(place.field === "" ? {} : { field: place.field }) };
}
