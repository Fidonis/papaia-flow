// The places around a step in the focus view (ADR 0213): the step before and
// after it in the flow, for the line of origin in the head and the steps the
// context column fits around it; and the order "‹ voriger / nächster ›" walks.

import { findStep, stepIds, triggersOf, type Definition } from "../structure";

function isRecord(value: unknown): value is Readonly<Record<string, unknown>> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/** The value at a JSON pointer of the definition, or undefined. */
function at(definition: Definition, pointer: string): unknown {
  let value: unknown = definition;
  for (const part of pointer.split("/").slice(1)) {
    if (Array.isArray(value)) {
      value = value[Number(part)];
    } else if (isRecord(value)) {
      value = value[part];
    } else {
      return undefined;
    }
  }
  return value;
}

/** The id of the step that holds the list at the pointer, or null for the main list. */
function ownerOf(definition: Definition, list: string): string | null {
  const found = /^(.*\/steps\/\d+)\/[a-z]+(?:\/\d+\/steps)?$/.exec(list);
  if (found === null) {
    return null;
  }
  const owner = at(definition, found[1] ?? "");
  return isRecord(owner) && typeof owner.id === "string" ? owner.id : null;
}

/** Ids of the step before and the step after `id` in the flow; null where there is none. */
export function flowNeighbours(definition: Definition, id: string): { readonly before: string | null; readonly after: string | null } {
  const trigger = triggersOf(definition).find((t) => t.id === id);
  if (trigger !== undefined) {
    const first = stepIds(definition)[0];
    return { before: null, after: first ?? null };
  }
  const found = findStep(definition, id);
  if (found === null) {
    return { before: null, after: null };
  }
  const items = at(definition, found.list);
  const list = Array.isArray(items) ? items : [];
  const previous = found.index > 0 ? list[found.index - 1] : undefined;
  const lead = triggersOf(definition)[0];
  const before = isRecord(previous) && typeof previous.id === "string" ? previous.id : (ownerOf(definition, found.list) ?? (typeof lead?.id === "string" ? lead.id : null));
  // After the last step of a lane the run goes on after the step that holds the lane.
  let after: string | null = null;
  let place: { list: string; index: number } | null = { list: found.list, index: found.index };
  while (place !== null && after === null) {
    const here = at(definition, place.list);
    const next = Array.isArray(here) ? here[place.index + 1] : undefined;
    if (isRecord(next) && typeof next.id === "string") {
      after = next.id;
      break;
    }
    const owner = ownerOf(definition, place.list);
    const located = owner === null ? null : findStep(definition, owner);
    place = located === null ? null : { list: located.list, index: located.index };
  }
  return { before, after };
}

/** The triggers and steps in the order "‹ ›" walks them: triggers first, then the steps as written. */
export function walkOrder(definition: Definition): string[] {
  return [...triggersOf(definition).map((t) => String(t.id ?? "")).filter((t) => t !== ""), ...stepIds(definition)];
}
