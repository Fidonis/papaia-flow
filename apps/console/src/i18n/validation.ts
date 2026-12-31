// Plain texts of the codes of the definition check (FL-04 no. 12, FL-11):
// part 1 (what is wrong), the consequence sentence from the kit's closed list
// and part 2 (what to do) of pattern 8. `make lint` compares the codes with
// the list flow-definition exports (FLO-05-A4).
import type { Language } from "@papaia/kit";
import { text } from "./index";
import de from "./validation.de.json";
import en from "./validation.en.json";

interface Entry {
  readonly what: string;
  readonly consequence: string;
  readonly todo: string;
}

interface Catalogue {
  readonly consequences: Readonly<Record<string, string>>;
  readonly codes: Readonly<Record<string, Entry>>;
}

const CATALOGUES: Readonly<Record<Language, Catalogue>> = { de, en };

export interface Message {
  readonly what: string;
  readonly consequence: string;
  readonly todo: string;
}

/** `template` with its values, or null when one of them is not known: a sentence with a gap is not shown. */
function fill(template: string, values: Readonly<Record<string, string>>): string | null {
  let whole = true;
  const filled = template.replace(/\{([a-z]+)\}/g, (_, name: string) => {
    const value = values[name] ?? "";
    whole &&= value !== "";
    return value;
  });
  return whole ? filled : null;
}

/** One sentence of the kit's closed list of consequences, e.g. for a finding that does not block. */
export function consequenceText(lang: Language, key: "change_kept" | "not_submitted" | "submit_blocked"): string {
  return CATALOGUES[lang].consequences[key] ?? "";
}

/** The message of a check code; a code without text, or a place nobody knows, gets the general one. */
export function validationMessage(lang: Language, code: string, values: Readonly<Record<string, string>>): Message {
  const catalogue = CATALOGUES[lang];
  const all = { contact: text(lang, "validation.contact"), ...values };
  const entry = Object.prototype.hasOwnProperty.call(catalogue.codes, code) ? catalogue.codes[code] : undefined;
  if (entry === undefined) {
    return {
      what: text(lang, "validation.unknown"),
      consequence: catalogue.consequences.submit_blocked ?? "",
      todo: text(lang, "validation.unknownTodo"),
    };
  }
  return {
    what: fill(entry.what, all) ?? text(lang, "validation.unknown"),
    consequence: catalogue.consequences[entry.consequence] ?? "",
    todo: fill(entry.todo, all) ?? text(lang, "validation.unknownTodo"),
  };
}
