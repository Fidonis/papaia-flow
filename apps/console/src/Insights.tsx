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

export async function readInsights(workflow: string, days: Period, fetcher: Fetch = fetch): Promise<Figures | null> {
  if (!NAME.test(workflow)) {
    return null;
  }
  const answer = await getJson(`/api/v1/workflows/${workflow}/insights?days=${days}`, fetcher);
  if (answer.status !== 200) {
    return null;
  }
  const b = answer.body;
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
    return text(lang, "insights.seconds", { n: String(Math.round(seconds)) });
  }
  if (seconds < 7200) {
    return text(lang, "insights.minutes", { n: String(Math.round(seconds / 60)) });
  }
  return text(lang, "insights.hours", { n: (seconds / 3600).toLocaleString(lang, { maximumFractionDigits: 1 }) });
}

export function Insights({ lang, workflow, read = readInsights }: { readonly lang: Language; readonly workflow: string; readonly read?: typeof readInsights }): ReactElement {
  const [days, setDays] = useState<Period>(30);
  const [figures, setFigures] = useState<Figures | null | undefined>(undefined);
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
  const rate = figures?.failureRate;
  return (
    <section className="flow-insights" aria-labelledby="flow-insights-title">
      <h2 id="flow-insights-title" className={classes.h3}>
        {text(lang, "insights.title")}
      </h2>
      <div className={classes.field}>
        <label htmlFor="flow-insights-days">{text(lang, "insights.period")}</label>
        <select id="flow-insights-days" value={days} onChange={(e) => setDays(Number(e.target.value) as Period)}>
          {PERIODS.map((d) => (
            <option key={d} value={d}>
              {text(lang, "insights.days", { n: String(d) })}
            </option>
          ))}
        </select>
      </div>
      {figures === null && (
        <Alert tone="info">
          <Message>{text(lang, "insights.none")}</Message>
        </Alert>
      )}
      {figures !== null && figures !== undefined && (
        <>
          <Dl
            items={[
              [text(lang, "insights.runs"), String(figures.runs)],
              [text(lang, "insights.succeeded"), String(figures.succeeded)],
              [text(lang, "insights.failed"), String(figures.failed)],
              [text(lang, "insights.open"), String(figures.open)],
              [text(lang, "insights.failureRate"), rate === null || rate === undefined ? "–" : `${(rate * 100).toLocaleString(lang, { maximumFractionDigits: 1 })} %`],
              [text(lang, "insights.median"), duration(lang, figures.medianSeconds)],
              [text(lang, "insights.p90"), duration(lang, figures.p90Seconds)],
              [
                text(lang, "insights.saved"),
                figures.hoursSaved === null ? text(lang, "insights.savedUnknown") : text(lang, "insights.hours", { n: figures.hoursSaved.toLocaleString(lang, { maximumFractionDigits: 1 }) }),
              ],
            ]}
          />
          {!figures.enough && <p>{text(lang, "insights.few")}</p>}
        </>
      )}
    </section>
  );
}
