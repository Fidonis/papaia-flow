// The test run on the canvas (FL-05, FLO-06): the result flow-api gave for the
// draft lies over the editor's own canvas. Each step shows what it did; the
// band below lists the steps in the order they ran and opens one step's input
// and output. "Nachspielen" walks the steps again one after the other, so the
// way the run took can be followed on the canvas. Nothing is run again by
// replaying: it shows the stored answer. Values are shown as text only.

import { useEffect, useId, useRef, useState, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { text, type TextKey } from "../i18n";
import { Badge, type Tone } from "../kit";
import { failure, shown } from "../TestRun";
import type { Trial, TrialStep } from "../releaseApi";
import type { TrialMark, TrialState } from "./Canvas";
import { Icon } from "./Icon";
import { RERUN_KEYS } from "./trialKeys";
import "./testLoop.css";

export interface TrialShown {
  readonly trial: Trial;
  readonly input: Readonly<Record<string, unknown>> | null;
  readonly approval: "approved" | "rejected" | null;
  /** The trial run took the input of a real run (#63); nothing of it is kept as test data. */
  readonly real?: boolean;
  /** The test run still walks; the page follows it live (ADR 0226). */
  readonly running?: boolean;
}

const STATE: Readonly<Record<TrialState, readonly [TextKey, Tone, string]>> = {
  succeeded: ["state.succeeded", "success", "circle-check"],
  // On the canvas the step says what it would have done, not what it did not.
  would_send: ["trial.wouldSendShort", "info", "info"],
  no_sample: ["trial.noSampleShort", "neutral", "clock"],
  failed: ["state.failed", "error", "circle-x"],
  not_reached: ["trial.notReached", "neutral", "clock"],
  waiting: ["trial.waiting", "neutral", "loader"],
};

/** Replay steps one after the other at this pace; at once with reduced motion. */
export const REPLAY_MS = 650;

/** The state's words; an approval names the decision the author chose for the test run. */
function stateLabel(lang: Language, step: TrialStep): string {
  if (step.approval !== null && step.state === "succeeded") {
    return text(lang, step.approval === "approved" ? "trial.approvedGiven" : "trial.rejectedGiven");
  }
  return text(lang, STATE[step.state][0]);
}

/** The id of a step of the result: the last part of a path within a section. */
function idOf(step: string): string {
  return step.split("/").at(-1) ?? step;
}

/**
 * The mark of every step of the result on the canvas. While the replay stands
 * at `replay`, only the steps up to it carry their state; the one at it is the
 * current one. Otherwise the open step (`inspected`) is the current one.
 */
export function trialMarks(lang: Language, trial: Trial, replay: number | null, inspected: string | null): Map<string, TrialMark> {
  const out = new Map<string, TrialMark>();
  trial.steps.forEach((step, index) => {
    if (replay !== null && index > replay) {
      return;
    }
    const id = idOf(step.step);
    // While a step runs it is the current one, unless another one is open.
    const current = replay === null ? inspected === id || (inspected === null && step.state === "waiting") : index === replay;
    out.set(id, { state: step.state, label: stateLabel(lang, step), current });
  });
  if (replay === null) {
    for (const step of trial.notReached) {
      const id = idOf(step);
      out.set(id, { state: "not_reached", label: text(lang, STATE.not_reached[0]), current: inspected === id });
    }
  }
  return out;
}

/** Top-level fields of an object as rows; anything else as one value. */
function Values({ lang, value, label }: { readonly lang: Language; readonly value: unknown; readonly label: string }): ReactElement {
  if (value === null || value === undefined) {
    return <p className="flow-trial-empty">{text(lang, "trial.nothing")}</p>;
  }
  if (typeof value !== "object" || Array.isArray(value)) {
    return <pre className="flow-trial-value">{shown(value)}</pre>;
  }
  const rows = Object.entries(value as Record<string, unknown>);
  if (rows.length === 0) {
    return <p className="flow-trial-empty">{text(lang, "trial.nothing")}</p>;
  }
  return (
    <dl className="flow-trial-values" aria-label={label}>
      {rows.map(([key, item]) => (
        <div key={key}>
          <dt>{key}</dt>
          <dd>
            {typeof item === "boolean" ? (
              text(lang, item ? "trial.yes" : "trial.no")
            ) : typeof item === "string" || typeof item === "number" ? (
              shown(item)
            ) : (
              <pre className="flow-trial-value">{shown(item)}</pre>
            )}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function Detail({
  lang,
  step,
  name,
  endedAt,
  onKeep,
  onEdit,
}: {
  readonly lang: Language;
  readonly step: TrialStep | null;
  readonly name: string;
  /** Keep the step's output as its test data; absent when the draft cannot change. */
  readonly onKeep?: ((output: unknown) => void) | undefined;
  /** The name of the last step the test run reached. */
  readonly endedAt: string | null;
  /** Closes the test run and opens the step's settings. */
  readonly onEdit?: (() => void) | undefined;
}): ReactElement {
  const edit = onEdit === undefined ? null : (
    <button type="button" className={`${classes.btn} flow-trial-edit`} data-pk-variant="secondary" onClick={onEdit}>
      <Icon name="pencil" size="sm" />
      {text(lang, "trial.editStep")}
    </button>
  );
  if (step === null) {
    return (
      <div className="flow-trial-detail">
        <h3>{name}</h3>
        {edit}
        <p>{endedAt === null ? text(lang, "trial.notReachedText") : text(lang, "trial.notReachedAfter", { step: endedAt })}</p>
      </div>
    );
  }
  const [, tone, symbol] = STATE[step.state];
  const label = stateLabel(lang, step);
  return (
    <div className="flow-trial-detail">
      <h3>
        {name} <Badge text={label} tone={tone} symbol={symbol} />
        {step.read && step.state === "succeeded" && <span className="flow-trial-read"> {text(lang, "trial.readLive")}</span>}
        {step.approval !== null && <span className="flow-trial-read"> {text(lang, "trial.approvalGiven")}</span>}
        {step.fixed === true && <span className="flow-trial-read"> {text(lang, "trial.fixed")}</span>}
      </h3>
      {edit}
      {step.state === "failed" && (
        <p className={classes.fieldError} role="alert">
          {failure(lang, step)}
        </p>
      )}
      {step.state === "no_sample" && <p>{text(lang, "trial.noSample")}</p>}
      <div className="flow-trial-io">
        <section aria-label={text(lang, "trial.input")}>
          <h4>{step.state === "would_send" ? text(lang, "trial.wouldSend") : text(lang, "trial.input")}</h4>
          <Values lang={lang} value={step.input} label={text(lang, "trial.input")} />
        </section>
        <section aria-label={text(lang, "trial.output")}>
          <h4>{text(lang, "trial.output")}</h4>
          {step.state === "would_send" || step.state === "no_sample" ? (
            <p className="flow-trial-empty">{text(lang, "trial.nothing")}</p>
          ) : step.state === "waiting" ? (
            <p className="flow-trial-empty flow-trial-pending">
              <Icon name="loader" size="sm" spin /> {text(lang, step.type === "llm@1" ? "trial.pendingModel" : "trial.pending")}
            </p>
          ) : step.withheld === true ? (
            <p className="flow-trial-empty">{text(lang, "trial.withheld")}</p>
          ) : (
            <Values lang={lang} value={step.output} label={text(lang, "trial.output")} />
          )}
          {onKeep !== undefined && step.state === "succeeded" && step.approval === null && step.fixed !== true && !step.read && step.output !== null && (
            <KeepButton lang={lang} onKeep={() => onKeep(step.output)} />
          )}
        </section>
      </div>
    </div>
  );
}

function KeepButton({ lang, onKeep }: { readonly lang: Language; readonly onKeep: () => void }): ReactElement {
  const [kept, setKept] = useState(false);
  return kept ? (
    <p className="flow-trial-read" role="status">
      {text(lang, "trial.kept")}
    </p>
  ) : (
    <button
      type="button"
      className={classes.btn}
      data-pk-variant="secondary"
      onClick={() => {
        onKeep();
        setKept(true);
      }}
    >
      {text(lang, "trial.keep")}
    </button>
  );
}

/** Whole seconds since the step `key` began to run here; 0 for none. */
function useSince(key: string | null): number {
  const [start, setStart] = useState<{ key: string | null; at: number }>({ key, at: Date.now() });
  const [now, setNow] = useState(Date.now());
  if (start.key !== key) {
    setStart({ key, at: Date.now() });
  }
  useEffect(() => {
    if (key === null) {
      return undefined;
    }
    const tick = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(tick);
  }, [key]);
  return key === null ? 0 : Math.max(0, Math.floor((now - start.at) / 1000));
}

export interface TrialPanelProps {
  readonly lang: Language;
  readonly shown: TrialShown;
  readonly label: (id: string) => string;
  readonly inspected: string | null;
  readonly onInspect: (id: string) => void;
  readonly replay: number | null;
  readonly onReplay: (at: number | null) => void;
  readonly onClose: () => void;
  /** Runs the test run again with the same input, without the form. */
  readonly onRerun?: () => void;
  /** Closes the test run and opens the settings of a step. */
  readonly onEdit?: ((id: string) => void) | undefined;
  /** Keep a step's output as its test data in the draft (#63). */
  readonly onKeep?: ((step: string, output: unknown) => void) | undefined;
  /** Whether the step takes test data; without it every step does. */
  readonly keeps?: ((step: string) => boolean) | undefined;
}

export function TrialPanel({ lang, shown: result, label, inspected, onInspect, replay, onReplay, onClose, onRerun, onEdit, onKeep, keeps = () => true }: TrialPanelProps): ReactElement {
  const { trial } = result;
  // Real data never becomes test data: not after a live read anywhere in the
  // walk (later steps derive from it) and not from the input of a real run.
  const keeping = onKeep !== undefined && result.real !== true && result.running !== true && !trial.steps.some((s) => s.read === true);
  const id = useId();
  // Folded, the panel keeps only its first line and leaves the canvas the room.
  const [folded, setFolded] = useState(readFolded);
  const fold = (next: boolean) => {
    setFolded(next);
    writeFolded(next);
  };
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  // The replay moves on by itself until the last step, then hands back.
  useEffect(() => {
    if (replay === null) {
      return undefined;
    }
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    timer.current = setTimeout(
      () => {
        if (replay + 1 < trial.steps.length && !reduced) {
          onReplay(replay + 1);
        } else {
          onReplay(null);
          const last = trial.steps.at(-1);
          if (last !== undefined) {
            onInspect(idOf(last.step));
          }
        }
      },
      reduced ? 0 : REPLAY_MS,
    );
    return () => clearTimeout(timer.current);
  }, [replay, trial, onReplay, onInspect]);

  const running = result.running === true;
  const waitingStep = trial.steps.find((s) => s.state === "waiting");
  const since = useSince(waitingStep === undefined ? null : waitingStep.step);
  const failed = trial.steps.filter((s) => s.state === "failed").length;
  const sends = trial.steps.filter((s) => s.state === "would_send").length;
  const lastStep = trial.steps.at(-1);
  const summary = [
    // One step reads "1 Schritt", not "1 Schritte".
    text(lang, failed > 0 ? (trial.steps.length === 1 ? "trial.summaryFailedOne" : "trial.summaryFailed") : trial.steps.length === 1 ? "trial.summaryOne" : "trial.summary", {
      n: String(trial.steps.length),
      sends: String(sends),
      open: String(trial.notReached.length),
    }),
    // Why steps were not reached: the test run ended after the last one it reached.
    trial.until !== undefined && trial.until !== null
      ? text(lang, "stopped.until", { step: label(trial.until) })
      : trial.notReached.length > 0 && lastStep !== undefined
        ? text(lang, "trial.endedAfter", { step: label(idOf(lastStep.step)) })
        : "",
  ]
    .filter((part) => part !== "")
    .join(" ");
  const ordered: { id: string; step: TrialStep | null }[] = [
    ...trial.steps.map((step) => ({ id: idOf(step.step), step })),
    ...trial.notReached.map((step) => ({ id: idOf(step), step: null })),
  ];
  // While the replay runs, the band follows the step it stands at.
  const shownId = replay === null ? (inspected ?? (running && waitingStep !== undefined ? idOf(waitingStep.step) : null)) : (ordered[replay]?.id ?? inspected);
  const open = ordered.find((o) => o.id === shownId) ?? null;
  const lastReached = trial.steps.at(-1);
  const endedAt = lastReached === undefined ? null : label(idOf(lastReached.step));
  const list = useRef<HTMLOListElement>(null);
  // When the followed test run has answered, its last step stands open.
  const wasRunning = useRef(running);
  useEffect(() => {
    if (wasRunning.current && !running && inspected === null && lastReached !== undefined) {
      onInspect(idOf(lastReached.step));
    }
    wasRunning.current = running;
  }, [running, inspected, lastReached, onInspect]);
  // The chosen step stays in view in the list; at the start the list shows its first step.
  useEffect(() => {
    const current = list.current?.querySelector<HTMLElement>("[aria-current]");
    if (current === null || current === undefined) {
      list.current?.scrollTo?.({ top: 0 });
    } else {
      current.scrollIntoView?.({ block: "nearest" });
    }
  }, [shownId]);
  return (
    <section className="flow-trial-panel" aria-labelledby={`${id}-title`} data-outcome={failed > 0 ? "failed" : "ok"} data-folded={folded ? "" : undefined}>
      <header className="flow-trial-head">
        <h2 id={`${id}-title`}>
          <Badge text={text(lang, "trial.label")} tone="info" />{" "}
          {running ? (
            <span className="flow-trial-live" role="status">
              <Icon name="loader" size="sm" spin />{" "}
              {waitingStep === undefined
                ? text(lang, "trial.live", { n: String(trial.steps.length) })
                : text(lang, waitingStep.type === "llm@1" ? "trial.liveModel" : "trial.liveStep", { step: label(idOf(waitingStep.step)), seconds: String(since) })}
            </span>
          ) : (
            summary
          )}
        </h2>
        <p className="flow-trial-note">{text(lang, "trial.nothingWritten")}</p>
        <div className="flow-trial-actions">
          {onRerun !== undefined && (
            <button
              type="button"
              className={classes.btn}
              data-pk-variant="primary"
              disabled={running}
              aria-keyshortcuts={RERUN_KEYS}
              title={text(lang, "trial.rerunKeys")}
              onClick={onRerun}
            >
              <Icon name="refresh-cw" size="sm" />
              {text(lang, "trial.rerun")}
            </button>
          )}
          <button
            type="button"
            className={classes.btn}
            data-pk-variant="secondary"
            disabled={trial.steps.length === 0 || running}
            onClick={() => onReplay(replay === null ? 0 : null)}
          >
            <Icon name={replay === null ? "refresh-cw" : "close"} size="sm" />
            {text(lang, replay === null ? "trial.replay" : "trial.replayStop")}
          </button>
          <button type="button" className={classes.btn} data-pk-variant="ghost" aria-expanded={!folded} aria-controls={`${id}-body`} onClick={() => fold(!folded)}>
            {text(lang, folded ? "trial.unfold" : "trial.fold")}
          </button>
          <button type="button" className={classes.btn} data-pk-variant="ghost" onClick={onClose}>
            {text(lang, "trial.close")}
          </button>
        </div>
      </header>
      <div id={`${id}-body`} className="flow-trial-body" hidden={folded}>
        <ol ref={list} className="flow-trial-steps" aria-label={text(lang, "run.steps")}>
          {ordered.map((o, index) => {
            const state: TrialState = o.step?.state ?? "not_reached";
            const [, , symbol] = STATE[state];
            const words = o.step === null ? text(lang, STATE.not_reached[0]) : stateLabel(lang, o.step);
            return (
              <li key={`${o.id}-${index}`}>
                <button
                  type="button"
                  className="flow-trial-step"
                  data-trial={state}
                  aria-current={o.id === shownId ? "step" : undefined}
                  onClick={() => {
                    onReplay(null);
                    onInspect(o.id);
                  }}
                >
                  <Icon name={symbol} size="sm" />
                  <span className="flow-trial-step-name">{label(o.id)}</span>
                  <span className="flow-trial-step-state">{words}</span>
                </button>
              </li>
            );
          })}
        </ol>
        {open === null ? (
          <div className="flow-trial-detail">
            <p>{text(lang, "trial.pick")}</p>
            {result.input !== null && (
              <section aria-label={text(lang, "trial.startInput")}>
                <h4>{text(lang, "trial.startInput")}</h4>
                <Values lang={lang} value={result.input} label={text(lang, "trial.startInput")} />
              </section>
            )}
          </div>
        ) : (
          <Detail lang={lang} step={open.step} name={label(open.id)} endedAt={endedAt} onEdit={onEdit === undefined ? undefined : () => onEdit(open.id)} onKeep={!keeping || !keeps(open.id) ? undefined : (output) => onKeep(open.id, output)} />
        )}
      </div>
    </section>
  );
}

const FOLDED = "flow-trial-folded";

/** Whether the person folded the panel last time: a convenience of this browser. */
function readFolded(): boolean {
  try {
    return window.localStorage.getItem(FOLDED) === "1";
  } catch {
    return false;
  }
}

function writeFolded(folded: boolean): void {
  try {
    if (folded) {
      window.localStorage.setItem(FOLDED, "1");
    } else {
      window.localStorage.removeItem(FOLDED);
    }
  } catch {
    // Without storage the panel opens unfolded next time.
  }
}
