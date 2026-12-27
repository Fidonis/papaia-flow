// The library of workflows and its shares over flow-api (FL-03, ADR 0156).
// The browser calls /api/v1 with the session cookie; flow-api adds the
// person's token and checks every right. A writing call carries the session's
// synchronizer token in X-Flow-CSRF and a fresh Idempotency-Key.

export const STATUSES = ["draft", "in_review", "approved", "active", "rejected", "archived"] as const;
export type Status = (typeof STATUSES)[number];
export const LEVELS = ["run", "edit", "review"] as const;
export type Level = (typeof LEVELS)[number];

export interface LastRun {
  readonly run_id: number;
  readonly state: string;
  readonly started_at: string;
}

export interface Item {
  readonly workflow: string;
  readonly title: string;
  readonly description: string;
  /** The symbol of the workflow, one of WORKFLOW_ICONS; absent from an older flow-api. */
  readonly icon?: string;
  readonly status: Status;
  readonly triggers: readonly string[];
  readonly last_run: LastRun | null;
  readonly owner: string;
  /** flow-api: the owner's name of the directory, else the user name, else the id. */
  readonly owner_name?: string;
  readonly folder: string;
  /** The tags of the workflow: the labels of its definition (#63). */
  readonly tags?: readonly string[];
  /** flow-api: whether the caller may submit the draft for review now (FLOW-092). */
  readonly may_submit?: boolean;
  /** flow-api: whether the caller may move or copy it, by the own right on its folder (ADR 0210). */
  readonly may_edit?: boolean;
  /** flow-api: whether a version of it runs today, also while a newer one is in review (ADR 0210). */
  readonly has_active?: boolean;
  /** flow-api: the reviewed release that waits to be activated (status approved; round 2, no. 10). */
  readonly approved_release?: number;
  /** flow-api: why not, one code of the closed list of submitApi.REASONS. */
  readonly reason?: string | null;
}

export interface Listing {
  readonly workflows: readonly Item[];
  readonly folders: readonly string[];
}

export interface Filter {
  readonly q: string;
  readonly status: Status | "";
  readonly trigger: string;
  readonly folder: string;
  readonly tag?: string;
}

export interface ShareRequest {
  readonly workflow: string;
  readonly kind: "person" | "group";
  readonly subject: string;
  readonly level: Level;
  readonly until: string | null;
}

/** `nobody`: the share stands, but the directory knows no member of the group yet. */
export type Outcome = { readonly ok: true; readonly nobody?: true } | { readonly ok: false; readonly code: string; readonly text: string };

type Fetch = (input: string, init?: RequestInit) => Promise<Response>;

const API = "/api/v1";

// The check folder of the smoke (FLO-20-A3, ADR 0176). flow-api leaves it out
// of the library; the console never asks for it and drops it besides, so no
// view, filter or search shows it or its workflows.
export const CHECK_FOLDER = "/pruefordner";

function inCheckFolder(folder: string): boolean {
  return folder === CHECK_FOLDER || folder.startsWith(CHECK_FOLDER + "/");
}

/** The listing without the check folder and its workflows. */
export function withoutCheckFolder(listing: Listing): Listing {
  return {
    workflows: listing.workflows.filter((w) => !inCheckFolder(w.folder)),
    folders: listing.folders.filter((f) => !inCheckFolder(f)),
  };
}

/** The query string of a filter; empty fields are left out. */
export function query(filter: Filter): string {
  const params = new URLSearchParams();
  for (const [name, value] of Object.entries(filter)) {
    if (typeof value === "string" && value !== "") {
      params.set(name, value);
    }
  }
  const text = params.toString();
  return text === "" ? "" : "?" + text;
}

/** The library as the caller may see it; null when flow-api does not answer. */
export async function readLibrary(filter: Filter, fetcher: Fetch = fetch): Promise<Listing | null> {
  try {
    const answer = await fetcher(API + "/library" + query(filter), {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
    if (answer.status !== 200) {
      return null;
    }
    const body = (await answer.json()) as Partial<Listing>;
    return withoutCheckFolder({
      workflows: Array.isArray(body.workflows) ? body.workflows : [],
      folders: Array.isArray(body.folders) ? body.folders : [],
    });
  } catch {
    return null;
  }
}

/** Runs of one workflow in the last 30 days and the share that failed (null below five runs). */
export interface RunFigures {
  readonly runs: number;
  readonly failureRate: number | null;
}

/** The days the columns of the library count. */
export const LIBRARY_DAYS = 30;

/** Runs and failed share per workflow from `GET /figures` (#66 study);
 * empty when flow-api gives none, as for a person without the right. */
export async function readLibraryFigures(fetcher: Fetch = fetch): Promise<ReadonlyMap<string, RunFigures>> {
  const found = new Map<string, RunFigures>();
  try {
    const answer = await fetcher(`${API}/figures?days=${LIBRARY_DAYS}`, {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
    if (answer.status !== 200) {
      return found;
    }
    const body = (await answer.json()) as { each?: unknown };
    for (const raw of Array.isArray(body.each) ? body.each : []) {
      const row = raw as { workflow?: unknown; runs?: unknown; failure_rate?: unknown };
      if (typeof row.workflow === "string" && typeof row.runs === "number" && Number.isInteger(row.runs) && row.runs >= 0) {
        const rate = typeof row.failure_rate === "number" && row.failure_rate >= 0 && row.failure_rate <= 1 ? row.failure_rate : null;
        found.set(row.workflow, { runs: row.runs, failureRate: rate });
      }
    }
  } catch {
    return new Map();
  }
  return found;
}

function key(): string {
  return globalThis.crypto.randomUUID();
}

/** Share a workflow; the refusal carries the code and the text flow-api chose. */
export async function share(request: ShareRequest, csrf: string, fetcher: Fetch = fetch): Promise<Outcome> {
  const body: Record<string, string> = {
    workflow: request.workflow,
    kind: request.kind,
    subject: request.subject.trim(),
    level: request.level,
  };
  if (request.until !== null) {
    body.until = request.until;
  }
  try {
    const answer = await fetcher(API + "/shares", {
      method: "POST",
      credentials: "same-origin",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
        "Idempotency-Key": key(),
        "X-Flow-CSRF": csrf,
      },
      body: JSON.stringify(body),
    });
    if (answer.status === 201) {
      const made = (await answer.json().catch(() => ({}))) as { nobody_known?: unknown };
      return made.nobody_known === true ? { ok: true, nobody: true } : { ok: true };
    }
    const problem = (await answer.json()) as { code?: unknown; title?: unknown };
    return {
      ok: false,
      code: typeof problem.code === "string" ? problem.code : "",
      text: typeof problem.title === "string" ? problem.title : "",
    };
  } catch {
    return { ok: false, code: "", text: "" };
  }
}

/** The end of a share from a date field (yyyy-mm-dd): the end of that day in the browser's time zone. */
export function endOfDay(date: string): string | null {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) {
    return null;
  }
  const [year, month, day] = date.split("-").map(Number) as [number, number, number];
  return new Date(year, month - 1, day, 23, 59, 59).toISOString();
}

/** One share of a workflow: who may do what, and until when. */
export interface Share {
  readonly id: number;
  readonly kind: "person" | "group";
  /** The person's id or the group's path. */
  readonly subject: string;
  readonly level: Level;
  /** ISO 8601, or null for a share without an end. */
  readonly until: string | null;
}

function isShare(raw: unknown): raw is Share {
  const s = raw as Partial<Share> | null;
  return (
    typeof s === "object" &&
    s !== null &&
    typeof s.id === "number" &&
    (s.kind === "person" || s.kind === "group") &&
    typeof s.subject === "string" &&
    (s.level === "run" || s.level === "edit" || s.level === "review") &&
    (s.until === null || s.until === undefined || typeof s.until === "string")
  );
}

/** The shares of one workflow, ended ones included; null when flow-api does not answer or refuses. */
export async function readShares(workflow: string, fetcher: Fetch = fetch): Promise<readonly Share[] | null> {
  try {
    const answer = await fetcher(`${API}/shares?workflow=${encodeURIComponent(workflow)}`, {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
    if (answer.status !== 200) {
      return null;
    }
    const body = (await answer.json()) as { readonly shares?: unknown };
    return Array.isArray(body.shares) ? body.shares.filter(isShare).map((s) => ({ id: s.id, kind: s.kind, subject: s.subject, level: s.level, until: s.until ?? null })) : null;
  } catch {
    return null;
  }
}

/** End a share; it ends with the person's next request. */
export async function revokeShare(id: number, csrf: string, fetcher: Fetch = fetch): Promise<Outcome> {
  try {
    const answer = await fetcher(`${API}/shares/${id}/revoke`, {
      method: "POST",
      credentials: "same-origin",
      headers: { Accept: "application/json", "Content-Type": "application/json", "Idempotency-Key": key(), "X-Flow-CSRF": csrf },
      body: "{}",
    });
    if (answer.status === 200) {
      return { ok: true };
    }
    const problem = (await answer.json()) as { code?: unknown; title?: unknown };
    return { ok: false, code: typeof problem.code === "string" ? problem.code : "", text: typeof problem.title === "string" ? problem.title : "" };
  } catch {
    return { ok: false, code: "", text: "" };
  }
}
