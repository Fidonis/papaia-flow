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

export async function readFigures(workflow: string, days: Period, fetcher: Fetch = fetch): Promise<Figures | null> {
  if (!NAME.test(workflow)) {
    return null;
  }
  const answer = await getJson(`/api/v1/workflows/${workflow}/figures?days=${days}`, fetcher);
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
    return text(lang, "figures.seconds", { n: String(Math.round(seconds)) });
  }
  if (seconds < 7200) {
    return text(lang, "figures.minutes", { n: String(Math.round(seconds / 60)) });
  }
  return text(lang, "figures.hours", { n: (seconds / 3600).toLocaleString(lang, { maximumFractionDigits: 1 }) });
}

export function WorkflowFigures({ lang, workflow, read = readFigures }: { readonly lang: Language; readonly workflow: string; readonly read?: typeof readFigures }): ReactElement {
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
    <section className="flow-figures" aria-labelledby="flow-figures-title">
      <h2 id="flow-figures-title" className={classes.h3}>
        {text(lang, "figures.title")}
      </h2>
      {/* Without figures to show, a period to choose means nothing. */}
      {figures !== null && (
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
      {figures === null && (
        <Alert tone="info">
          <Message>{text(lang, "figures.none")}</Message>
        </Alert>
      )}
      {figures !== null && figures !== undefined && (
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
