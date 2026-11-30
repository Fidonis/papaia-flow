// Mobile task card (review panel item 8, ADR 0071). The list shows what
// waits and never decides; a decision needs the context and a fresh sign-in.
// Version reviews stay on a large screen: the changes do not fit a phone.
import { useState } from "react";
import { TASKS, roleById } from "./data";
import { Decide, tasksFor } from "./Screens";
import { Icon } from "./Icon";
import { TASK_CONTEXT } from "./taskContext";
import type { RoleId, Task } from "./types";

const KIND = { freigabe: "Freigabe", anmeldung: "Neu anmelden", release: "Version prüfen", ueberfaellig: "Überfällig" } as const;

export function MobileTasks({ role, done, id, onDone }: { role: RoleId; done: Set<string>; id?: string; onDone: (id: string) => void }) {
  const tasks = tasksFor(role, done);
  // An opened card stays after the decision, so the confirmation shows.
  const t = TASKS.find((x) => x.id === id && x.roles.includes(role));
  return (
    <div className="phone" data-testid="mobile">
      <header className="phone__bar">
        {t ? (
          <a href="#/mobil" className="phone__back" aria-label="Zurück zur Liste">
            <Icon name="chevronLeft" size={18} />
          </a>
        ) : null}
        <strong>{t ? KIND[t.kind] : "Aufgaben"}</strong>
        <span className="muted">{roleById(role).person}</span>
      </header>
      {t ? <MobileTask key={t.id} t={t} onDone={onDone} /> : <MobileList tasks={tasks} />}
    </div>
  );
}

function MobileList({ tasks }: { tasks: Task[] }) {
  if (!tasks.length) return <p className="muted phone__pad">Keine offenen Aufgaben.</p>;
  return (
    <ul className="plain phone__list" data-testid="mobile-list">
      {tasks.map((t) => (
        <li key={t.id}>
          <a href={`#/mobil/${t.id}`} className="phone__card" data-testid={`mobile-card-${t.id}`}>
            <span className="badge">{KIND[t.kind]}</span>
            <span className="phone__title">{t.title}</span>
            <span className={`due${t.overdue ? " overdue" : ""}`}>{t.due}</span>
          </a>
        </li>
      ))}
    </ul>
  );
}

function MobileTask({ t, onDone }: { t: Task; onDone: (id: string) => void }) {
  const ctx = TASK_CONTEXT[t.id];
  const [fresh, setFresh] = useState(false);
  const [asking, setAsking] = useState(false);
  const [reject, setReject] = useState(false);
  const [why, setWhy] = useState("");
  const [result, setResult] = useState("");
  if (result)
    return (
      <div className="phone__pad" data-testid="mobile-done">
        <p>
          <Icon name="circleCheck" size={18} /> {result}
        </p>
        <a href="#/mobil" className="btn btn--secondary">
          Zur Liste
        </a>
      </div>
    );
  return (
    <div className="phone__pad stack">
      <h1 className="phone__h">{t.title}</h1>
      <p className="muted">{t.detail}</p>
      <p className={`due${t.overdue ? " overdue" : ""}`}>Frist: {t.due}</p>
      {ctx && (
        <section aria-label="Kontext" className="phone__ctx" data-testid="mobile-context">
          <h2 className="ctx-h">Woher</h2>
          <p>{ctx.origin.text}</p>
          <h2 className="ctx-h">Was bisher geschah</h2>
          <ol className="plain">
            {ctx.before.map((e, i) => (
              <li key={i}>
                <span className="meta">{e.at}</span> {e.label}
              </li>
            ))}
          </ol>
          <h2 className="ctx-h">Wenn Sie zustimmen</h2>
          <p>{ctx.next.yes}</p>
        </section>
      )}
      {t.draft && (
        <section aria-label="Entwurf">
          <h2 className="ctx-h">Entwurf</h2>
          <p className="phone__draft">{t.draft}</p>
        </section>
      )}
      {t.kind === "release" || t.kind === "ueberfaellig" ? (
        <p className="notice" data-testid="mobile-desk">
          <Icon name="info" size={16} /> Versionen prüfen Sie am Arbeitsplatz: die Änderungen, die Risikostufe und die Rechtsgrundlage passen nicht auf ein Handy.
        </p>
      ) : t.kind === "anmeldung" ? (
        <button type="button" className="btn btn--primary" onClick={() => setResult("Angemeldet. Ihr Lauf läuft weiter.")} data-testid="mobile-signin">
          Neu anmelden
        </button>
      ) : !fresh ? (
        asking ? (
          <div className="phone__reauth card card--pad" role="group" aria-labelledby="reauth-q" data-testid="mobile-reauth">
            <p id="reauth-q">
              <strong>Anmeldung bestätigen</strong>
              <br />
              Ihre letzte Anmeldung ist älter als 5 Minuten. Für eine Entscheidung bestätigen Sie sie bei papaia.
            </p>
            <button type="button" className="btn btn--primary" onClick={() => setFresh(true)} data-testid="mobile-reauth-ok">
              Mit Passkey bestätigen
            </button>
            <button type="button" className="btn btn--ghost" onClick={() => setAsking(false)}>
              Abbrechen
            </button>
          </div>
        ) : (
          <button type="button" className="btn btn--primary" onClick={() => setAsking(true)} data-testid="mobile-decide">
            Entscheiden …
          </button>
        )
      ) : (
        <Decide
          reject={reject}
          setReject={setReject}
          why={why}
          setWhy={setWhy}
          onApprove={() => {
            onDone(t.id);
            setResult("Freigegeben und protokolliert.");
          }}
          onReject={() => {
            onDone(t.id);
            setResult("Abgelehnt und protokolliert.");
          }}
        />
      )}
    </div>
  );
}
