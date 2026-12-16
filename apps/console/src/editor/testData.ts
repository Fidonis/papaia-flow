// Test data an author keeps for a step (FL-05, #63): the output a test run
// takes for the step instead of calling it, kept in the draft under the
// step's `ui` (which the engine never reads), so it goes with the draft and
// reviewers see it. A test run sends it as the step's sample; it wins over
// a live read.

import { findStep, nestedLists, stepIds, updateStep, type Definition } from "./structure";

const KEY = "test_output";

function isRecord(value: unknown): value is Readonly<Record<string, unknown>> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/** The test data of a step, or undefined when it has none. */
export function testDataOf(step: Readonly<Record<string, unknown>> | undefined): unknown {
  const ui = step?.ui;
  return isRecord(ui) && KEY in ui ? ui[KEY] : undefined;
}

/** The definition with the test data of step `id` set, or removed with undefined. */
export function withTestData(definition: Definition, id: string, output: unknown): Definition {
  return updateStep(definition, id, (step) => {
    const ui: Record<string, unknown> = { ...(isRecord(step.ui) ? step.ui : {}) };
    if (output === undefined) {
      delete ui[KEY];
    } else {
      ui[KEY] = structuredClone(output);
    }
    if (Object.keys(ui).length === 0) {
      delete step.ui;
    } else {
      step.ui = ui;
    }
  });
}

/** The samples of a test run: every step with test data, by id. */
export function samplesOf(definition: Definition): Record<string, { output: unknown }> {
  const out: Record<string, { output: unknown }> = {};
  for (const id of stepIds(definition)) {
    const output = testDataOf(findStep(definition, id)?.step);
    if (output !== undefined) {
      out[id] = { output };
    }
  }
  return out;
}

/** The steps a partial test run may stop after, in the order of the draft:
 * steps that run as one, not a section that holds other steps. */
export function stopsOf(definition: Definition): { id: string; title: string }[] {
  const out: { id: string; title: string }[] = [];
  for (const id of stepIds(definition)) {
    const step = findStep(definition, id)?.step;
    if (step === undefined || nestedLists(step, "").length > 0) {
      continue;
    }
    const title = typeof step.title === "string" && step.title.trim() !== "" ? step.title : id;
    out.push({ id, title });
  }
  return out;
}
