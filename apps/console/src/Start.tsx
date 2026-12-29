// The overview with the welcome, the guided start and the template gallery
// (FL-02; FLO-11). The welcome offers three ways to an author and can be
// dismissed; "Hilfe › Begrüßung erneut zeigen" brings it back. A person
// without the right of an author gets no offer of a new workflow but the
// tasks and the workflows they may start. Every draft is stored by flow-api,
// which checks the answers, the folder and the service account again.
import { directoryWith, type Directory } from "./directoryApi";
import { PrincipalInput } from "./PrincipalInput";
import { Fragment, useCallback, useEffect, useState, type ReactNode } from "react";
import { classes, type Language } from "@papaia/kit";
import { myScratch, type ScratchItem } from "./draftApi";
import type { Fetch } from "./api";
import { OverallFigures, readOverallFigures, type Figures } from "./Figures";
import { readForms, type FormEntry } from "./Forms";
import { getJson } from "./api";
import { usableConnections, type UsableConnection } from "./adminApi";
import { text, type TextKey } from "./i18n";
import { formatWhen } from "./labels";
import { Alert, ButtonLink, Card, Empty, Help, Icon, List, ListRow, Lead, Loading, Message, Section } from "./kit";
import { readProblemRuns, type RunEntry } from "./runs";
import { runStateText, StateBadge } from "./runState";
import type { CatalogEntry } from "./editor/catalog";
import { fieldsOf, type Field as SettingField } from "./editor/form";
import { Confirm } from "./Confirm";
import { FolderPicker } from "./FolderPicker";
import { readFolders, rememberFolder, toMetadata, toPath } from "./folderApi";
import { createDraft, eventTriggers, removeTemplate, templates, usableAccounts, type Loaded, type NeededConnection, type NeededPeople, type Template } from "./startApi";
import { byDue, readTasks, TaskRows, type TaskList } from "./Tasks";

export const AUTHOR_ROLES = ["flow-author", "flow-deployer", "flow-admin"];
const DISMISSED = "flow.welcome.dismissed";

/** Whether the person may build workflows; flow-api decides again on every call. */
export function isAuthor(roles: readonly string[]): boolean {
  return roles.some((r) => AUTHOR_ROLES.includes(r));
}

function dismissed(storage: Storage | null): boolean {
  try {
    return storage?.getItem(DISMISSED) === "1";
  } catch {
    return false;
  }
}

function browserStorage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

/** A name of a workflow (or, with `_`, a field key) from a title. */
export function slug(title: string, joiner: "-" | "_" = "-", limit = 63): string {
  const plain = title
    .toLowerCase()
    .replace(/ä/g, "ae")
    .replace(/ö/g, "oe")
    .replace(/ü/g, "ue")
    .replace(/ß/g, "ss")
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-z0-9]+/g, joiner)
    .replace(new RegExp(`^[^a-z]+|\\${joiner}+$`, "g"), "");
  return plain.slice(0, limit).replace(new RegExp(`\\${joiner}+$`), "");
}

export interface OverviewProps {
  readonly lang: Language;
  readonly name: string;
  readonly roles: readonly string[];
  readonly search?: string;
  readonly storage?: Storage | null;
  readonly fetcher?: Fetch;
  /** The figures of the person's workflows together; flow-api's by default. */
  readonly figures?: () => Promise<Figures | null>;
}

export function Overview({ lang, name, roles, search = "", storage = browserStorage(), fetcher, figures }: OverviewProps) {
  // One reader for the life of the page, so the figures are read once.
  const [readFigures] = useState(() => figures ?? (() => readOverallFigures(fetcher)));
  const again = new URLSearchParams(search).get("welcome") === "1";
  const [hidden, setHidden] = useState(() => !again && dismissed(storage));
  const author = isAuthor(roles);
  const dismiss = () => {
    try {
      storage?.setItem(DISMISSED, "1");
    } catch {
      // Without storage the welcome comes back on the next visit.
    }
    setHidden(true);
  };
  return (
    <div>
      <Lead>{text(lang, "start.signedInAs", { name })}</Lead>
      {!hidden && (
        <section aria-labelledby="welcome-heading" className={classes.welcome}>
          <h2 id="welcome-heading">{text(lang, "welcome.title")}</h2>
          <p>{text(lang, "welcome.text")}</p>
          {/* A wrapping row of the cluster: without it, the kit's spacing between adjacent buttons indents a wrapped line. */}
          <div className={`${classes.welcomeActions} ${classes.cluster}`}>
            {author && (
              <>
                <ButtonLink href="/start" variant="primary">
                  {text(lang, "welcome.guided")}
                </ButtonLink>
                <ButtonLink href="/templates">{text(lang, "welcome.template")}</ButtonLink>
                <ButtonLink href="/workflows/new">{text(lang, "welcome.blank")}</ButtonLink>
              </>
            )}
            <button type="button" className={classes.btn} data-pk-variant="ghost" onClick={dismiss}>
              {text(lang, "welcome.dismiss")}
            </button>
          </div>
        </section>
      )}
      {author && <UnsavedDrafts lang={lang} fetcher={fetcher} />}
      {author && <OverallFigures lang={lang} read={readFigures} />}
      <OpenTasks lang={lang} fetcher={fetcher} />
      <ProblemRuns lang={lang} fetcher={fetcher} />
      {!author && <Startable lang={lang} fetcher={fetcher} />}
      <Terms lang={lang} />
    </div>
  );
}

const TERMS = ["workflow", "run", "trigger", "step", "approval", "version", "task"] as const;

/** The words of Flow in one sentence each, at the end of the overview for
 * everyone (#66 study), shown on demand (feedback 2026-12-29). A section of
 * its own with a help button, not a details element: the kit's design check
 * does not finish on the overview with a details element there. */
export function Terms({ lang }: { readonly lang: Language }) {
  return (
    <Section title={text(lang, "terms.title")} id="terms-heading">
      <Help lang={lang} id="terms-list" about={text(lang, "terms.title")}>
        <dl className={classes.dl}>
          {TERMS.map((term) => (
            <Fragment key={term}>
              <dt>{text(lang, `terms.${term}` as TextKey)}</dt>
              <dd>{text(lang, `terms.${term}.means` as TextKey)}</dd>
            </Fragment>
          ))}
        </dl>
      </Help>
    </Section>
  );
}

const OVERVIEW_TASKS = 5;

/** FLO-11: "Was braucht mich" — the person's open tasks, the newest first as flow-api lists them. */
function OpenTasks({ lang, fetcher }: { readonly lang: Language; readonly fetcher: Fetch | undefined }) {
  const [list, setList] = useState<TaskList | "failed" | null>(null);
  useEffect(() => {
    void readTasks(fetcher).then(setList);
  }, [fetcher]);
  const counted = list !== null && list !== "failed" ? { count: list.count, countText: text(lang, "tasks.open") } : {};
  return (
    <Section
      title={text(lang, "overview.tasks")}
      id="tasks-heading"
      {...counted}
      action={<ButtonLink href="/tasks">{text(lang, "overview.allTasks")}</ButtonLink>}
    >
      {list === null ? (
        <Loading lang={lang} />
      ) : list === "failed" ? (
        <Alert tone="error">
          <Message>{text(lang, "tasks.failed")}</Message>
        </Alert>
      ) : list.tasks.length === 0 ? (
        <Empty text={text(lang, "tasks.empty")} symbol="check" />
      ) : (
        <TaskRows lang={lang} tasks={byDue(list.tasks).slice(0, OVERVIEW_TASKS)} />
      )}
    </Section>
  );
}

/** FLO-11: the runs with a problem the person may see; no block for a person who sees no runs. */
/** The person's scratch copies of drafts that were not valid yet (ADR 0215); nothing without one. */
function UnsavedDrafts({ lang, fetcher }: { readonly lang: Language; readonly fetcher: Fetch | undefined }) {
  const [items, setItems] = useState<ScratchItem[]>([]);
  useEffect(() => {
    void myScratch(fetcher).then(setItems);
  }, [fetcher]);
  if (items.length === 0) {
    return null;
  }
  return (
    <Section title={text(lang, "overview.scratch")} id="scratch-heading">
      <List label={text(lang, "overview.scratch")}>
        {items.map((item) => (
          <ListRow
            key={item.workflow}
            primary={item.title}
            href={`/workflows/${encodeURIComponent(item.workflow)}/edit`}
            symbol="flow"
            meta={text(lang, "overview.scratchSaved", { at: formatWhen(lang, item.savedAt) })}
          />
        ))}
      </List>
    </Section>
  );
}

function ProblemRuns({ lang, fetcher }: { readonly lang: Language; readonly fetcher: Fetch | undefined }) {
  const [runs, setRuns] = useState<RunEntry[] | "hidden" | null | undefined>(undefined);
  useEffect(() => {
    void readProblemRuns(fetcher).then(setRuns);
  }, [fetcher]);
  if (runs === "hidden") {
    return null;
  }
  return (
    <Section
      title={text(lang, "overview.problems")}
      id="problems-heading"
      action={<ButtonLink href="/runs">{text(lang, "overview.allRuns")}</ButtonLink>}
    >
      {runs === undefined ? (
        <Loading lang={lang} />
      ) : runs === null ? (
        <Alert tone="error">
          <Message>{text(lang, "unreachable.text")}</Message>
        </Alert>
      ) : runs.length === 0 ? (
        <Empty text={text(lang, "overview.noProblems")} symbol="circle-check" />
      ) : (
        <List label={text(lang, "overview.problems")}>
          {runs.map((r) => (
            <ListRow
              key={r.runId}
              primary={r.title}
              href={`/runs/${r.runId}`}
              symbol="flow"
              meta={
                <>
                  {text(lang, "runs.number", { id: String(r.runId) })}{" "}
                  <StateBadge state={r.state} label={runStateText(lang, r.state)} />
                  {typeof r.atStepTitle === "string" && r.atStepTitle !== "" && ` · ${text(lang, "runs.atStep", { step: r.atStepTitle })}`}
                  {r.startedAt !== null && " · "}
                  {r.startedAt !== null && formatWhen(lang, r.startedAt)}
                </>
              }
            />
          ))}
        </List>
      )}
    </Section>
  );
}

/** FLO-11-A4: the workflows the person may start, instead of a new workflow. */
function Startable({ lang, fetcher }: { readonly lang: Language; readonly fetcher: Fetch | undefined }) {
  const [forms, setForms] = useState<FormEntry[] | null>(null);
  useEffect(() => {
    void getJson("/api/v1/forms", fetcher).then((a) => setForms(a.status === 200 ? readForms(a.body) : []));
  }, [fetcher]);
  return (
    <>
      <Section title={text(lang, "overview.startable")} id="startable-heading">
        {forms === null ? (
          <Loading lang={lang} />
        ) : forms.length === 0 ? (
          <Empty text={text(lang, "overview.noStartable")} symbol="flow" />
        ) : (
          <List label={text(lang, "overview.startable")}>
            {forms.map((f) => (
              <ListRow
                key={f.workflow}
                primary={f.title}
                href={`/forms/${encodeURIComponent(f.workflow)}`}
                symbol="flow"
                meta={f.description ?? undefined}
              />
            ))}
          </List>
        )}
      </Section>
    </>
  );
}

// -- where the draft goes ------------------------------------------------------------

interface Placement {
  readonly title: string;
  readonly name: string;
  readonly folder: string;
  readonly account: string;
}

const NAME = /^[a-z][a-z0-9-]{0,62}$/;
const FOLDER = /^[a-z][a-z0-9-]{0,62}(\/[a-z][a-z0-9-]{0,62}){0,3}$/;

function placementProblem(p: Placement, needsAccount: boolean): TextKey | null {
  if (p.title.trim() === "" || p.title.length > 120 || p.title.includes("${")) {
    return "start.problem.title";
  }
  if (!NAME.test(p.name)) {
    return "start.problem.name";
  }
  if (!FOLDER.test(p.folder)) {
    return "start.problem.folder";
  }
  return needsAccount && p.account === "" ? "start.problem.account" : null;
}

export function AccountChoice({
  lang,
  accounts,
  value,
  onChange,
}: {
  readonly lang: Language;
  readonly accounts: readonly string[];
  readonly value: string;
  readonly onChange: (v: string) => void;
}) {
  return (
    <div className={classes.field}>
      <p id="start-account-why">{text(lang, "start.accountWhy")}</p>
      {accounts.length === 0 ? (
        <Alert tone="warning">
          <Message>{text(lang, "start.noAccount")}</Message>
        </Alert>
      ) : (
        <>
          <label htmlFor="start-account">{text(lang, "start.account")}</label>
          <select id="start-account" aria-describedby="start-account-why" value={value} onChange={(e) => onChange(e.target.value)}>
            <option value="">{text(lang, "start.choose")}</option>
            {accounts.map((a) => (
              <option key={a} value={a}>
                {a}
              </option>
            ))}
          </select>
        </>
      )}
    </div>
  );
}

/** The connection of the folder that takes the place of one a template names;
 * the only fitting one is chosen already. flow-api checks the right of use. */
function ConnectionChoice({
  lang,
  needed,
  options,
  value,
  admin,
  onChange,
}: {
  readonly lang: Language;
  readonly needed: NeededConnection;
  readonly options: readonly string[];
  readonly value: string;
  readonly admin: boolean;
  readonly onChange: (v: string) => void;
}) {
  const id = `start-connection-${needed.name}`;
  return (
    <div className={classes.field}>
      {options.length === 0 ? (
        <Alert tone="warning">
          <Message>
            {needed.title}: {text(lang, admin ? "editor.noMatchingConnectionAdmin" : "editor.noMatchingConnection")}{" "}
            {admin && <a href="/admin/connections">{text(lang, "templates.toConnections")}</a>}
          </Message>
        </Alert>
      ) : (
        <>
          <label htmlFor={id}>{text(lang, "start.connection", { name: needed.title })}</label>
          <select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
            <option value="">{text(lang, "start.choose")}</option>
            {options.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
        </>
      )}
    </div>
  );
}

interface Named {
  readonly kind: "group" | "person";
  readonly subject: string;
}

const NOBODY: Named = { kind: "group", subject: "" };

/** Who takes the place of a placeholder group: a group or a person, as in the guided start. */
function PeopleChoice({ lang, needed, value, onChange, directory }: { readonly lang: Language; readonly needed: NeededPeople; readonly value: Named; readonly onChange: (v: Named) => void; readonly directory?: Directory | undefined }) {
  const id = `start-who-${needed.name}`;
  return (
    <fieldset className={classes.field}>
      <legend>{needed.title}</legend>
      <select aria-label={text(lang, "start.whoKind", { question: needed.title })} value={value.kind} onChange={(e) => onChange({ ...value, kind: e.target.value === "person" ? "person" : "group" })}>
        <option value="group">{text(lang, "editor.principal.group")}</option>
        <option value="person">{text(lang, "editor.principal.person")}</option>
      </select>
      <label htmlFor={id}>{text(lang, value.kind === "person" ? "guided.who.personField" : "guided.who.groupField")}</label>
      <PrincipalInput id={id} lang={lang} kind={value.kind === "person" ? "persons" : "groups"} value={value.subject} onChange={(subject) => onChange({ ...value, subject })} directory={directory} />
    </fieldset>
  );
}

function PlacementFields({
  lang,
  value,
  onChange,
  fetcher,
  nameProblem = false,
}: {
  readonly lang: Language;
  /** Whether the short name was refused: it is shown then. */
  readonly nameProblem?: boolean;
  readonly value: Placement;
  readonly onChange: (p: Placement) => void;
  readonly fetcher: Fetch | undefined;
}) {
  // The folder is a choice among those flow-api offers (ADR 0210); the
  // definition names it without the leading "/".
  const load = useCallback(() => readFolders("create", fetcher), [fetcher]);
  const pick = useCallback((path: string) => onChange({ ...value, folder: toMetadata(path) }), [onChange, value]);
  // A stack: the kit's fields carry no gap of their own inside a card or section.
  return (
    <div className={classes.stack}>
      <TextField id="start-title" label={text(lang, "start.titleField")} value={value.title} max={120} onChange={(title) => onChange({ ...value, title, name: slug(title) })} />
      <FolderPicker lang={lang} id="start-folder" value={toPath(value.folder)} onChange={pick} load={load} />
      {/* The short name comes from the title; it is asked for only when it was refused. */}
      <details className="flow-new-advanced" open={nameProblem ? true : undefined}>
        <summary>{text(lang, "new.advanced")}</summary>
        <TextField id="start-name" label={text(lang, "start.nameField")} value={value.name} max={63} onChange={(name) => onChange({ ...value, name })} />
        <p>{text(lang, "new.nameHelp")}</p>
      </details>
    </div>
  );
}

/** One text field of the kit: the label above the control, tied to it by its id. */
function TextField({
  id,
  label,
  value,
  max,
  onChange,
}: {
  readonly id: string;
  readonly label: string;
  readonly value: string;
  readonly max: number;
  readonly onChange: (v: string) => void;
}) {
  return (
    <div className={classes.field}>
      <label htmlFor={id}>{label}</label>
      <input id={id} value={value} maxLength={max} onChange={(e) => onChange(e.target.value)} />
    </div>
  );
}

/** A person or group of the guided start by name; the draft keeps the id (round 2, no. 4). */
function WhoField(props: {
  readonly id: string;
  readonly lang: Language;
  readonly kind: "persons" | "groups";
  readonly label: string;
  readonly value: string;
  readonly onChange: (v: string) => void;
  readonly directory?: Directory | undefined;
}) {
  return (
    <div className={classes.field}>
      <label htmlFor={props.id}>{props.label}</label>
      <PrincipalInput id={props.id} lang={props.lang} kind={props.kind} value={props.value} onChange={props.onChange} directory={props.directory} />
    </div>
  );
}

function Done({ lang, workflow, title }: { readonly lang: Language; readonly workflow: string; readonly title: string }) {
  return (
    <Alert tone="success">
      <Message>
        {text(lang, "start.created", { name: title })} <a href={`/workflows/${encodeURIComponent(workflow)}/edit`}>{text(lang, "start.openDraft")}</a>{" "}
        <a href="/workflows">{text(lang, "start.toLibrary")}</a>
      </Message>
    </Alert>
  );
}

function useAccounts(fetcher: Fetch | undefined): readonly string[] {
  const [accounts, setAccounts] = useState<readonly string[]>([]);
  useEffect(() => {
    void usableAccounts(fetcher).then(setAccounts);
  }, [fetcher]);
  return accounts;
}

// -- guided start --------------------------------------------------------------------

type Trigger = "form" | "schedule" | "event" | "manual";
type Who = "none" | "person" | "group";

interface Field {
  readonly label: string;
  readonly type: "text" | "date" | "number";
  readonly required: boolean;
}

export interface StartPageProps {
  readonly lang: Language;
  readonly csrf: string;
  readonly fetcher?: Fetch;
}

const QUESTIONS: readonly TextKey[] = ["guided.q.when", "guided.q.form", "guided.q.who", "guided.q.result", "guided.q.where"];

function useEvents(lang: Language, fetcher: Fetch | undefined): readonly CatalogEntry[] {
  const [events, setEvents] = useState<readonly CatalogEntry[]>([]);
  useEffect(() => {
    void eventTriggers(lang, fetcher).then(setEvents);
  }, [lang, fetcher]);
  return events;
}

/** The required plain settings of an event trigger the guided start asks for. */
function eventFields(entry: CatalogEntry | undefined, lang: Language): SettingField[] {
  const plain = new Set(["text", "number", "integer", "boolean", "choice"]);
  return entry === undefined ? [] : fieldsOf(entry.schema, lang).filter((f) => f.required && plain.has(f.kind));
}

function settingValue(field: SettingField, raw: string): unknown {
  if (field.kind === "boolean") {
    return raw === "true";
  }
  return field.kind === "number" || field.kind === "integer" ? Number(raw) : raw.trim();
}

export function GuidedStartPage({ lang, csrf, fetcher }: StartPageProps) {
  const accounts = useAccounts(fetcher);
  const events = useEvents(lang, fetcher);
  const [event, setEvent] = useState("");
  const [eventConfig, setEventConfig] = useState<Record<string, string>>({});
  const [step, setStep] = useState(0);
  const [trigger, setTrigger] = useState<Trigger | null>(null);
  const [every, setEvery] = useState("weekly");
  const [fields, setFields] = useState<Field[]>([{ label: "", type: "text", required: true }]);
  const [approver, setApprover] = useState<Who>("none");
  const [decider, setDecider] = useState("");
  const [directory] = useState(() => directoryWith(fetcher));
  const [recipient, setRecipient] = useState<"person" | "group">("person");
  const [reader, setReader] = useState("");
  const [place, setPlace] = useState<Placement>({ title: "", name: "", folder: "", account: "" });
  const [problem, setProblem] = useState("");
  const [created, setCreated] = useState<string | null>(null);
  const [key] = useState(() => crypto.randomUUID());
  const [busy, setBusy] = useState(false);

  if (created !== null) {
    return <Done lang={lang} workflow={created} title={place.title.trim()} />;
  }
  const needsAccount = trigger === "schedule" || trigger === "event" || approver !== "none";
  const chosenEvent = events.find((e) => e.type === event);
  const asked = eventFields(chosenEvent, lang);
  const SUBJECT = /^[A-Za-z0-9][A-Za-z0-9._@-]{0,127}$/;
  const problemOf = (at: number): TextKey | null => {
    if (at === 0) {
      if (trigger === "event") {
        const filled = asked.every((f) => (eventConfig[f.name] ?? "").trim() !== "" && Number.isFinite(f.kind === "number" || f.kind === "integer" ? Number(eventConfig[f.name]) : 0));
        return chosenEvent === undefined || !filled ? "guided.problem.event" : null;
      }
      return trigger === null ? "guided.problem.when" : null;
    }
    if (at === 1 && trigger === "form") {
      const keys = fields.map((f) => slug(f.label, "_", 32));
      return keys.some((k) => k === "") || new Set(keys).size !== keys.length ? "guided.problem.fields" : null;
    }
    if (at === 2) {
      return approver !== "none" && !SUBJECT.test(decider) ? "guided.problem.who" : null;
    }
    if (at === 3) {
      return SUBJECT.test(reader) ? null : "guided.problem.result";
    }
    return at === 4 ? placementProblem(place, needsAccount) : null;
  };
  const next = () => {
    const found = problemOf(step);
    setProblem(found === null ? "" : text(lang, found));
    if (found === null) {
      // Without a form there is nothing to ask about its fields.
      setStep(step === 0 && trigger !== "form" ? 2 : step + 1);
    }
  };
  const back = () => setStep(step === 2 && trigger !== "form" ? 0 : Math.max(0, step - 1));
  const send = async () => {
    const found = problemOf(4);
    if (found !== null) {
      setProblem(text(lang, found));
      return;
    }
    setBusy(true);
    const guided: Record<string, unknown> = {
      trigger,
      approver: approver === "none" ? { kind: "none" } : { kind: approver, subject: decider },
      result: { kind: recipient, subject: reader },
    };
    if (trigger === "form") {
      guided.fields = fields.map((f) => ({ key: slug(f.label, "_", 32), label: f.label.trim(), type: f.type, required: f.required }));
    }
    if (trigger === "schedule") {
      guided.schedule = every;
    }
    if (trigger === "event" && chosenEvent !== undefined) {
      const config = Object.fromEntries(asked.map((f) => [f.name, settingValue(f, eventConfig[f.name] ?? "")]));
      guided.event = Object.keys(config).length === 0 ? { type: chosenEvent.type } : { type: chosenEvent.type, config };
    }
    const request: Record<string, unknown> = { guided, name: place.name, folder: place.folder, title: place.title.trim() };
    if (needsAccount) {
      request.service_account = place.account;
    }
    const answer = await createDraft(request, csrf, key, lang, fetcher);
    setBusy(false);
    if (answer.ok) {
      rememberFolder(toPath(place.folder));
      setCreated(answer.workflow);
    } else {
      setProblem(answer.problem === "" ? text(lang, "unreachable.text") : answer.problem);
    }
  };

  const choice = <T extends string>(value: T, current: T | null, set: (v: T) => void, label: TextKey, group: string): ReactNode => (
    <label key={value} htmlFor={`${group}-${value}`}>
      <input type="radio" id={`${group}-${value}`} name={group} value={value} checked={current === value} onChange={() => set(value)} />{" "}
      {text(lang, label)}
    </label>
  );
  // The question is the heading of the step; its choices are named by it,
  // so it is not repeated as a legend.
  const group = (children: ReactNode): ReactNode => (
    <fieldset className={classes.field} role="radiogroup" aria-labelledby="guided-heading">
      {children}
    </fieldset>
  );
  return (
    <Section
      title={text(lang, QUESTIONS[step] ?? "guided.q.when")}
      id="guided-heading"
      description={text(lang, "guided.progress", { n: String(step + 1), of: String(QUESTIONS.length) })}
    >
      {step === 0 && (
        <>
          {group(
            <>
              {choice("form", trigger, setTrigger, "guided.when.form", "when")}
              {choice("schedule", trigger, setTrigger, "guided.when.schedule", "when")}
              {events.length > 0 && choice("event", trigger, setTrigger, "guided.when.event", "when")}
              {choice("manual", trigger, setTrigger, "guided.when.manual", "when")}
            </>,
          )}
          {trigger === "event" && (
            <>
              <div className={classes.field}>
                <label htmlFor="guided-event">{text(lang, "guided.event")}</label>
                <select id="guided-event" value={event} onChange={(e) => setEvent(e.target.value)}>
                  <option value="">{text(lang, "editor.choose")}</option>
                  {events.map((e) => (
                    <option key={e.type} value={e.type}>
                      {e.link === "" ? e.title[lang] : `${e.link}: ${e.title[lang]}`}
                    </option>
                  ))}
                </select>
              </div>
              {asked.map((f) => (
                <div key={f.name} className={classes.field}>
                  <label htmlFor={`guided-event-${f.name}`}>{f.label}</label>
                  {f.kind === "choice" || f.kind === "boolean" ? (
                    <select
                      id={`guided-event-${f.name}`}
                      value={eventConfig[f.name] ?? ""}
                      aria-describedby={f.help === "" ? undefined : `guided-event-${f.name}-help`}
                      onChange={(e) => setEventConfig({ ...eventConfig, [f.name]: e.target.value })}
                    >
                      <option value="">{text(lang, "editor.choose")}</option>
                      {(f.kind === "boolean" ? [{ value: "true", label: text(lang, "value.yes") }, { value: "false", label: text(lang, "value.no") }] : (f.options ?? [])).map((o) => (
                        <option key={o.value} value={o.value}>
                          {o.label}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <input
                      id={`guided-event-${f.name}`}
                      type="text"
                      inputMode={f.kind === "text" ? undefined : "decimal"}
                      maxLength={Math.min(f.maxLength ?? 500, 500)}
                      value={eventConfig[f.name] ?? ""}
                      aria-describedby={f.help === "" ? undefined : `guided-event-${f.name}-help`}
                      onChange={(e) => setEventConfig({ ...eventConfig, [f.name]: e.target.value })}
                    />
                  )}
                  {f.help !== "" && <p id={`guided-event-${f.name}-help`}>{f.help}</p>}
                </div>
              ))}
            </>
          )}
          {trigger === "schedule" && (
            <div className={classes.field}>
              <label htmlFor="guided-every">{text(lang, "guided.every")}</label>
              <select id="guided-every" value={every} onChange={(e) => setEvery(e.target.value)}>
                <option value="daily">{text(lang, "guided.every.daily")}</option>
                <option value="weekly">{text(lang, "guided.every.weekly")}</option>
                <option value="monthly">{text(lang, "guided.every.monthly")}</option>
              </select>
            </div>
          )}
        </>
      )}
      {step === 1 &&
        fields.map((f, i) => (
          <div key={i} className={classes.cluster}>
            <div className={classes.field}>
              <label htmlFor={`guided-label-${i}`}>{text(lang, "guided.field.label", { n: String(i + 1) })}</label>
              <input
                id={`guided-label-${i}`}
                value={f.label}
                maxLength={80}
                onChange={(e) => setFields(fields.map((g, j) => (j === i ? { ...g, label: e.target.value } : g)))}
              />
            </div>
            <div className={classes.field}>
              <label htmlFor={`guided-type-${i}`}>{text(lang, "guided.field.type", { n: String(i + 1) })}</label>
              <select
                id={`guided-type-${i}`}
                value={f.type}
                onChange={(e) => setFields(fields.map((g, j) => (j === i ? { ...g, type: e.target.value as Field["type"] } : g)))}
              >
                <option value="text">{text(lang, "guided.type.text")}</option>
                <option value="date">{text(lang, "guided.type.date")}</option>
                <option value="number">{text(lang, "guided.type.number")}</option>
              </select>
            </div>
            <div className={classes.field}>
              <label htmlFor={`guided-required-${i}`}>
                <input
                  id={`guided-required-${i}`}
                  type="checkbox"
                  checked={f.required}
                  onChange={(e) => setFields(fields.map((g, j) => (j === i ? { ...g, required: e.target.checked } : g)))}
                />{" "}
                {text(lang, "guided.field.required", { n: String(i + 1) })}
              </label>
            </div>
          </div>
        ))}
      {step === 1 && fields.length < 10 && (
        <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={() => setFields([...fields, { label: "", type: "text", required: false }])}>
          {text(lang, "guided.field.add")}
        </button>
      )}
      {step === 2 && (
        <>
          {group(
            <>
              {choice("none", approver, setApprover, "guided.who.none", "who")}
              {choice("person", approver, setApprover, "guided.who.person", "who")}
              {choice("group", approver, setApprover, "guided.who.group", "who")}
            </>,
          )}
          {approver !== "none" && (
            <WhoField
              id="guided-decider"
              lang={lang}
              kind={approver === "person" ? "persons" : "groups"}
              label={text(lang, approver === "person" ? "guided.who.personField" : "guided.who.groupField")}
              value={decider}
              onChange={setDecider}
              directory={directory}
            />
          )}
        </>
      )}
      {step === 3 && (
        <>
          {group(
            <>
              {choice("person", recipient, setRecipient, "guided.who.person", "result")}
              {choice("group", recipient, setRecipient, "guided.who.group", "result")}
            </>,
          )}
          <WhoField
            id="guided-reader"
            lang={lang}
            kind={recipient === "person" ? "persons" : "groups"}
            label={text(lang, recipient === "person" ? "guided.who.personField" : "guided.who.groupField")}
            value={reader}
            onChange={setReader}
            directory={directory}
          />
        </>
      )}
      {step === 4 && (
        <>
          <PlacementFields lang={lang} value={place} onChange={setPlace} fetcher={fetcher} />
          {needsAccount && (
            <AccountChoice lang={lang} accounts={accounts} value={place.account} onChange={(account) => setPlace({ ...place, account })} />
          )}
        </>
      )}
      {problem !== "" && (
        <Alert tone="error">
          <Message>{problem}</Message>
        </Alert>
      )}
      <div className={classes.formActions}>
        {step < 4 ? (
          <button type="button" className={classes.btn} data-pk-variant="primary" onClick={next}>
            {text(lang, "guided.next")}
          </button>
        ) : (
          <button type="button" className={classes.btn} data-pk-variant="primary" disabled={busy} onClick={() => void send()}>
            {text(lang, "start.create")}
          </button>
        )}
        {step > 0 && (
          <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={back}>
            {text(lang, "guided.back")}
          </button>
        )}
      </div>
    </Section>
  );
}

// -- template gallery ----------------------------------------------------------------

// An address in the contact of the installation, for a prepared mail.
const MAIL_IN = /[^\s@<>()",;]{1,64}@[^\s@<>()",;]{1,190}\.[A-Za-z]{2,24}/;

/** Who may unlock a template and how to ask them (#66 study, 10 of 100):
 * the contact of the installation, with a prepared mail when it holds an
 * address; without a contact, the administration of Flow. */
export function AskToUnlock({ lang, title, reason, contact }: { readonly lang: Language; readonly title: string; readonly reason: string; readonly contact: string | null }) {
  const mail = contact === null ? null : (MAIL_IN.exec(contact)?.[0] ?? null);
  const subject = text(lang, "templates.askSubject", { name: title });
  const body = text(lang, "templates.askBody", { name: title, reason });
  return (
    <p>
      {contact === null ? text(lang, "templates.askAdmin") : text(lang, "templates.askContact", { contact })}
      {mail !== null && (
        <>
          {" "}
          <a href={`mailto:${mail}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`}>{text(lang, "templates.askMail")}</a>
        </>
      )}
    </p>
  );
}

export function TemplatesPage({
  lang,
  csrf,
  fetcher,
  roles = [],
  contact = null,
}: StartPageProps & { readonly roles?: readonly string[]; readonly contact?: string | null }) {
  // Who sets up connections gets the way there from a template that needs one.
  const admin = roles.includes("flow-admin");
  const accounts = useAccounts(fetcher);
  const [list, setList] = useState<Loaded<Template[]> | null>(null);
  const [chosen, setChosen] = useState<Template | null>(null);
  const [place, setPlace] = useState<Placement>({ title: "", name: "", folder: "", account: "" });
  const [problem, setProblem] = useState("");
  const [created, setCreated] = useState<string | null>(null);
  const [key, setKey] = useState(() => crypto.randomUUID());
  const [removing, setRemoving] = useState<Template | null>(null);
  const [removeFailed, setRemoveFailed] = useState(false);
  const [version, setVersion] = useState(0);
  // The connections of the chosen folder, null until they are read.
  const [usable, setUsable] = useState<readonly UsableConnection[] | null>(null);
  const [linked, setLinked] = useState<Readonly<Record<string, string>>>({});
  const [people, setPeople] = useState<Readonly<Record<string, Named>>>({});
  const [directory] = useState(() => directoryWith(fetcher));
  const asks = chosen !== null && chosen.connections.length > 0;
  useEffect(() => {
    setUsable(null);
    setLinked({});
    if (!asks || place.folder === "") {
      return;
    }
    let current = true;
    void usableConnections(toPath(place.folder), fetcher).then((list) => {
      if (current) {
        setUsable(list);
      }
    });
    return () => {
      current = false;
    };
  }, [asks, place.folder, fetcher]);
  const fitting = (needed: NeededConnection) => (usable ?? []).filter((c) => c.provider === needed.provider).map((c) => c.name);
  const connectionOf = (needed: NeededConnection) => {
    const options = fitting(needed);
    return linked[needed.name] ?? (options.length === 1 ? (options[0] ?? "") : "");
  };
  useEffect(() => {
    void templates(lang, fetcher).then(setList);
  }, [lang, fetcher, version]);

  const chosenId = chosen?.id ?? null;
  useEffect(() => {
    // The form takes the place of the tiles: the keyboard goes with it.
    if (chosenId !== null) {
      document.getElementById("start-title")?.focus();
    }
  }, [chosenId]);
  // The only service account is chosen already.
  const account = place.account !== "" ? place.account : accounts.length === 1 ? (accounts[0] ?? "") : "";

  if (list === null) {
    return <Loading lang={lang} />;
  }
  if (list.kind !== "ok") {
    return (
      <Alert tone="error">
        <Message>{text(lang, list.kind === "forbidden" ? "templates.forbidden" : "unreachable.text")}</Message>
      </Alert>
    );
  }
  if (created !== null) {
    return <Done lang={lang} workflow={created} title={place.title.trim()} />;
  }
  const take = (t: Template) => {
    setChosen(t);
    setPlace({ title: t.title, name: slug(t.title), folder: "", account: "" });
    setPeople({});
    setProblem("");
    setKey(crypto.randomUUID());
  };
  const send = async () => {
    if (chosen === null) {
      return;
    }
    const found = placementProblem({ ...place, account }, chosen.own === null);
    if (found !== null) {
      setProblem(text(lang, found));
      return;
    }
    if (chosen.connections.some((c) => connectionOf(c) === "")) {
      setProblem(text(lang, "start.problem.connection"));
      return;
    }
    if (chosen.who.some((w) => (people[w.name] ?? NOBODY).subject.trim() === "")) {
      setProblem(text(lang, "start.problem.who"));
      return;
    }
    const who = chosen.who.length > 0 ? { who: Object.fromEntries(chosen.who.map((w) => [w.name, { kind: (people[w.name] ?? NOBODY).kind, subject: (people[w.name] ?? NOBODY).subject.trim() }])) } : {};
    const connections = asks ? { connections: Object.fromEntries(chosen.connections.map((c) => [c.name, connectionOf(c)])) } : {};
    const where = { name: place.name, folder: place.folder, title: place.title.trim() };
    // An own template keeps the identity it was released with (ADR 0189).
    const request = chosen.own === null ? { template: chosen.id, ...where, service_account: account, ...connections, ...who } : { own_template: chosen.own, ...where };
    const answer = await createDraft(request, csrf, key, lang, fetcher);
    if (answer.ok) {
      rememberFolder(toPath(place.folder));
      setCreated(answer.workflow);
    } else {
      // A new try is a new command: the refused one is answered from its key.
      setKey(crypto.randomUUID());
      setProblem(answer.code === "FLOW-CLONE-NAME-TAKEN" ? text(lang, "copy.taken") : answer.problem === "" ? text(lang, "unreachable.text") : answer.problem);
    }
  };
  const remove = async () => {
    if (removing?.own == null) {
      return;
    }
    const done = await removeTemplate(removing.own, csrf, fetcher);
    setRemoving(null);
    setRemoveFailed(!done);
    if (chosen?.id === removing.id) {
      setChosen(null);
    }
    setVersion((v) => v + 1);
  };
  const tiles = (shown: readonly Template[]) => (
    <ul className={classes.tiles}>
      {shown.map((t) => (
          <li key={t.id} className={classes.tile} data-pk-state={t.locked === null ? "open" : "no_access"}>
            <span className={classes.tileSymbol}>
              <Icon name="flow" />
            </span>
            <h3 className={classes.tileName}>{t.title}</h3>
            {t.locked !== null ? (
              <>
                <p className={classes.tileStatus}>
                  <Icon name="lock" /> {text(lang, "templates.locked")}
                </p>{" "}
                <p className={classes.tileContact}>{t.locked}</p>
                {admin ? (
                  <p>
                    <a href="/admin/connections">{text(lang, "templates.toConnections")}</a>
                  </p>
                ) : (
                  <AskToUnlock lang={lang} title={t.title} reason={t.locked} contact={contact} />
                )}
              </>
            ) : (
              <>
                <p className={classes.tilePurpose}>{t.description}</p>
                <p>
                  <button type="button" className={classes.btn} data-pk-variant="secondary" aria-label={text(lang, "templates.takeNamed", { name: t.title })} onClick={() => take(t)}>
                    {text(lang, "templates.take")}
                  </button>
                </p>
              </>
            )}
            {t.removable && (
              <p>
                <button type="button" className={classes.btn} data-pk-variant="ghost" aria-label={text(lang, "templates.removeNamed", { name: t.title })} onClick={() => setRemoving(t)}>
                  {text(lang, "templates.remove")}
                </button>
              </p>
            )}
          </li>
        ))}
      </ul>
  );
  if (chosen !== null) {
    return (
      <Card title={text(lang, "templates.from", { name: chosen.title })} id="templates-chosen">
        <PlacementFields lang={lang} value={place} onChange={setPlace} fetcher={fetcher} nameProblem={problem !== "" && (problem === text(lang, "copy.taken") || problem === text(lang, "start.problem.name"))} />
        {chosen.own === null && <AccountChoice lang={lang} accounts={accounts} value={account} onChange={(next) => setPlace({ ...place, account: next })} />}
        {chosen.who.map((w) => (
          <PeopleChoice key={w.name} lang={lang} needed={w} value={people[w.name] ?? NOBODY} onChange={(v) => setPeople({ ...people, [w.name]: v })} directory={directory} />
        ))}
        {usable !== null &&
          chosen.connections.map((c) => (
            <ConnectionChoice key={c.name} lang={lang} needed={c} options={fitting(c)} value={connectionOf(c)} admin={admin} onChange={(name) => setLinked({ ...linked, [c.name]: name })} />
          ))}
        {problem !== "" && (
          <Alert tone="error">
            <Message>{problem}</Message>
          </Alert>
        )}
        <div className={classes.formActions}>
          <button type="button" className={classes.btn} data-pk-variant="primary" onClick={() => void send()}>
            {text(lang, "start.create")}
          </button>
          <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={() => setChosen(null)}>
            {text(lang, "templates.back")}
          </button>
        </div>
      </Card>
    );
  }
  const shipped = list.value.filter((t) => t.own === null);
  const own = list.value.filter((t) => t.own !== null);
  return (
    <>
    <Section title={text(lang, "templates.title")} id="templates-heading">
      {tiles(shipped)}
    </Section>
    <Section title={text(lang, "templates.own")} id="templates-own">
      {own.length === 0 ? <p>{text(lang, "templates.ownNone")}</p> : tiles(own)}
      {removeFailed && (
        <Alert tone="error">
          <Message>{text(lang, "templates.removeFailed")}</Message>
        </Alert>
      )}
      {removing !== null && (
        <Confirm lang={lang} action="template.remove" title={text(lang, "templates.removeTitle", { name: removing.title })} confirm={text(lang, "templates.remove")} onConfirm={() => void remove()} onCancel={() => setRemoving(null)}>
          <p>{text(lang, "templates.removeText")}</p>
        </Confirm>
      )}
    </Section>
    </>
  );
}
