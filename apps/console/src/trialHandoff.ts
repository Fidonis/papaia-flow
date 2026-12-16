// "Im Editor mit diesen Daten testen" (FL-05, #63): the run page hands the
// input of a past run to the editor of its workflow for one trial run. It
// travels in the session storage of this tab, never in the address, and is
// taken out once read, so nothing of the run lands in the draft, the
// address bar or the history. A trial run is no run and writes nothing.

const KEY = "flow-trial-input:";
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
