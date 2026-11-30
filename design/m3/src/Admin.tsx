// Settings of the organisation (administration only): names and colours of
// the risk levels. The levels themselves (G, T, H, K) and what they require
// stay fixed; only how they are shown changes. Plus the licence page.

import { useState } from "react";
import { Icon } from "./Icon";
import { DEFAULT_LEVELS, TONES, type Level, type LevelStyle } from "./prefs";

const TONE_CLASS = { gruen: "success", blau: "info", gelb: "warning", rot: "danger", grau: "neutral" } as const;

const MEANING: Record<Level, string> = {
  G: "Betrifft nur die Person selbst. Keine Freigabe nötig.",
  T: "Startet von selbst oder gibt anderen Aufgaben. Eine fachliche Prüfung.",
  H: "Personenbezogene Daten. Zusätzlich die Datenverantwortung.",
  K: "Vertrauliche Daten nach außen oder in andere Systeme. Zusätzlich der Datenschutz.",
};

export function Settings({
  levels,
  onChange,
  allowed,
}: {
  levels: Record<Level, LevelStyle>;
  onChange: (l: Record<Level, LevelStyle>) => void;
  allowed: boolean;
}) {
  const [draft, setDraft] = useState(levels);
  const [saved, setSaved] = useState(false);
  if (!allowed) {
    return (
      <div className="main__inner">
        <div className="empty">
          <Icon name="lock" size={28} />
          <p className="empty__title">Nur für die Administration</p>
          <p className="empty__text">Wechseln Sie oben rechts die Ansicht auf „Administration“, um diese Seite zu sehen.</p>
        </div>
      </div>
    );
  }
  const problem = (l: Level) => (!draft[l].label.trim() ? "Bitte einen Namen eingeben." : draft[l].label.length > 20 ? "Höchstens 20 Zeichen." : null);
  const ok = (Object.keys(draft) as Level[]).every((l) => !problem(l));
  return (
    <section className="card card--pad stack" aria-labelledby="levels-h">
      <h2 id="levels-h" className="card__title">
        Risikostufen
      </h2>
      <p className="muted small">Wie die vier Stufen in Flow heißen und aussehen. Was eine Stufe bedeutet und wer zustimmen muss, bleibt gleich.</p>
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr>
              <th scope="col">Stufe</th>
              <th scope="col">Name</th>
              <th scope="col">Farbe</th>
              <th scope="col">Vorschau</th>
            </tr>
          </thead>
          <tbody>
            {(Object.keys(draft) as Level[]).map((l) => (
              <tr key={l}>
                <td>
                  <span className="mono">{l}</span>
                  <div className="meta">{MEANING[l]}</div>
                </td>
                <td>
                  <label htmlFor={`lv-${l}`} className="visually-hidden">
                    Name der Stufe {l}
                  </label>
                  <input
                    id={`lv-${l}`}
                    className="input"
                    value={draft[l].label}
                    aria-invalid={!!problem(l)}
                    aria-describedby={problem(l) ? `lv-${l}-err` : undefined}
                    onChange={(e) => (setDraft({ ...draft, [l]: { ...draft[l], label: e.target.value } }), setSaved(false))}
                    data-testid={`level-${l}`}
                  />
                  {problem(l) && (
                    <p id={`lv-${l}-err`} className="field__error">
                      {problem(l)}
                    </p>
                  )}
                </td>
                <td>
                  <div className="segmented segmented--sm" role="radiogroup" aria-label={`Farbe der Stufe ${l}`}>
                    {TONES.map((t) => (
                      <button
                        key={t.id}
                        type="button"
                        role="radio"
                        aria-checked={draft[l].tone === t.id}
                        className={draft[l].tone === t.id ? "is-on" : ""}
                        onClick={() => (setDraft({ ...draft, [l]: { ...draft[l], tone: t.id } }), setSaved(false))}
                      >
                        <span className={`swatch swatch--${TONE_CLASS[t.id]}`} aria-hidden="true" /> {t.label}
                      </button>
                    ))}
                  </div>
                </td>
                <td>
                  <span className={`badge badge--${TONE_CLASS[draft[l].tone]}`}>{draft[l].label || "—"}</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="btn-row">
        <button type="button" className="btn btn--primary" disabled={!ok} onClick={() => (onChange(draft), setSaved(true))} data-testid="levels-save">
          Speichern
        </button>
        <button type="button" className="btn btn--ghost" onClick={() => (setDraft(DEFAULT_LEVELS), setSaved(false))}>
          Auf Standard zurücksetzen
        </button>
        {saved && (
          <span className="badge badge--success" role="status">
            <Icon name="check" size={14} /> Gespeichert
          </span>
        )}
      </div>
    </section>
  );
}

const LICENCES: [string, string, string][] = [
  ["React Flow (@xyflow/react)", "MIT", "Zeichenfläche des Editors. Der Hinweis „React Flow“ steht sichtbar in der Fläche."],
  ["React, React DOM", "MIT", "Oberfläche"],
  ["yaml", "ISC", "Textansicht"],
  ["Lucide (Icons, aus papaia Studio)", "ISC", "Symbole"],
  ["papaia Studio Styles", "Apache-2.0", "Farben, Schrift, Bedienelemente (Fidonis GmbH)"],
  ["Manrope", "OFL-1.1", "Schrift für Marke und Überschriften (papaia)"],
  ["IBM Plex Sans", "OFL-1.1", "Schrift für Text (papaia)"],
  ["papaia-Zeichen", "MIT", "Logo aus dem papaia-Repository (Fidonis GmbH)"],
  ["Inter", "OFL-1.1", "Ersatzschrift"],
  ["JetBrains Mono", "OFL-1.1", "Schrift für Text- und Ausdrucksansicht"],
];

export function Licences() {
  return (
    <div className="main__inner stack-lg">
      <header className="page-header">
        <p className="page-header__eyebrow">Über Flow</p>
        <h1 className="page-header__title">Lizenzen</h1>
        <p className="page-header__intro">Flow nutzt diese freie Software. Die vollständigen Texte stehen in THIRD_PARTY_LICENSES.md.</p>
      </header>
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr>
              <th scope="col">Software</th>
              <th scope="col">Lizenz</th>
              <th scope="col">Wofür</th>
            </tr>
          </thead>
          <tbody>
            {LICENCES.map(([n, l, w]) => (
              <tr key={n}>
                <td>{n}</td>
                <td>
                  <span className="badge badge--neutral">{l}</span>
                </td>
                <td>{w}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// --- Works agreement and data protection -----------------------------------------

/** What the works agreement allows. Locked options cannot be changed by a
 * flow; capped ones only within the limit. The page itself is the record. */
/** Where people and groups come from (ADR 0061): the papaia sign-in, never Flow itself. */
export function Directory() {
  const [source, setSource] = useState<"idp" | "scim">("idp");
  return (
    <section className="card card--pad stack" aria-labelledby="dir-h" data-testid="directory">
      <h2 id="dir-h" className="card__title">
        Personen und Gruppen
      </h2>
      <p className="muted small">
        Flow legt keine eigenen Konten an. Personen und Gruppen kommen aus der Anmeldung von papaia (Keycloak). Hängt Keycloak an Active Directory, LDAP oder
        Entra ID, kommen sie von dort über Keycloak. Wer in Keycloak gesperrt wird, ist spätestens nach 15 Minuten auch in Flow gesperrt.
      </p>
      <fieldset className="field">
        <legend className="field__label">Quelle der Gruppen (genau eine)</legend>
        <label className="check">
          <input type="radio" name="dir-source" checked={source === "idp"} onChange={() => setSource("idp")} /> Keycloak direkt lesen (empfohlen)
        </label>
        <label className="check">
          <input type="radio" name="dir-source" checked={source === "scim"} onChange={() => setSource("scim")} /> Über SCIM geliefert (z. B. aus einem Personalsystem)
        </label>
        <p className="field__hint">Die andere Seite darf nur sperren, nie freischalten oder Gruppen ändern.</p>
      </fieldset>
      <dl className="data">
        <div>
          <dt>Abgleich</dt>
          <dd>alle 60 Sekunden · zuletzt vor 23 Sekunden, vollständig</dd>
        </div>
        <div>
          <dt>Bestand</dt>
          <dd>142 Personen, davon 3 gesperrt · 11 Gruppen</dd>
        </div>
        <div>
          <dt>Kennung einer Person</dt>
          <dd>
            Eine feste Personennummer aus Keycloak. Sie bleibt gleich, wenn sich Name oder E-Mail ändern; Rechte, Freigaben und Protokoll hängen an ihr.
          </dd>
        </div>
        <div>
          <dt>Beim Ausscheiden</dt>
          <dd>Sitzungen und Rechte enden, Aufgaben gehen an die Vertretung, für Abläufe der Person entsteht eine Übergabe-Aufgabe.</dd>
        </div>
      </dl>
      <p className="small muted">Beispielwerte. Der Abgleich ist in M2 gebaut (ADR 0061); diese Seite zeigt ihn nur an.</p>
    </section>
  );
}

export function Governance() {
  const [reports, setReports] = useState("Nur je Ablauf, nie je Person");
  const [personal, setPersonal] = useState(false);
  const [purpose, setPurpose] = useState("");
  const [preview, setPreview] = useState(["Datenschutz"]);
  const [subject, setSubject] = useState("");
  const [found, setFound] = useState<string | null>(null);
  const purposeMissing = personal && !purpose.trim();
  return (
    <section className="card card--pad stack" aria-labelledby="gov-h" data-testid="governance">
      <h2 id="gov-h" className="card__title">
        Betriebsvereinbarung und Datenschutz
      </h2>
      <p className="muted small">
        Grenzen, die für alle Abläufe gelten. Ein Ablauf kann sie nicht lockern. Jede Änderung hier steht im Protokoll und braucht die Zustimmung des
        Datenschutzes.
      </p>

      <h3 className="field__label">Auswertungen über Personen</h3>
      <div className="field">
        <label htmlFor="gov-reports" className="field__label">
          Berichte und Zusammenfassungen
        </label>
        <select id="gov-reports" className="select" value={reports} onChange={(e) => setReports(e.target.value)} data-testid="gov-reports">
          <option>Nur je Ablauf, nie je Person</option>
          <option>Je Person, pseudonymisiert</option>
        </select>
        <p className="field__help">
          Festgelegt in der Betriebsvereinbarung vom 01.10.2026, Abschnitt 4. Laufzeiten und Fehler je Person sind nie auswertbar; pseudonymisierte Berichte
          löst nur der Datenschutz auf.
        </p>
      </div>
      <p className="small">
        <Icon name="lock" size={14} /> Gesperrt für alle Abläufe: Lesebestätigungen auswerten, Antwortzeiten je Person, Tastatur- oder Bildschirmprotokolle.
      </p>

      <h3 className="field__label">Persönliche Postfächer</h3>
      <label className="field field--switch">
        <input type="checkbox" checked={personal} onChange={(e) => setPersonal(e.target.checked)} data-testid="gov-personal" />
        <span className="field__label">Persönliche Postfächer und „In Vertretung“ erlauben</span>
      </label>
      {personal && (
        <div className="field">
          <label htmlFor="gov-purpose" className="field__label">
            Zweck <span className="field__req"> · Pflicht</span>
          </label>
          <input
            id="gov-purpose"
            className="input"
            value={purpose}
            aria-required="true"
            aria-invalid={purposeMissing}
            aria-describedby="gov-purpose-help"
            onChange={(e) => setPurpose(e.target.value)}
            data-testid="gov-purpose"
          />
          <p id="gov-purpose-help" className="field__help">
            Jeder Ablauf auf einem persönlichen Postfach braucht zusätzlich die Zustimmung der Person und die Freigabe des Datenschutzes.
          </p>
        </div>
      )}

      <h3 className="field__label">Vorschau „Mit den letzten 20 Mails prüfen“</h3>
      <p className="small">
        Ohne eigenes Recht sind Betreff und Absender geschwärzt. Das Recht „Mailvorschau“ haben: {preview.join(", ")}.{" "}
        <button type="button" className="btn btn--link" onClick={() => setPreview((p) => (p.includes("Teamleitung Vertrieb") ? p : [...p, "Teamleitung Vertrieb"]))}>
          Rolle hinzufügen
        </button>
      </p>
      <p className="field__help">Jeder Abruf steht mit Person, Zeit, Postfach und Zweck im Zugriffsprotokoll.</p>

      <h3 className="field__label">Aufbewahrung und Grenzen</h3>
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr>
              <th scope="col">Was</th>
              <th scope="col">Vorgabe</th>
              <th scope="col">Höchstens</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td>Inhalte von Läufen, Anhänge, Testbeispiele</td>
              <td>30 Tage</td>
              <td>1 Jahr</td>
            </tr>
            <tr>
              <td>Quarantäne</td>
              <td>14 Tage</td>
              <td>30 Tage</td>
            </tr>
            <tr>
              <td>Fehlerprotokolle mit Inhalt</td>
              <td>7 Tage</td>
              <td>14 Tage</td>
            </tr>
            <tr>
              <td>Versuche bei Fehlern je Schritt</td>
              <td>3</td>
              <td>10</td>
            </tr>
            <tr>
              <td>Gleichzeitige Aufrufe je Zielsystem (CRM)</td>
              <td>5</td>
              <td>5</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p className="field__help">
        Speicherort: Rechenzentrum der Organisation, Deutschland. Ein Löschstopp (Legal Hold) setzt jede Löschfrist für die betroffenen Läufe aus, bis er
        aufgehoben ist. Eintrag im Verzeichnis der Verarbeitungstätigkeiten (Art. 30 DSGVO): VVT-Nr. 42 „Automatisierte Abläufe“.
      </p>

      <h3 className="field__label">Auskunft und Löschung (Art. 15 und 17 DSGVO)</h3>
      <div className="row">
        <label htmlFor="gov-subject" className="visually-hidden">
          Mailadresse oder Name der betroffenen Person
        </label>
        <input id="gov-subject" className="input" value={subject} placeholder="Mailadresse oder Name" onChange={(e) => setSubject(e.target.value)} data-testid="gov-subject" />
        <button type="button" className="btn btn--secondary" disabled={!subject.trim()} onClick={() => setFound(subject.trim())} data-testid="gov-search">
          Suchen
        </button>
      </div>
      {found && (
        <div className="callout callout--info small" role="status" data-testid="gov-found">
          <Icon name="info" size={14} /> „{found}“: 4 Läufe in 2 Abläufen, 1 davon unter Löschstopp. Auskunft als Datei erstellen oder löschen; jede Löschung
          erzeugt einen Nachweis mit Zeit, Umfang und Prüfwert im Protokoll.
        </div>
      )}

      <h3 className="field__label">Formulare</h3>
      <p className="small">
        Jedes Formular zeigt vor dem Abschicken den Datenschutzhinweis nach Art. 13 DSGVO (Zweck, Empfänger, Speicherdauer, Rechte) mit Links zu Datenschutzerklärung
        und Impressum aus dem Erscheinungsbild.
      </p>
      <div className="row">
        <button type="button" className="btn btn--primary" disabled={purposeMissing} data-testid="gov-save">
          Zur Zustimmung an den Datenschutz
        </button>
      </div>
    </section>
  );
}
