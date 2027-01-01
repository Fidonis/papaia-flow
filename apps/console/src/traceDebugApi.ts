// Debug of the traces of a workflow (ADR 0241) as flow-api gives and takes it.
// It answers 404 while the installation cannot have it and 403 to everybody who
// neither asks for it nor releases it; the console then shows nothing.
import type { Language } from "@papaia/kit";
import { getJson, postJson, type Answer, type Fetch } from "./api";

export const ENDED = ["declined", "lapsed", "hand", "expired", "four_eyes", "unreadable", "off", "restore"] as const;
export type Ended = (typeof ENDED)[number];

export interface DebugRequest {
  readonly id: number;
  readonly state: "open" | "active" | "declined" | "ended";
  readonly reason: string | null;
  /** Null once the data of that person was erased. */
  readonly requestedBy: string | null;
  readonly requestedAt: string;
  readonly approvedBy: string | null;
  readonly approvedAt: string | null;
  readonly selfApproved: boolean;
  readonly expiresAt: string | null;
  /** The version that was active at the release. */
  readonly approvedVersion: string | null;
  readonly ended: Ended | null;
}

export interface TraceDebug {
  /** False while the traces are off. */
  readonly available: boolean;
  readonly fourEyes: boolean;
  readonly mayRequest: boolean;
  readonly mayApprove: boolean;
  /** The version that is active now. */
  readonly version: string | null;
  readonly latest: DebugRequest | null;
}

export type DebugAction = { readonly kind: "request"; readonly reason: string } | { readonly kind: "approve"; readonly id: number } | { readonly kind: "end"; readonly id: number; readonly released: boolean };
export type DebugAnswer = { readonly ok: true } | { readonly ok: false; readonly text: string };

function words(value: unknown): string | null {
  return typeof value === "string" && value !== "" ? value : null;
}

function request(raw: unknown): DebugRequest | null {
  const r = raw as Record<string, unknown> | null;
  if (typeof r !== "object" || r === null || typeof r.id !== "number") {
    return null;
  }
  const state = r.state === "open" || r.state === "active" || r.state === "declined" ? r.state : "ended";
  return {
    id: r.id,
    state,
    reason: words(r.reason),
    requestedBy: words(r.requested_by),
    requestedAt: words(r.requested_at) ?? "",
    approvedBy: words(r.approved_by),
    approvedAt: words(r.approved_at),
    selfApproved: r.self_approved === true,
    expiresAt: words(r.expires_at),
    approvedVersion: words(r.approved_version),
    ended: ENDED.find((e) => e === r.ended) ?? null,
  };
}

function read(answer: Answer): TraceDebug | null {
  const body = answer.body;
  if (answer.status !== 200) {
    return null;
  }
  return {
    available: body.available === true,
    fourEyes: body.four_eyes !== false,
    mayRequest: body.may_request === true,
    mayApprove: body.may_approve === true,
    version: words(body.version),
    latest: request(body.latest),
  };
}

function address(workflow: string): string {
  return `/api/v1/workflows/${encodeURIComponent(workflow)}/trace-debug`;
}

export async function traceDebug(lang: Language, workflow: string, fetcher?: Fetch): Promise<TraceDebug | null> {
  return read(await getJson(address(workflow), fetcher, lang));
}

/** The answer to a change names neither the reason nor a person; read anew after it. */
export async function changeTraceDebug(action: DebugAction, csrf: string, lang: Language, workflow: string, fetcher?: Fetch): Promise<DebugAnswer> {
  const path = address(workflow);
  const [to, body] =
    action.kind === "request"
      ? [path, { reason: action.reason }]
      : action.kind === "approve"
        ? [`${path}/${String(action.id)}/approval`, {}]
        : [`${path}/${String(action.id)}/end`, { released: action.released }];
  const answer = await postJson(to, body, csrf, undefined, fetcher, lang);
  const done = answer.status === 200 || answer.status === 201;
  return done ? { ok: true } : { ok: false, text: words(answer.body.title) ?? "" };
}
