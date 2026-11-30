// Texts of the console in German and English (FL-01). Values are plain text:
// placeholders are filled as text and never read as HTML.
import { LANGUAGE_FORMATS, type Language } from "@papaia/kit";
import de from "./de.json";
import en from "./en.json";

export type TextKey = keyof typeof de;

const CATALOGUES: Readonly<Record<Language, Readonly<Record<TextKey, string>>>> = { de, en };

/** The language of the page: the document's `lang` if the kit knows it, else German. */
export function pageLanguage(doc: Document = document): Language {
  const tag = doc.documentElement.lang.slice(0, 2).toLowerCase();
  return Object.prototype.hasOwnProperty.call(LANGUAGE_FORMATS, tag) ? (tag as Language) : "de";
}

export function text(lang: Language, key: TextKey, values: Readonly<Record<string, string>> = {}): string {
  return CATALOGUES[lang][key].replace(/\{([a-z]+)\}/g, (whole, name: string) => values[name] ?? whole);
}
