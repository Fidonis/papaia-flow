import { describe, expect, it } from "vitest";
import de from "../src/i18n/de.json";
import en from "../src/i18n/en.json";
import { pageLanguage, text } from "../src/i18n";

describe("texts", () => {
  it("has every text in German and English", () => {
    expect(Object.keys(en).sort()).toEqual(Object.keys(de).sort());
  });

  it("fills placeholders as text and keeps unknown ones", () => {
    expect(text("de", "start.signedInAs", { name: "<b>Anna</b>" })).toBe("Angemeldet als <b>Anna</b>");
    expect(text("en", "noAccess.todo")).toBe("You can get access through {contact}.");
  });

  it("takes the language of the page, German by default", () => {
    const doc = document.implementation.createHTMLDocument("x");
    doc.documentElement.lang = "en-GB";
    expect(pageLanguage(doc)).toBe("en");
    doc.documentElement.lang = "fr";
    expect(pageLanguage(doc)).toBe("de");
    doc.documentElement.lang = "";
    expect(pageLanguage(doc)).toBe("de");
  });
});
