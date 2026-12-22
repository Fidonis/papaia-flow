// "Das liefert dieser Schritt" in the focus view (ADR 0213, #96): each output
// with its example and the later steps that read it; a block that only steers
// the run says so instead.

import { useId, type ReactElement } from "react";
import type { Language } from "@papaia/kit";
import { text } from "../../i18n";
import type { Output } from "../form";

export function OutputsSection(props: {
  readonly lang: Language;
  readonly outputs: readonly Output[];
  /** The block steers the run and passes on no values of its own. */
  readonly steers: boolean;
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
            {outputs.map((o) => (
              <li key={o.reference} className="flow-editor-output">
                <span className="flow-editor-output-name">{o.sample === "" ? o.label : text(lang, "editor.picker.item", { label: o.label, sample: o.sample })}</span>
                {o.help !== "" && <span className="flow-editor-output-help">{o.help}</span>}
                <span className="flow-editor-output-use">
                  {o.usedIn.length === 0 ? text(lang, "editor.unused") : text(lang, "editor.usedIn", { steps: o.usedIn.map((s) => text(lang, "branch.quoted", { value: s })).join(", ") })}
                </span>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
