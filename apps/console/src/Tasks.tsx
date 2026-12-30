// "Meine Aufgaben" (FL-08, FL-23): the one list from Flow, Data and Studio
// that flow-api collects (`GET /auth/tasks`), an approval or form step to
// decide, and a run that waits for a new sign-in.
import { useCallback, useEffect, useState } from "react";
import { classes, formatMoment, type Language } from "@papaia/kit";
import { getJson, postJson, type Answer, type Fetch } from "./api";
import { FormFields } from "./FormFields";
import { checkFields, fieldsOf, readErrors, valuesToSend, type FieldError, type Values } from "./fieldRules";
import { text, type TextKey } from "./i18n";
import { Alert, Badge, Dl, Empty, Lead, List, ListRow, Loading, Message, Section } from "./kit";
import { isRejecting, outcomeAction, outcomeState, primaryOutcome } from "./outcomes";

export interface TaskRow {
  readonly id: string;
  readonly source: string;
  readonly sourceLabel: string;
  readonly kind: string;
  readonly title: string;
  readonly subject: string | null;
  readonly dueAt: string | null;
  readonly link: string | null;
}

export interface TaskList {
  readonly tasks: readonly TaskRow[];
  readonly count: number;
  readonly hints: readonly string[];
}

const MAX_TEXT = 500;
const KIND_KEYS: Readonly<Record<string, TextKey>> = {
  run_approval: "tasks.kind.approval",
  run_form: "tasks.kind.form",
  run_reauth: "tasks.kind.reauth",
  run_review: "tasks.kind.review",
  release_slot: "tasks.kind.release",
};

// The symbol of a task's kind in its list row; an unknown kind gets the clock of a due item.
const KIND_SYMBOLS: Readonly<Record<string, string>> = {
  run_approval: "check",
  run_form: "pencil",
  run_reauth: "user",
  run_review: "eye",
  release_slot: "eye",
};

function kindText(lang: Language, kind: string): string {
  const key = KIND_KEYS[kind];
  return key === undefined ? "" : text(lang, key);
}

function str(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 && value.length <= MAX_TEXT ? value : null;
}

/** A link the console may follow: an own path, or an https address of a module. */
function safeLink(value: unknown): string | null {
  const link = str(value);
  if (link === null) {
    return null;
  }
  if (link.startsWith("/") && !link.startsWith("//")) {
    return link;
  }
  return /^https:\/\/[A-Za-z0-9.-]+(:[0-9]+)?\//.test(link) ? link : null;
}

/** The answer of `GET /auth/tasks`; malformed rows are left out. */
export function readTaskList(body: Record<string, unknown>): TaskList {
  const rows = Array.isArray(body.tasks) ? body.tasks : [];
  const tasks: TaskRow[] = [];
  for (const raw of rows) {
    if (typeof raw !== "object" || raw === null) {
      continue;
    }
    const r = raw as Record<string, unknown>;
    const id = str(r.id);
    const title = str(r.title);
    const source = str(r.source);
    if (id === null || title === null || source === null) {
      continue;
    }
    tasks.push({
      id,
      source,
      sourceLabel: str(r.source_label) ?? source,
      kind: str(r.kind) ?? "",
      title,
      subject: str(r.subject),
      dueAt: str(r.due_at),
      link: safeLink(r.link),
    });
  }
  const count = typeof body.count === "number" && Number.isInteger(body.count) ? body.count : tasks.length;
  const hints = Array.isArray(body.hints) ? body.hints.filter((h): h is string => str(h) !== null) : [];
  return { tasks, count, hints };
}

function timeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "Europe/Berlin";
  } catch {
    return "Europe/Berlin";
  }
}

export function Due({ lang, value }: { readonly lang: Language; readonly value: string | null }) {
  if (value === null) {
    return <span>{text(lang, "tasks.noDue")}</span>;
  }
  const when = new Date(value);
  if (Number.isNaN(when.getTime())) {
    return <span>{text(lang, "tasks.noDue")}</span>;
  }
  const moment = formatMoment(when, "due", lang, timeZone());
  return (
    <span>
      {moment.weekday !== null && <span data-pk-weekday="">{moment.weekday + moment.weekdaySeparator}</span>}
      <time dateTime={moment.iso}>{moment.stamp}</time>
    </span>
  );
}

export interface TasksPageProps {
  readonly lang: Language;
  /** For deciding an approval in the list; without it the list only links to it. */
  readonly csrf?: string;
  readonly fetcher?: Fetch;
  readonly now?: () => Date;
}

const APPROVAL_LINK = /^\/tasks\/approvals\/([0-9]{1,18})$/;

function dueTime(task: TaskRow): number | null {
  const at = task.dueAt === null ? Number.NaN : Date.parse(task.dueAt);
  return Number.isNaN(at) ? null : at;
}

/** A task past its due date (#66 study: overdue tasks stand out). */
export function isOverdue(task: TaskRow, now: Date): boolean {
  const at = dueTime(task);
  return at !== null && at < now.getTime();
}

/** The tasks by their due date, the earliest (and so the overdue) first; tasks without one last, in their order. */
export function byDue(tasks: readonly TaskRow[]): TaskRow[] {
  return tasks
    .map((task, index) => ({ task, index, at: dueTime(task) }))
    .sort((a, b) => (a.at ?? Number.POSITIVE_INFINITY) - (b.at ?? Number.POSITIVE_INFINITY) || a.index - b.index)
    .map((x) => x.task);
}

/** The approval task of Flow a row links to; null for any other task. */
export function approvalOf(task: TaskRow): string | null {
  return task.kind === "run_approval" && task.link !== null ? (APPROVAL_LINK.exec(task.link)?.[1] ?? null) : null;
}

/**
 * An approval to decide in the list: it opens in place and loads the
 * approval only then; deciding takes the same way as on its own page
 * (form, comment, the sign-in for the decision scope).
 */
function DecideHere({ lang, task, taskId, csrf, fetcher }: { readonly lang: Language; readonly task: TaskRow; readonly taskId: string; readonly csrf: string; readonly fetcher?: Fetch | undefined }) {
  const [open, setOpen] = useState(false);
  return (
    <details className="flow-task-decide" onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}>
      <summary>{text(lang, "tasks.decideHere", { title: task.title })}</summary>
      {open && <ApprovalPage lang={lang} taskId={taskId} csrf={csrf} {...(fetcher === undefined ? {} : { fetcher })} />}
    </details>
  );
}

export function TasksPage({ lang, csrf, fetcher, now = () => new Date() }: TasksPageProps) {
  const [list, setList] = useState<TaskList | null | "failed">(null);
  useEffect(() => {
    void readTasks(fetcher).then(setList);
  }, [fetcher]);
  if (list === null) {
    return <Loading lang={lang} />;
  }
  if (list === "failed") {
    return (
      <Alert tone="error">
        <Message>{text(lang, "tasks.failed")}</Message>
      </Alert>
    );
  }
  // The frame's page heading is "Meine Aufgaben"; the list has no second one.
  return (
    <div>
      <Lead>{text(lang, "tasks.openCount", { n: String(list.count) })}</Lead>
      {list.hints.map((hint) => (
        <Alert key={hint} tone="warning">
          <Message>{hint}</Message>
        </Alert>
      ))}
      {list.tasks.length === 0 ? (
        <Empty text={text(lang, "tasks.empty")} symbol="check" />
      ) : (
        <>
          <TaskRows lang={lang} tasks={byDue(list.tasks)} now={now()} />
          {csrf !== undefined && (
            <DecideList lang={lang} tasks={byDue(list.tasks)} csrf={csrf} fetcher={fetcher} />
          )}
        </>
      )}
    </div>
  );
}

function DecideList({ lang, tasks, csrf, fetcher }: { readonly lang: Language; readonly tasks: readonly TaskRow[]; readonly csrf: string; readonly fetcher?: Fetch | undefined }) {
  const approvals = tasks.flatMap((task) => {
    const id = approvalOf(task);
    return id === null ? [] : [{ task, id }];
  });
  if (approvals.length === 0) {
    return null;
  }
  return (
    <section className="flow-task-decisions" aria-labelledby="tasks-decide">
      <h2 id="tasks-decide" className={classes.h3}>
        {text(lang, "tasks.decideTitle")}
      </h2>
      {approvals.map(({ task, id }) => (
        <DecideHere key={task.id} lang={lang} task={task} taskId={id} csrf={csrf} fetcher={fetcher} />
      ))}
    </section>
  );
}

/** The tasks as rows of the kit's list, on the tasks page and the overview. */
export function TaskRows({ lang, tasks, now = new Date() }: { readonly lang: Language; readonly tasks: readonly TaskRow[]; readonly now?: Date }) {
  return (
    <List label={text(lang, "tasks.title")}>
      {tasks.map((t) => (
        <ListRow
          key={t.id}
          primary={t.title}
          href={t.link}
          symbol={KIND_SYMBOLS[t.kind] ?? "clock"}
          meta={
            <>
              {kindText(lang, t.kind) !== "" && <span>{kindText(lang, t.kind)}</span>}
              {kindText(lang, t.kind) !== "" && " · "}
              <span>{text(lang, "tasks.source", { module: t.sourceLabel })}</span>
              {" · "}
              <span>
                {text(lang, "tasks.due")} <Due lang={lang} value={t.dueAt} />
              </span>
              {isOverdue(t, now) && (
                <>
                  {" "}
                  <Badge text={text(lang, "tasks.overdue")} tone="warning" symbol="clock" />
                </>
              )}
            </>
          }
        />
      ))}
    </List>
  );
}

/** "Meine Aufgaben" as flow-api collects them (`GET /auth/tasks`); "failed" without an answer. */
export async function readTasks(fetcher?: Fetch): Promise<TaskList | "failed"> {
  const answer = await getJson("/auth/tasks", fetcher);
  return answer.status === 200 ? readTaskList(answer.body) : "failed";
}

// -- one approval or form step -------------------------------------------------------

interface Approval {
  /** Set when the task is no longer open: its outcome, when and by whom (display names). */
  readonly decided: { readonly state: string; readonly decision: string | null; readonly at: string | null; readonly by: readonly string[] } | null;
  readonly task: number;
  readonly workflow: string;
  readonly workflowTitle: string | null;
  readonly request: readonly (readonly [string, string])[];
  readonly title: string;
  readonly outcomes: readonly string[];
  readonly dueAt: string | null;
  /** Who started the run (display name) and since when the approval waits. */
  readonly startedBy: string | null;
  readonly since: string | null;
  readonly hash: string;
  readonly formSchema: unknown;
  /** The task reached the person through an escalation stage (FLO-09-A4). */
  readonly escalated: boolean;
}

// The comment of a decision (FLO-09-A1): optional, asked for in the browser when rejecting;
// flow-api checks the same again.
export const COMMENT_MAX = 1000;

/** The comment's error for an outcome, or null: required when rejecting, bounded always. */
export function commentError(outcome: string, comment: string): "required" | "length" | null {
  if (comment.length > COMMENT_MAX) {
    return "length";
  }
  return isRejecting(outcome) && comment.trim() === "" ? "required" : null;
}

// The settings of the approval step itself: who decides, how, until when, the
// form and the app. Everything else the step carries is what is decided on.
// "title" is the heading of the page: it stands in the parameters so that the
// decision covers it, and is not said a second time among the request.
const STEP_SETTINGS = new Set(["title", "assignees", "outcomes", "quorum", "due", "escalation", "form", "studio_app"]);
const MAX_REQUEST = 50;
const MAX_VALUE = 500;

function shownValue(lang: Language, value: unknown): string {
  if (typeof value === "boolean") {
    return text(lang, value ? "value.yes" : "value.no");
  }
  const plain = (v: unknown) => typeof v === "string" || typeof v === "number";
  const shown =
    typeof value === "string"
      ? value
      : typeof value === "number"
        ? String(value)
        : Array.isArray(value) && value.every(plain)
          ? value.map(String).join(", ")
          : (JSON.stringify(value) ?? "");
  return shown.length > MAX_VALUE ? shown.slice(0, MAX_VALUE - 1) + "…" : shown;
}

/**
 * What the person decides on: the values the approval step carries besides
 * its own settings, as flow-api shows them to the assignee (`parameters` of
 * `GET /approvals/{task}`, the values the decision's hash covers). Nothing is
 * read from elsewhere, so the page shows no field the API does not.
 */
export function requestItems(lang: Language, parameters: unknown): (readonly [string, string])[] {
  if (typeof parameters !== "object" || parameters === null || Array.isArray(parameters)) {
    return [];
  }
  const given = parameters as Record<string, unknown>;
  // The details the author named for the decision, each under its own label, come first.
  const details = typeof given.details === "object" && given.details !== null && !Array.isArray(given.details) ? (given.details as Record<string, unknown>) : {};
  const rows = [
    ...Object.entries(details),
    ...Object.entries(given).filter(([key]) => key !== "details" && !STEP_SETTINGS.has(key)),
  ];
  return rows
    .filter(([key, value]) => key.length <= MAX_TEXT && value !== null && value !== undefined)
    .slice(0, MAX_REQUEST)
    .map(([key, value]) => [key, shownValue(lang, value)] as const);
}

/** The address of an entry of Studio under Studio's origin from the catalog (Studio ADR-0104:
 * `<origin>/a/<app>/<page>/<entry>`) is a link to open the case itself; every other value stays
 * text, so no foreign address becomes clickable. */
const STUDIO_ENTRY = /^\/a\/[A-Za-z0-9_-]{1,100}\/[A-Za-z0-9_-]{1,100}\/[A-Za-z0-9_-]{1,100}$/u;

export function studioEntry(value: string, origin: string | null): boolean {
  if (origin === null || !value.startsWith(origin + "/")) {
    return false;
  }
  return STUDIO_ENTRY.test(value.slice(origin.length));
}

const OWN_ADDRESS_MAX = 2000;

/** The host of `value` when it is one https address under one of the installation's own origins
 * (the user interfaces its catalog names), else null: a file or page of the installation the
 * deciding person can open there, where the target system checks their rights (issue 167). An address
 * with credentials, with white space or outside these origins stays text. */
export function ownAddress(value: string, own: readonly string[]): string | null {
  if (value.length > OWN_ADDRESS_MAX || /\s/u.test(value) || !value.startsWith("https://")) {
    return null;
  }
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return null;
  }
  if (url.username !== "" || url.password !== "" || !own.includes(url.origin)) {
    return null;
  }
  return url.host;
}

function RequestValue({ lang, value, studio, own }: { readonly lang: Language; readonly value: string; readonly studio: string | null; readonly own: readonly string[] }) {
  if (studioEntry(value, studio)) {
    return (
      <a href={value} rel="noopener noreferrer">
        {text(lang, "approval.openStudioEntry")}
      </a>
    );
  }
  const host = ownAddress(value, own);
  if (host === null) {
    return <>{value}</>;
  }
  return (
    <a href={value} rel="noopener noreferrer" title={value}>
      {text(lang, "approval.openOwnAddress", { host })}
    </a>
  );
}

function readApproval(lang: Language, body: Record<string, unknown>): Approval | null {
  const params = typeof body.parameters === "object" && body.parameters !== null ? (body.parameters as Record<string, unknown>) : {};
  const form = typeof params.form === "object" && params.form !== null ? (params.form as Record<string, unknown>) : null;
  const outcomes = Array.isArray(body.outcomes) ? body.outcomes.filter((o): o is string => str(o) !== null) : [];
  if (typeof body.task !== "number" || str(body.workflow) === null || str(body.parameter_hash) === null || outcomes.length === 0) {
    return null;
  }
  const state = str(body.state) ?? "open";
  return {
    decided:
      state === "open"
        ? null
        : {
            state,
            decision: str(body.decision),
            at: str(body.decided_at),
            by: Array.isArray(body.decided_by) ? body.decided_by.filter((n): n is string => typeof n === "string" && n !== "") : [],
          },
    task: body.task,
    workflow: str(body.workflow) ?? "",
    workflowTitle: str(body.workflow_title),
    request: requestItems(lang, body.parameters),
    // A step without its own name: the task reads as the workflow's title, not its short name.
    title: (str(body.title) === str(body.workflow) ? null : str(body.title)) ?? str(body.workflow_title) ?? str(body.workflow) ?? "",
    outcomes,
    dueAt: str(body.due_at),
    startedBy: str(body.started_by_name) || null,
    since: str(body.since),
    hash: str(body.parameter_hash) ?? "",
    formSchema: form?.schema ?? null,
    escalated: body.escalated === true,
  };
}

/** What the page says when flow-api refuses: the catalogue's text, cause and
 * next action (pattern 8); the technical detail never reaches the page. */
export interface Refusal {
  readonly text: string;
  readonly cause: string | null;
  readonly next: string | null;
}

function words(lang: Language, key: TextKey): Refusal {
  return { text: text(lang, key), cause: null, next: null };
}

/** Reading the approval: anything refused is "not found" (FLOW-APPROVAL-NOT-ASSIGNED
 * does not say whether the approval exists). */
function readRefusal(lang: Language, answer: Answer): Refusal {
  if (answer.body.code === "FLOW-APPROVAL-FOLDER-ROLE") {
    // The person's own task they cannot open: the reason helps, it confirms nothing new.
    return catalogueRefusal(lang, answer);
  }
  if (answer.status === 403 || answer.status === 404) {
    return words(lang, "notFound");
  }
  return catalogueRefusal(lang, answer);
}

/** Deciding: an approval that is not (or no longer) the person's is "not
 * found"; every other refusal (scope, four-eyes, stale, decided) is said in
 * the catalogue's words on the page the person sees. */
export function decisionRefusal(lang: Language, answer: Answer): Refusal {
  if (answer.status === 404 || answer.body.code === "FLOW-APPROVAL-NOT-ASSIGNED") {
    return words(lang, "notFound");
  }
  return catalogueRefusal(lang, answer);
}

function catalogueRefusal(lang: Language, answer: Answer): Refusal {
  if (answer.status === 0) {
    return words(lang, "unreachable.text");
  }
  const title = str(answer.body.title);
  if (title === null) {
    return words(lang, answer.status >= 500 ? "unreachable.text" : "approval.refused");
  }
  return { text: title, cause: str(answer.body.cause), next: str(answer.body.next) };
}

function RefusalNote({ refusal }: { readonly refusal: Refusal }) {
  return (
    <Alert tone="error">
      <Message>{refusal.text}</Message>
      {refusal.cause !== null && <p>{refusal.cause}</p>}
      {refusal.next !== null && <p>{refusal.next}</p>}
    </Alert>
  );
}

export interface ApprovalPageProps {
  readonly lang: Language;
  readonly taskId: string;
  readonly csrf: string;
  readonly fetcher?: Fetch;
  /** The id of a decision's result after the sign-in for the decision scope. */
  readonly decision?: string | null;
  readonly go?: (address: string) => void;
  /** Takes the result id out of the address once it is read. */
  readonly forget?: () => void;
}

const RESULT_ID = /^[A-Za-z0-9_-]{1,64}$/;

/** The sign-in address flow-api answers for a decision: an http(s) address only. */
function signInFor(body: Record<string, unknown>): string | null {
  const address = typeof body.redirect === "string" ? body.redirect : "";
  return /^https?:\/\/[^\s]+$/.test(address) && address.length <= 4096 ? address : null;
}

function forgetResult(): void {
  window.history.replaceState(null, "", window.location.pathname);
}

/** The answer of `GET /auth/decision/<id>` as the answer of the decision route. */
function readResult(answer: Answer): Answer | null {
  const body = answer.body;
  if (answer.status !== 200 || typeof body.status !== "number") {
    return null;
  }
  const inner = typeof body.body === "object" && body.body !== null && !Array.isArray(body.body) ? (body.body as Record<string, unknown>) : {};
  return { status: body.status, body: inner };
}


/** A task opened again after its decision: what was decided, when and by whom; nothing to decide. */
/** Since when the approval waits, as the page shows moments; empty when unknown. */
function sinceStamp(lang: Language, value: string | null): string {
  const when = value === null ? null : new Date(value);
  return when === null || Number.isNaN(when.getTime()) ? "" : formatMoment(when, "due", lang, timeZone()).stamp;
}

function Decided({ lang, decided }: { readonly lang: Language; readonly decided: NonNullable<Approval["decided"]> }) {
  if (decided.state !== "decided") {
    return (
      <Alert tone="info">
        <Message>{text(lang, "approval.closed")}</Message>
      </Alert>
    );
  }
  const when = decided.at === null ? null : new Date(decided.at);
  const stamp = when === null || Number.isNaN(when.getTime()) ? "" : formatMoment(when, "due", lang, timeZone()).stamp;
  // Both spellings of the editor (approve) and older definitions (approved) read "genehmigt".
  const outcome = outcomeState(lang, decided.decision ?? "");
  const names = decided.by.join(", ");
  return (
    <Alert tone="info">
      <Message>{text(lang, names === "" ? "approval.decidedAt" : "approval.decidedBy", { outcome, names, when: stamp })}</Message>
    </Alert>
  );
}
export function ApprovalPage({
  lang,
  taskId,
  csrf,
  fetcher,
  decision = null,
  go = (a) => window.location.assign(a),
  forget = forgetResult,
}: ApprovalPageProps) {
  const [approval, setApproval] = useState<Approval | null>(null);
  const [problem, setProblem] = useState<Refusal | null>(null);
  const [values, setValues] = useState<Values>({});
  const [errors, setErrors] = useState<readonly FieldError[]>([]);
  const [comment, setComment] = useState("");
  const [commentProblem, setCommentProblem] = useState<"required" | "length" | null>(null);
  const [done, setDone] = useState(false);
  const [sending, setSending] = useState(false);
  // One key per decision on this page: a repeated click is the same request.
  const [key] = useState(() => crypto.randomUUID());
  // Studio's origin from the catalog: only an entry under it is a link (null: no Studio, or not read).
  const [studio, setStudio] = useState<string | null>(null);
  // The origins of the installation's own user interfaces: only under them a value becomes a link.
  const [own, setOwn] = useState<readonly string[]>([]);

  useEffect(() => {
    let active = true;
    const load = async () => {
      // Back from the sign-in for the decision scope: what flow-api answered.
      if (decision !== null && RESULT_ID.test(decision)) {
        const result = readResult(await getJson(`/auth/decision/${decision}`, fetcher, lang));
        forget();
        if (!active) {
          return;
        }
        if (result?.status === 200) {
          setDone(true);
          return;
        }
        if (result !== null) {
          setErrors(readErrors(result.body.errors));
          setProblem(decisionRefusal(lang, result));
        }
      }
      const a = await getJson(`/api/v1/approvals/${encodeURIComponent(taskId)}`, fetcher, lang);
      if (!active) {
        return;
      }
      void getJson("/auth/studio-origin", fetcher, lang)
        .then((o) => {
          if (active && o.status === 200 && typeof o.body.origin === "string" && /^https:\/\/[^/\s]+$/u.test(o.body.origin)) {
            setStudio(o.body.origin);
          }
          if (active && o.status === 200 && Array.isArray(o.body.own)) {
            setOwn(o.body.own.filter((x): x is string => typeof x === "string" && /^https:\/\/[^/\s]+$/u.test(x)).slice(0, 50));
          }
        })
        .catch(() => undefined);
      const read = a.status === 200 ? readApproval(lang, a.body) : null;
      if (read === null) {
        setProblem(a.status === 200 ? words(lang, "unreachable.text") : readRefusal(lang, a));
      }
      setApproval(read);
    };
    void load();
    return () => {
      active = false;
    };
  }, [taskId, fetcher, lang, decision, forget]);

  const fields = approval === null ? [] : fieldsOf(approval.formSchema);
  const decide = useCallback(
    async (outcome: string) => {
      if (approval === null || sending) {
        return;
      }
      const found = isRejecting(outcome) ? [] : checkFields(fields, values);
      const noted = commentError(outcome, comment);
      setErrors(found);
      setCommentProblem(noted);
      if (found.length > 0 || noted !== null) {
        return;
      }
      setSending(true);
      const body: Record<string, unknown> = { task: approval.task, outcome, parameter_hash: approval.hash };
      if (approval.formSchema !== null) {
        body.form = valuesToSend(fields, values);
      }
      if (comment.trim() !== "") {
        body.comment = comment.trim();
      }
      setProblem(null);
      // flow-api keeps the decision and answers the sign-in address for the
      // decision scope (SE-48 b); the decision is sent from there, once.
      const answer = await postJson("/auth/decision", body, csrf, key, fetcher, lang);
      const address = answer.status === 200 ? signInFor(answer.body) : null;
      if (address !== null) {
        go(address);
        return;
      }
      setSending(false);
      setErrors(readErrors(answer.body.errors));
      setProblem(decisionRefusal(lang, answer.status === 200 ? { status: 0, body: {} } : answer));
    },
    [approval, sending, fields, values, comment, csrf, key, fetcher, lang, go],
  );

  if (done) {
    return (
      <Alert tone="success">
        <Message>{text(lang, "approval.done")}</Message>
      </Alert>
    );
  }
  if (approval === null) {
    return problem === null ? <Loading lang={lang} /> : <RefusalNote refusal={problem} />;
  }
  // "Genehmigen" is the primary action; "Ablehnen" and any other outcome are secondary, never red (FL-08).
  const primary = primaryOutcome(approval.outcomes);
  return (
    <Section title={approval.title} id="approval-heading">
      {approval.escalated && <Badge text={text(lang, "approval.escalated")} tone="warning" symbol="clock" />}
      <Dl
        items={[
          [text(lang, "approval.workflow"), approval.workflowTitle ?? approval.workflow],
          ...(approval.startedBy === null ? [] : [[text(lang, "approval.startedBy"), approval.startedBy] as const]),
          ...(sinceStamp(lang, approval.since) === "" ? [] : [[text(lang, "approval.since"), sinceStamp(lang, approval.since)] as const]),
          // An escalated task keeps the due date it was given (FLO-09-A4).
          [
            text(lang, approval.escalated ? "approval.dueOriginal" : "approval.due"),
            <Due key="due" lang={lang} value={approval.dueAt} />,
          ],
        ]}
      />
      {approval.decided !== null && <Decided lang={lang} decided={approval.decided} />}
      {approval.decided === null && approval.request.length > 0 && (
        <section aria-labelledby="approval-request">
          <h3 id="approval-request">{text(lang, "approval.request")}</h3>
          <Dl items={approval.request.map(([term, value]) => [term, <RequestValue key={term} lang={lang} value={value} studio={studio} own={own} />] as const)} />
        </section>
      )}
      {problem !== null && <RefusalNote refusal={problem} />}
      {approval.decided === null && (
      <form onSubmit={(e) => e.preventDefault()} noValidate>
        <FormFields
          lang={lang}
          fields={fields}
          values={values}
          errors={errors}
          onChange={(name, value) => setValues((v) => ({ ...v, [name]: value }))}
        />
        <div className={classes.field}>
          <label htmlFor="approval-comment">{text(lang, "approval.comment")}</label>
          <textarea
            id="approval-comment"
            name="comment"
            rows={3}
            maxLength={COMMENT_MAX}
            value={comment}
            aria-invalid={commentProblem !== null}
            aria-describedby={commentProblem === null ? undefined : "approval-comment-error"}
            onChange={(e) => setComment(e.target.value)}
          />
          {commentProblem !== null && (
            <p id="approval-comment-error" className={classes.fieldError}>
              {text(lang, commentProblem === "required" ? "approval.commentRequired" : "approval.commentLength", {
                max: String(COMMENT_MAX),
              })}
            </p>
          )}
        </div>
        <div className={classes.formActions}>
          {approval.outcomes.map((outcome) => (
            <button
              key={outcome}
              type="button"
              className={classes.btn}
              data-pk-variant={outcome === primary ? "primary" : "secondary"}
              disabled={sending}
              onClick={() => void decide(outcome)}
            >
              {outcomeAction(lang, outcome)}
            </button>
          ))}
        </div>
      </form>
      )}
    </Section>
  );
}

// -- a run that waits for a new sign-in (FLO-09-A3) -----------------------------------

export interface ReauthPageProps {
  readonly lang: Language;
  readonly runId: string;
  readonly csrf: string;
  readonly fetcher?: Fetch;
  readonly go?: (address: string) => void;
}

export function ReauthPage({ lang, runId, csrf, fetcher, go = (a) => window.location.assign(a) }: ReauthPageProps) {
  const [state, setState] = useState<"ready" | "sending" | "done" | "refused">("ready");
  const [refusal, setRefusal] = useState<Refusal | null>(null);
  const [key] = useState(() => crypto.randomUUID());
  const resume = async () => {
    setState("sending");
    const answer = await postJson(`/api/v1/runs/${encodeURIComponent(runId)}/reauth`, {}, csrf, key, fetcher, lang);
    if (answer.status === 401) {
      go("/auth/login?return_to=" + encodeURIComponent(`/tasks/runs/${runId}`));
      return;
    }
    setRefusal(answer.status === 200 ? null : readRefusal(lang, answer));
    setState(answer.status === 200 ? "done" : "refused");
  };
  if (state === "done") {
    return (
      <Alert tone="success">
        <Message>{text(lang, "reauth.done")}</Message>
      </Alert>
    );
  }
  return (
    <Section title={text(lang, "tasks.kind.reauth")} id="reauth-heading">
      <p>{text(lang, "reauth.text")}</p>
      {state === "refused" && refusal !== null && <RefusalNote refusal={refusal} />}
      <div className={classes.formActions}>
        <button type="button" className={classes.btn} data-pk-variant="primary" disabled={state === "sending"} onClick={() => void resume()}>
          {text(lang, "reauth.action")}
        </button>
      </div>
    </Section>
  );
}
