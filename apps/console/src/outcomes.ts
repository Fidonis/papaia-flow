// The outcomes of an approval in the words of the page (FL-08, FLO-09-A1).
// The approval block of the editor writes `approve`/`reject`, older
// definitions `approved`/`rejected`; both spellings mean the same decision.
// The task page names the decision to take ("Genehmigen"), the run view the
// decision taken ("genehmigt"). Any other outcome of a definition keeps its
// value: the definition gives outcomes no title of their own. Only the label
// changes; the value sent to flow-api and its check stay as they are.
import type { Language } from "@papaia/kit";
import { text, type TextKey } from "./i18n";

const APPROVING: ReadonlySet<string> = new Set(["approve", "approved"]);
const REJECTING: ReadonlySet<string> = new Set(["reject", "rejected"]);

/** The outcome approves (either spelling). */
export function isApproving(outcome: string): boolean {
  return APPROVING.has(outcome);
}

/** The outcome rejects (either spelling); a rejection needs a comment. */
export function isRejecting(outcome: string): boolean {
  return REJECTING.has(outcome);
}

function label(lang: Language, outcome: string, approve: TextKey, reject: TextKey): string {
  if (isApproving(outcome)) {
    return text(lang, approve);
  }
  if (isRejecting(outcome)) {
    return text(lang, reject);
  }
  return outcome;
}

/** The button of an outcome on the task page: "Genehmigen", "Ablehnen" or the value. */
export function outcomeAction(lang: Language, outcome: string): string {
  return label(lang, outcome, "approval.approve", "approval.reject");
}

/** A decision taken, in the run view: "genehmigt", "abgelehnt" or the value. */
export function outcomeState(lang: Language, outcome: string): string {
  return label(lang, outcome, "run.decision.approved", "run.decision.rejected");
}

/** The primary action of the task page: the approving outcome, else the first; null for none. */
export function primaryOutcome(outcomes: readonly string[]): string | null {
  return outcomes.find(isApproving) ?? outcomes[0] ?? null;
}

// The editor names outcomes in words (round 2, no. 6): "Genehmigen, Ablehnen"
// instead of "approve, reject". A typed word becomes the short name the
// definition takes: the words of approving and rejecting in either language,
// any other word in small letters without umlauts ("Rückfrage" → "rueckfrage").
const APPROVE_WORDS: ReadonlySet<string> = new Set(["genehmigen", "freigeben", "zustimmen", "approve", "approved", "genehmigt"]);
const REJECT_WORDS: ReadonlySet<string> = new Set(["ablehnen", "reject", "rejected", "abgelehnt"]);
const UMLAUT: Readonly<Record<string, string>> = { ä: "ae", ö: "oe", ü: "ue", ß: "ss" };

/** The word the editor shows for a stored outcome. */
export function outcomeWord(lang: Language, outcome: string): string {
  return outcome === "approve" ? text(lang, "approval.approve") : outcome === "reject" ? text(lang, "approval.reject") : outcome;
}

/** The short name of a typed outcome; a word that gives none stays as typed (and the field says why). */
export function outcomeName(word: string): string {
  const lower = word.trim().toLowerCase();
  if (APPROVE_WORDS.has(lower)) {
    return "approve";
  }
  if (REJECT_WORDS.has(lower)) {
    return "reject";
  }
  const name = lower
    .replace(/[äöüß]/gu, (c) => UMLAUT[c] ?? c)
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/gu, "")
    .replace(/[^a-z0-9_-]+/gu, "_")
    .replace(/^[^a-z]+/u, "")
    .replace(/_+$/u, "")
    .slice(0, 63);
  return name === "" ? word.trim() : name;
}
