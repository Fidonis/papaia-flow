// Test run, review, activation and versions over flow-api (FL-05, FL-06;
// ADR 0163). The browser calls /api/v1 with the session cookie; flow-api adds
// the person's token and checks every right again. Answers are read field by
// field: what this module does not understand is left out, never shown raw.
import { getJson, postJson, type Answer, type Fetch } from "./api";

const API = "/api/v1";
const NAME = /^[A-Za-z0-9._-]{1,128}$/;
const VERSION = /^[0-9]{1,6}\.[0-9]{1,6}$/;

/** A refusal with the API's own words (title and next step) where it gives them. */
export type Refusal = { readonly kind: "refused"; readonly status: number; readonly code: string; readonly title?: string; readonly next?: string };
export type Result<T> = { readonly kind: "ok"; readonly value: T } | Refusal;

export interface TrialStep {
  readonly step: string;
  /** `waiting`: the step runs right now, while the page follows the test run (ADR 0226). */
  readonly state: "succeeded" | "would_send" | "no_sample" | "failed" | "waiting";
  /** The block of the step, e.g. `llm@1`, where the answer names it. */
  readonly type?: string | null;
  readonly writes: boolean;
  readonly input: unknown;
  readonly output: unknown;
  readonly approval: string | null;
  readonly problemClass: string | null;
  readonly problemCode: string | null;
  /** The message of an end step that fails on purpose. */
  readonly problemMessage?: string | null;
  /** Read live under the person on a worker (ADR 0180). */
  readonly read: boolean;
  /** Answered by the test data the author keeps for the step (#63). */
  readonly fixed?: boolean;
  /** The step answered, but the person's role sees no payloads. */
  readonly withheld?: boolean;
}

export interface Trial {
  readonly workflow: string;
  readonly outcome: string;
  readonly steps: readonly TrialStep[];
  readonly notReached: readonly string[];
  /** The step a partial test run stopped after, or null. */
  readonly until?: string | null;
}

export interface Decision {
  readonly slot: string;
  readonly person: string;
  /** The display name of the directory; the id when flow-api knows none (FLOW-108). */
  readonly name: string;
  readonly decision: "approve" | "reject";
  readonly reason: string | null;
  readonly decidedAt: string;
  /** Decided by an author, or by a person in several slots, while four eyes were off ("selbst geprüft", E-18). */
  readonly self: boolean;
}

export interface Change {
  readonly kind: string;
  readonly name: string;
  readonly from: string;
  readonly to: string;
}

export interface Line {
  readonly op: "=" | "+" | "-";
  readonly text: string;
}

/** A step whose value or condition reads a model answer (FLO-45-A9). */
export interface ModelDependent {
  readonly step: string;
  /** The model steps it reads, by plain name. */
  readonly models: readonly string[];
}

export interface ExistingFiles {
  /** The folder below the connection's root; "" is the root itself. */
  readonly directory: string;
  readonly subfolders: boolean;
}

/** One trigger or step of the workflow, in order (round 2, no. 9). */
export interface OutlineItem {
  readonly kind: "trigger" | "step";
  readonly depth: number;
  readonly name: string;
  /** The step has a title of its own; without one only the block is named. */
  readonly titled: boolean;
  /** The title of the block, by language. */
  readonly block: Readonly<Record<string, string>>;
}

/** The test-set run a version with a model step needs before its approval (ADR 0083, issue 262). */
export interface Evaluation {
  readonly state: "impossible" | "missing" | "queued" | "running" | "passed" | "failed";
  /** Why the version cannot be approved now; null when nothing is missing. */
  readonly code: string | null;
  /** Nothing of the test-set run keeps the version from approval (display only). */
  readonly open: boolean;
  readonly finishedAt: string | null;
  readonly cases: number;
  readonly failed: readonly FailedCase[];
  readonly mayStart: boolean;
}

export interface FailedCase {
  readonly step: string;
  /** The position of the case in its test set, from 1. */
  readonly case: number;
  readonly name: string;
  /** The check that failed, or `call:<reason>` when the model gave no answer. */
  readonly check: string;
}

export interface Release {
  readonly id: number;
  readonly workflow: string;
  readonly state: string;
  readonly slots: readonly string[];
  readonly submitter: string;
  /** The submitter's display name of the directory; the id when flow-api knows none. */
  readonly submitterName: string;
  readonly createdAt: string;
  readonly activatedAt: string | null;
  readonly changeNote: string;
  readonly decisions: readonly Decision[];
  readonly changes: readonly Change[];
  readonly lines: readonly Line[];
  readonly cut: boolean;
  readonly versionBefore: string | null;
  readonly selfReview: boolean;
  readonly modelDependent: readonly ModelDependent[];
  /** The service account whose slot no one can fill any more; null otherwise. */
  readonly unfillableAccount: string | null;
  readonly outline: readonly OutlineItem[];
  /** Folder triggers that start a run for every file already there once active (round 2, no. 8). */
  readonly existingFiles: readonly ExistingFiles[];
  /** The title of the workflow; its name when it has none. */
  readonly title: string;
  /** Whether the caller may activate it (display only; flow-api decides). */
  readonly mayActivate: boolean;
  /** Null for a version without a model step. */
  readonly evaluation: Evaluation | null;
}

export interface Version {
  readonly version: string;
  readonly active: boolean;
  readonly changeNote: string;
  readonly createdAt: string;
  // A restored number (ADR 0170): where its content comes from, and whether
  // it still waits for its review and activation.
  readonly restoredFrom?: string | null;
  readonly draft?: boolean;
  // A restored number whose release was rejected (FLO-07-A3).
  readonly rejected?: boolean;
}

/** The input a test run is prefilled with (FL-05): from the trigger schema. */
export interface TrialSample {
  readonly trigger: string;
  readonly input: Record<string, unknown>;
  readonly placeholders: readonly string[];
}

const STEP_STATES = new Set(["succeeded", "would_send", "no_sample", "failed", "running"]);

function str(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

function list(value: unknown): readonly unknown[] {
  return Array.isArray(value) ? value : [];
}

function refused(answer: Answer): Refusal {
  const title = str(answer.body.title);
  const next = str(answer.body.next);
  return { kind: "refused", status: answer.status, code: str(answer.body.code) ?? "", ...(title === null ? {} : { title }), ...(next === null ? {} : { next }) };
}

export function readTrial(body: Record<string, unknown>): Trial {
  const steps: TrialStep[] = [];
  for (const raw of list(body.steps)) {
    const r = record(raw);
    const step = str(r?.step);
    const state = str(r?.state);
    if (r === null || step === null || state === null || !STEP_STATES.has(state)) {
      continue;
    }
    steps.push({
      step,
      state: (state === "running" ? "waiting" : state) as TrialStep["state"],
      type: str(r.type),
      writes: r.writes === true,
      input: r.input ?? null,
      output: r.output ?? null,
      approval: str(r.approval),
      problemClass: str(record(r.problem)?.class),
      problemCode: str(record(r.problem)?.code),
      problemMessage: str(record(r.problem)?.message),
      read: r.read === true,
      fixed: r.fixed === true,
      withheld: r.withheld === true,
    });
  }
  return {
    workflow: str(body.workflow) ?? "",
    outcome: str(body.outcome) ?? "",
    steps,
    notReached: list(body.not_reached).filter((s): s is string => typeof s === "string"),
    until: str(body.until),
  };
}

export interface TrialRequest {
  readonly workflow: string | null;
  readonly definition: string | null;
  readonly input: Record<string, unknown>;
  readonly approval: "approved" | "rejected";
  /** The page the result comes back to; the test page without one. */
  readonly page?: "test" | "editor";
  /** Test data the author keeps, by step: the step's output instead of a call (#63). */
  readonly samples?: Readonly<Record<string, { readonly output: unknown }>>;
  /** The step a partial test run stops after. */
  readonly until?: string;
}

/** The prefilled input of a test run of the stored workflow. */
export async function testRunSample(workflow: string, fetcher: Fetch = fetch): Promise<Result<TrialSample>> {
  if (!NAME.test(workflow)) {
    return { kind: "refused", status: 404, code: "" };
  }
  const answer = await getJson(`${API}/workflows/${workflow}/test-run/sample`, fetcher);
  const input = record(answer.body.input);
  if (answer.status !== 200 || input === null) {
    return refused(answer);
  }
  return {
    kind: "ok",
    value: {
      trigger: str(answer.body.trigger) ?? "",
      input,
      placeholders: list(answer.body.placeholders).filter((p): p is string => typeof p === "string"),
    },
  };
}

const WORKFLOW = /^[a-z][a-z0-9-]{0,62}$/;
const RESULT_ID = /^[A-Za-z0-9_-]{1,64}$/;

/** The address of the silent sign-in for a test run, or null for anything else. */
function signInFor(body: Record<string, unknown>): string | null {
  const address = typeof body.redirect === "string" ? body.redirect : "";
  return /^https?:\/\/[^\s]+$/.test(address) && address.length <= 4096 ? address : null;
}

/**
 * Start a test run of the stored workflow, or of a definition of the editor
 * (ADR 0179): flow-api keeps the request and answers the address of the
 * silent sign-in at flow-engine; the browser goes there once and comes back
 * to the test page with the result. The value is that address.
 */
export async function testRun(request: TrialRequest, csrf: string, fetcher: Fetch = fetch): Promise<Result<string>> {
  if (request.workflow === null || !WORKFLOW.test(request.workflow)) {
    return { kind: "refused", status: 0, code: "" };
  }
  const body: Record<string, unknown> = { workflow: request.workflow, input: request.input, approval: request.approval };
  if (request.definition !== null) {
    body.definition = request.definition;
  }
  if (request.page !== undefined) {
    body.page = request.page;
  }
  if (request.samples !== undefined && Object.keys(request.samples).length > 0) {
    body.samples = request.samples;
  }
  if (request.until !== undefined && request.until !== "") {
    body.until = request.until;
  }
  const answer = await postJson("/auth/test-run", body, csrf, undefined, fetcher);
  const address = answer.status === 200 ? signInFor(answer.body) : null;
  if (address !== null) {
    return { kind: "ok", value: address };
  }
  return answer.status === 200 ? { kind: "refused", status: 0, code: "" } : refused(answer);
}

/** The answer of a test run, read once after the silent sign-in, with what was asked. */
export interface TrialOutcome {
  readonly result: Result<Trial>;
  readonly input: Record<string, unknown> | null;
  readonly approval: "approved" | "rejected" | null;
  /** The test run still walks: `result` holds the steps so far (ADR 0226). */
  readonly running?: boolean;
}

export async function testRunResult(id: string, fetcher: Fetch = fetch): Promise<TrialOutcome | null> {
  if (!RESULT_ID.test(id)) {
    return null;
  }
  const answer = await getJson(`/auth/test-run/${id}`, fetcher);
  if (answer.status === 200 && answer.body.running === true) {
    const approval = answer.body.approval;
    return {
      result: { kind: "ok", value: readTrial(record(answer.body.progress) ?? {}) },
      input: record(answer.body.input),
      approval: approval === "approved" || approval === "rejected" ? approval : null,
      running: true,
    };
  }
  if (answer.status !== 200 || typeof answer.body.status !== "number") {
    return null;
  }
  const inner = record(answer.body.body) ?? {};
  const status = answer.body.status;
  const approval = answer.body.approval;
  return {
    result: status === 200 ? { kind: "ok", value: readTrial(inner) } : refused({ status, body: inner }),
    input: record(answer.body.input),
    approval: approval === "approved" || approval === "rejected" ? approval : null,
  };
}

/** A display name as plain text of a bounded length, else the id. */
function named(value: unknown, id: string): string {
  const name = str(value)?.trim() ?? "";
  return name !== "" && name.length <= 200 ? name : id;
}

function readDecision(raw: unknown): Decision | null {
  const r = record(raw);
  const decision = str(r?.decision);
  if (r === null || (decision !== "approve" && decision !== "reject")) {
    return null;
  }
  const person = str(r.person) ?? "";
  return {
    slot: str(r.slot) ?? "",
    person,
    name: named(r.name, person),
    decision,
    reason: str(r.reason),
    decidedAt: str(r.decided_at) ?? "",
    self: r.selbstfreigabe === true,
  };
}

function readModelDependent(raw: unknown): ModelDependent | null {
  const r = record(raw);
  const step = str(r?.step);
  if (r === null || step === null) {
    return null;
  }
  return { step, models: list(r.models).filter((m): m is string => typeof m === "string") };
}

const EVALUATION_STATES = ["impossible", "missing", "queued", "running", "passed", "failed"] as const;

function readEvaluation(value: unknown): Evaluation | null {
  const e = record(value);
  const state = EVALUATION_STATES.find((s) => s === e?.state);
  if (e === null || state === undefined) {
    return null;
  }
  return {
    state,
    code: str(e.code),
    open: e.open === true,
    finishedAt: str(e.finished_at),
    cases: typeof e.cases === "number" ? e.cases : 0,
    failed: list(e.failed).flatMap((raw): FailedCase[] => {
      const f = record(raw);
      const check = str(f?.check);
      return f === null || check === null || typeof f.case !== "number" ? [] : [{ step: str(f.step) ?? "", case: f.case, name: str(f.name) ?? "", check }];
    }),
    mayStart: e.may_start === true,
  };
}

export function readRelease(body: Record<string, unknown>): Release | null {
  const id = body.id;
  const workflow = str(body.workflow);
  const state = str(body.state);
  if (typeof id !== "number" || !Number.isInteger(id) || workflow === null || state === null) {
    return null;
  }
  const review = record(body.review);
  const compare = record(review?.compare);
  const changes: Change[] = [];
  for (const raw of list(review?.changes)) {
    const r = record(raw);
    const kind = str(r?.kind);
    if (r !== null && kind !== null) {
      changes.push({ kind, name: str(r.name) ?? "", from: String(r.from ?? ""), to: String(r.to ?? "") });
    }
  }
  const lines: Line[] = [];
  for (const raw of list(compare?.lines)) {
    const r = record(raw);
    const op = str(r?.op);
    const value = str(r?.text);
    if ((op === "=" || op === "+" || op === "-") && value !== null) {
      lines.push({ op, text: value });
    }
  }
  return {
    id,
    workflow,
    state,
    slots: list(body.slots).filter((s): s is string => typeof s === "string"),
    submitter: str(body.submitter) ?? "",
    submitterName: named(body.submitter_name, str(body.submitter) ?? ""),
    createdAt: str(body.created_at) ?? "",
    activatedAt: str(body.activated_at),
    changeNote: str(body.change_note) ?? "",
    title: str(body.title) ?? workflow,
    mayActivate: body.may_activate !== false,
    evaluation: readEvaluation(body.evaluation),
    decisions: list(body.decisions)
      .map(readDecision)
      .filter((d): d is Decision => d !== null),
    changes,
    lines,
    cut: compare?.cut === true,
    versionBefore: str(review?.version_before),
    selfReview: body.self_review === true,
    modelDependent: list(review?.model_dependent)
      .map(readModelDependent)
      .filter((m): m is ModelDependent => m !== null),
    unfillableAccount: unfillableOf(review?.unfillable),
    outline: list(review?.outline).flatMap((raw): OutlineItem[] => {
      const o = typeof raw === "object" && raw !== null ? (raw as Record<string, unknown>) : null;
      const name = o === null ? null : str(o.name);
      if (o === null || name === null) {
        return [];
      }
      const block = typeof o.block === "object" && o.block !== null ? (o.block as Record<string, unknown>) : {};
      const titles = Object.fromEntries(Object.entries(block).filter((e): e is [string, string] => typeof e[1] === "string").map(([k, v]) => [k, v.slice(0, 120)]));
      const depth = typeof o.depth === "number" && Number.isInteger(o.depth) ? Math.max(0, Math.min(o.depth, 8)) : 0;
      return [{ kind: o.kind === "trigger" ? "trigger" : "step", depth, name: name.slice(0, 200), titled: o.titled !== false, block: titles }];
    }),
    existingFiles: list(review?.existing_files).flatMap((raw) => {
      const e = typeof raw === "object" && raw !== null ? (raw as Record<string, unknown>) : null;
      const directory = e === null ? null : str(e.directory);
      return e === null ? [] : [{ directory: (directory ?? "").slice(0, 200), subfolders: e.subfolders === true }];
    }),
  };
}

export async function getRelease(id: string, fetcher: Fetch = fetch): Promise<Result<Release>> {
  if (!/^[0-9]{1,18}$/.test(id)) {
    return { kind: "refused", status: 404, code: "" };
  }
  const answer = await getJson(`${API}/releases/${id}`, fetcher);
  const release = answer.status === 200 ? readRelease(answer.body) : null;
  return release === null ? refused(answer) : { kind: "ok", value: release };
}

export async function decide(
  id: number,
  slot: string,
  decision: "approve" | "reject",
  reason: string,
  csrf: string,
  fetcher: Fetch = fetch,
): Promise<Result<Release>> {
  const body: Record<string, string> = { slot, decision };
  if (reason.trim() !== "") {
    body.reason = reason.trim();
  }
  const answer = await postJson(`${API}/releases/${id}/decision`, body, csrf, undefined, fetcher);
  const release = answer.status === 200 ? readRelease(answer.body) : null;
  return release === null ? refused(answer) : { kind: "ok", value: release };
}

/** Queues the test-set run; flow-control answers the open one instead of a second. */
export async function evaluate(id: number, csrf: string, fetcher: Fetch = fetch): Promise<Result<null>> {
  const answer = await postJson(`${API}/releases/${id}/evaluation`, {}, csrf, undefined, fetcher);
  return answer.status === 201 ? { kind: "ok", value: null } : refused(answer);
}

export async function activate(id: number, csrf: string, fetcher: Fetch = fetch): Promise<Result<string | null>> {
  const answer = await postJson(`${API}/releases/${id}/activate`, {}, csrf, undefined, fetcher);
  return answer.status === 201 ? { kind: "ok", value: str(answer.body.version) } : refused(answer);
}

export async function listVersions(workflow: string, fetcher: Fetch = fetch): Promise<Result<readonly Version[]>> {
  if (!NAME.test(workflow)) {
    return { kind: "refused", status: 404, code: "" };
  }
  const answer = await getJson(`${API}/workflows/${workflow}/versions`, fetcher);
  if (answer.status !== 200) {
    return refused(answer);
  }
  const versions: Version[] = [];
  for (const raw of list(answer.body.versions)) {
    const r = record(raw);
    const version = str(r?.version);
    if (r !== null && version !== null && VERSION.test(version)) {
      const origin = str(r.restored_from);
      versions.push({
        version,
        active: r.active === true,
        changeNote: str(r.change_note) ?? "",
        createdAt: str(r.created_at) ?? "",
        restoredFrom: origin !== null && VERSION.test(origin) ? origin : null,
        draft: r.draft === true,
        rejected: r.rejected === true,
      });
    }
  }
  return { kind: "ok", value: versions };
}

export async function versionText(workflow: string, version: string, fetcher: Fetch = fetch): Promise<Result<string>> {
  if (!NAME.test(workflow) || !VERSION.test(version)) {
    return { kind: "refused", status: 404, code: "" };
  }
  const answer = await getJson(`${API}/workflows/${workflow}/versions/${version}`, fetcher);
  const definition = str(answer.body.definition);
  return answer.status === 200 && definition !== null ? { kind: "ok", value: definition } : refused(answer);
}

/** A step that differs between two versions (ADR 0190). */
export interface StepChange {
  readonly step: string;
  readonly type: string;
  readonly change: "added" | "removed" | "moved" | "changed";
  readonly fields: readonly string[];
  readonly layoutOnly: boolean;
}

const CHANGES = ["added", "removed", "moved", "changed"] as const;
const CHANGES_MAX = 2000;

/** What changed by step from version `from` to version `to`. */
export async function versionChanges(workflow: string, from: string, to: string, fetcher: Fetch = fetch): Promise<Result<readonly StepChange[]>> {
  if (!NAME.test(workflow) || !VERSION.test(from) || !VERSION.test(to)) {
    return { kind: "refused", status: 404, code: "" };
  }
  const answer = await getJson(`${API}/workflows/${workflow}/versions/${to}/changes?from=${encodeURIComponent(from)}`, fetcher);
  const steps = answer.body.steps;
  if (answer.status !== 200 || !Array.isArray(steps)) {
    return refused(answer);
  }
  const out: StepChange[] = [];
  for (const item of steps.slice(0, CHANGES_MAX) as unknown[]) {
    if (item === null || typeof item !== "object") {
      continue;
    }
    const raw = item as Record<string, unknown>;
    const step = str(raw.step);
    const change = (CHANGES as readonly unknown[]).includes(raw.change) ? (raw.change as StepChange["change"]) : null;
    if (step === null || change === null) {
      continue;
    }
    const fields = Array.isArray(raw.fields) ? raw.fields.filter((f): f is string => typeof f === "string") : [];
    out.push({ step, type: str(raw.type) ?? "", change, fields, layoutOnly: raw.layout_only === true });
  }
  return { kind: "ok", value: out };
}

/** One evaluation case on two versions (ADR 0191). */
export interface EvaluationRow {
  readonly name: string;
  readonly change: "better" | "worse" | "same" | "new";
  readonly before: boolean | null;
  readonly after: boolean;
  // Checks with a model judge on either version without a verdict yet.
  readonly pending?: number;
}

const EVALUATION_CHANGES = ["better", "worse", "same", "new"] as const;

function pendingOf(value: unknown): number {
  if (value === null || typeof value !== "object" || !Array.isArray((value as Record<string, unknown>).checks)) {
    return 0;
  }
  return ((value as Record<string, unknown>).checks as unknown[]).filter((c) => c !== null && typeof c === "object" && (c as Record<string, unknown>).pending === true).length;
}

function passedOf(value: unknown): boolean | null {
  return value !== null && typeof value === "object" && typeof (value as Record<string, unknown>).passed === "boolean" ? ((value as Record<string, unknown>).passed as boolean) : null;
}

/** The evaluation cases of version `to`, run on `to` and on `from`. */
export async function versionEvaluation(workflow: string, from: string, to: string, fetcher: Fetch = fetch): Promise<Result<readonly EvaluationRow[]>> {
  if (!NAME.test(workflow) || !VERSION.test(from) || !VERSION.test(to)) {
    return { kind: "refused", status: 404, code: "" };
  }
  const answer = await getJson(`${API}/workflows/${workflow}/versions/${to}/evaluation?against=${encodeURIComponent(from)}`, fetcher);
  const cases = answer.body.cases;
  if (answer.status !== 200 || !Array.isArray(cases)) {
    return refused(answer);
  }
  const out: EvaluationRow[] = [];
  for (const item of cases.slice(0, 50) as unknown[]) {
    if (item === null || typeof item !== "object") {
      continue;
    }
    const raw = item as Record<string, unknown>;
    const name = str(raw.name);
    const change = (EVALUATION_CHANGES as readonly unknown[]).includes(raw.change) ? (raw.change as EvaluationRow["change"]) : null;
    const after = passedOf(raw.after);
    if (name === null || change === null || after === null) {
      continue;
    }
    out.push({ name, change, before: passedOf(raw.before), after, pending: pendingOf(raw.before) + pendingOf(raw.after) });
  }
  return { kind: "ok", value: out };
}

/** Asks for the model judge of the checks of `to` and `from` without a verdict (ADR 0191): "queued", or "none" when every check has one. */
export async function judgeVersion(workflow: string, from: string, to: string, csrf: string, fetcher: Fetch = fetch): Promise<Result<"queued" | "none">> {
  if (!NAME.test(workflow) || !VERSION.test(from) || !VERSION.test(to)) {
    return { kind: "refused", status: 404, code: "" };
  }
  const answer = await postJson(`${API}/workflows/${workflow}/versions/${to}/judgements?against=${encodeURIComponent(from)}`, {}, csrf, undefined, fetcher);
  return answer.status === 201 ? { kind: "ok", value: answer.body.judging ? "queued" : "none" } : refused(answer);
}

/** The number a restore of ``version`` now would create (FL-06). */
export async function restoreAs(workflow: string, version: string, fetcher: Fetch = fetch): Promise<Result<string>> {
  if (!NAME.test(workflow) || !VERSION.test(version)) {
    return { kind: "refused", status: 404, code: "" };
  }
  const answer = await getJson(`${API}/workflows/${workflow}/versions/${version}`, fetcher);
  const next = str(answer.body.restore_as);
  return answer.status === 200 && next !== null && VERSION.test(next) ? { kind: "ok", value: next } : refused(answer);
}

export async function restore(workflow: string, version: string, csrf: string, fetcher: Fetch = fetch): Promise<Result<number>> {
  if (!NAME.test(workflow) || !VERSION.test(version)) {
    return { kind: "refused", status: 404, code: "" };
  }
  const answer = await postJson(`${API}/workflows/${workflow}/versions/${version}/restore`, {}, csrf, undefined, fetcher);
  const id = answer.body.id;
  return answer.status === 201 && typeof id === "number" ? { kind: "ok", value: id } : refused(answer);
}

/** Takes a released workflow out of operation (ADR 0054): its triggers stop, runs already started go on. */
export async function retire(workflow: string, reason: string, csrf: string, fetcher: Fetch = fetch): Promise<Result<true>> {
  if (!NAME.test(workflow) || reason.trim() === "") {
    return { kind: "refused", status: 400, code: "" };
  }
  const answer = await postJson(`${API}/workflows/${workflow}/retire`, { reason: reason.trim() }, csrf, undefined, fetcher);
  return answer.status === 200 ? { kind: "ok", value: true } : refused(answer);
}

/** Line compare of two texts in the browser (versions page): `=`, `-`, `+`. */
export function compareLines(before: string, after: string): Line[] {
  const a = before.split("\n");
  const b = after.split("\n");
  // Longest common subsequence; definitions are small (the API bounds them).
  const n = a.length;
  const m = b.length;
  const table: number[][] = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      table[i]![j] = a[i] === b[j] ? table[i + 1]![j + 1]! + 1 : Math.max(table[i + 1]![j]!, table[i]![j + 1]!);
    }
  }
  const out: Line[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) {
      out.push({ op: "=", text: a[i]! });
      i++;
      j++;
    } else if (table[i + 1]![j]! >= table[i]![j + 1]!) {
      out.push({ op: "-", text: a[i++]! });
    } else {
      out.push({ op: "+", text: b[j++]! });
    }
  }
  while (i < n) out.push({ op: "-", text: a[i++]! });
  while (j < m) out.push({ op: "+", text: b[j++]! });
  return out;
}

function unfillableOf(value: unknown): string | null {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return null;
  }
  const account = (value as Record<string, unknown>).account;
  return typeof account === "string" && /^svc-flow-[a-z0-9-]{1,60}$/.test(account) ? account : null;
}
