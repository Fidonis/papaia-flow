import type { Language } from "@papaia/kit";
import { text, type TextKey } from "./i18n";
import type { Latest, Preview, Reason, Slot } from "./submitApi";

// The plain words of a submission for review (FL-06, FLO-07-A1, FLO-07-A5),
// apart from its dialog: the library and the editor show the reason of a
// disabled action and the waiting or rejected release without loading the
// dialog, whose code and stylesheet come only when it opens.

/** The plain text of a reason code of flow-api. */
export function reasonText(lang: Language, reason: Reason): string {
  return text(lang, `submit.why.${reason}` as TextKey);
}

/** The slots a person sees: the self approval only while four eyes are off (E-18). */
export function shownSlots(preview: Pick<Preview, "slots" | "fourEyes">): readonly Slot[] {
  return preview.fourEyes ? preview.slots.filter((s) => s !== "self") : preview.slots;
}

const RISK_KEYS: Readonly<Record<string, TextKey>> = {
  data_class: "risk.data_class",
  run_as: "risk.run_as",
  trigger: "risk.trigger",
  send_without_approval: "risk.send_without_approval",
  llm_with_data: "risk.llm_with_data",
  llm_step: "risk.llm_step",
  provider_external: "risk.provider_external",
  author_ceiling: "risk.author_ceiling",
  shared_folder: "risk.shared_folder",
  codetermination: "risk.codetermination",
  not_only_manual: "risk.not_only_manual",
  not_only_reading: "risk.not_only_reading",
  exit: "risk.exit",
};

const DATA_CLASSES: readonly string[] = ["public", "internal", "partner_contact", "personal", "employee", "confidential", "special", "professional_secret"];

/** One reason of the risk level (`kind:value`) in plain words. */
export function riskText(lang: Language, reason: string): string {
  const cut = reason.indexOf(":");
  const kind = cut < 0 ? reason : reason.slice(0, cut);
  const value = cut < 0 ? "" : reason.slice(cut + 1);
  if (kind === "effect" && (value === "write" || value === "send")) {
    return text(lang, value === "write" ? "risk.write" : "risk.send");
  }
  const key = RISK_KEYS[kind];
  return key === undefined ? text(lang, "risk.other", { value: reason }) : text(lang, key, { value: plainValue(lang, kind, value) });
}

/** The value of a reason in words where the console knows it: who it runs as, the data class. */
function plainValue(lang: Language, kind: string, value: string): string {
  const known =
    kind === "run_as" && ["service", "owner", "approver", "missing"].includes(value)
      ? (`risk.runAs.${value}` as TextKey)
      : kind === "data_class" && value === "missing"
        ? "risk.dataClass.missing"
        : kind === "data_class" && DATA_CLASSES.includes(value)
          ? (`admin.dataClass.${value}` as TextKey)
          : null;
  return known === null ? value : text(lang, known);
}

function when(lang: Language, iso: string): string {
  const at = new Date(iso);
  return iso === "" || Number.isNaN(at.getTime()) ? "–" : at.toLocaleString(lang);
}

/** "Wartet auf Prüfung durch … seit …" of a release waiting for its slots. */
export function waitingLine(lang: Language, latest: Pick<Latest, "slots" | "createdAt" | "approved">): string {
  // Only the roles still to decide: a role that approved waits for no one.
  const done = new Set(latest.approved ?? []);
  const who = latest.slots.filter((s) => !done.has(s)).map((s) => text(lang, `who.${s}` as TextKey)).join(text(lang, "who.and"));
  return text(lang, "submit.waiting", { who: who === "" ? text(lang, "who.reviewer") : who, since: when(lang, latest.createdAt) });
}

/** "Abgelehnt von … am …" of a rejected release (FLO-07-A5). */
export function rejectedLine(lang: Language, latest: Pick<Latest, "rejectedBy" | "rejectedAt">): string {
  const at = latest.rejectedAt === null ? null : new Date(latest.rejectedAt);
  const date = at === null || Number.isNaN(at.getTime()) ? "–" : at.toLocaleDateString(lang);
  return text(lang, "submit.rejected", { person: latest.rejectedBy ?? "–", date });
}
