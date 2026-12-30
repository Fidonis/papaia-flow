// "Im Editor an diesem Schritt öffnen" (feedback 2026-12-30, debugging): the
// run view links a step of a run to the editor of its workflow with
// `?step=<id>`. The editor reads the parameter once, takes it out of the
// address (a reload opens the workflow as usual) and opens the settings of
// that step. The run used a version, the editor opens the draft: a step the
// draft no longer has is said, not silently skipped.

import { findStep, triggersOf, type Definition } from "./structure";

const PARAM = "step";
const STEP_ID = /^[A-Za-z0-9_-]{1,64}$/;

/** The step's own id from its path in the run: `check[0]/too-high` is `too-high`. */
export function ownStepId(path: string): string {
  const last = path.split("/").pop() ?? path;
  return last.replace(/\[\d+\]$/, "");
}

/** The address of the editor of the workflow, opened at the step of the run. */
export function stepAddress(workflow: string, path: string): string {
  return `/workflows/${encodeURIComponent(workflow)}/edit?${PARAM}=${encodeURIComponent(ownStepId(path))}`;
}

/**
 * `?step=<id>` of the address, once: only this parameter is taken out, so
 * one read after it (`?trial=`) still finds its own. Null without one or for
 * an id no step can have.
 */
export function stepOfAddress(): string | null {
  if (typeof window === "undefined") {
    return null;
  }
  const params = new URLSearchParams(window.location.search);
  const id = params.get(PARAM);
  if (id === null) {
    return null;
  }
  params.delete(PARAM);
  const rest = params.toString();
  window.history.replaceState(null, "", window.location.pathname + (rest === "" ? "" : `?${rest}`) + window.location.hash);
  return STEP_ID.test(id) ? id : null;
}

/** Whether the definition has a step or trigger with that id. */
export function hasStep(definition: Definition, id: string): boolean {
  return findStep(definition, id) !== null || triggersOf(definition).some((t) => t.id === id);
}
