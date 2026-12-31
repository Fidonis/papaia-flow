import { useEffect, useState, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { text } from "./i18n";
import { validationMessage } from "./i18n/validation";
import { Alert, Message } from "./kit";
import { SubmitDialog } from "./SubmitDialogLazy";
import { reasonText, rejectedLine, waitingLine } from "./submitText";
import { canJump, requestJump } from "./editor/jump";
import type { Latest, Preview, Reason, SubmitApi } from "./submitApi";

// The actions of a draft in the editor (FL-06, FLO-07-A1, FLO-07-A5):
// "Testen" and the primary action "Zur Prüfung einreichen", which reads
// "Neu einreichen" after a rejection while the band "Abgelehnt von … am …"
// stays. Unsaved changes are saved first. When flow-api says the draft may
// not be submitted the action stays focusable but disabled (aria-disabled)
// and names the reason beside it and as its description. The waiting status
// is announced in a live region. The editor shows all of it at the end of
// its toolbar, the reason beside the action; a band takes a line of its own.

export interface EditorSubmitProps {
  readonly lang: Language;
  readonly csrf: string;
  readonly workflow: string;
  readonly api: SubmitApi;
  /** The definition as the editor holds it now. */
  readonly current: () => string;
  /** Saves what is pending; true when the stored draft is the current one. */
  readonly prepare: () => Promise<boolean>;
  /** Counts the saves; every save asks flow-api again. */
  readonly saves: number;
  /** What a sentence about the place of a finding can name: the step, its field and its kind. */
  readonly at: (path: string) => Readonly<Record<string, string>>;
  /** A reason the editor already knows (open problems of the draft). */
  readonly blocked: Reason | null;
}

const REASON_ID = "submit-reason";

export function EditorSubmit({ lang, csrf, workflow, api, current, prepare, saves, at, blocked }: EditorSubmitProps): ReactElement {
  const [preview, setPreview] = useState<Preview | null | undefined>(undefined);
  const [latest, setLatest] = useState<Latest | null>(null);
  const [asking, setAsking] = useState<{ readonly definition: string; readonly preview: Preview } | null>(null);
  const [busy, setBusy] = useState(false);
  // Whether the person asked why the submission waits (a press of the waiting button).
  const [told, setTold] = useState(false);
  const [unreachable, setUnreachable] = useState(false);
  // The reasons of the release check open on demand beside the action (feedback 2026-12-29).
  const [whyOpen, setWhyOpen] = useState(false);

  useEffect(() => {
    let live = true;
    if (saves > 0) {
      void api.preview(current(), csrf).then((found) => {
        if (live) {
          setPreview(found);
        }
      });
    }
    return () => {
      live = false;
    };
    // `current` changes with every render; the saves decide when to ask again.
  }, [api, csrf, saves]);
  useEffect(() => {
    let live = true;
    void api.latest(workflow).then((found) => {
      if (live) {
        setLatest(found);
      }
    });
    return () => {
      live = false;
    };
  }, [api, workflow]);

  const reason: Reason | null =
    saves === 0
      ? "definition_invalid"
      : (blocked ??
        (preview !== undefined && preview !== null && !preview.allowed && preview.reason !== "deputy_missing" ? preview.reason : null));
  const refused = reason === "definition_invalid" && blocked === null && preview !== undefined && preview !== null ? preview.refused : [];
  // Shown once after "Einreichen": the person sees at a glance that it went through.
  const [justDone, setJustDone] = useState(false);
  const rejected = latest !== null && latest.state === "rejected";
  const waiting = latest !== null && latest.state === "submitted";
  // Reviewed, not yet active: the editor says so and links the activation (round 2, no. 10).
  const approved = latest !== null && latest.state === "approved";

  const open = async () => {
    if (reason !== null) {
      // A press of the waiting button says why it waits (in the editor's head it is folded away).
      setTold((t) => !t);
      return;
    }
    if (busy) {
      return;
    }
    setBusy(true);
    setUnreachable(false);
    const saved = await prepare();
    if (!saved) {
      setBusy(false);
      return;
    }
    const definition = current();
    const found = await api.preview(definition, csrf);
    setBusy(false);
    setPreview(found);
    if (found === null) {
      setUnreachable(true);
    } else if (found.allowed || found.reason === "deputy_missing") {
      setAsking({ definition, preview: found });
    }
  };

  return (
    <div className="flow-editor-submit">
      {justDone && waiting && (
        <div className="flow-editor-submit-band">
          <Alert tone="success">
            <Message>{text(lang, "submit.done", { status: waitingLine(lang, latest) })}</Message>
          </Alert>
        </div>
      )}
      {approved && (
        <div className="flow-editor-submit-band">
          <Alert tone="info">
            <Message>
              {text(lang, "submit.approvedNotActive")} <a href={`/tasks/releases/${String(latest.id)}`}>{text(lang, "submit.toActivate")}</a>
            </Message>
          </Alert>
        </div>
      )}
      {rejected && (
        <div className="flow-editor-submit-band">
          <Alert tone="warning">
            <Message>
              {rejectedLine(lang, latest)}
              {latest.rejectReason !== null && latest.rejectReason !== "" && ` ${text(lang, "review.reason")} ${latest.rejectReason}`}
            </Message>
          </Alert>
        </div>
      )}
      <div className={classes.formActions}>
        <button
          type="button"
          className={classes.btn}
          data-pk-variant="primary"
          aria-disabled={reason !== null || busy ? true : undefined}
          aria-describedby={reason !== null ? REASON_ID : undefined}
          title={reason !== null && refused.length === 0 ? reasonText(lang, reason) : undefined}
          onClick={() => void open()}
        >
          {text(lang, rejected ? "submit.again" : "submit.action")}
        </button>
      </div>
      {reason !== null && refused.length === 0 && (
        <p id={REASON_ID} className="flow-editor-submit-reason" data-told={told ? "" : undefined}>
          {reasonText(lang, reason)}
        </p>
      )}
      {/* The release check refused a draft the editor finds in order: its own reasons, not "see Probleme".
          One short button beside the action; the list opens below it and stays its description. */}
      {reason !== null && refused.length > 0 && (
        <div className="flow-editor-submit-why">
          <button
            type="button"
            className={classes.btn}
            data-pk-variant="ghost"
            aria-expanded={whyOpen}
            aria-controls={REASON_ID}
            onClick={() => setWhyOpen(!whyOpen)}
          >
            {text(lang, refused.length === 1 ? "submit.why.missingOne" : "submit.why.missingMany", { n: String(refused.length) })}
          </button>
          <div id={REASON_ID} className="flow-editor-submit-why-list" hidden={!whyOpen}>
            <p>{text(lang, "submit.why.releaseCheck")}</p>
            <ul>
              {refused.map((r, i) => (
                <li key={`${i}:${r.code}`}>
                  {validationMessage(lang, r.code, at(r.path)).what}
                  {/* The way to the field that fixes it (feedback 2026-12-30); the list closes so it covers nothing. */}
                  {canJump(r) && (
                    <>
                      {" "}
                      <button
                        type="button"
                        className={`${classes.btn} flow-editor-submit-jump`}
                        data-pk-variant="ghost"
                        onClick={(event) => {
                          setWhyOpen(false);
                          requestJump(event.currentTarget, r);
                        }}
                      >
                        {text(lang, "submit.why.fix")}
                      </button>
                    </>
                  )}
                </li>
              ))}
            </ul>
          </div>
        </div>
      )}
      {unreachable && (
        <div className="flow-editor-submit-band">
          <Alert tone="error">
            <Message>{text(lang, "unreachable.text")}</Message>
          </Alert>
        </div>
      )}
      <p role="status" aria-live="polite">
        {/* Right after submitting the confirmation above says it; one live region, not two. */}
        {waiting && !justDone ? waitingLine(lang, latest) : busy ? text(lang, "submit.preparing") : ""}
      </p>
      {/* The author follows the review there and starts the test-set run of a model step (issue 262). */}
      {waiting && (
        <p>
          <a href={`/tasks/releases/${String(latest.id)}`}>{text(lang, "submit.toReview")}</a>
        </p>
      )}
      {asking !== null && (
        <SubmitDialog
          lang={lang}
          csrf={csrf}
          name={workflow}
          definition={asking.definition}
          preview={asking.preview}
          api={api}
          onCancel={() => setAsking(null)}
          onDone={(done) => {
            setAsking(null);
            setJustDone(true);
            setLatest({ id: done.id, state: done.state, createdAt: done.createdAt, slots: done.slots, rejectedBy: null, rejectedAt: null, rejectReason: null });
            setPreview({ ...asking.preview, allowed: false, reason: "already_in_review" });
          }}
        />
      )}
    </div>
  );
}
