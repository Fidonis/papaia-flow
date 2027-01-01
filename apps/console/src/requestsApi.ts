// Requests for workflows over flow-api (issue 290, ADR 0235). A person asks
// in papaia Studio; the people who build workflows see the inbox here and
// accept, decline with a reason or link the workflow that answers it.
import { getJson, postJson, type Fetch } from "./api";

export const REQUEST_STATES = ["open", "accepted", "declined", "done"] as const;
export type RequestState = (typeof REQUEST_STATES)[number];
export type Decision = "accept" | "decline" | "link";
/** The longest reason flow-api keeps (workflow_requests.REASON_MAX). */
export const REASON_MAX = 500;

export interface WorkflowRequest {
  readonly id: number;
  readonly title: string;
  readonly description: string;
  readonly appRef: string | null;
  readonly origin: string | null;
  readonly state: RequestState;
  readonly reason: string | null;
  /** The linked workflow, only where the caller may see it. */
  readonly workflow: { readonly name: string; readonly title: string } | null;
  readonly createdAt: string | null;
  readonly decidedAt: string | null;
  /** The requester's display name; the inbox only. */
  readonly requestedBy: string;
  readonly decidedBy: string;
}

export type Inbox =
  | { readonly kind: "ok"; readonly requests: readonly WorkflowRequest[]; readonly open: number }
  | { readonly kind: "refused" }
  | { readonly kind: "failed" };

export type Decided = { readonly ok: true } | { readonly ok: false; readonly code: string; readonly text: string };

function str(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function orNull(value: unknown): string | null {
  return typeof value === "string" && value !== "" ? value : null;
}

/** One row of flow-api's answer, or null where it is not one. */
export function requestOf(raw: unknown): WorkflowRequest | null {
  if (typeof raw !== "object" || raw === null) {
    return null;
  }
  const row = raw as Record<string, unknown>;
  const state = row.state;
  if (typeof row.id !== "number" || typeof row.title !== "string" || !REQUEST_STATES.includes(state as RequestState)) {
    return null;
  }
  const linked = row.workflow;
  let workflow: WorkflowRequest["workflow"] = null;
  if (typeof linked === "object" && linked !== null) {
    const { name, title } = linked as Record<string, unknown>;
    if (typeof name === "string" && name !== "") {
      workflow = { name, title: str(title) || name };
    }
  }
  return {
    id: row.id,
    title: row.title,
    description: str(row.description),
    appRef: orNull(row.app_ref),
    origin: orNull(row.origin),
    state: state as RequestState,
    reason: orNull(row.reason),
    workflow,
    createdAt: orNull(row.created_at),
    decidedAt: orNull(row.decided_at),
    requestedBy: str(row.requested_by_name) || str(row.requested_by),
    decidedBy: str(row.decided_by_name),
  };
}

function rows(body: Record<string, unknown>): WorkflowRequest[] {
  const listed = Array.isArray(body.requests) ? (body.requests as unknown[]) : [];
  return listed.flatMap((raw) => {
    const row = requestOf(raw);
    return row === null ? [] : [row];
  });
}

/** The inbox: undecided requests, or all with `all`. Refused for a person who does not build workflows. */
export async function readInbox(all: boolean, fetcher: Fetch = fetch): Promise<Inbox> {
  const got = await getJson(`/api/v1/workflow-requests${all ? "?state=all" : ""}`, fetcher);
  if (got.status === 403) {
    return { kind: "refused" };
  }
  if (got.status !== 200) {
    return { kind: "failed" };
  }
  return { kind: "ok", requests: rows(got.body), open: typeof got.body.open === "number" ? got.body.open : 0 };
}

/** The signed-in person's own requests, or null when flow-api did not answer. */
export async function readMine(fetcher: Fetch = fetch): Promise<readonly WorkflowRequest[] | null> {
  const got = await getJson("/api/v1/me/workflow-requests", fetcher);
  return got.status === 200 ? rows(got.body) : null;
}

export async function decide(
  id: number,
  decision: Decision,
  extra: { readonly reason?: string; readonly workflow?: string },
  csrf: string,
  fetcher: Fetch = fetch,
  lang?: string,
): Promise<Decided> {
  const body: Record<string, string> = { decision };
  if (extra.reason !== undefined && extra.reason.trim() !== "") {
    body.reason = extra.reason.trim();
  }
  if (extra.workflow !== undefined) {
    body.workflow = extra.workflow;
  }
  const got = await postJson(`/api/v1/workflow-requests/${String(id)}/decision`, body, csrf, crypto.randomUUID(), fetcher, lang);
  if (got.status === 200) {
    return { ok: true };
  }
  return { ok: false, code: str(got.body.code), text: str(got.body.title) || str(got.body.detail) };
}
