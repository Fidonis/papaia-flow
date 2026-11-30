// Mock data: three people with different roles, the reference workflows R1,
// R4 and R7, sample events for test runs, runs and tasks. Names, addresses
// and contents are invented.

import type { Role, RoleId, Run, SampleEvent, Task, Workflow } from "./types";

export const ROLES: Role[] = [
  {
    id: "sachbearbeitung",
    person: "Ulla Beispiel",
    label: "Sachbearbeitung Vertrieb",
    description: "Baut eigene Abläufe im Ordner Vertrieb, nutzt die Postfächer des Vertriebs.",
    expert: false,
  },
  {
    id: "pruefung",
    person: "Rita Prüfer",
    label: "Fachliche Prüfung",
    description: "Prüft und gibt Abläufe anderer frei, darf zusätzlich das Verzeichnis nutzen.",
    expert: true,
  },
  {
    id: "datenverantwortung",
    person: "Dora Daten",
    label: "Datenverantwortung",
    description: "Ist für die Daten im Ordner Personal und Vertrieb benannt; prüft, ob Abläufe sie so verwenden dürfen.",
    expert: true,
  },
  {
    id: "admin",
    person: "Adam Admin",
    label: "Administration",
    description: "Richtet Verbindungen ein und betreibt Flow; sieht Inhalte von Läufen nicht.",
    expert: true,
  },
];

export const roleById = (id: RoleId) => ROLES.find((r) => r.id === id) ?? ROLES[0]!;

export const R1: Workflow = {
  id: "r1",
  name: "Posteingang Vertrieb: Antwort mit Freigabe",
  folder: "Vertrieb",
  description: "Eingehende Anfragen einordnen, Antwort entwerfen, nach Freigabe versenden.",
  status: "aktiv",
  dataClass: "personenbezogen",
  version: 3,
  owner: "Ulla Beispiel",
  lastChange: "12.11.2026",
  trigger: {
    id: "t",
    kind: "mail-eingang",
    config: { postfach: "Vertrieb (vertrieb@beispiel.de)", ordner: "Posteingang", ohne_auto: true, ohne_newsletter: true },
  },
  steps: [
    {
      id: "einordnen",
      kind: "einordnen",
      title: "Anfrage einordnen",
      config: { text: { ref: "t.text" }, kategorien: "Angebot, Frage, Spam" },
    },
    {
      id: "spam",
      kind: "entscheidung",
      title: "Ist es Spam?",
      config: {},
      branches: [
        {
          id: "spam-ja",
          label: "Spam",
          condition: { left: { ref: "einordnen.kategorie" }, op: "ist", right: "Spam" },
          steps: [
            { id: "verschieben", kind: "mail-verschieben", title: "In Spam verschieben", config: { ordner: "Spam" } },
            { id: "stopp", kind: "ende", config: { ergebnis: "übersprungen" } },
          ],
        },
        { id: "spam-nein", label: "Sonst", otherwise: true, steps: [] },
      ],
    },
    {
      id: "wissen",
      kind: "wissen",
      title: "Passende Unterlagen suchen",
      config: { frage: { ref: "einordnen.anliegen" }, thema: "Vertrieb › Preise und Verträge", quellen: ["Wiki › Preise", "Dokumente › Verträge"] },
      branches: [
        { id: "w-gefunden", label: "Gefunden", code: "found", steps: [] },
        { id: "w-nichts", label: "Nichts gefunden", code: "no_match", steps: [] },
        { id: "w-karte", label: "Nicht in der Karte", code: "no_match_unmapped", steps: [] },
      ],
    },
    {
      id: "entwurf",
      kind: "entwerfen",
      title: "Antwort entwerfen",
      config: {
        auftrag: "Schreibe eine freundliche Antwort auf die Anfrage. Nutze nur die gefundenen Unterlagen.",
        grundlage: { ref: "wissen.auszug" },
        ton: "Freundlich, Sie-Form",
      },
    },
    {
      id: "freigabe",
      kind: "freigabe",
      title: "Antwort freigeben",
      config: {
        titel: "Antwort an {{t.absender}} freigeben",
        wer: ["Vertriebsinnendienst"],
        quorum: "Eine Person",
        inhalt: "{{entwurf.entwurf}}",
        frist: "1 Arbeitstag",
        eskalation: "Erinnern, dann Leitung hinzunehmen",
      },
    },
    {
      id: "ergebnis",
      kind: "entscheidung",
      title: "Freigegeben?",
      config: {},
      branches: [
        {
          id: "ok",
          label: "freigegeben",
          condition: { left: { ref: "freigabe.entscheidung" }, op: "ist", right: "freigegeben" },
          steps: [
            {
              id: "senden",
              kind: "mail-senden",
              title: "Antwort senden",
              config: {
                postfach: "Vertrieb (vertrieb@beispiel.de)",
                an: { ref: "t.absender" },
                betreff: "Re: {{t.betreff}}",
                text: "{{freigabe.inhalt}}",
              },
            },
            {
              id: "crm",
              kind: "crm-notiz",
              title: "Im CRM vermerken",
              config: { kontakt: { ref: "t.absender" }, text: "Anfrage „{{t.betreff}}“ beantwortet." },
            },
          ],
        },
        {
          id: "abgelehnt",
          label: "Sonst",
          otherwise: true,
          steps: [
            {
              id: "info",
              kind: "benachrichtigen",
              title: "Leitung informieren",
              config: { an: ["Vertriebsleitung"], text: "Die Antwort an {{t.absender}} wurde nicht freigegeben." },
            },
          ],
        },
      ],
    },
  ],
};

export const R4: Workflow = {
  id: "r4",
  name: "Antrag auf Anschaffung",
  folder: "Einkauf",
  description: "Formular, Freigabe durch zwei von drei Leitungen, Benachrichtigung.",
  status: "pruefung",
  dataClass: "intern",
  version: 1,
  owner: "Ulla Beispiel",
  lastChange: "16.11.2026",
  trigger: {
    id: "t",
    kind: "formular-ausloeser",
    config: {
      titel: "Antrag auf Anschaffung",
      wer: ["Alle Mitarbeitenden"],
      felder: [
        { label: "Was", kind: "Text", required: true },
        { label: "Betrag in Euro", kind: "Zahl", required: true },
        { label: "Begründung", kind: "Langer Text", required: false },
        { label: "Angebot", kind: "Datei", required: false },
      ],
    },
  },
  steps: [
    {
      id: "freigabe",
      kind: "freigabe",
      title: "Leitungen entscheiden",
      config: {
        titel: "Anschaffung: {{t.was}} für {{t.betrag-in-euro}} €",
        wer: ["Einkaufsleitung"],
        quorum: "2 von 3",
        frist: "3 Arbeitstage",
        eskalation: "Erinnern, dann Leitung hinzunehmen",
      },
    },
    {
      id: "ergebnis",
      kind: "entscheidung",
      title: "Genehmigt?",
      config: {},
      branches: [
        {
          id: "ja",
          label: "freigegeben",
          condition: { left: { ref: "freigabe.entscheidung" }, op: "ist", right: "freigegeben" },
          steps: [
            {
              id: "info-ja",
              kind: "benachrichtigen",
              title: "Antragsteller informieren",
              config: { an: ["Person, die den Ablauf gestartet hat"], text: "Ihr Antrag „{{t.was}}“ ist genehmigt." },
            },
            {
              id: "bestellen",
              kind: "aufgabe",
              title: "Bestellung auslösen",
              config: { titel: "Bestellung auslösen: {{t.was}}", wer: ["Einkauf"], frist: "3 Arbeitstage" },
            },
          ],
        },
        {
          id: "nein",
          label: "Sonst",
          otherwise: true,
          steps: [
            {
              id: "info-nein",
              kind: "benachrichtigen",
              title: "Ablehnung mitteilen",
              config: { an: ["Person, die den Ablauf gestartet hat"], text: "Ihr Antrag „{{t.was}}“ wurde abgelehnt." },
            },
          ],
        },
      ],
    },
  ],
};

export const R7: Workflow = {
  id: "r7",
  name: "Onboarding neuer Mitarbeitender",
  folder: "Personal",
  description: "IT, Arbeitsplatz und Einarbeitung gleichzeitig anstoßen, am ersten Tag begrüßen.",
  status: "entwurf",
  dataClass: "Beschäftigtendaten",
  version: 2,
  owner: "Ulla Beispiel",
  lastChange: "17.11.2026",
  trigger: {
    id: "t",
    kind: "formular-ausloeser",
    config: {
      titel: "Neue Mitarbeiterin / neuer Mitarbeiter",
      felder: [
        { label: "Name", kind: "Text", required: true },
        { label: "Abteilung", kind: "Auswahl", required: true },
        { label: "Erster Arbeitstag", kind: "Datum", required: true },
      ],
      wer: ["Personalabteilung"],
    },
  },
  steps: [
    {
      id: "sicher",
      kind: "absichern",
      title: "Vorbereitung absichern",
      config: {},
      branches: [
        {
          id: "versuch",
          label: "Versuchen",
          steps: [
            {
              id: "parallel",
              kind: "gleichzeitig",
              title: "Alles vorbereiten",
              config: {},
              branches: [
                {
                  id: "p-it",
                  label: "IT",
                  steps: [
                    {
                      id: "it",
                      kind: "aufgabe",
                      title: "Konto und Laptop",
                      config: {
                        titel: "Konto und Laptop für {{t.name}}",
                        wer: ["IT-Service"],
                        felder: [{ label: "Kontoname", kind: "Text", required: true }],
                        frist: "3 Arbeitstage",
                      },
                    },
                  ],
                },
                {
                  id: "p-platz",
                  label: "Arbeitsplatz",
                  steps: [
                    {
                      id: "platz",
                      kind: "aufgabe",
                      title: "Arbeitsplatz vorbereiten",
                      config: { titel: "Arbeitsplatz für {{t.name}} vorbereiten", frist: "1 Woche" },
                    },
                  ],
                },
                {
                  id: "p-team",
                  label: "Einarbeitung",
                  steps: [
                    {
                      id: "plan",
                      kind: "aufgabe",
                      title: "Einarbeitungsplan",
                      config: {
                        titel: "Einarbeitungsplan für {{t.name}}",
                        wer: ["Teamleitung der neuen Person"],
                        frist: "1 Woche",
                      },
                    },
                  ],
                },
              ],
            },
          ],
        },
        {
          id: "fehler",
          label: "Wenn es schiefgeht",
          steps: [
            {
              id: "melden",
              kind: "benachrichtigen",
              title: "Personalabteilung warnen",
              config: { an: ["Personalabteilung"], text: "Die Vorbereitung für {{t.name}} hängt. Bitte prüfen." },
            },
          ],
        },
      ],
    },
    {
      id: "warten",
      kind: "warten",
      title: "Bis zum ersten Arbeitstag",
      config: { bis: "Bis zu einem Datum aus den Daten", datum: { ref: "t.erster-arbeitstag" } },
    },
    {
      id: "willkommen",
      kind: "benachrichtigen",
      title: "Team begrüßt",
      config: { an: ["Teamleitung der neuen Person"], text: "Heute beginnt {{t.name}} (Konto {{it.kontoname}}). Bitte begrüßen." },
    },
  ],
};

export const RECHNUNG: Workflow = {
  id: "rechnung",
  name: "Rechnungseingang ablegen",
  folder: "Einkauf",
  description: "Neue Rechnungen aus dem Scanner prüfen lassen und ablegen.",
  status: "entwurf",
  dataClass: "intern",
  version: 0,
  owner: "",
  lastChange: "Vorlage",
  trigger: {
    id: "t",
    kind: "datei-neu",
    config: {
      ablage: "Dateiablage Verwaltung",
      ordner: "eingang",
      filter: { mode: "alle", rules: [{ id: "rf1", field: "name", op: "beginnt mit", values: ["rechnung"] }], except: [] },
    },
  },
  steps: [
    {
      id: "pruefen",
      kind: "aufgabe",
      title: "Rechnung sachlich prüfen",
      config: { titel: "Rechnung {{t.name}} prüfen", wer: ["Einkauf"], frist: "3 Arbeitstage" },
    },
    { id: "ablegen", kind: "datei-verschieben", title: "Ablegen", config: { datei: "{{t.pfad}}", ziel: "geprueft" } },
  ],
};

export const URLAUB: Workflow = {
  id: "urlaub",
  name: "Urlaubsantrag",
  folder: "Personal",
  description: "Antrag per Formular, Freigabe durch die Teamleitung, Bescheid an die Person.",
  status: "entwurf",
  dataClass: "personenbezogen",
  version: 0,
  owner: "",
  lastChange: "Vorlage",
  trigger: {
    id: "t",
    kind: "formular-ausloeser",
    config: {
      titel: "Urlaubsantrag",
      felder: [
        { label: "Von", kind: "Datum", required: true },
        { label: "Bis", kind: "Datum", required: true },
      ],
    },
  },
  steps: [
    {
      id: "ok",
      kind: "freigabe",
      title: "Teamleitung entscheidet",
      config: { titel: "Urlaub {{t.von}} bis {{t.bis}}", wer: ["Teamleitung der antragstellenden Person"], quorum: "Eine Person", frist: "3 Arbeitstage" },
    },
    {
      id: "info",
      kind: "benachrichtigen",
      title: "Bescheid geben",
      config: { an: ["Person, die den Ablauf gestartet hat"], text: "Ihr Urlaubsantrag wurde {{ok.entscheidung}}." },
    },
  ],
};

export const BERICHT: Workflow = {
  id: "bericht",
  name: "Wochenbericht Vertrieb",
  folder: "Vertrieb",
  description: "Jeden Montag die offenen Angebote zusammenfassen und an die Leitung schicken.",
  status: "entwurf",
  dataClass: "intern",
  version: 0,
  owner: "",
  lastChange: "Vorlage",
  trigger: { id: "t", kind: "zeitplan", config: { wiederholung: "Jeden Montag", uhrzeit: "07:00" } },
  steps: [
    { id: "suche", kind: "wissen", title: "Offene Angebote finden", config: { frage: "Offene Angebote der letzten Woche", thema: "Vertrieb › Preise und Verträge", quellen: ["Ablage › Vertrieb"] }, branches: [
      { id: "w-a", label: "Gefunden", code: "found", steps: [] },
      { id: "w-b", label: "Nichts gefunden", code: "no_match", steps: [] },
      { id: "w-c", label: "Nicht in der Karte", code: "no_match_unmapped", steps: [] },
    ] },
    { id: "text", kind: "entwerfen", title: "Bericht schreiben", config: { auftrag: "Fasse die offenen Angebote in fünf Punkten zusammen.", grundlage: "{{suche.auszug}}", ton: "Knapp und sachlich" } },
    { id: "info", kind: "benachrichtigen", title: "An die Leitung", config: { an: ["Vertriebsleitung"], text: "{{text.entwurf}}" } },
  ],
};

export const WORKFLOWS: Workflow[] = [R1, R4, R7];

export interface Template {
  id: string;
  workflow: Workflow;
  area: "Vertrieb" | "Einkauf" | "Personal" | "Verwaltung";
  minutes: number;
}

export const TEMPLATES: Template[] = [
  { id: "r1", workflow: R1, area: "Vertrieb", minutes: 15 },
  { id: "r4", workflow: R4, area: "Einkauf", minutes: 10 },
  { id: "r7", workflow: R7, area: "Personal", minutes: 20 },
  { id: "rechnung", workflow: RECHNUNG, area: "Einkauf", minutes: 5 },
  { id: "urlaub", workflow: URLAUB, area: "Personal", minutes: 5 },
  { id: "bericht", workflow: BERICHT, area: "Vertrieb", minutes: 5 },
];

/** Last run per step of the active flow (mock). */
export const HEALTH: Record<string, Record<string, { ok: boolean; text: string }>> = {
  r1: {
    t: { ok: true, text: "Letzter Lauf heute 09:12: in Ordnung" },
    einordnen: { ok: true, text: "Letzter Lauf heute 09:12: in Ordnung" },
    spam: { ok: true, text: "Letzter Lauf heute 09:12: in Ordnung" },
    wissen: { ok: false, text: "Gestern 1 Fehler: Wiki nicht erreichbar, beim 2. Versuch geklappt" },
    entwurf: { ok: true, text: "Letzter Lauf heute 09:12: in Ordnung" },
    freigabe: { ok: true, text: "Wartet auf Freigabe seit 09:13" },
  },
};

export const SAMPLES: Record<string, SampleEvent[]> = {
  r1: [
    {
      id: "angebot",
      mail: "m1",
      label: "Anfrage für ein Angebot",
      description: "Herr Müller bittet um ein Angebot für einen Wartungsvertrag.",
      values: { "einordnen.kategorie": "Angebot" },
    },
    {
      id: "spam",
      mail: "m2",
      label: "Werbemail",
      description: "Eine Werbung für Druckerpatronen.",
      values: {
        "t.absender": "angebote@druckerpatronen.example",
        "t.betreff": "Nur heute: 50 % auf Toner",
        "einordnen.kategorie": "Spam",
      },
    },
  ],
  r4: [
    {
      id: "laptop",
      label: "Laptop für 1.250 €",
      description: "Ulla beantragt einen Laptop für eine neue Kollegin.",
      values: { "t.was": "Laptop", "t.betrag-in-euro": "1.250" },
    },
  ],
  r7: [
    {
      id: "neu",
      label: "Jana Neumann, Vertrieb",
      description: "Erster Arbeitstag am 1. Dezember.",
      values: { "t.name": "Jana Neumann", "t.abteilung": "Vertrieb", "t.erster-arbeitstag": "01.12.2026" },
    },
  ],
};

export const GENERIC_SAMPLE: SampleEvent = {
  id: "beispiel",
  label: "Beispielereignis",
  description: "Beispielwerte aus der Beschreibung des Auslösers.",
  values: {},
};

const ID_SVC = "Dienstkonto „Posteingang Vertrieb“";

export const RUNS: Run[] = [
  {
    id: "L-20481",
    workflowId: "r1",
    workflowName: R1.name,
    state: "wartet auf Freigabe",
    started: "17.11.2026, 09:12",
    trigger: "Mail von m.mueller@kunde.example: „Anfrage Angebot Wartungsvertrag“",
    steps: [
      {
        stepId: "einordnen",
        label: "Anfrage einordnen",
        state: "erfolgreich",
        at: "09:12",
        identity: ID_SVC,
        data: [
          { label: "Kategorie", value: "Angebot" },
          { label: "Anliegen", value: "Angebot für einen Wartungsvertrag, 3 Anlagen, Kunde Müller GmbH", personal: true },
        ],
      },
      { stepId: "spam", label: "Ist es Spam?", state: "erfolgreich", at: "09:12", identity: ID_SVC, data: [{ label: "Weg", value: "Sonst" }] },
      {
        stepId: "wissen",
        label: "Passende Unterlagen suchen",
        state: "erfolgreich",
        at: "09:13",
        identity: ID_SVC,
        data: [{ label: "Fundstelle", value: "Wiki › Preise › Wartungsverträge 2026" }],
      },
      {
        stepId: "entwurf",
        label: "Antwort entwerfen",
        state: "erfolgreich",
        at: "09:13",
        identity: ID_SVC,
        data: [{ label: "Entwurf", value: "Sehr geehrter Herr Müller, vielen Dank für Ihre Anfrage …", personal: true }],
      },
      {
        stepId: "freigabe",
        label: "Antwort freigeben",
        state: "wartet",
        at: "09:13",
        identity: "Aufgabe an Vertriebsinnendienst",
        data: [{ label: "Frist", value: "18.11.2026, 09:13" }],
      },
    ],
  },
  {
    id: "L-20477",
    workflowId: "r1",
    workflowName: R1.name,
    state: "erfolgreich",
    started: "17.11.2026, 08:40",
    trigger: "Mail von angebote@druckerpatronen.example: „Nur heute: 50 % auf Toner“",
    steps: [
      {
        stepId: "einordnen",
        label: "Anfrage einordnen",
        state: "erfolgreich",
        at: "08:40",
        identity: ID_SVC,
        data: [{ label: "Kategorie", value: "Spam" }],
      },
      { stepId: "verschieben", label: "In Spam verschieben", state: "erfolgreich", at: "08:40", identity: ID_SVC, data: [] },
    ],
  },
  {
    id: "L-20466",
    workflowId: "r1",
    workflowName: R1.name,
    state: "fehlgeschlagen",
    started: "16.11.2026, 16:02",
    trigger: "Mail von s.schmidt@lieferant.example: „Rückfrage Lieferung“",
    steps: [
      {
        stepId: "einordnen",
        label: "Anfrage einordnen",
        state: "erfolgreich",
        at: "16:02",
        identity: ID_SVC,
        data: [{ label: "Kategorie", value: "Frage" }],
      },
      {
        stepId: "wissen",
        label: "Passende Unterlagen suchen",
        state: "fehlgeschlagen",
        at: "16:03",
        identity: ID_SVC,
        data: [{ label: "Fehler", value: "Das Wiki war 3 Mal nicht erreichbar. Flow versucht es nicht weiter." }],
      },
    ],
  },
  {
    id: "L-20450",
    workflowId: "r4",
    workflowName: R4.name,
    state: "braucht Anmeldung",
    started: "16.11.2026, 11:30",
    trigger: "Formular von Ulla Beispiel: „Laptop, 1.250 €“",
    steps: [
      {
        stepId: "freigabe",
        label: "Leitungen entscheiden",
        state: "wartet",
        at: "11:30",
        identity: "Ulla Beispiel (angemeldet)",
        data: [{ label: "Hinweis", value: "Die Anmeldung von Ulla Beispiel ist abgelaufen. Sie muss sich neu anmelden." }],
      },
    ],
  },
];

export const TASKS: Task[] = [
  {
    id: "a1",
    kind: "freigabe",
    title: "Antwort an m.mueller@kunde.example freigeben",
    detail: "Posteingang Vertrieb · Lauf L-20481",
    due: "heute, 16:00",
    roles: ["sachbearbeitung"],
    workflowId: "r1",
    draft:
      "Sehr geehrter Herr Müller,\n\nvielen Dank für Ihre Anfrage. Für drei Anlagen bieten wir Ihnen den Wartungsvertrag zu 1.296 € pro Jahr an (480 € je Anlage, 10 % Nachlass ab drei Anlagen).\n\nMit freundlichen Grüßen\nIhr Vertriebsteam",
  },
  {
    id: "a2",
    kind: "freigabe",
    title: "Anschaffung: Monitor für 340 € genehmigen",
    detail: "Antrag auf Anschaffung · Sie vertreten Petra Lang (Einkaufsleitung) bis 20.11.",
    due: "morgen",
    forPerson: "Petra Lang",
    roles: ["sachbearbeitung", "pruefung"],
    workflowId: "r4",
  },
  {
    id: "a3",
    kind: "anmeldung",
    title: "Bitte erneut anmelden, damit Ihr Antrag weiterläuft",
    detail: "Antrag auf Anschaffung · Lauf L-20450 wartet seit gestern 11:30",
    due: "bis 23.11.",
    roles: ["sachbearbeitung"],
    workflowId: "r4",
  },
  {
    id: "a4",
    kind: "release",
    title: "Prüfen: „Antrag auf Anschaffung“, Version 1",
    detail: "Eingereicht von Ulla Beispiel · Sie sind nicht Autorin",
    due: "20.11.",
    roles: ["pruefung"],
    workflowId: "r4",
  },
  {
    id: "a6",
    kind: "release",
    title: "Prüfen: „Onboarding neuer Mitarbeitender“, Version 1",
    detail: "Eingereicht von Ulla Beispiel · Sie sind nicht Autorin",
    due: "21.11.",
    roles: ["datenverantwortung"],
    workflowId: "r7",
  },
  {
    id: "a5",
    kind: "ueberfaellig",
    title: "Freigabe „Onboarding, Version 1“ hängt",
    detail: "Platz „Datenverantwortung“ seit 4 Arbeitstagen offen, keine Vertretung eingetragen",
    due: "seit 13.11.",
    overdue: true,
    roles: ["admin"],
    workflowId: "r7",
  },
];
