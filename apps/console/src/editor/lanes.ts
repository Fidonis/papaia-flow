// The words of a lane's name on the canvas, in the outline and in the
// findings of the check: a case by its condition, any other lane by what it
// is to its step.

import type { Language } from "@papaia/kit";
import { text } from "../i18n";
import { readCondition, subjectName } from "./branch";
import type { LaneName } from "./layout";

/** The words of a lane's name. */
export function laneText(lang: Language, name: LaneName): string {
  switch (name.kind) {
    case "case": {
      // A condition the form can read is named by it: "Entscheidung ist gleich genehmigt",
      // any other value in quotes, so a raw value never reads as a word.
      const condition = readCondition(name.when);
      if (condition === null) {
        return text(lang, name.when.trim() === "" ? "editor.lane.caseOpen" : "editor.lane.case", { n: String(name.n) });
      }
      const decision = /^steps(?:\.[^.[]+|\['[^']+'\])\.output\.decision$/.test(condition.subject);
      const subject = decision ? text(lang, "branch.decisionShort") : subjectName(condition.subject);
      const known = decision && (condition.value === "approve" || condition.value === "reject");
      const value = condition.value === "" ? "" : known ? text(lang, `branch.decisionValue.${condition.value as "approve" | "reject"}`) : text(lang, "branch.quoted", { value: condition.value });
      return text(lang, "editor.lane.when", {
        subject,
        comparison: text(lang, `branch.op.${condition.comparison}`),
        value,
      }).trim();
    }
    case "branch":
      return text(lang, "editor.lane.branch", { n: String(name.n) });
    default:
      return text(lang, `editor.lane.${name.kind}`);
  }
}
