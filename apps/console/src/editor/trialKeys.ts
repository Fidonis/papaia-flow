// The key of the test loop (power-user round, 2026-12-30): Ctrl+Enter, on a
// Mac Cmd+Enter, runs the shown test run again, or opens the test form when
// there is none. A field that is being typed in keeps the key for itself
// (the source view applies with it, the test form starts with Enter).

/** The keys as aria-keyshortcuts names them. */
export const RERUN_KEYS = "Control+Enter Meta+Enter";

function typing(target: EventTarget | null): boolean {
  return (
    typeof HTMLElement !== "undefined" &&
    target instanceof HTMLElement &&
    (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName))
  );
}

/** Whether the key event asks for the test loop. */
export function asksRerun(event: Pick<KeyboardEvent, "key" | "ctrlKey" | "metaKey" | "altKey" | "shiftKey" | "target" | "defaultPrevented" | "repeat">): boolean {
  return (
    event.key === "Enter" &&
    (event.ctrlKey || event.metaKey) &&
    !event.altKey &&
    !event.shiftKey &&
    !event.repeat &&
    !event.defaultPrevented &&
    !typing(event.target)
  );
}
