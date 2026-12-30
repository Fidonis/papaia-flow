// The way through the problems of a draft (power-user round, 2026-12-30):
// F8 goes to the next problem, Shift+F8 to the one before, as in common code
// editors. A function key types nothing, so it also works from inside a
// field of the open step, and it clashes with no shortcut of the browsers or
// of the common screen readers.

/** The keys as aria-keyshortcuts names them. */
export const NEXT_KEYS = "F8";
export const PREVIOUS_KEYS = "Shift+F8";

/** +1 for the next problem, -1 for the one before, 0 for any other key. */
export function problemStep(event: Pick<KeyboardEvent, "key" | "shiftKey" | "ctrlKey" | "metaKey" | "altKey" | "defaultPrevented">): 1 | -1 | 0 {
  if (event.key !== "F8" || event.ctrlKey || event.metaKey || event.altKey || event.defaultPrevented) {
    return 0;
  }
  return event.shiftKey ? -1 : 1;
}

/** The index of the next problem one can go to from `from` in the direction, or -1. */
export function nextProblem(jumpable: readonly boolean[], from: number, direction: 1 | -1): number {
  const n = jumpable.length;
  for (let k = 1; k <= n; k += 1) {
    const at = (((from + direction * k) % n) + n) % n;
    if (jumpable[at] === true) {
      return at;
    }
  }
  return -1;
}
