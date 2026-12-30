// The rest of "Verwaltung" (FL-10, FL-34, FL-37, FL-40; FLO-12, FLO-55):
// "Not-Aus", "Verbindungen", "Angebundene Dienste" and "Prüfspur". flow-api
// decides every right on every request; a 403 is "Kein Zugang" here
// (FLO-12-A5), and the console never decides access from the roles it was
// told. A secret is typed once, sent once and never shown or asked for again.
import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { classes, type Language } from "@papaia/kit";
import {
  audit,
  connections,
  createConnection,
  DATA_CLASSES,
  EFFECTS,
  halt,
  NAME,
  services,
  setSecret,
  setSwitch,
  share,
  type Audit,
  type AuditFilter,
  type AuditRow,
  type Connection,
  type Halt,
  type Outcome,
  type Services,
} from "./adminApi";
import type { Fetch } from "./api";
import { Refused, SERVICE_TONES } from "./Admin";
import { Confirm } from "./Confirm";
import { CopyButton } from "./Copy";
import { csvChecksum, downloadCsv, toCsv } from "./csv";
import { text, type TextKey } from "./i18n";
import { Alert, Badge, Empty, Grid, HelpLabel, Icon, Message, Section, type Tone } from "./kit";
import { formatWhen } from "./labels";
import type { Loaded } from "./startApi";

export interface AdminPageProps {
  readonly lang: Language;
  readonly csrf: string;
  readonly fetcher?: Fetch | undefined;
}

const REASON_MAX = 500;
const SUBJECT_MAX = 255;
const SECRET_MAX = 8192;
const FOLDER = /^\/([a-z0-9][a-z0-9_-]{0,62}(\/[a-z0-9][a-z0-9_-]{0,62}){0,3})?$/;

function useReload<T>(load: () => Promise<Loaded<T>>): [Loaded<T> | null, () => void] {
  const [state, setState] = useState<Loaded<T> | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    let live = true;
    void load().then((v) => {
      if (live) {
        setState(v);
      }
    });
    return () => {
      live = false;
    };
  }, [load, round]);
  return [state, () => setRound((n) => n + 1)];
}

/** A field of an admin form; its hint opens on demand and stays its description (`${id}-help`). */
function Field({
  id,
  label,
  children,
  hint,
  lang,
}: {
  readonly id: string;
  readonly label: string;
  readonly hint?: string;
  readonly lang?: Language;
  readonly children: ReactNode;
}) {
  return (
    <div className={classes.field}>
      {hint !== undefined && lang !== undefined ? (
        <HelpLabel lang={lang} htmlFor={id} label={label} help={<p>{hint}</p>} />
      ) : (
        <label htmlFor={id}>{label}</label>
      )}
      {children}
    </div>
  );
}

function Said({ lang, outcome }: { readonly lang: Language; readonly outcome: Outcome | null }) {
  if (outcome === null) {
    return null;
  }
  if (outcome.ok) {
    return (
      <Alert tone="success">
        <Message>{text(lang, "admin.saved")}</Message>
      </Alert>
    );
  }
  return (
    <Alert tone="error">
      <Message>{outcome.forbidden ? text(lang, "admin.noAccessText") : outcome.problem || text(lang, "admin.failed")}</Message>
    </Alert>
  );
}

// -- Verbindungen ------------------------------------------------------------------

function ConnectionTable({ lang, list }: { readonly lang: Language; readonly list: readonly Connection[] }) {
  if (list.length === 0) {
    return <Empty text={text(lang, "admin.connections.empty")} symbol="external-link" />;
  }
  return (
    <div className={classes.tableScroll} tabIndex={0} aria-label={text(lang, "admin.connections.title")}>
      <table className={classes.table}>
        <thead>
          <tr>
            <th scope="col">{text(lang, "admin.connections.name")}</th>
            <th scope="col">{text(lang, "admin.connections.folder")}</th>
            <th scope="col">{text(lang, "admin.connections.effect")}</th>
            <th scope="col">{text(lang, "admin.connections.hosts")}</th>
            <th scope="col">{text(lang, "admin.connections.dataClass")}</th>
            <th scope="col">{text(lang, "admin.connections.state")}</th>
            <th scope="col">{text(lang, "admin.connections.shared")}</th>
          </tr>
        </thead>
        <tbody>
          {list.map((c) => (
            <tr key={c.name}>
              <td>{c.name}</td>
              <td>{c.folder}</td>
              <td>{effectText(lang, c.effect)}</td>
              <td>{c.hosts.join(", ")}</td>
              <td>{dataClassText(lang, c.dataClass)}</td>
              <td>
                {c.inForce === null ? (
                  <Badge text={text(lang, "admin.connections.proposed")} tone="warning" />
                ) : (
                  <Badge text={text(lang, "admin.connections.inForce")} tone="success" />
                )}
              </td>
              <td>{c.useRights.length === 0 ? "–" : c.useRights.map((r) => (r.name === "" ? r.subject : r.name)).join(", ")}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function effectText(lang: Language, effect: string): string {
  return (EFFECTS as readonly string[]).includes(effect) ? text(lang, `admin.effect.${effect}` as TextKey) : effect;
}

function dataClassText(lang: Language, value: string): string {
  return (DATA_CLASSES as readonly string[]).includes(value) ? text(lang, `admin.dataClass.${value}` as TextKey) : value;
}

// Providers whose connection verifies calls that come in (ADR 0201): hosts optional.
const RECEIVING_ONLY: ReadonlySet<string> = new Set(["webhook"]);

function CreateConnection({ lang, csrf, fetcher, onDone }: AdminPageProps & { readonly onDone: () => void }) {
  const [form, setForm] = useState({ name: "", provider: "", contract: "", effect: "read", hosts: "", data_class: "internal", folder: "/" });
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [busy, setBusy] = useState(false);
  const [key] = useState(() => crypto.randomUUID());
  const set = (name: keyof typeof form) => (e: { target: { value: string } }) => setForm({ ...form, [name]: e.target.value });
  const receiving = RECEIVING_ONLY.has(form.provider.trim());
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const hosts = form.hosts.split(/[\s,]+/).filter((h) => h !== "");
    if (!NAME.test(form.name) || (!receiving && hosts.length === 0) || !FOLDER.test(form.folder)) {
      setOutcome({ ok: false, forbidden: false, problem: text(lang, "admin.connections.invalid") });
      return;
    }
    setBusy(true);
    void createConnection({ ...form, hosts }, csrf, key, lang, fetcher).then((done) => {
      setBusy(false);
      setOutcome(done);
      if (done.ok) {
        onDone();
      }
    });
  };
  return (
    <form onSubmit={submit} aria-labelledby="connection-create" noValidate>
      <h3 id="connection-create">{text(lang, "admin.connections.create")}</h3>
      <Field id="c-name" label={text(lang, "admin.connections.name")} lang={lang} hint={text(lang, "admin.connections.nameHint")}>
        <input id="c-name" required maxLength={63} value={form.name} onChange={set("name")} aria-describedby="c-name-help" />
      </Field>
      <Field id="c-provider" label={text(lang, "admin.connections.provider")}>
        <input id="c-provider" required maxLength={64} value={form.provider} onChange={set("provider")} />
      </Field>
      <Field id="c-contract" label={text(lang, "admin.connections.contract")} lang={lang} hint={text(lang, "admin.connections.contractHint")}>
        <input id="c-contract" required maxLength={80} value={form.contract} onChange={set("contract")} aria-describedby="c-contract-help" />
      </Field>
      <Field id="c-effect" label={text(lang, "admin.connections.effect")}>
        <select id="c-effect" value={form.effect} onChange={set("effect")}>
          {EFFECTS.map((v) => (
            <option key={v} value={v}>
              {effectText(lang, v)}
            </option>
          ))}
        </select>
      </Field>
      <Field
        id="c-hosts"
        label={text(lang, "admin.connections.hosts")}
        lang={lang}
        hint={text(lang, receiving ? "admin.connections.hostsReceiving" : "admin.connections.hostsHint")}
      >
        <input id="c-hosts" required={!receiving} maxLength={1000} value={form.hosts} onChange={set("hosts")} aria-describedby="c-hosts-help" />
      </Field>
      <Field id="c-class" label={text(lang, "admin.connections.dataClass")}>
        <select id="c-class" value={form.data_class} onChange={set("data_class")}>
          {DATA_CLASSES.map((v) => (
            <option key={v} value={v}>
              {dataClassText(lang, v)}
            </option>
          ))}
        </select>
      </Field>
      <Field id="c-folder" label={text(lang, "admin.connections.folder")} lang={lang} hint={text(lang, "admin.connections.folderHint")}>
        <input id="c-folder" required maxLength={255} value={form.folder} onChange={set("folder")} aria-describedby="c-folder-help" />
      </Field>
      <Said lang={lang} outcome={outcome} />
      <div className={classes.formActions}>
        <button type="submit" className={classes.btn} data-pk-variant="primary" disabled={busy}>
          {text(lang, "admin.connections.createButton")}
        </button>
      </div>
    </form>
  );
}

function ShareConnection({ lang, csrf, fetcher, names, onDone }: AdminPageProps & { readonly names: readonly string[]; readonly onDone: () => void }) {
  const [connection, setConnection] = useState(names[0] ?? "");
  const [kind, setKind] = useState("group");
  const [subject, setSubject] = useState("");
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const who = subject.trim();
    if (connection === "" || who === "" || who.length > SUBJECT_MAX) {
      setOutcome({ ok: false, forbidden: false, problem: text(lang, "admin.connections.shareInvalid") });
      return;
    }
    void share(connection, kind, who, csrf, crypto.randomUUID(), lang, fetcher).then((done) => {
      setOutcome(done);
      if (done.ok) {
        setSubject("");
        onDone();
      }
    });
  };
  return (
    <form onSubmit={submit} aria-labelledby="connection-share" noValidate>
      <h3 id="connection-share">{text(lang, "admin.connections.share")}</h3>
      <p>{text(lang, "admin.connections.shareText")}</p>
      <Field id="s-connection" label={text(lang, "admin.connections.name")}>
        <select id="s-connection" value={connection} onChange={(e) => setConnection(e.target.value)}>
          {names.map((n) => (
            <option key={n} value={n}>
              {n}
            </option>
          ))}
        </select>
      </Field>
      <Field id="s-kind" label={text(lang, "admin.connections.kind")}>
        <select id="s-kind" value={kind} onChange={(e) => setKind(e.target.value)}>
          <option value="group">{text(lang, "admin.connections.kindGroup")}</option>
          <option value="person">{text(lang, "admin.connections.kindPerson")}</option>
        </select>
      </Field>
      <Field id="s-subject" label={text(lang, "admin.connections.subject")}>
        <input id="s-subject" required maxLength={SUBJECT_MAX} value={subject} onChange={(e) => setSubject(e.target.value)} />
      </Field>
      <Said lang={lang} outcome={outcome} />
      <div className={classes.formActions}>
        <button type="submit" className={classes.btn} data-pk-variant="secondary">
          {text(lang, "admin.connections.shareButton")}
        </button>
      </div>
    </form>
  );
}

function SecretForm({ lang, csrf, fetcher, names }: AdminPageProps & { readonly names: readonly string[] }) {
  const [connection, setConnection] = useState(names[0] ?? "");
  const [name, setName] = useState("");
  const [value, setValue] = useState("");
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const sent = value;
    // The field is emptied at once: the value stays in no state of the page.
    setValue("");
    if (connection === "" || !/^[a-z][a-z0-9_-]{0,62}$/.test(name) || sent === "" || sent.length > SECRET_MAX) {
      setOutcome({ ok: false, forbidden: false, problem: text(lang, "admin.secret.invalid") });
      return;
    }
    void setSecret(connection, name, sent, csrf, crypto.randomUUID(), lang, fetcher).then(setOutcome);
  };
  return (
    <form onSubmit={submit} aria-labelledby="connection-secret" noValidate autoComplete="off">
      <h3 id="connection-secret">{text(lang, "admin.secret.title")}</h3>
      <p>{text(lang, "admin.secret.text")}</p>
      <Field id="k-connection" label={text(lang, "admin.connections.name")}>
        <select id="k-connection" value={connection} onChange={(e) => setConnection(e.target.value)}>
          {names.map((n) => (
            <option key={n} value={n}>
              {n}
            </option>
          ))}
        </select>
      </Field>
      <Field id="k-name" label={text(lang, "admin.secret.name")}>
        <input id="k-name" required maxLength={63} value={name} onChange={(e) => setName(e.target.value)} />
      </Field>
      <Field id="k-value" label={text(lang, "admin.secret.value")}>
        <input
          id="k-value"
          type="password"
          autoComplete="new-password"
          required
          maxLength={SECRET_MAX}
          value={value}
          onChange={(e) => setValue(e.target.value)}
        />
      </Field>
      <Said lang={lang} outcome={outcome} />
      <div className={classes.formActions}>
        <button type="submit" className={classes.btn} data-pk-variant="secondary">
          {text(lang, "admin.secret.button")}
        </button>
      </div>
    </form>
  );
}

export function ConnectionsPage({ lang, csrf, fetcher }: AdminPageProps) {
  const load = useCallback(() => connections(fetcher), [fetcher]);
  const [state, reload] = useReload(load);
  if (state === null || state.kind !== "ok") {
    return <Refused lang={lang} state={state} />;
  }
  const names = state.value.map((c) => c.name);
  return (
    <>
      <Section title={text(lang, "admin.connections.title")} id="connections-heading" lang={lang} about={text(lang, "admin.connections.description")}>
        <ConnectionTable lang={lang} list={state.value} />
      </Section>
      <Section title={text(lang, "admin.connections.change")} id="connections-change">
        <CreateConnection lang={lang} csrf={csrf} fetcher={fetcher} onDone={reload} />
        {names.length > 0 && (
          <>
            <ShareConnection key={`share-${names.join(",")}`} lang={lang} csrf={csrf} fetcher={fetcher} names={names} onDone={reload} />
            <SecretForm key={`secret-${names.join(",")}`} lang={lang} csrf={csrf} fetcher={fetcher} names={names} />
          </>
        )}
      </Section>
    </>
  );
}

// -- Angebundene Dienste -------------------------------------------------------------

export function ServicesPage({ lang, fetcher }: Omit<AdminPageProps, "csrf">) {
  const load = useCallback(() => services(lang, fetcher), [lang, fetcher]);
  const [state] = useReload<Services>(load);
  if (state === null || state.kind !== "ok") {
    return <Refused lang={lang} state={state} />;
  }
  return (
    <Section title={text(lang, "admin.services.title")} id="services-heading" lang={lang} about={text(lang, "admin.services.description")}>
      {state.value.services.length === 0 ? (
        <Empty text={text(lang, "admin.settings.none")} symbol="data" />
      ) : (
        <div className={classes.tableScroll} tabIndex={0} aria-label={text(lang, "admin.services.title")}>
          <table className={classes.table}>
            <thead>
              <tr>
                <th scope="col">{text(lang, "admin.services.service")}</th>
                <th scope="col">{text(lang, "admin.services.state")}</th>
                <th scope="col">{text(lang, "admin.services.reason")}</th>
              </tr>
            </thead>
            <tbody>
              {state.value.services.map((s) => (
                <tr key={s.id} data-service={s.id}>
                  <td>{s.name}</td>
                  <td>
                    <Badge text={text(lang, `admin.services.state.${s.state}` as TextKey)} tone={SERVICE_TONES[s.state] ?? "neutral"} />
                  </td>
                  <td>{s.reason === "" ? "–" : s.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}

// -- Not-Aus -------------------------------------------------------------------------

type Scope = "global" | "folder" | "workflow";

function scopeOf(kind: Scope, target: string): string | null {
  if (kind === "global") {
    return "global";
  }
  const t = target.trim();
  if (kind === "folder") {
    return FOLDER.test(t) && t !== "/" ? `folder:${t}` : null;
  }
  return NAME.test(t) ? `workflow:${t}` : null;
}

function scopeText(lang: Language, scope: string): string {
  if (scope === "global") {
    return text(lang, "admin.halt.scopeGlobal");
  }
  if (scope === "platform") {
    return text(lang, "admin.halt.scopePlatform");
  }
  const [kind, name] = [scope.slice(0, scope.indexOf(":")), scope.slice(scope.indexOf(":") + 1)];
  const keys: Readonly<Record<string, TextKey>> = {
    folder: "admin.halt.scopeFolder",
    workflow: "admin.halt.scopeWorkflow",
    provider: "admin.halt.scopeProvider",
    capability: "admin.halt.scopeProvider",
  };
  const key = keys[kind];
  return key === undefined ? scope : text(lang, key, { name });
}

export function EmergencyStopPage({ lang, csrf, fetcher }: AdminPageProps) {
  const load = useCallback(() => halt(lang, fetcher), [lang, fetcher]);
  const [state, reload] = useReload<Halt>(load);
  const [kind, setKind] = useState<Scope>("global");
  const [target, setTarget] = useState("");
  const [reason, setReason] = useState("");
  const [clearing, setClearing] = useState("");
  const [clearReason, setClearReason] = useState("");
  const [asking, setAsking] = useState<{ scope: string; on: boolean; reason: string } | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [busy, setBusy] = useState(false);
  if (state === null || state.kind !== "ok") {
    return <Refused lang={lang} state={state} />;
  }
  const on = state.value.switches;
  const ask = (e: FormEvent) => {
    e.preventDefault();
    const scope = scopeOf(kind, target);
    if (scope === null || reason.length > REASON_MAX) {
      setOutcome({ ok: false, forbidden: false, problem: text(lang, "admin.halt.invalid") });
      return;
    }
    if (reason.trim() === "") {
      // flow-control keeps the reason of every switch (AR-48).
      setOutcome({ ok: false, forbidden: false, problem: text(lang, "admin.halt.reasonRequired") });
      return;
    }
    setAsking({ scope, on: true, reason: reason.trim() });
  };
  const askClear = (e: FormEvent) => {
    e.preventDefault();
    const scope = clearing === "" ? (on[0] ?? "") : clearing;
    if (scope === "" || clearReason.trim() === "" || clearReason.length > REASON_MAX) {
      setOutcome({ ok: false, forbidden: false, problem: text(lang, "admin.halt.reasonRequired") });
      return;
    }
    setAsking({ scope, on: false, reason: clearReason.trim() });
  };
  const confirm = () => {
    if (asking === null) {
      return;
    }
    setBusy(true);
    void setSwitch(asking.scope, asking.on, asking.reason, csrf, crypto.randomUUID(), lang, fetcher).then((done) => {
      setBusy(false);
      setAsking(null);
      setOutcome(done);
      if (done.ok) {
        setReason("");
        setClearReason("");
        reload();
      }
    });
  };
  return (
    <>
      {state.value.stopped && (
        <Alert tone="error">
          <Message>{state.value.notice}</Message>
        </Alert>
      )}
      <Section title={text(lang, "admin.halt.active")} id="halt-active" lang={lang} about={text(lang, "admin.halt.description")}>
        {on.length === 0 ? (
          <Empty text={text(lang, "admin.halt.none")} symbol="circle-check" />
        ) : (
          <ul>
            {on.map((s) => (
              <li key={s}>{scopeText(lang, s)}</li>
            ))}
          </ul>
        )}
      </Section>
      <Section title={text(lang, "admin.halt.set")} id="halt-set">
        <form onSubmit={ask} noValidate>
          <Field id="h-scope" label={text(lang, "admin.halt.scope")}>
            <select id="h-scope" value={kind} onChange={(e) => setKind(e.target.value as Scope)}>
              <option value="global">{text(lang, "admin.halt.scopeGlobal")}</option>
              <option value="folder">{text(lang, "admin.halt.kindFolder")}</option>
              <option value="workflow">{text(lang, "admin.halt.kindWorkflow")}</option>
            </select>
          </Field>
          {kind !== "global" && (
            <Field id="h-target" label={text(lang, kind === "folder" ? "admin.halt.folder" : "admin.halt.workflow")}>
              <input id="h-target" required maxLength={255} value={target} onChange={(e) => setTarget(e.target.value)} />
            </Field>
          )}
          <Field id="h-reason" label={text(lang, "admin.halt.reason")}>
            <input id="h-reason" required maxLength={REASON_MAX} value={reason} onChange={(e) => setReason(e.target.value)} />
          </Field>
          <div className={classes.formActions}>
            <button type="submit" className={classes.btn} data-pk-variant="danger">
              {text(lang, "admin.halt.setButton")}
            </button>
          </div>
        </form>
      </Section>
      {on.length > 0 && (
        <Section title={text(lang, "admin.halt.clear")} id="halt-clear">
          <form onSubmit={askClear} noValidate>
            <Field id="h-clear" label={text(lang, "admin.halt.scope")}>
              <select id="h-clear" value={clearing === "" ? on[0] : clearing} onChange={(e) => setClearing(e.target.value)}>
                {on.map((s) => (
                  <option key={s} value={s}>
                    {scopeText(lang, s)}
                  </option>
                ))}
              </select>
            </Field>
            <Field id="h-clear-reason" label={text(lang, "admin.halt.reason")}>
              <input id="h-clear-reason" required maxLength={REASON_MAX} value={clearReason} onChange={(e) => setClearReason(e.target.value)} />
            </Field>
            <div className={classes.formActions}>
              <button type="submit" className={classes.btn} data-pk-variant="primary">
                {text(lang, "admin.halt.clearButton")}
              </button>
            </div>
          </form>
        </Section>
      )}
      <Said lang={lang} outcome={outcome} />
      {asking !== null && (
        <Confirm
          lang={lang}
          action={asking.on ? "halt.set" : "halt.clear"}
          title={text(lang, asking.on ? "admin.halt.confirmSet" : "admin.halt.confirmClear", { scope: scopeText(lang, asking.scope) })}
          confirm={text(lang, asking.on ? "admin.halt.setButton" : "admin.halt.clearButton")}
          busy={busy}
          onConfirm={confirm}
          onCancel={() => setAsking(null)}
        >
          <p>{text(lang, asking.on ? "admin.halt.confirmSetText" : "admin.halt.confirmClearText")}</p>
        </Confirm>
      )}
    </>
  );
}

// -- Prüfspur --------------------------------------------------------------------------

const EMPTY_FILTER: AuditFilter = { action: "", actor: "", run: "", from: "", to: "" };

// German and English names of the actions the view shows; another action
// shows as flow-api names it.
const AUDIT_ACTIONS: Readonly<Record<string, TextKey>> = {
  "run.started": "admin.audit.actions.runStarted",
  "approval.decided": "admin.audit.actions.approvalDecided",
  cancel: "admin.audit.actions.cancel",
  continue: "admin.audit.actions.continue",
  erase: "admin.audit.actions.erase",
  kill_on: "admin.audit.actions.killOn",
  kill_off: "admin.audit.actions.killOff",
  restrict_on: "admin.audit.actions.restrictOn",
  restrict_off: "admin.audit.actions.restrictOff",
};
const AUDIT_RESULTS: Readonly<Record<string, TextKey>> = {
  done: "admin.audit.results.done",
  denied: "admin.audit.results.denied",
  error: "admin.audit.results.error",
};
// The way a run was started (the reason of `run.started`).
const AUDIT_WAYS: Readonly<Record<string, TextKey>> = {
  manual: "admin.audit.ways.manual",
  form: "admin.audit.ways.form",
  webhook: "admin.audit.ways.webhook",
  schedule: "admin.audit.ways.schedule",
  event: "admin.audit.ways.event",
  module: "admin.audit.ways.module",
  assistant: "admin.audit.ways.assistant",
  retry: "admin.audit.ways.retry",
};

function labelled(lang: Language, labels: Readonly<Record<string, TextKey>>, value: string): string {
  const key = Object.prototype.hasOwnProperty.call(labels, value) ? labels[value] : undefined;
  return key === undefined ? value : text(lang, key);
}

function auditWhen(lang: Language, row: AuditRow): ReactNode {
  const at = new Date(row.at);
  // To the second: an audit orders what happened in the same minute.
  return row.at === "" || Number.isNaN(at.getTime()) ? "–" : <time dateTime={row.at}>{formatWhen(lang, row.at, true)}</time>;
}

function auditActor(row: AuditRow): string {
  if (row.actor === "") {
    return "–";
  }
  return row.actorName === "" ? row.actor : `${row.actorName} (${row.actor})`;
}

function auditObject(lang: Language, row: AuditRow): string {
  const task = /^approval_task\/([0-9]{1,18})$/.exec(row.object);
  if (task !== null) {
    return text(lang, "admin.audit.task", { id: task[1]! });
  }
  if (row.versionNumber !== "") {
    return text(lang, "admin.audit.version", { version: row.versionNumber });
  }
  if (row.version !== "") {
    return text(lang, "admin.audit.version", { version: row.version.slice(0, 19) });
  }
  return row.object || "–";
}

function auditResult(lang: Language, row: AuditRow): string {
  if (row.result === "") {
    return "–";
  }
  const said = labelled(lang, AUDIT_RESULTS, row.result);
  return row.code === "" ? said : `${said}: ${row.code}`;
}

function auditReason(lang: Language, row: AuditRow): string {
  if (row.reason === "") {
    return "–";
  }
  return row.action === "run.started" ? labelled(lang, AUDIT_WAYS, row.reason) : row.reason;
}

/** The shown rows of the audit as CSV, in the words of the table; the time as ISO for sorting. */
export function auditCsv(lang: Language, rows: readonly AuditRow[]): string {
  const head = (["at", "action", "actor", "run", "object", "result", "reason", "scope"] as const).map((c) => text(lang, `admin.audit.${c}` as TextKey));
  return toCsv(lang, [
    head,
    ...rows.map((r) => [r.at, labelled(lang, AUDIT_ACTIONS, r.action), auditActor(r), r.run, auditObject(lang, r), auditResult(lang, r), auditReason(lang, r), r.scope ? scopeText(lang, r.scope) : ""]),
  ]);
}

export function AuditPage({ lang, fetcher }: Omit<AdminPageProps, "csrf">) {
  const [filter, setFilter] = useState<AuditFilter>(EMPTY_FILTER);
  const [draft, setDraft] = useState<AuditFilter>(EMPTY_FILTER);
  const [range, setRange] = useState(false);
  const [checksum, setChecksum] = useState<string | null>(null);
  const load = useCallback(() => audit(filter, fetcher), [filter, fetcher]);
  const [state] = useReload<Audit>(load);
  if (state === null || state.kind !== "ok") {
    return <Refused lang={lang} state={state} />;
  }
  if (state.value.kind === "platform") {
    return (
      <Alert tone="info">
        <Message>{text(lang, "admin.audit.platform")}</Message>
      </Alert>
    );
  }
  const rows = state.value.rows;
  const retention = state.value.retention ?? null;
  const exportRows = () => {
    const csv = auditCsv(lang, rows);
    downloadCsv("audit-log.csv", csv);
    setChecksum(null);
    void csvChecksum(csv).then(setChecksum);
  };
  const apply = (e: FormEvent) => {
    e.preventDefault();
    if (draft.run.trim() !== "" && !/^[0-9]{1,18}$/.test(draft.run.trim())) {
      return;
    }
    // A start after the end finds nothing: say so instead of an empty list.
    const reversedPeriod = draft.from !== "" && draft.to !== "" && draft.from > draft.to;
    setRange(reversedPeriod);
    if (reversedPeriod) {
      return;
    }
    setFilter(draft);
  };
  return (
    <>
      <Section title={text(lang, "admin.audit.filter")} id="audit-filter">
        <form onSubmit={apply} noValidate>
          <Grid min="sm">
          <Field id="a-action" label={text(lang, "admin.audit.action")}>
            <select id="a-action" value={draft.action} onChange={(e) => setDraft({ ...draft, action: e.target.value })}>
              <option value="">{text(lang, "admin.audit.anyAction")}</option>
              {Object.entries(AUDIT_ACTIONS).map(([action, key]) => (
                <option key={action} value={action}>
                  {text(lang, key)}
                </option>
              ))}
            </select>
          </Field>
          <Field id="a-actor" label={text(lang, "admin.audit.actor")}>
            <input id="a-actor" maxLength={200} value={draft.actor} onChange={(e) => setDraft({ ...draft, actor: e.target.value })} />
          </Field>
          <Field id="a-run" label={text(lang, "admin.audit.run")}>
            <input id="a-run" inputMode="numeric" maxLength={18} value={draft.run} onChange={(e) => setDraft({ ...draft, run: e.target.value })} />
          </Field>
          <Field id="a-from" label={text(lang, "admin.audit.from")}>
            <input id="a-from" type="date" value={draft.from} onChange={(e) => setDraft({ ...draft, from: e.target.value })} />
          </Field>
          <Field id="a-to" label={text(lang, "admin.audit.to")}>
            <input id="a-to" type="date" value={draft.to} onChange={(e) => setDraft({ ...draft, to: e.target.value })} />
          </Field>
          </Grid>
          {range && (
            <Alert tone="error">
              <Message>{text(lang, "admin.audit.range")}</Message>
            </Alert>
          )}
          <div className={classes.formActions}>
            <button type="submit" className={classes.btn} data-pk-variant="secondary">
              {text(lang, "admin.audit.apply")}
            </button>
          </div>
        </form>
      </Section>
      <Section title={text(lang, "admin.audit.title")} id="audit-heading" lang={lang} about={text(lang, "admin.audit.description")}>
        {retention !== null && (
          <p className="flow-notes">
            {text(lang, "admin.audit.retention", { years: String(retention.years) })}{" "}
            {retention.plainYears === 0
              ? text(lang, "admin.audit.retentionPseudonym")
              : text(lang, "admin.audit.retentionPlain", { years: String(retention.plainYears) })}
          </p>
        )}
        {rows.length === 0 ? (
          <Empty text={text(lang, "admin.audit.empty")} symbol="inbox" />
        ) : (
          <>
          <div className="flow-run-export">
            <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={exportRows}>
              <Icon name="download" /> {text(lang, "runs.export")}
            </button>
          </div>
          {checksum !== null && (
            <p className="flow-checksum">
              {text(lang, "admin.audit.checksum")} <code>{checksum}</code> <CopyButton lang={lang} value={checksum} what={text(lang, "admin.audit.checksum")} />
            </p>
          )}
          <div className={classes.tableScroll} tabIndex={0} aria-label={text(lang, "admin.audit.title")}>
            <table className={classes.table}>
              <thead>
                <tr>
                  <th scope="col">{text(lang, "admin.audit.at")}</th>
                  <th scope="col">{text(lang, "admin.audit.action")}</th>
                  <th scope="col">{text(lang, "admin.audit.actor")}</th>
                  <th scope="col">{text(lang, "admin.audit.run")}</th>
                  <th scope="col">{text(lang, "admin.audit.object")}</th>
                  <th scope="col">{text(lang, "admin.audit.result")}</th>
                  <th scope="col">{text(lang, "admin.audit.reason")}</th>
                  <th scope="col">{text(lang, "admin.audit.scope")}</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r, i) => (
                  <tr key={`${i}-${r.action}`}>
                    <td>{auditWhen(lang, r)}</td>
                    <td>{labelled(lang, AUDIT_ACTIONS, r.action)}</td>
                    <td>{auditActor(r)}</td>
                    <td>{r.run ? <a href={`/runs/${r.run}`}>{r.run}</a> : "–"}</td>
                    <td>{auditObject(lang, r)}</td>
                    <td>{auditResult(lang, r)}</td>
                    <td>{auditReason(lang, r)}</td>
                    <td>{r.scope ? scopeText(lang, r.scope) : "–"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          </>
        )}
      </Section>
    </>
  );
}
