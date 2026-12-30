// What a person typed into a form when the sign-in had ended (issue 268). Signing
// in leaves the page, so the entries wait in the session storage of this tab,
// for the same person only, and are taken out once the form shows them again.
// The idempotency key travels along: whatever became of the first send, the
// next one starts no second run. A secret entry (FLO-53-A6) is never stored.
import type { Field, Values } from "./fieldRules";

const KEY = "flow-form:";
const UUID = /^[0-9a-f-]{36}$/;

export interface FormDraft {
  /** The idempotency key of the form as it was filled in. */
  readonly key: string;
  readonly values: Values;
  /** A secret entry was typed and is missing here. */
  readonly secretsGone: boolean;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/** Keeps the entries for `person`; without session storage they are lost. */
export function keepDraft(form: string, person: string, fields: readonly Field[], values: Values, key: string): void {
  const secret = new Set(fields.filter((f) => f.secret === true).map((f) => f.name));
  const kept = Object.fromEntries(Object.entries(values).filter(([name]) => !secret.has(name)));
  const secretsGone = Object.entries(values).some(([name, value]) => secret.has(name) && value !== "");
  try {
    window.sessionStorage.setItem(KEY + form, JSON.stringify({ person, key, values: kept, secretsGone }));
  } catch {
    // Nothing to do: the sign-in goes on, the form opens empty.
  }
}

/** The entries kept for `person`; null without any, and for everyone else. */
export function readDraft(form: string, person: string): FormDraft | null {
  try {
    const found: unknown = JSON.parse(window.sessionStorage.getItem(KEY + form) ?? "null");
    if (!isRecord(found) || found.person !== person || typeof found.key !== "string" || !UUID.test(found.key) || !isRecord(found.values)) {
      return null;
    }
    const values = Object.entries(found.values).filter((e): e is [string, string | boolean] => typeof e[1] === "string" || typeof e[1] === "boolean");
    return { key: found.key, values: Object.fromEntries(values), secretsGone: found.secretsGone === true };
  } catch {
    return null;
  }
}

export function dropDraft(form: string): void {
  try {
    window.sessionStorage.removeItem(KEY + form);
  } catch {
    // Without session storage nothing was kept either.
  }
}
