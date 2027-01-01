// One run as the run view shows it (FL-07, FLO-08): read from flow-api with
// the session (backend for frontend, ADR 0147). flow-api decides what the
// person sees: a run outside their rights is "not found", a payload without
// a view into it is withheld, and the actions are those it allows. This
// module checks the shape of every answer and keeps only the fields the view
// shows; technical error details never reach the page.

export type IdentityKind = "person" | "service";
export interface Identity {
  readonly kind: IdentityKind;
  readonly subject: string;
  readonly name: string;
}

export type ProblemCode =
  | "FLOW-TARGET-UNREACHABLE"
  | "FLOW-TARGET-FORBIDDEN"
  | "FLOW-STEP-FAILED"
  | "FLOW-CONNECTION-WITHDRAWN"
  | "FLOW-STEP-UNAPPROVED";
export type NextAction = "resume" | "ask_operator" | "ask_target_owner" | "ask_connection_owner" | "submit_version" | "check_input" | "ended";
export interface Problem {
  readonly code: ProblemCode;
  /** The code of the run when it failed before any step; null otherwise. */
  readonly reason?: string | null;
  readonly attempts: number;
  readonly next: NextAction;
}

export type Action = "resume" | "cancel";
/** What the console sends: a held run (FL-41) is continued in place. */
export type Act = Action | "continue";
export type PayloadView = "full" | "redacted" | "withheld";

export interface RunStep {
  readonly id: string;
  readonly status: string;
  readonly attempts: number;
  readonly durationS: number | null;
  readonly identity: Identity | null;
  readonly writes: boolean;
  readonly provider: string | null;
  readonly problem: Problem | null;
  readonly output: unknown;
}

/** One vote on an approval of the run (FLO-09-A1); the comment follows the payload rights. */
export interface Decision {
  readonly step: string;
  readonly name: string;
  readonly deputy: string | null;
  readonly outcome: string;
  readonly decidedAt: string | null;
  readonly comment: string | null;
  /** A comment was given but the person does not see the run's payload. */
  readonly withheld: boolean;
}

export interface Run {
  readonly runId: number;
  readonly workflow: string;
  /** The title of the workflow; null when its definition names none. */
  readonly workflowTitle: string | null;
  readonly state: string;
  readonly waitReason: string | null;
  readonly version: string | null;
  readonly startedAt: string | null;
  readonly origin: { readonly trigger: string; readonly module: string | null } | null;
  readonly identity: Identity | null;
  readonly payloadView: PayloadView;
  readonly input: unknown;
  readonly output: unknown;
  /** The notes of the run (ADR 0187) as the payload view shows them; empty without. */
  readonly notes: Readonly<Record<string, string>>;
  readonly traceId: string | null;
  readonly steps: readonly RunStep[];
  readonly problem: (Problem & { readonly step: string }) | null;
  readonly actions: readonly Action[];
  /** Held after the retries of a step: "resume" continues this run. */
  readonly held: boolean;
  /** The block structure of the run's version for the run tree; null without one. */
  readonly tree: RunTree | null;
  /** flow-api has "Technische Angaben" of this run for the person (flow-admin). */
  readonly technical: boolean;
  /** The votes on the run's approvals; absent in an answer without them. */
  readonly decisions?: readonly Decision[];
  /** Waiting approvals no active person can decide any more (FLO-30). */
  readonly unreachable?: readonly Unreachable[];
  /** Messages of the run's steps that no channel brings to everyone they name (ADR 0113). */
  readonly unreached?: readonly Unreached[];
  /** The step the run failed at, also when it failed before the step began (no row). */
  readonly failedStep?: string | null;
  /** The class of the run's error (`expression`, `invalid_input`, …); a code, never a message. */
  readonly errorClass?: string | null;
}

/** A waiting approval whose groups, roles and persons reach nobody now (FLO-30). */
export interface Unreachable {
  readonly step: string;
  readonly since: string | null;
  readonly groups: readonly string[];
  readonly roles: readonly string[];
  /** How many persons it names by id. */
  readonly persons: number;
}

/** Why a message does not reach everyone it names by itself. */
export const UNREACHED_REASONS = ["no_channel", "no_address", "unresolved", "channel_unavailable", "no_recipient"] as const;
export type UnreachedReason = (typeof UNREACHED_REASONS)[number];
export interface Unreached {
  readonly step: string;
  readonly reasons: readonly UnreachedReason[];
}

/** A trigger or step of the run tree: id, type, title and its nested step lists. */
export interface TreeNode {
  readonly id: string;
  readonly type: string;
  readonly title?: string;
  readonly [list: string]: unknown;
}

/** The block structure of a version, as flow-api gives it for the run tree (FLOW-066). */
export interface RunTree {
  readonly triggers: readonly TreeNode[];
  readonly steps: readonly TreeNode[];
}

export type RunAnswer =
  | { readonly kind: "found"; readonly run: Run }
  | { readonly kind: "hidden" }
  | { readonly kind: "signed-out" }
  | { readonly kind: "unreachable" };

export type ActResult = { readonly kind: "done"; readonly runId: number | null } | { readonly kind: "refused"; readonly code: string };

type Fetch = (input: string, init?: RequestInit) => Promise<Response>;
type Fields = Readonly<Record<string, unknown>>;

const MAX_TEXT = 255;
const MAX_DECISIONS = 200;
const MAX_COMMENT = 1000;
const MAX_STEPS = 10_000;
const RUN_PATH = /^\/runs\/([0-9]{1,18})$/;
const TRACEPARENT = /^[0-9a-f]{2}-([0-9a-f]{32})-[0-9a-f]{16}-[0-9a-f]{2}$/;
const DIGEST = /^sha256:([0-9a-f]{8})[0-9a-f]{56}$/;
const CODES: readonly ProblemCode[] = [
  "FLOW-TARGET-UNREACHABLE",
  "FLOW-TARGET-FORBIDDEN",
  "FLOW-STEP-FAILED",
  "FLOW-CONNECTION-WITHDRAWN",
  "FLOW-STEP-UNAPPROVED",
];
const NEXT: readonly NextAction[] = ["resume", "ask_operator", "ask_target_owner", "ask_connection_owner", "submit_version", "check_input", "ended"];
const ACTIONS: readonly Action[] = ["resume", "cancel"];
const VIEWS: readonly PayloadView[] = ["full", "redacted", "withheld"];

function isFields(value: unknown): value is Fields {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function text(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 && value.length <= MAX_TEXT ? value : null;
}

function count(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) && value >= 0 ? value : null;
}

function oneOf<T extends string>(value: unknown, allowed: readonly T[]): T | null {
  return typeof value === "string" && (allowed as readonly string[]).includes(value) ? (value as T) : null;
}

function identity(value: unknown): Identity | null {
  if (!isFields(value)) {
    return null;
  }
  const kind = oneOf<IdentityKind>(value.kind, ["person", "service"]);
  const subject = text(value.subject);
  const name = text(value.name);
  return kind && subject && name ? { kind, subject, name } : null;
}

function problem(value: unknown): Problem | null {
  if (!isFields(value)) {
    return null;
  }
  const code = oneOf(value.code, CODES);
  const attempts = count(value.attempts);
  const next = oneOf(value.next, NEXT);
  // The code of a run that failed before any step (display as reference only).
  const reason = typeof value.reason === "string" && /^FLOW-[A-Z0-9-]{1,80}$/.test(value.reason) ? value.reason : null;
  return code && attempts !== null && next ? { code, attempts, next, ...(reason === null ? {} : { reason }) } : null;
}

function step(value: unknown): RunStep | null {
  if (!isFields(value)) {
    return null;
  }
  const id = text(value.id);
  const status = text(value.status);
  const attempts = count(value.attempts);
  if (id === null || status === null || attempts === null) {
    return null;
  }
  const duration = value.duration_s;
  return {
    id,
    status,
    attempts,
    durationS: typeof duration === "number" && Number.isFinite(duration) && duration >= 0 ? duration : null,
    identity: identity(value.identity),
    writes: value.writes === true,
    provider: text(value.provider),
    problem: problem(value.problem),
    output: value.output ?? null,
  };
}

function decision(value: unknown): Decision | null {
  if (!isFields(value)) {
    return null;
  }
  const step = text(value.step);
  const name = text(value.name);
  const outcome = text(value.outcome);
  if (step === null || name === null || outcome === null) {
    return null;
  }
  const comment = typeof value.comment === "string" && value.comment.length > 0 && value.comment.length <= MAX_COMMENT ? value.comment : null;
  return {
    step,
    name,
    deputy: text(value.deputy),
    outcome,
    decidedAt: text(value.decided_at),
    comment,
    withheld: comment === null && value.has_comment === true,
  };
}

/** The decisions of a run; malformed entries are left out, an absent list is empty. */
export function parseDecisions(value: unknown): Decision[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value
    .slice(0, MAX_DECISIONS)
    .map(decision)
    .filter((d): d is Decision => d !== null);
}

const MAX_UNREACHABLE = 50;
const MAX_NAMES = 64;

function names(value: unknown): string[] | null {
  if (!Array.isArray(value) || value.length > MAX_NAMES) {
    return null;
  }
  const found = value.map((v) => text(v));
  return found.some((v) => v === null) ? null : (found as string[]);
}

function unreachableOf(value: unknown): Unreachable | null {
  if (!isFields(value)) {
    return null;
  }
  const step = text(value.step);
  const groups = names(value.groups ?? []);
  const roles = names(value.roles ?? []);
  const persons = Array.isArray(value.persons) ? value.persons.length : typeof value.persons === "number" ? count(value.persons) : 0;
  if (step === null || groups === null || roles === null || persons === null) {
    return null;
  }
  return { step, since: text(value.since), groups, roles, persons };
}

/** The approvals of a run that reach nobody; malformed entries are left out. */
export function parseUnreachable(value: unknown): Unreachable[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value
    .slice(0, MAX_UNREACHABLE)
    .map(unreachableOf)
    .filter((u): u is Unreachable => u !== null);
}

function unreachedOf(value: unknown): Unreached | null {
  if (!isFields(value)) {
    return null;
  }
  const step = text(value.step);
  const reasons = Array.isArray(value.reasons) ? value.reasons.map((r) => oneOf(r, UNREACHED_REASONS)).filter((r): r is UnreachedReason => r !== null) : [];
  return step === null ? null : { step, reasons };
}

/** The messages of a run that reach not everyone by themselves; malformed entries are left out. */
export function parseUnreached(value: unknown): Unreached[] {
  return (Array.isArray(value) ? value : [])
    .slice(0, MAX_UNREACHABLE)
    .map(unreachedOf)
    .filter((u): u is Unreached => u !== null);
}

function version(body: Fields): string | null {
  const named = text(body.version);
  if (named !== null) {
    return named;
  }
  // A run of a version without a number shows the start of its digest.
  const digest = typeof body.deployment_digest === "string" ? DIGEST.exec(body.deployment_digest) : null;
  return digest?.[1] ?? null;
}

/** The run view's reading of an answer of `GET /api/v1/runs/{run_id}`, or null. */
const NOTE_NAME = /^[a-z][a-z0-9_-]{0,62}$/;
const NOTES_MAX = 10;
const NOTE_LENGTH = 200;

/**
 * Whether a value is the outline flow-api gives in the redacted view instead
 * of a value: its type and size, a hash of longer texts (`guard.redact`).
 */
export function isOutline(value: unknown): boolean {
  if (!isFields(value) || typeof value.type !== "string" || typeof value.size !== "number") {
    return false;
  }
  return Object.keys(value).every((key) => key === "type" || key === "size" || key === "sha256");
}

/** The notes of a run that are text; a redacted note shows no text and is left out. */
function notesOf(value: unknown): Readonly<Record<string, string>> {
  // Redacted, even a run without notes has an outline (`{"type": "null", …}`), not a note "type".
  if (!isFields(value) || isOutline(value)) {
    return {};
  }
  const out: Record<string, string> = {};
  for (const [name, note] of Object.entries(value).slice(0, NOTES_MAX)) {
    if (NOTE_NAME.test(name) && typeof note === "string") {
      out[name] = note.slice(0, NOTE_LENGTH);
    }
  }
  return out;
}

// A step's path in the run (`check[0]/too-high`) and the class of an error, as flow-api names them.
const STEP_PATH = /^[A-Za-z0-9_\-[\]/.]{1,300}$/;
const ERROR_CLASS = /^[a-z][a-z0-9_]{0,39}$/;

export function parseRun(body: unknown): Run | null {
  if (!isFields(body)) {
    return null;
  }
  const runId = count(body.run_id);
  const workflow = text(body.workflow);
  const state = text(body.state);
  const payloadView = oneOf(body.payload_view, VIEWS);
  if (runId === null || workflow === null || state === null || payloadView === null) {
    return null;
  }
  if (!Array.isArray(body.steps) || body.steps.length > MAX_STEPS) {
    return null;
  }
  const steps = body.steps.map(step);
  if (steps.some((s) => s === null)) {
    return null;
  }
  const origin = isFields(body.origin) ? body.origin : null;
  const trigger = origin === null ? null : text(origin.trigger);
  const failed = isFields(body.problem) ? body.problem : null;
  const failedProblem = problem(failed);
  const failedStep = failed === null ? null : text(failed.step);
  const trace = typeof body.traceparent === "string" ? TRACEPARENT.exec(body.traceparent) : null;
  return {
    runId,
    workflow,
    workflowTitle: text(body.workflow_title),
    state,
    waitReason: text(body.wait_reason),
    version: version(body),
    startedAt: text(body.started_at),
    origin: origin && trigger ? { trigger, module: text(origin.module) } : null,
    identity: identity(body.identity),
    payloadView,
    input: body.input ?? null,
    output: body.output ?? null,
    notes: notesOf(body.notes),
    traceId: trace?.[1] ?? null,
    steps: steps as RunStep[],
    // A run that failed before any step names no step (`step: ""`).
    problem: failedProblem && failed !== null && typeof failed.step === "string" ? { ...failedProblem, step: failedStep ?? "" } : null,
    actions: Array.isArray(body.actions) ? ACTIONS.filter((a) => (body.actions as unknown[]).includes(a)) : [],
    held: body.held === true,
    tree: body.tree === undefined || body.tree === null ? null : parseTree(body.tree),
    technical: body.technical === true,
    decisions: parseDecisions(body.decisions),
    unreachable: parseUnreachable(body.unreachable_approvals),
    unreached: parseUnreached(body.unreached_notices),
    failedStep: typeof body.failed_step === "string" && STEP_PATH.test(body.failed_step) ? body.failed_step : null,
    errorClass: typeof body.error_class === "string" && ERROR_CLASS.test(body.error_class) ? body.error_class : null,
  };
}


// -- the run tree (FLOW-066) --------------------------------------------------------

const TREE_MAX = 500;
const TREE_DEPTH = 32;
const TREE_ID = /^[A-Za-z0-9_.-]{1,64}$/;
const TREE_TYPE = /^[a-z][a-z0-9_.-]{0,62}(\/[a-z][a-z0-9_-]{0,62})?@[1-9][0-9]{0,3}$/;
const TITLE_MAX = 120;
// The nested step lists of a step, as the definition's walk knows them: a plain
// list, or a list of cases or branches with their steps.
const PLAIN_LISTS = ["steps", "default", "catch", "finally", "compensate"] as const;
const PART_LISTS = ["cases", "branches"] as const;

class TreeError extends Error {}

function treeNodes(value: unknown, depth: number, seen: { n: number }): TreeNode[] {
  if (!Array.isArray(value) || depth > TREE_DEPTH) {
    throw new TreeError();
  }
  return value.map((item) => treeNode(item, depth, seen));
}

function treeNode(value: unknown, depth: number, seen: { n: number }): TreeNode {
  if (!isFields(value) || typeof value.id !== "string" || typeof value.type !== "string") {
    throw new TreeError();
  }
  if (!TREE_ID.test(value.id) || !TREE_TYPE.test(value.type)) {
    throw new TreeError();
  }
  seen.n += 1;
  if (seen.n > TREE_MAX) {
    throw new TreeError();
  }
  const node: Record<string, unknown> = { id: value.id, type: value.type };
  if (typeof value.title === "string" && value.title.trim() !== "" && value.title.length <= TITLE_MAX) {
    node.title = value.title;
  }
  for (const list of PLAIN_LISTS) {
    if (list in value) {
      node[list] = treeNodes(value[list], depth + 1, seen);
    }
  }
  for (const list of PART_LISTS) {
    if (!(list in value)) {
      continue;
    }
    const parts = value[list];
    if (!Array.isArray(parts)) {
      throw new TreeError();
    }
    node[list] = parts.map((part) => {
      if (!isFields(part)) {
        throw new TreeError();
      }
      return { steps: treeNodes(part.steps ?? [], depth + 1, seen) };
    });
  }
  return node as TreeNode;
}

/** The run tree of an answer of flow-api, or null when it is malformed or too large. */
export function parseTree(value: unknown): RunTree | null {
  if (!isFields(value)) {
    return null;
  }
  const seen = { n: 0 };
  try {
    return { triggers: treeNodes(value.triggers ?? [], 0, seen), steps: treeNodes(value.steps, 0, seen) };
  } catch (error) {
    if (error instanceof TreeError) {
      return null;
    }
    throw error;
  }
}

/**
 * The name of each trigger and step of the run tree by its id: its title,
 * else the name of its block in the catalogue (as the editor names it),
 * else its id.
 */
export function stepTitles(tree: RunTree, blockName: (type: string) => string | undefined = () => undefined): Map<string, string> {
  const out = new Map<string, string>();
  const visit = (nodes: readonly TreeNode[]): void => {
    for (const node of nodes) {
      const title = typeof node.title === "string" ? node.title.trim() : "";
      out.set(node.id, title !== "" ? title : (blockName(node.type) ?? node.id));
      for (const value of Object.values(node)) {
        if (!Array.isArray(value)) {
          continue;
        }
        for (const item of value as unknown[]) {
          if (item !== null && typeof item === "object" && "id" in item) {
            visit([item as TreeNode]);
          } else if (item !== null && typeof item === "object" && "steps" in item) {
            visit((item as { steps: TreeNode[] }).steps);
          }
        }
      }
    }
  };
  visit(tree.triggers);
  visit(tree.steps);
  return out;
}

/** The run tree as a definition, for the computed layout of the editor's canvas. */
export function treeDefinition(tree: RunTree): Readonly<Record<string, unknown>> {
  return { spec: { triggers: tree.triggers, steps: tree.steps } };
}

/** The run id of a path of the run view (`/runs/{run_id}`), else null. */
export function runIdOf(path: string): string | null {
  return RUN_PATH.exec(path)?.[1] ?? null;
}

/** One run, read through flow-api with the session. */
export async function readRun(runId: string, fetcher: Fetch = fetch): Promise<RunAnswer> {
  let answer: Response;
  try {
    answer = await fetcher(`/api/v1/runs/${encodeURIComponent(runId)}`, {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
  } catch {
    return { kind: "unreachable" };
  }
  if (answer.status === 401) {
    return { kind: "signed-out" };
  }
  // flow-api answers 404 for runs outside the person's rights (SE-10): the
  // view does not tell them apart from runs that do not exist.
  if (answer.status === 403 || answer.status === 404) {
    return { kind: "hidden" };
  }
  if (answer.status !== 200) {
    return { kind: "unreachable" };
  }
  try {
    const run = parseRun(await answer.json());
    return run === null ? { kind: "unreachable" } : { kind: "found", run };
  } catch {
    return { kind: "unreachable" };
  }
}

/** A run of the overview's block of runs with a problem. */
export interface RunEntry {
  readonly runId: number;
  readonly workflow: string;
  readonly title: string;
  readonly state: string;
  readonly startedAt: string | null;
  /** The title of the step the run stands at, when the list names it. */
  readonly atStepTitle?: string | null;
}

// The states of a run that need a person: it failed, it holds after its
// retries, it waits for a review, or undoing it failed.
export const PROBLEM_STATES = ["failed", "paused", "needs_review", "compensation_failed"] as const;
const PROBLEM_LIMIT = 5;

function entry(value: unknown): RunEntry | null {
  if (!isFields(value)) {
    return null;
  }
  const runId = count(value.run_id);
  const workflow = text(value.workflow);
  const state = text(value.state);
  if (runId === null || workflow === null || state === null) {
    return null;
  }
  return { runId, workflow, title: text(value.workflow_title) ?? workflow, state, startedAt: text(value.started_at), atStepTitle: text(value.at_step_title) };
}

/**
 * The newest runs with a problem the person may see (`GET /api/v1/runs`, one
 * call per state); "hidden" when flow-api shows the person no runs at all,
 * null when it does not answer.
 */
export async function readProblemRuns(fetcher: Fetch = fetch): Promise<RunEntry[] | "hidden" | null> {
  const lists = await Promise.all(
    PROBLEM_STATES.map(async (state): Promise<RunEntry[] | "hidden" | null> => {
      try {
        const answer = await fetcher(`/api/v1/runs?state=${state}&limit=${PROBLEM_LIMIT}`, {
          credentials: "same-origin",
          headers: { Accept: "application/json" },
        });
        if (answer.status === 401 || answer.status === 403) {
          return "hidden";
        }
        if (answer.status !== 200) {
          return null;
        }
        const body: unknown = await answer.json();
        const rows = isFields(body) && Array.isArray(body.runs) ? body.runs : [];
        return rows.map(entry).filter((r): r is RunEntry => r !== null);
      } catch {
        return null;
      }
    }),
  );
  if (lists.some((l) => l === null)) {
    return null;
  }
  if (lists.every((l) => l === "hidden")) {
    return "hidden";
  }
  return lists
    .filter((l): l is RunEntry[] => Array.isArray(l))
    .flat()
    .sort((a, b) => b.runId - a.runId)
    .slice(0, PROBLEM_LIMIT);
}

// -- the run list (FLOW-052) ------------------------------------------------------

/** The states of a run the list filters by, in the order the filter offers them. */
export const LIST_STATES = [
  "queued",
  "running",
  "waiting",
  "needs_reauth",
  "paused",
  "needs_review",
  "succeeded",
  "failed",
  "timed_out",
  "cancelled",
  "compensating",
  "compensated",
  "compensation_failed",
] as const;

/** The filters of the run list as the page's address carries them; "" is no filter. */
export interface RunFilter {
  readonly state: string;
  readonly workflow: string;
  /** First and last day of the start (yyyy-mm-dd) in the browser's time zone. */
  readonly from: string;
  readonly to: string;
  /** A note as `<name>:<start of its text>` (ADR 0187); empty for none. */
  readonly note: string;
}

export const NO_FILTER: RunFilter = { state: "", workflow: "", from: "", to: "", note: "" };
// A note search: the name of a note, a colon and the start of its text.
const NOTE_SEARCH = /^[a-z][a-z0-9_-]{0,62}:\s*\S.{0,199}$/;

/** A run of the run list. */
export interface ListedRun extends RunEntry {
  readonly identity: Identity | null;
  /** When the run ended; null while it goes on. */
  readonly finishedAt: string | null;
  /** The id of the step a waiting or held run stands at. */
  readonly atStep: string | null;
  /** The name of that step, when it has one. */
  readonly atStepTitle?: string | null;
}

/** Seconds from the start to the end of a listed run; null while it goes on. */
export function listedSeconds(run: ListedRun): number | null {
  if (run.startedAt === null || run.finishedAt === null) {
    return null;
  }
  const seconds = (Date.parse(run.finishedAt) - Date.parse(run.startedAt)) / 1000;
  return Number.isFinite(seconds) && seconds >= 0 ? seconds : null;
}

export type RunListAnswer =
  | { readonly kind: "ok"; readonly runs: readonly ListedRun[]; readonly nextBefore: number | null }
  | { readonly kind: "hidden" }
  | { readonly kind: "signed-out" }
  | { readonly kind: "invalid" }
  | { readonly kind: "unreachable" };

export const RUN_PAGE = 25;
// A workflow name as the definition schema has it.
const WORKFLOW = /^[a-z][a-z0-9-]{0,62}$/;
const DAY = /^(\d{4})-(\d{2})-(\d{2})$/;
const FILTER_NAMES = ["state", "workflow", "from", "to", "note"] as const;

/** The date of a day field in the browser's time zone, or null for no real day. */
export function day(value: string, end: boolean): Date | null {
  const parts = DAY.exec(value);
  if (parts === null) {
    return null;
  }
  const [year, month, date] = [Number(parts[1]), Number(parts[2]), Number(parts[3])];
  const at = end ? new Date(year, month - 1, date, 23, 59, 59, 999) : new Date(year, month - 1, date, 0, 0, 0, 0);
  // 2026-02-30 is no day: the date would roll over into March.
  return at.getFullYear() === year && at.getMonth() === month - 1 && at.getDate() === date ? at : null;
}

/** Whether the start lies after the end: both filled in and in the wrong order. */
export function reversed(filter: RunFilter): boolean {
  return filter.from !== "" && filter.to !== "" && filter.from > filter.to;
}

/**
 * The filter of the page's address. A value or a name the list does not
 * know is dropped and `invalid` says so; a start after the end drops both days.
 */
export function parseRunFilter(search: string): { readonly filter: RunFilter; readonly invalid: boolean } {
  const params = new URLSearchParams(search);
  let invalid = [...params.keys()].some((name) => !(FILTER_NAMES as readonly string[]).includes(name));
  const keep = (name: (typeof FILTER_NAMES)[number], valid: (value: string) => boolean): string => {
    const value = params.get(name) ?? "";
    if (value === "" || valid(value)) {
      return value;
    }
    invalid = true;
    return "";
  };
  const filter: RunFilter = {
    state: keep("state", (v) => (LIST_STATES as readonly string[]).includes(v)),
    workflow: keep("workflow", (v) => WORKFLOW.test(v)),
    from: keep("from", (v) => day(v, false) !== null),
    to: keep("to", (v) => day(v, true) !== null),
    note: keep("note", (v) => NOTE_SEARCH.test(v)),
  };
  if (reversed(filter)) {
    return { filter: { ...filter, from: "", to: "" }, invalid: true };
  }
  return { filter, invalid };
}

/** The search part of the page's address for a filter, without the empty fields. */
export function filterSearch(filter: RunFilter): string {
  const params = new URLSearchParams();
  for (const name of FILTER_NAMES) {
    if (filter[name] !== "") {
      params.set(name, filter[name]);
    }
  }
  const search = params.toString();
  return search === "" ? "" : "?" + search;
}

/** The address of one page of `GET /api/v1/runs` for a filter checked by parseRunFilter. */
export function runListAddress(filter: RunFilter, before: number | null): string {
  const params = new URLSearchParams();
  if (filter.state !== "") {
    params.set("state", filter.state);
  }
  if (filter.workflow !== "") {
    params.set("workflow", filter.workflow);
  }
  const since = filter.from === "" ? null : day(filter.from, false);
  const until = filter.to === "" ? null : day(filter.to, true);
  if (since !== null) {
    params.set("since", since.toISOString());
  }
  if (until !== null) {
    params.set("until", until.toISOString());
  }
  if (filter.note !== "") {
    params.set("note", filter.note);
  }
  params.set("limit", String(RUN_PAGE));
  if (before !== null) {
    params.set("before", String(before));
  }
  return "/api/v1/runs?" + params.toString();
}

function listed(value: unknown): ListedRun | null {
  const run = entry(value);
  if (run === null || !isFields(value)) {
    return null;
  }
  return { ...run, identity: identity(value.identity), finishedAt: text(value.finished_at), atStep: text(value.at_step), atStepTitle: text(value.at_step_title) };
}

/**
 * One page of the runs the person may see, newest first. flow-api checks
 * the right to every run; `nextBefore` continues after the last run it looked at.
 */
export async function readRunList(filter: RunFilter, before: number | null, fetcher: Fetch = fetch): Promise<RunListAnswer> {
  let answer: Response;
  try {
    answer = await fetcher(runListAddress(filter, before), {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
  } catch {
    return { kind: "unreachable" };
  }
  if (answer.status === 401) {
    return { kind: "signed-out" };
  }
  if (answer.status === 403) {
    return { kind: "hidden" };
  }
  if (answer.status === 400) {
    return { kind: "invalid" };
  }
  if (answer.status !== 200) {
    return { kind: "unreachable" };
  }
  try {
    const body: unknown = await answer.json();
    if (!isFields(body) || !Array.isArray(body.runs)) {
      return { kind: "unreachable" };
    }
    const runs = body.runs.map(listed).filter((r): r is ListedRun => r !== null);
    return { kind: "ok", runs, nextBefore: count(body.next_before) };
  } catch {
    return { kind: "unreachable" };
  }
}

/** The audit reason of "Fortsetzen" when the person gives none (AR-48). */
export const CONTINUE_REASON = "Fortsetzen in der Laufansicht";

/** Resume from the failed step, continue a held run or cancel; flow-api checks the right again. */
export async function actRun(
  runId: string,
  action: Act,
  csrf: string,
  reason: string,
  fetcher: Fetch = fetch,
): Promise<ActResult> {
  const path = action === "resume" ? "retry" : action;
  const body =
    action === "resume" ? { from: "failed_step" } : { reason: action === "continue" && reason === "" ? CONTINUE_REASON : reason };
  let answer: Response;
  try {
    answer = await fetcher(`/api/v1/runs/${encodeURIComponent(runId)}/${path}`, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
        "X-Flow-CSRF": csrf,
        "Idempotency-Key": crypto.randomUUID(),
      },
      body: JSON.stringify(body),
    });
  } catch {
    return { kind: "refused", code: "" };
  }
  let data: unknown = null;
  try {
    data = await answer.json();
  } catch {
    data = null;
  }
  if (answer.ok) {
    return { kind: "done", runId: isFields(data) ? count(data.run_id) : null };
  }
  const code = isFields(data) ? text(data.code) : null;
  return { kind: "refused", code: code !== null && /^[A-Z0-9-]+$/.test(code) ? code : "" };
}

// -- technical details for flow-admin (FLO-08-A2, FLOW-066) -------------------------

/** One step in the "Technische Angaben": ids, attempts, timings and codes. */
export interface StepDetails {
  readonly id: string;
  readonly status: string;
  readonly type: string | null;
  readonly provider: string | null;
  readonly capability: string | null;
  readonly attempts: number;
  readonly notSent: number;
  readonly startedAt: string | null;
  readonly finishedAt: string | null;
  readonly durationS: number | null;
  readonly errorClass: string | null;
  readonly errorCode: string | null;
  /** The reason code a provider named for its refusal (FLOW-112). */
  readonly errorReason: string | null;
}

/** The "Technische Angaben" of a run (`GET /api/v1/runs/{run_id}/details`); never payload. */
export interface RunDetails {
  readonly runId: number;
  readonly workflow: string;
  readonly deploymentDigest: string | null;
  readonly state: string;
  readonly position: number | null;
  readonly held: boolean;
  readonly holdCause: string | null;
  readonly stuckReason: string | null;
  readonly retryOf: number | null;
  readonly originRun: number | null;
  readonly failedStep: string | null;
  readonly errorClass: string | null;
  readonly errorCode: string | null;
  readonly errorReason: string | null;
  readonly correlationId: string | null;
  readonly traceId: string | null;
  readonly startedAt: string | null;
  readonly steps: readonly StepDetails[];
}

export type DetailsAnswer =
  | { readonly kind: "found"; readonly details: RunDetails }
  | { readonly kind: "refused" }
  | { readonly kind: "unreachable" };

// A code or class: one token, never a sentence or a value.
const TOKEN = /^[A-Za-z][A-Za-z0-9_.-]{0,63}$/;
const CORRELATION = /^[A-Za-z0-9._:-]{1,128}$/;
const TRACE_ID = /^[0-9a-f]{32}$/;
const FULL_DIGEST = /^sha256:[0-9a-f]{64}$/;
// A reason code of a provider's refusal: lower case, never a value (FLOW-112).
const REASON = /^[a-z][a-z0-9_]{1,63}$/;

function matching(value: unknown, pattern: RegExp): string | null {
  return typeof value === "string" && pattern.test(value) ? value : null;
}

function seconds(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null;
}

function stepDetails(value: unknown): StepDetails | null {
  if (!isFields(value)) {
    return null;
  }
  const id = text(value.id);
  const status = text(value.status);
  const attempts = count(value.attempts);
  if (id === null || status === null || attempts === null) {
    return null;
  }
  return {
    id,
    status,
    type: matching(value.type, TREE_TYPE),
    provider: matching(value.provider, TOKEN),
    capability: matching(value.capability, TOKEN),
    attempts,
    notSent: count(value.not_sent) ?? 0,
    startedAt: text(value.started_at),
    finishedAt: text(value.finished_at),
    durationS: seconds(value.duration_s),
    errorClass: matching(value.error_class, TOKEN),
    errorCode: matching(value.error_code, TOKEN),
    errorReason: matching(value.error_reason, REASON),
  };
}

/** The reading of an answer of `GET /api/v1/runs/{run_id}/details`, or null. */
export function parseDetails(body: unknown): RunDetails | null {
  if (!isFields(body)) {
    return null;
  }
  const runId = count(body.run_id);
  const workflow = text(body.workflow);
  const state = text(body.state);
  if (runId === null || workflow === null || state === null) {
    return null;
  }
  if (!Array.isArray(body.steps) || body.steps.length > MAX_STEPS) {
    return null;
  }
  const steps = body.steps.map(stepDetails);
  if (steps.some((s) => s === null)) {
    return null;
  }
  return {
    runId,
    workflow,
    deploymentDigest: matching(body.deployment_digest, FULL_DIGEST),
    state,
    position: count(body.position),
    held: body.held === true,
    holdCause: matching(body.hold_cause, TOKEN),
    stuckReason: matching(body.stuck_reason, TOKEN),
    retryOf: count(body.retry_of),
    originRun: count(body.origin_run),
    failedStep: text(body.failed_step),
    errorClass: matching(body.error_class, TOKEN),
    errorCode: matching(body.error_code, TOKEN),
    errorReason: matching(body.error_reason, REASON),
    correlationId: matching(body.correlation_id, CORRELATION),
    traceId: matching(body.trace_id, TRACE_ID),
    startedAt: text(body.started_at),
    steps: steps as StepDetails[],
  };
}

/**
 * The "Technische Angaben" of a run, read through flow-api with the session.
 * flow-api decides: without flow-admin it refuses them (403), and a run
 * outside the person's rights is not found (404); both are "refused".
 */
export async function readDetails(runId: string, fetcher: Fetch = fetch): Promise<DetailsAnswer> {
  let answer: Response;
  try {
    answer = await fetcher(`/api/v1/runs/${encodeURIComponent(runId)}/details`, {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
  } catch {
    return { kind: "unreachable" };
  }
  if (answer.status === 401 || answer.status === 403 || answer.status === 404) {
    return { kind: "refused" };
  }
  if (answer.status !== 200) {
    return { kind: "unreachable" };
  }
  try {
    const details = parseDetails(await answer.json());
    return details === null ? { kind: "unreachable" } : { kind: "found", details };
  } catch {
    return { kind: "unreachable" };
  }
}
