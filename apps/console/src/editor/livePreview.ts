// The live preview of a field that takes values (FA-29, #63): the text is
// evaluated by flow-api in the same helper and with the same limits as a
// run, over a sample context built from the draft: the sample input of the
// trigger (the last trial run's input, else the example values of its
// fields) and the test data of the steps. Nothing runs and nothing is kept.

import { postJson, type Fetch } from "../api";
import type { Source } from "./form";
import type { Definition } from "./structure";
import { samplesOf } from "./testData";

export type Evaluated =
  | { readonly ok: true; readonly value: unknown; readonly type: string }
  | { readonly ok: false; readonly message: string; readonly line: number | null; readonly column: number | null };

export type Evaluate = (template: string, context: Readonly<Record<string, unknown>>) => Promise<Evaluated | null>;

const MAX_TEMPLATE = 4000;

/** An evaluation through flow-api; null when it does not answer. */
export function evaluateWith(csrf: string, fetcher: Fetch = fetch): Evaluate {
  return async (template, context) => {
    if (template.length > MAX_TEMPLATE) {
      return null;
    }
    const answer = await postJson("/api/v1/expressions/evaluate", { template, context }, csrf, undefined, fetcher);
    if (answer.status !== 200) {
      return null;
    }
    const b = answer.body;
    if (b.ok === true) {
      return { ok: true, value: b.value, type: typeof b.type === "string" ? b.type : "" };
    }
    const error = typeof b.error === "object" && b.error !== null ? (b.error as Record<string, unknown>) : {};
    return {
      ok: false,
      message: typeof error.message === "string" ? error.message.slice(0, 300) : "",
      line: typeof error.line === "number" ? error.line : null,
      column: typeof error.column === "number" ? error.column : null,
    };
  };
}

const TRIGGER_FIELD = /^\$\{trigger\.data\.([A-Za-z_][A-Za-z0-9_]*)\}$/;

/** The sample context of the draft: trigger data and the test data of the steps. */
export function contextOf(definition: Definition, sources: readonly Source[], input: Readonly<Record<string, unknown>> | null): Record<string, unknown> {
  const data: Record<string, unknown> = {};
  for (const source of sources) {
    const name = TRIGGER_FIELD.exec(source.reference)?.[1];
    if (name !== undefined && source.sample !== "") {
      data[name] = source.sample;
    }
  }
  return { trigger: { data: { ...data, ...(input ?? {}) } }, steps: samplesOf(definition) };
}

/** A value as one line of the preview. */
export function shown(value: unknown): string {
  const text = typeof value === "string" ? value : JSON.stringify(value);
  return text.length > 300 ? `${text.slice(0, 300)} …` : text;
}
