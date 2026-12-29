import { useEffect, useRef, useState, type FormEvent } from "react";
import { classes, type Language } from "@papaia/kit";
import { text, type TextKey } from "./i18n";
import { TRIAL_POLL_MS } from "./trialPoll";
import { Alert, Badge, Card, Loading, Message, Reference, type Tone } from "./kit";
import {
  testRun,
  testRunResult,
  testRunSample,
  type Refusal,
  type Result,
  type Trial,
  type TrialOutcome,
  type TrialRequest,
  type TrialSample,
  type TrialStep,
} from "./releaseApi";

// The test run (FL-05, FLO-06): the author gives an input and chooses how
// approvals end; flow-api walks the workflow and calls nobody. Each step shows
// its input and output, a writing step what it would send, a failed step its
// plain error, and the steps after it "Nicht erreicht". The result carries the
// label "Probelauf" and is no run. A reading step is read in the person's
// name on a worker and marked so (ADR 0180). Values are shown as text only. The input of
// a stored workflow is prefilled from the schema of its trigger (examples,
// else placeholders of the field's type), marked "Beispiel"; what the author
// types is never overwritten.
//
// Starting goes through the silent sign-in at flow-engine (ADR 0179): flow-api
// keeps the request and answers an address, the browser goes there once and
// comes back to this page with `?trial=<id>`; the page reads the result once
// and fills the form with what was asked. If the identity provider wants a new
// sign-in, the page says so with a link to sign in again; nothing ran.

export interface TestRunProps {
  readonly lang: Language;
  readonly csrf: string;
  readonly workflow: string | null;
  readonly definition?: string | null;
  /** The id of a result after the silent sign-in (`?trial=`). */
  readonly trial?: string | null;
  readonly run?: (request: TrialRequest, csrf: string) => Promise<Result<string>>;
  readonly sample?: (workflow: string) => Promise<Result<TrialSample>>;
  readonly result?: (id: string) => Promise<TrialOutcome | null>;
  readonly go?: (address: string) => void;
  readonly forget?: () => void;
}

const SIGN_IN_AGAIN = "FLOW-TRIAL-SIGN-IN-REQUIRED";
const SIGN_IN_FAILED = "FLOW-TRIAL-SIGN-IN-FAILED";

function forgetResult(): void {
  window.history.replaceState(null, "", window.location.pathname);
}

function Refused({ lang, refusal, workflow }: { readonly lang: Language; readonly refusal: Refusal; readonly workflow: string | null }) {
  if (refusal.code === SIGN_IN_AGAIN) {
    const back = workflow === null ? "/" : `/workflows/${workflow}/test`;
    return (
      <Alert tone="warning">
        <Message>{text(lang, "trial.signInAgain")}</Message>
        <p>
          <a href={"/auth/login?return_to=" + encodeURIComponent(back)}>{text(lang, "trial.signIn")}</a>
        </p>
      </Alert>
    );
  }
  const key: TextKey = refusal.status === 0 ? "unreachable.text" : refusal.code === SIGN_IN_FAILED ? "trial.signInFailed" : "trial.refused";
  return (
    <Alert tone="error">
      <Message>{text(lang, key)}</Message>
      {refusal.code !== "" && <Reference lang={lang} id={refusal.code} />}
    </Alert>
  );
}

const MAX_SHOWN = 2000;

export function shown(value: unknown): string {
  if (value === null || value === undefined) {
    return "–";
  }
  const raw = typeof value === "string" ? value : JSON.stringify(value, null, 1);
  return raw.length > MAX_SHOWN ? raw.slice(0, MAX_SHOWN) + " …" : raw;
}

// Why a reading step of the test run gave no output (FLO-06-A2, ADR 0180),
// in plain words by its code; the code itself is never shown.
const READ_FAILURES: Readonly<Record<string, TextKey>> = {
  "FLOW-TRIAL-READ-FAILED": "trial.readFailed",
  "FLOW-TRIAL-READ-TIMEOUT": "trial.readTimeout",
  "FLOW-TRIAL-READ-REFUSED": "trial.readRefused",
  "FLOW-TARGET-FORBIDDEN": "trial.readForbidden",
  "FLOW-TRIAL-WRITE-REFUSED": "trial.writeRefused",
  // A model step of the test run (ADR 0222).
  "FLOW-MODEL-UNREACHABLE": "trial.modelUnreachable",
  "FLOW-MODEL-CLASS": "trial.modelRoute",
  "FLOW-MODEL-CLASS-INVALID": "trial.modelRoute",
  "FLOW-MODEL-ROUTE-CLASS-UNKNOWN": "trial.modelRoute",
  "FLOW-OUTPUT-INVALID": "trial.modelOutputInvalid",
};

// A class names the reason more exactly than the code of a model step.
const CLASS_FAILURES: Readonly<Record<string, TextKey>> = {
  model_route_unknown: "trial.modelUnknown",
  model_route_forbidden: "trial.modelRoute",
  model_class: "trial.modelRoute",
  model_routes_unknown: "trial.modelNoRoutes",
  model_tools: "trial.modelTools",
  gateway_refused: "trial.modelRefused",
};

export function failure(lang: Language, step: TrialStep): string {
  const what = text(lang, "problem.failed", { step: step.step });
  if (typeof step.problemMessage === "string" && step.problemMessage !== "") {
    return text(lang, "run.stoppedWith", { message: step.problemMessage.slice(0, 1000) });
  }
  if (step.problemClass === "expression") {
    return `${what} ${text(lang, "trial.expression")}`;
  }
  const why =
    (step.problemClass === null ? undefined : CLASS_FAILURES[step.problemClass]) ??
    (step.problemCode === null ? undefined : READ_FAILURES[step.problemCode]);
  return why === undefined ? what : `${what} ${text(lang, why)}`;
}

function StepRow({ lang, step }: { readonly lang: Language; readonly step: TrialStep }) {
  const state: Readonly<Record<TrialStep["state"], readonly [TextKey, Tone, string]>> = {
    succeeded: ["state.succeeded", "success", "circle-check"],
    would_send: ["trial.wouldSendState", "info", "info"],
    no_sample: ["trial.noSample", "neutral", "clock"],
    failed: ["state.failed", "error", "circle-x"],
    waiting: ["trial.waiting", "info", "loader"],
  };
  const [label, tone, symbol] = state[step.state];
  return (
    <tr data-state={step.state} className={step.state === "failed" ? "flow-trial-failed" : undefined}>
      <td>{step.step}</td>
      <td>
        <Badge text={text(lang, label)} tone={tone} symbol={symbol} />
        {step.read && step.state === "succeeded" && <span className="flow-trial-read"> {text(lang, "trial.readLive")}</span>}
        {step.approval !== null && ` (${text(lang, step.approval === "approved" ? "trial.approved" : "trial.rejected")})`}
        {step.state === "failed" && (
          <span className={classes.fieldError} role="alert">
            {" "}
            {failure(lang, step)}
          </span>
        )}
      </td>
      <td>
        {step.state === "would_send" ? (
          <span>
            {text(lang, "trial.wouldSend")} <code>{shown(step.input)}</code>
          </span>
        ) : (
          <code>{shown(step.input)}</code>
        )}
      </td>
      <td>
        <code>{step.state === "would_send" || step.state === "no_sample" || step.state === "waiting" ? "–" : step.withheld === true ? text(lang, "trial.withheld") : shown(step.output)}</code>
      </td>
    </tr>
  );
}

export function TrialResult({ lang, trial, running = false }: { readonly lang: Language; readonly trial: Trial; readonly running?: boolean }) {
  return (
    <Card title={text(lang, "trial.result")} id="trial-result" action={running ? <Badge text={text(lang, "trial.waiting")} tone="info" symbol="loader" /> : <Badge text={text(lang, "trial.label")} tone="info" />}>
      <p role={running ? "status" : undefined}>{running ? text(lang, "trial.live", { n: String(trial.steps.filter((s) => s.state !== "waiting").length) }) : text(lang, "trial.nothingWritten")}</p>
      <div className={classes.tableScroll} tabIndex={0} aria-label={text(lang, "run.steps")}>
        <table className={classes.table}>
          <caption className={classes.srOnly}>{text(lang, "run.steps")}</caption>
          <thead>
            <tr>
              <th scope="col">{text(lang, "column.step")}</th>
              <th scope="col">{text(lang, "column.state")}</th>
              <th scope="col">{text(lang, "trial.input")}</th>
              <th scope="col">{text(lang, "trial.output")}</th>
            </tr>
          </thead>
          <tbody>
            {trial.steps.map((step, index) => (
              <StepRow key={`${step.step}-${index}`} lang={lang} step={step} />
            ))}
            {trial.notReached.map((id) => (
              <tr key={`not-${id}`} data-state="not_reached">
                <td>{id}</td>
                <td>
                  <Badge text={text(lang, "trial.notReached")} symbol="clock" />
                </td>
                <td>–</td>
                <td>–</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

export function TestRunPage({
  lang,
  csrf,
  workflow,
  definition = null,
  trial = null,
  run = testRun,
  sample = testRunSample,
  result: readResult = testRunResult,
  go = (address) => window.location.assign(address),
  forget = forgetResult,
}: TestRunProps) {
  const [input, setInput] = useState("{}");
  const [prefilled, setPrefilled] = useState<TrialSample | null>(null);
  const edited = useRef(false);
  const [approval, setApproval] = useState<"approved" | "rejected">("approved");
  const [invalid, setInvalid] = useState(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result<Trial> | null>(null);
  const [running, setRunning] = useState(false);

  useEffect(() => {
    // Back from the silent sign-in: the answer of the test run, once.
    if (trial === null) {
      return undefined;
    }
    let current = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    // While the test run walks, its steps so far are read again (ADR 0226).
    const follow = (first: boolean) => {
      void readResult(trial).then((outcome) => {
        if (first) {
          forget();
        }
        if (!current || outcome === null) {
          return;
        }
        if (first && outcome.input !== null) {
          edited.current = true;
          setInput(JSON.stringify(outcome.input, null, 2));
        }
        if (first && outcome.approval !== null) {
          setApproval(outcome.approval);
        }
        setResult(outcome.result);
        setRunning(outcome.running === true);
        if (outcome.running === true) {
          timer = setTimeout(() => follow(false), TRIAL_POLL_MS);
        }
      });
    };
    follow(true);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [trial, readResult, forget]);

  useEffect(() => {
    if (workflow === null || definition !== null) {
      return undefined;
    }
    let current = true;
    void sample(workflow).then((answer) => {
      if (current && answer.kind === "ok" && !edited.current) {
        setInput(JSON.stringify(answer.value.input, null, 2));
        setPrefilled(answer.value);
      }
    });
    return () => {
      current = false;
    };
  }, [workflow, definition, sample]);

  const start = (event: FormEvent) => {
    event.preventDefault();
    let data: unknown;
    try {
      data = JSON.parse(input);
    } catch {
      data = null;
    }
    if (typeof data !== "object" || data === null || Array.isArray(data)) {
      setInvalid(true);
      return;
    }
    setInvalid(false);
    setBusy(true);
    setResult(null);
    void run({ workflow, definition, input: data as Record<string, unknown>, approval }, csrf).then((answer) => {
      if (answer.kind === "ok") {
        // The silent sign-in; the page comes back with the result.
        go(answer.value);
        return;
      }
      setBusy(false);
      setResult(answer);
    });
  };

  return (
    <div>
      <form onSubmit={start}>
        <div className={classes.field}>
          <label htmlFor="trial-input">
            {text(lang, "trial.inputLabel")}
          </label>
          <textarea
            id="trial-input"
            rows={6}
            maxLength={65536}
            value={input}
            aria-invalid={invalid}
            aria-describedby={[prefilled !== null ? "trial-input-sample" : "", invalid ? "trial-input-error" : ""].filter(Boolean).join(" ") || undefined}
            onChange={(e) => {
              edited.current = true;
              setInput(e.target.value);
            }}
          />
          {prefilled !== null && (
            <p id="trial-input-sample">
              <Badge text={text(lang, "trial.sample")} tone="info" />{" "}
              {text(lang, "trial.prefilled", { name: prefilled.trigger })}
              {prefilled.placeholders.length > 0 && ` ${text(lang, "trial.placeholders", { fields: prefilled.placeholders.join(", ") })}`}
            </p>
          )}
          {invalid && (
            <p id="trial-input-error" className={classes.fieldError}>
              {text(lang, "trial.inputInvalid")}
            </p>
          )}
        </div>
        <fieldset className={classes.field}>
          <legend>{text(lang, "trial.approvals")}</legend>
          {(["approved", "rejected"] as const).map((choice) => (
            <label key={choice} htmlFor={`trial-approval-${choice}`}>
              <input
                type="radio"
                id={`trial-approval-${choice}`}
                name="trial-approval"
                value={choice}
                checked={approval === choice}
                onChange={() => setApproval(choice)}
              />{" "}
              {text(lang, choice === "approved" ? "trial.approved" : "trial.rejected")}
            </label>
          ))}
        </fieldset>
        <div className={classes.formActions}>
          <button type="submit" className={classes.btn} data-pk-variant="primary" disabled={busy}>
            {text(lang, "trial.start")}
          </button>
        </div>
      </form>
      {busy && <Loading lang={lang} />}
      {result?.kind === "refused" && <Refused lang={lang} refusal={result} workflow={workflow} />}
      {result?.kind === "ok" && <TrialResult lang={lang} trial={result.value} running={running} />}
    </div>
  );
}
