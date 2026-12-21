// "Im Editor mit diesen Daten testen" (FL-05, #63): the run page hands the
// input of a past run to the editor of its workflow for one trial run. It
// travels in the session storage of this tab, never in the address, and is
// taken out once read, so nothing of the run lands in the draft, the
// address bar or the history. A trial run is no run and writes nothing.

const KEY = "flow-trial-input:";
// Set while the next trial run of the workflow starts from the input of a
// real run: its outputs are then real data and are never kept as test data.
const REAL = "flow-trial-real:";
const WORKFLOW = /^[a-z][a-z0-9-]{0,62}$/;

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/** Hands the input over; false when the browser keeps no session storage. */
export function handOver(workflow: string, input: unknown): boolean {
  if (!WORKFLOW.test(workflow) || !isRecord(input)) {
    return false;
  }
  try {
    window.sessionStorage.setItem(KEY + workflow, JSON.stringify(input));
    return true;
  } catch {
    return false;
  }
}

/** The input handed over for the workflow, taken out; null without one. */
export function takeOver(workflow: string): Record<string, unknown> | null {
  try {
    const raw = window.sessionStorage.getItem(KEY + workflow);
    if (raw === null) {
      return null;
    }
    window.sessionStorage.removeItem(KEY + workflow);
    const value: unknown = JSON.parse(raw);
    return isRecord(value) ? value : null;
  } catch {
    return null;
  }
}

/** Notes whether the trial run about to start takes the input of a real run. */
export function markReal(workflow: string, real: boolean): void {
  if (!WORKFLOW.test(workflow)) {
    return;
  }
  try {
    if (real) {
      window.sessionStorage.setItem(REAL + workflow, "1");
    } else {
      window.sessionStorage.removeItem(REAL + workflow);
    }
  } catch {
    // Without session storage nothing was handed over either.
  }
}

/** Whether the trial run shown took the input of a real run; unknown counts as real. */
export function isReal(workflow: string): boolean {
  try {
    return window.sessionStorage.getItem(REAL + workflow) !== null;
  } catch {
    return true;
  }
}
