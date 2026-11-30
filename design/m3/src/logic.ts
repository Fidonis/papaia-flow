import { COMPLIANCE, worksCouncilRoute } from "./compliance";
// Test run simulation, risk level for the release dialog, change summary and
// the read-only text view. All of it is a stand-in for the API of the
// product (validation, dry run, release computation), written for the designs.

import { stringify } from "yaml";
import { blockOf, outputsOf } from "./catalogue";
import { flatten, isRef, rulesOf, stepLabel, TOKEN } from "./model";
import { evaluate, isGroup, type RuleSet, setExpr } from "./rules";
import type { Branch, SampleEvent, Step, Workflow } from "./types";

// --- Test run -------------------------------------------------------------

export type TestState = "wartet" | "läuft" | "erledigt" | "übersprungen";

export interface TestPlan {
  /** Steps that run together, in order. */
  phases: string[][];
  skipped: string[];
  values: Record<string, string>;
  chosen: Record<string, string>; // decision step → branch label
}

export const sampleValues = (wf: Workflow, sample: SampleEvent, decision: string): Record<string, string> => {
  const v: Record<string, string> = {};
  const all = wf.trigger ? [wf.trigger, ...flatten(wf)] : flatten(wf);
  for (const s of all) for (const o of outputsOf(s.kind, s.config)) v[`${s.id}.${o.key}`] = o.sample;
  for (const s of all) if (s.kind === "freigabe") v[`${s.id}.entscheidung`] = decision;
  Object.assign(v, sample.values);
  for (const s of all) {
    if (s.kind === "freigabe" && typeof s.config.inhalt === "string") {
      v[`${s.id}.inhalt`] = fill(s.config.inhalt, v);
    }
  }
  return v;
};

export const fill = (text: string, values: Record<string, string>) =>
  text.replace(TOKEN, (_, ref: string) => values[ref] ?? "…");

const holds = (br: Branch, values: Record<string, string>): boolean => {
  const set = rulesOf(br);
  if (!set.rules.length) return false;
  return evaluate(set, values, []).ok;
};

export const planTest = (wf: Workflow, sample: SampleEvent, decision: string): TestPlan => {
  const values = sampleValues(wf, sample, decision);
  const skipped: string[] = [];
  const chosen: Record<string, string> = {};
  let stopped = false;
  const skipAll = (seq: Step[]) =>
    seq.forEach((s) => {
      skipped.push(s.id);
      s.branches?.forEach((b) => skipAll(b.steps));
    });

  const run = (seq: Step[]): string[][] => {
    const phases: string[][] = [];
    for (const s of seq) {
      if (stopped || s.disabled) {
        skipAll([s]);
        continue;
      }
      phases.push([s.id]);
      const kind = blockOf(s.kind).container;
      const branches = s.branches ?? [];
      if (kind === "decision") {
        const pick = branches.find((b) => !b.otherwise && holds(b, values)) ?? branches.find((b) => b.otherwise);
        if (pick) chosen[s.id] = pick.label;
        branches.forEach((b) => (b === pick ? phases.push(...run(b.steps)) : skipAll(b.steps)));
      } else if (kind === "parallel") {
        const lanes = branches.map((b) => run(b.steps));
        const n = Math.max(0, ...lanes.map((l) => l.length));
        for (let i = 0; i < n; i++) phases.push(lanes.flatMap((l) => l[i] ?? []));
      } else if (kind === "outcome") {
        // Test data: the map names a source (first branch, "Gefunden").
        chosen[s.id] = branches[0]?.label ?? "";
        branches.forEach((b, i) => (i === 0 ? phases.push(...run(b.steps)) : skipAll(b.steps)));
      } else if (kind === "try") {
        branches.forEach((b, i) => (i === 0 ? phases.push(...run(b.steps)) : skipAll(b.steps)));
      } else if (kind === "loop") {
        branches.forEach((b) => phases.push(...run(b.steps)));
      } else if (s.kind === "ende") {
        stopped = true;
      }
    }
    return phases;
  };
  const phases = [...(wf.trigger ? [["t"]] : []), ...run(wf.steps)];
  return { phases, skipped, values, chosen };
};

/** What a step did in the test run, in plain words. */
export const testResult = (s: Step, plan: TestPlan): { lines: string[]; note?: string } => {
  const b = blockOf(s.kind);
  const lines: string[] = [];
  if (b.container === "decision" || b.container === "outcome") lines.push(`Weg: „${plan.chosen[s.id] ?? "–"}“`);
  for (const o of outputsOf(s.kind, s.config)) lines.push(`${o.label}: ${plan.values[`${s.id}.${o.key}`] ?? o.sample}`);
  if (s.kind === "mail-senden") {
    const to = isRef(s.config.an) ? plan.values[s.config.an.ref] : fill(String(s.config.an ?? ""), plan.values);
    lines.push(`Würde senden an: ${to ?? "–"}`);
    if (typeof s.config.betreff === "string") lines.push(`Betreff: ${fill(s.config.betreff, plan.values)}`);
    if (typeof s.config.text === "string") lines.push(`Text: ${fill(s.config.text, plan.values).slice(0, 140)}…`);
  }
  if (s.kind === "benachrichtigen" && typeof s.config.text === "string") {
    lines.push(`Nachricht: ${fill(s.config.text, plan.values)}`);
  }
  if ((s.kind === "freigabe" || s.kind === "aufgabe") && typeof s.config.titel === "string") {
    lines.push(`Aufgabe: ${fill(s.config.titel, plan.values)}`);
  }
  return { lines, note: b.testNote };
};

// --- Release --------------------------------------------------------------

export interface RiskInfo {
  level: "G" | "T" | "H" | "K";
  name: string;
  reasons: string[];
  slots: { role: string; who: string; why: string }[];
}

export const LEVEL_NAME: Record<RiskInfo["level"], string> = {
  G: "gering",
  T: "mittel",
  H: "hoch",
  K: "kritisch",
};

export const risk = (wf: Workflow): RiskInfo => {
  const all = wf.trigger ? [wf.trigger, ...flatten(wf)] : flatten(wf);
  const reasons: string[] = [];
  let level = "G" as RiskInfo["level"];
  const raise = (l: RiskInfo["level"]) => {
    const order = ["G", "T", "H", "K"];
    if (order.indexOf(l) > order.indexOf(level)) level = l;
  };
  if (all.some((s) => s.kind === "mail-eingang" || s.kind === "webhook")) {
    reasons.push("Er startet von selbst, sobald von außen etwas eingeht.");
    raise("T");
  }
  if (all.some((s) => s.kind === "formular-ausloeser" || s.kind === "zeitplan" || s.kind === "datei-neu")) {
    reasons.push("Er startet automatisch (Formular, Zeitplan oder Ablage), nicht nur von Hand.");
    raise("T");
  }
  if (all.some((s) => s.kind === "benachrichtigen" || blockOf(s.kind).effect === "person")) {
    reasons.push("Er gibt Kolleginnen und Kollegen Aufgaben oder Nachrichten.");
    raise("T");
  }
  const sends = all.some((s) => blockOf(s.kind).effect === "send");
  const writes = all.some((s) => blockOf(s.kind).effect === "write");
  if (sends) reasons.push("Er verschickt Mails an Empfänger außerhalb des Hauses.");
  if (writes) reasons.push("Er ändert Daten in anderen Systemen (zum Beispiel CRM oder Postfach).");
  if (all.some((s) => blockOf(s.kind).group === "ki")) reasons.push("Er gibt Inhalte an die KI.");
  if (wf.dataClass === "Beschäftigtendaten") {
    reasons.push("Er verarbeitet Daten von Beschäftigten.");
    raise("K");
  } else if (wf.dataClass !== "intern") {
    reasons.push(`Er verarbeitet ${wf.dataClass === "personenbezogen" ? "personenbezogene" : "vertrauliche"} Daten.`);
    raise((sends || writes) && wf.dataClass === "vertraulich" ? "K" : "H");
  }
  if (sends || writes) raise("T");
  const slots: RiskInfo["slots"] = [];
  if (level !== "G") {
    slots.push({
      role: "Fachliche Prüfung",
      who: "eine Person mit Prüfrecht im Ordner „" + wf.folder + "“, zum Beispiel Rita Prüfer",
      why: "prüft, ob der Ablauf fachlich das Richtige tut",
    });
  }
  if (level === "H" || level === "K") {
    slots.push({
      role: "Datenverantwortung",
      who: "Dora Daten (benannt für „" + wf.folder + "“)",
      why: "prüft, ob die Daten so verwendet werden dürfen",
    });
  }
  if (level === "K") {
    slots.push({ role: "Datenschutz", who: "die oder der Datenschutzbeauftragte", why: "prüft die Verarbeitung nach DSGVO" });
  }
  if (worksCouncilRoute(COMPLIANCE[wf.id], wf.dataClass) === "approval") {
    slots.push({
      role: "Betriebsrat",
      who: "ein benanntes Mitglied des Betriebsrats",
      why: "stimmt zu, weil der Zweck Beschäftigtendaten betrifft (§ 87 Abs. 1 Nr. 6 BetrVG)",
    });
  }
  return { level, name: LEVEL_NAME[level], reasons, slots };
};

/** Content of a step without its name and without nested steps: what the
 * step itself does. Nested steps are compared by place (see `places`). */
const behaviour = (s: Step): string =>
  JSON.stringify({ ...s, title: undefined, branches: s.branches?.map((b) => ({ ...b, steps: b.steps.map((x) => x.id) })) });

interface Place {
  /** "Hauptablauf" or "<container label> › <branch label>". */
  where: string;
  /** Id of the sequence the step is in. */
  seq: string;
  index: number;
  /** Step right before it in the same sequence, if any. */
  after?: Step;
}

/** Where every step sits in the block tree. */
const places = (wf: Workflow): Map<string, Place> => {
  const out = new Map<string, Place>();
  const walk = (seq: Step[], seqId: string, where: string) =>
    seq.forEach((s, index) => {
      out.set(s.id, { where, seq: seqId, index, after: index > 0 ? seq[index - 1] : undefined });
      s.branches?.forEach((b) => walk(b.steps, `${s.id}/${b.id}`, `${stepLabel(s)} › ${b.label}`));
    });
  walk(wf.steps, "main", "Hauptablauf");
  return out;
};

const placeText = (p: Place) =>
  `${p.where}${p.after ? `, nach „${stepLabel(p.after)}“` : ", an erster Stelle"}`;

/** Plain-language list of changes against the version that is active.
 *
 * Structure counts: moving a step to another place in the order, into or
 * out of a container, or reordering the ways of a decision or the strands of
 * a parallel block changes what runs and in which order. Such a change is
 * never cosmetic and needs a review, like the product's behaviour digest
 * (packages/flow-release/tests/test_structural_changes.py). Only names and
 * notes are cosmetic. */
export const changes = (before: Workflow | null, after: Workflow): { lines: string[]; cosmetic: boolean } => {
  if (!before) return { lines: ["Neuer Ablauf."], cosmetic: false };
  const lines: string[] = [];
  const a = new Map((before.trigger ? [before.trigger, ...flatten(before)] : flatten(before)).map((s) => [s.id, s]));
  const b = new Map((after.trigger ? [after.trigger, ...flatten(after)] : flatten(after)).map((s) => [s.id, s]));
  const pa = places(before);
  const pb = places(after);
  let cosmetic = true;
  for (const [id, s] of b) {
    const old = a.get(id);
    if (!old) {
      lines.push(`Neu: „${stepLabel(s)}“ (${blockOf(s.kind).label})`);
      cosmetic = false;
      continue;
    }
    const oldBranches = (old.branches ?? []).map((x) => x.id).join("|");
    const newBranches = (s.branches ?? []).map((x) => x.id).join("|");
    if (oldBranches && newBranches && oldBranches !== newBranches && [...oldBranches.split("|")].sort().join("|") === [...newBranches.split("|")].sort().join("|")) {
      lines.push(`Reihenfolge der Wege geändert in „${stepLabel(s)}“: ${(s.branches ?? []).map((x) => x.label).join(", ")}`);
      cosmetic = false;
    }
    const strip = (x: Step) => JSON.stringify({ ...JSON.parse(behaviour(x)), branches: x.branches?.map((br) => ({ ...br, steps: undefined })).sort((p, q) => p.id.localeCompare(q.id)) });
    if (strip(old) !== strip(s)) {
      lines.push(`Geändert: „${stepLabel(s)}“`);
      cosmetic = false;
    } else if (stepLabel(old) !== stepLabel(s)) {
      lines.push(`Nur umbenannt: „${stepLabel(old)}“ heißt jetzt „${stepLabel(s)}“`);
    }
    const from = pa.get(id);
    const to = pb.get(id);
    if (from && to && (from.seq !== to.seq || from.after?.id !== to.after?.id)) {
      lines.push(`Schritt verschoben: „${stepLabel(s)}“ von ${placeText(from)} nach ${placeText(to)}`);
      cosmetic = false;
    }
  }
  for (const [id, s] of a) {
    if (!b.has(id)) {
      lines.push(`Entfernt: „${stepLabel(s)}“`);
      cosmetic = false;
    }
  }
  if (before.dataClass !== after.dataClass) {
    lines.push(`Datenklasse: ${before.dataClass} → ${after.dataClass}`);
    cosmetic = false;
  }
  // Notes never change what runs (spec.ui), so they stay a cosmetic change.
  if (JSON.stringify(before.notes ?? []) !== JSON.stringify(after.notes ?? [])) lines.push("Notizen geändert (ändert nichts am Ablauf)");
  if (!lines.length) lines.push("Keine Änderungen gegenüber der aktiven Version.");
  return { lines, cosmetic };
};

// --- Text view ------------------------------------------------------------

const TYPE: Record<string, string> = {
  "mail-eingang": "mail/received@1",
  "formular-ausloeser": "form/submitted@1",
  zeitplan: "schedule/cron@1",
  "datei-neu": "files/new_file@1",
  webhook: "webhook/received@1",
  freigabe: "approval@1",
  aufgabe: "form@1",
  benachrichtigen: "notify@1",
  einordnen: "llm@1",
  entwerfen: "llm@1",
  wissen: "mcp@1",
  "mail-senden": "mail/send@1",
  "mail-verschieben": "mail/move@1",
  "crm-notiz": "mcp@1",
  "datei-verschieben": "files/move_file@1",
  "konto-anlegen": "mcp@1",
  datensatz: "sql/insert@1",
  entscheidung: "switch@1",
  gleichzeitig: "parallel@1",
  "fuer-jedes": "for@1",
  absichern: "try@1",
  warten: "wait@1",
  ende: "end@1",
};

const expr = (v: unknown): unknown => {
  if (isRef(v)) {
    const [id, key] = v.ref.split(".");
    return id === "t" ? `\${trigger.data.${key}}` : `\${steps.${id}.output.${key}}`;
  }
  if (typeof v === "string")
    return v.replace(TOKEN, (_, ref: string) => {
      const [id, key] = ref.split(".");
      return id === "t" ? `\${trigger.data.${key}}` : id === "const" ? `\${env.${key}}` : `\${steps.${id}.output.${key}}`;
    });
  return v;
};

export const exprOf = expr;

const path = (field: string) => String(expr(`{{${field}}}`)).replace(/^\$\{|\}$/g, "");

export const branchExpr = (br: Branch): string => setExpr(rulesOf(br), path);

const OPTION_YAML: Record<string, string> = {
  x_fehler: "on_error",
  x_versuche: "retry.attempts",
  x_abstand: "retry.backoff",
  x_melden: "on_error_notify",
  x_zeitlimit: "timeout",
  x_arbeitstage: "calendar.working_days_only",
  x_land: "calendar.holidays",
  x_ruhe: "calendar.quiet",
  x_ruhe_von: "calendar.quiet_from",
  x_ruhe_bis: "calendar.quiet_to",
  x_doppelt: "dedupe",
  x_limit: "limit.per_hour",
  x_ueber: "limit.overflow",
  x_sammeln: "batch",
};

const toDef = (s: Step): Record<string, unknown> => {
  const out: Record<string, unknown> = { id: s.id, type: TYPE[s.kind] ?? s.kind };
  if (s.title) out.title = s.title;
  if (s.disabled) out.enabled = false;
  const input: Record<string, unknown> = {};
  const options: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(s.config)) {
    if (v === undefined || v === "") continue;
    if (OPTION_YAML[k]) options[OPTION_YAML[k]!] = v;
    else if (v && typeof v === "object" && "except" in (v as object)) {
      const set = v as RuleSet;
      if (set.rules.length || set.except.length) out.filter = `\${${setExpr(set, (f) => `trigger.data.${f}`)}}`;
    } else input[k] = expr(v);
  }
  if (Object.keys(input).length) out.input = input;
  if (Object.keys(options).length) out.options = options;
  const c = blockOf(s.kind).container;
  if (c === "decision")
    out.cases = (s.branches ?? []).map((b) =>
      b.otherwise ? { otherwise: b.steps.map(toDef) } : { when: `\${${branchExpr(b)}}`, steps: b.steps.map(toDef) },
    );
  else if (c === "parallel") out.branches = (s.branches ?? []).map((b) => ({ steps: b.steps.map(toDef) }));
  else if (c === "outcome")
    out.cases = (s.branches ?? []).map((b) =>
      b.code === "found" ? { otherwise: b.steps.map(toDef) } : { when: `\${abstention_code == '${b.code}'}`, steps: b.steps.map(toDef) },
    );
  else if (c === "try") {
    out.steps = s.branches?.[0]?.steps.map(toDef) ?? [];
    out.catch = s.branches?.[1]?.steps.map(toDef) ?? [];
  } else if (c === "loop") out.steps = s.branches?.[0]?.steps.map(toDef) ?? [];
  return out;
};

export const toText = (wf: Workflow): string =>
  stringify({
    apiVersion: "flow.papaia/v1beta1",
    kind: "Workflow",
    metadata: { name: wf.id, folder: wf.folder, title: wf.name },
    spec: {
      ...(wf.constants?.length ? { env: Object.fromEntries(wf.constants.map((c) => [c.name, c.value])) } : {}),
      data_class: { intern: "internal", personenbezogen: "personal", Beschäftigtendaten: "employee", vertraulich: "confidential" }[wf.dataClass],
      triggers: wf.trigger ? [toDef(wf.trigger)] : [],
      steps: wf.steps.map(toDef),
      // Notes are not behavioural (spec.ui, outside the behaviour digest).
      ...(wf.notes?.length ? { ui: { notes: wf.notes.map((n) => ({ on: n.attachedTo, text: n.text, colour: n.colour })) } } : {}),
    },
  });

/** Values for testing one step on its own with the remembered sample. */
export const stepTest = (wf: Workflow, stepId: string, sample: SampleEvent): TestPlan => {
  const values = sampleValues(wf, sample, "freigegeben");
  return { phases: [[stepId]], skipped: [], values, chosen: {} };
};

export { isGroup };
