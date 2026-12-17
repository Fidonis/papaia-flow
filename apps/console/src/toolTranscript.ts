// The rounds of a model with tools (llm.tools@1, ADR 0192) as the run view
// shows them. Each round is the step `<id>[r]/model`, each call it asked
// for the step `<id>[r]/call[i]`, with `<id>[r]/call[i]/approve` before a
// tool that writes. Only the step records the page already has are read,
// so the payload view of the run decides what can be seen: without the
// payload the rounds are named, their content is not.

import type { RunStep } from "./runs";

export type CallState = "called" | "failed" | "notCalled" | "waiting";

export interface CallView {
  readonly name: string;
  readonly state: CallState;
}

export interface RoundView {
  readonly text: string | null;
  /** Null: the content of the round is withheld. */
  readonly calls: readonly CallView[] | null;
}

export interface Transcript {
  readonly step: string;
  readonly rounds: readonly RoundView[];
}

const ROUND = /^(.+)\[(\d+)\]\/model$/;
const SHOWN_CALLS = 20;

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function asked(output: unknown): readonly string[] | null {
  if (!isRecord(output)) {
    return null;
  }
  const raw = Array.isArray(output.tool_calls) ? output.tool_calls : [];
  return raw
    .slice(0, SHOWN_CALLS)
    .map((c: unknown) => (isRecord(c) && typeof c.name === "string" ? c.name.slice(0, 64) : "?"));
}

function stateOf(byId: ReadonlyMap<string, RunStep>, base: string, later: boolean): CallState {
  const call = byId.get(base);
  if (call !== undefined) {
    if (call.status === "succeeded") {
      return "called";
    }
    return call.status === "failed" ? "failed" : "waiting";
  }
  const approve = byId.get(`${base}/approve`);
  if (approve !== undefined && approve.status !== "succeeded" && approve.status !== "failed") {
    return "waiting";
  }
  // Refused by the check, or not approved: the walk moved on without it.
  return later || approve !== undefined ? "notCalled" : "waiting";
}

/** The rounds of every model with tools in the run, in the order they ran. */
export function transcripts(steps: readonly RunStep[], ended: boolean): Transcript[] {
  const byId = new Map(steps.map((s) => [s.id, s]));
  const rounds = new Map<string, number[]>();
  for (const s of steps) {
    const m = ROUND.exec(s.id);
    if (m !== null) {
      const list = rounds.get(m[1] as string) ?? [];
      list.push(Number(m[2]));
      rounds.set(m[1] as string, list);
    }
  }
  return [...rounds.entries()].map(([step, numbers]) => {
    const sorted = [...numbers].sort((a, b) => a - b);
    const last = sorted[sorted.length - 1] ?? 0;
    return {
      step,
      rounds: sorted.map((r) => {
        const output = byId.get(`${step}[${r}]/model`)?.output;
        const names = asked(output);
        const text = isRecord(output) && typeof output.text === "string" && output.text !== "" ? output.text : null;
        return {
          text,
          calls:
            names === null
              ? null
              : names.map((name, i) => ({
                  name,
                  state: stateOf(byId, `${step}[${r}]/call[${i}]`, r < last || ended),
                })),
        };
      }),
    };
  });
}
