// Test data an author keeps for a step (FL-05, #63): the output a test run
// takes for the step instead of calling it, kept in the draft under the
// step's `ui` (which the engine never reads), so it goes with the draft and
// reviewers see it. A test run sends it as the step's sample; it wins over
// a live read.

import { findStep, nestedLists, stepIds, updateStep, type Definition } from "./structure";

const KEY = "test_output";

// Built-in kinds the planner runs inline, within the decision before: a trial
// run never answers them one by one, so they neither stop it nor take test
// data (planner.py, `_step`).
const INLINE = new Set(["switch", "for", "repeat", "parallel", "try", "block", "set", "transform", "data", "validate", "subflow", "batch", "end"]);
// Waits are answered by the trial run itself (the approval as chosen, a timer
// at once); test data does not apply to them.
const WAITS = new Set(["wait", "wait_signal", "approval"]);

function kindOf(step: Readonly<Record<string, unknown>> | undefined): string {
  return typeof step?.type === "string" ? (step.type.split("@", 1)[0] ?? "") : "";
}

/** Whether a trial run answers the step on its own, so it may stop after it. */
export function runsAlone(step: Readonly<Record<string, unknown>> | undefined): boolean {
  const kind = kindOf(step);
  return kind !== "" && !INLINE.has(kind);
}

/** Whether test data of the step is used: a step that calls a system. */
export function takesTestData(step: Readonly<Record<string, unknown>> | undefined): boolean {
  return runsAlone(step) && !WAITS.has(kindOf(step));
}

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
    const step = findStep(definition, id)?.step;
    const output = takesTestData(step) ? testDataOf(step) : undefined;
    if (output !== undefined) {
      out[id] = { output };
    }
  }
  return out;
}

/** The steps a partial test run may stop after, in the order of the draft:
 * steps the trial run answers one by one, not inline steps or sections. */
export function stopsOf(definition: Definition): { id: string; title: string }[] {
  const out: { id: string; title: string }[] = [];
  for (const id of stepIds(definition)) {
    const step = findStep(definition, id)?.step;
    if (step === undefined || !runsAlone(step) || nestedLists(step, "").length > 0) {
      continue;
    }
    const title = typeof step.title === "string" && step.title.trim() !== "" ? step.title : id;
    out.push({ id, title });
  }
  return out;
}

/** Whether a run of the draft can wait for an approval: an approval step, a
 * check that asks on a rejection, or tools of a model (a writing tool asks first). */
export function asksApproval(definition: Definition): boolean {
  return stepIds(definition).some((id) => {
    const step = findStep(definition, id)?.step;
    if (step === undefined) {
      return false;
    }
    const type = typeof step.type === "string" ? step.type : "";
    return type.startsWith("approval@") || step.on_reject === "approval" || (Array.isArray(step.tools) && step.tools.length > 0);
  });
}
