// The words of a lane's name on the canvas, in the outline and in the
// findings of the check: a case by its condition, any other lane by what it
// is to its step.

import type { Language } from "@papaia/kit";
import { text } from "../i18n";
import { readCondition, subjectName } from "./branch";
import type { LaneName } from "./layout";

/**
 * A condition in words when the form can read it: "Entscheidung ist gleich
 * genehmigt", any other value in quotes, so a raw value never reads as a word;
 * null for any other condition.
 */
/** The name of a value read in a condition, e.g. the label of a trigger field. */
export type SubjectLabel = (subject: string) => string;

export function conditionWords(lang: Language, when: string, label: SubjectLabel = subjectName): string | null {
  const condition = readCondition(when);
  if (condition === null) {
    return null;
  }
  const decision = /^steps(?:\.[^.[]+|\['[^']+'\])\.output\.decision$/.test(condition.subject);
  const subject = decision ? text(lang, "branch.decisionShort") : label(condition.subject);
  const known = decision && (condition.value === "approve" || condition.value === "reject");
  const value = condition.value === "" ? "" : known ? text(lang, `branch.decisionValue.${condition.value as "approve" | "reject"}`) : text(lang, "branch.valueQuoted", { value: condition.value });
  return text(lang, "editor.lane.when", { subject, comparison: text(lang, `branch.op.${condition.comparison}`), value }).trim();
}

/** A condition, short: in words, or else its expression cut to a length a card holds. */
export function conditionShort(lang: Language, when: string, label: SubjectLabel = subjectName): string {
  const words = conditionWords(lang, when, label);
  if (words !== null) {
    return words;
  }
  const raw = when.trim().replace(/^\$\{\s*/, "").replace(/\s*\}$/, "");
  return raw.length > 48 ? `${raw.slice(0, 47)}…` : raw;
}

/** The words of a lane's name. */
export function laneText(lang: Language, name: LaneName, label: SubjectLabel = subjectName): string {
  switch (name.kind) {
    case "case": {
      const words = conditionWords(lang, name.when, label);
      if (words === null) {
        return text(lang, name.when.trim() === "" ? "editor.lane.caseOpen" : "editor.lane.case", { n: String(name.n) });
      }
      return words;
    }
    case "branch":
      return text(lang, "editor.lane.branch", { n: String(name.n) });
    default:
      return text(lang, `editor.lane.${name.kind}`);
  }
}
