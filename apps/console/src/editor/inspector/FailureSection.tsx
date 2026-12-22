// "Wenn etwas schiefgeht" in the focus view (ADR 0213): what happens when the
// step fails, its time limit, repeated attempts and the key against a double
// effect. Closed it says in one line what holds. What it offers follows the
// block's effect and repeatability (rules.ts); a stored value is always shown.

import { useEffect, useId, useState, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { text } from "../../i18n";
import { Duration, expertProblems, type ExpertDraft } from "../ExpertFields";
import type { FailureRule } from "./rules";

/** The line of the closed section, e.g. "Ablauf hält an · ein Versuch · kein eigenes Zeitlimit". */
export function failureSummary(lang: Language, draft: ExpertDraft): string {
  const onError = text(lang, draft.onError === "continue" ? "expert.onErrorContinue" : "expert.onErrorFail");
  const attempts = draft.attempts.trim();
  const tries = attempts === "" || attempts === "1" ? text(lang, "inspector.oneAttempt") : text(lang, "inspector.attempts", { n: attempts });
  const amount = draft.timeout.amount.trim();
  const limit = amount === "" ? text(lang, "inspector.noTimeout") : text(lang, "inspector.timeout", { amount, unit: text(lang, `expert.unit.${draft.timeout.unit}`) });
  return [onError, tries, limit].join(" · ");
}

export function FailureSection(props: {
  readonly lang: Language;
  readonly id: string;
  readonly draft: ExpertDraft;
  readonly rule: FailureRule;
  readonly checked: boolean;
  /** The step is guarded: its error path takes over a failure. */
  readonly guarded?: boolean | undefined;
  /** Opened from outside, e.g. for a finding in one of its fields. */
  readonly open?: boolean;
  /** Counts the requests to go to one of its settings. */
  readonly seq?: number | undefined;
  readonly onChange: (draft: ExpertDraft) => void;
}): ReactElement | null {
  const { lang, draft, rule } = props;
  const id = `${props.id}-x`;
  const heading = useId();
  const problems = props.checked ? expertProblems(draft) : {};
  const stored = {
    retry: draft.attempts.trim() !== "",
    key: draft.key.trim() !== "",
    any: draft.onError !== "" || draft.timeout.amount.trim() !== "" || draft.attempts.trim() !== "" || draft.key.trim() !== "",
  };
  const [open, setOpen] = useState(props.open === true || stored.any);
  // "Zum Feld" for one of its settings opens the section again.
  useEffect(() => {
    if (props.open === true) {
      setOpen(true);
    }
  }, [props.open, props.seq]);
  if (!rule.section && !stored.any) {
    return null;
  }
  const shown = open || Object.keys(problems).some((k) => k !== "when");
  const error = (name: string): string | null => (problems[name] === undefined ? null : text(lang, problems[name] as "expert.wholeNumber"));
  const set = (change: Partial<ExpertDraft>) => props.onChange({ ...draft, ...change });
  const retrying = draft.attempts.trim() !== "";
  return (
    <section className="flow-focus-section" aria-labelledby={heading}>
      <h3 id={heading} className="flow-focus-section-head">
        <button type="button" className="flow-focus-toggle" aria-expanded={shown} aria-controls={`${id}-failure`} onClick={() => setOpen(!shown)}>
          {text(lang, "inspector.failure")}
        </button>
      </h3>
      <p className="flow-focus-summary">{failureSummary(lang, draft)}</p>
      <div id={`${id}-failure`} className="flow-expert" hidden={!shown}>
        {props.guarded === true && <p>{text(lang, "inspector.guardedTakesOver")}</p>}
        <div className={classes.field}>
          <label htmlFor={`${id}-on-error`}>{text(lang, "expert.onError")}</label>
          <select id={`${id}-on-error`} value={draft.onError} onChange={(e) => set({ onError: e.target.value as ExpertDraft["onError"] })}>
            <option value="">{text(lang, "expert.onErrorDefault")}</option>
            <option value="fail">{text(lang, "expert.onErrorFail")}</option>
            <option value="continue">{text(lang, "expert.onErrorContinue")}</option>
          </select>
        </div>

        <Duration
          lang={lang}
          id={`${id}-timeout`}
          label={text(lang, "expert.timeout")}
          help={text(lang, "expert.timeoutHelp")}
          value={draft.timeout}
          error={error("timeout")}
          onChange={(timeout) => set({ timeout })}
        />

        {rule.retry || stored.retry ? (
          <fieldset className="flow-expert-group">
            <legend>{text(lang, "expert.retry")}</legend>
            <div className={classes.field}>
              <label htmlFor={`${id}-attempts`}>{text(lang, "expert.attempts")}</label>
              <input
                id={`${id}-attempts`}
                type="text"
                inputMode="numeric"
                maxLength={3}
                value={draft.attempts}
                aria-describedby={`${id}-attempts-help`}
                onChange={(e) => set({ attempts: e.target.value })}
              />
              <p id={`${id}-attempts-help`}>{text(lang, "expert.attemptsHelp")}</p>
              {error("attempts") !== null && <p className={classes.fieldError}>{error("attempts")}</p>}
            </div>
            {retrying && (
              <>
                <div className={classes.field}>
                  <label htmlFor={`${id}-backoff`}>{text(lang, "expert.backoff")}</label>
                  <select id={`${id}-backoff`} value={draft.backoff} onChange={(e) => set({ backoff: e.target.value as ExpertDraft["backoff"] })}>
                    <option value="">{text(lang, "expert.backoffDefault")}</option>
                    <option value="fixed">{text(lang, "expert.backoffFixed")}</option>
                    <option value="exponential">{text(lang, "expert.backoffGrowing")}</option>
                  </select>
                </div>
                <Duration
                  lang={lang}
                  id={`${id}-initial`}
                  label={text(lang, "expert.initial")}
                  help={text(lang, "expert.initialHelp")}
                  value={draft.initial}
                  error={error("initial")}
                  onChange={(initial) => set({ initial })}
                />
                <Duration
                  lang={lang}
                  id={`${id}-max`}
                  label={text(lang, "expert.maxInterval")}
                  help={text(lang, "expert.maxIntervalHelp")}
                  value={draft.maxInterval}
                  error={error("maxInterval")}
                  onChange={(maxInterval) => set({ maxInterval })}
                />
              </>
            )}
          </fieldset>
        ) : (
          <p className="flow-focus-hint">{text(lang, "inspector.noRetry")}</p>
        )}

        {(rule.key || stored.key) && (
          <div className={classes.field}>
            <label htmlFor={`${id}-key`}>{text(lang, "expert.key")}</label>
            <input id={`${id}-key`} type="text" maxLength={500} value={draft.key} aria-describedby={`${id}-key-help`} onChange={(e) => set({ key: e.target.value })} />
            <p id={`${id}-key-help`}>{text(lang, "expert.keyHelp")}</p>
          </div>
        )}
      </div>
    </section>
  );
}
