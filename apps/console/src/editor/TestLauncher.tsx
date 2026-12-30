// "Testen" in the editor (FL-05, FLO-06): the author fills the fields the
// trigger brings, prefilled with its examples, and chooses how approvals end;
// the draft is saved first, then the test run goes through the silent sign-in
// (ADR 0179) and comes back to the editor, which shows the result on its canvas.
// Values that are no plain text, number or yes/no stay editable as text; the
// whole input can be edited as text as well.

import { useEffect, useId, useRef, useState, type FormEvent, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { text } from "../i18n";
import { Alert, Message } from "../kit";
import { testRun, testRunSample, type Result, type TrialRequest, type TrialSample } from "../releaseApi";
import { Icon } from "./Icon";
import type { BlockChoice, Definition } from "./structure";
import { asksApproval, samplesOf, stopsOf } from "./testData";
import { readStartFields } from "./startFields";
import { markReal, takeOver } from "../trialHandoff";
import { awaitNextCall, startedByWebhook, type NextCall } from "./nextCall";
import { armCarry } from "./carry";
import { asksRerun, RERUN_KEYS } from "./trialKeys";

const SIGN_IN_AGAIN = "FLOW-TRIAL-SIGN-IN-REQUIRED";

export interface LaunchRequest {
  readonly seq: number;
  /** The step to stop after; null keeps the stop of the last test run. */
  readonly until: string | null;
  /** Start at once with the input of the shown test run, when there is one. */
  readonly direct: boolean;
}

const UNTIL = "flow-trial-until:";

/** The stop of the workflow's last test run in this tab, or "". */
function lastUntil(workflow: string): string {
  try {
    return window.sessionStorage.getItem(UNTIL + workflow) ?? "";
  } catch {
    return "";
  }
}

function keepUntil(workflow: string, until: string): void {
  try {
    if (until === "") {
      window.sessionStorage.removeItem(UNTIL + workflow);
    } else {
      window.sessionStorage.setItem(UNTIL + workflow, until);
    }
  } catch {
    // Without storage the next test run goes to the end.
  }
}

export interface TestLauncherProps {
  readonly lang: Language;
  readonly csrf: string;
  readonly workflow: string;
  /** Saves what is pending; true when the stored draft is the current one. */
  readonly prepare: () => Promise<boolean>;
  /** The input and approval of the last test run, to start from again. */
  readonly last?: { readonly input: Readonly<Record<string, unknown>> | null; readonly approval: "approved" | "rejected" | null; readonly real?: boolean } | null;
  readonly run?: (request: TrialRequest, csrf: string) => Promise<Result<string>>;
  readonly sample?: (workflow: string) => Promise<Result<TrialSample>>;
  readonly go?: (address: string) => void;
  /** The draft as it is saved before the test run: its test data and steps. */
  readonly definition?: () => Definition;
  /** Waits for the next real call of a webhook (ADR 0188). */
  readonly listen?: (workflow: string, signal: AbortSignal) => Promise<NextCall>;
  /** The blocks of the catalogue: what a provider's trigger hands on, and its example. */
  readonly blocks?: readonly BlockChoice[];
  /** A test run asked for from elsewhere: "Erneut testen" (`direct`, the last
   * input) or "Bis hier testen" (`until`); a new `seq` asks again. */
  readonly request?: LaunchRequest | null;
}

type Value = string | boolean;

function editable(value: unknown): Value {
  if (typeof value === "boolean") {
    return value;
  }
  if (typeof value === "string") {
    return value;
  }
  if (typeof value === "number") {
    return String(value);
  }
  return JSON.stringify(value ?? null);
}

/** The value as typed, in the type of the example it replaces. */
function typed(example: unknown, value: Value): unknown {
  if (typeof value === "boolean") {
    return value;
  }
  if (typeof example === "number") {
    const n = Number(value.replace(",", "."));
    return value.trim() !== "" && Number.isFinite(n) ? n : value;
  }
  if (typeof example === "string") {
    return value;
  }
  try {
    return JSON.parse(value) as unknown;
  } catch {
    return value;
  }
}

const DATE = /^\d{4}-\d{2}-\d{2}$/;

/** The field's name as a label: first letter upper case, separators as spaces. */
export function fieldLabel(name: string): string {
  const words = name.replace(/[_-]+/g, " ").trim();
  return words === "" ? name : words.charAt(0).toUpperCase() + words.slice(1);
}

export function TestLauncher({ lang, csrf, workflow, prepare, last = null, run = testRun, sample = testRunSample, go = (a) => window.location.assign(a), definition, listen = awaitNextCall, blocks = [], request = null }: TestLauncherProps): ReactElement {
  const id = useId();
  // The input of a past run handed over from its run page opens the trial form with it.
  const [handed] = useState(() => takeOver(workflow));
  const [open, setOpen] = useState(handed !== null);
  const [example, setExample] = useState<Readonly<Record<string, unknown>> | null>(null);
  const [values, setValues] = useState<Record<string, Value>>({});
  const [asText, setAsText] = useState(false);
  const [raw, setRaw] = useState("{}");
  const [approval, setApproval] = useState<"approved" | "rejected">(last?.approval ?? "approved");
  const [problem, setProblem] = useState<"invalid" | "refused" | "signIn" | "missing" | null>(null);
  const [missing, setMissing] = useState<readonly string[]>([]);
  const [busy, setBusy] = useState(false);
  const [until, setUntil] = useState(() => lastUntil(workflow));
  // The input comes from a real run: handed over from its run page or recorded.
  const [real, setReal] = useState(handed !== null);
  const [waiting, setWaiting] = useState<AbortController | null>(null);
  const [heard, setHeard] = useState<"hidden" | "none" | null>(null);
  useEffect(() => () => waiting?.abort(), [waiting]);
  const draft = open && definition !== undefined ? definition() : null;
  const stops = draft === null ? [] : stopsOf(draft);
  // Label and required mark of each start field of the draft, by its key.
  const event = eventDataOf(draft, blocks, lang);
  const meta = new Map([
    ...event.fields.map((f) => [f.key, { label: f.label, required: f.required }] as const),
    ...startFieldsOf(draft).map((f) => [f.key, { label: f.label === "" ? fieldLabel(f.key) : f.label, required: f.required }] as const),
  ]);
  const labelOf = (name: string): string => meta.get(name)?.label ?? fieldLabel(name);
  const marked = (name: string): string => (meta.get(name)?.required === true ? `${labelOf(name)} (${text(lang, "form.requiredMark")})` : labelOf(name));
  const kept = draft === null ? 0 : Object.keys(samplesOf(draft)).length;
  const box = useRef<HTMLFormElement>(null);

  useEffect(() => {
    if (!open || example !== null) {
      return undefined;
    }
    let live = true;
    void sample(workflow).then((answer) => {
      if (!live) {
        return;
      }
      const base = answer.kind === "ok" ? answer.value.input : {};
      // The start fields of the draft as the editor holds it: a field added
      // a moment ago is asked for even before the stored draft has it.
      const now = definition === undefined ? null : definition();
      const local = draftFields(now);
      // A provider's trigger has no start fields: its data, prefilled with the catalogue's example.
      const data = eventDataOf(now, blocks, lang).sample;
      const start = handed ?? { ...data, ...local, ...base, ...(last?.input ?? {}) };
      setExample(start);
      setValues(Object.fromEntries(Object.entries(start).map(([k, v]) => [k, editable(v)])));
      setRaw(JSON.stringify(start, null, 2));
    });
    return () => {
      live = false;
    };
  }, [open, example, sample, workflow, last]);

  useEffect(() => {
    if (open) {
      box.current?.querySelector<HTMLElement>("input, textarea, button")?.focus();
    }
  }, [open, example]);

  const input = (): Record<string, unknown> | null => {
    if (asText) {
      try {
        const data = JSON.parse(raw) as unknown;
        return typeof data === "object" && data !== null && !Array.isArray(data) ? (data as Record<string, unknown>) : null;
      } catch {
        return null;
      }
    }
    return Object.fromEntries(Object.entries(values).map(([k, v]) => [k, typed(example?.[k], v)]));
  };

  /** Saves the draft and starts the test run; the page then leaves for the sign-in. */
  const launch = async (data: Record<string, unknown>, chosen: "approved" | "rejected", stop: string, fromReal: boolean): Promise<void> => {
    setProblem(null);
    setBusy(true);
    const saved = await prepare();
    if (!saved) {
      setBusy(false);
      setOpen(true);
      setProblem("refused");
      return;
    }
    // A trial run of a real run's input yields real data, even when edited.
    markReal(workflow, fromReal);
    keepUntil(workflow, stop);
    const kept_draft = definition === undefined ? null : definition();
    const answer = await run(
      { workflow, definition: null, input: data, approval: chosen, page: "editor", ...(kept_draft === null ? {} : { samples: samplesOf(kept_draft) }), ...(stop === "" ? {} : { until: stop }) },
      csrf,
    );
    if (answer.kind === "ok") {
      // The undo history goes along across the sign-in.
      armCarry(workflow);
      go(answer.value);
      return;
    }
    setBusy(false);
    setOpen(true);
    setProblem(answer.code === SIGN_IN_AGAIN ? "signIn" : "refused");
  };

  const start = async (event: FormEvent) => {
    event.preventDefault();
    const data = input();
    if (data === null) {
      setProblem("invalid");
      return;
    }
    // A required start field left empty: the trial would pass where a real start is refused.
    const empty = [...meta].filter(([key, m]) => m.required && (data[key] === undefined || data[key] === null || data[key] === "")).map(([key]) => labelOf(key));
    if (empty.length > 0) {
      setMissing(empty);
      setProblem("missing");
      return;
    }
    await launch(data, approval, until, real);
  };

  /** Again with the input of the shown test run, or the form when there is none. */
  const again = (stop: string | null) => {
    if (busy) {
      return;
    }
    const next = stop ?? until;
    if (stop !== null) {
      setUntil(stop);
    }
    if (last?.input !== null && last?.input !== undefined) {
      void launch({ ...last.input }, last.approval ?? approval, next, last.real === true);
      return;
    }
    if (handed === null && !real) {
      setExample(null);
    }
    setOpen(true);
  };
  const latest = useRef(again);
  latest.current = again;

  // "Erneut testen" and "Bis hier testen" from the panel or the step menu.
  const asked = useRef(request?.seq ?? 0);
  useEffect(() => {
    if (request === null || request.seq === asked.current) {
      return;
    }
    asked.current = request.seq;
    if (request.direct) {
      latest.current(request.until);
    } else {
      if (request.until !== null) {
        setUntil(request.until);
      }
      setExample(null);
      setOpen(true);
    }
  }, [request]);

  // Ctrl/Cmd+Enter: the form starts when it is open, else the last test run runs again.
  useEffect(() => {
    const listener = (event: KeyboardEvent) => {
      if (!asksRerun(event)) {
        return;
      }
      event.preventDefault();
      if (box.current !== null) {
        box.current.requestSubmit();
      } else {
        latest.current(null);
      }
    };
    document.addEventListener("keydown", listener);
    return () => document.removeEventListener("keydown", listener);
  }, []);

  const record = async () => {
    const control = new AbortController();
    setHeard(null);
    setWaiting(control);
    const answer = await listen(workflow, control.signal);
    if (control.signal.aborted && answer.kind !== "ok") {
      return;
    }
    setWaiting(null);
    if (answer.kind === "ok") {
      setExample(answer.input);
      setValues(Object.fromEntries(Object.entries(answer.input).map(([k, v]) => [k, editable(v)])));
      setRaw(JSON.stringify(answer.input, null, 2));
      setReal(true);
    } else if (answer.kind === "hidden" || answer.kind === "none") {
      setHeard(answer.kind);
    }
  };
  const recordable = draft !== null && startedByWebhook(draft);

  const fields = Object.keys(values);
  return (
    <div className="flow-test-launcher">
      <button
        type="button"
        className={classes.btn}
        data-pk-variant="secondary"
        aria-expanded={open}
        aria-controls={`${id}-form`}
        aria-keyshortcuts={RERUN_KEYS}
        aria-busy={busy}
        title={text(lang, "trial.testKeys")}
        onClick={() => {
          if (open && handed === null && !real) {
            // Opened again, the fields follow the draft as it is then.
            setExample(null);
          }
          setOpen(!open);
        }}
      >
        <Icon name="refresh-cw" size="sm" />
        {text(lang, "trial.test")}
      </button>
      {open && (
        <form ref={box} id={`${id}-form`} className="flow-test-form" aria-label={text(lang, "trial.testTitle")} onSubmit={(e) => void start(e)}
          onKeyDown={(e) => {
            // Ctrl/Cmd+Enter starts from any field of the form, the text area too.
            if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && !e.altKey && !e.shiftKey) {
              e.preventDefault();
              e.currentTarget.requestSubmit();
            }
          }}>
          <h2>{text(lang, "trial.testTitle")}</h2>
          <p className="flow-test-lead">{text(lang, "trial.testLead")}</p>
          {example === null ? (
            <p role="status">{text(lang, "loading")}</p>
          ) : asText ? (
            <div className={classes.field}>
              <label htmlFor={`${id}-raw`}>{text(lang, "trial.inputLabel")}</label>
              <textarea id={`${id}-raw`} rows={8} maxLength={65536} value={raw} aria-invalid={problem === "invalid"} onChange={(e) => setRaw(e.target.value)} />
            </div>
          ) : fields.length === 0 ? (
            <p>{text(lang, "trial.noFields")}</p>
          ) : (
            <div className="flow-test-fields">
              {event.title !== "" && <p className="flow-test-lead">{text(lang, "trial.eventData", { name: event.title })}</p>}
              {fields.map((name) => {
                const value = values[name];
                const field = `${id}-f-${name}`;
                return typeof value === "boolean" ? (
                  <label key={name} htmlFor={field} className="flow-test-check">
                    <input id={field} type="checkbox" checked={value} onChange={(e) => setValues({ ...values, [name]: e.target.checked })} /> {marked(name)}
                  </label>
                ) : (
                  <div key={name} className={classes.field}>
                    <label htmlFor={field}>{marked(name)}</label>
                    <input
                      id={field}
                      type={typeof example?.[name] === "string" && DATE.test(String(example[name])) ? "date" : "text"}
                      value={value ?? ""}
                      maxLength={8192}
                      onChange={(e) => setValues({ ...values, [name]: e.target.value })}
                    />
                  </div>
                );
              })}
            </div>
          )}
          {example !== null && (
            <button
              type="button"
              className={`${classes.btn} flow-test-switch`}
              data-pk-variant="ghost"
              onClick={() => {
                if (!asText) {
                  setRaw(JSON.stringify(input() ?? {}, null, 2));
                } else {
                  const data = input();
                  if (data !== null) {
                    setExample({ ...(example ?? {}), ...data });
                    setValues(Object.fromEntries(Object.entries(data).map(([k, v]) => [k, editable(v)])));
                  }
                }
                setAsText(!asText);
              }}
            >
              {text(lang, asText ? "trial.asFields" : "trial.asText")}
            </button>
          )}
          {recordable && (
            <div className="flow-test-record">
              {waiting === null ? (
                <button type="button" className={classes.btn} data-pk-variant="ghost" onClick={() => void record()}>
                  {text(lang, "trial.record")}
                </button>
              ) : (
                <>
                  <p role="status">{text(lang, "trial.recording")}</p>
                  <button
                    type="button"
                    className={classes.btn}
                    data-pk-variant="ghost"
                    onClick={() => {
                      waiting.abort();
                      setWaiting(null);
                    }}
                  >
                    {text(lang, "trial.recordStop")}
                  </button>
                </>
              )}
              {real && waiting === null && <p className="flow-test-kept">{text(lang, "trial.recordReal")}</p>}
              {heard === "hidden" && <p role="alert">{text(lang, "trial.recordHidden")}</p>}
              {heard === "none" && <p role="alert">{text(lang, "trial.recordNone")}</p>}
            </div>
          )}
          {(draft === null || asksApproval(draft)) && (
            <fieldset className={classes.field}>
              <legend>{text(lang, "trial.approvals")}</legend>
              {(["approved", "rejected"] as const).map((choice) => (
                <label key={choice} htmlFor={`${id}-approval-${choice}`} className="flow-test-check">
                  <input
                    type="radio"
                    id={`${id}-approval-${choice}`}
                    name={`${id}-approval`}
                    value={choice}
                    checked={approval === choice}
                    onChange={() => setApproval(choice)}
                  />{" "}
                  {text(lang, choice === "approved" ? "trial.approved" : "trial.rejected")}
                </label>
              ))}
            </fieldset>
          )}
          {stops.length > 0 && (
            <div className={classes.field}>
              <label htmlFor={`${id}-until`}>{text(lang, "trial.until")}</label>
              <select id={`${id}-until`} value={until} onChange={(e) => setUntil(e.target.value)}>
                <option value="">{text(lang, "trial.untilEnd")}</option>
                {stops.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.title}
                  </option>
                ))}
              </select>
            </div>
          )}
          {kept > 0 && <p className="flow-test-kept">{text(lang, kept === 1 ? "trial.keptOne" : "trial.keptMany", { n: String(kept) })}</p>}
          {problem === "invalid" && (
            <p className={classes.fieldError} role="alert">
              {text(lang, "trial.inputInvalid")}
            </p>
          )}
          {problem === "missing" && (
            <p className={classes.fieldError} role="alert">
              {text(lang, "trial.missing", { fields: missing.join(", ") })}
            </p>
          )}
          {problem === "refused" && (
            <Alert tone="error">
              <Message>{text(lang, "trial.refused")}</Message>
            </Alert>
          )}
          {problem === "signIn" && (
            <Alert tone="warning">
              <Message>{text(lang, "trial.signInAgain")}</Message>
              <p>
                <a href={"/auth/login?return_to=" + encodeURIComponent(`/workflows/${workflow}/edit`)}>{text(lang, "trial.signIn")}</a>
              </p>
            </Alert>
          )}
          <div className={`${classes.formActions} flow-test-actions`}>
            <button type="submit" className={classes.btn} data-pk-variant="primary" disabled={busy || example === null}>
              {text(lang, "trial.start")}
            </button>
            <button type="button" className={classes.btn} data-pk-variant="ghost" onClick={() => setOpen(false)}>
              {text(lang, "editor.cancel")}
            </button>
          </div>
        </form>
      )}
    </div>
  );
}

/** The start fields of the draft's first trigger. */
function startFieldsOf(draft: Definition | null) {
  const spec = draft !== null && typeof draft.spec === "object" && draft.spec !== null ? (draft.spec as Record<string, unknown>) : {};
  const first = Array.isArray(spec.triggers) ? (spec.triggers[0] as Record<string, unknown> | undefined) : undefined;
  return readStartFields(first?.input_schema).fields;
}

interface EventField {
  readonly key: string;
  readonly label: string;
  readonly required: boolean;
}

/** What the draft's first trigger hands on when it is a provider's trigger without
 * start fields: its fields from the catalogue, with the catalogue's example or empty. */
function eventDataOf(draft: Definition | null, blocks: readonly BlockChoice[], lang: Language): { readonly title: string; readonly fields: readonly EventField[]; readonly sample: Readonly<Record<string, unknown>> } {
  const none = { title: "", fields: [], sample: {} };
  const spec = draft !== null && typeof draft.spec === "object" && draft.spec !== null ? (draft.spec as Record<string, unknown>) : {};
  const first = Array.isArray(spec.triggers) ? (spec.triggers[0] as Record<string, unknown> | undefined) : undefined;
  if (first === undefined || first.input_schema !== undefined || typeof first.type !== "string") {
    return none;
  }
  const block = blocks.find((b) => b.kind === "trigger" && b.type === first.type);
  const props = block?.output !== undefined && isPlain(block.output.properties) ? block.output.properties : null;
  if (block === undefined || props === null) {
    return none;
  }
  const required = new Set(Array.isArray(block.output?.required) ? block.output.required : []);
  const example = block.example?.output ?? {};
  const fields = Object.entries(props).map(([key, prop]) => ({ key, label: titleOf(prop, lang) ?? fieldLabel(key), required: required.has(key) }));
  const sample = Object.fromEntries(fields.map((f) => [f.key, example[f.key] ?? ""]));
  return { title: block.name, fields, sample };
}

function isPlain(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** The title of a property of a provider's schema, in the language of the console. */
function titleOf(prop: unknown, lang: Language): string | undefined {
  if (!isPlain(prop)) {
    return undefined;
  }
  const own = prop["x-title"];
  if (isPlain(own)) {
    const found = own[lang] ?? own.en;
    return typeof found === "string" ? found : undefined;
  }
  return typeof prop.title === "string" ? prop.title : undefined;
}

/** The start fields of the draft's first trigger, each with its example or empty. */
function draftFields(draft: Definition | null): Record<string, unknown> {
  return Object.fromEntries(startFieldsOf(draft).map((f) => [f.key, f.example]));
}
