// The step finder (power-user round, 2026-12-30): in a large workflow a step
// is found by its title, its block or its id. Ctrl+K (Cmd+K on a Mac) or the
// button in the head opens a combobox; Enter or a click opens the step's
// settings, as "Einstellungen …" in its menu does. Escape closes and gives
// the focus back. The list follows the ARIA combobox pattern with a listbox.

import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { text } from "../i18n";
import { Icon } from "./Icon";

export interface FoundStep {
  readonly id: string;
  readonly title: string;
  /** The name of its block, e.g. "Datei verschieben". */
  readonly block: string;
  readonly problems: number;
}

/** The keys as aria-keyshortcuts names them. */
export const FINDER_KEYS = "Control+K Meta+K";

function typing(target: EventTarget | null): boolean {
  return target instanceof HTMLElement && (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName));
}

/** Whether the key event asks for the step finder: Ctrl or Cmd with K, outside of fields. */
export function asksFinder(event: Pick<KeyboardEvent, "key" | "ctrlKey" | "metaKey" | "altKey" | "shiftKey" | "target" | "defaultPrevented">): boolean {
  return event.key.toLowerCase() === "k" && (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && !event.defaultPrevented && !typing(event.target);
}

/** The steps whose title, block or id hold every word of the query, in their order. */
export function findSteps(steps: readonly FoundStep[], query: string): FoundStep[] {
  const words = query.toLocaleLowerCase().split(/\s+/).filter((w) => w !== "");
  if (words.length === 0) {
    return [...steps];
  }
  return steps.filter((s) => {
    const hay = `${s.title} ${s.block} ${s.id}`.toLocaleLowerCase();
    return words.every((w) => hay.includes(w));
  });
}

export function StepFinder({
  lang,
  steps,
  onPick,
  label = true,
}: {
  readonly lang: Language;
  /** The steps of the draft, asked for when the finder opens. */
  readonly steps: () => readonly FoundStep[];
  readonly onPick: (id: string) => void;
  /** Whether the button shows its name next to its symbol. */
  readonly label?: boolean;
}): ReactElement {
  const id = useId();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const [all, setAll] = useState<readonly FoundStep[]>([]);
  const button = useRef<HTMLButtonElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const latest = useRef(steps);
  latest.current = steps;

  const show = () => {
    setAll(latest.current());
    setQuery("");
    setActive(0);
    setOpen(true);
  };
  const close = (back: boolean) => {
    setOpen(false);
    if (back) {
      button.current?.focus();
    }
  };

  useEffect(() => {
    const listener = (event: KeyboardEvent) => {
      if (asksFinder(event)) {
        event.preventDefault();
        show();
      }
    };
    document.addEventListener("keydown", listener);
    return () => document.removeEventListener("keydown", listener);
  }, []);

  useEffect(() => {
    if (open) {
      input.current?.focus();
    }
  }, [open]);

  // A press outside the finder closes it, without taking the focus.
  useEffect(() => {
    if (!open) {
      return undefined;
    }
    const outside = (event: PointerEvent) => {
      if (event.target instanceof Node && box.current?.contains(event.target) !== true && button.current?.contains(event.target) !== true) {
        setOpen(false);
      }
    };
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);

  const found = useMemo(() => findSteps(all, query), [all, query]);
  const current = found[Math.min(active, found.length - 1)];

  const pick = (step: FoundStep | undefined) => {
    if (step === undefined) {
      return;
    }
    setOpen(false);
    onPick(step.id);
  };

  const keys = (event: ReactKeyboardEvent<HTMLInputElement>) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setActive((a) => (found.length === 0 ? 0 : (Math.min(a, found.length - 1) + 1) % found.length));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActive((a) => (found.length === 0 ? 0 : (Math.min(a, found.length - 1) - 1 + found.length) % found.length));
    } else if (event.key === "Home" && event.ctrlKey) {
      event.preventDefault();
      setActive(0);
    } else if (event.key === "Enter") {
      event.preventDefault();
      pick(current);
    } else if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      close(true);
    }
  };

  // The active option stays in view while the arrows move through a long list.
  useEffect(() => {
    if (open && current !== undefined) {
      document.getElementById(`${id}-o-${current.id}`)?.scrollIntoView?.({ block: "nearest" });
    }
  }, [open, current, id]);

  const name = text(lang, "finder.open");
  return (
    <div className="flow-finder">
      <button
        ref={button}
        type="button"
        className={`${classes.btn} flow-editor-tool`}
        data-pk-variant="ghost"
        aria-expanded={open}
        aria-haspopup="dialog"
        aria-keyshortcuts={FINDER_KEYS}
        title={text(lang, "finder.keys")}
        {...(label ? {} : { "aria-label": name })}
        onClick={() => (open ? close(false) : show())}
      >
        <Icon name="search" size="sm" />
        {label && <span className="flow-editor-tool-label">{name}</span>}
      </button>
      {open && (
        <div ref={box} className="flow-finder-popup" role="dialog" aria-label={name}>
          <label htmlFor={`${id}-q`} className={classes.srOnly}>
            {text(lang, "finder.label")}
          </label>
          <input
            ref={input}
            id={`${id}-q`}
            type="text"
            role="combobox"
            autoComplete="off"
            spellCheck={false}
            aria-expanded={found.length > 0}
            aria-controls={`${id}-list`}
            aria-autocomplete="list"
            aria-activedescendant={current === undefined ? undefined : `${id}-o-${current.id}`}
            placeholder={text(lang, "finder.placeholder")}
            value={query}
            maxLength={200}
            onChange={(event) => {
              setQuery(event.target.value);
              setActive(0);
            }}
            onKeyDown={keys}
          />
          <p className={classes.srOnly} aria-live="polite" aria-atomic="true">
            {text(lang, found.length === 1 ? "finder.countOne" : "finder.countMany", { n: String(found.length) })}
          </p>
          {found.length === 0 ? (
            <p className="flow-finder-empty">{text(lang, "finder.none")}</p>
          ) : (
            <ul id={`${id}-list`} role="listbox" aria-label={text(lang, "finder.list")} className="flow-finder-list">
              {found.map((step) => (
                <li
                  key={step.id}
                  id={`${id}-o-${step.id}`}
                  role="option"
                  aria-selected={step === current}
                  className="flow-finder-option"
                  onPointerDown={(event) => event.preventDefault()}
                  onClick={() => pick(step)}
                >
                  <span className="flow-finder-title">{step.title}</span>
                  {step.problems > 0 && (
                    <span className="flow-finder-problems">{text(lang, step.problems === 1 ? "finder.problemOne" : "finder.problemMany", { n: String(step.problems) })}</span>
                  )}
                  <span className="flow-finder-meta">
                    {step.block === "" || step.block === step.title ? step.id : `${step.block} · ${step.id}`}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
