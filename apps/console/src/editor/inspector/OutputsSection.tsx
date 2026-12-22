// "Das liefert dieser Schritt" in the focus view (ADR 0213, #96): each output
// with its example and the later steps that read it; a block that only steers
// the run says so instead.

import { useId, type ReactElement } from "react";
import type { Language } from "@papaia/kit";
import { text } from "../../i18n";
import type { Output } from "../form";
import { exampleValue } from "./ExampleSection";

// A placeholder of a list or record says nothing to a person.
const SHAPES: ReadonlySet<string> = new Set(["{…}", "[…]", ""]);

/** The example of an output as a person reads it: the block's example, else its own sample; "" for none. */
export function outputSample(output: Output, example: Readonly<Record<string, unknown>> | undefined, lang: Language): string {
  const name = /\.([A-Za-z0-9_]+)\}$/.exec(output.reference)?.[1] ?? "";
  if (example !== undefined && name !== "" && name in example) {
    return exampleValue(example[name], { lang }, name);
  }
  return SHAPES.has(output.sample) ? "" : exampleValue(output.sample, { lang }, name);
}

export function OutputsSection(props: {
  readonly lang: Language;
  readonly outputs: readonly Output[];
  /** The block steers the run and passes on no values of its own. */
  readonly steers: boolean;
  /** The output of the block's example, by name. */
  readonly example?: Readonly<Record<string, unknown>> | undefined;
}): ReactElement | null {
  const { lang, outputs } = props;
  const heading = useId();
  if (outputs.length === 0 && !props.steers) {
    return null;
  }
  return (
    <section className="flow-focus-section flow-editor-outputs" aria-labelledby={heading}>
      <h3 id={heading}>{text(lang, "inspector.outputs")}</h3>
      {outputs.length === 0 ? (
        <p>{text(lang, "inspector.steers")}</p>
      ) : (
        <>
          <p>{text(lang, "editor.outputsHelp")}</p>
          <ul>
            {outputs.map((o) => {
              const sample = outputSample(o, props.example, lang);
              return (
              <li key={o.reference} className="flow-editor-output">
                <span className="flow-editor-output-name">{sample === "" ? o.label : text(lang, "editor.picker.item", { label: o.label, sample })}</span>
                {o.help !== "" && <span className="flow-editor-output-help">{o.help}</span>}
                <span className="flow-editor-output-use">
                  {o.usedIn.length === 0 ? text(lang, "editor.unused") : text(lang, "editor.usedIn", { steps: o.usedIn.map((s) => text(lang, "branch.quoted", { value: s })).join(", ") })}
                </span>
              </li>
              );
            })}
          </ul>
        </>
      )}
    </section>
  );
}
