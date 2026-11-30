// Context of a task: where it comes from, what happened before, which sources
// the run used, earlier cases of the same kind and what each decision does.
// Mock data; in the product it comes from the run journal and the release
// record, filtered by what the person may see (redacted view, ADR 0060).

export interface ContextEvent {
  at: string;
  label: string;
  who: string;
  text?: string;
  state: "ok" | "wartet" | "fehler" | "jetzt";
}

export interface TaskContext {
  origin: { kind: "mail" | "form" | "release" | "escalation"; text: string; at: string; link?: { label: string; href: string } };
  flow: { name: string; href: string; version: string; run?: { id: string; href: string } };
  before: ContextEvent[];
  sources?: { label: string; detail: string }[];
  earlier?: { label: string; href: string }[];
  next: { yes: string; no?: string };
}

export const TASK_CONTEXT: Record<string, TaskContext> = {
  a1: {
    origin: {
      kind: "mail",
      text: "Mail von m.mueller@kunde.example an vertrieb@beispiel.de: „Anfrage Angebot Wartungsvertrag“",
      at: "17.11.2026, 09:11",
      link: { label: "Mail im Lauf ansehen", href: "#/laeufe/L-20481" },
    },
    flow: { name: "Posteingang Vertrieb: Antwort mit Freigabe", href: "#/editor/r1", version: "Version 3, aktiv seit 03.11.2026", run: { id: "L-20481", href: "#/laeufe/L-20481" } },
    before: [
      { at: "09:12", label: "Anfrage eingeordnet", who: "Dienstkonto „Vertrieb Posteingang“", text: "Kategorie „Angebot“, 3 Anlagen, Kunde Müller GmbH", state: "ok" },
      { at: "09:12", label: "Spam geprüft", who: "Dienstkonto „Vertrieb Posteingang“", text: "kein Spam", state: "ok" },
      { at: "09:13", label: "Unterlagen gesucht", who: "Dienstkonto „Vertrieb Posteingang“", text: "1 Fundstelle über die Wissenslandkarte", state: "ok" },
      { at: "09:13", label: "Antwort entworfen", who: "Sprachmodell (interne Route)", text: "Entwurf unten, Sie können ihn ändern", state: "ok" },
      { at: "09:13", label: "Aufgabe an Sie", who: "Gruppe Vertriebsinnendienst", text: "Frist 18.11., 09:13", state: "jetzt" },
    ],
    sources: [{ label: "Wiki › Preise › Wartungsverträge 2026", detail: "Stand 02.11.2026 · Quelle für Preis und Nachlass im Entwurf" }],
    earlier: [
      { label: "L-19870 · 12.10. · Angebot an Müller GmbH, beantwortet von Ulla Beispiel", href: "#/laeufe" },
      { label: "L-19412 · 03.09. · Rückfrage Rechnung, beantwortet von Max Neu", href: "#/laeufe" },
    ],
    next: {
      yes: "Die Antwort geht genau so aus dem Postfach vertrieb@beispiel.de an Herrn Müller. Die Mail wird im Ordner „Beantwortet“ abgelegt.",
      no: "Es geht keine Antwort hinaus. Die Mail bleibt im Posteingang und bekommt die Markierung „Bitte selbst beantworten“.",
    },
  },
  a2: {
    origin: {
      kind: "form",
      text: "Formular „Antrag auf Anschaffung“ von Max Neu (Vertrieb), mit Angebot.pdf",
      at: "17.11.2026, 10:05",
      link: { label: "Formular ansehen", href: "#/formular/anschaffung" },
    },
    flow: { name: "Antrag auf Anschaffung", href: "#/editor/r4", version: "Version 1", run: { id: "L-20492", href: "#/laeufe" } },
    before: [
      { at: "17.11., 10:05", label: "Antrag abgeschickt", who: "Max Neu", text: "Monitor 27 Zoll, 340 €", state: "ok" },
      { at: "17.11., 10:05", label: "Betrag geprüft", who: "Ablauf", text: "unter 500 €: Abteilungsleitung und Einkauf entscheiden", state: "ok" },
      { at: "17.11., 14:20", label: "Abteilungsleitung hat zugestimmt", who: "Klaus Weber", text: "„Passt, Budget ist da.“", state: "ok" },
      { at: "jetzt", label: "Einkaufsleitung entscheidet", who: "Petra Lang, vertreten durch Sie", state: "jetzt" },
    ],
    earlier: [{ label: "Max Neu: 1 früherer Antrag (Headset, 89 €, 06.11., genehmigt)", href: "#/laeufe" }],
    next: {
      yes: "Die Bestellung geht an den Einkauf. Max Neu bekommt eine Mail, dass der Antrag genehmigt ist.",
      no: "Max Neu bekommt Ihre Begründung. Der Antrag ist damit beendet.",
    },
  },
  a3: {
    origin: { kind: "form", text: "Ihr Formular „Antrag auf Anschaffung“: Laptop, 1.250 €", at: "16.11.2026, 11:30", link: { label: "Lauf ansehen", href: "#/laeufe/L-20450" } },
    flow: { name: "Antrag auf Anschaffung", href: "#/editor/r4", version: "Version 1", run: { id: "L-20450", href: "#/laeufe/L-20450" } },
    before: [
      { at: "16.11., 11:30", label: "Antrag abgeschickt", who: "Sie", state: "ok" },
      { at: "16.11., 11:30", label: "Schritt „Leitungen entscheiden“ gestartet", who: "mit Ihren Rechten", text: "Dieser Schritt darf nur mit Ihrer Anmeldung laufen.", state: "ok" },
      { at: "17.11., 11:30", label: "Ihre Anmeldung ist abgelaufen", who: "papaia-Anmeldung", text: "Der Lauf wartet, bis Sie sich neu anmelden.", state: "wartet" },
    ],
    next: { yes: "Nach der Anmeldung läuft der Antrag von selbst weiter. Sie müssen nichts erneut eingeben." },
  },
  a4: {
    origin: { kind: "release", text: "Zur Freigabe eingereicht von Ulla Beispiel", at: "17.11.2026, 15:40" },
    flow: { name: "Antrag auf Anschaffung", href: "#/pruefen/r4", version: "Version 1 (neu)" },
    before: [
      { at: "12.11.", label: "Entwurf aus der Vorlage „Anschaffung“", who: "Ulla Beispiel", state: "ok" },
      { at: "14.11.", label: "4 Testläufe mit Beispieldaten", who: "Ulla Beispiel", text: "alle erfolgreich", state: "ok" },
      { at: "17.11.", label: "Eingereicht, Risikostufe T", who: "Ulla Beispiel", text: "„Bitte bis Monatsende, Einkauf wartet.“", state: "ok" },
      { at: "jetzt", label: "Fachliche Prüfung", who: "Sie", state: "jetzt" },
    ],
    next: { yes: "Der Ablauf wird aktiv. Das Formular erscheint unter „Formulare“ und in papaia Studio.", no: "Der Entwurf geht mit Ihrer Begründung an Ulla Beispiel zurück." },
  },
  a6: {
    origin: { kind: "release", text: "Zur Freigabe eingereicht von Ulla Beispiel", at: "12.11.2026, 09:02" },
    flow: { name: "Onboarding neuer Mitarbeitender", href: "#/pruefen/r7", version: "Version 1 (neu)" },
    before: [
      { at: "12.11.", label: "Eingereicht, Risikostufe H", who: "Ulla Beispiel", text: "verarbeitet Personaldaten", state: "ok" },
      { at: "13.11.", label: "Fachliche Prüfung erteilt", who: "Rita Prüfer", state: "ok" },
      { at: "15.11.", label: "Erinnerung verschickt", who: "Ablauf", state: "wartet" },
      { at: "jetzt", label: "Prüfung durch die Datenverantwortung", who: "Sie", state: "jetzt" },
    ],
    next: { yes: "Der Ablauf wird aktiv.", no: "Der Entwurf geht mit Ihrer Begründung an Ulla Beispiel zurück." },
  },
  a5: {
    origin: { kind: "escalation", text: "Automatische Eskalation: Freigabe hängt länger als 3 Arbeitstage", at: "17.11.2026, 08:00" },
    flow: { name: "Onboarding neuer Mitarbeitender", href: "#/pruefen/r7", version: "Version 1 (neu)" },
    before: [
      { at: "12.11.", label: "Eingereicht", who: "Ulla Beispiel", state: "ok" },
      { at: "13.11.", label: "Fachliche Prüfung erteilt", who: "Rita Prüfer", state: "ok" },
      { at: "15.11.", label: "Erinnerung an die Datenverantwortung", who: "Ablauf", state: "wartet" },
      { at: "17.11.", label: "An die Administration eskaliert", who: "Ablauf", state: "jetzt" },
    ],
    next: { yes: "Die Vertretung kann den Platz übernehmen; sie muss selbst die Rolle Datenverantwortung haben." },
  },
};
