// Would a mail start the flow? One verdict for the test run and for the check
// against the last 20 mails, so both always agree. A test run with a mail
// that the trigger filters out never counts as a passed test.

import { MAIL_FIELDS, emptySet, evaluate, type Item, type RuleSet, type Verdict } from "./rules";
import { SAMPLE_MAILS, type SampleMail } from "./mails";
import type { Config, SampleEvent, Workflow } from "./types";

export const quickSkip = (item: Item, c: Config): string | null => {
  if (c.ohne_auto !== false && item.auto) return "Automatische Antwort: wird ignoriert";
  if (c.ohne_newsletter && item.newsletter) return "Newsletter oder Werbung: wird ignoriert";
  if (c.ohne_team && item.team) return "Aus dem eigenen Team: wird ignoriert";
  if (c.nur_pdf && !(Array.isArray(item.anhangtyp) && item.anhangtyp.includes("PDF"))) return "Kein PDF-Anhang: wird ignoriert";
  if (c.betrug !== false && (item.spf === "nicht bestanden" || item.dmarc === "nicht bestanden"))
    return "Absender nicht echt (SPF oder DMARC nicht bestanden): kommt in die Quarantäne";
  const scl = typeof c.spam_max === "number" ? c.spam_max : 4;
  if (typeof item.spam === "number" && item.spam > scl) return `Spam-Wert ${item.spam} über der Grenze ${scl}: wird ignoriert`;
  return null;
};

export const mailVerdict = (c: Config, item: Item): Verdict => {
  const skip = quickSkip(item, c);
  if (skip) return { ok: false, because: skip };
  return evaluate((c.filter as RuleSet | undefined) ?? emptySet(), item, MAIL_FIELDS);
};

/** Test samples of a flow started by a mail: the named examples first, then
 * the last 20 mails of the mailbox (redacted preview, see the check). */
export const mailSamples = (named: SampleEvent[]): SampleEvent[] => [
  ...named,
  ...SAMPLE_MAILS.map((m) => ({
    id: `mail-${m.id}`,
    label: m.betreff || "(ohne Betreff)",
    description: `Von ${m.absender}, ${m.empfangen}`,
    mail: m.id,
    values: { "t.absender": m.absender, "t.betreff": m.betreff, "t.text": m.text, "t.eingang": `17.11.2026, ${m.empfangen}` },
  })),
];

export const mailOf = (sample: SampleEvent): SampleMail | undefined => SAMPLE_MAILS.find((m) => m.id === sample.mail);

/** Verdict of the trigger for a test sample; null when the flow is not
 * started by a mail or the sample is not a mail. */
export const startVerdict = (wf: Workflow, sample: SampleEvent): Verdict | null => {
  if (wf.trigger?.kind !== "mail-eingang") return null;
  const mail = mailOf(sample);
  return mail ? mailVerdict(wf.trigger.config, mail) : null;
};
