// "Beispiel" in the focus view (ADR 0213): the block's example from the
// catalogue as a readable table (what goes in, what comes out), and the
// sample data the step gives in a test run instead of being called.

import { useId, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { text } from "../../i18n";
import type { BlockExample } from "../structure";

export type { BlockExample };

const MAX_VALUE = 160;

/** A value as a person reads it: text as it is, anything else short and as data. */
export function exampleValue(value: unknown): string {
  let shown: string;
  if (typeof value === "string") {
    shown = value;
  } else if (typeof value === "boolean" || typeof value === "number") {
    shown = String(value);
  } else {
    try {
      shown = JSON.stringify(value) ?? "";
    } catch {
      shown = "";
    }
  }
  return shown.length > MAX_VALUE ? `${shown.slice(0, MAX_VALUE - 1)}…` : shown;
}

function Rows(props: { readonly caption: string; readonly values: Readonly<Record<string, unknown>>; readonly label: (name: string) => string }): ReactElement {
  return (
    <table className="flow-focus-example">
      <caption>{props.caption}</caption>
      <tbody>
        {Object.entries(props.values).map(([name, value]) => (
          <tr key={name}>
            <th scope="row">{props.label(name)}</th>
            <td>{exampleValue(value)}</td>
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
  /** The sample data of the test run, as JSON; absent when the step takes none. */
  readonly testData?: { readonly value: string; readonly wrong: boolean; readonly onChange: (value: string) => void } | undefined;
}): ReactElement | null {
  const { lang, example, testData } = props;
  const heading = useId();
  if (example === undefined && testData === undefined) {
    return null;
  }
  const id = props.id;
  return (
    <section className="flow-focus-section" aria-labelledby={heading}>
      <h3 id={heading}>{text(lang, "inspector.example")}</h3>
      {example === undefined ? (
        <p className="flow-focus-hint">{text(lang, "inspector.noExample")}</p>
      ) : (
        <>
          <p>{example.title}</p>
          {example.input !== undefined && Object.keys(example.input).length > 0 && (
            <Rows caption={text(lang, "inspector.exampleIn")} values={example.input} label={props.inputLabel} />
          )}
          {example.output !== undefined && Object.keys(example.output).length > 0 && (
            <Rows caption={text(lang, "inspector.exampleOut")} values={example.output} label={props.outputLabel} />
          )}
        </>
      )}
      {testData !== undefined && (
        <div className={classes.field}>
          <label htmlFor={`${id}-test-data`}>{text(lang, "testData.label")}</label>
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
          <p id={`${id}-test-data-help`}>{text(lang, "testData.help")}</p>
          {testData.wrong && <p className={classes.fieldError}>{text(lang, "editor.jsonInvalid")}</p>}
        </div>
      )}
    </section>
  );
}
