// Submitting a draft for review over flow-api (FL-06, FLO-07-A1, FLO-27-A4,
// FL-36). flow-api decides everything: the preview is the block `submission`
// of `POST /api/v1/workflows/plan`, computed with the rules of the submission
// itself; the console only shows it. The submission is `POST /api/v1/releases`
// with the definition, the change note and the deputy, under the session's
// synchronizer token. Answers are read field by field; what this module does
// not understand is left out, never shown raw.
import { getJson, postJson, type Fetch } from "./api";
import type { Change, Line } from "./releaseApi";

const API = "/api/v1";
const WORKFLOW = /^[a-z][a-z0-9-]{0,62}$/;
/** A person id as flow-api accepts it for a deputy (GV-18). */
export const PERSON = /^[\x21-\x7e]{1,255}$/;
export const NOTE_MAX = 500;

/** The closed list of reasons flow-api gives (FLOW-092). */
export const REASONS = [
  "no_edit_right",
  "deputy_missing",
  "class_outside_role",
  "service_account_not_selectable",
  "already_in_review",
  "definition_invalid",
  "review_not_needed",
  "no_draft",
] as const;
export type Reason = (typeof REASONS)[number];

/** The approval slots in the order of a release (SE-13, ADR 0073, ADR 0152). */
// "entry:1" and "entry:2": the persons the approval rules of the installation name (ADR 0218).
export const SLOT_ORDER = ["self", "reviewer", "entry:1", "entry:2", "data_owner", "dpo", "works_council", "service_account"] as const;
export type Slot = (typeof SLOT_ORDER)[number];
const LEVELS = new Set(["G", "T", "H", "K"]);

export interface Preview {
  readonly allowed: boolean;
  readonly reason: Reason | null;
  readonly level: "G" | "T" | "H" | "K" | null;
  readonly reasons: readonly string[];
  readonly slots: readonly Slot[];
  readonly deputyRequired: boolean;
  /** The deputy stored for the workflow, the default of the dialog. */
  readonly deputy: string | null;
  readonly fourEyes: boolean;
  /** Null: the caller may not see the active version (no compare). */
  readonly changes: readonly Change[] | null;
  readonly lines: readonly Line[] | null;
  readonly cut: boolean;
  /** Why the release check refused a draft that plans: flow-api's codes (and where they point). */
  readonly refused: readonly { readonly code: string; readonly path: string }[];
}

export interface SubmitRequest {
  readonly definition: string;
  readonly changeNote: string;
  /** Sent only when the workflow needs a deputy. */
  readonly deputy: string | null;
}

export type Submitted =
  | { readonly kind: "ok"; readonly id: number; readonly state: string; readonly createdAt: string; readonly slots: readonly Slot[] }
  | { readonly kind: "refused"; readonly status: number; readonly code: string; readonly title: string };

/** The newest release of a workflow as the editor shows it. */
export interface Latest {
  readonly id: number;
  readonly state: string;
  readonly createdAt: string;
  readonly slots: readonly Slot[];
  /** The roles that approved already; the release waits for the others. */
  readonly approved?: readonly Slot[];
  readonly rejectedBy: string | null;
  readonly rejectedAt: string | null;
  readonly rejectReason: string | null;
}

export interface SubmitApi {
  readonly preview: (definition: string, csrf: string) => Promise<Preview | null>;
  readonly submit: (request: SubmitRequest, csrf: string, lang: string) => Promise<Submitted>;
  readonly latest: (workflow: string) => Promise<Latest | null>;
  /** The stored definition of a workflow's newest version (library rows). */
  readonly stored: (workflow: string) => Promise<string | null>;
}

function str(value: unknown, max = 4096): string | null {
  return typeof value === "string" && value.length <= max ? value : null;
}

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

function list(value: unknown): readonly unknown[] {
  return Array.isArray(value) ? value : [];
}

export function isReason(value: unknown): value is Reason {
  return typeof value === "string" && (REASONS as readonly string[]).includes(value);
}

/** Known slots in the order of the release; unknown ones are left out. */
export function slotsOf(value: unknown): Slot[] {
  const named = new Set(list(value).filter((s): s is string => typeof s === "string"));
  return SLOT_ORDER.filter((s) => named.has(s));
}

function changesOf(value: unknown): Change[] | null {
  if (!Array.isArray(value)) {
    return null;
  }
  const out: Change[] = [];
  for (const raw of value) {
    const r = record(raw);
    const kind = str(r?.kind, 64);
    if (r !== null && kind !== null) {
      out.push({ kind, name: str(r.name) ?? "", from: String(r.from ?? ""), to: String(r.to ?? "") });
    }
  }
  return out;
}

function linesOf(value: unknown): Line[] | null {
  const compare = record(value);
  if (compare === null) {
    return null;
  }
  const out: Line[] = [];
  for (const raw of list(compare.lines)) {
    const r = record(raw);
    const op = str(r?.op, 1);
    const shown = str(r?.text);
    if ((op === "=" || op === "+" || op === "-") && shown !== null) {
      out.push({ op, text: shown });
    }
  }
  return out;
}

/** The block `submission` of a plan answer; null when it is missing. */
export function readPreview(body: Record<string, unknown>): Preview | null {
  const block = record(body.submission);
  if (block === null || typeof block.allowed !== "boolean") {
    return null;
  }
  const level = str(block.risk_level, 1);
  const deputy = str(block.deputy, 255);
  return {
    allowed: block.allowed && block.reason === null,
    // An unknown reason is shown as the most general one, never as allowed.
    reason: block.allowed && block.reason === null ? null : isReason(block.reason) ? block.reason : "definition_invalid",
    level: level !== null && LEVELS.has(level) ? (level as Preview["level"]) : null,
    reasons: list(block.risk_reasons).filter((r): r is string => typeof r === "string" && r.length <= 200),
    slots: slotsOf(block.slots),
    deputyRequired: block.deputy_required === true,
    deputy: deputy !== null && PERSON.test(deputy) ? deputy : null,
    fourEyes: block.four_eyes !== false,
    changes: changesOf(block.changes),
    lines: linesOf(block.compare),
    cut: record(block.compare)?.cut === true,
    refused: list(block.refused)
      .map((r) => record(r))
      .filter((r): r is Record<string, unknown> => r !== null && typeof r.code === "string" && /^FLOW-[A-Z0-9-]{1,80}$/.test(r.code))
      .slice(0, 20)
      .map((r) => ({ code: r.code as string, path: str(r.path, 500) ?? "" })),
  };
}

/** The body of the submission: exactly definition, change note and, when needed, the deputy. */
export function submitBody(request: SubmitRequest): Record<string, string> {
  const body: Record<string, string> = { definition: request.definition, change_note: request.changeNote.trim() };
  if (request.deputy !== null) {
    body.deputy = request.deputy.trim();
  }
  return body;
}

function latestOf(body: Record<string, unknown>): Latest | null {
  const id = body.id;
  const state = str(body.state, 32);
  if (typeof id !== "number" || !Number.isInteger(id) || state === null) {
    return null;
  }
  const rejection = list(body.decisions)
    .map(record)
    .find((d) => d !== null && d.decision === "reject");
  return {
    id,
    state,
    createdAt: str(body.created_at, 64) ?? "",
    slots: slotsOf(body.slots),
    approved: slotsOf(
      list(body.decisions)
        .map(record)
        .filter((d) => d !== null && d.decision === "approve")
        .map((d) => d?.slot),
    ),
    // The display name flow-api reads from the directory, the id only without one.
    rejectedBy: str(rejection?.name, 255) ?? str(rejection?.person, 255),
    rejectedAt: str(rejection?.decided_at, 64),
    rejectReason: str(rejection?.reason, 1000),
  };
}

export function submitApi(fetcher: Fetch = (input, init) => fetch(input, init)): SubmitApi {
  return {
    preview: async (definition, csrf) => {
      const answer = await postJson(`${API}/workflows/plan`, { definition }, csrf, undefined, fetcher);
      return answer.status === 200 ? readPreview(answer.body) : null;
    },
    submit: async (request, csrf, lang) => {
      const answer = await postJson(`${API}/releases`, submitBody(request), csrf, undefined, fetcher, lang);
      const id = answer.body.id;
      if (answer.status === 201 && typeof id === "number" && Number.isInteger(id)) {
        return {
          kind: "ok",
          id,
          state: str(answer.body.state, 32) ?? "submitted",
          createdAt: str(answer.body.created_at, 64) ?? "",
          slots: slotsOf(answer.body.slots),
        };
      }
      return { kind: "refused", status: answer.status, code: str(answer.body.code, 128) ?? "", title: str(answer.body.title, 500) ?? "" };
    },
    latest: async (workflow) => {
      if (!WORKFLOW.test(workflow)) {
        return null;
      }
      const listed = await getJson(`${API}/releases?workflow=${workflow}`, fetcher);
      const newest = record(list(listed.body.releases)[0]);
      if (listed.status !== 200 || newest === null || typeof newest.id !== "number") {
        return null;
      }
      const full = await getJson(`${API}/releases/${newest.id}`, fetcher);
      return latestOf(full.status === 200 ? full.body : newest);
    },
    stored: async (workflow) => {
      if (!WORKFLOW.test(workflow)) {
        return null;
      }
      const answer = await getJson(`${API}/workflows/${workflow}/draft`, fetcher);
      return answer.status === 200 ? str(answer.body.definition, 1024 * 1024) : null;
    },
  };
}
