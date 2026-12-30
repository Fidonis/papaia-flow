// The undo history across a test run (power-user round, 2026-12-30): a test
// run leaves the page for the silent sign-in and comes back with `?trial=`.
// The history of the draft would be lost on the way. Right before the page
// leaves for a test run, the editor writes it to the session storage of this
// tab; back on the page it is taken out once and kept only when its present
// state is the draft the page opened, else it is dropped.

import { forStorage } from "./structure";
import { HISTORY_LIMIT, type History } from "./history";
import type { Definition } from "./structure";

const KEY = "flow-editor-history:";
const WORKFLOW = /^[a-z][a-z0-9-]{0,62}$/;
/** The most states kept on each side: the storage of a tab is small. */
export const CARRY_LIMIT = 40;

let armed: string | null = null;

/** Called right before the page leaves for a test run of the workflow. */
export function armCarry(workflow: string): void {
  armed = WORKFLOW.test(workflow) ? workflow : null;
}

/** Whether the page leaves for a test run of the workflow now. */
export function carryArmed(workflow: string): boolean {
  return armed === workflow;
}

/** A JSON text with sorted keys: the same definition gives the same text. */
export function canonical(value: unknown): string {
  return JSON.stringify(value, (_key, item: unknown) =>
    item !== null && typeof item === "object" && !Array.isArray(item)
      ? Object.fromEntries(Object.entries(item as Record<string, unknown>).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)))
      : item,
  );
}

/** Writes the history; false when the tab keeps no session storage. */
export function carryOut(workflow: string, history: History<Definition>): boolean {
  if (!WORKFLOW.test(workflow)) {
    return false;
  }
  taken.delete(workflow);
  try {
    const kept = {
      past: history.past.slice(-CARRY_LIMIT),
      present: canonical(forStorage(history.present)),
      future: history.future.slice(0, CARRY_LIMIT),
    };
    window.sessionStorage.setItem(KEY + workflow, JSON.stringify(kept));
    return true;
  } catch {
    return false;
  }
}

interface Kept {
  readonly past: unknown[];
  readonly present: string;
  readonly future: unknown[];
}

// What came back with the page: taken out of the storage once, kept for the
// life of the page, since the editor may be mounted again while it opens.
const taken = new Map<string, Kept>();

function takeOut(workflow: string): Kept | null {
  try {
    const raw = window.sessionStorage.getItem(KEY + workflow);
    if (raw !== null) {
      window.sessionStorage.removeItem(KEY + workflow);
      const value = JSON.parse(raw) as { past?: unknown; present?: unknown; future?: unknown };
      if (Array.isArray(value.past) && Array.isArray(value.future) && typeof value.present === "string") {
        taken.set(workflow, { past: value.past, present: value.present, future: value.future });
      }
    }
  } catch {
    // Without storage nothing came back.
  }
  return taken.get(workflow) ?? null;
}

/** The history written before the test run; null when there is none or it
 * does not lead to the draft the page opened with. */
export function carryIn(workflow: string, present: Definition): History<Definition> | null {
  if (!WORKFLOW.test(workflow)) {
    return null;
  }
  const kept = takeOut(workflow);
  if (kept === null || kept.present !== canonical(forStorage(present))) {
    return null;
  }
  const plain = (list: unknown[]) => list.filter((d): d is Definition => d !== null && typeof d === "object" && !Array.isArray(d));
  return { past: plain(kept.past), present, future: plain(kept.future), limit: HISTORY_LIMIT };
}

/** Forgets what came back: for tests, and when the page leaves for another test run. */
export function carryForget(workflow: string): void {
  taken.delete(workflow);
}
