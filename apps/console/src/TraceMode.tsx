// "Telemetrie" on the page "Einstellungen" and on the page of a workflow
// (ADR 0240): off, or measurements without content. flow-api decides who may
// change it; without a collector of traces the card stays away.
import { useEffect, useState, type FormEvent } from "react";
import { classes, type Language } from "@papaia/kit";
import type { Fetch } from "./api";
import { text } from "./i18n";
import { Alert, Card, HelpLabel, Message } from "./kit";
import { saveTraceMode, TRACE_MODES, traceMode, type Mode, type TraceMode } from "./traceModeApi";

export interface TraceModeProps {
  readonly lang: Language;
  /** The session's CSRF token; without it the card only shows. */
  readonly csrf?: string | undefined;
  /** The workflow it is for; the installation without one. */
  readonly workflow?: string;
  readonly fetcher?: Fetch | undefined;
  readonly read?: typeof traceMode;
  readonly save?: typeof saveTraceMode;
  /** The mode was changed: it ends debug and decides whether there can be one. */
  readonly changed?: () => void;
}

export function TraceModeCard({ lang, csrf = "", workflow, fetcher, read = traceMode, save = saveTraceMode, changed }: TraceModeProps) {
  const [stored, setStored] = useState<TraceMode | null>(null);
  const [chosen, setChosen] = useState<Mode>("quality");
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<"saved" | { readonly failed: string } | null>(null);
  useEffect(() => {
    let live = true;
    void read(lang, workflow, fetcher).then((found) => {
      if (live && found !== null) {
        setStored(found);
        setChosen(found.mode);
      }
    });
    return () => {
      live = false;
    };
  }, [lang, workflow, fetcher, read]);
  if (stored === null) {
    return null;
  }
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setDone(null);
    const answer = await save(chosen, csrf, lang, workflow, fetcher);
    setBusy(false);
    if (answer.ok) {
      setStored(answer.value);
      setChosen(answer.value.mode);
      setDone("saved");
      changed?.();
    } else {
      setDone({ failed: answer.text || text(lang, "traces.failed") });
    }
  };
  const id = "trace-mode";
  return (
    <Card title={text(lang, "traces.title")} id="settings-traces">
      {stored.installationOff && <p>{text(lang, "traces.installationOff")}</p>}
      {stored.openDeletions > 0 && <p>{text(lang, "traces.openDeletions", { count: String(stored.openDeletions) })}</p>}
      {csrf === "" || !stored.mayChange ? (
        <p>{text(lang, `traces.mode.${stored.mode}`)}</p>
      ) : (
        <form onSubmit={(e) => void submit(e)}>
          <div className={classes.field}>
            <HelpLabel
              lang={lang}
              htmlFor={id}
              label={text(lang, "traces.mode")}
              help={
                <>
                  <p>{text(lang, "traces.about.quality")}</p>
                  <p>{text(lang, "traces.about.off")}</p>
                </>
              }
            />
            <select id={id} aria-describedby={`${id}-help`} value={chosen} disabled={busy} onChange={(e) => setChosen(e.target.value as Mode)}>
              {TRACE_MODES.map((mode) => (
                <option key={mode} value={mode}>
                  {text(lang, `traces.mode.${mode}`)}
                </option>
              ))}
            </select>
          </div>
          <div className={classes.formActions}>
            <button type="submit" className={classes.btn} data-pk-variant="secondary" disabled={busy || chosen === stored.mode}>
              {text(lang, "traces.save")}
            </button>
          </div>
        </form>
      )}
      {/* Always there, so a screen reader reads the text when it comes. */}
      <p role="status">{busy && chosen === "off" && text(lang, "traces.saving")}</p>
      {done !== null && (
        <Alert tone={done === "saved" ? "success" : "error"}>
          <Message>{done === "saved" ? text(lang, "traces.saved") : done.failed}</Message>
        </Alert>
      )}
    </Card>
  );
}
