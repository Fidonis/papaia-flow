// The caller's own notifications (ADR 0113) as the console shows them, read
// from flow-api with the session. flow-api decides what the person sees: one
// that is not theirs is "not found", and a deputy reads that there is a
// message, not its text. Title and text are plain text.
import { getJson, postJson, type Fetch } from "./api";

export interface Notice {
  readonly id: number;
  readonly title: string;
  readonly text: string;
  readonly workflow: string;
  readonly createdAt: string | null;
  readonly urgent: boolean;
  readonly read: boolean;
  /** Nobody the workflow names was found; the person gets it as the one who started the run. */
  readonly nobody: boolean;
  /** flow-api holds the text back from this person. */
  readonly withheld: boolean;
  /** The page that asks for something (a task, a version); null when the notice is all there is. */
  readonly target: string | null;
}

export type NoticeAnswer =
  | { readonly kind: "found"; readonly notice: Notice }
  | { readonly kind: "hidden" }
  | { readonly kind: "signed-out" }
  | { readonly kind: "unreachable" };

const PATH = "/api/v1/me/notifications";
const TARGET = /^\/tasks\/[a-z]{1,20}\/[0-9]{1,18}$/;
const WORKFLOW = /^[a-z][a-z0-9-]{0,62}$/;

/** What the button of the notice opens. A message links to the notice itself; from
 * there a request for debug leads to the page where it is released (ADR 0246). */
function target(row: Record<string, unknown>): string | null {
  if (row.kind === "trace_debug") {
    return typeof row.workflow === "string" && WORKFLOW.test(row.workflow) ? `/workflows/${row.workflow}/debug` : null;
  }
  return typeof row.href === "string" && TARGET.test(row.href) ? row.href : null;
}

export function parseNotice(value: unknown): Notice | null {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return null;
  }
  const row = value as Record<string, unknown>;
  if (typeof row.id !== "number" || !Number.isInteger(row.id) || row.id < 1 || typeof row.title !== "string" || typeof row.text !== "string") {
    return null;
  }
  return {
    id: row.id,
    title: row.title.slice(0, 200),
    text: row.text.slice(0, 4000),
    workflow: typeof row.workflow === "string" ? row.workflow.slice(0, 255) : "",
    createdAt: typeof row.created_at === "string" && !Number.isNaN(Date.parse(row.created_at)) ? row.created_at : null,
    urgent: row.urgency === "urgent",
    read: row.read === true,
    nobody: row.nobody_reached === true,
    withheld: row.withheld === true,
    target: target(row),
  };
}

export async function readNotice(id: string, fetcher: Fetch = fetch): Promise<NoticeAnswer> {
  try {
    const answer = await getJson(`${PATH}/${encodeURIComponent(id)}`, fetcher);
    if (answer.status === 401) {
      return { kind: "signed-out" };
    }
    if (answer.status === 404 || answer.status === 403) {
      return { kind: "hidden" };
    }
    const notice = answer.status === 200 ? parseNotice(answer.body) : null;
    return notice === null ? { kind: "unreachable" } : { kind: "found", notice };
  } catch {
    return { kind: "unreachable" };
  }
}

/** Mark a notice as read; whether flow-api kept it. */
export async function markRead(id: number, csrf: string, fetcher: Fetch = fetch): Promise<boolean> {
  try {
    return (await postJson(`${PATH}/${id}/read`, {}, csrf, undefined, fetcher)).status === 200;
  } catch {
    return false;
  }
}

export const PAGE_SIZE = 50;

/** One page of the person's notices, the newest first; "older" when there are more. Tasks are on their own page. */
export async function readNotices(before: number | null, fetcher: Fetch = fetch): Promise<{ readonly notices: readonly Notice[]; readonly older: boolean } | "signed-out" | "failed"> {
  try {
    const answer = await getJson(`${PATH}?tasks=false&limit=${PAGE_SIZE + 1}${before === null ? "" : `&before=${before}`}`, fetcher);
    if (answer.status === 401) {
      return "signed-out";
    }
    if (answer.status !== 200 || !Array.isArray(answer.body.notifications)) {
      return "failed";
    }
    const rows = answer.body.notifications.map(parseNotice).filter((n): n is Notice => n !== null);
    return { notices: rows.slice(0, PAGE_SIZE), older: answer.body.notifications.length > PAGE_SIZE };
  } catch {
    return "failed";
  }
}
