// Whether debug can record what is entered here (ADR 0246), as flow-api says.
import { getJson, type Fetch } from "./api";

/** What an input goes to: a workflow that is started, a task or a run. */
export type NoticeTarget = { readonly workflow: string } | { readonly task: string } | { readonly run: string };

export interface DebugNotice {
  /** The releases the notice is for. */
  readonly ids: readonly number[];
  readonly until: string;
  readonly secondsLeft: number;
  /** The limit of the release; the text does not name it, but a new one is a new notice. */
  readonly maxClass: string;
}

export interface NoticeAnswer {
  readonly notice: DebugNotice | null;
  /** Of a run: recorded with content, with measurements only, or null without debug. */
  readonly content: boolean | null;
  /** When to ask again; null while the installation cannot have debug. */
  readonly againS: number | null;
}

function notice(raw: unknown): DebugNotice | null {
  const n = raw as Record<string, unknown> | null;
  if (typeof n !== "object" || n === null || !Array.isArray(n.ids) || typeof n.until !== "string" || typeof n.seconds_left !== "number") {
    return null;
  }
  const ids = n.ids.filter((id): id is number => Number.isSafeInteger(id));
  return ids.length === 0 || n.seconds_left <= 0 ? null : { ids, until: n.until, secondsLeft: n.seconds_left, maxClass: String(n.max_class) };
}

/** undefined: no answer now; what was known stays until its end. null: nothing for this person. */
export async function readNotice(target: NoticeTarget, fetcher?: Fetch): Promise<NoticeAnswer | null | undefined> {
  const answer = await getJson(`/api/v1/debug-notice?${new URLSearchParams(target).toString()}`, fetcher);
  if (answer.status !== 200) {
    return answer.status >= 400 && answer.status < 500 ? null : undefined;
  }
  const { content, again_s: again } = answer.body;
  return {
    notice: notice(answer.body.notice),
    content: typeof content === "boolean" ? content : null,
    againS: typeof again === "number" && again > 0 ? again : null,
  };
}
