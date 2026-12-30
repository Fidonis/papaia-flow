// "Beispiel" in the focus view (ADR 0213): the block's example from the
// catalogue as a readable table (what goes in, what comes out), and the
// sample data the step gives in a test run instead of being called.

import { useId, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { text } from "../../i18n";
import { Help, HelpLabel } from "../../kit";
import { outcomeState } from "../../outcomes";
import type { BlockExample } from "../structure";

export type { BlockExample };

const MAX_VALUE = 160;

/** What a value of the example is read with: the labels of the form and the values of the workflow. */
export interface ExampleContext {
  readonly lang: Language;
  /** The options of a choice field by its value, e.g. "approve" → "Genehmigen". */
  readonly options?: (name: string) => readonly { readonly value: string; readonly label: string }[] | undefined;
  /** Values of the trigger and earlier steps the workflow has, by their reference. */
  readonly sources?: readonly { readonly reference: string; readonly label: string }[];
}

// A duration of Flow ("3bd", "2h") or of ISO 8601 ("PT2H", "P3D").
const SHORT_DURATION = /^(\d+)(bd|w|d|h|m|s)$/;
const ISO_DURATION = /^P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$/;
const UNITS = { bd: "example.businessDays", w: "example.weeks", d: "example.days", h: "example.hours", m: "example.minutes", s: "example.seconds" } as const;

function duration(value: string, lang: Language): string | null {
  const parts: [string, keyof typeof UNITS][] = [];
  const short = SHORT_DURATION.exec(value);
  if (short !== null) {
    parts.push([short[1] ?? "", short[2] as keyof typeof UNITS]);
  } else {
    const iso = value.length > 1 ? ISO_DURATION.exec(value) : null;
    if (iso === null) {
      return null;
    }
    (["w", "d", "h", "m", "s"] as const).forEach((unit, i) => {
      const n = iso[i + 1];
      if (n !== undefined) {
        parts.push([n, unit]);
      }
    });
  }
  if (parts.length === 0) {
    return null;
  }
  return parts
    .map(([n, unit]) => text(lang, n === "1" ? (`${UNITS[unit]}One` as const) : UNITS[unit], { n }))
    .join(" ");
}

/** A reference of the workflow in words: the label the workflow gives it, else where it comes from. */
function reference(path: string, context: ExampleContext): string {
  const known = context.sources?.find((s) => s.reference === `\${${path}}`);
  if (known !== undefined) {
    return known.label;
  }
  const trigger = /^trigger\.data((?:\.[A-Za-z0-9_]+)*)$/.exec(path);
  if (trigger !== null) {
    const rest = (trigger[1] ?? "").split(".").filter((p) => p !== "");
    return text(context.lang, "example.valueOf", { origin: [text(context.lang, "example.trigger"), ...rest].join(" › ") });
  }
  const step = /^steps\.([a-z][a-z0-9_-]*)\.output((?:\.[A-Za-z0-9_]+)*)$/.exec(path);
  if (step !== null) {
    const rest = (step[2] ?? "").split(".").filter((p) => p !== "");
    return text(context.lang, "example.valueOf", { origin: [text(context.lang, "example.step", { step: step[1] ?? "" }), ...rest].join(" › ") });
  }
  return text(context.lang, "example.computed");
}

function outcome(value: string, lang: Language): string {
  const said = outcomeState(lang, value);
  return said === value ? value : said.charAt(0).toUpperCase() + said.slice(1);
}

/** A value as a person reads it: no expression, durations and decisions in words, lists as text. */
export function exampleValue(value: unknown, context?: ExampleContext, name = ""): string {
  const shown = readable(value, context, name, 0);
  return shown.length > MAX_VALUE ? `${shown.slice(0, MAX_VALUE - 1)}…` : shown;
}

function readable(value: unknown, context: ExampleContext | undefined, name: string, depth: number): string {
  if (context === undefined) {
    if (typeof value === "string") {
      return value;
    }
    try {
      return typeof value === "boolean" || typeof value === "number" ? String(value) : (JSON.stringify(value) ?? "");
    } catch {
      return "";
    }
  }
  const { lang } = context;
  if (typeof value === "string") {
    const whole = /^\$\{\s*([^}]*?)\s*\}$/.exec(value);
    if (whole !== null) {
      return reference(whole[1] ?? "", context);
    }
    if (value.includes("${")) {
      return value.replace(/\$\{\s*([^}]*?)\s*\}/g, (_all, path: string) => `[${reference(path, context)}]`);
    }
    const option = depth === 0 ? context.options?.(name)?.find((o) => o.value === value) : undefined;
    if (option !== undefined) {
      return option.label;
    }
    if (name === "decision" || name === "outcomes") {
      return outcome(value, lang);
    }
    return duration(value, lang) ?? value;
  }
  if (typeof value === "boolean") {
    return text(lang, value ? "example.yes" : "example.no");
  }
  if (typeof value === "number") {
    return value.toLocaleString(lang);
  }
  if (Array.isArray(value)) {
    if (value.length === 0) {
      return text(lang, "example.none");
    }
    if (value.every((v) => v !== null && typeof v === "object" && !Array.isArray(v))) {
      return text(lang, value.length === 1 ? "example.entriesOne" : "example.entries", { n: String(value.length) });
    }
    return value.map((v) => readable(v, context, name, depth + 1)).join(", ");
  }
  if (value !== null && typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>);
    // A file of an earlier step: its reference says nothing to a person.
    if (typeof (value as Record<string, unknown>).ref === "string") {
      return text(lang, "example.file");
    }
    if (depth > 1) {
      return text(lang, "example.entries", { n: String(entries.length) });
    }
    return entries.map(([key, v]) => `${WHO[key] === undefined ? key : text(lang, WHO[key])}: ${readable(v, context, key, depth + 1)}`).join("; ");
  }
  return "";
}

// Who a task or message goes to, as the form names them.
const WHO: Readonly<Record<string, "example.groups" | "example.persons" | "example.roles">> = {
  groups: "example.groups",
  persons: "example.persons",
  roles: "example.roles",
};

function Rows(props: {
  readonly caption: string;
  readonly values: Readonly<Record<string, unknown>>;
  readonly label: (name: string) => string;
  readonly context: ExampleContext;
}): ReactElement {
  return (
    <table className="flow-focus-example">
      <caption>{props.caption}</caption>
      <tbody>
        {Object.entries(props.values).map(([name, value]) => (
          <tr key={name}>
            <th scope="row">{props.label(name)}</th>
            <td>{exampleValue(value, props.context, name)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function ExampleSection(props: {
  readonly lang: Language;
  readonly id: string;
  readonly example?: BlockExample | undefined;
  /** Labels of the block's inputs and outputs by name; a name without one stays as it is. */
  readonly inputLabel: (name: string) => string;
  readonly outputLabel: (name: string) => string;
  /** The options of a choice field of the block by its name. */
  readonly inputOptions?: ExampleContext["options"];
  /** Values of the trigger and earlier steps, to name a value the example takes. */
  readonly sources?: ExampleContext["sources"];
  /** The sample data of the test run, as JSON; absent when the step takes none. */
  readonly testData?: { readonly value: string; readonly wrong: boolean; readonly onChange: (value: string) => void } | undefined;
}): ReactElement | null {
  const { lang, example, testData } = props;
  const heading = useId();
  if (example === undefined && testData === undefined) {
    return null;
  }
  const id = props.id;
  const context: ExampleContext = {
    lang,
    ...(props.inputOptions === undefined ? {} : { options: props.inputOptions }),
    ...(props.sources === undefined ? {} : { sources: props.sources }),
  };
  return (
    <section className="flow-focus-section" aria-labelledby={heading}>
      {/* The example of the block opens on demand (feedback 2026-12-30). */}
      <div className="flow-help-head">
        <h3 id={heading}>{text(lang, "inspector.example")}</h3>
        {example !== undefined && (
          <Help lang={lang} id={`${id}-example`} about={text(lang, "inspector.example")}>
            <p>{example.title}</p>
            {example.input !== undefined && Object.keys(example.input).length > 0 && (
              <Rows caption={text(lang, "inspector.exampleIn")} values={example.input} label={props.inputLabel} context={context} />
            )}
            {example.output !== undefined && Object.keys(example.output).length > 0 && (
              <Rows caption={text(lang, "inspector.exampleOut")} values={example.output} label={props.outputLabel} context={{ lang }} />
            )}
          </Help>
        )}
      </div>
      {testData !== undefined && (
        <div className={classes.field}>
          <HelpLabel lang={lang} htmlFor={`${id}-test-data`} label={text(lang, "testData.label")} help={<p>{text(lang, "testData.help")}</p>} />
          <textarea
            id={`${id}-test-data`}
            className="flow-editor-json"
            rows={5}
            maxLength={20000}
            spellCheck={false}
            aria-describedby={`${id}-test-data-help`}
            aria-invalid={testData.wrong ? true : undefined}
            value={testData.value}
            onChange={(e) => testData.onChange(e.target.value)}
          />
          {testData.wrong && <p className={classes.fieldError}>{text(lang, "editor.jsonInvalid")}</p>}
        </div>
      )}
    </section>
  );
}
