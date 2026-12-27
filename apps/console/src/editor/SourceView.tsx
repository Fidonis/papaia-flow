import { useEffect, useId, useMemo, useRef, useState, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { CopyButton } from "../Copy";
import { text } from "../i18n";
import { Alert, Message } from "../kit";
import type { Definition } from "./structure";

/** The text of a definition as the source view shows it: JSON, which is YAML too. */
export function sourceOf(definition: Definition): string {
  return `${JSON.stringify(definition, null, 2)}\n`;
}

export type Parsed = { readonly kind: "ok"; readonly definition: Definition } | { readonly kind: "invalid"; readonly line: number; readonly column: number; readonly message: string } | { readonly kind: "not-object" };

/** The character offset of a line and column (from 1) in `source`. */
export function offsetOf(source: string, line: number, column: number): number {
  let offset = 0;
  for (let n = 1; n < line; n += 1) {
    const next = source.indexOf("\n", offset);
    if (next < 0) {
      return source.length;
    }
    offset = next + 1;
  }
  return Math.min(source.length, offset + Math.max(0, column - 1));
}

/** Line and column (from 1) of a character offset in `source`. */
function place(source: string, offset: number): { line: number; column: number } {
  const before = source.slice(0, Math.max(0, Math.min(offset, source.length)));
  const lines = before.split("\n");
  return { line: lines.length, column: (lines[lines.length - 1]?.length ?? 0) + 1 };
}

/**
 * The offset of the first syntax error in `source`, found by a small scanner
 * of the JSON grammar: browsers do not all name it in their message.
 */
export function errorOffset(source: string): number {
  let i = 0;
  const space = () => {
    while (i < source.length && " \t\n\r".includes(source[i] ?? "")) {
      i += 1;
    }
  };
  const fail = (): never => {
    throw i;
  };
  const literal = (word: string) => {
    if (source.startsWith(word, i)) {
      i += word.length;
    } else {
      fail();
    }
  };
  const string = () => {
    i += 1;
    while (i < source.length && source[i] !== '"') {
      const c = source.charCodeAt(i);
      if (c < 0x20) {
        fail();
      }
      if (source[i] === "\\") {
        i += 1;
        if (source[i] === "u") {
          if (!/^[0-9a-fA-F]{4}$/.test(source.slice(i + 1, i + 5))) {
            fail();
          }
          i += 4;
        } else if (!'"\\/bfnrt'.includes(source[i] ?? "x")) {
          fail();
        }
      }
      i += 1;
    }
    if (i >= source.length) {
      fail();
    }
    i += 1;
  };
  const number = () => {
    const found = /^-?(0|[1-9]\d*)(\.\d+)?([eE][+-]?\d+)?/.exec(source.slice(i));
    if (found === null) {
      fail();
    } else {
      i += found[0].length;
    }
  };
  const value = (): void => {
    space();
    const c = source[i];
    if (c === "{") {
      i += 1;
      space();
      if (source[i] === "}") {
        i += 1;
        return;
      }
      for (;;) {
        space();
        if (source[i] !== '"') {
          fail();
        }
        string();
        space();
        if (source[i] !== ":") {
          fail();
        }
        i += 1;
        value();
        space();
        if (source[i] === ",") {
          i += 1;
        } else if (source[i] === "}") {
          i += 1;
          return;
        } else {
          fail();
        }
      }
    } else if (c === "[") {
      i += 1;
      space();
      if (source[i] === "]") {
        i += 1;
        return;
      }
      for (;;) {
        value();
        space();
        if (source[i] === ",") {
          i += 1;
        } else if (source[i] === "]") {
          i += 1;
          return;
        } else {
          fail();
        }
      }
    } else if (c === '"') {
      string();
    } else if (c === "t") {
      literal("true");
    } else if (c === "f") {
      literal("false");
    } else if (c === "n") {
      literal("null");
    } else {
      number();
    }
  };
  try {
    value();
    space();
    return i < source.length ? i : -1;
  } catch (at) {
    return typeof at === "number" ? at : 0;
  }
}

/**
 * Reads the text of the source view. A syntax error names its line and
 * column; anything but an object is no definition. The rules of a
 * definition are checked by the editor's own check and by flow-api on
 * saving, as for every other change.
 */
export function parseSource(source: string): Parsed {
  let value: unknown;
  try {
    value = JSON.parse(source);
  } catch (error) {
    const at = place(source, errorOffset(source));
    return { kind: "invalid", line: at.line, column: at.column, message: error instanceof Error ? error.message : String(error) };
  }
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    return { kind: "not-object" };
  }
  return { kind: "ok", definition: value as Definition };
}

export interface SourceViewProps {
  readonly lang: Language;
  readonly definition: Definition;
  /** The workflow's name, for the file a download writes. */
  readonly name: string;
  /** Absent when the draft cannot be changed: the view only reads then. */
  readonly onApply?: ((next: Definition) => void) | undefined;
}

/**
 * The definition as text, for a person who reads and writes it faster than
 * they click it together (FL-04). Applying puts the text into the draft as
 * one change of its history, so "Rückgängig" brings the former one back.
 */
export function SourceView({ lang, definition, name, onApply }: SourceViewProps): ReactElement {
  const shown = useMemo(() => sourceOf(definition), [definition]);
  const [draft, setDraft] = useState(shown);
  const textRef = useRef<HTMLTextAreaElement>(null);
  const gutterRef = useRef<HTMLPreElement>(null);
  const [problem, setProblem] = useState<Parsed | null>(null);
  const id = useId();
  // A change made elsewhere (undo, the canvas) replaces an unchanged text.
  useEffect(() => {
    setDraft(shown);
    setProblem(null);
  }, [shown]);
  const changed = draft !== shown;
  const apply = () => {
    const parsed = parseSource(draft);
    if (parsed.kind !== "ok") {
      setProblem(parsed);
      return;
    }
    setProblem(null);
    onApply?.(parsed.definition);
  };
  const download = () => {
    const url = URL.createObjectURL(new Blob([shown], { type: "application/json" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = `${name}.json`;
    link.click();
    URL.revokeObjectURL(url);
  };
  return (
    <section className="flow-source" aria-labelledby={`${id}-title`}>
      <div className="flow-source-head">
        <h3 id={`${id}-title`} className={classes.h3}>
          {text(lang, "source.title")}
        </h3>
        <div className="flow-source-tools">
          <CopyButton lang={lang} value={draft} what={text(lang, "source.title")} />
          <button type="button" className={classes.btn} onClick={download}>
            {text(lang, "source.download")}
          </button>
          {onApply !== undefined && (
            <>
              <button type="button" className={classes.btn} disabled={!changed} onClick={() => {
                setDraft(shown);
                setProblem(null);
              }}>
                {text(lang, "source.reset")}
              </button>
              <button type="button" className={classes.btn} data-pk-variant="primary" disabled={!changed} onClick={apply}>
                {text(lang, "source.apply")}
              </button>
            </>
          )}
        </div>
      </div>
      <p id={`${id}-help`} className="flow-source-help">
        {text(lang, onApply === undefined ? "source.helpReadOnly" : "source.help")}
      </p>
      {problem !== null && problem.kind !== "ok" && (
        <Alert tone="error">
          <Message>
            {problem.kind === "not-object"
              ? text(lang, "source.notObject")
              : problem.line > 0
                ? text(lang, "source.invalidAt", { line: String(problem.line), column: String(problem.column) })
                : text(lang, "source.invalid")}
          </Message>
          {problem.kind === "invalid" && problem.line > 0 && (
            <button
              type="button"
              className={classes.btn}
              data-pk-variant="secondary"
              onClick={() => {
                // The caret goes to the place of the error, the field scrolls there.
                const field = textRef.current;
                if (field !== null) {
                  const at = offsetOf(field.value, problem.line, problem.column);
                  field.focus();
                  field.setSelectionRange(at, at);
                }
              }}
            >
              {text(lang, "source.toError")}
            </button>
          )}
        </Alert>
      )}
      <div className="flow-source-frame">
      {/* Line numbers beside the text, for the eye only: the error names its line in words. */}
      <pre ref={gutterRef} className="flow-source-lines" aria-hidden="true">
        {Array.from({ length: draft.split("\n").length }, (_, n) => n + 1).join("\n")}
      </pre>
      <textarea
        ref={textRef}
        wrap="off"
        onScroll={(event) => {
          if (gutterRef.current !== null) {
            gutterRef.current.scrollTop = event.currentTarget.scrollTop;
          }
        }}
        className="flow-source-text"
        aria-labelledby={`${id}-title`}
        aria-describedby={`${id}-help`}
        aria-invalid={problem !== null && problem.kind !== "ok"}
        spellCheck={false}
        autoCapitalize="off"
        autoCorrect="off"
        readOnly={onApply === undefined}
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
        onKeyDown={(event) => {
          // Ctrl/Cmd+Enter applies; Tab keeps leaving the field (no keyboard trap).
          if ((event.ctrlKey || event.metaKey) && event.key === "Enter" && onApply !== undefined) {
            event.preventDefault();
            apply();
          }
        }}
      />
      </div>
    </section>
  );
}
