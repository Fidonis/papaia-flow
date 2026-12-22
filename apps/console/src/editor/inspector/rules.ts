// When the focus view shows a step's condition and its failure settings
// (ADR 0213, rules of interface spec C 3.2). A stored value is always shown:
// the rules only decide what is offered for a step that has none, so nothing
// a definition holds is ever hidden or lost.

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

/** What a block's effect and repeatability let the section "Wenn etwas schiefgeht" offer. */
export interface FailureRule {
  /** The section is shown at all. */
  readonly section: boolean;
  /** "Erneut versuchen" is offered; else a note says why not. */
  readonly retry: boolean;
  /** The key against a double effect is offered. */
  readonly key: boolean;
}

/**
 * The failure settings a block offers for a step without stored values.
 * Without `effect` and `repeatability` (a block that does not say) all are
 * offered as before, so nothing is lost. Stored values are always shown by
 * the caller, whatever this says.
 */
export function failureRule(input: { readonly type: string; readonly trigger: boolean; readonly effect?: string | undefined; readonly repeatability?: string | undefined }): FailureRule {
  if (input.trigger) {
    return { section: false, retry: false, key: false };
  }
  const name = base(input.type);
  // An end and a branch do no work of their own that could fail.
  if (name === "end" || name === "switch") {
    return { section: false, retry: false, key: false };
  }
  const { effect, repeatability } = input;
  const retry = effect === undefined && repeatability === undefined ? true : effect === "read" || (repeatability !== undefined && repeatability !== "at_most_once");
  const key = effect === undefined ? true : effect === "write" || effect === "send";
  return { section: true, retry, key };
}

/** Blocks that steer the run and pass on no values of their own. */
const STEERING = new Set(["switch", "parallel", "end", "wait", "try", "block", "repeat", "for"]);

/** Whether the block only steers the run: the outputs say so instead of listing values. */
export function onlySteers(type: string): boolean {
  return STEERING.has(base(type));
}
