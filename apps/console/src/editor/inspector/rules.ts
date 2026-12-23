// When the focus view shows a step's condition and its failure settings
// (ADR 0213, rules of interface spec C 3.2). A stored value is always shown:
// the rules only decide what is offered for a step that has none, so nothing
// a definition holds is ever hidden or lost.

import { honoursOnError } from "../structure";

/** How the condition "Nur ausführen, wenn …" appears. */
export type ConditionShow =
  /** Not offered: the block or the place gives it no meaning. */
  | "hidden"
  /** A closed row at the end of the inputs; opened on demand. */
  | "collapsed"
  /** Open, as a sentence: the step has a condition. */
  | "open";

export interface ConditionRule {
  readonly show: ConditionShow;
  /** The step lies directly in a case of a branch: it already runs only there. */
  readonly inCase?: true;
}

/** Blocks whose cases are the conditions: a condition of the step itself would be a second level. */
const NEVER = new Set(["switch"]);
/** Blocks where a condition means little: shown only when stored. */
const ONLY_STORED = new Set(["parallel", "batch", "for", "repeat", "end", "wait", "wait_signal"]);

function base(type: string): string {
  return type.split("@")[0] ?? "";
}

/**
 * The rule for one step. `list` is the pointer of the list that holds the
 * step (`/spec/steps/2/cases/0/steps`); a step directly in a case or in
 * "Sonst" runs only there already.
 */
export function conditionRule(input: { readonly type: string; readonly stored: boolean; readonly trigger: boolean; readonly list: string }): ConditionRule {
  const inCase = /\/(cases\/\d+\/steps|default)$/.test(input.list);
  if (input.stored) {
    return { show: "open", ...(inCase ? { inCase: true as const } : {}) };
  }
  if (input.trigger) {
    // A trigger keeps the closed row "Nur starten, wenn …" its form has had
    // since the condition over its own data was made formable (ADR 0213).
    return { show: "collapsed" };
  }
  const name = base(input.type);
  if (NEVER.has(name) || ONLY_STORED.has(name) || inCase) {
    return { show: "hidden" };
  }
  return { show: "collapsed" };
}

/**
 * Kinds the planner treats as safe to repeat without a key. Mirrors `SAFE` in
 * packages/flow-interpreter/src/papaia_flow_interpreter/planner.py (AR-13);
 * test_console_planner_mirror.py compares both.
 */
export const PLANNER_SAFE: ReadonlySet<string> = new Set(["llm", "llm.tools", "artifact.get", "state.get"]);

/**
 * Kinds whose own run never goes through the planner's step plan
 * (`plan_step`): a time limit and further attempts do nothing there.
 * Containers and value steps are worked out by the planner itself; an end
 * stops the run.
 */
export const NOT_PLANNED: ReadonlySet<string> = new Set(["switch", "for", "repeat", "parallel", "try", "block", "set", "transform", "data", "end"]);

/**
 * Kinds the planner runs with one attempt, whatever is stored: waits, a
 * review, a batch, and a subflow, whose start the planner marks as
 * at_most_once, so a key does not let it repeat.
 */
export const ONE_ATTEMPT: ReadonlySet<string> = new Set(["approval", "wait", "wait_signal", "batch", "validate", "subflow"]);

/**
 * Kinds whose own time limit the planner does not use: a wait runs for its
 * duration or until its time, a review until its own due time.
 */
const NO_TIMEOUT = new Set(["wait", "validate"]);

/** What "Wenn etwas schiefgeht" offers for a step, as the planner treats it. */
export interface FailureRule {
  /** The section is shown at all. */
  readonly section: boolean;
  /** "Bei Fehler" (stop or go on) has an effect. */
  readonly onError: boolean;
  /** The time limit has an effect. */
  readonly timeout: boolean;
  /** Further attempts are offered: the step is safe to repeat, or the key is offered beside them. */
  readonly retry: boolean;
  /** The key that lets further attempts work is offered. */
  readonly key: boolean;
  /** The planner repeats the step without a key. */
  readonly safe: boolean;
  /** The block only reads: its key is named for what it does here, making attempts work. */
  readonly reads?: true;
}

const NOTHING: FailureRule = { section: false, onError: false, timeout: false, retry: false, key: false, safe: false };

/**
 * The failure settings the planner gives an effect for a step. A step is
 * repeated only when it is safe (`PLANNER_SAFE`) or has an idempotency key,
 * so the key is offered beside the attempts for every other step, a read
 * included. Stored values are always shown by the caller, with a note when
 * they have no effect.
 */
export function failureRule(input: { readonly type: string; readonly trigger: boolean; readonly effect?: string | undefined }): FailureRule {
  if (input.trigger) {
    return NOTHING;
  }
  const name = base(input.type);
  // The same kinds the canvas leaves `on_error` aside for.
  const onError = honoursOnError({ type: input.type });
  if (NOT_PLANNED.has(name)) {
    return { ...NOTHING, section: onError, onError };
  }
  const safe = PLANNER_SAFE.has(name);
  const attempts = !ONE_ATTEMPT.has(name);
  const key = attempts && !safe;
  return { section: true, onError, timeout: !NO_TIMEOUT.has(name), retry: attempts, key, safe, ...(key && input.effect === "read" ? { reads: true as const } : {}) };
}

/** Blocks that steer the run and pass on no values of their own. */
const STEERING = new Set(["switch", "parallel", "end", "wait", "try", "block", "repeat", "for"]);

/** Whether the block only steers the run: the outputs say so instead of listing values. */
export function onlySteers(type: string): boolean {
  return STEERING.has(base(type));
}
