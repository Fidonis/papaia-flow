import type { Language } from "@papaia/kit";
import { text, type TextKey } from "./i18n";
import { Badge, toneSymbol, type Tone } from "./kit";
import type { Identity } from "./runs";

// The state of a run and who it ran as, in words and as a badge: shared by
// the run view, the run list and the overview. This module imports no
// stylesheet, so the pages that use it outside the run view load only the
// kit's stylesheet (ADR 0148).

const RUN_STATES: Readonly<Record<string, TextKey>> = {
  queued: "state.queued",
  running: "state.running",
  waiting: "state.waiting",
  needs_reauth: "state.needsReauth",
  paused: "state.paused",
  needs_review: "state.needsReview",
  succeeded: "state.succeeded",
  failed: "state.failed",
  timed_out: "state.failed",
  cancelled: "state.cancelled",
  compensating: "state.compensating",
  compensated: "state.compensated",
  compensation_failed: "state.compensationFailed",
};

// The tone of a state badge: done is good, failed needs attention at once,
// a run that waits for a person or holds needs it soon.
const TONES: Readonly<Record<string, Tone>> = {
  queued: "info",
  running: "info",
  claimed: "info",
  marked: "info",
  waiting: "warning",
  needs_reauth: "warning",
  paused: "warning",
  needs_review: "warning",
  unclear: "warning",
  compensating: "info",
  succeeded: "success",
  compensated: "neutral",
  cancelled: "neutral",
  pending: "neutral",
  failed: "error",
  timed_out: "error",
  compensation_failed: "error",
};

export function StateBadge({ state, label }: { readonly state: string; readonly label: string }) {
  const tone = TONES[state] ?? "neutral";
  return <Badge text={label} tone={tone} symbol={toneSymbol(tone) ?? "clock"} />;
}

/** The state of a run in words, as the run view and the overview show it. */
export function runStateText(lang: Language, state: string): string {
  const key = RUN_STATES[state];
  return key === undefined ? state : text(lang, key);
}

/** Who a run or step ran as: the person's name or the service account. */
export function who(lang: Language, identity: Identity | null): string {
  if (identity === null) {
    return text(lang, "identity.unknown");
  }
  return identity.kind === "service" ? text(lang, "identity.service", { name: identity.name }) : identity.name;
}
