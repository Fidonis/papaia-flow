import { useEffect, useState, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { text } from "./i18n";

/** Writes `value` to the clipboard; false where the browser refuses it. */
async function write(value: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(value);
    return true;
  } catch {
    return false;
  }
}

/**
 * A button that copies a value a technician hands on: a run number, a step,
 * a digest, a result. It names what it copies for a screen reader and says
 * "Kopiert" in a live region for two seconds.
 */
export function CopyButton({ lang, value, what }: { readonly lang: Language; readonly value: string; readonly what: string }): ReactElement {
  const [state, setState] = useState<"idle" | "done" | "refused">("idle");
  useEffect(() => {
    if (state === "idle") {
      return;
    }
    const timer = window.setTimeout(() => setState("idle"), 2000);
    return () => window.clearTimeout(timer);
  }, [state]);
  return (
    <span className="flow-copy">
      <button type="button" className={`${classes.btn} flow-copy-button`} data-pk-variant="ghost" aria-label={text(lang, "copy.label", { what })} onClick={() => void write(value).then((ok) => setState(ok ? "done" : "refused"))}>
        {text(lang, "copy.button")}
      </button>
      <span className="flow-copy-state" aria-live="polite">
        {state === "done" ? text(lang, "copy.done") : state === "refused" ? text(lang, "copy.refused") : ""}
      </span>
    </span>
  );
}

/** A value in code type with its copy button. */
export function Copyable({ lang, value, what }: { readonly lang: Language; readonly value: string; readonly what: string }): ReactElement {
  return (
    <span className="flow-copyable">
      <code>{value}</code>
      <CopyButton lang={lang} value={value} what={what} />
    </span>
  );
}
