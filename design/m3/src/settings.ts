// Option sections every step or trigger has in addition to its own fields
// ("Weitere Einstellungen"): behaviour on errors, time limit, when a trigger
// may start, duplicates, volume limits. Each has a default that makes the
// step valid as dropped; a step shows a badge when one differs from it.

import { blockOf } from "./catalogue";
import { validTime } from "./rules";
import type { BlockType, Config, ConfigValue, Field, Step, Workflow } from "./types";

const RESPONSIBLE = "Person, die den Ablauf verantwortet";

const ERROR_FIELDS: Field[] = [
  {
    key: "x_fehler",
    label: "Wenn der Schritt scheitert",
    type: "select",
    options: ["Erneut versuchen", "Anhalten", "Überspringen"],
    default: "Erneut versuchen",
    section: "Bei Fehler",
    help: "„Anhalten“ hält den Lauf an, bis jemand entscheidet. „Überspringen“ macht ohne das Ergebnis weiter.",
  },
  {
    key: "x_versuche",
    label: "Wie oft versuchen?",
    type: "number",
    default: 3,
    min: 1,
    max: 10,
    section: "Bei Fehler",
    help: "Zwischen 1 und 10 (Obergrenze der Administration). Danach wird angehalten und Bescheid gegeben.",
  },
  {
    key: "x_fehlerart",
    label: "Wiederholen bei",
    type: "select",
    options: ["Nur vorübergehenden Fehlern", "Jedem Fehler"],
    default: "Nur vorübergehenden Fehlern",
    section: "Bei Fehler",
    help: "Vorübergehend: Zeitüberschreitung, Zielsystem nicht erreichbar oder überlastet. Ein abgelehnter Zugriff oder falsche Angaben werden nicht wiederholt, weil es beim zweiten Mal genauso scheitert.",
  },
  {
    key: "x_abstand",
    label: "Abstand zwischen den Versuchen",
    type: "select",
    options: ["1 Min.", "5 Min.", "30 Min."],
    default: "5 Min.",
    section: "Bei Fehler",
    help: "Der Abstand wächst mit jedem Versuch etwas, damit ein überlastetes System sich erholen kann.",
  },
  {
    key: "x_wachsend",
    label: "Abstand wachsen lassen",
    type: "toggle",
    default: true,
    section: "Bei Fehler",
    help: "Empfohlen: 5, 10, 20 Minuten … statt immer gleich. Schont das andere System.",
  },
  {
    key: "x_melden",
    label: "Wer bekommt Bescheid?",
    type: "roles",
    default: [RESPONSIBLE],
    section: "Bei Fehler",
    help: "Bekommt eine Aufgabe mit dem Fehler in Klartext und kann den Lauf fortsetzen.",
  },
  {
    key: "x_nacharbeit",
    label: "Wenn alle Versuche scheitern",
    type: "select",
    options: ["In die Liste „Zur Nacharbeit“", "Lauf beenden und melden"],
    default: "In die Liste „Zur Nacharbeit“",
    section: "Bei Fehler",
    help: "„Zur Nacharbeit“: Der Lauf wartet mit allen Daten; die zuständige Person startet den Schritt von Hand erneut oder beendet den Lauf. Nichts geht verloren.",
  },
];

const TIME_FIELDS: Field[] = [
  {
    key: "x_zeitlimit",
    label: "Höchstens so lange",
    type: "select",
    options: ["1 Minute", "5 Minuten", "30 Minuten", "1 Stunde", "1 Tag"],
    default: "5 Minuten",
    section: "Zeitlimit",
    help: "Dauert der Schritt länger, gilt er als gescheitert; dann greift „Bei Fehler“.",
  },
];

const CONDITION_FIELDS: Field[] = [
  {
    key: "x_nur_wenn",
    label: "Ausführen",
    type: "select",
    options: ["Immer", "Nur wenn ein Wert passt"],
    default: "Immer",
    section: "Nur ausführen, wenn …",
    help: "Für kleine Ausnahmen ohne eigenen Weg. Für echte Verzweigungen besser „Wenn … dann …“.",
  },
  { key: "x_nur_wenn_wert", label: "Wert", type: "data", section: "Nur ausführen, wenn …", help: "Mit @ einen Wert aus einem früheren Schritt wählen." },
  { key: "x_nur_wenn_op", label: "Vergleich", type: "select", options: ["ist", "ist nicht", "enthält", "größer als", "kleiner als", "ist leer"], default: "ist", section: "Nur ausführen, wenn …", help: "" },
  { key: "x_nur_wenn_vgl", label: "mit", type: "text", section: "Nur ausführen, wenn …", help: "" },
];

const CONCURRENCY_FIELDS: Field[] = [
  {
    key: "x_gleichzeitig",
    label: "Höchstens gleichzeitig",
    type: "number",
    min: 1,
    max: 100,
    placeholder: "unbegrenzt",
    section: "Doppelte und Menge",
    help: "Wie viele Läufe dieses Ablaufs den Schritt zur selben Zeit ausführen dürfen. Zusätzlich gilt die Grenze je Zielsystem, die die Administration für alle Abläufe festlegt (CRM: 5 gleichzeitig).",
  },
  {
    key: "x_doppelt_schritt",
    label: "Bei Wiederholung",
    type: "select",
    options: ["Mit Schlüssel absichern (empfohlen)", "Doppelt ist unschädlich"],
    default: "Mit Schlüssel absichern (empfohlen)",
    section: "Doppelte und Menge",
    help: "Jeder Aufruf trägt einen Schlüssel aus Lauf und Schritt. Zielsysteme, die ihn kennen, führen eine Wiederholung nicht ein zweites Mal aus. Bleibt nach einer Zeitüberschreitung unklar, ob der Aufruf ankam, wiederholt Flow nicht blind: Der Lauf hält mit „Ergebnis unklar“ an und eine Person entscheidet. Ein „genau einmal“ kann bei fremden Systemen niemand garantieren.",
  },
  {
    key: "x_schluessel",
    label: "Schlüssel",
    type: "select",
    options: ["Lauf und Schritt", "Lauf, Schritt und Eintrag der Liste", "Wert aus dem Auslöser (z. B. Vorgangsnummer)"],
    default: "Lauf und Schritt",
    section: "Doppelte und Menge",
    help: "Woran das Zielsystem eine Wiederholung erkennt. Bei Listen ein Schlüssel je Eintrag.",
  },
];

const RESULT_FIELDS: Field[] = [
  {
    key: "x_ergebnis",
    label: "Ergebnis weitergeben",
    type: "select",
    options: ["Alles", "Nur ausgewählte Werte", "Nichts (nur Erfolg oder Fehler)"],
    default: "Alles",
    section: "Ergebnis",
    help: "Weniger weitergeben heißt weniger Daten in späteren Schritten und im Protokoll.",
  },
  { key: "x_ergebnis_name", label: "Ergebnis heißt in späteren Schritten", type: "text", placeholder: "wie der Schritt", section: "Ergebnis", help: "Ein sprechender Name hilft beim Wählen mit @." },
];

const DATA_FIELDS: Field[] = [
  {
    key: "x_protokoll",
    label: "Protokoll",
    type: "select",
    options: ["Normal", "Nur Fehler", "Ausführlich für 24 Stunden"],
    default: "Normal",
    section: "Protokoll und Daten",
    help: "„Ausführlich“ hilft bei der Fehlersuche und schaltet sich nach 24 Stunden selbst ab.",
  },
  {
    key: "x_datenklasse",
    label: "Datenklasse",
    type: "select",
    options: ["wie der Ablauf", "personenbezogen", "vertraulich"],
    default: "wie der Ablauf",
    section: "Protokoll und Daten",
    help: "Nur höher als der Ablauf möglich. Höher heißt: weniger Personen sehen Inhalte, strengere Freigabe.",
  },
];

const SLA_FIELDS: Field[] = [
  {
    key: "x_frist",
    label: "Erledigt sein soll es in",
    type: "select",
    options: ["keine Frist", "1 Stunde", "4 Stunden", "1 Arbeitstag", "3 Arbeitstage"],
    default: "keine Frist",
    section: "Frist und Eskalation",
    help: "Wird die Frist knapp, gibt es eine Erinnerung; ist sie vorbei, eine Eskalation.",
  },
  {
    key: "x_eskalation",
    label: "Eskalation an",
    type: "roles",
    default: [RESPONSIBLE],
    section: "Frist und Eskalation",
    help: "Bekommt eine Aufgabe, wenn die Frist vorbei ist. Vertretungen werden berücksichtigt.",
  },
];

const PERSON_FIELDS: Field[] = [
  {
    key: "x_erinnern",
    label: "Erinnern",
    type: "select",
    options: ["1 Arbeitstag vor der Frist", "Am Tag der Frist", "Nicht erinnern"],
    default: "1 Arbeitstag vor der Frist",
    section: "Erinnerung und Vertretung",
    help: "Per Aufgabe und, wenn eingestellt, per Mail.",
  },
  {
    key: "x_vertretung",
    label: "Vertretung darf entscheiden",
    type: "toggle",
    default: true,
    section: "Erinnerung und Vertretung",
    help: "Ist jemand abwesend, sieht die eingetragene Vertretung die Aufgabe. Im Protokoll steht „in Vertretung für …“.",
  },
  {
    key: "x_abwesend",
    label: "Ist niemand erreichbar",
    type: "select",
    options: ["Warten bis zur Frist", "Sofort an die Leitung"],
    default: "Warten bis zur Frist",
    section: "Erinnerung und Vertretung",
    help: "Gilt, wenn alle Beteiligten und ihre Vertretungen abwesend gemeldet sind.",
  },
];

const START_FIELDS: Field[] = [
  {
    key: "x_arbeitstage",
    label: "Nur an Arbeitstagen starten",
    type: "toggle",
    default: false,
    section: "Nur ausführen, wenn …",
    help: "Was am Wochenende oder an Feiertagen eingeht, startet am nächsten Arbeitstag um 7 Uhr.",
  },
  {
    key: "x_land",
    label: "Feiertage von",
    type: "select",
    options: ["Bayern", "Baden-Württemberg", "Nordrhein-Westfalen", "Bundesweit"],
    default: "Bayern",
    section: "Nur ausführen, wenn …",
    help: "Bestimmt, welche Tage als Feiertag gelten.",
  },
  {
    key: "x_ruhe",
    label: "Ruhezeit",
    type: "toggle",
    default: false,
    section: "Nur ausführen, wenn …",
    help: "In der Ruhezeit startet nichts; danach geht es der Reihe nach weiter.",
  },
  { key: "x_ruhe_von", label: "Ruhezeit von", type: "time", default: "20:00", section: "Nur ausführen, wenn …", help: "" },
  { key: "x_ruhe_bis", label: "bis", type: "time", default: "06:00", section: "Nur ausführen, wenn …", help: "" },
];

const DEDUPE_FIELD = (what: string): Field => ({
  key: "x_doppelt",
  label: "Doppelte erkennen",
  type: "select",
  options: [`Gleiche ${what} nur einmal`, "Jede Meldung zählt"],
  default: `Gleiche ${what} nur einmal`,
  section: "Doppelte und Menge",
  help: `Kommt dieselbe ${what} zweimal an, etwa nach einer Störung, startet nur ein Lauf.`,
});

const VOLUME_FIELDS: Field[] = [
  {
    key: "x_limit",
    label: "Höchstens so viele Starts pro Stunde",
    type: "number",
    min: 1,
    max: 10000,
    section: "Doppelte und Menge",
    placeholder: "unbegrenzt",
    help: "Leer lassen für unbegrenzt. Schützt nachfolgende Systeme vor einer Flut.",
  },
  {
    key: "x_ueber",
    label: "Was darüber hinaus kommt",
    type: "select",
    options: ["Später starten", "Auslassen und melden"],
    default: "Später starten",
    section: "Doppelte und Menge",
    help: "„Später starten“ verliert nichts, es dauert nur länger.",
  },
  {
    key: "x_sammeln",
    label: "Einzeln oder gesammelt",
    type: "select",
    options: ["Einzeln", "Alle 15 Min. gesammelt"],
    default: "Einzeln",
    section: "Doppelte und Menge",
    help: "Gesammelt startet ein Lauf mit allen neuen Eingängen der letzten 15 Minuten.",
  },
];

/** Extra option fields of a block, after its own fields. */
export const extraFields = (b: BlockType): Field[] => {
  if (b.container || b.kind === "ende") return [];
  if (b.trigger) {
    if (b.kind === "zeitplan") return [];
    if (b.kind === "mail-eingang") return [...START_FIELDS, ...VOLUME_FIELDS];
    const what = b.kind === "datei-neu" ? "Datei" : "Meldung";
    return [...START_FIELDS, DEDUPE_FIELD(what), ...VOLUME_FIELDS, ...DATA_FIELDS];
  }
  if (b.effect === "person") return [...PERSON_FIELDS, ...CONDITION_FIELDS, ...DATA_FIELDS];
  if (b.effect === "none" && b.kind !== "benachrichtigen") return [];
  return [...ERROR_FIELDS, ...TIME_FIELDS, ...CONDITION_FIELDS, ...CONCURRENCY_FIELDS, ...RESULT_FIELDS, ...DATA_FIELDS, ...SLA_FIELDS];
};

export const fieldsOf = (b: BlockType): Field[] => [...b.fields, ...extraFields(b)];

export const valueOf = (f: Field, c: Config): ConfigValue => (c[f.key] === undefined ? f.default : c[f.key]);

const same = (a: ConfigValue, b: ConfigValue) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

/** Option settings that differ from their default (badge on the node). */
export const changedOptions = (s: Step): string[] => {
  const b = blockOf(s.kind);
  return extraFields(b)
    .filter((f) => s.config[f.key] !== undefined && s.config[f.key] !== "" && !same(s.config[f.key], f.default))
    .map((f) => f.label);
};

const SUMMARIES: Record<string, (c: Config, b: BlockType) => string> = {
  "Bei Fehler": (c) => {
    const mode = String(c.x_fehler ?? "Erneut versuchen");
    if (mode === "Erneut versuchen") return `${String(c.x_versuche ?? 3)} Versuche, dann anhalten und Bescheid geben`;
    if (mode === "Anhalten") return "Sofort anhalten und Bescheid geben";
    return "Überspringen und weitermachen";
  },
  Zeitlimit: (c) => `höchstens ${String(c.x_zeitlimit ?? "5 Minuten")}`,
  "Nur ausführen, wenn …": (c, b) => {
    if (b.trigger) {
      const parts = [c.x_arbeitstage ? `nur an Arbeitstagen (${String(c.x_land ?? "Bayern")})` : "jederzeit"];
      if (c.x_ruhe) parts.push(`Ruhe ${String(c.x_ruhe_von ?? "20:00")}–${String(c.x_ruhe_bis ?? "06:00")}`);
      return parts.join(", ");
    }
    return c.x_nur_wenn === "Nur wenn ein Wert passt" ? `nur wenn Wert ${String(c.x_nur_wenn_op ?? "ist")} „${String(c.x_nur_wenn_vgl ?? "…")}“` : "immer";
  },
  Ergebnis: (c) => String(c.x_ergebnis ?? "Alles") === "Alles" ? "alles weitergeben" : String(c.x_ergebnis).toLowerCase(),
  "Protokoll und Daten": (c) => `Protokoll ${String(c.x_protokoll ?? "Normal").toLowerCase()}, Datenklasse ${String(c.x_datenklasse ?? "wie der Ablauf")}`,
  "Erinnerung und Vertretung": (c) => `${String(c.x_erinnern ?? "1 Arbeitstag vor der Frist")}${c.x_vertretung === false ? ", ohne Vertretung" : ", Vertretung darf entscheiden"}`,
  "Frist und Eskalation": (c) => (String(c.x_frist ?? "keine Frist") === "keine Frist" ? "keine Frist" : `in ${String(c.x_frist)}, dann Eskalation`),
  "Doppelte und Menge": (c, b) => {
    if (!b.trigger)
      return `${c.x_gleichzeitig ? `höchstens ${String(c.x_gleichzeitig)} gleichzeitig` : "beliebig viele gleichzeitig"}, ${c.x_doppelt_schritt === "Doppelt ist unschädlich" ? "Wiederholung erlaubt" : "Wiederholung mit Schlüssel abgesichert"}`;
    const lim = c.x_limit ? `höchstens ${String(c.x_limit)} pro Stunde` : "unbegrenzt";
    return `${lim}, ${String(c.x_sammeln ?? "Einzeln").toLowerCase()}${c.x_doppelt === "Jede Meldung zählt" ? "" : ", Doppelte werden erkannt"}`;
  },
};

export const sectionSummary = (b: BlockType, section: string, c: Config): string =>
  b.sections?.[section]?.(c) ?? SUMMARIES[section]?.(c, b) ?? "";

/** Plain-language problems of option values (shown after blur or on test). */
export const optionProblems = (s: Step): { field: string; message: string }[] => {
  const out: { field: string; message: string }[] = [];
  const c = s.config;
  const num = (v: ConfigValue) => (v === undefined || v === "" ? NaN : Number(v));
  if (c.x_versuche !== undefined && c.x_versuche !== "") {
    const v = num(c.x_versuche);
    if (!Number.isInteger(v) || v < 1 || v > 10) out.push({ field: "x_versuche", message: "Bitte eine ganze Zahl zwischen 1 und 10 angeben." });
  }
  if (c.x_gleichzeitig !== undefined && c.x_gleichzeitig !== "") {
    const v = num(c.x_gleichzeitig);
    if (!Number.isInteger(v) || v < 1 || v > 100) out.push({ field: "x_gleichzeitig", message: "Bitte eine ganze Zahl zwischen 1 und 100 angeben, oder leer lassen." });
  }
  if (c.x_nur_wenn === "Nur wenn ein Wert passt" && !c.x_nur_wenn_wert) out.push({ field: "x_nur_wenn_wert", message: "Welcher Wert soll geprüft werden? Mit @ einen wählen." });
  for (const k of ["spam_max", "anhang_max"]) {
    if (c[k] !== undefined && c[k] !== "") {
      const v = num(c[k]);
      const [lo, hi] = k === "spam_max" ? [-1, 9] : [1, 150];
      if (Number.isNaN(v) || v < lo || v > hi) out.push({ field: k, message: `Bitte eine Zahl zwischen ${lo} und ${hi} angeben.` });
    }
  }
  if (c.x_limit !== undefined && c.x_limit !== "") {
    const v = num(c.x_limit);
    if (!Number.isInteger(v) || v < 1) out.push({ field: "x_limit", message: "Bitte eine ganze Zahl ab 1 angeben, oder leer lassen für unbegrenzt." });
  }
  for (const k of ["x_ruhe_von", "x_ruhe_bis", "uhrzeit"]) {
    const v = c[k];
    if (typeof v === "string" && v && !validTime(v)) out.push({ field: k, message: "Bitte eine Uhrzeit wie 07:30 angeben." });
  }
  if (c.x_ruhe && c.x_ruhe_von && c.x_ruhe_von === c.x_ruhe_bis)
    out.push({ field: "x_ruhe_bis", message: "Anfang und Ende der Ruhezeit sind gleich. So gäbe es keine Zeit zum Starten." });
  return out;
};

// --- Workflow-wide options ----------------------------------------------------

export const WORKFLOW_FIELDS: Field[] = [
  {
    key: "melden",
    label: "Bei Problemen Bescheid geben an",
    type: "roles",
    default: [RESPONSIBLE],
    section: "Benachrichtigungen",
    help: "Gilt für alle Schritte, die nichts Eigenes festlegen.",
  },
  {
    key: "bericht",
    label: "Wöchentliche Zusammenfassung",
    type: "toggle",
    default: false,
    section: "Benachrichtigungen",
    help: "Jeden Montag: Wie viele Läufe, wie viele Probleme, was hat gewartet.",
  },
  {
    key: "laufzeit",
    label: "Ein Lauf darf höchstens dauern",
    type: "select",
    options: ["1 Tag", "1 Woche", "30 Tage"],
    default: "30 Tage",
    section: "Laufzeit",
    help: "Wartet ein Lauf länger, wird er beendet und gemeldet. Wartezeiten auf Freigaben zählen mit.",
  },
];

export const workflowSummary = (section: string, wf: Workflow): string => {
  const c = wf.settings ?? {};
  if (section === "Benachrichtigungen") {
    const who = (c.melden as string[] | undefined) ?? [RESPONSIBLE];
    return `${who.join(", ")}${c.bericht ? ", wöchentlicher Bericht" : ""}`;
  }
  if (section === "Laufzeit") return `höchstens ${String(c.laufzeit ?? "30 Tage")}`;
  if (section === "Feste Werte") {
    const n = wf.constants?.length ?? 0;
    return n ? `${n} ${n === 1 ? "Wert" : "Werte"}: ${wf.constants!.map((x) => x.name).join(", ")}` : "keine";
  }
  return "";
};
