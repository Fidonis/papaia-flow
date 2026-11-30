import { useEffect, useRef, useState, type FormEvent, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { text, type TextKey } from "./i18n";
import { classOf } from "./Confirm";
import { Dialog, ErrorBlock } from "./kit";
import { ChangeList, Compare } from "./Review";
import "./submit.css";
import { NOTE_MAX, PERSON, type Preview, type SubmitApi, type Submitted } from "./submitApi";
import { reasonText, riskText, shownSlots } from "./submitText";

// The dialog "Zur Prüfung einreichen" (FL-06, FLO-07-A1, FL-36, E-18), one
// for the editor and the library. It shows what flow-api computed for the
// submission: the changes in plain words and as a text compare, the risk
// level with its reasons and the approval slots in the order of the release.
// A workflow that writes, sends or deletes asks for the deputy, filled with
// the stored one. Confirming sends the definition, the change note and the
// deputy; a refusal stays in the dialog in plain text with nothing lost and
// nothing retried. The dialog is the kit's: the focus starts on "Abbrechen"
// and goes back to the action that opened it.

export interface SubmitDialogProps {
  readonly lang: Language;
  readonly csrf: string;
  readonly name: string;
  readonly definition: string;
  readonly preview: Preview;
  readonly api: SubmitApi;
  readonly onDone: (submitted: Extract<Submitted, { kind: "ok" }>) => void;
  readonly onCancel: () => void;
}

export function SubmitDialog({ lang, csrf, name, definition, preview, api, onDone, onCancel }: SubmitDialogProps): ReactElement {
  const [deputy, setDeputy] = useState(preview.deputy ?? "");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [deputyProblem, setDeputyProblem] = useState(false);
  const [refusal, setRefusal] = useState<Extract<Submitted, { kind: "refused" }> | null>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  const deputyField = useRef<HTMLInputElement>(null);
  useEffect(() => {
    cancel.current?.focus();
  }, []);

  const confirm = (event: FormEvent) => {
    event.preventDefault();
    if (busy) {
      return;
    }
    if (preview.deputyRequired && !PERSON.test(deputy.trim())) {
      setDeputyProblem(true);
      deputyField.current?.focus();
      return;
    }
    setDeputyProblem(false);
    setBusy(true);
    void api
      .submit({ definition, changeNote: note, deputy: preview.deputyRequired ? deputy.trim() : null }, csrf, lang)
      .then((answer) => {
        setBusy(false);
        if (answer.kind === "ok") {
          onDone(answer);
        } else {
          setRefusal(answer);
        }
      });
  };

  const slots = shownSlots(preview);
  return (
    <Dialog labelledBy="submit-title" onCancel={onCancel} attributes={{ "data-action-class": classOf("release.submit") }}>
      <h2 id="submit-title">{text(lang, "submit.title", { name })}</h2>
      <form className="flow-submit" onSubmit={confirm} noValidate aria-labelledby="submit-title">
        <h3>{text(lang, "review.changes")}</h3>
        {preview.changes === null || preview.lines === null ? (
          <p>{text(lang, "submit.noCompare")}</p>
        ) : (
          <>
            <ChangeList lang={lang} changes={preview.changes} />
            <Compare lang={lang} lines={preview.lines} cut={preview.cut} />
          </>
        )}
        {preview.level !== null && <h3>{text(lang, "submit.level", { level: preview.level })}</h3>}
        <p>{text(lang, "submit.levelReasons")}</p>
        {preview.reasons.length === 0 ? (
          <p>{text(lang, "submit.noLevelReasons")}</p>
        ) : (
          <ul aria-label={text(lang, "submit.levelReasons")}>
            {preview.reasons.map((r) => (
              <li key={r}>{riskText(lang, r)}</li>
            ))}
          </ul>
        )}
        <h3>{text(lang, "submit.slots")}</h3>
        <p>{text(lang, "submit.slotsLead")}</p>
        <ol aria-label={text(lang, "submit.slots")}>
          {slots.map((s) => (
            <li key={s}>{text(lang, `slot.${s}` as TextKey)}</li>
          ))}
        </ol>
        {preview.deputyRequired && (
          <div className={classes.field}>
            <label htmlFor="submit-deputy">{text(lang, "submit.deputy")}</label>
            <p id="submit-deputy-hint">{text(lang, "submit.deputyHint")}</p>
            <input
              id="submit-deputy"
              ref={deputyField}
              required
              maxLength={255}
              autoComplete="off"
              value={deputy}
              aria-invalid={deputyProblem ? true : undefined}
              aria-describedby={deputyProblem ? "submit-deputy-hint submit-deputy-problem" : "submit-deputy-hint"}
              onChange={(e) => setDeputy(e.target.value)}
            />
            {deputyProblem && (
              <p id="submit-deputy-problem" className={classes.fieldError}>
                {text(lang, "submit.deputyProblem")}
              </p>
            )}
          </div>
        )}
        <div className={classes.field}>
          <label htmlFor="submit-note">{text(lang, "submit.note")}</label>
          <textarea id="submit-note" rows={3} maxLength={NOTE_MAX} value={note} onChange={(e) => setNote(e.target.value)} />
        </div>
        {refusal !== null && (
          <ErrorBlock
            lang={lang}
            parts={{
              what: refusal.title === "" ? text(lang, refusal.status === 0 ? "unreachable.text" : "submit.refused") : refusal.title,
              consequence: text(lang, "consequence.notChanged"),
              todo: text(lang, "submit.keep"),
              reference: refusal.code,
            }}
          />
        )}
        <div className={classes.dialogActions}>
          <button ref={cancel} type="button" className={classes.btn} data-pk-variant="secondary" onClick={onCancel}>
            {text(lang, "confirm.cancel")}
          </button>
          <button type="submit" className={classes.btn} data-pk-variant="primary" disabled={busy}>
            {text(lang, "submit.confirm")}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
