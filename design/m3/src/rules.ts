// Rule sets: "Mail muss alle/eine dieser Regeln erfüllen", one nested group
// level and an "Außer wenn …" list. Used by the mailbox trigger, the file
// trigger and the branches of "Wenn … dann …". Each rule row is
// [Feld] [Operator] [Wert-Chips]; several chips in one row mean OR.

import type { Condition } from "./types";

export type RuleKind = "text" | "address" | "number" | "bool" | "choice" | "time" | "header";

export interface RuleFieldDef {
  key: string;
  label: string;
  kind: RuleKind;
  options?: string[];
  unit?: string;
  placeholder?: string;
}

export interface Rule {
  id: string;
  field: string;
  op: string;
  values: string[];
}

export interface RuleGroup {
  id: string;
  mode: "alle" | "eine";
  rules: Rule[];
}

export interface RuleSet {
  mode: "alle" | "eine";
  rules: (Rule | RuleGroup)[];
  except: Rule[];
}

export const isGroup = (r: Rule | RuleGroup): r is RuleGroup => "mode" in r;

export const OPS: Record<RuleKind, string[]> = {
  text: ["enthält", "ist", "beginnt mit", "endet mit", "enthält nicht", "ist nicht", "ist leer", "ist nicht leer"],
  address: ["ist", "Domain ist", "enthält", "ist nicht"],
  number: ["größer als", "kleiner als", "ist"],
  bool: ["ja", "nein"],
  choice: ["ist", "ist nicht"],
  time: ["zwischen"],
  header: ["hat Wert", "enthält", "existiert", "existiert nicht"],
};

/** Operators that take no value. */
export const NO_VALUE = new Set(["ist leer", "ist nicht leer", "ja", "nein"]);

const headerName = (s: string) => s.split(":")[0]!.trim();

export const MAIL_FIELDS: RuleFieldDef[] = [
  { key: "absender", label: "Absender", kind: "address", placeholder: "name@firma.de oder firma.de" },
  { key: "an", label: "An/Cc", kind: "address", placeholder: "vertrieb@beispiel.de" },
  { key: "betreff", label: "Betreff", kind: "text", placeholder: "z. B. Angebot" },
  { key: "text", label: "Text", kind: "text", placeholder: "z. B. Wartung" },
  { key: "anhang", label: "Hat Anhang", kind: "bool" },
  { key: "anhangtyp", label: "Anhangtyp", kind: "choice", options: ["PDF", "Word", "Excel", "Bild", "ZIP", "Kalender"] },
  { key: "groesse", label: "Größe", kind: "number", unit: "MB" },
  { key: "wichtigkeit", label: "Wichtigkeit", kind: "choice", options: ["hoch", "normal", "niedrig"] },
  { key: "kategorie", label: "Kategorie", kind: "choice", options: ["Kunde", "Lieferant", "Bewerbung", "Rechnung", "Intern"] },
  { key: "art", label: "Ist Antwort/Weiterleitung", kind: "choice", options: ["Neue Mail", "Antwort", "Weiterleitung"] },
  { key: "sprache", label: "Sprache", kind: "choice", options: ["Deutsch", "Englisch", "Französisch", "Italienisch"] },
  { key: "empfangen", label: "Empfangen zwischen", kind: "time" },
  // Enterprise fields (round 3): header, sender authentication, signature
  // and encryption, sensitivity label, spam score, attachment details,
  // conversation.
  { key: "headers", label: "Kopfzeile (Header)", kind: "header", placeholder: "Name: Wert, z. B. X-Ticket: ja" },
  { key: "spf", label: "Absender-Prüfung SPF", kind: "choice", options: ["bestanden", "nicht bestanden", "fehlt"] },
  { key: "dkim", label: "Signatur-Prüfung DKIM", kind: "choice", options: ["bestanden", "nicht bestanden", "fehlt"] },
  { key: "dmarc", label: "DMARC-Ergebnis", kind: "choice", options: ["bestanden", "nicht bestanden", "fehlt"] },
  { key: "sicherheit", label: "Signiert/verschlüsselt", kind: "choice", options: ["S/MIME signiert", "S/MIME verschlüsselt", "PGP signiert", "PGP verschlüsselt", "ohne"] },
  { key: "vertraulichkeit", label: "Vertraulichkeitsstufe", kind: "choice", options: ["Öffentlich", "Intern", "Vertraulich", "Streng vertraulich"] },
  { key: "spam", label: "Spam-Wert (SCL)", kind: "number", unit: "SCL −1 bis 9" },
  { key: "anhang_anzahl", label: "Anzahl Anhänge", kind: "number" },
  { key: "anhang_name", label: "Name des Anhangs", kind: "text", placeholder: "z. B. rechnung*" },
  { key: "passwort", label: "Anhang mit Passwort", kind: "bool" },
  { key: "unterhaltung", label: "Unterhaltung", kind: "choice", options: ["Erste Mail", "Antwort in Unterhaltung"] },
];

export const FILE_FIELDS: RuleFieldDef[] = [
  { key: "name", label: "Dateiname", kind: "text", placeholder: "z. B. rechnung" },
  { key: "typ", label: "Dateityp", kind: "choice", options: ["PDF", "Word", "Excel", "Bild", "ZIP", "XML"] },
  { key: "groesse", label: "Größe", kind: "number", unit: "MB" },
  { key: "ordner", label: "Unterordner", kind: "text", placeholder: "z. B. eingang/2026" },
  { key: "von", label: "Abgelegt von", kind: "address", placeholder: "Person oder System" },
  { key: "abgelegt", label: "Abgelegt zwischen", kind: "time" },
];

let n = 0;
export const rid = () => `r${Date.now().toString(36)}${(n++).toString(36)}`;

export const emptySet = (): RuleSet => ({ mode: "alle", rules: [], except: [] });

export const newRule = (fields: RuleFieldDef[]): Rule => {
  const f = fields[0];
  return { id: rid(), field: f?.key ?? "", op: OPS[f?.kind ?? "text"][0]!, values: [] };
};

/** Rules of the first round's single condition. */
export const fromCondition = (c: Condition | undefined): RuleSet => {
  if (!c?.left) return { mode: "alle", rules: [{ id: rid(), field: "", op: c?.op ?? "ist", values: [] }], except: [] };
  return {
    mode: "alle",
    rules: [{ id: rid(), field: c.left.ref, op: c.op, values: c.right ? [c.right] : [] }],
    except: [],
  };
};

// --- Evaluation -------------------------------------------------------------

/** Values of one item (mail, file, or the values of a run). */
export type Item = Record<string, string | number | boolean | string[] | undefined>;

export interface Verdict {
  ok: boolean;
  /** The rule that decided, in plain words. */
  because: string;
  /** Text in the item that matched, for highlighting. */
  matched?: { field: string; text: string };
}

const norm = (v: unknown) => String(v ?? "").toLowerCase();
const toMin = (hhmm: string) => {
  const m = /^(\d{1,2}):(\d{2})$/.exec(hhmm.trim());
  return m ? Number(m[1]) * 60 + Number(m[2]) : NaN;
};

export const validTime = (s: string) => {
  const m = /^(\d{1,2}):(\d{2})$/.exec(s.trim());
  return !!m && Number(m[1]) < 24 && Number(m[2]) < 60;
};

export const fieldOf = (fields: RuleFieldDef[], key: string): RuleFieldDef =>
  fields.find((f) => f.key === key) ?? { key, label: key || "Feld", kind: "text" };

/** One rule against one item; returns the matching chip if any. */
export const testRule = (r: Rule, item: Item, fields: RuleFieldDef[]): { ok: boolean; hit?: string } => {
  void fields;
  const raw = item[r.field];
  const list = Array.isArray(raw) ? raw.map(norm) : [norm(raw)];
  const vals = r.values.map((v) => v.trim().toLowerCase()).filter(Boolean);
  const any = (pred: (have: string, want: string) => boolean) => {
    for (const want of vals) for (const have of list) if (pred(have, want)) return { ok: true, hit: want };
    return { ok: false };
  };
  switch (r.op) {
    case "ist":
      return any((h, w) => h === w);
    case "ist nicht":
      return { ok: !any((h, w) => h === w).ok };
    case "enthält":
      return any((h, w) => h.includes(w));
    case "enthält nicht":
      return { ok: !any((h, w) => h.includes(w)).ok };
    case "beginnt mit":
      return any((h, w) => h.startsWith(w));
    case "endet mit":
      return any((h, w) => h.endsWith(w));
    case "Domain ist":
      return any((h, w) => h.split("@")[1] === w.replace(/^@/, "") || h.endsWith(`.${w.replace(/^@/, "")}`));
    case "ist leer":
      return { ok: list.every((x) => !x) };
    case "ist nicht leer":
      return { ok: list.some((x) => !!x) };
    case "ja":
      return { ok: raw === true || norm(raw) === "ja" };
    case "nein":
      return { ok: !(raw === true || norm(raw) === "ja") };
    case "größer als":
      return { ok: vals.length > 0 && Number(raw) > Number(vals[0]!.replace(",", ".")) };
    case "kleiner als":
      return { ok: vals.length > 0 && Number(raw) < Number(vals[0]!.replace(",", ".")) };
    case "hat Wert":
      return any((h, w) => h === w || h.replace(/\s+/g, " ") === w.replace(/\s+/g, " "));
    case "existiert":
      return any((h, w) => headerName(h) === headerName(w));
    case "existiert nicht":
      return { ok: !any((h, w) => headerName(h) === headerName(w)).ok };
    case "zwischen": {
      const t = toMin(String(raw ?? ""));
      const [a, b] = [toMin(r.values[0] ?? ""), toMin(r.values[1] ?? "")];
      if ([t, a, b].some(Number.isNaN)) return { ok: false };
      return { ok: a <= b ? t >= a && t <= b : t >= a || t <= b };
    }
    default:
      return { ok: false };
  }
};

export const describeRule = (r: Rule, fields: RuleFieldDef[], short = false): string => {
  const f = fieldOf(fields, r.field);
  if (r.op === "ja") return short ? f.label : `${f.label}: ja`;
  if (r.op === "nein") return `${f.label}: nein`;
  if (NO_VALUE.has(r.op)) return `${f.label} ${r.op}`;
  if (r.op === "zwischen") return `${f.label} ${r.values[0] ?? "…"} und ${r.values[1] ?? "…"} Uhr`;
  const vals = r.values.length ? r.values.map((v) => `„${v}“`).join(" oder ") : "…";
  const op = short && r.op === "ist" ? "=" : r.op;
  const unit = f.unit && r.values.length ? ` ${f.unit}` : "";
  return `${f.label} ${op} ${vals}${unit}`;
};

const ruleOk = (r: Rule | RuleGroup, item: Item, fields: RuleFieldDef[]): { ok: boolean; rule: Rule; hit?: string } => {
  if (!isGroup(r)) {
    const t = testRule(r, item, fields);
    return { ok: t.ok, rule: r, hit: t.hit };
  }
  const parts = r.rules.map((x) => ruleOk(x, item, fields));
  const ok = r.mode === "alle" ? parts.every((p) => p.ok) : parts.some((p) => p.ok);
  const deciding = (r.mode === "alle" ? parts.find((p) => !p.ok) : parts.find((p) => p.ok)) ?? parts[0];
  return { ok, rule: deciding?.rule ?? { id: "", field: "", op: "", values: [] }, hit: deciding?.hit };
};

/** Whole rule set against one item, with the rule that decided. */
export const evaluate = (set: RuleSet, item: Item, fields: RuleFieldDef[]): Verdict => {
  for (const ex of set.except) {
    const t = testRule(ex, item, fields);
    if (t.ok) {
      return {
        ok: false,
        because: `Ausnahme greift: ${describeRule(ex, fields)}`,
        matched: t.hit ? { field: ex.field, text: t.hit } : undefined,
      };
    }
  }
  if (set.rules.length === 0) return { ok: true, because: "Keine Regel gesetzt: jede Mail zählt." };
  const parts = set.rules.map((r) => ruleOk(r, item, fields));
  if (set.mode === "alle") {
    const bad = parts.find((p) => !p.ok);
    if (bad) return { ok: false, because: `Nicht erfüllt: ${describeRule(bad.rule, fields)}` };
    const first = parts[0]!;
    return {
      ok: true,
      because: parts.length === 1 ? `Erfüllt: ${describeRule(first.rule, fields)}` : `Alle ${parts.length} Regeln erfüllt`,
      matched: first.hit ? { field: first.rule.field, text: first.hit } : undefined,
    };
  }
  const good = parts.find((p) => p.ok);
  if (good)
    return {
      ok: true,
      because: `Erfüllt: ${describeRule(good.rule, fields)}`,
      matched: good.hit ? { field: good.rule.field, text: good.hit } : undefined,
    };
  return { ok: false, because: "Keine der Regeln erfüllt" };
};

// --- Display, validation, expression -----------------------------------------

export const allRules = (set: RuleSet): Rule[] => [
  ...set.rules.flatMap((r) => (isGroup(r) ? r.rules : [r])),
  ...set.except,
];

export const countRules = (set: RuleSet | undefined) => (set ? allRules(set).length : 0);

/** Short label for a branch pill, e.g. "Kategorie = „Spam“". */
export const pillLabel = (set: RuleSet | undefined, fields: RuleFieldDef[]): string | null => {
  if (!set) return null;
  const rules = set.rules.flatMap((r) => (isGroup(r) ? r.rules : [r]));
  const first = rules[0];
  if (!first || !first.field) return null;
  const more = rules.length - 1;
  return `${describeRule(first, fields, true)}${more > 0 ? ` +${more}` : ""}`;
};

export const ruleProblem = (r: Rule): string | null => {
  if (!r.field) return "Welcher Wert soll geprüft werden? Bitte ein Feld wählen.";
  if (r.op === "zwischen") {
    if (!validTime(r.values[0] ?? "") || !validTime(r.values[1] ?? ""))
      return "Bitte zwei Uhrzeiten wie 08:00 und 17:30 angeben.";
    return null;
  }
  if (!NO_VALUE.has(r.op) && !r.values.some((v) => v.trim())) return "Mit welchem Wert soll verglichen werden? Bitte einen Wert eintragen.";
  if ((r.op === "größer als" || r.op === "kleiner als") && Number.isNaN(Number((r.values[0] ?? "").replace(",", "."))))
    return "Hier gehört eine Zahl hin, zum Beispiel 5.";
  return null;
};

const cel = (r: Rule, path: (field: string) => string): string => {
  const p = path(r.field);
  const v = r.values.map((x) => JSON.stringify(x));
  const or = (fn: (x: string) => string) => (v.length > 1 ? `(${v.map(fn).join(" || ")})` : fn(v[0] ?? '""'));
  switch (r.op) {
    case "ist":
      return or((x) => `${p} == ${x}`);
    case "ist nicht":
      return v.map((x) => `${p} != ${x}`).join(" && ") || "true";
    case "enthält":
      return or((x) => `${p}.contains(${x})`);
    case "enthält nicht":
      return v.map((x) => `!${p}.contains(${x})`).join(" && ") || "true";
    case "beginnt mit":
      return or((x) => `${p}.startsWith(${x})`);
    case "endet mit":
      return or((x) => `${p}.endsWith(${x})`);
    case "Domain ist":
      return or((x) => `${p}.endsWith("@" + ${x})`);
    case "ist leer":
      return `size(${p}) == 0`;
    case "ist nicht leer":
      return `size(${p}) > 0`;
    case "ja":
      return p;
    case "nein":
      return `!${p}`;
    case "größer als":
      return `${p} > ${r.values[0] ?? 0}`;
    case "kleiner als":
      return `${p} < ${r.values[0] ?? 0}`;
    case "zwischen":
      return `time(${p}) >= "${r.values[0] ?? ""}" && time(${p}) <= "${r.values[1] ?? ""}"`;
    default:
      return "true";
  }
};

/** Expression form for the text view and the "fx" toggle. */
export const setExpr = (set: RuleSet, path: (field: string) => string): string => {
  const join = (mode: "alle" | "eine") => (mode === "alle" ? " && " : " || ");
  const parts = set.rules.map((r) => (isGroup(r) ? `(${r.rules.map((x) => cel(x, path)).join(join(r.mode))})` : cel(r, path)));
  let e = parts.length ? parts.join(join(set.mode)) : "true";
  if (set.except.length) e = `(${e}) && !(${set.except.map((x) => cel(x, path)).join(" || ")})`;
  return e;
};
