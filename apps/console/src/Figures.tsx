// Figures of one workflow for its authors (#63): runs by outcome, the share
// that failed, durations and the time saved over 7, 30 or 90 days. Counts
// only; shares and durations appear from five runs on.

import { useEffect, useState, type ReactElement } from "react";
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
  readonly enough: boolean;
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
    enough: b.enough === true,
  };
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
  const rate = typeof figures === "object" && figures !== null ? figures.failureRate : null;
  return (
    <section className="flow-figures" aria-labelledby="flow-figures-title">
      <h2 id="flow-figures-title" className={classes.h3}>
        {text(lang, "figures.title")}
      </h2>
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
              [text(lang, "figures.failureRate"), rate === null || rate === undefined ? "–" : `${(rate * 100).toLocaleString(lang, { maximumFractionDigits: 1 })} %`],
              [text(lang, "figures.median"), duration(lang, figures.medianSeconds)],
              [text(lang, "figures.p90"), duration(lang, figures.p90Seconds)],
              [
                text(lang, "figures.saved"),
                figures.hoursSaved === null ? text(lang, "figures.savedUnknown") : text(lang, "figures.hours", { n: figures.hoursSaved.toLocaleString(lang, { maximumFractionDigits: 1 }) }),
              ],
            ]}
          />
          {!figures.enough && <p>{text(lang, "figures.few")}</p>}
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
    [text(lang, "overview.figures.runs"), figures.runs.toLocaleString(lang)],
    [text(lang, "figures.succeeded"), figures.succeeded.toLocaleString(lang)],
    [text(lang, "figures.failureRate"), rate === null ? "–" : `${(rate * 100).toLocaleString(lang, { maximumFractionDigits: 1 })} %`, rate === null ? text(lang, "overview.figures.fewShort") : undefined],
    [
      text(lang, "figures.saved"),
      figures.hoursSaved === null ? "–" : text(lang, "figures.hours", { n: figures.hoursSaved.toLocaleString(lang, { maximumFractionDigits: 1 }) }),
      figures.hoursSaved === null ? text(lang, "overview.figures.savedHow") : undefined,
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
