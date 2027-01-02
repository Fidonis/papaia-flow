// What runs send to the collector of traces (ADR 0240): for the installation
// or, with `workflow`, for one workflow. flow-api answers 404 while the
// installation has no collector, and the console then shows nothing.
import type { Language } from "@papaia/kit";
import { getJson, postJson, type Fetch } from "./api";

export const TRACE_MODES = ["quality", "off"] as const;
export type Mode = (typeof TRACE_MODES)[number];

export interface TraceMode {
  readonly mode: Mode;
  /** The whole installation is off, whatever the workflow says. */
  readonly installationOff: boolean;
  readonly mayChange: boolean;
  /** Traces of erased runs the collector still has (ADR 0243). */
  readonly openDeletions: number;
}

export type ModeSaved = { readonly ok: true; readonly value: TraceMode } | { readonly ok: false; readonly text: string };

function address(workflow: string | undefined): string {
  return workflow === undefined ? "/api/v1/trace-mode" : `/api/v1/workflows/${encodeURIComponent(workflow)}/trace-mode`;
}

function read(body: Record<string, unknown>): TraceMode | null {
  if (body.mode !== "off" && body.mode !== "quality") {
    return null;
  }
  return {
    mode: body.mode,
    installationOff: body.installation === "off",
    mayChange: body.may_change !== false,
    openDeletions: typeof body.open_deletions === "number" ? body.open_deletions : 0,
  };
}

export async function traceMode(lang: Language, workflow?: string, fetcher?: Fetch): Promise<TraceMode | null> {
  const answer = await getJson(address(workflow), fetcher, lang);
  return answer.status === 200 ? read(answer.body) : null;
}

export async function saveTraceMode(mode: Mode, csrf: string, lang: Language, workflow?: string, fetcher?: Fetch): Promise<ModeSaved> {
  const answer = await postJson(address(workflow), { mode }, csrf, undefined, fetcher, lang);
  const value = answer.status === 200 ? read(answer.body) : null;
  return value !== null ? { ok: true, value } : { ok: false, text: typeof answer.body.title === "string" ? answer.body.title : "" };
}
