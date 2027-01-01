// "Debug" on the page of a workflow (ADR 0241): ask for it with a reason,
// release it, end it. flow-api decides who may do what; the card stays away for
// everybody else and while the installation cannot have debug.
import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { classes, type Language } from "@papaia/kit";
import type { Fetch } from "./api";
import { text } from "./i18n";
import { formatWhen } from "./labels";
import { Alert, Card, Dl, Help, Message } from "./kit";
import { changeTraceDebug, traceDebug, type DebugAction, type DebugRequest, type TraceDebug } from "./traceDebugApi";

const REASON_MAX = 500;

export interface TraceDebugProps {
  readonly lang: Language;
  readonly csrf: string;
  readonly workflow: string;
  /** In place of the card when there is none for this person. */
  readonly missing?: ReactNode;
  readonly fetcher?: Fetch | undefined;
}

function state(lang: Language, latest: DebugRequest): string {
  if (latest.state === "active") {
    return text(lang, "debug.until", { when: formatWhen(lang, latest.expiresAt ?? "") });
  }
  return latest.ended === null ? text(lang, "debug.state.open") : text(lang, `debug.state.${latest.ended}`);
}

function Latest({ lang, latest, version }: { readonly lang: Language; readonly latest: DebugRequest; readonly version: string | null }) {
  const nobody = text(lang, "debug.erased");
  const by = (name: string | null, when: string) => `${name ?? nobody}, ${formatWhen(lang, when)}`;
  const rows: (readonly [string, string])[] = [[text(lang, "debug.state"), state(lang, latest)]];
  if (latest.reason !== null) {
    rows.push([text(lang, "debug.reason"), latest.reason]);
  }
  rows.push([text(lang, "debug.requestedBy"), by(latest.requestedBy, latest.requestedAt)]);
  if (latest.approvedAt !== null) {
    const who = by(latest.approvedBy, latest.approvedAt);
    rows.push([text(lang, "debug.approvedBy"), latest.selfApproved ? text(lang, "debug.selfApproved", { who }) : who]);
  }
  if (latest.state === "active" && version !== null && version !== latest.approvedVersion) {
    rows.push([text(lang, "debug.version"), text(lang, "debug.versionGoesOn", { now: version, then: latest.approvedVersion ?? "–" })]);
  }
  return <Dl items={rows} />;
}

export function TraceDebugCard({ lang, csrf, workflow, fetcher, missing = null }: TraceDebugProps) {
  // undefined: not known yet.
  const [debug, setDebug] = useState<TraceDebug | null | undefined>(undefined);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  // Ending waits until nothing can be sent any more.
  const [waiting, setWaiting] = useState(false);
  const load = useCallback(() => traceDebug(lang, workflow, fetcher), [lang, workflow, fetcher]);
  useEffect(() => {
    let live = true;
    void load().then((found) => {
      if (live) {
        setDebug(found);
      }
    });
    return () => {
      live = false;
    };
  }, [load]);
  if (debug === undefined) {
    return null;
  }
  if (debug === null) {
    return missing;
  }
  const { latest } = debug;
  const pending = latest?.state === "open" || latest?.state === "active" ? latest : null;
  const send = async (action: DebugAction) => {
    setBusy(true);
    setFailed(null);
    setWaiting(action.kind === "end");
    const answer = await changeTraceDebug(action, csrf, lang, workflow, fetcher);
    if (answer.ok) {
      setReason("");
    } else {
      setFailed(answer.text || text(lang, "debug.failed"));
    }
    // Also after a refusal: somebody else may have decided meanwhile.
    setDebug((await load()) ?? debug);
    setWaiting(false);
    setBusy(false);
  };
  const ask = (event: FormEvent) => {
    event.preventDefault();
    void send({ kind: "request", reason: reason.trim() });
  };
  const ending = pending?.state === "active" ? "debug.end" : debug.mayApprove ? "debug.decline" : "debug.withdraw";
  return (
    <Card
      title={text(lang, "debug.title")}
      id="workflow-debug"
      action={
        <Help lang={lang} id="workflow-debug-about" about={text(lang, "debug.title")}>
          <p>{text(lang, "debug.about")}</p>
          <p>{text(lang, debug.fourEyes ? "debug.about.two" : "debug.about.one")}</p>
          <p>{text(lang, "debug.about.content")}</p>
          <p>{text(lang, "debug.about.measurements")}</p>
        </Help>
      }
    >
      {latest !== null && <Latest lang={lang} latest={latest} version={debug.version} />}
      {!debug.available && <p>{text(lang, "debug.off")}</p>}
      <p role="status">{waiting && text(lang, "debug.ending")}</p>
      {failed !== null && (
        <Alert tone="error">
          <Message>{failed}</Message>
        </Alert>
      )}
      {pending !== null ? (
        <div className={classes.formActions}>
          {pending.state === "open" && debug.mayApprove && (
            <button type="button" className={classes.btn} data-pk-variant="primary" disabled={busy || !debug.available} onClick={() => void send({ kind: "approve", id: pending.id })}>
              {text(lang, "debug.approve")}
            </button>
          )}
          <button type="button" className={classes.btn} data-pk-variant="secondary" disabled={busy} onClick={() => void send({ kind: "end", id: pending.id, released: pending.state === "active" })}>
            {text(lang, ending)}
          </button>
        </div>
      ) : debug.mayRequest && debug.available ? (
        <form onSubmit={ask}>
          <div className={classes.field}>
            <label htmlFor="workflow-debug-reason">{text(lang, "debug.reason")}</label>
            <textarea id="workflow-debug-reason" aria-describedby="workflow-debug-hint" rows={2} maxLength={REASON_MAX} value={reason} onChange={(e) => setReason(e.target.value)} />
            <p id="workflow-debug-hint">{text(lang, "debug.reasonHint")}</p>
          </div>
          <div className={classes.formActions}>
            <button type="submit" className={classes.btn} data-pk-variant="secondary" disabled={busy || reason.trim() === ""}>
              {text(lang, "debug.ask")}
            </button>
          </div>
        </form>
      ) : null}
    </Card>
  );
}
