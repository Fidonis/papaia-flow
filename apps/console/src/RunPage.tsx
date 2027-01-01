import { Fragment, useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { classes, type Language } from "@papaia/kit";
import "./editor/canvas.css";
import type { Fetch } from "./api";
import { NO_NAMES, readBlockNames, type BlockNames } from "./blockNames";
import { Confirm } from "./Confirm";
import { Copyable, CopyButton } from "./Copy";
import { ownStepId, stepAddress } from "./editor/openStep";
import { FIXED_IN_EDITOR, RUN_CLASS_WORDS } from "./failureWords";
import { text, type TextKey } from "./i18n";
import { Alert, Dl, ErrorBlock, Loading, Message, StatePage, type ErrorParts } from "./kit";
import { formatDuration, formatWhen } from "./labels";
import { outcomeState } from "./outcomes";
import { RunRating } from "./RunRating";
import { RunTree } from "./RunTree";
import { runStateText, StateBadge, who } from "./runState";
import { transcripts, type CallState, type Transcript } from "./toolTranscript";
import { handOver } from "./trialHandoff";
import {
  actRun,
  readDetails,
  readRun,
  stepTitles,
  type Act,
  type Action,
  type ActResult,
  type Decision,
  type DetailsAnswer,
  type Run,
  type RunAnswer,
  type RunDetails,
  type PayloadView,
  type RunStep,
  type StepDetails,
  type Unreachable, type Unreached,
} from "./runs";

// The run view (FL-07, FLO-08): header with version, origin and identity as
// a description list with the state as a badge, the steps as a table with
// state symbol, duration, identity, attempts and the "writes" flag, the error
// of a failed or held run in pattern 8 of the kit with the next action, and
// the actions flow-api allows. Every text is rendered as text, never as markup.
// The frame around it (heading, navigation) is flow-api's (ADR 0148).
// FLOW-066 adds the run tree on the computed canvas of the editor, the
// "Technische Angaben" for flow-admin (read from their own endpoint, which
// refuses everyone else) and asks before "Fortsetzen" in the kit's dialog.

export interface RunPageProps {
  readonly lang: Language;
  readonly runId: string;
  readonly csrf: string;
  readonly read?: (runId: string) => Promise<RunAnswer>;
  readonly act?: (runId: string, action: Act, csrf: string, reason: string) => Promise<ActResult>;
  readonly details?: (runId: string) => Promise<DetailsAnswer>;
  /** The names of the blocks, for steps without a title; the catalogue by default. */
  readonly names?: (lang: Language) => Promise<BlockNames>;
  /** For the rating of the result. */
  readonly fetcher?: Fetch | undefined;
}

const STEP_STATES: Readonly<Record<string, TextKey>> = {
  pending: "step.pending",
  claimed: "step.running",
  marked: "step.running",
  waiting: "step.waiting",
  unclear: "step.unclear",
  succeeded: "state.succeeded",
  failed: "state.failed",
};

const ORIGINS: Readonly<Record<string, TextKey>> = {
  manual: "origin.manual",
  form: "origin.form",
  webhook: "origin.webhook",
  schedule: "origin.schedule",
  event: "origin.event",
  module: "origin.module",
  assistant: "origin.assistant",
};

/** The title of a step as the person reads it; the step's id where the run has no tree. */
type Named = (stepId: string) => string;

function runState(lang: Language, run: Run): string {
  if (run.state === "waiting" && run.waitReason === "approval") {
    return text(lang, "state.waitingApproval");
  }
  return runStateText(lang, run.state);
}

function stepState(lang: Language, step: RunStep): string {
  const key = STEP_STATES[step.status];
  return key === undefined ? step.status : text(lang, key);
}

function origin(lang: Language, run: Run): string {
  const key = run.origin === null ? undefined : ORIGINS[run.origin.trigger];
  return key === undefined ? text(lang, "run.none") : text(lang, key);
}

/** The message of the end step a failed run stopped at (#63), as the payload view lets the person see it. */
export function stopMessage(run: Run): string | null {
  const output = run.output;
  if (run.state !== "failed" || output === null || typeof output !== "object" || Array.isArray(output)) {
    return null;
  }
  const message = (output as Record<string, unknown>).message;
  return typeof message === "string" && message.trim() !== "" ? message.slice(0, 1000) : null;
}

/**
 * What a person passes on to whoever helps (#66 study): the workflow, the
 * run, the step, what happened and what to do, the reference and the address
 * of the run. Names and words only, never a value of the run.
 */
export function supportText(lang: Language, run: Run, parts: ErrorParts, named: Named, address: string): string {
  return [
    text(lang, "support.workflow", { name: run.workflowTitle ?? run.workflow }),
    text(lang, "support.run", { id: String(run.runId) }),
    ...(run.problem === null || run.problem.step === "" ? [] : [text(lang, "support.step", { step: named(run.problem.step) })]),
    text(lang, "support.what", { what: [parts.what, parts.consequence].filter(Boolean).join(" ") }),
    text(lang, "support.todo", { todo: parts.todo }),
    text(lang, "support.reference", { reference: parts.reference }),
    text(lang, "support.address", { address }),
  ].join("\n");
}

/** Copy the report or hand it to the mail program, with no addressee set. */
function PassOn({ lang, report, runId }: { readonly lang: Language; readonly report: string; readonly runId: number }) {
  const subject = text(lang, "support.subject", { id: String(runId) });
  return (
    <p className="flow-pass-on">
      {text(lang, "support.copyWhat")}:{" "}
      <CopyButton lang={lang} value={report} what={text(lang, "support.copyWhat")} />{" "}
      <a href={`mailto:?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(report)}`}>{text(lang, "support.mail")}</a>
    </p>
  );
}

const EXPRESSION_TIMEOUT = "FLOW-EXPR-TIMEOUT";

/** The step the run failed at: the one of its problem, else the one flow-api names without a row. */
function failedAt(run: Run): string {
  const step = run.problem?.step ?? "";
  return step !== "" ? step : (run.failedStep ?? "");
}

/** The class of the run's error in plain words, with a space before; empty for a class without words. */
function classWords(lang: Language, run: Run): string {
  if (run.problem?.reason === EXPRESSION_TIMEOUT) {
    // Nothing is wrong with the values of the step: the time ran out (issue 242).
    return ` ${text(lang, "failure.expressionTime")}`;
  }
  const key = run.errorClass === null || run.errorClass === undefined ? undefined : RUN_CLASS_WORDS[run.errorClass];
  return key === undefined ? "" : ` ${text(lang, key)}`;
}

/** What to do about a step whose own settings or data made it fail: the editor, with the run's data where the person sees them. */
function fixInEditor(lang: Language, run: Run): string | null {
  if (run.errorClass === null || run.errorClass === undefined || !FIXED_IN_EDITOR.has(run.errorClass)) {
    return null;
  }
  return text(lang, run.payloadView === "full" ? "next.fixInEditor" : "next.fixInEditorNoData");
}

function noStepRan(run: Run): boolean {
  return run.steps.length === 0;
}

/** A run that ran out of time before its first step starts anew; every other one goes on. */
function resumeLabel(run: Run): TextKey {
  return run.problem?.reason === EXPRESSION_TIMEOUT && noStepRan(run) ? "action.startAgain" : "action.resume";
}

function runProblem(lang: Language, run: Run, named: Named): ErrorParts | null {
  const found = run.problem;
  if (found === null) {
    return null;
  }
  const reference = `${found.code} ${run.traceId ?? String(run.runId)}`;
  if (found.next === "ended") {
    // Stopped on purpose by an end step: its message stands below the error.
    return {
      what: found.step === "" ? text(lang, "problem.endedNowhere") : text(lang, "problem.ended", { step: named(found.step) }),
      consequence: text(lang, "consequence.ended"),
      todo: text(lang, "next.ended"),
      reference,
    };
  }
  if (found.reason?.startsWith("FLOW-EXPR-") === true) {
    // The expression belongs to a step that was never started (issue 242).
    const step = named(found.step);
    return {
      what: text(
        lang,
        found.reason === EXPRESSION_TIMEOUT
          ? "problem.expressionTime"
          : found.reason === "FLOW-EXPR-MEMORY"
            ? "problem.expressionSize"
            : "problem.expression",
        { step },
      ),
      consequence: noStepRan(run) ? text(lang, "consequence.noStepRan") : text(lang, "consequence.stepNotStarted"),
      todo:
        found.next === "resume"
          ? text(lang, "next.startAgain", { action: text(lang, resumeLabel(run)) })
          : text(lang, found.next === "check_input" ? "next.checkExpression" : "next.askOperator", { step }),
      reference: `${found.reason} ${run.traceId ?? String(run.runId)}`,
    };
  }
  if (found.step === "") {
    const at = failedAt(run);
    const before = `${found.reason ?? found.code} ${run.traceId ?? String(run.runId)}`;
    if (at === "") {
      return {
        what: text(lang, "problem.beforeSteps"),
        consequence: text(lang, "consequence.noStepRan"),
        todo: text(lang, "next.askOperator"),
        reference: before,
      };
    }
    // The step could not begin (a value of its settings could not be
    // computed, say): flow-api names it beside the run, not in a row.
    return {
      what: text(lang, "problem.beforeStep", { step: named(at) }) + classWords(lang, run),
      consequence: text(lang, "consequence.stoppedAt"),
      todo: fixInEditor(lang, run) ?? text(lang, "next.askOperator"),
      reference: before,
    };
  }
  const what =
    found.code === "FLOW-TARGET-UNREACHABLE"
      ? text(lang, "problem.unreachable")
      : found.code === "FLOW-TARGET-FORBIDDEN"
        ? text(lang, "problem.forbidden")
        : found.code === "FLOW-CONNECTION-WITHDRAWN"
          ? text(lang, "problem.connectionWithdrawn")
          : found.code === "FLOW-STEP-UNAPPROVED"
            ? text(lang, "problem.unapproved")
            : text(lang, "problem.failed", { step: named(found.step) }) + classWords(lang, run);
  const consequence =
    found.code === "FLOW-TARGET-FORBIDDEN"
      ? text(lang, "consequence.noOtherIdentity")
      : found.code === "FLOW-CONNECTION-WITHDRAWN" || found.code === "FLOW-STEP-UNAPPROVED"
        ? text(lang, "consequence.waitsBeforeStep", { step: named(found.step) })
        : text(lang, "consequence.pausedAfterAttempts", { n: String(found.attempts) });
  const todo =
    found.next === "resume"
      ? text(lang, "next.resume")
      : found.next === "ask_target_owner"
        ? text(lang, "next.askTargetOwner")
        : found.next === "ask_connection_owner"
          ? text(lang, "next.askConnectionOwner")
          : found.next === "submit_version"
            ? text(lang, "next.submitVersion")
            : found.next === "check_input"
              ? text(lang, "next.checkInput", { step: named(found.step) })
              : (fixInEditor(lang, run) ?? text(lang, "next.askOperator"));
  return { what, consequence, todo, reference };
}

/**
 * Where a person goes from a run to fix it (feedback 2026-12-30): the step it
 * failed at in the editor, and a test run of the workflow with this run's
 * input. The input travels only where the person sees its values; in the
 * redacted view it is an outline of types and sizes, which is no input to
 * test with, so the page says why the test is not offered.
 */
function Debug({ lang, run, named }: { readonly lang: Language; readonly run: Run; readonly named: Named }) {
  const at = failedAt(run);
  const input = run.input !== null && typeof run.input === "object" && !Array.isArray(run.input);
  const editor = at === "" ? `/workflows/${encodeURIComponent(run.workflow)}/edit` : stepAddress(run.workflow, at);
  if (at === "" && run.payloadView === "full" && !input) {
    return null;
  }
  return (
    <p className="flow-run-debug">
      {at !== "" && <a href={editor}>{text(lang, "run.openAtStep", { step: named(at) })}</a>}
      {run.payloadView === "full" && input ? (
        <a
          href={editor}
          onClick={(event) => {
            if (!handOver(run.workflow, run.input)) {
              event.preventDefault();
            }
          }}
        >
          {text(lang, "payload.tryInEditor")}
        </a>
      ) : (
        run.payloadView !== "full" && <span className="flow-run-debug-note">{text(lang, "payload.tryNeedsValues")}</span>
      )}
    </p>
  );
}

function Payload({ lang, run }: { readonly lang: Language; readonly run: Run }) {
  if (run.payloadView === "withheld") {
    return (
      <Alert tone="info">
        <Message>{text(lang, "payload.withheld")}</Message>
      </Alert>
    );
  }
  return (
    <div>
      {run.payloadView === "redacted" && (
        <Alert tone="info">
          <Message>{text(lang, "payload.redacted")}</Message>
        </Alert>
      )}
      {Object.keys(run.notes).length > 0 && (
        <dl className="flow-run-notes" aria-label={text(lang, "payload.notes")}>
          {Object.entries(run.notes).map(([name, note]) => (
            <div key={name}>
              <dt>{name}</dt>
              <dd>{note}</dd>
            </div>
          ))}
        </dl>
      )}
      <details>
        <summary>{text(lang, "payload.input")}</summary>
        <pre>{JSON.stringify(run.input, null, 2)}</pre>
      </details>
      {run.output !== null && (
        <details>
          <summary>{text(lang, "payload.output")}</summary>
          <pre>{JSON.stringify(run.output, null, 2)}</pre>
        </details>
      )}
    </div>
  );
}

type Asking = { readonly action: Action } | null;
type Outcome = { readonly kind: "resumed"; readonly runId: number | null } | { readonly kind: "refused"; readonly code: string } | null;

function Actions({
  lang,
  run,
  busy,
  onAct,
  named,
}: {
  readonly lang: Language;
  readonly run: Run;
  readonly named: Named;
  readonly busy: boolean;
  readonly onAct: (action: Action, reason: string) => void;
}) {
  const [asking, setAsking] = useState<Asking>(null);
  const [reason, setReason] = useState("");
  if (run.actions.length === 0) {
    return null;
  }
  const failed = run.problem === null ? undefined : run.steps.find((s) => s.id === run.problem?.step);
  const resume = (
    <Confirm
      lang={lang}
      action="run.resume"
      title={text(lang, "action.resumeTitle")}
      confirm={text(lang, "action.confirmResume")}
      busy={busy}
      onConfirm={() => {
        setAsking(null);
        onAct("resume", "");
      }}
      onCancel={() => setAsking(null)}
    >
      <p>
        {failed?.writes === true
          ? text(lang, "action.writes", { step: named(failed.id), target: failed.provider ?? "" })
          : text(lang, "action.resumesAt", { step: named(failed?.id ?? run.problem?.step ?? "") })}
      </p>
    </Confirm>
  );
  if (asking?.action === "cancel") {
    return (
      <div>
        <div className={classes.field}>
          <label htmlFor="run-cancel-reason">{text(lang, "action.reason")}</label>
          <input id="run-cancel-reason" value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} />
        </div>
        <div className={classes.formActions}>
          <button
            type="button"
            className={classes.btn}
            data-pk-variant="danger"
            disabled={busy || reason.trim() === ""}
            onClick={() => onAct("cancel", reason.trim())}
          >
            {text(lang, "action.confirmCancel")}
          </button>
          <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={() => setAsking(null)}>
            {text(lang, "action.back")}
          </button>
        </div>
      </div>
    );
  }
  // A writing step asks first (FL-07); a held run always asks, since
  // "Fortsetzen" lets its step act on the target again (FL-41).
  const asks = run.held || failed?.writes === true;
  return (
    <div className={classes.formActions}>
      {run.actions.map((action) => (
        <button
          key={action}
          type="button"
          className={classes.btn}
          data-pk-variant={action === "resume" ? "primary" : "secondary"}
          disabled={busy}
          onClick={() => {
            if (action === "resume" && !asks) {
              onAct("resume", "");
            } else {
              setAsking({ action });
            }
          }}
        >
          {text(lang, action === "resume" ? resumeLabel(run) : "action.cancel")}
        </button>
      ))}
      {asking?.action === "resume" && resume}
    </div>
  );
}

interface StepsProps {
  readonly lang: Language;
  readonly steps: readonly RunStep[];
  /** The technical details of each step, for flow-admin only; null for everyone else. */
  readonly details: readonly StepDetails[] | null;
  readonly payloadView: PayloadView;
  /** The step open at first: the one that failed or holds the run. */
  readonly failed: string | null;
  readonly named: Named;
  readonly workflow: string;
  /** Steps of the table the run never began (the one it failed at before it began). */
  readonly notStarted: ReadonlySet<string>;
  /** Why the failed step failed, in plain words; empty when the class has none. */
  readonly why: string;
}

/**
 * The rows of the step table: the steps of the run, and the step it failed
 * at when that one never began and so has no row of its own (a value of its
 * settings could not be computed, say). The table then shows where the run
 * stopped instead of its head alone.
 */
export function stepRows(run: Run): { readonly rows: readonly RunStep[]; readonly notStarted: ReadonlySet<string> } {
  const at = failedAt(run);
  if (at === "" || run.state !== "failed" || run.steps.some((s) => s.id === at)) {
    return { rows: run.steps, notStarted: new Set() };
  }
  const problem = run.problem === null ? null : { code: run.problem.code, attempts: run.problem.attempts, next: run.problem.next };
  const row: RunStep = { id: at, status: "failed", attempts: 0, durationS: null, identity: null, writes: false, provider: null, problem, output: null };
  return { rows: [...run.steps, row], notStarted: new Set([at]) };
}

/**
 * The steps of the run. Each row opens to what a technician needs to find a
 * fault: the step's name to copy, its kind and integration, when it began
 * and ended, the error with class, code and reason, and its result as JSON
 * to copy. The step that failed is open from the start.
 */
function Steps({ lang, steps, details, payloadView, failed, named, workflow, notStarted, why }: StepsProps) {
  const [open, setOpen] = useState<ReadonlySet<string>>(() => new Set(failed === null ? [] : [failed]));
  const toggle = (id: string) =>
    setOpen((was) => {
      const next = new Set(was);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  if (steps.length === 0) {
    return <p className="flow-run-no-steps">{text(lang, "run.noSteps")}</p>;
  }
  return (
    <div className={classes.tableScroll} tabIndex={0} aria-label={text(lang, "run.steps")}>
      <table className={`${classes.table} flow-run-steps`}>
        <caption className={classes.srOnly}>{text(lang, "run.steps")}</caption>
        <thead>
          <tr>
            <th scope="col">{text(lang, "column.step")}</th>
            <th scope="col">{text(lang, "column.state")}</th>
            <th scope="col">{text(lang, "column.duration")}</th>
            <th scope="col">{text(lang, "column.identity")}</th>
            <th scope="col">{text(lang, "column.attempts")}</th>
            <th scope="col">{text(lang, "column.writes")}</th>
          </tr>
        </thead>
        <tbody>
          {steps.map((step) => {
            const shown = open.has(step.id);
            const panel = `flow-step-${step.id.replace(/[^A-Za-z0-9_-]/g, "_")}`;
            return (
              <Fragment key={step.id}>
                <tr className={step.problem !== null ? "flow-run-step-problem" : undefined}>
                  <td>
                    <button type="button" className="flow-run-step-toggle" aria-expanded={shown} aria-controls={panel} onClick={() => toggle(step.id)}>
                      <span aria-hidden="true" className="flow-run-step-caret">
                        {shown ? "\u25BE" : "\u25B8"}
                      </span>
                      {named(step.id)}
                    </button>
                  </td>
                  <td>
                    <StateBadge state={step.status} label={stepState(lang, step)} />
                  </td>
                  <td>{formatDuration(lang, step.durationS)}</td>
                  <td>{who(lang, step.identity)}</td>
                  <td>{String(step.attempts)}</td>
                  <td>{step.writes ? text(lang, "step.writes") : ""}</td>
                </tr>
                {shown && (
                  <tr className="flow-run-step-detail">
                    <td colSpan={6} id={panel}>
                      <StepInspector
                        lang={lang}
                        step={step}
                        title={named(step.id)}
                        detail={details?.find((d) => d.id === step.id) ?? null}
                        payloadView={payloadView}
                        editor={stepAddress(workflow, step.id)}
                        notStarted={notStarted.has(step.id)}
                        why={step.id === failed ? why : ""}
                      />
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function StepInspector({
  lang,
  step,
  title,
  detail,
  payloadView,
  editor,
  notStarted,
  why,
}: {
  readonly lang: Language;
  readonly step: RunStep;
  readonly title: string;
  readonly detail: StepDetails | null;
  readonly payloadView: PayloadView;
  /** The editor of the workflow, opened at this step. */
  readonly editor: string;
  readonly notStarted: boolean;
  readonly why: string;
}) {
  const time = (value: string | null): string => (value === null ? text(lang, "run.none") : formatWhen(lang, value, true));
  const items: [string, ReactNode][] = [[text(lang, "inspect.id"), <Copyable key="id" lang={lang} value={step.id} what={text(lang, "inspect.id")} />]];
  const kind = detail?.type ?? null;
  if (kind !== null) {
    items.push([text(lang, "tech.type"), <code key="type">{kind}</code>]);
  }
  const provider = detail?.provider ?? step.provider;
  if (provider !== null) {
    items.push([text(lang, "tech.provider"), <code key="provider">{detail?.capability ? `${provider}/${detail.capability}` : provider}</code>]);
  }
  if (detail !== null) {
    items.push([text(lang, "tech.stepStarted"), time(detail.startedAt)], [text(lang, "tech.stepFinished"), time(detail.finishedAt)]);
    if (detail.notSent > 0) {
      items.push([text(lang, "tech.notSent"), String(detail.notSent)]);
    }
  }
  if (step.problem !== null) {
    items.push([text(lang, "inspect.problem"), <code key="problem">{step.problem.code}</code>]);
  }
  if (detail !== null && (detail.errorClass !== null || detail.errorCode !== null)) {
    items.push([text(lang, "tech.errorClass"), detail.errorClass ?? text(lang, "run.none")], [text(lang, "tech.errorCode"), <code key="code">{detail.errorCode ?? "–"}</code>]);
  }
  if (detail?.errorReason) {
    const key = REASONS[detail.errorReason];
    items.push([text(lang, "tech.reason"), key === undefined ? detail.errorReason : `${detail.errorReason}: ${text(lang, key)}`]);
  }
  const result = step.output === null || step.output === undefined ? null : JSON.stringify(step.output, null, 2);
  return (
    <div className="flow-run-inspector">
      <div className="flow-run-inspector-lead">
        {why !== "" && <p className="flow-run-inspector-why">{why}</p>}
        <a href={editor}>{text(lang, "run.openInEditor")}</a>
      </div>
      <dl className="flow-run-facts">
        {items.map(([term, value]) => (
          <Fragment key={term}>
            <dt>{term}</dt>
            <dd>{value}</dd>
          </Fragment>
        ))}
      </dl>
      {notStarted ? (
        <p className="flow-run-inspector-note">{text(lang, "run.notStarted")}</p>
      ) : payloadView === "withheld" ? (
        <p className="flow-run-inspector-note">{text(lang, "payload.withheld")}</p>
      ) : result === null ? (
        <p className="flow-run-inspector-note">{text(lang, "inspect.noOutput")}</p>
      ) : (
        <div className="flow-run-inspector-output">
          <div className="flow-run-inspector-head">
            <h3 className={classes.h3}>{text(lang, "payload.output")}</h3>
            <CopyButton lang={lang} value={result} what={text(lang, "inspect.outputOf", { step: title })} />
          </div>
          <pre>{result}</pre>
        </div>
      )}
    </div>
  );
}

/** Reason codes of a provider's refusal the console explains (FLOW-112). */
const REASONS: Readonly<Record<string, Parameters<typeof text>[1]>> = {
  secret_unredeemable: "reason.secret_unredeemable",
  redemption_refused: "reason.redemption_refused",
  redemption_unavailable: "reason.redemption_unavailable",
  redemption_unreachable: "reason.redemption_unreachable",
  sealed_answer_invalid: "reason.sealed_answer_invalid",
};

function TechnicalDetails({ lang, details }: { readonly lang: Language; readonly details: RunDetails }) {
  const none = text(lang, "run.none");
  const shown = (value: string | number | null): string => (value === null ? none : String(value));
  const reason = (code: string | null): string => {
    const key = code === null ? undefined : REASONS[code];
    return code === null ? none : key === undefined ? code : `${code}: ${text(lang, key)}`;
  };
  const copied = (value: string | null, label: "tech.digest" | "tech.correlation" | "tech.trace"): ReactNode =>
    value === null ? none : <Copyable key={label} lang={lang} value={value} what={text(lang, label)} />;
  return (
    <details className="flow-technical">
      <summary>{text(lang, "tech.title")}</summary>
      <Dl
        items={[
          [text(lang, "tech.runId"), <Copyable key="run" lang={lang} value={String(details.runId)} what={text(lang, "tech.runId")} />],
          [text(lang, "tech.state"), details.state],
          [text(lang, "tech.digest"), copied(details.deploymentDigest, "tech.digest")],
          [text(lang, "tech.correlation"), copied(details.correlationId, "tech.correlation")],
          [text(lang, "tech.trace"), copied(details.traceId, "tech.trace")],
          [text(lang, "tech.startedAt"), shown(details.startedAt)],
          [text(lang, "tech.position"), shown(details.position)],
          [text(lang, "tech.retryOf"), shown(details.retryOf)],
          [text(lang, "tech.originRun"), shown(details.originRun)],
          [text(lang, "tech.failedStep"), shown(details.failedStep)],
          [text(lang, "tech.errorClass"), shown(details.errorClass)],
          [text(lang, "tech.errorCode"), shown(details.errorCode)],
          [text(lang, "tech.errorReason"), reason(details.errorReason)],
          [text(lang, "tech.holdCause"), shown(details.holdCause)],
          [text(lang, "tech.stuckReason"), shown(details.stuckReason)],
        ]}
      />
      <div className={classes.tableScroll} tabIndex={0} aria-label={text(lang, "tech.steps")}>
        <table className={classes.table}>
          <caption className={classes.srOnly}>{text(lang, "tech.steps")}</caption>
          <thead>
            <tr>
              <th scope="col">{text(lang, "column.step")}</th>
              <th scope="col">{text(lang, "tech.state")}</th>
              <th scope="col">{text(lang, "tech.type")}</th>
              <th scope="col">{text(lang, "tech.provider")}</th>
              <th scope="col">{text(lang, "column.attempts")}</th>
              <th scope="col">{text(lang, "tech.notSent")}</th>
              <th scope="col">{text(lang, "tech.stepStarted")}</th>
              <th scope="col">{text(lang, "tech.stepFinished")}</th>
              <th scope="col">{text(lang, "column.duration")}</th>
              <th scope="col">{text(lang, "tech.errorClass")}</th>
              <th scope="col">{text(lang, "tech.errorCode")}</th>
              <th scope="col">{text(lang, "tech.reason")}</th>
            </tr>
          </thead>
          <tbody>
            {details.steps.map((step) => (
              <tr key={step.id}>
                <td>{step.id}</td>
                <td>{step.status}</td>
                <td>{shown(step.type)}</td>
                <td>{step.provider === null ? none : step.capability === null ? step.provider : `${step.provider}/${step.capability}`}</td>
                <td>{String(step.attempts)}</td>
                <td>{String(step.notSent)}</td>
                <td>{shown(step.startedAt)}</td>
                <td>{shown(step.finishedAt)}</td>
                <td>{formatDuration(lang, step.durationS)}</td>
                <td>{shown(step.errorClass)}</td>
                <td>{shown(step.errorCode)}</td>
                <td>{reason(step.errorReason)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}

/** Who decided the run's approvals, how and with which comment (FLO-09-A1). */
function Decisions({ lang, decisions, named }: { readonly lang: Language; readonly decisions: readonly Decision[]; readonly named: Named }) {
  if (decisions.length === 0) {
    return null;
  }
  return (
    <section aria-labelledby="run-decisions">
      <h3 id="run-decisions">{text(lang, "run.decisions")}</h3>
      <ul className={classes.stack}>
        {decisions.map((d, i) => (
          <li key={`${d.step}:${d.name}:${i}`}>
            <p>
              {text(lang, "run.decision.by", { name: d.name, step: named(d.step), outcome: outcomeState(lang, d.outcome) })}
              {d.decidedAt !== null && (
                <>
                  {" · "}
                  <time dateTime={d.decidedAt}>{formatWhen(lang, d.decidedAt)}</time>
                </>
              )}
              {d.deputy !== null && <> {"· "}{text(lang, "run.decision.deputy", { name: d.deputy })}</>}
            </p>
            {d.comment !== null && <blockquote>{d.comment}</blockquote>}
            {d.withheld && <p>{text(lang, "run.decision.withheld")}</p>}
          </li>
        ))}
      </ul>
    </section>
  );
}

/** States after which no call of a round can follow any more. */
const ENDED: ReadonlySet<string> = new Set(["succeeded", "failed", "timed_out", "cancelled", "compensated"]);
/** The states in which a run moves on without a person: only those are read again by themselves. */
const MOVING: ReadonlySet<string> = new Set(["queued", "running"]);
/** How often such a run is read again. */
const LIVE_MS = 5000;

const CALL_STATES: Readonly<Record<CallState, TextKey>> = {
  called: "run.tools.called",
  failed: "run.tools.failed",
  notCalled: "run.tools.notCalled",
  waiting: "run.tools.waiting",
};

/** The rounds of a model with tools (ADR 0192): what it said and which tools it called. */
function ToolTranscripts({ lang, items, named }: { readonly lang: Language; readonly items: readonly Transcript[]; readonly named: Named }) {
  if (items.length === 0) {
    return null;
  }
  return (
    <section aria-labelledby="run-tools">
      <h3 id="run-tools">{text(lang, "run.tools")}</h3>
      {items.map((t) => (
        <div key={t.step}>
          <h4>{named(t.step)}</h4>
          <ol className={classes.stack}>
            {t.rounds.map((round, r) => (
              <li key={r}>
                <p>{text(lang, "run.tools.round", { n: String(r + 1) })}</p>
                {round.calls === null ? (
                  <p>{text(lang, "run.tools.withheld")}</p>
                ) : (
                  <>
                    {round.text !== null && <blockquote>{round.text}</blockquote>}
                    {round.calls.length > 0 && (
                      <ul>
                        {round.calls.map((c, i) => (
                          <li key={i}>
                            {text(lang, "run.tools.call", { name: c.name, state: text(lang, CALL_STATES[c.state]) })}
                          </li>
                        ))}
                      </ul>
                    )}
                  </>
                )}
              </li>
            ))}
          </ol>
        </div>
      ))}
    </section>
  );
}

/** Waiting approvals nobody can decide any more (FLO-30): named in plain words, never silent. */
function UnreachableApprovals({ lang, items, named }: { readonly lang: Language; readonly items: readonly Unreachable[]; readonly named: Named }) {
  if (items.length === 0) {
    return null;
  }
  return (
    <section aria-labelledby="run-unreachable">
      <h3 id="run-unreachable">{text(lang, "run.unreachable")}</h3>
      <Alert tone="warning">
        <ul className={classes.stack}>
          {items.map((u, i) => {
            const list = [
              ...u.roles.map((r) => text(lang, "run.unreachable.role", { name: r })),
              ...u.groups.map((g) => text(lang, "run.unreachable.group", { name: g })),
              ...(u.persons > 0 ? [text(lang, "run.unreachable.persons", { n: String(u.persons) })] : []),
            ].join(", ");
            return (
              <li key={`${u.step}:${i}`}>
                <p>{text(lang, "run.unreachable.what", { step: named(u.step), named: list })}</p>
              </li>
            );
          })}
        </ul>
        <Message>{text(lang, "run.unreachable.todo")}</Message>
      </Alert>
    </section>
  );
}

/** Messages of steps that no channel brings to everyone they name (ADR 0113): stored is not delivered, and the page says so. */
function UnreachedNotices({ lang, items, named }: { readonly lang: Language; readonly items: readonly Unreached[]; readonly named: Named }) {
  if (items.length === 0) {
    return null;
  }
  return (
    <section aria-labelledby="run-unreached">
      <h3 id="run-unreached">{text(lang, "run.unreached")}</h3>
      <Alert tone="warning">
        <ul className={classes.stack}>
          {items.map((u, i) => (
            <li key={`${u.step}:${i}`}>
              <p>
                {text(lang, "run.unreached.what", { step: named(u.step) })} {u.reasons.map((r) => text(lang, `run.unreached.${r}`)).join(" ")}
              </p>
            </li>
          ))}
        </ul>
        <Message>{text(lang, "run.unreached.todo")}</Message>
      </Alert>
    </section>
  );
}

export function RunPage({ lang, runId, csrf, read = readRun, act = actRun, details = readDetails, names = readBlockNames, fetcher }: RunPageProps) {
  const [answer, setAnswer] = useState<RunAnswer | null>(null);
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<Outcome>(null);
  const [technical, setTechnical] = useState<RunDetails | null>(null);
  const [blockNames, setBlockNames] = useState<BlockNames>(() => NO_NAMES);
  const pending = useRef(false);
  // Steps without a title are named by their block, as on the editor's canvas.
  // Read after the run, never beside the first call of the page.
  const arrived = answer?.kind === "found";
  useEffect(() => {
    if (!arrived) {
      return undefined;
    }
    let current = true;
    void names(lang).then((got) => {
      if (current) {
        setBlockNames(() => got);
      }
    });
    return () => {
      current = false;
    };
  }, [names, lang, arrived]);
  const load = useCallback(() => {
    setAnswer(null);
    void read(runId).then(setAnswer);
  }, [read, runId]);
  useEffect(load, [load]);

  // While the run moves on by itself (queued or running, not held), read it
  // again every 5 seconds, in place: the page keeps what is open and only the
  // states change. A run that waits for a person or holds can wait for days;
  // "Aktualisieren" reads it, and so does a hidden tab never.
  const live = answer?.kind === "found" && MOVING.has(answer.run.state) && !answer.run.held;
  const refresh = useCallback(() => {
    void read(runId).then((got) => {
      if (got.kind === "found") {
        setAnswer(got);
      }
    });
  }, [read, runId]);
  useEffect(() => {
    if (!live) {
      return;
    }
    const timer = window.setInterval(() => {
      if (!document.hidden) {
        refresh();
      }
    }, LIVE_MS);
    return () => window.clearInterval(timer);
  }, [live, refresh]);

  // "Technische Angaben" only when flow-api says the person has them
  // (flow-admin); the endpoint checks the role again and refuses everyone else.
  const wanted = answer?.kind === "found" && answer.run.technical;
  // A new run clears them; reading the same run again keeps them until the
  // new ones are in, so a refresh does not make them flicker.
  useEffect(() => setTechnical(null), [runId]);
  useEffect(() => {
    if (!wanted) {
      setTechnical(null);
      return;
    }
    let current = true;
    void details(runId).then((got) => {
      if (current && got.kind === "found") {
        setTechnical(got.details);
      }
    });
    return () => {
      current = false;
    };
  }, [details, runId, wanted, answer]);

  const badge = useCallback(
    (stepId: string): ReactNode | null => {
      const rows = answer?.kind === "found" ? stepRows(answer.run).rows : [];
      // A step in a branch has its path in the run (`write/check`) and its own id in the tree.
      const found = rows.find((s) => s.id === stepId) ?? rows.find((s) => ownStepId(s.id) === stepId);
      return found === undefined ? null : <StateBadge state={found.status} label={stepState(lang, found)} />;
    },
    [answer, lang],
  );

  const onAct = useCallback(
    (action: Action, reason: string) => {
      // One action at a time: a second press while one is under way sends nothing.
      if (pending.current) {
        return;
      }
      pending.current = true;
      setBusy(true);
      // A held run continues in place (FL-41); a failed one resumes as a new run.
      const held = answer?.kind === "found" && answer.run.held && action === "resume";
      void act(runId, held ? "continue" : action, csrf, reason).then((result) => {
        pending.current = false;
        setBusy(false);
        if (result.kind === "refused") {
          setOutcome({ kind: "refused", code: result.code });
        } else if (action === "resume" && !held) {
          setOutcome({ kind: "resumed", runId: result.runId });
        } else {
          setOutcome(null);
          load();
        }
      });
    },
    [act, answer, csrf, load, runId],
  );

  if (answer === null || answer.kind === "signed-out") {
    return <Loading lang={lang} />;
  }
  if (answer.kind === "hidden") {
    return <StatePage lang={lang} lines={[text(lang, "run.notFound")]} />;
  }
  if (answer.kind === "unreachable") {
    return (
      <Alert tone="error">
        <Message>{text(lang, "unreachable.text")}</Message>
        <button type="button" className={classes.btn} onClick={load}>
          {text(lang, "unreachable.retry")}
        </button>
      </Alert>
    );
  }
  const run = answer.run;
  const titles = run.tree === null ? null : stepTitles(run.tree, blockNames);
  // A step in a branch is named by its path (`check[0]/too-high`): its own id is the last part.
  const named: Named = (stepId) => {
    const own = stepId.split("/").pop() ?? stepId;
    return titles?.get(stepId) ?? titles?.get(own) ?? own;
  };
  const problem = runProblem(lang, run, named);
  const { rows, notStarted } = stepRows(run);
  const facts: [string, ReactNode][] = [
    [
      text(lang, "run.workflow"),
      <a key="workflow" href={`/workflows/${encodeURIComponent(run.workflow)}/versions`}>
        {run.workflowTitle ?? run.workflow}
      </a>,
    ],
    [text(lang, "run.versionLabel"), run.version === null ? text(lang, "run.none") : text(lang, "run.version", { version: run.version })],
    [text(lang, "run.state"), <StateBadge key="state" state={run.state} label={runState(lang, run)} />],
    [text(lang, "run.origin"), origin(lang, run)],
    [text(lang, "run.identity"), who(lang, run.identity)],
    [text(lang, "run.startedAt"), run.startedAt === null ? text(lang, "run.none") : formatWhen(lang, run.startedAt)],
  ];
  return (
    <div>
      {/* The head in one band (feedback 2026-12-30): the facts side by side, "Aktualisieren" at its end. */}
      <div className="flow-run-head">
        <dl className={`${classes.dl} flow-run-head-facts`}>
          {facts.map(([term, value]) => (
            <div key={term}>
              <dt>{term}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
        <div className="flow-run-refresh">
          {live && <p>{text(lang, "run.live")}</p>}
          <button type="button" className={classes.btn} onClick={refresh}>
            {text(lang, "run.refresh")}
          </button>
        </div>
      </div>
      {problem !== null && (
        <ErrorBlock lang={lang} parts={problem}>
          <Debug lang={lang} run={run} named={named} />
          <PassOn lang={lang} runId={run.runId} report={supportText(lang, run, problem, named, `${window.location.origin}/runs/${run.runId}`)} />
        </ErrorBlock>
      )}
      {problem === null && <Debug lang={lang} run={run} named={named} />}
      {stopMessage(run) !== null && (
        <Alert tone="error">
          <Message>{text(lang, "run.stoppedWith", { message: stopMessage(run) ?? "" })}</Message>
        </Alert>
      )}
      {outcome?.kind === "refused" && (
        <ErrorBlock
          lang={lang}
          parts={{
            what: text(lang, "action.refused"),
            consequence: text(lang, "consequence.notExecuted"),
            todo: text(lang, "action.reload"),
            reference: outcome.code,
          }}
        />
      )}
      {outcome?.kind === "resumed" ? (
        <div>
          <Alert tone="success">
            <Message>{text(lang, "action.resumed")}</Message>
          </Alert>
          {outcome.runId !== null && (
            <p>
              <a href={`/runs/${outcome.runId}`}>{text(lang, "action.newRun")}</a>
            </p>
          )}
        </div>
      ) : (
        <Actions lang={lang} run={run} named={named} busy={busy} onAct={onAct} />
      )}
      {run.state === "succeeded" && run.payloadView === "full" && <RunRating lang={lang} runId={run.runId} csrf={csrf} fetcher={fetcher} />}
      {run.tree !== null && <RunTree lang={lang} tree={run.tree} badge={badge} names={titles ?? undefined} />}
      <UnreachableApprovals lang={lang} items={run.unreachable ?? []} named={named} />
      <UnreachedNotices lang={lang} items={run.unreached ?? []} named={named} />
      <Steps
        key={run.runId}
        lang={lang}
        steps={rows}
        details={technical?.steps ?? null}
        payloadView={run.payloadView}
        failed={failedAt(run) || null}
        named={named}
        workflow={run.workflow}
        notStarted={notStarted}
        why={classWords(lang, run).trim()}
      />
      <ToolTranscripts lang={lang} items={transcripts(run.steps, ENDED.has(run.state))} named={named} />
      <Decisions lang={lang} decisions={run.decisions ?? []} named={named} />
      <Payload lang={lang} run={run} />
      {technical !== null && <TechnicalDetails lang={lang} details={technical} />}
    </div>
  );
}
