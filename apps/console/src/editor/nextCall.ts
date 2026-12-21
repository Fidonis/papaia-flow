// "Nächsten Aufruf abwarten" (ADR 0188): the trial form of a workflow started
// by a webhook waits for the next real call and takes the input of the run
// that call started. Nothing of the receiver changes: the call is verified
// and runs as always, and the input is read from that run through the run
// view, so the payload view of flow-api decides whether the person may have
// it. The input stays in the form only; it is never stored.

import { readRun } from "../runs";
import type { Definition } from "./structure";

type Fetch = (input: string, init?: RequestInit) => Promise<Response>;

/** How long a recording waits at most. */
export const RECORDING_MS = 10 * 60 * 1000;
/** Pause between two looks at the run list. */
export const RECORDING_PAUSE_MS = 5000;

const WEBHOOK = /^(webhook|webhook\/receive)@\d+$/;

export type NextCall =
  | { readonly kind: "ok"; readonly input: Record<string, unknown>; readonly runId: number }
  /** A run came, but the person may not see its payload in full. */
  | { readonly kind: "hidden"; readonly runId: number }
  | { readonly kind: "none" }
  | { readonly kind: "stopped" };

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/** Whether the definition is started by a webhook: only then can a call be recorded. */
export function startedByWebhook(definition: Definition): boolean {
  const spec = isRecord(definition.spec) ? definition.spec : {};
  const triggers = Array.isArray(spec.triggers) ? spec.triggers : [];
  return triggers.some((t) => isRecord(t) && typeof t.type === "string" && WEBHOOK.test(t.type));
}

/** The oldest run of the workflow started at or after `since`; null for none yet. */
async function firstRunSince(workflow: string, since: Date, fetcher: Fetch): Promise<number | null> {
  const params = new URLSearchParams({ workflow, since: since.toISOString(), limit: "20" });
  try {
    const answer = await fetcher(`/api/v1/runs?${params.toString()}`, {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
    if (answer.status !== 200) {
      return null;
    }
    const body: unknown = await answer.json();
    if (!isRecord(body) || !Array.isArray(body.runs)) {
      return null;
    }
    const ids = body.runs
      .map((r: unknown) => (isRecord(r) && typeof r.run_id === "number" ? r.run_id : null))
      .filter((id): id is number => id !== null);
    return ids.length === 0 ? null : Math.min(...ids);
  } catch {
    return null;
  }
}

/**
 * Waits for the next run of the workflow, at most RECORDING_MS, and gives
 * its input when the person may see it in full. `signal` stops the wait.
 */
export async function awaitNextCall(
  workflow: string,
  signal: AbortSignal,
  fetcher: Fetch = fetch,
  now: () => number = Date.now,
  pause: (ms: number) => Promise<void> = (ms) => new Promise((done) => setTimeout(done, ms)),
): Promise<NextCall> {
  const since = new Date(now());
  const end = since.getTime() + RECORDING_MS;
  while (now() < end) {
    if (signal.aborted) {
      return { kind: "stopped" };
    }
    const runId = await firstRunSince(workflow, since, fetcher);
    if (runId !== null) {
      const answer = await readRun(String(runId), fetcher);
      if (answer.kind === "found" && answer.run.payloadView === "full" && isRecord(answer.run.input)) {
        return { kind: "ok", input: answer.run.input, runId };
      }
      return { kind: "hidden", runId };
    }
    await pause(RECORDING_PAUSE_MS);
  }
  return signal.aborted ? { kind: "stopped" } : { kind: "none" };
}
