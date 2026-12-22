import { describe, expect, it } from "vitest";
import { choicesOf, CatalogueError, groupBlocks, readCatalogue, searchBlocks } from "../../src/editor/catalog";
import { ENGLISH_ONLY, ENTRIES, NEW_ENTRY } from "./catalog.fixtures";
import catalogue from "../fixtures/catalogue.json";

describe("catalogue reader", () => {
  it("keeps the entries it understands and drops the others", () => {
    const entries = readCatalogue({
      entries: [
        ...ENTRIES,
        { type: "Bad Type", kind: "action", origin: "builtin", title: { de: "x", en: "x" } },
        { type: "ok@1", kind: "nothing", origin: "builtin", title: { de: "x", en: "x" } },
        { type: "ok@1", kind: "action", origin: "builtin", title: "no languages" },
        { type: "ok@1", kind: "action", origin: "builtin", title: { de: "x".repeat(201), en: "x" } },
        { type: "ok@1", kind: "action", origin: "builtin", title: { de: "nur deutsch" } },
        "not an entry",
      ],
    });
    expect(entries.map((e) => e.type)).toEqual(ENTRIES.map((e) => (e as { type: string }).type));
  });

  it("keeps an entry with only the English title the contract requires", () => {
    const [entry] = readCatalogue({ entries: [ENGLISH_ONLY] });
    expect(entry?.title).toEqual({ de: "Create a wiki page", en: "Create a wiki page" });
    const { blocks, hidden } = choicesOf([entry!], "de");
    expect(blocks.map((b) => [b.name, b.description, b.group])).toEqual([
      ["Create a wiki page", "Adds a page to the wiki.", "connections"],
    ]);
    expect(hidden).toEqual([]);
  });

  it("refuses an answer that is not a catalogue", () => {
    expect(() => readCatalogue([])).toThrow(CatalogueError);
    expect(() => readCatalogue({ entries: "x" })).toThrow(CatalogueError);
    expect(() => readCatalogue({ entries: new Array(2001).fill(NEW_ENTRY) })).toThrow(CatalogueError);
  });
});

describe("palette", () => {
  const { blocks, hidden } = choicesOf(readCatalogue({ entries: ENTRIES }), "de");

  it("offers every usable block under its plain name and counts the locked ones with their reason", () => {
    expect(blocks.map((b) => b.name)).toEqual([
      "Formular",
      "Freigabe",
      "Gleichzeitig",
      "Werte setzen",
      "E-Mail senden",
      "Kontakt angelegt",
    ]);
    expect(blocks.find((b) => b.type === "approval@1")?.kind).toBe("step");
    expect(blocks.find((b) => b.type === "parallel@1")?.template).toEqual({ branches: [{ steps: [] }, { steps: [] }] });
    expect(hidden).toEqual([{ count: 1, reason: "Sprachmodell ist nicht eingerichtet." }]);
  });

  it("shows a new catalogue entry without any change in the console", () => {
    const later = choicesOf(readCatalogue({ entries: [...ENTRIES, NEW_ENTRY] }), "de");
    const found = searchBlocks(later.blocks, "ticket");
    expect(found.map((b) => b.name)).toEqual(["Ticket schließen"]);
    expect(groupBlocks(found).map((g) => g.group)).toEqual(["connections"]);
  });

  it("groups the writing link actions that store knowledge under their own heading (ADR 0194)", () => {
    const store = { type: "nextcloud/store_note@1", kind: "action", origin: "link", addon: "nextcloud", effect: "write", tags: ["knowledge.store"], title: { en: "Store note", de: "Notiz ablegen" } };
    const reading = { ...store, type: "nextcloud/read_note@1", effect: "read", title: { en: "Read note" } };
    const plain = { ...store, type: "nextcloud/share@1", tags: [], title: { en: "Share" } };
    const { blocks } = choicesOf(readCatalogue({ entries: [store, reading, plain] }), "de");
    const groups = groupBlocks(blocks).map((g) => [g.group, g.blocks.map((b) => b.type)]);
    expect(groups).toEqual([
      ["connections", ["nextcloud/read_note@1", "nextcloud/share@1"]],
      ["knowledge", ["nextcloud/store_note@1"]],
    ]);
  });

  it("finds blocks by name, description and link, and nothing else", () => {
    expect(searchBlocks(blocks, "mail").map((b) => b.type)).toEqual(["mail/send@1"]);
    expect(searchBlocks(blocks, "NACHRICHT adresse").map((b) => b.type)).toEqual(["mail/send@1"]);
    expect(searchBlocks(blocks, "crm").map((b) => b.type)).toEqual(["crm/contact-added@1"]);
    expect(searchBlocks(blocks, "send@1")).toEqual([]);
    expect(searchBlocks(blocks, "  ")).toEqual(blocks);
  });

  it("groups the blocks in a fixed order, a connected source with its triggers and actions", () => {
    expect(groupBlocks(blocks).map((g) => [g.group, g.blocks.map((b) => b.name)])).toEqual([
      ["triggers", ["Formular"]],
      ["connections", ["Kontakt angelegt"]],
      ["connections", ["E-Mail senden"]],
      ["decisions", ["Freigabe"]],
      ["control", ["Gleichzeitig"]],
      ["data", ["Werte setzen"]],
    ]);
  });

  it("speaks the language of the page", () => {
    expect(choicesOf(readCatalogue({ entries: ENTRIES }), "en").blocks[4]?.name).toBe("Send an e-mail");
  });
});

describe("what a block does and an example of it", () => {
  const base = { type: "docs/pdf_text@1", kind: "action", origin: "provider", provider: "docs", title: { de: "PDF-Text lesen", en: "Read PDF text" } };
  const example = { title: { de: "Aus einer PDF wird Text.", en: "A PDF becomes text." }, input: { max_pages: 10 }, output: { page_count: 3 } };

  it("passes the example, effect and repeatability on in the language of the page", () => {
    const entries = readCatalogue({ entries: [{ ...base, example, effect: "read", repeatability: "safe" }] });
    const [de] = choicesOf(entries, "de").blocks;
    const [en] = choicesOf(entries, "en").blocks;
    expect(de?.example).toEqual({ title: "Aus einer PDF wird Text.", input: { max_pages: 10 }, output: { page_count: 3 } });
    expect(en?.example?.title).toBe("A PDF becomes text.");
    expect([de?.effect, de?.repeatability]).toEqual(["read", "safe"]);
  });

  it("keeps an example without an output and takes English where German is missing", () => {
    const [entry] = readCatalogue({ entries: [{ ...base, example: { title: { en: "Only English." }, input: {} } }] });
    expect(choicesOf([entry!], "de").blocks[0]?.example).toEqual({ title: "Only English.", input: {} });
  });

  it("drops a malformed example, effect or repeatability but keeps the block", () => {
    for (const bad of [
      { title: "no languages" },
      { title: { en: "x" }, input: "not an object" },
      { title: { en: "x" }, output: { big: "x".repeat(5000) } },
    ]) {
      const entries = readCatalogue({ entries: [{ ...base, example: bad, effect: "delete", repeatability: "often" }] });
      expect(entries).toHaveLength(1);
      const [block] = choicesOf(entries, "de").blocks;
      expect(block?.example).toBeUndefined();
      expect(block?.effect).toBeUndefined();
      expect(block?.repeatability).toBeUndefined();
    }
  });

  it("reads the errors of a block and leaves out those that are not plain", () => {
    const errors = [
      { code: "docs.not_pdf", title: { de: "Die Datei ist keine PDF-Datei.", en: "The file is no PDF file." }, next: { de: "Nur PDF-Anhänge weitergeben.", en: "Pass on PDF attachments only." } },
      { code: "x", title: "plain" },
    ];
    const [block] = choicesOf(readCatalogue({ entries: [{ ...base, errors }] }), "de").blocks;
    expect(block?.errors).toEqual([{ code: "docs.not_pdf", title: "Die Datei ist keine PDF-Datei.", next: "Nur PDF-Anhänge weitergeben." }]);
  });

  it("has an example for the blocks the server describes, in the catalogue flow-api serves", () => {
    const blocks = choicesOf(readCatalogue(catalogue), "de").blocks;
    const named = (type: string) => blocks.find((b) => b.type === type && b.kind === "step") ?? blocks.find((b) => b.type === type);
    expect(named("docs/pdf_text@1")?.example?.output).toHaveProperty("pages");
    expect(named("approval@1")?.example?.input).toHaveProperty("assignees");
    expect(named("switch@1")?.example?.output).toBeUndefined();
    expect(named("notify@1")?.effect).toBe("send");
    expect(named("llm@1")?.repeatability).toBe("safe");
  });
});
