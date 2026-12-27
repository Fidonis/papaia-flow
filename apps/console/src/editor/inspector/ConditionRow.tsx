// The condition of a step or trigger in the focus view (ADR 0213): hidden
// where it means nothing, a closed row where it is optional, open with its
// sentence when the step has one. A stored condition is never hidden.

import { useState, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { text } from "../../i18n";
import { conditionWords, type SubjectLabel } from "../lanes";
import { ConditionFields, whenValue, type When } from "../ExpertFields";
import type { Source } from "../form";
import type { ConditionRule } from "./rules";

export function ConditionRow(props: {
  readonly lang: Language;
  readonly id: string;
  readonly rule: ConditionRule;
  /** The condition of a trigger ("Nur starten, wenn …") or of a step ("Nur ausführen, wenn …"). */
  readonly trigger: boolean;
  readonly when: When;
  readonly sources: readonly Source[];
  readonly error: string | null;
  /** The name of the case the step lies in, for the note that it already runs only there. */
  readonly caseName?: string | undefined;
  readonly subjectLabel?: SubjectLabel | undefined;
  readonly onChange: (when: When) => void;
}): ReactElement | null {
  const { lang, id, rule, when, trigger } = props;
  const [opened, setOpened] = useState(false);
  const has = when.mode !== "off";
  if (rule.show === "hidden" && !has) {
    return null;
  }
  const legend = text(lang, trigger ? "editor.startWhen" : "inspector.whenLegend");
  const modes = trigger
    ? { question: text(lang, "editor.startMode"), off: text(lang, "editor.startAlways"), form: text(lang, "expert.whenCondition"), text: text(lang, "expert.whenText") }
    : undefined;
  if (!has && !opened) {
    return (
      <div className="flow-focus-row">
        <button
          type="button"
          id={`${id}-open`}
          className={`${classes.btn} flow-focus-row-button`}
          data-pk-variant="ghost"
          aria-expanded="false"
          onClick={() => {
            setOpened(true);
            props.onChange({ ...when, mode: "form" });
          }}
        >
          {text(lang, trigger ? "inspector.whenOpenTrigger" : "inspector.whenOpen")}
        </button>
      </div>
    );
  }
  const stored = whenValue(when);
  const sentence = when.mode === "form" && stored !== undefined ? conditionWords(lang, stored, props.subjectLabel) : null;
  return (
    <div className="flow-focus-condition">
      {sentence !== null && (
        <p className="flow-focus-sentence">{text(lang, trigger ? "inspector.startsOnlyIf" : "inspector.runsOnlyIf", { condition: sentence })}</p>
      )}
      {rule.inCase === true && props.caseName !== undefined && <p>{text(lang, "inspector.inCase", { lane: props.caseName })}</p>}
      <ConditionFields lang={lang} id={id} legend={legend} when={when} sources={props.sources} error={props.error} {...(modes === undefined ? {} : { modes })} onChange={props.onChange} />
      {!trigger && <p className="flow-focus-hint">{text(lang, "inspector.whenOrBranch")}</p>}
    </div>
  );
}
