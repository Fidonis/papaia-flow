// Where a finding of the release check is fixed (feedback 2026-12-30): a
// reason beside "Zur Prüfung einreichen" takes the person to the field. The
// submission sits in the editor's toolbar but outside its state, so it asks
// the editor with an event that bubbles to the editor's root.

export const JUMP_EVENT = "flow-editor-jump";

export interface JumpRequest {
  readonly code: string;
  /** The JSON pointer flow-api names, e.g. `/spec/compliance/ai_act`. */
  readonly path: string;
}

/** The findings of the identity a trigger needs (flow-api's check of `run_as`). */
export const IDENTITY_CODES: ReadonlySet<string> = new Set([
  "FLOW-SCHEDULE-NO-SA",
  "FLOW-EVENT-NO-SA",
  "FLOW-IDENTITY-SERVICE-REQUIRED",
  "FLOW-IDENTITY-WEBHOOK-PERSON",
  "FLOW-IDENTITY-SECTION-TOO-LONG",
]);

/** The ids of the fields of "Weitere Einstellungen › KI-Verordnung". */
export const AI_ACT_FIELD = "flow-ai-act";
export const ANNEX_FIELD = "flow-ai-annex";
export const DISCLOSURE_FIELD = "flow-ai-disclosure";
export const COMPLIANCE_SECTION = "flow-compliance";

const AI_ACT_CODES: ReadonlySet<string> = new Set([
  "FLOW-COMPLIANCE-CATEGORY-MISSING",
  "FLOW-COMPLIANCE-CATEGORY-CONFLICT",
  "FLOW-COMPLIANCE-PROHIBITED",
  "FLOW-COMPLIANCE-HUMAN-OVERSIGHT",
]);

export function isCompliance(request: JumpRequest): boolean {
  return request.code.startsWith("FLOW-COMPLIANCE-") || request.code === "FLOW-REL-COMPLIANCE-INCOMPLETE" || request.path.startsWith("/spec/compliance");
}

/** The id of the field of the workflow's settings that fixes a compliance finding. */
export function complianceField(request: JumpRequest): string {
  if (AI_ACT_CODES.has(request.code) || request.path === "/spec/compliance/ai_act") {
    return AI_ACT_FIELD;
  }
  if (request.code === "FLOW-COMPLIANCE-ANNEX-AREA" || request.path === "/spec/compliance/annex_iii_area") {
    return ANNEX_FIELD;
  }
  if (request.code === "FLOW-COMPLIANCE-DISCLOSURE" || request.path === "/spec/compliance/ai_disclosure") {
    return DISCLOSURE_FIELD;
  }
  return COMPLIANCE_SECTION;
}

/** Whether the editor knows a place for the finding; else the reason stays text only. */
export function canJump(request: JumpRequest): boolean {
  return isCompliance(request) || IDENTITY_CODES.has(request.code) || /\/(steps|triggers|cases|then|else|branches|on_error)\//.test(request.path);
}

export function requestJump(from: Element, request: JumpRequest): void {
  from.dispatchEvent(new CustomEvent<JumpRequest>(JUMP_EVENT, { bubbles: true, detail: request }));
}

/** Focuses the element and marks its field for a moment, so the eye finds it. */
export function flash(target: HTMLElement | null | undefined): void {
  if (target === null || target === undefined) {
    return;
  }
  target.scrollIntoView?.({ block: "center" });
  target.focus();
  const field = target.closest<HTMLElement>("[data-jump-target]") ?? target;
  field.setAttribute("data-flash", "");
  setTimeout(() => field.removeAttribute("data-flash"), 2400);
}

/**
 * Keeps a panel that opens below its button inside the window: at the right
 * edge of its button, else at its left edge, else shifted in by what it lacks.
 */
export function fitPanel(panel: HTMLElement, width: number, gutter = 16): void {
  panel.style.left = "";
  panel.style.right = "";
  let box = panel.getBoundingClientRect();
  if (box.left < gutter) {
    panel.style.left = "0px";
    panel.style.right = "auto";
    box = panel.getBoundingClientRect();
  }
  if (box.right > width - gutter) {
    const shift = box.right - (width - gutter);
    panel.style.left = `${(parseFloat(panel.style.left) || 0) - shift}px`;
    panel.style.right = "auto";
  }
}
