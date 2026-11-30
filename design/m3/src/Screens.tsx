// Start page, run view and task list.

import { useState } from "react";
import { blockOf } from "./catalogue";
import { RUNS, TASKS, TEMPLATES, WORKFLOWS, roleById } from "./data";
import { risk } from "./logic";
import { useLevels, usePref } from "./prefs";
import { Icon } from "./Icon";
import { Modal } from "./Modal";
import type { PayloadView, Role, RoleId, Run, Task, Workflow } from "./types";
import { TASK_CONTEXT, type TaskContext } from "./taskContext";
import { COMPLIANCE, explain } from "./compliance";
import { ViewSwitch } from "./ViewSwitch";

const STATUS_LABEL = { aktiv: "Aktiv", entwurf: "Entwurf", pruefung: "In Prüfung" } as const;
const STATUS_BADGE = { aktiv: "success", entwurf: "neutral", pruefung: "info" } as const;

export const tasksFor = (role: RoleId, done: Set<string>) => TASKS.filter((t) => t.roles.includes(role) && !done.has(t.id));

export const go = (hash: string) => {
  window.location.hash = hash;
};

export function Overview({
  role,
  workflows,
  done,
  welcome,
  onDismissWelcome,
  onNew,
}: {
  role: Role;
  workflows: Workflow[];
  done: Set<string>;
  welcome: boolean;
  onDismissWelcome: () => void;
  onNew: (guided: boolean) => void;
}) {
  const tasks = tasksFor(role.id, done);
  const problems = RUNS.filter((r) => r.state === "fehlgeschlagen" || r.state === "braucht Anmeldung");
  return (
    <div className="main__inner stack-lg">
      <header className="page-header">
        <div className="page-header__row">
          <div className="page-header__text">
            <h1 className="page-header__title">Guten Tag, {role.person.split(" ")[0]}</h1>
            <p className="page-header__intro">{role.description}</p>
          </div>
          <div className="page-header__actions">
            <button type="button" className="btn btn--secondary" onClick={() => go("#/vorlagen")}>
              <Icon name="templates" size={16} /> Vorlagen
            </button>
            <button type="button" className="btn btn--primary" onClick={() => onNew(false)} data-testid="new-flow">
              <Icon name="plus" size={16} /> Neuer Ablauf
            </button>
          </div>
        </div>
      </header>
      {welcome && (
        <section className="welcome card" aria-labelledby="w-title" data-testid="welcome">
          <div className="welcome__text">
            <p className="page-header__eyebrow">Willkommen bei Flow</p>
            <h2 id="w-title">Wiederkehrende Arbeit als Ablauf: Sie bauen, papaia erledigt.</h2>
            <ol className="welcome__steps">
              <li>
                <strong>Auslöser wählen:</strong> eine Mail, ein Formular, ein Termin.
              </li>
              <li>
                <strong>Schritte anfügen:</strong> einordnen, freigeben lassen, antworten.
              </li>
              <li>
                <strong>Testen und einreichen:</strong> mit Beispieldaten, ohne dass etwas versendet wird.
              </li>
            </ol>
            <div className="btn-row">
              <button type="button" className="btn btn--primary" onClick={() => onNew(true)} data-testid="guided">
                <Icon name="rocket" size={16} /> Geführt starten (ca. 10 Min.)
              </button>
              <button type="button" className="btn btn--secondary" onClick={() => go("#/vorlagen")}>
                Vorlagen ansehen
              </button>
              <button type="button" className="btn btn--ghost" onClick={onDismissWelcome}>
                Nicht mehr zeigen
              </button>
            </div>
            <p className="field__hint">Später wieder über „Hilfe“ oben rechts.</p>
          </div>
          <div className="welcome__art" aria-hidden="true">
            <span className="mini-node tone-ausloeser">
              <Icon name="mail" size={14} /> Mail kommt an
            </span>
            <span className="mini-line" />
            <span className="mini-node tone-ki">
              <Icon name="spark" size={14} /> Einordnen
            </span>
            <span className="mini-line" />
            <span className="mini-node tone-menschen">
              <Icon name="approve" size={14} /> Freigabe
            </span>
          </div>
        </section>
      )}
      <div className="card-grid">
        <section className="card card--pad-md" aria-labelledby="c-tasks">
          <h2 id="c-tasks" className="card__title">
            <Icon name="inbox" size={18} /> Braucht Sie
          </h2>
          {tasks.length === 0 ? (
            <p className="muted">Nichts zu tun.</p>
          ) : (
            <ul className="link-list">
              {tasks.slice(0, 4).map((t) => (
                <li key={t.id}>
                  <a href={`#/aufgaben/${t.id}`}>{t.title}</a>
                  <span className={`badge badge--${t.overdue ? "danger" : "neutral"}`}>{t.due}</span>
                </li>
              ))}
            </ul>
          )}
          <a href="#/aufgaben" className="btn btn--ghost btn--sm">
            Alle Aufgaben <Icon name="arrowRight" size={14} />
          </a>
        </section>
        <section className="card card--pad-md" aria-labelledby="c-prob">
          <h2 id="c-prob" className="card__title">
            <Icon name="warn" size={18} /> Läufe mit Problemen
          </h2>
          <ul className="link-list">
            {problems.map((r) => (
              <li key={r.id}>
                <a href={`#/laeufe/${r.id}`}>{r.workflowName}</a>
                <span className={`badge badge--${r.state === "fehlgeschlagen" ? "danger" : "warning"}`}>{r.state}</span>
              </li>
            ))}
          </ul>
          <a href="#/laeufe" className="btn btn--ghost btn--sm">
            Alle Läufe <Icon name="arrowRight" size={14} />
          </a>
        </section>
      </div>
      <section aria-labelledby="h-wf">
        <h2 id="h-wf">Abläufe</h2>
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Name</th>
                <th scope="col">Ordner</th>
                <th scope="col">Status</th>
                <th scope="col">Geändert</th>
                <th scope="col">
                  <span className="visually-hidden">Aktion</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {workflows.map((w) => (
                <tr key={w.id}>
                  <td>
                    <a className="row-link" href={`#/editor/${w.id}`}>
                      {w.name}
                    </a>
                    <div className="meta">{w.description}</div>
                  </td>
                  <td>{w.folder}</td>
                  <td>
                    <span className={`badge badge--${STATUS_BADGE[w.status]}`}>{STATUS_LABEL[w.status]}</span>
                  </td>
                  <td className="tabular">{w.lastChange}</td>
                  <td>
                    <a className="btn btn--ghost btn--sm" href={`#/editor/${w.id}`}>
                      Öffnen<span className="visually-hidden">: {w.name}</span>
                    </a>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}

export function Templates({ onUse, onNew }: { onUse: (id: string) => void; onNew: (guided: boolean) => void }) {
  const [area, setArea] = useState<string>("Alle");
  const [view, setView] = usePref<"karten" | "liste">("view.templates", "karten");
  const areas = ["Alle", ...new Set(TEMPLATES.map((t) => t.area))];
  const list = TEMPLATES.filter((t) => area === "Alle" || t.area === area);
  return (
    <div className="main__inner stack-lg">
      <header className="page-header">
        <div className="page-header__row">
          <div className="page-header__text">
            <h1 className="page-header__title">Vorlagen</h1>
            <p className="page-header__intro">Ein fertiger Ablauf, den Sie an Ihre Abteilung anpassen. Die Kopie gehört Ihnen.</p>
          </div>
          <div className="page-header__actions">
            <button type="button" className="btn btn--secondary" onClick={() => onNew(true)}>
              <Icon name="rocket" size={16} /> Geführt starten
            </button>
          </div>
        </div>
      </header>
      <div className="lib__toolbar">
        <div className="segmented" role="radiogroup" aria-label="Bereich">
          {areas.map((a) => (
            <button key={a} type="button" role="radio" aria-checked={area === a} className={area === a ? "is-on" : ""} onClick={() => setArea(a)}>
              {a}
            </button>
          ))}
        </div>
        <ViewSwitch value={view} onChange={setView} testId="tpl-view" />
      </div>
      {view === "liste" ? (
        <div className="table-wrap">
          <table className="table" data-testid="tpl-table">
            <thead>
              <tr>
                <th scope="col">Vorlage</th>
                <th scope="col">Bereich</th>
                <th scope="col">Schritte</th>
                <th scope="col">Zum Anpassen</th>
                <th scope="col">
                  <span className="visually-hidden">Aktionen</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {list.map((t) => (
                <tr key={t.id} data-testid={`tpl-row-${t.id}`}>
                  <td>
                    <strong>{t.workflow.name}</strong>
                    <div className="meta">{t.workflow.description}</div>
                  </td>
                  <td>{t.area}</td>
                  <td>
                    <span className="tpl-card__icons" aria-label={`${t.workflow.steps.length + 1} Schritte`}>
                      {[t.workflow.trigger, ...t.workflow.steps].filter(Boolean).slice(0, 5).map((x, i) => (
                        <span key={i} className={`node-icon node-icon--sm tone-${blockOf(x!.kind).group}`} aria-hidden="true">
                          <Icon name={blockOf(x!.kind).icon} size={14} />
                        </span>
                      ))}
                    </span>
                  </td>
                  <td className="tabular nowrap">ca. {t.minutes} Min.</td>
                  <td>
                    <button type="button" className="btn btn--primary btn--sm" onClick={() => onUse(t.id)} data-testid={`tpl-${t.id}`}>
                      Verwenden
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <ul className="tpl-grid">
          {list.map((t) => (
            <li key={t.id} className="card card--pad-md tpl-card">
              <div className="tpl-card__icons" aria-hidden="true">
                {[t.workflow.trigger, ...t.workflow.steps].filter(Boolean).slice(0, 5).map((x, i) => (
                  <span key={i} className={`node-icon node-icon--sm tone-${blockOf(x!.kind).group}`}>
                    <Icon name={blockOf(x!.kind).icon} size={14} />
                  </span>
                ))}
              </div>
              <h2 className="card__title">{t.workflow.name}</h2>
              <p className="muted">{t.workflow.description}</p>
              <p className="meta">
                {t.area} · {t.workflow.steps.length + 1} Schritte · ca. {t.minutes} Min. zum Anpassen
              </p>
              <button type="button" className="btn btn--primary" onClick={() => onUse(t.id)} data-testid={`tpl-${t.id}`}>
                Diese Vorlage verwenden
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// --- Runs -----------------------------------------------------------------

const viewFor = (role: RoleId): PayloadView =>
  role === "sachbearbeitung" ? "voll" : role === "pruefung" ? "geschwärzt" : "zurückgehalten";

const VIEW_TEXT: Record<PayloadView, string> = {
  voll: "Sie sehen die Inhalte dieses Laufs, weil Sie im Ordner „Vertrieb“ mitarbeiten.",
  geschwärzt: "Personenbezogene Inhalte sind geschwärzt. Sie sehen, was passiert ist, aber nicht, über wen.",
  zurückgehalten: "Inhalte sind für die Administration nicht sichtbar. Sie sehen Zustände, Zeiten und Fehler.",
};

export function Runs({ role }: { role: RoleId }) {
  const [filter, setFilter] = useState("alle");
  const list = RUNS.filter((r) => filter === "alle" || r.state === filter);
  return (
    <div className="main__inner">
      <h1>Läufe</h1>
      <p className="lead">Jeder Start eines Ablaufs ist ein Lauf. Hier sehen Sie, was passiert ist und wo etwas hängt.</p>
      <label htmlFor="run-filter" className="field__label">
        Zeigen
      </label>
      <select id="run-filter" value={filter} onChange={(e) => setFilter(e.target.value)} className="inline">
        <option value="alle">Alle</option>
        <option>läuft</option>
        <option>wartet auf Freigabe</option>
        <option>braucht Anmeldung</option>
        <option>fehlgeschlagen</option>
        <option>erfolgreich</option>
      </select>
      <table className="table">
        <thead>
          <tr>
            <th scope="col">Lauf</th>
            <th scope="col">Ablauf</th>
            <th scope="col">Gestartet</th>
            <th scope="col">Anlass</th>
            <th scope="col">Zustand</th>
          </tr>
        </thead>
        <tbody>
          {list.map((r) => (
            <tr key={r.id}>
              <td>
                <a href={`#/laeufe/${r.id}`}>{r.id}</a>
              </td>
              <td>{r.workflowName}</td>
              <td>{r.started}</td>
              <td>{viewFor(role) === "zurückgehalten" ? <span className="withheld">zurückgehalten</span> : redact(r.trigger, viewFor(role))}</td>
              <td>
                <span className={`run-state rs-${r.state.replace(/ /g, "-")}`}>{r.state}</span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const redact = (s: string, view: PayloadView) =>
  view === "geschwärzt" ? s.replace(/[\w.+-]+@[\w.-]+/g, "▇▇▇▇@▇▇▇▇").replace(/„[^“]*“/g, "„▇▇▇▇“") : s;

export function RunDetail({ id, role }: { id: string; role: RoleId }) {
  const run = RUNS.find((r) => r.id === id);
  const [support, setSupport] = useState<"zu" | "dialog" | "offen">("zu");
  const [reason, setReason] = useState("");
  const [emergency, setEmergency] = useState(false);
  if (!run) return <div className="main__inner">Lauf nicht gefunden.</div>;
  let view = viewFor(role);
  if (support === "offen") view = "voll";
  return (
    <div className="main__inner">
      <p>
        <a href="#/laeufe">← Alle Läufe</a>
      </p>
      <h1>
        {run.workflowName} <span className="muted">· {run.id}</span>
      </h1>
      <p>
        <span className={`run-state rs-${run.state.replace(/ /g, "-")}`}>{run.state}</span> · gestartet {run.started}
      </p>
      <div className={`view-banner view-${view}`} role="note">
        <Icon name={view === "voll" ? "eye" : "lock"} size={16} />{" "}
        {support === "offen" ? "Einsicht mit Begründung, noch 60 Minuten. Jeder Zugriff wird protokolliert." : VIEW_TEXT[view]}
        {role === "pruefung" && support === "zu" && (
          <button type="button" className="small" onClick={() => setSupport("dialog")}>
            Inhalte mit Begründung einsehen
          </button>
        )}
        {role === "admin" && (
          <button type="button" className="small" onClick={() => setEmergency(true)}>
            Notfallzugang …
          </button>
        )}
      </div>
      <section className="card" aria-labelledby="h-anlass">
        <h2 id="h-anlass">Anlass</h2>
        <p>{view === "zurückgehalten" ? <span className="withheld">Inhalt zurückgehalten</span> : redact(run.trigger, view)}</p>
      </section>
      <section aria-labelledby="h-steps">
        <h2 id="h-steps">Schritte</h2>
        <ol className="timeline">
          {run.steps.map((s) => (
            <RunStepRow key={s.stepId} s={s} view={view} />
          ))}
        </ol>
      </section>
      {run.state === "fehlgeschlagen" && (
        <div className="btn-row">
          <button type="button" className="btn btn--primary">Ab „{run.steps[run.steps.length - 1]?.label}“ erneut versuchen</button>
          <button type="button" className="btn btn--ghost">Als erledigt markieren …</button>
        </div>
      )}
      {run.state === "braucht Anmeldung" && (
        <p className="field__hint">
          Dieser Lauf arbeitet mit den Rechten der Person, die ihn gestartet hat. Ihre Anmeldung ist abgelaufen; sie hat eine Aufgabe
          „Bitte erneut anmelden“. Ohne neue Anmeldung wird der Lauf am 23.11. abgebrochen.
        </p>
      )}
      {support === "dialog" && (
        <Modal
          title="Inhalte einsehen"
          onClose={() => setSupport("zu")}
          footer={
            <>
              <button type="button" className="btn btn--ghost" onClick={() => setSupport("zu")}>
                Abbrechen
              </button>
              <button type="button" className="btn btn--primary" disabled={reason.trim().length < 10} onClick={() => setSupport("offen")}>
                Für 60 Minuten öffnen
              </button>
            </>
          }
        >
          <p className="field__hint">
            Sie betreuen den Ordner „Vertrieb“ fachlich und dürfen Inhalte eines Laufs mit Begründung einsehen. Die Einsicht gilt 60
            Minuten, wird protokolliert und erscheint im Monatsbericht an die Revision.
          </p>
          <label htmlFor="sup-reason" className="field__label">
            Begründung (Pflicht)
          </label>
          <textarea id="sup-reason" rows={3} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="z. B. Kundin meldet falsche Antwort, Ticket 4711" />
        </Modal>
      )}
      {emergency && (
        <Modal title="Notfallzugang" onClose={() => setEmergency(false)}>
          <p>
            Die Administration sieht keine Inhalte. Für echte Notfälle gibt es den Notfallzugang: eine eigene Notfallrolle aktiviert
            ihn mit Begründung für höchstens 4 Stunden, Inhalte werden erst nach Bestätigung durch eine zweite Person sichtbar.
            Informationssicherheit, Datenschutz und Betriebsrat werden benachrichtigt.
          </p>
          <p className="field__hint">Im Entwurf nicht weiter ausgeführt.</p>
        </Modal>
      )}
    </div>
  );
}

function RunStepRow({ s, view }: { s: Run["steps"][number]; view: PayloadView }) {
  return (
    <li className={`tl tl-${s.state}`}>
      <div className="tl-head">
        <strong>{s.label}</strong> <span className="muted">{s.at}</span>{" "}
        <span className={`run-state rs-${s.state}`}>{s.state}</span>
      </div>
      <div className="muted small-text">Läuft als: {s.identity}</div>
      {s.data.length > 0 && (
        <dl className="data">
          {s.data.map((d, i) => (
            <div key={i}>
              <dt>{d.label}</dt>
              <dd>
                {view === "zurückgehalten" && d.label !== "Fehler" ? (
                  <span className="withheld">zurückgehalten</span>
                ) : view === "geschwärzt" && d.personal ? (
                  <span className="withheld">▇▇▇▇▇▇ (personenbezogen)</span>
                ) : (
                  d.value
                )}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </li>
  );
}

// --- Tasks ----------------------------------------------------------------

const KIND_TITLE: Record<Task["kind"], string> = {
  freigabe: "Zu entscheiden",
  release: "Abläufe prüfen",
  anmeldung: "Bitte erneut anmelden",
  ueberfaellig: "Überfällig",
};

export function Tasks({ role, done, onDone, selectedId }: { role: Role; done: Set<string>; onDone: (id: string, msg: string) => void; selectedId?: string }) {
  const tasks = tasksFor(role.id, done);
  const finished = selectedId?.startsWith("erledigt-") ? TASKS.find((t) => `erledigt-${t.id}` === selectedId) : undefined;
  const sel = finished ? undefined : (tasks.find((t) => t.id === selectedId) ?? tasks[0]);
  const kinds = (["freigabe", "release", "anmeldung", "ueberfaellig"] as const).filter((k) => tasks.some((t) => t.kind === k));
  const [always, setAlways] = usePref<boolean>("task.context", true);
  return (
    <div className="page tasks-page">
      <div className="tasks-list">
        <h1>Aufgaben</h1>
        <label className="check task-ctx-pref">
          <button type="button" role="switch" aria-checked={always} className="switch" onClick={() => setAlways(!always)} data-testid="ctx-always">
            <span className="switch__thumb" />
          </button>
          Kontext immer anzeigen
        </label>
        <a href="#/mobil" className="btn btn--ghost btn--sm" data-testid="open-mobile">
          <Icon name="phone" size={14} /> Ansicht auf dem Handy
        </a>
        {tasks.length === 0 && <p className="muted">Keine offenen Aufgaben.</p>}
        {kinds.map((k) => (
          <section key={k} aria-labelledby={`tk-${k}`}>
            <h2 id={`tk-${k}`} className="group-title">
              {KIND_TITLE[k]}
            </h2>
            <ul className="plain">
              {tasks
                .filter((t) => t.kind === k)
                .map((t) => (
                  <li key={t.id}>
                    <a href={`#/aufgaben/${t.id}`} className={`task-link${sel?.id === t.id ? " current" : ""}`} aria-current={sel?.id === t.id}>
                      <span>{t.title}</span>
                      {t.forPerson && <span className="badge">Vertretung für {t.forPerson}</span>}
                      <span className={`due${t.overdue ? " overdue" : ""}`}>{t.due}</span>
                    </a>
                  </li>
                ))}
            </ul>
          </section>
        ))}
      </div>
      <div className="task-detail">
        {finished && (
          <section className="card card--pad task-done" aria-labelledby="td-done" data-testid="task-done">
            <h2 id="td-done">
              <Icon name="circleCheck" size={20} /> Erledigt: {finished.title}
            </h2>
            <p className="muted">Ihre Entscheidung ist gespeichert und protokolliert.</p>
            {tasks[0] ? (
              <a href={`#/aufgaben/${tasks[0].id}`} className="btn btn--secondary" data-testid="task-next">
                Nächste Aufgabe: {tasks[0].title} <Icon name="chevronRight" size={14} />
              </a>
            ) : (
              <p>Keine weiteren offenen Aufgaben.</p>
            )}
          </section>
        )}
        {sel && <TaskDetail key={`${sel.id}-${always}`} t={sel} role={role} onDone={onDone} context={always} />}
      </div>
    </div>
  );
}

function TaskDetail({ t, role, onDone, context }: { t: Task; role: Role; onDone: (id: string, msg: string) => void; context: boolean }) {
  const [draft, setDraft] = useState(t.draft ?? "");
  const [reject, setReject] = useState(false);
  const [why, setWhy] = useState("");
  const ctx = TASK_CONTEXT[t.id];
  const [showCtx, setShowCtx] = useState(context);
  return (
    <div className={`task-body${ctx && showCtx ? " has-context" : ""}`}>
    <section className="card card--pad" aria-labelledby="td-title">
      <div className="task-head">
        <h2 id="td-title">{t.title}</h2>
        {ctx && (
          <button type="button" className="btn btn--ghost btn--sm" aria-expanded={showCtx} aria-controls="task-context" onClick={() => setShowCtx((v) => !v)} data-testid="ctx-toggle">
            <Icon name="info" size={14} /> {showCtx ? "Kontext ausblenden" : "Kontext anzeigen"}
          </button>
        )}
      </div>
      <p className="muted">
        {t.detail} · fällig {t.due}
      </p>
      {t.forPerson && (
        <p className="view-banner view-geschwärzt">
          Sie entscheiden in Vertretung für {t.forPerson}. Das wird so protokolliert: „{role.person} für {t.forPerson}“.
        </p>
      )}
      {t.kind === "freigabe" && (
        <>
          {t.draft !== undefined && (
            <div className="field">
              <label htmlFor="td-draft" className="field__label">
                Antworttext (Sie können ihn vor dem Freigeben ändern)
              </label>
              <textarea id="td-draft" rows={8} value={draft} onChange={(e) => setDraft(e.target.value)} />
              <p className="field__hint">Diesen Text hat die KI entworfen. Gesendet wird genau, was hier steht.</p>
            </div>
          )}
          {t.draft === undefined && (
            <dl className="data">
              <div>
                <dt>Was</dt>
                <dd>Monitor 27 Zoll</dd>
              </div>
              <div>
                <dt>Betrag</dt>
                <dd>340 €</dd>
              </div>
              <div>
                <dt>Begründung</dt>
                <dd>Zweiter Bildschirm für die Buchhaltung</dd>
              </div>
              <div>
                <dt>Bisher</dt>
                <dd>1 von 2 nötigen Zustimmungen</dd>
              </div>
            </dl>
          )}
          <Decide
            reject={reject}
            setReject={setReject}
            why={why}
            setWhy={setWhy}
            onApprove={(c) => onDone(t.id, `Freigegeben${c ? " mit Kommentar" : ""}. Der Ablauf geht weiter.`)}
            onReject={() => onDone(t.id, "Abgelehnt. Der Ablauf nimmt den Weg „Sonst“.")}
          />
        </>
      )}
      {t.kind === "release" && t.workflowId && <ReleaseReview t={t} role={role} onDone={onDone} />}
      {t.kind === "anmeldung" && (
        <>
          <p>
            Ein Lauf arbeitet mit Ihren Rechten. Damit er weitergehen kann, melden Sie sich bitte einmal neu an. Danach läuft er
            automatisch weiter.
          </p>
          <button type="button" className="btn btn--primary" onClick={() => onDone(t.id, "Angemeldet. Der Lauf geht weiter.")}>
            Jetzt anmelden
          </button>
        </>
      )}
      {t.kind === "ueberfaellig" && (
        <>
          <p>
            Für die Freigabe dieses Ablaufs fehlt die Zustimmung der Datenverantwortung. Die zuständige Person ist seit 4 Arbeitstagen
            nicht tätig geworden und hat keine Vertretung eingetragen.
          </p>
          <div className="btn-row">
            <button type="button" className="btn btn--primary" onClick={() => onDone(t.id, "Vertretung angefragt.")}>
              Vertretung eintragen lassen
            </button>
            <button type="button" className="btn btn--ghost" onClick={() => onDone(t.id, "Erinnerung verschickt.")}>
              Erinnern
            </button>
          </div>
        </>
      )}
    </section>
    {ctx && showCtx && <TaskContextPanel ctx={ctx} />}
    </div>
  );
}

const ORIGIN_ICON = { mail: "mail", form: "form", release: "send", escalation: "clock" } as const;

/** Where the task comes from, what happened before and what a decision does. */
function TaskContextPanel({ ctx }: { ctx: TaskContext }) {
  return (
    <aside id="task-context" className="card card--pad task-context" aria-labelledby="ctx-title" data-testid="task-context">
      <h2 id="ctx-title" className="card__title">
        Kontext
      </h2>
      <section aria-label="Woher">
        <h3 className="ctx-h">Woher</h3>
        <p className="ctx-origin">
          <Icon name={ORIGIN_ICON[ctx.origin.kind]} size={16} /> <span>{ctx.origin.text}</span>
        </p>
        <p className="meta">
          {ctx.origin.at}
          {ctx.origin.link && (
            <>
              {" · "}
              <a href={ctx.origin.link.href}>{ctx.origin.link.label}</a>
            </>
          )}
        </p>
      </section>
      <section aria-label="Ablauf">
        <h3 className="ctx-h">Ablauf</h3>
        <p>
          <a href={ctx.flow.href}>{ctx.flow.name}</a>
        </p>
        <p className="meta">
          {ctx.flow.version}
          {ctx.flow.run && (
            <>
              {" · Lauf "}
              <a href={ctx.flow.run.href}>{ctx.flow.run.id}</a>
            </>
          )}
        </p>
      </section>
      <section aria-label="Bisher">
        <h3 className="ctx-h">Was bisher geschah</h3>
        <ol className="timeline ctx-timeline">
          {ctx.before.map((e, i) => (
            <li key={i} className={`tl tl-ctx-${e.state}`}>
              <span className="tabular small muted">{e.at}</span> <strong>{e.label}</strong>
              <div className="meta">{e.who}</div>
              {e.text && <div className="small">{e.text}</div>}
            </li>
          ))}
        </ol>
      </section>
      {ctx.sources && (
        <section aria-label="Quellen">
          <h3 className="ctx-h">Verwendete Quellen</h3>
          <ul className="plain">
            {ctx.sources.map((x) => (
              <li key={x.label}>
                <Icon name="book" size={14} /> {x.label}
                <div className="meta">{x.detail}</div>
              </li>
            ))}
          </ul>
        </section>
      )}
      {ctx.earlier && (
        <section aria-label="Frühere Vorgänge">
          <h3 className="ctx-h">Frühere Vorgänge</h3>
          <ul className="plain">
            {ctx.earlier.map((x) => (
              <li key={x.label}>
                <a href={x.href}>{x.label}</a>
              </li>
            ))}
          </ul>
        </section>
      )}
      <section aria-label="Wie es weitergeht">
        <h3 className="ctx-h">Wie es weitergeht</h3>
        <dl className="data ctx-next">
          <div>
            <dt>{ctx.next.no ? "Wenn Sie zustimmen" : "Danach"}</dt>
            <dd>{ctx.next.yes}</dd>
          </div>
          {ctx.next.no && (
            <div>
              <dt>Wenn Sie ablehnen</dt>
              <dd>{ctx.next.no}</dd>
            </div>
          )}
        </dl>
      </section>
      <p className="small muted">Sie sehen nur, was Sie sehen dürfen. Geschwärzte Angaben bleiben geschwärzt.</p>
    </aside>
  );
}

export function Decide({
  reject,
  setReject,
  why,
  setWhy,
  onApprove,
  onReject,
  what = "Freigeben",
}: {
  reject: boolean;
  setReject: (b: boolean) => void;
  why: string;
  setWhy: (s: string) => void;
  onApprove: (comment: string) => void;
  onReject: () => void;
  what?: string;
}) {
  const [confirm, setConfirm] = useState(false);
  const [comment, setComment] = useState("");
  if (reject)
    return (
      <div className="field decide">
        <label htmlFor="why" className="field__label">
          Warum lehnen Sie ab? <span className="field__req">(Pflicht)</span>
        </label>
        <textarea id="why" rows={3} value={why} onChange={(e) => setWhy(e.target.value)} aria-required="true" />
        <div className="btn-row">
          <button type="button" className="btn btn--danger" disabled={!why.trim()} onClick={onReject}>
            Ablehnen
          </button>
          <button type="button" className="btn btn--ghost" onClick={() => setReject(false)}>
            Zurück
          </button>
        </div>
      </div>
    );
  if (confirm)
    return (
      <div className="field decide decide--confirm" role="group" aria-labelledby="decide-q">
        <p id="decide-q">
          <strong>Wirklich {what.toLowerCase()}?</strong> Ihre Entscheidung wird mit Namen und Zeit protokolliert.
        </p>
        <label htmlFor="decide-comment" className="field__label">
          Kommentar (optional)
        </label>
        <textarea id="decide-comment" rows={2} value={comment} onChange={(e) => setComment(e.target.value)} />
        <div className="btn-row">
          <button type="button" className="btn btn--primary" onClick={() => onApprove(comment.trim())} data-testid="decide-confirm">
            <Icon name="check" size={16} /> Ja, {what.toLowerCase()}
          </button>
          <button type="button" className="btn btn--ghost" onClick={() => setConfirm(false)}>
            Zurück
          </button>
        </div>
      </div>
    );
  return (
    <div className="btn-row decide">
      <button type="button" className="btn btn--primary" onClick={() => setConfirm(true)} data-testid="decide-approve">
        <Icon name="check" size={16} /> {what} …
      </button>
      <button type="button" className="btn btn--ghost" onClick={() => setReject(true)}>
        Ablehnen …
      </button>
    </div>
  );
}

/** Review of a submitted flow: everything a reviewer or the data owner needs
 * to decide, on one page, without opening the author's editor. */
function ReleaseReview({ t, role, onDone }: { t: Task; role: Role; onDone: (id: string, msg: string) => void }) {
  const levels = useLevels();
  const wf = WORKFLOWS.find((w) => w.id === t.workflowId)!;
  const r = risk(wf);
  const lv = levels[r.level];
  const [reject, setReject] = useState(false);
  const [why, setWhy] = useState("");
  const mine = role.id === "datenverantwortung" ? "Datenverantwortung" : "Fachliche Prüfung";
  const steps = [...(wf.trigger ? [wf.trigger] : []), ...flattenSteps(wf.steps)];
  const others = r.slots.filter((x) => x.role !== mine);
  const retention = String(wf.trigger?.config.aufbewahrung ?? "30 Tage");
  return (
    <div className="review" data-testid="release-review">
      <h3>Was der Ablauf tut</h3>
      <p>{wf.description}</p>
      <h3>Änderungen gegenüber der aktiven Version</h3>
      <p className="field__hint">Es gibt noch keine aktive Version. Neu sind diese {steps.length} Schritte:</p>
      <ul className="review__diff" data-testid="review-diff">
        {steps.map((x) => (
          <li key={x.id}>
            <span className="badge badge--success">neu</span> {x.title || blockOf(x.kind).label}
          </li>
        ))}
      </ul>
      <h3>
        Risikostufe{" "}
        <span className={`badge badge--${TONE[lv.tone]}`} data-testid="review-level">
          {lv.label}
        </span>
      </h3>
      <p className="field__hint">Warum diese Stufe? Der Ablauf …</p>
      <ul>
        {r.reasons.map((x, i) => (
          <li key={i}>{x.replace(/^Er /, "").replace(/^./, (m) => m.toLowerCase())}</li>
        ))}
      </ul>
      <h3>Zweck und Rechtsgrundlage</h3>
      <ul className="explain" data-testid="review-explain">
        {explain(COMPLIANCE[wf.id], wf.dataClass).map((x, i) => (
          <li key={i} className={x.gap ? "explain--gap" : x.advice ? "explain--advice" : undefined}>
            {x.gap && <span className="badge badge--warning">fehlt</span>}
            {x.advice && <span className="badge badge--info">Hinweis</span>} {x.text}
          </li>
        ))}
      </ul>
      <p className="field__hint">
        Feste Sätze aus den Angaben des Ablaufs, nicht von einem Sprachmodell. Was „fehlt“, sperrt die Freigabe; ein „Hinweis“ sperrt nicht, sollte aber mit dem Datenschutz geklärt sein.
      </p>
      <h3>Daten</h3>
      <dl className="data">
        <div>
          <dt>Datenklasse</dt>
          <dd>{wf.dataClass}</dd>
        </div>
        <div>
          <dt>Aufbewahrung der Inhalte</dt>
          <dd>{retention}; danach bleiben nur Zeit, Ergebnis und Absender-Domain</dd>
        </div>
        <div>
          <dt>Wer sieht Inhalte der Läufe</dt>
          <dd>Verantwortliche des Ablaufs voll; Prüfende geschwärzt; Administration und Betrieb gar nicht</dd>
        </div>
      </dl>
      <h3>Wer muss zustimmen?</h3>
      <ol className="slots" data-testid="review-slots">
        <li>
          <strong>{mine}</strong>: Sie, {role.person} <span className="badge badge--info">Ihre Entscheidung</span>
        </li>
        {others.map((x) => (
          <li key={x.role}>
            <strong>{x.role}</strong>: {x.who} <span className="badge">offen</span>
          </li>
        ))}
      </ol>
      <p className="field__hint">
        {others.length
          ? `Nach Ihrer Zustimmung fehlt noch: ${others.map((x) => x.role).join(", ")}. Aktiv wird der Ablauf erst, wenn alle zugestimmt haben.`
          : "Ihre Zustimmung ist die letzte nötige."}{" "}
        Sie sind nicht Autorin dieses Ablaufs; die eigene Einreichung kann niemand freigeben, auch die Administration nicht.
      </p>
      <p>
        <a href={`#/pruefen/${wf.id}`} className="btn btn--secondary btn--sm" data-testid="review-open">
          <Icon name="eye" size={14} /> Ablauf ansehen (nur lesen)
        </a>
      </p>
      <Decide
        reject={reject}
        setReject={setReject}
        why={why}
        setWhy={setWhy}
        onApprove={(c) =>
          onDone(
            t.id,
            `Zugestimmt${c ? " mit Kommentar" : ""}. ${others.length ? `Es fehlt noch: ${others.map((x) => x.role).join(", ")}.` : "Alle nötigen Zustimmungen liegen vor."}`,
          )
        }
        onReject={() => onDone(t.id, "Abgelehnt. Die Autorin sieht Ihre Begründung.")}
        what="Zustimmen"
      />
    </div>
  );
}

const TONE = { gruen: "success", blau: "info", gelb: "warning", rot: "danger", grau: "neutral" } as const;

const flattenSteps = (seq: Workflow["steps"]): Workflow["steps"] => seq.flatMap((x) => [x, ...(x.branches ?? []).flatMap((b) => flattenSteps(b.steps))]);

export { roleById };
