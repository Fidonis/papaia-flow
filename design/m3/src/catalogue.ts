// Block catalogue of the designs: plain-language names, short descriptions,
// icons, groups and the roles that may use each block. The product derives
// the catalogue from the provider manifests and the person's rights of use
// (FA-05, FA-18); here it is written by hand.

import { countRules, type RuleSet } from "./rules";
import type { BlockType, Config, DataRef, FormFieldDef, GroupId, RoleId } from "./types";

/** Topics the knowledge map lists for the author (list_topics, mock). */
export const KNOWLEDGE_TOPICS = ["Vertrieb › Preise und Verträge", "Vertrieb › Produkte", "Personal › Urlaub und Abwesenheit", "Einkauf › Rahmenverträge"];
/** Sources a lookup may reach; pinned at release (C7, ADR 0072). */
export const KNOWLEDGE_SOURCES = ["Wiki › Preise", "Wiki › Produkte", "Dokumente › Verträge", "Ablage › Vertrieb"];
/** Fixed outcomes of a lookup: the map's abstention codes become branches. */
export const KNOWLEDGE_OUTCOMES = [
  { code: "found", label: "Gefunden" },
  { code: "no_match", label: "Nichts gefunden" },
  { code: "no_match_unmapped", label: "Nicht in der Karte" },
];
/** Triggers that start a flow with the rights of a person (caller sections). */
export const PERSON_TRIGGERS = ["formular-ausloeser"];

export const GROUPS: { id: GroupId; label: string }[] = [
  { id: "ausloeser", label: "Wann startet der Ablauf?" },
  { id: "menschen", label: "Menschen beteiligen" },
  { id: "ki", label: "KI und Wissen" },
  { id: "systeme", label: "In Systemen arbeiten" },
  { id: "ablauf", label: "Ablauf steuern" },
];

const ALL: RoleId[] = ["sachbearbeitung", "pruefung", "datenverantwortung", "admin"];

const refLabel = (v: unknown): string =>
  v && typeof v === "object" && "ref" in (v as DataRef) ? "Wert aus früherem Schritt" : String(v ?? "");

const short = (v: unknown, n = 38): string => {
  const s = typeof v === "string" ? v : refLabel(v);
  return s.length > n ? `${s.slice(0, n - 1)}…` : s;
};

const list = (v: unknown): string => (Array.isArray(v) ? (v as string[]).join(", ") : "");

/** Closed-state line of "Welche Mails?". */
export const mailFilterSummary = (c: Config): string => {
  const n = countRules(c.filter as RuleSet | undefined);
  const folder = String(c.ordner ?? "Posteingang");
  const base = n ? `Filter: ${n} ${n === 1 ? "Regel" : "Regeln"} aktiv` : `Alle neuen Mails im ${folder === "Posteingang" ? "Posteingang" : `Ordner „${folder}“`}`;
  const skip = [c.ohne_auto !== false ? "ohne automatische Antworten" : "", c.ohne_newsletter ? "ohne Newsletter" : "", c.ohne_team ? "ohne eigenes Team" : "", c.nur_pdf ? "nur mit PDF" : ""].filter(Boolean);
  return skip.length ? `${base} · ${skip.join(", ")}` : base;
};

export const BLOCKS: BlockType[] = [
  // --- Triggers -----------------------------------------------------------
  {
    kind: "mail-eingang",
    group: "ausloeser",
    label: "Mail kommt an",
    description: "Startet, sobald in einem Postfach eine neue Mail eingeht.",
    icon: "mail",
    trigger: true,
    effect: "none",
    allowed: ALL,
    fields: [
      {
        key: "postfach",
        label: "Postfach",
        type: "connection",
        options: ["Vertrieb (vertrieb@beispiel.de)", "Personal (personal@beispiel.de)"],
        required: true,
        missing: "Welches Postfach soll beobachtet werden?",
        help: "Sie sehen nur Postfächer, die Sie nutzen dürfen und die die Administration als Verbindung freigegeben hat.",
      },
      // --- Welche Mails? (open by default) ---
      {
        key: "ohne_auto",
        label: "Automatische Antworten ignorieren",
        type: "toggle",
        default: true,
        section: "Welche Mails?",
        help: "Abwesenheitsnotizen und Lesebestätigungen starten keinen Ablauf.",
      },
      {
        key: "ohne_newsletter",
        label: "Newsletter und Werbung ignorieren",
        type: "toggle",
        default: false,
        section: "Welche Mails?",
        help: "Mails mit Abmelde-Link oder aus Verteilern zählen nicht.",
      },
      {
        key: "ohne_team",
        label: "Mails aus dem eigenen Team ignorieren",
        type: "toggle",
        default: false,
        section: "Welche Mails?",
        help: "Mails von Adressen der eigenen Abteilung zählen nicht.",
      },
      {
        key: "nur_pdf",
        label: "Nur Mails mit PDF-Anhang",
        type: "toggle",
        default: false,
        section: "Welche Mails?",
        help: "Mails ohne PDF-Anhang starten keinen Ablauf. Feinere Regeln (Absender, Betreff, Größe): „+ Regel“.",
      },
      {
        key: "filter",
        label: "Regeln",
        type: "rules",
        ruleSource: "mail",
        section: "Welche Mails?",
        help: "Nur Mails, die diese Regeln erfüllen, starten den Ablauf.",
      },
      // --- Verbindung ---
      {
        key: "anbindung",
        label: "Angebunden über",
        type: "select",
        options: [
          "Microsoft Graph (Anwendungszugriff, auf freigegebene Postfächer beschränkt)",
          "Exchange im eigenen Haus (EWS)",
          "IMAP mit OAuth 2.0",
        ],
        default: "Microsoft Graph (Anwendungszugriff, auf freigegebene Postfächer beschränkt)",
        section: "Verbindung",
        help: "Legt die Administration in der Verbindung fest. Bei Microsoft Graph begrenzt eine Zugriffsrichtlinie (Application Access Policy) die App auf genau diese Postfächer.",
      },
      {
        key: "dienstkonto",
        label: "Dienstkonto und Verantwortung",
        type: "text",
        default: "svc-flow-vertrieb · verantwortet vom IT-Service",
        section: "Verbindung",
        help: "Unter diesem Konto liest Flow. Wer es verantwortet, wird bei Ablauf von Zertifikat oder Geheimnis erinnert.",
      },
      {
        key: "postfach_art",
        label: "Art des Postfachs",
        type: "select",
        options: ["Gemeinsames Postfach", "Persönliches Postfach", "In Vertretung"],
        default: "Gemeinsames Postfach",
        section: "Verbindung",
        help: "Persönliche Postfächer und „In Vertretung“ sind nur möglich, wenn die Betriebsvereinbarung es erlaubt, mit Zweck und Zustimmung der Person.",
      },
      {
        key: "ordner",
        label: "Ordner",
        type: "text",
        default: "Posteingang",
        section: "Verbindung",
        help: "Mehrere Ordner mit Strichpunkt trennen, Unterordner mit Schrägstrich, z. B. Posteingang/Anfragen; Posteingang/Service.",
      },
      {
        key: "unterordner",
        label: "Unterordner einschließen",
        type: "toggle",
        default: false,
        section: "Verbindung",
        help: "Auch Mails, die eine Regel im Postfach in Unterordner sortiert hat.",
      },
      // --- Sicherheit und Anhänge ---
      {
        key: "betrug",
        label: "Gefälschte Absender aussortieren",
        type: "toggle",
        default: true,
        section: "Sicherheit und Anhänge",
        help: "Mails, deren Absender SPF oder DMARC nicht besteht, starten keinen Ablauf und kommen in die Quarantäne.",
      },
      {
        key: "authserv",
        label: "Vertrauenswürdiger Prüfer (authserv-id)",
        type: "text",
        default: "mx.beispiel.de",
        section: "Sicherheit und Anhänge",
        help: "Nur Prüfergebnisse (Authentication-Results) dieses eigenen Mailservers zählen. Ergebnisse, die ein Absender selbst in die Mail schreibt, werden ignoriert.",
      },
      {
        key: "arc",
        label: "Weitergeleitete Mails mit gültiger ARC-Kette annehmen",
        type: "toggle",
        default: true,
        section: "Sicherheit und Anhänge",
        help: "Bei Weiterleitungen scheitert SPF oft. Eine gültige ARC-Kette von vertrauten Weiterleitern zählt dann als bestanden.",
      },
      {
        key: "spam_max",
        label: "Höchster Spam-Wert (SCL)",
        type: "number",
        default: 4,
        min: -1,
        max: 9,
        section: "Sicherheit und Anhänge",
        help: "Spam Confidence Level von Exchange und Microsoft 365: −1 (vertrauenswürdig) bis 9 (sicher Spam). Darüber startet nichts.",
      },
      {
        key: "virus",
        label: "Virenprüfung",
        type: "select",
        options: ["Nur Mails ohne Befund", "Befund melden, Anhang nicht übernehmen"],
        default: "Nur Mails ohne Befund",
        section: "Sicherheit und Anhänge",
        help: "Ergebnis des Virenscanners am Mailserver. Ohne Prüfergebnis wird der Anhang nicht übernommen.",
      },
      {
        key: "makros",
        label: "Office-Dateien mit Makros",
        type: "select",
        options: ["Nicht übernehmen und melden", "Übernehmen, als riskant markiert"],
        default: "Nicht übernehmen und melden",
        section: "Sicherheit und Anhänge",
        help: "Zum Beispiel .docm und .xlsm. Makros werden nie ausgeführt.",
      },
      {
        key: "archive",
        label: "Archive (ZIP) mit Archiven darin",
        type: "select",
        options: ["Nicht übernehmen und melden", "Eine Ebene entpacken"],
        default: "Nicht übernehmen und melden",
        section: "Sicherheit und Anhänge",
        help: "Verschachtelte Archive verstecken Schadsoftware oft vor der Virenprüfung.",
      },
      {
        key: "anhang_typen",
        label: "Welche Anhänge übernehmen",
        type: "select",
        options: ["Alle außer ausführbaren Dateien", "Nur PDF und Bilder", "Nur PDF", "Keine Anhänge übernehmen"],
        default: "Alle außer ausführbaren Dateien",
        section: "Sicherheit und Anhänge",
        help: "Achtung: Das filtert keine Mails, sondern nur, welche Anhänge übernommen werden; die Mail selbst startet den Ablauf trotzdem. Nur Mails mit PDF annehmen: oben unter „Welche Mails?“ den Schalter „Nur Mails mit PDF-Anhang“.",
      },
      {
        key: "anhang_max",
        label: "Höchstens MB je Anhang",
        type: "number",
        default: 25,
        min: 1,
        max: 150,
        section: "Sicherheit und Anhänge",
        help: "Größere Anhänge werden nicht übernommen und gemeldet.",
      },
      {
        key: "gesamt_max",
        label: "Höchstens MB je Mail (alle Anhänge)",
        type: "number",
        default: 50,
        min: 1,
        max: 150,
        section: "Sicherheit und Anhänge",
        help: "Größere Mails starten keinen Ablauf und werden gemeldet.",
      },
      {
        key: "anhang_passwort",
        label: "Anhänge mit Passwort",
        type: "select",
        options: ["Nicht übernehmen und melden", "Übernehmen, ungeprüft markiert"],
        default: "Nicht übernehmen und melden",
        section: "Sicherheit und Anhänge",
        help: "Passwortgeschützte Dateien kann die Virenprüfung nicht ansehen.",
      },
      {
        key: "verschluesselt",
        label: "Verschlüsselte Mails",
        type: "select",
        options: ["Entschlüsseln, wenn ein Schlüssel hinterlegt ist", "Nicht bearbeiten, nur melden", "Ohne Inhalt weitergeben"],
        default: "Nicht bearbeiten, nur melden",
        section: "Sicherheit und Anhänge",
        help: "S/MIME und PGP. Entschlüsselt wird nur mit einem Schlüssel aus dem Schlüsseltresor der Organisation.",
      },
      {
        key: "signatur",
        label: "Signatur prüfen",
        type: "select",
        options: ["Prüfen und Ergebnis weitergeben", "Nur gültig signierte Mails", "Nicht prüfen"],
        default: "Prüfen und Ergebnis weitergeben",
        section: "Sicherheit und Anhänge",
        help: "Das Ergebnis steht späteren Schritten als Wert zur Verfügung.",
      },
      {
        key: "quarantaene",
        label: "Quarantäne prüft",
        type: "roles",
        default: ["IT-Service"],
        section: "Sicherheit und Anhänge",
        help: "Aussortierte Mails (gefälschte Absender, Virenbefund) landen in der Quarantäne. Diese Rolle sieht sie, kann sie freigeben (dann startet der Ablauf) oder verwerfen. Nach 14 Tagen werden sie gelöscht.",
      },
      // --- Doppelte und Menge ---
      {
        key: "unterhaltung",
        label: "Antworten in einer Unterhaltung",
        type: "select",
        options: ["Jede Mail startet einen eigenen Lauf", "Antworten führen den laufenden Lauf weiter", "Nur die erste Mail startet einen Lauf"],
        default: "Jede Mail startet einen eigenen Lauf",
        section: "Doppelte und Menge",
        help: "„Weiterführen“ hängt eine Antwort an den Lauf derselben Unterhaltung, wenn er noch wartet.",
      },
      {
        key: "message_id",
        label: "Doppelte Mails erkennen",
        type: "toggle",
        default: true,
        section: "Doppelte und Menge",
        help: "Dieselbe Mail (gleiche Message-ID), etwa zweimal zugestellt oder nach einer Störung, startet nur einmal.",
      },
      // --- Abholen ---
      {
        key: "abruf",
        label: "Abholen",
        type: "select",
        options: ["Sofort (wenn der Mailserver Bescheid gibt)", "Jede Minute nachsehen", "Alle 5 Minuten nachsehen", "Alle 15 Minuten nachsehen"],
        default: "Sofort (wenn der Mailserver Bescheid gibt)",
        section: "Abholen",
        help: "Kann der Server nicht Bescheid geben, wird automatisch jede Minute nachgesehen.",
      },
      {
        key: "ab",
        label: "Mails berücksichtigen ab",
        type: "select",
        options: ["Aktivierung (nur neue Mails)", "Gestern", "Letzte 7 Tage", "Letzte 30 Tage"],
        default: "Aktivierung (nur neue Mails)",
        section: "Abholen",
        help: "Ältere Mails werden einmal nachgeholt, in der Reihenfolge ihres Eingangs.",
      },
      {
        key: "nachholen_max",
        label: "Höchstens so viele ältere Mails nachholen",
        type: "number",
        default: 200,
        min: 1,
        max: 5000,
        section: "Abholen",
        help: "Schützt vor Tausenden Läufen auf einmal. Was darüber liegt, wird gemeldet und nicht gestartet.",
      },
      // --- Bei Fehler ---
      {
        key: "nicht_erreichbar",
        label: "Wenn das Postfach nicht erreichbar ist",
        type: "select",
        options: ["Weiter versuchen, nach 15 Min. melden", "Weiter versuchen, nach 1 Std. melden", "Sofort melden"],
        default: "Weiter versuchen, nach 15 Min. melden",
        section: "Bei Fehler",
        help: "Es geht keine Mail verloren: Was in der Zeit eingeht, wird danach abgeholt.",
      },
      {
        key: "schleife",
        label: "Mail-Schleifen verhindern",
        type: "toggle",
        default: true,
        section: "Bei Fehler",
        help: "Mails, die ein Flow-Ablauf selbst verschickt hat (Kennzeichen in der Kopfzeile), und Mails mit „Auto-Submitted“ starten keinen Lauf.",
      },
      {
        key: "notbremse",
        label: "Notbremse",
        type: "select",
        options: ["Anhalten bei mehr als 100 Mails in 10 Minuten", "Anhalten bei mehr als 500 Mails in 10 Minuten", "Keine Notbremse"],
        default: "Anhalten bei mehr als 100 Mails in 10 Minuten",
        section: "Bei Fehler",
        help: "Kommen plötzlich sehr viele Mails, pausiert der Auslöser und meldet sich. Nichts geht verloren; nach dem Fortsetzen wird abgeholt.",
      },
      {
        key: "stoerung_an",
        label: "Störung melden an",
        type: "roles",
        default: ["Person, die den Ablauf verantwortet", "Betrieb"],
        section: "Bei Fehler",
        help: "Bekommt eine Aufgabe mit der Störung in Klartext.",
      },
      // --- Daten und Aufbewahrung ---
      {
        key: "datenklasse",
        label: "Datenklasse der Mails",
        type: "select",
        options: ["wie der Ablauf", "personenbezogen", "vertraulich"],
        default: "wie der Ablauf",
        section: "Daten und Aufbewahrung",
        help: "Kann die Datenklasse des Ablaufs nur erhöhen, nie senken. Bestimmt, wer Inhalte sieht und wohin sie gehen dürfen.",
      },
      {
        key: "aufbewahrung",
        label: "Mailinhalt und Anhänge in Flow aufbewahren",
        type: "select",
        options: ["Bis der Lauf endet", "30 Tage", "90 Tage", "1 Jahr"],
        default: "30 Tage",
        section: "Daten und Aufbewahrung",
        help: "Gilt für Text, Anhänge und Testbeispiele. Quarantäne: 14 Tage. Fehlerprotokolle mit Inhalt: 7 Tage. Danach bleiben nur Zeit, Absender-Domain und Ergebnis. Die Mail im Postfach bleibt unberührt. Liegt ein Löschstopp (Legal Hold) vor, wird nichts gelöscht, bis er aufgehoben ist.",
      },
      {
        key: "schwaerzen",
        label: "Im Protokoll schwärzen",
        type: "toggle",
        default: true,
        section: "Daten und Aufbewahrung",
        help: "Geschwärzt werden erkannte Namen, Mailadressen, Telefonnummern, Anschriften und IBAN. Andere personenbezogene Angaben im Freitext (z. B. Gesundheit) erkennt das nicht sicher; deshalb sehen Inhalte nur Berechtigte.",
      },
      {
        key: "vorschau_recht",
        label: "„Mit den letzten 20 Mails prüfen“ zeigt",
        type: "select",
        options: ["Betreff und Absender geschwärzt", "Volle Vorschau mit Recht „Mailvorschau“"],
        default: "Betreff und Absender geschwärzt",
        section: "Daten und Aufbewahrung",
        help: "Die volle Vorschau braucht das eigene Recht „Mailvorschau“ für dieses Postfach. Jeder Abruf wird mit Person, Zeit und Zweck protokolliert.",
      },
      {
        key: "speicherort",
        label: "Speicherort",
        type: "select",
        options: ["Rechenzentrum der Organisation, Deutschland"],
        default: "Rechenzentrum der Organisation, Deutschland",
        section: "Daten und Aufbewahrung",
        help: "Auskunft und Löschung (Art. 15 und 17 DSGVO) laufen über die Datenschutz-Seite der Administration; dort steht auch der Eintrag im Verzeichnis der Verarbeitungstätigkeiten (Art. 30). Jede Löschung wird mit Nachweis protokolliert.",
      },
      // --- Mit der Mail ---
      {
        key: "gelesen",
        label: "Als gelesen markieren",
        type: "toggle",
        default: false,
        section: "Mit der Mail",
        help: "Sobald der Ablauf startet, gilt die Mail im Postfach als gelesen.",
      },
      {
        key: "verschieben",
        label: "In Ordner verschieben",
        type: "text",
        placeholder: "z. B. In Bearbeitung",
        section: "Mit der Mail",
        help: "Leer lassen, damit die Mail im Ordner bleibt.",
      },
      {
        key: "kategorie",
        label: "Kategorie setzen",
        type: "select",
        options: ["keine", "In Bearbeitung", "Flow"],
        default: "keine",
        section: "Mit der Mail",
        help: "So sehen Kolleginnen im Postfach, dass sich ein Ablauf kümmert.",
      },
      {
        key: "markieren",
        label: "Zur Nachverfolgung markieren",
        type: "toggle",
        default: false,
        section: "Mit der Mail",
        help: "Setzt die Fahne im Postfach; sie wird entfernt, wenn der Lauf endet.",
      },
      {
        key: "archivieren",
        label: "Nach Abschluss archivieren",
        type: "toggle",
        default: false,
        section: "Mit der Mail",
        help: "Verschiebt die Mail in das Archiv des Postfachs, sobald der Lauf erfolgreich endet.",
      },
    ],
    outputs: [
      { key: "absender", label: "Absender", sample: "m.mueller@kunde.example" },
      { key: "betreff", label: "Betreff", sample: "Anfrage Angebot Wartungsvertrag" },
      { key: "text", label: "Text der Mail", sample: "Guten Tag, wir bitten um ein Angebot für …" },
      { key: "eingang", label: "Eingegangen am", sample: "17.11.2026, 09:12" },
    ],
    summary: (c) => short(c.postfach) || "Postfach wählen",
    primary: ["Welche Mails?"],
    sections: {
      Verbindung: (c) => `${String(c.anbindung ?? "Microsoft Graph").replace(/ \(.*\)/, "")}, ${String(c.postfach_art ?? "Gemeinsames Postfach")}, ${String(c.ordner ?? "Posteingang")}${c.unterordner ? " mit Unterordnern" : ""}`,
      "Welche Mails?": (c) => mailFilterSummary(c),
      "Sicherheit und Anhänge": (c) =>
        `${c.betrug === false ? "Absender ungeprüft" : "gefälschte Absender in Quarantäne"}, SCL bis ${String(c.spam_max ?? 4)}, Anhänge bis ${String(c.anhang_max ?? 25)} MB`,
      "Doppelte und Menge": (c) => {
        const lim = c.x_limit ? `höchstens ${String(c.x_limit)} pro Stunde` : "unbegrenzt";
        return `${String(c.unterhaltung ?? "Jede Mail startet einen eigenen Lauf")}${c.message_id === false ? "" : ", Doppelte erkannt"}, ${lim}`;
      },
      Abholen: (c) => `${String(c.abruf ?? "Sofort (wenn der Mailserver Bescheid gibt)").replace(/ \(.*\)/, "")}, ab ${String(c.ab ?? "Aktivierung (nur neue Mails)").replace(/ \(.*\)/, "")}, höchstens ${String(c.nachholen_max ?? 200)} nachholen`,
      "Bei Fehler": (c) => `${String(c.nicht_erreichbar ?? "Weiter versuchen, nach 15 Min. melden")}${c.schleife === false ? "" : ", Schleifenschutz"}, ${String(c.notbremse ?? "Anhalten bei mehr als 100 Mails in 10 Minuten").replace("Anhalten bei", "Notbremse ab")}`,
      "Daten und Aufbewahrung": (c) => `Datenklasse ${String(c.datenklasse ?? "wie der Ablauf")}, Inhalt ${String(c.aufbewahrung ?? "30 Tage")}${c.schwaerzen === false ? "" : ", Protokoll geschwärzt"}`,
      "Mit der Mail": (c) =>
        [c.gelesen ? "als gelesen markieren" : "", c.verschieben ? `nach „${String(c.verschieben)}“` : "", c.kategorie && c.kategorie !== "keine" ? `Kategorie „${String(c.kategorie)}“` : ""]
          .filter(Boolean)
          .join(", ") || "Mail bleibt unverändert",
    },
    next: ["einordnen", "freigabe", "benachrichtigen"],
  },
  {
    kind: "formular-ausloeser",
    group: "ausloeser",
    label: "Formular wird abgeschickt",
    description: "Startet, wenn jemand ein Formular ausfüllt und abschickt.",
    icon: "form",
    trigger: true,
    effect: "none",
    allowed: ALL,
    fields: [
      {
        key: "titel",
        label: "Titel des Formulars",
        type: "text",
        required: true,
        missing: "Wie soll das Formular heißen?",
        help: "So erscheint es in der Liste der Formulare.",
      },
      {
        key: "felder",
        label: "Felder",
        type: "formfields",
        required: true,
        missing: "Das Formular braucht mindestens ein Feld.",
        help: "Was soll die Person eintragen? Jedes Feld steht später als Wert zur Verfügung.",
      },
      {
        key: "wer",
        label: "Wer darf es abschicken?",
        type: "roles",
        required: true,
        missing: "Wer darf das Formular abschicken? Bitte eine Gruppe oder Rolle wählen, zum Beispiel „Alle Mitarbeitenden“.",
        help: "„Alle Mitarbeitenden“ heißt: alle 142 Personen der Organisation sehen das Formular in Studio. Ändern lässt sich das auch nach der Freigabe über „Teilen“.",
        warn: (v) =>
          Array.isArray(v) && (v as unknown[]).includes("Alle Mitarbeitenden")
            ? "Alle 142 Personen der Organisation sehen und nutzen dieses Formular. Ist das so gewollt?"
            : undefined,
      },
      {
        key: "bestaetigung",
        label: "Text nach dem Abschicken",
        type: "textarea",
        default: "Danke, Ihr Antrag ist eingegangen. Sie bekommen eine Nachricht, sobald entschieden ist.",
        section: "Nach dem Abschicken",
        help: "Sieht die Person auf der Bestätigungsseite, zusammen mit der Vorgangsnummer.",
      },
      {
        key: "kopie",
        label: "Kopie der Angaben per Mail",
        type: "toggle",
        default: true,
        section: "Nach dem Abschicken",
        help: "Die Person bekommt ihre Angaben als Mail, ohne hochgeladene Dateien.",
      },
      {
        key: "im_studio",
        label: "In papaia Studio anbieten",
        type: "toggle",
        default: true,
        section: "Veröffentlichung",
        help: "Nach der Freigabe als Kachel im Studio-Katalog und unter „Meine Apps“.",
      },
      {
        key: "einbetten",
        label: "Einbetten in Intranetseiten erlauben",
        type: "toggle",
        default: false,
        section: "Veröffentlichung",
        help: "Nur auf Seiten der eigenen Organisation; die Anmeldung bleibt nötig.",
      },
      {
        key: "mehrfach",
        label: "Wie oft abschicken?",
        type: "select",
        options: ["Beliebig oft", "Einmal pro Person", "Einmal pro Person und Monat"],
        default: "Beliebig oft",
        section: "Veröffentlichung",
        help: "Schützt vor versehentlich doppelten Anträgen.",
      },
      {
        key: "entwurf_speichern",
        label: "Zwischenspeichern erlauben",
        type: "toggle",
        default: true,
        section: "Veröffentlichung",
        help: "Halb ausgefüllte Formulare bleiben 14 Tage für die Person erhalten.",
      },
    ],
    outputs: [{ key: "antragsteller", label: "Abgeschickt von", sample: "Ulla Beispiel" }],
    summary: (c) => short(c.titel) || "Formular gestalten",
    sections: {
      "Nach dem Abschicken": (c) => (c.kopie === false ? "Bestätigungsseite" : "Bestätigungsseite und Kopie per Mail"),
      Veröffentlichung: (c) => [c.im_studio === false ? "nur Link" : "Link und papaia Studio", c.einbetten ? "einbettbar" : "", String(c.mehrfach ?? "Beliebig oft").toLowerCase()].filter(Boolean).join(", "),
    },
    next: ["freigabe", "aufgabe", "benachrichtigen"],
  },
  {
    kind: "zeitplan",
    group: "ausloeser",
    label: "Zu festen Zeiten",
    description: "Startet regelmäßig, zum Beispiel jeden Arbeitstag um 7 Uhr.",
    icon: "clock",
    trigger: true,
    effect: "none",
    allowed: ALL,
    fields: [
      {
        key: "wiederholung",
        label: "Wie oft?",
        type: "select",
        options: ["Jeden Arbeitstag", "Jeden Tag", "Jeden Montag", "Monatlich am 1.", "Jede Stunde"],
        help: "Feiertage zählen nicht als Arbeitstage.",
      },
      { key: "uhrzeit", label: "Uhrzeit", type: "time", default: "07:00", help: "Deutsche Zeit." },
    ],
    outputs: [{ key: "zeitpunkt", label: "Geplanter Zeitpunkt", sample: "17.11.2026, 07:00" }],
    summary: (c) => `${String(c.wiederholung ?? "Jeden Arbeitstag")}, ${String(c.uhrzeit ?? "07:00")}`,
    next: ["wissen", "benachrichtigen"],
  },
  {
    kind: "datei-neu",
    group: "ausloeser",
    label: "Neue Datei im Ordner",
    description: "Startet, wenn in einem freigegebenen Ordner eine neue Datei liegt.",
    icon: "file",
    trigger: true,
    effect: "none",
    allowed: ALL,
    fields: [
      {
        key: "ablage",
        label: "Ablage",
        type: "connection",
        options: ["Dateiablage Verwaltung"],
        required: true,
        missing: "Welche Ablage soll beobachtet werden?",
        help: "Sie sehen nur Ablagen, die Sie nutzen dürfen.",
      },
      { key: "ordner", label: "Ordner", type: "text", placeholder: "eingang", default: "eingang", help: "Unterordner der Ablage." },
      {
        key: "filter",
        label: "Regeln",
        type: "rules",
        ruleSource: "file",
        section: "Welche Dateien?",
        help: "Nur Dateien, die diese Regeln erfüllen, starten den Ablauf.",
      },
    ],
    sections: {
      "Welche Dateien?": (c) => {
        const n = countRules(c.filter as RuleSet | undefined);
        return n ? `Filter: ${n} ${n === 1 ? "Regel" : "Regeln"} aktiv` : "Alle neuen Dateien im Ordner";
      },
    },
    next: ["datei-verschieben", "einordnen", "benachrichtigen"],
    outputs: [
      { key: "name", label: "Dateiname", sample: "rechnung-4711.pdf" },
      { key: "pfad", label: "Pfad", sample: "eingang/rechnung-4711.pdf" },
    ],
    summary: (c) => short(c.ordner) || "Ordner wählen",
  },
  {
    kind: "webhook",
    group: "ausloeser",
    label: "Nachricht von einem anderen System",
    description: "Startet, wenn ein angebundenes System (z. B. Shop) eine Nachricht schickt.",
    icon: "inbox",
    trigger: true,
    effect: "none",
    allowed: ["admin"],
    hiddenReason: "brauchen eine eigene Systemanbindung",
    fields: [
      {
        key: "quelle",
        label: "Absendendes System",
        type: "connection",
        options: ["Webshop"],
        required: true,
        missing: "Von welchem System kommt die Nachricht?",
        help: "Die Anbindung richtet die Administration ein.",
      },
    ],
    outputs: [{ key: "inhalt", label: "Inhalt der Nachricht", sample: "Bestellung 10023" }],
  },

  // --- People -------------------------------------------------------------
  {
    kind: "freigabe",
    group: "menschen",
    label: "Freigabe einholen",
    description: "Eine Person oder Rolle prüft und entscheidet: freigeben oder ablehnen.",
    icon: "check",
    effect: "person",
    allowed: ALL,
    fields: [
      {
        key: "titel",
        label: "Was soll entschieden werden?",
        type: "template",
        required: true,
        missing: "Geben Sie der Freigabe einen Titel, damit die Person weiß, worum es geht.",
        help: "Erscheint als Titel der Aufgabe. Werte aus früheren Schritten lassen sich einfügen.",
      },
      {
        key: "wer",
        label: "Wer entscheidet?",
        type: "roles",
        required: true,
        missing: "Wer soll freigeben? Bitte eine Rolle oder Person wählen.",
        help: "Rollen sind besser als einzelne Personen: Vertretung und Urlaub sind dann schon geregelt.",
      },
      {
        key: "quorum",
        label: "Wie viele müssen zustimmen?",
        type: "select",
        options: ["Eine Person", "2 von 3", "Alle"],
        help: "Bei „2 von 3“ reicht die Zustimmung von zwei der drei Personen.",
      },
      {
        key: "inhalt",
        label: "Was die Person sieht und ändern darf",
        type: "template",
        help: "Zum Beispiel ein Antwortentwurf, den die Person vor dem Freigeben noch korrigieren kann.",
      },
      {
        key: "frist",
        label: "Bis wann?",
        type: "duration",
        options: ["4 Arbeitsstunden", "1 Arbeitstag", "3 Arbeitstage", "1 Woche"],
        help: "Arbeitstage nach dem Betriebskalender. Danach wird erinnert und eskaliert.",
      },
      {
        key: "eskalation",
        label: "Wenn niemand entscheidet",
        type: "select",
        options: ["Erinnern, dann Leitung hinzunehmen", "Nur erinnern", "Ablauf abbrechen"],
        help: "Was nach Ablauf der Frist passiert.",
        section: "Optionen",
      },
    ],
    outputs: [
      { key: "entscheidung", label: "Entscheidung", sample: "freigegeben" },
      { key: "inhalt", label: "Freigegebener Text", sample: "Sehr geehrter Herr Müller, gern senden wir …" },
      { key: "von", label: "Entschieden von", sample: "Vertriebsinnendienst" },
    ],
    testNote: "Im Testlauf entscheiden Sie selbst, wie die Freigabe ausgeht.",
    summary: (c) => {
      const w = list(c.wer);
      return w ? `${w} · ${String(c.frist ?? "1 Arbeitstag")}` : "Wer entscheidet?";
    },
    next: ["mail-senden", "benachrichtigen", "entscheidung"],
  },
  {
    kind: "aufgabe",
    group: "menschen",
    label: "Aufgabe mit Formular",
    description: "Jemand erledigt etwas und trägt das Ergebnis in ein Formular ein.",
    icon: "task",
    effect: "person",
    allowed: ALL,
    fields: [
      {
        key: "titel",
        label: "Was ist zu tun?",
        type: "template",
        required: true,
        missing: "Beschreiben Sie kurz, was zu tun ist.",
        help: "Erscheint als Titel in der Aufgabenliste.",
      },
      {
        key: "wer",
        label: "Wer erledigt es?",
        type: "roles",
        required: true,
        missing: "Wer soll die Aufgabe bekommen?",
        help: "Eine Rolle oder eine Person.",
      },
      {
        key: "felder",
        label: "Was soll eingetragen werden?",
        type: "formfields",
        help: "Optional. Ohne Felder hat die Aufgabe nur „Erledigt“.",
      },
      {
        key: "frist",
        label: "Bis wann?",
        type: "duration",
        options: ["1 Arbeitstag", "3 Arbeitstage", "1 Woche", "2 Wochen"],
        help: "Arbeitstage nach dem Betriebskalender.",
      },
    ],
    outputs: [{ key: "von", label: "Erledigt von", sample: "IT-Service" }],
    testNote: "Im Testlauf wird die Aufgabe mit Beispielwerten als erledigt angenommen.",
    summary: (c) => list(c.wer) || "Wer erledigt es?",
    next: ["benachrichtigen", "freigabe"],
  },
  {
    kind: "benachrichtigen",
    group: "menschen",
    label: "Benachrichtigen",
    description: "Schickt eine kurze Nachricht an Kolleginnen und Kollegen, per Mail und in der Aufgabenliste von Studio.",
    icon: "bell",
    effect: "none",
    allowed: ALL,
    fields: [
      {
        key: "an",
        label: "An wen?",
        type: "roles",
        required: true,
        missing: "Wer soll benachrichtigt werden?",
        help: "Rollen, Personen oder die Person, die den Ablauf gestartet hat.",
      },
      {
        key: "text",
        label: "Nachricht",
        type: "template",
        required: true,
        missing: "Die Nachricht ist leer.",
        help: "Kurz und klar. Werte aus früheren Schritten lassen sich einfügen.",
      },
    ],
    outputs: [],
    testNote: "Im Testlauf wird die Nachricht nur angezeigt, nicht verschickt.",
    summary: (c) => (list(c.an) ? `${list(c.an)} · per Mail und in Studio` : "An wen?"),
    next: ["ende"],
  },

  // --- LLM and knowledge --------------------------------------------------
  {
    kind: "einordnen",
    group: "ki",
    label: "Text einordnen",
    description: "Die KI ordnet einen Text einer Kategorie zu und fasst das Anliegen zusammen.",
    icon: "spark",
    effect: "read",
    allowed: ALL,
    fields: [
      {
        key: "text",
        label: "Welcher Text?",
        type: "data",
        required: true,
        missing: "Welcher Text soll eingeordnet werden? Bitte einen Wert wählen.",
        help: "Meist der Text der eingegangenen Mail.",
      },
      {
        key: "kategorien",
        label: "Mögliche Kategorien",
        type: "text",
        required: true,
        missing: "Nennen Sie mindestens zwei Kategorien.",
        placeholder: "Angebot, Frage, Spam",
        help: "Durch Komma getrennt. Die KI wählt genau eine davon.",
      },
      {
        key: "anweisung",
        label: "Zusätzliche Anweisung an die KI",
        type: "textarea",
        help: "Optional, zum Beispiel: „Werbung gilt als Spam.“",
        section: "Optionen",
      },
    ],
    outputs: [
      { key: "kategorie", label: "Kategorie", sample: "Angebot" },
      { key: "anliegen", label: "Anliegen in einem Satz", sample: "Angebot für einen Wartungsvertrag, 3 Anlagen" },
    ],
    summary: (c) => short(c.kategorien) || "Kategorien festlegen",
    next: ["entscheidung", "entwerfen", "wissen"],
  },
  {
    kind: "entwerfen",
    group: "ki",
    label: "Text entwerfen",
    description: "Die KI schreibt einen Entwurf, zum Beispiel eine Antwort. Ein Mensch prüft ihn danach.",
    icon: "spark",
    effect: "read",
    allowed: ALL,
    fields: [
      {
        key: "auftrag",
        label: "Was soll entstehen?",
        type: "textarea",
        required: true,
        missing: "Beschreiben Sie, welchen Text die KI schreiben soll.",
        placeholder: "Schreibe eine freundliche Antwort auf die Anfrage.",
        help: "In ganzen Sätzen, wie für eine neue Kollegin.",
      },
      {
        key: "grundlage",
        label: "Worauf soll sie sich stützen?",
        type: "data",
        help: "Zum Beispiel die Fundstelle aus „Wissen nachschlagen“.",
      },
      { key: "ton", label: "Ton", type: "select", options: ["Freundlich, Sie-Form", "Knapp und sachlich", "Du-Form"], help: "" },
    ],
    outputs: [{ key: "entwurf", label: "Entwurf", sample: "Sehr geehrter Herr Müller, vielen Dank für Ihre Anfrage …" }],
    summary: (c) => short(c.auftrag) || "Auftrag beschreiben",
    next: ["freigabe", "mail-senden"],
  },
  {
    kind: "wissen",
    group: "ki",
    label: "Wissen nachschlagen",
    description: "Fragt die Wissenslandkarte, wo die Antwort steht, und sucht dort. Mit den Rechten der Person, die den Ablauf startet.",
    icon: "book",
    effect: "read",
    allowed: ALL,
    container: "outcome",
    fields: [
      {
        key: "frage",
        label: "Wonach suchen?",
        type: "data",
        required: true,
        missing: "Wonach soll gesucht werden? Bitte einen Wert wählen.",
        help: "Meist das Anliegen aus „Text einordnen“.",
      },
      {
        key: "thema",
        label: "Thema",
        type: "select",
        options: KNOWLEDGE_TOPICS,
        required: true,
        missing: "In welchem Thema soll gesucht werden?",
        help: "Themen der Wissenslandkarte, die Sie sehen dürfen. Die Liste wird mit Ihrer Anmeldung geladen, wenn Sie sie öffnen.",
      },
      {
        key: "quellen",
        label: "Erlaubte Quellen",
        type: "roles",
        options: KNOWLEDGE_SOURCES,
        required: true,
        missing: "Welche Quellen darf der Ablauf durchsuchen?",
        help: "Nur diese Quellen werden durchsucht. Eine neue Quelle ist eine Änderung und braucht eine neue Freigabe.",
      },
    ],
    outputs: [
      { key: "fundstelle", label: "Fundstelle", sample: "Wiki › Preise › Wartungsverträge 2026" },
      { key: "auszug", label: "Auszug", sample: "Wartung je Anlage 480 € pro Jahr, ab 3 Anlagen 10 % Nachlass." },
      { key: "gefunden", label: "Etwas gefunden?", sample: "ja" },
    ],
    summary: (c) => String(c.thema ?? "Thema wählen"),
    next: ["entwerfen"],
  },

  // --- Systems ------------------------------------------------------------
  {
    kind: "mail-senden",
    group: "systeme",
    label: "Mail senden",
    description: "Verschickt eine Mail aus einem freigegebenen Postfach.",
    icon: "send",
    effect: "send",
    allowed: ALL,
    fields: [
      {
        key: "postfach",
        label: "Absender-Postfach",
        type: "connection",
        options: ["Vertrieb (vertrieb@beispiel.de)", "Personal (personal@beispiel.de)"],
        required: true,
        missing: "Aus welchem Postfach soll die Mail gehen?",
        help: "Sie sehen nur Postfächer, die Sie nutzen dürfen.",
      },
      {
        key: "an",
        label: "An",
        type: "data",
        required: true,
        missing: "An wen soll die Mail gehen? Bitte einen Empfänger wählen.",
        help: "Zum Beispiel der Absender der eingegangenen Mail.",
      },
      { key: "betreff", label: "Betreff", type: "template", help: "Werte lassen sich einfügen." },
      {
        key: "text",
        label: "Text",
        type: "template",
        required: true,
        missing: "Die Mail hat noch keinen Text.",
        help: "Meist der freigegebene Text aus „Freigabe einholen“.",
      },
    ],
    outputs: [{ key: "gesendet", label: "Gesendet am", sample: "17.11.2026, 10:05" }],
    testNote: "Im Testlauf wird nichts versendet. Sie sehen, was verschickt würde.",
    summary: (c) => short(c.postfach) || "Postfach wählen",
    next: ["crm-notiz", "benachrichtigen"],
  },
  {
    kind: "mail-verschieben",
    group: "systeme",
    label: "Mail verschieben",
    description: "Legt eine Mail in einen anderen Ordner, zum Beispiel in den Spam-Ordner.",
    icon: "folder",
    effect: "write",
    allowed: ALL,
    fields: [
      {
        key: "ordner",
        label: "Zielordner",
        type: "select",
        options: ["Spam", "Erledigt", "Archiv"],
        required: true,
        missing: "In welchen Ordner soll die Mail?",
        help: "",
      },
    ],
    outputs: [],
    testNote: "Im Testlauf wird nichts verschoben.",
    summary: (c) => (c.ordner ? `nach „${String(c.ordner)}“` : "Ordner wählen"),
  },
  {
    kind: "crm-notiz",
    group: "systeme",
    label: "Notiz im CRM anlegen",
    description: "Hält am Kontakt im CRM fest, was passiert ist.",
    icon: "note",
    effect: "write",
    allowed: ALL,
    fields: [
      {
        key: "kontakt",
        label: "Kontakt",
        type: "data",
        required: true,
        missing: "Zu welchem Kontakt gehört die Notiz?",
        help: "Meist die Mailadresse des Absenders.",
      },
      { key: "text", label: "Notiz", type: "template", required: true, missing: "Die Notiz ist leer.", help: "" },
    ],
    outputs: [],
    testNote: "Im Testlauf wird nichts ins CRM geschrieben.",
    summary: (c) => short(c.text) || "Notiz",
  },
  {
    kind: "datei-verschieben",
    group: "systeme",
    label: "Datei verschieben",
    description: "Verschiebt eine Datei in einen anderen Ordner der Ablage.",
    icon: "folder",
    effect: "write",
    allowed: ALL,
    fields: [
      { key: "datei", label: "Welche Datei?", type: "data", required: true, missing: "Welche Datei soll verschoben werden?", help: "" },
      { key: "ziel", label: "Zielordner", type: "text", required: true, missing: "Wohin soll die Datei?", help: "" },
    ],
    outputs: [],
    testNote: "Im Testlauf wird nichts verschoben.",
  },
  {
    kind: "konto-anlegen",
    group: "systeme",
    label: "Benutzerkonto anlegen",
    description: "Legt im Verzeichnis ein Konto für eine neue Person an.",
    icon: "user",
    effect: "write",
    allowed: ["pruefung", "admin"],
    hiddenReason: "brauchen das Nutzungsrecht für „Verzeichnis“",
    fields: [
      { key: "name", label: "Name", type: "data", required: true, missing: "Für wen soll das Konto angelegt werden?", help: "" },
      { key: "abteilung", label: "Abteilung", type: "data", help: "" },
    ],
    outputs: [{ key: "konto", label: "Kontoname", sample: "j.neumann" }],
    testNote: "Im Testlauf wird kein Konto angelegt.",
  },
  {
    kind: "datensatz",
    group: "systeme",
    label: "Datensatz in Datenbank schreiben",
    description: "Schreibt eine Zeile in eine freigegebene Datenbanktabelle.",
    icon: "db",
    effect: "write",
    allowed: ["admin"],
    hiddenReason: "brauchen das Nutzungsrecht für eine Datenbank",
    fields: [
      { key: "tabelle", label: "Tabelle", type: "select", options: ["bestellungen", "kontakte"], required: true, missing: "In welche Tabelle?", help: "" },
    ],
    outputs: [],
    testNote: "Im Testlauf wird nichts geschrieben.",
  },

  // --- Control ------------------------------------------------------------
  {
    kind: "entscheidung",
    group: "ablauf",
    label: "Wenn … dann …",
    description: "Verzweigt: je nach Wert geht es auf einem anderen Weg weiter.",
    icon: "branch",
    container: "decision",
    effect: "none",
    allowed: ALL,
    fields: [],
    outputs: [],
    summary: () => "",
  },
  {
    kind: "gleichzeitig",
    group: "ablauf",
    label: "Gleichzeitig erledigen",
    description: "Mehrere Dinge laufen parallel; es geht weiter, wenn alle fertig sind.",
    icon: "parallel",
    container: "parallel",
    effect: "none",
    allowed: ALL,
    fields: [],
    outputs: [],
    summary: () => "alle Stränge müssen fertig sein",
  },
  {
    kind: "fuer-jedes",
    group: "ablauf",
    label: "Für jedes Element",
    description: "Wiederholt die enthaltenen Schritte für jedes Element einer Liste.",
    icon: "loop",
    container: "loop",
    effect: "none",
    allowed: ALL,
    fields: [
      { key: "liste", label: "Welche Liste?", type: "data", required: true, missing: "Für welche Liste soll wiederholt werden?", help: "" },
    ],
    outputs: [{ key: "element", label: "Aktuelles Element", sample: "Anlage 1" }],
  },
  {
    kind: "absichern",
    group: "ablauf",
    label: "Bei Fehler absichern",
    description: "Wenn ein Schritt scheitert, passiert etwas Festgelegtes, zum Beispiel eine Benachrichtigung.",
    icon: "shield",
    container: "try",
    effect: "none",
    allowed: ALL,
    fields: [],
    outputs: [],
  },
  {
    kind: "warten",
    group: "ablauf",
    label: "Warten",
    description: "Wartet bis zu einem Termin oder eine bestimmte Zeit.",
    icon: "pause",
    effect: "none",
    allowed: ALL,
    fields: [
      {
        key: "bis",
        label: "Worauf warten?",
        type: "select",
        options: ["Bis zu einem Datum aus den Daten", "Eine feste Dauer"],
        help: "",
      },
      { key: "datum", label: "Datum", type: "data", help: "Zum Beispiel der erste Arbeitstag aus dem Formular." },
    ],
    outputs: [],
    testNote: "Im Testlauf wird nicht gewartet: die Uhr springt vor.",
    summary: (c) => (c.datum ? "bis zum Datum aus den Daten" : String(c.bis ?? "")),
  },
  {
    kind: "ende",
    group: "ablauf",
    label: "Ablauf beenden",
    description: "Beendet den Ablauf an dieser Stelle.",
    icon: "stop",
    effect: "none",
    allowed: ALL,
    fields: [
      {
        key: "ergebnis",
        label: "Ergebnis",
        type: "select",
        options: ["erfolgreich", "übersprungen", "abgebrochen"],
        help: "So erscheint der Lauf in der Übersicht.",
      },
    ],
    outputs: [],
    summary: (c) => String(c.ergebnis ?? "erfolgreich"),
  },
];

export const BLOCK: Record<string, BlockType> = Object.fromEntries(BLOCKS.map((b) => [b.kind, b]));

export const blockOf = (kind: string): BlockType => {
  const b = BLOCK[kind];
  if (!b) throw new Error(`unknown block ${kind}`);
  return b;
};

export const slug = (s: string): string =>
  s
    .toLowerCase()
    .replace(/ä/g, "ae")
    .replace(/ö/g, "oe")
    .replace(/ü/g, "ue")
    .replace(/ß/g, "ss")
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "");

/** Outputs of a step; form blocks add one output per form field. */
export const outputsOf = (kind: string, config: Config) => {
  const b = blockOf(kind);
  const fields = (config.felder as FormFieldDef[] | undefined) ?? [];
  const fromForm = fields
    .filter((f) => f.label.trim())
    .map((f) => ({ key: slug(f.label), label: f.label, sample: sampleFor(f) }));
  return [...fromForm, ...b.outputs];
};

const sampleFor = (f: FormFieldDef): string => {
  switch (f.kind) {
    case "Zahl":
      return "1.250";
    case "Datum":
      return "01.12.2026";
    case "Datei":
      return "angebot.pdf";
    case "Auswahl":
      return "Option A";
    default:
      return `Beispiel: ${f.label}`;
  }
};

export const ROLE_CHOICES = [
  "Alle Mitarbeitenden",
  "Vertriebsinnendienst",
  "Vertriebsleitung",
  "Einkauf",
  "Einkaufsleitung",
  "Personalabteilung",
  "IT-Service",
  "Facility",
  "Teamleitung der neuen Person",
  "Teamleitung der antragstellenden Person",
  "Person, die den Ablauf gestartet hat",
  "Person, die den Ablauf verantwortet",
];
