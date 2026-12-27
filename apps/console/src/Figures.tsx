// Figures of one workflow for its authors (#63): runs by outcome, the share
// that failed, durations and the time saved over 7, 30 or 90 days. Counts
// only; shares and durations appear from five runs on. Per step, version
// and week the same rule holds in each row (#66).

import { useEffect, useState, type ReactElement, type ReactNode } from "react";
import { classes, type Language } from "@papaia/kit";
import { getJson, type Fetch } from "./api";
import { text } from "./i18n";
import { Alert, Dl, Message } from "./kit";

const PERIODS = [7, 30, 90] as const;
type Period = (typeof PERIODS)[number];
const NAME = /^[a-z][a-z0-9-]{0,62}$/;

export interface Figures {
  readonly runs: number;
  readonly succeeded: number;
  readonly failed: number;
  readonly open: number;
  readonly failureRate: number | null;
  readonly medianSeconds: number | null;
  readonly p90Seconds: number | null;
  readonly hoursSaved: number | null;
  readonly minutesSaved: number | null;
  readonly enough: boolean;
  /** Where the time goes and how a release changed it (#66); empty for the overview. */
  readonly steps: readonly StepRow[];
  readonly versions: readonly VersionRow[];
  readonly weeks: readonly WeekRow[];
  readonly usage: Usage | null;
}

export interface StepRow {
  readonly step: string;
  readonly runs: number;
  readonly medianSeconds: number | null;
  readonly p90Seconds: number | null;
  readonly waits: boolean;
}

export interface VersionRow {
  readonly version: string;
  readonly runs: number;
  readonly failed: number;
  readonly failureRate: number | null;
  readonly medianSeconds: number | null;
}

export interface WeekRow {
  readonly week: string;
  readonly runs: number;
  readonly failed: number;
  readonly failureRate: number | null;
}

export interface Usage {
  readonly runsWithCalls: number;
  readonly tokens: number;
  readonly cost: number | null;
  readonly tokensPerRun: number | null;
  readonly costPerRun: number | null;
}

// Steps that wait for a person: their duration is the wait for the decision.
const WAITING = /^(approval|form|task|wait)(@|\/|$)/;

function rows<T>(value: unknown, read: (r: Readonly<Record<string, unknown>>) => T | null): readonly T[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.flatMap((r: unknown) => {
    const found = typeof r === "object" && r !== null ? read(r as Readonly<Record<string, unknown>>) : null;
    return found === null ? [] : [found];
  });
}

function str(value: unknown): string | null {
  return typeof value === "string" && value !== "" ? value : null;
}

function usageOf(value: unknown): Usage | null {
  if (typeof value !== "object" || value === null) {
    return null;
  }
  const u = value as Readonly<Record<string, unknown>>;
  return {
    runsWithCalls: num(u.runs_with_calls) ?? 0,
    tokens: num(u.tokens) ?? 0,
    cost: num(u.cost),
    tokensPerRun: num(u.tokens_per_run),
    costPerRun: num(u.cost_per_run),
  };
}

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/**
 * The figures of a workflow; "forbidden" when the person may not edit it,
 * null when they could not be read.
 */
export async function readFigures(workflow: string, days: Period, fetcher: Fetch = fetch): Promise<Figures | "forbidden" | null> {
  if (!NAME.test(workflow)) {
    return null;
  }
  const answer = await getJson(`/api/v1/workflows/${workflow}/figures?days=${days}`, fetcher);
  if (answer.status === 403) {
    return "forbidden";
  }
  if (answer.status !== 200) {
    return null;
  }
  return figuresOf(answer.body);
}

/** The figures of an answer of flow-api, of one workflow or of all the person may edit. */
export function figuresOf(b: Readonly<Record<string, unknown>>): Figures {
  return {
    runs: num(b.runs) ?? 0,
    succeeded: num(b.succeeded) ?? 0,
    failed: num(b.failed) ?? 0,
    open: num(b.open) ?? 0,
    failureRate: num(b.failure_rate),
    medianSeconds: num(b.median_seconds),
    p90Seconds: num(b.p90_seconds),
    hoursSaved: num(b.hours_saved),
    minutesSaved: num(b.minutes_saved),
    enough: b.enough === true,
    steps: rows(b.steps, (r) => {
      const step = str(r.step);
      return step === null
        ? null
        : { step, runs: num(r.runs) ?? 0, medianSeconds: num(r.median_seconds), p90Seconds: num(r.p90_seconds), waits: WAITING.test(str(r.type) ?? "") };
    }),
    versions: rows(b.versions, (r) => {
      const version = str(r.version);
      return version === null
        ? null
        : { version, runs: num(r.runs) ?? 0, failed: num(r.failed) ?? 0, failureRate: num(r.failure_rate), medianSeconds: num(r.median_seconds) };
    }),
    weeks: rows(b.weeks, (r) => {
      const week = str(r.week);
      return week === null ? null : { week, runs: num(r.runs) ?? 0, failed: num(r.failed) ?? 0, failureRate: num(r.failure_rate) };
    }),
    usage: usageOf(b.usage),
  };
}

function share(lang: Language, rate: number | null): string {
  return rate === null ? "–" : `${(rate * 100).toLocaleString(lang, { maximumFractionDigits: 1 })} %`;
}

function money(lang: Language, amount: number | null): string {
  return amount === null ? "–" : amount.toLocaleString(lang, { minimumFractionDigits: 2, maximumFractionDigits: 4 });
}

/** A table of the figures by step, version or week, under its own heading. */
function Breakdown({ id, title, head, body }: { readonly id: string; readonly title: string; readonly head: readonly string[]; readonly body: readonly (readonly ReactNode[])[] }): ReactElement {
  return (
    <div className="flow-figures-part">
      <h3 id={id} className={classes.h3}>
        {title}
      </h3>
      <div className={classes.tableScroll} tabIndex={0} role="region" aria-labelledby={id}>
        <table className={classes.table}>
          <thead>
            <tr>
              {head.map((h) => (
                <th key={h} scope="col">
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {body.map((cells, i) => (
              <tr key={i}>
                {cells.map((c, j) => (j === 0 ? <th key={j} scope="row">{c}</th> : <td key={j}>{c}</td>))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/** Where the time goes, how each version did and the weeks of the period (#66). */
function Details({ lang, figures }: { readonly lang: Language; readonly figures: Figures }): ReactElement {
  const most = Math.max(1, ...figures.weeks.map((w) => w.runs));
  const usage = figures.usage;
  // A row under five runs shows "–"; the reason stands below the tables.
  const hidden =
    figures.steps.some((r) => r.medianSeconds === null) ||
    figures.versions.some((r) => r.failureRate === null) ||
    figures.weeks.some((r) => r.failureRate === null);
  return (
    <>
      {figures.steps.length > 0 && (
        <Breakdown
          id="flow-figures-steps"
          title={text(lang, "figures.steps")}
          head={[text(lang, "figures.step"), text(lang, "figures.runs"), text(lang, "figures.median"), text(lang, "figures.p90")]}
          body={figures.steps.map((s) => [
            <>
              <code>{s.step}</code>
              {s.waits && <> {text(lang, "figures.waits")}</>}
            </>,
            String(s.runs),
            duration(lang, s.medianSeconds),
            duration(lang, s.p90Seconds),
          ])}
        />
      )}
      {figures.versions.length > 0 && (
        <Breakdown
          id="flow-figures-versions"
          title={text(lang, "figures.versions")}
          head={[text(lang, "figures.version"), text(lang, "figures.runs"), text(lang, "figures.failed"), text(lang, "figures.failureRate"), text(lang, "figures.median")]}
          body={figures.versions.map((v) => [v.version, String(v.runs), String(v.failed), share(lang, v.failureRate), duration(lang, v.medianSeconds)])}
        />
      )}
      {figures.weeks.length > 0 && (
        <Breakdown
          id="flow-figures-weeks"
          title={text(lang, "figures.weeks")}
          head={[text(lang, "figures.week"), text(lang, "figures.runs"), text(lang, "figures.failed"), text(lang, "figures.failureRate")]}
          body={figures.weeks.map((w) => [
            text(lang, "figures.weekOf", { day: new Date(`${w.week}T00:00:00Z`).toLocaleDateString(lang, { dateStyle: "medium", timeZone: "UTC" }) }),
            <span className="flow-figures-bar">
              {/* An SVG attribute, not a style: the policy of the console allows no inline style. */}
              <svg aria-hidden="true" focusable="false" width="96" height="8">
                <rect width={Math.max(1, Math.round((w.runs / most) * 96))} height="8" />
              </svg>
              {String(w.runs)}
            </span>,
            String(w.failed),
            share(lang, w.failureRate),
          ])}
        />
      )}
      {hidden && <p className="flow-notes">{text(lang, "figures.dashFew")}</p>}
      {usage !== null && usage.runsWithCalls > 0 && (
        <div className="flow-figures-part">
          <h3 className={classes.h3}>{text(lang, "figures.usage")}</h3>
          <Dl
            items={[
              [text(lang, "figures.usageRuns"), String(usage.runsWithCalls)],
              [text(lang, "figures.tokens"), usage.tokens.toLocaleString(lang)],
              [text(lang, "figures.tokensPerRun"), usage.tokensPerRun === null ? "–" : usage.tokensPerRun.toLocaleString(lang, { maximumFractionDigits: 1 })],
              [text(lang, "figures.cost"), usage.cost === null ? text(lang, "figures.costUnknown") : money(lang, usage.cost)],
              [text(lang, "figures.costPerRun"), money(lang, usage.costPerRun)],
            ]}
          />
        </div>
      )}
    </>
  );
}

function duration(lang: Language, seconds: number | null): string {
  if (seconds === null) {
    return "–";
  }
  if (seconds < 120) {
    return text(lang, "figures.seconds", { n: String(Math.round(seconds)) });
  }
  if (seconds < 7200) {
    return text(lang, "figures.minutes", { n: String(Math.round(seconds / 60)) });
  }
  return text(lang, "figures.hours", { n: (seconds / 3600).toLocaleString(lang, { maximumFractionDigits: 1 }) });
}

export function WorkflowFigures({ lang, workflow, read = readFigures }: { readonly lang: Language; readonly workflow: string; readonly read?: typeof readFigures }): ReactElement {
  const [days, setDays] = useState<Period>(30);
  const [figures, setFigures] = useState<Figures | "forbidden" | null | undefined>(undefined);
  useEffect(() => {
    let live = true;
    setFigures(undefined);
    void read(workflow, days).then((found) => {
      if (live) {
        setFigures(found);
      }
    });
    return () => {
      live = false;
    };
  }, [read, workflow, days]);
  return (
    <section className="flow-figures" aria-labelledby="flow-figures-title">
      <h2 id="flow-figures-title" className={classes.h3}>
        {text(lang, "figures.title")}
      </h2>
      <p className="flow-notes">{text(lang, "figures.privacy")}</p>
      {/* Without figures to show, a period to choose means nothing. */}
      {typeof figures === "object" && figures !== null && (
      <div className={classes.field}>
        <label htmlFor="flow-figures-days">{text(lang, "figures.period")}</label>
        <select id="flow-figures-days" value={days} onChange={(e) => setDays(Number(e.target.value) as Period)}>
          {PERIODS.map((d) => (
            <option key={d} value={d}>
              {text(lang, "figures.days", { n: String(d) })}
            </option>
          ))}
        </select>
      </div>
      )}
      {figures === "forbidden" && (
        <Alert tone="info">
          <Message>{text(lang, "figures.none")}</Message>
        </Alert>
      )}
      {figures === null && (
        <Alert tone="error">
          <Message>{text(lang, "figures.unreadable")}</Message>
        </Alert>
      )}
      {typeof figures === "object" && figures !== null && (
        <>
          <Dl
            items={[
              [text(lang, "figures.runs"), String(figures.runs)],
              [text(lang, "figures.succeeded"), String(figures.succeeded)],
              [text(lang, "figures.failed"), String(figures.failed)],
              [text(lang, "figures.open"), String(figures.open)],
              [text(lang, "figures.failureRate"), share(lang, figures.failureRate)],
              [text(lang, "figures.median"), duration(lang, figures.medianSeconds)],
              [text(lang, "figures.p90"), duration(lang, figures.p90Seconds)],
              [
                text(lang, "figures.saved"),
                figures.hoursSaved === null ? text(lang, "figures.savedUnknown") : text(lang, "figures.hours", { n: figures.hoursSaved.toLocaleString(lang, { maximumFractionDigits: 1 }) }),
              ],
            ]}
          />
          {figures.hoursSaved !== null && figures.minutesSaved !== null && (
            <p>{text(lang, "figures.savedHow", { runs: String(figures.succeeded), minutes: figures.minutesSaved.toLocaleString(lang) })}</p>
          )}
          {!figures.enough && <p>{text(lang, "figures.few")}</p>}
          <Details lang={lang} figures={figures} />
        </>
      )}
    </section>
  );
}

/** The figures of every workflow the person may edit, together (GET /figures); null when there are none to show. */
export async function readOverallFigures(fetcher: Fetch = fetch): Promise<Figures | null> {
  const answer = await getJson(`/api/v1/figures?days=${OVERVIEW_DAYS}`, fetcher);
  return answer.status === 200 ? figuresOf(answer.body) : null;
}

const OVERVIEW_DAYS = 30;

/**
 * What the workflows of the person brought in the last 30 days, on the
 * overview: runs, how many succeeded, the share that failed and the time
 * saved. Nothing when flow-api gives no figures (no right, no answer): the
 * overview does not warn about what it only adds.
 */
export function OverallFigures({ lang, read = readOverallFigures }: { readonly lang: Language; readonly read?: () => Promise<Figures | null> }): ReactElement | null {
  const [figures, setFigures] = useState<Figures | null | undefined>(undefined);
  useEffect(() => {
    let live = true;
    void read().then((found) => {
      if (live) {
        setFigures(found);
      }
    });
    return () => {
      live = false;
    };
  }, [read]);
  if (figures === null || figures === undefined) {
    return null;
  }
  const rate = figures.failureRate;
  const items: readonly (readonly [string, string, (string | undefined)?])[] = [
    // Each card says in a few words what it counts (#66 study: terms explained).
    [text(lang, "overview.figures.runs"), figures.runs.toLocaleString(lang), text(lang, "overview.figures.runsMeans")],
    [text(lang, "figures.succeeded"), figures.succeeded.toLocaleString(lang), text(lang, "overview.figures.succeededMeans")],
    [
      text(lang, "figures.failureRate"),
      rate === null ? "–" : `${(rate * 100).toLocaleString(lang, { maximumFractionDigits: 1 })} %`,
      rate === null ? text(lang, "overview.figures.fewShort") : text(lang, "overview.figures.failedMeans"),
    ],
    [
      text(lang, "figures.saved"),
      figures.hoursSaved === null ? text(lang, "overview.figures.savedNone") : text(lang, "figures.hours", { n: figures.hoursSaved.toLocaleString(lang, { maximumFractionDigits: 1 }) }),
      figures.hoursSaved === null ? text(lang, "overview.figures.savedHow") : text(lang, "overview.figures.savedMeans"),
    ],
  ];
  return (
    <section className="flow-overview-figures" aria-labelledby="overview-figures-heading">
      <h2 id="overview-figures-heading">{text(lang, "overview.figures.title", { n: String(OVERVIEW_DAYS) })}</h2>
      <dl>
        {items.map(([term, value, note]) => (
          <div key={term} className={classes.card}>
            <dt>{term}</dt>
            <dd>
              <span className="flow-overview-figure">{value}</span>
              {note !== undefined && <span className="flow-overview-figure-note">{note}</span>}
            </dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
