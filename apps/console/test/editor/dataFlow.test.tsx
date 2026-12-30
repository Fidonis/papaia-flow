// Every block shows what it needs and where its data comes from: fields of
// `anyOf` groups and nested values appear in the form, optional fields stand
// under "Weitere Einstellungen" (open, never an expert switch), the value
// picker offers the outputs of earlier steps with their origin, and the form
// lists what a step passes on and which later steps read it. Run against the
// catalogue as flow-api serves it (fixtures/catalogue.json).
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { choicesOf, readCatalogue } from "../../src/editor/catalog";
import { Editor } from "../../src/editor/Editor";
import { readCondition, writeCondition } from "../../src/editor/branch";
import { checkDefinition, fieldsOf, outputsOf, preview, stepPath, usagesOf, valuesBefore } from "../../src/editor/form";
import { StepForm } from "../../src/editor/StepForm";
import { stepFromBlock, type BlockChoice, type Definition } from "../../src/editor/structure";
import catalogue from "../fixtures/catalogue.json";

afterEach(cleanup);

const ENTRIES = readCatalogue(catalogue);
const { blocks: BLOCKS } = choicesOf(ENTRIES, "de");
const block = (type: string): BlockChoice => {
  const found = BLOCKS.find((b) => b.type === type);
  if (found === undefined) {
    throw new Error(`no block ${type}`);
  }
  return found;
};

function workflow(steps: unknown[], triggers: unknown[] = [{ id: "start", type: "manual@1" }]): Definition {
  return { apiVersion: "flow.papaia/v1beta1", kind: "Workflow", metadata: { name: "x", folder: "office" }, spec: { triggers, steps } };
}

// A file is stored, its text read, and the text handed to a model.
const READING = workflow([
  { id: "put", type: "artifact.put@1", title: "Anhang holen" },
  { id: "text", type: "docs/pdf_text@1", title: "PDF-Text lesen" },
  { id: "ask", type: "llm@1", title: "Rechnung verstehen", model: "standard", prompt: "Lies: ${steps.text.output.pages}" },
]);

function form(name: string): HTMLElement {
  return screen.getByRole("form", { name: `Einstellungen für ${name}` });
}

describe("fields the form used to leave out", () => {
  it("shows the file of PDF-Text lesen, given as a file or as content, and asks for one of them", () => {
    const fields = fieldsOf(block("docs/pdf_text@1").schema, "de");
    const file = fields.find((f) => f.name === "artifact");
    expect(file).toMatchObject({ kind: "reference", label: "Datei", accepts: "file", level: "main" });
    expect(file?.group?.preferred).toBe("artifact");
    expect(fields.find((f) => f.name === "content")).toMatchObject({ label: "Inhalt direkt angeben (Base64)", level: "more" });
    const problems = checkDefinition(READING, BLOCKS, "de").filter((p) => p.step === "text");
    expect(problems.map((p) => [p.code, p.field])).toEqual([["FLOW-REQUIRED-MISSING", "artifact"]]);

    render(<StepForm lang="de" step="PDF-Text lesen" title="" fields={fields} values={{}} problems={[]} focus={null} onApply={vi.fn()} onCancel={vi.fn()} />);
    const box = form("PDF-Text lesen");
    const control = box.querySelector('[id$="-f-artifact"]');
    expect(control).not.toBeNull();
    // In the first part of the form, not under "Weitere Einstellungen".
    expect(control?.closest("details")).toBeNull();
    expect(within(box).getByRole("button", { name: "Datei aus einem früheren Schritt wählen …" })).toBeTruthy();
    expect(within(box).getByText(/Eine dieser Angaben genügt: Datei · Inhalt direkt angeben/)).toBeTruthy();
    expect(within(box).queryByText(/nichts weiter nötig/)).toBeNull();
  });

  it("takes a file of an earlier step or its Base64 text in a file field of another system's action", async () => {
    const schema = {
      type: "object",
      required: ["file_base64", "filename"],
      properties: {
        file_base64: { type: "string", contentEncoding: "base64", maxLength: 139810136, "x-accepts": "file" },
        filename: { type: "string" },
      },
    };
    const file = { reference: "${steps.put.output}", label: "Anhang", sample: "…", file: true };
    const words = { reference: "${steps.text.output.pages}", label: "Seiten", sample: "…" };
    for (const [lang, label, help] of [
      ["de", "Datei", "Eine Datei aus einem früheren Schritt wählen oder ihren Inhalt als Base64-Text eingeben."],
      ["en", "File", "Choose a file from an earlier step or enter its content as Base64 text."],
    ] as const) {
      expect(fieldsOf(schema, lang)[0]).toMatchObject({ kind: "value", accepts: "file", label, help, required: true, level: "main" });
    }
    const user = userEvent.setup();
    const onApply = vi.fn();
    render(<StepForm lang="de" step="Ablegen" title="" fields={fieldsOf(schema, "de")} values={{ filename: "a.pdf" }} sources={[words, file]} problems={[]} focus={null} onApply={onApply} onCancel={vi.fn()} />);
    const box = form("Ablegen");
    await user.click(within(box).getByRole("button", { name: "Wert für „Datei“ wählen …" }));
    const offered = within(within(box).getByRole("group", { name: "Werte für „Datei“" })).getAllByRole("listitem");
    expect(offered[0]?.textContent).toContain("Anhang");
    await user.click(within(offered[0] as HTMLElement).getByRole("button"));
    expect((box.querySelector('[id$="-f-file_base64"]') as HTMLInputElement).value).toBe("Anhang");
    await user.click(within(box).getByRole("button", { name: /Übernehmen/ }));
    expect(JSON.stringify(onApply.mock.calls[0])).toContain('"file_base64":"${steps.put.output}"');

    await user.click(within(box).getByRole("button", { name: "Festen Wert für „Datei“ eingeben" }));
    await user.type(box.querySelector('[id$="-f-file_base64"]') as HTMLElement, "MTIz");
    await user.click(within(box).getByRole("button", { name: /Übernehmen/ }));
    expect(JSON.stringify(onApply.mock.calls[1])).toContain('"file_base64":"MTIz"');
  });

  it("shows optional nested values: parameters, headers, a body and attachments", () => {
    for (const [type, name, kind] of [
      ["sql/query@1", "params", "json"],
      ["http/request@1", "headers", "pairs"],
      ["http/request@1", "json", "value"],
      ["mail/send@1", "attachments", "json"],
    ] as const) {
      const fields = fieldsOf(block(type).schema, "de");
      expect(fields.find((f) => f.name === name), `${type} ${name}`).toMatchObject({ kind, level: "more" });
      render(<StepForm lang="de" step={type} title="" fields={fields} values={{}} problems={[]} focus={null} onApply={vi.fn()} onCancel={vi.fn()} />);
      const box = form(type);
      const control = box.querySelector<HTMLElement>(`[id$="-f-${name}"]`);
      // Optional and without a value of the block's own: shown with the inputs, never folded away.
      expect(control, `${type} ${name}`).not.toBeNull();
      expect(control?.closest("[hidden]") ?? null, `${type} ${name}`).toBeNull();
      cleanup();
    }
  });

  it("takes a header name with dashes and a fixed payload, values and data", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    const fields = fieldsOf(block("http/request@1").schema, "de");
    render(<StepForm lang="de" step="Anfrage" title="" fields={fields} values={{ method: "POST" }} problems={[]} focus={null} onApply={onApply} onCancel={vi.fn()} />);
    const box = form("Anfrage");
    await user.type(box.querySelector('[id$="-f-headers"]') as HTMLElement, "X-Api-Key = abc");
    await user.click(box.querySelector('[id$="-f-json"]') as HTMLElement);
    await user.paste('{"status":"ok"}');
    await user.click(within(box).getByRole("button", { name: "Übernehmen" }));
    expect(onApply.mock.calls[0]?.[1]).toMatchObject({ headers: { "X-Api-Key": "abc" }, json: { status: "ok" } });
    cleanup();

    const mqtt = vi.fn();
    render(
      <StepForm lang="de" step="Senden" title="" fields={fieldsOf(block("mqtt/publish@1").schema, "de")} values={{ topic: "halle/2" }} problems={[]} focus={null} onApply={mqtt} onCancel={vi.fn()} />,
    );
    await user.type(form("Senden").querySelector('[id$="-f-payload"]') as HTMLElement, "an");
    await user.click(within(form("Senden")).getByRole("button", { name: "Übernehmen" }));
    expect(mqtt.mock.calls[0]?.[1]).toMatchObject({ topic: "halle/2", payload: "an" });
    cleanup();

    const modbus = vi.fn();
    render(
      <StepForm
        lang="de"
        step="Schreiben"
        title=""
        fields={fieldsOf(block("modbus/write@1").schema, "de")}
        values={{ table: "holding", address: 100 }}
        problems={[]}
        focus={null}
        onApply={modbus}
        onCancel={vi.fn()}
      />,
    );
    await user.type(form("Schreiben").querySelector('[id$="-f-values"]') as HTMLElement, "1500, 7");
    await user.click(within(form("Schreiben")).getByRole("button", { name: "Übernehmen" }));
    expect(modbus.mock.calls[0]?.[1]).toMatchObject({ values: [1500, 7] });
  });
});

describe("the outputs of the catalogue", () => {
  it("keeps the output schema of an action, not only of a trigger", () => {
    const pdf = ENTRIES.find((e) => e.type === "docs/pdf_text@1");
    expect(Object.keys((pdf?.output?.properties ?? {}) as object).sort()).toEqual(["page_count", "pages", "truncated"]);
    expect(block("docs/pdf_text@1").output).toBeDefined();
    // Built-in steps declare theirs too.
    expect(Object.keys((block("llm@1").output?.properties ?? {}) as object)).toContain("text");
    expect(block("artifact.put@1").output?.["x-kind"]).toBe("file");
  });
});

describe("values of earlier steps (value picker)", () => {
  it("offers the outputs of earlier steps with their origin, never its own or later ones", () => {
    const values = valuesBefore(READING, "text", BLOCKS, "de");
    const file = values.find((s) => s.reference === "${steps.put.output}");
    expect(file).toMatchObject({ label: "Datei aus Schritt „Anhang holen“", file: true, group: "Schritt „Anhang holen“" });
    expect(values.some((s) => s.reference.includes("steps.text."))).toBe(false);
    expect(values.some((s) => s.reference.includes("steps.ask."))).toBe(false);
    const later = valuesBefore(READING, "ask", BLOCKS, "de");
    expect(later.find((s) => s.reference === "${steps.text.output.pages}")?.label).toBe("Text je Seite aus Schritt „PDF-Text lesen“");
    expect(preview("Datei: ${steps.put.output.size}", later)).toBe("Datei: 2048");
  });

  it("names the id of the start and who started it in words, and previews them", () => {
    const values = valuesBefore(READING, "text", BLOCKS, "de");
    expect(values.find((s) => s.reference === "${trigger.id}")).toMatchObject({ label: "Kennung des Starts", group: "Auslöser" });
    expect(values.find((s) => s.reference === "${trigger.started_by}")?.label).toBe("Gestartet von");
    expect(preview("erledigt/mail-${trigger.id}.txt", values)).toBe("erledigt/mail-4711.txt");
  });

  it("offers the item of a loop, not the steps of another case, and errors in the error path", () => {
    const flow = workflow([
      { id: "rows", type: "sql/query@1", title: "Zeilen lesen", input: { statement: "select 1" } },
      {
        id: "each",
        type: "for@1",
        title: "Für jede Zeile",
        items: "${steps.rows.output.rows}",
        steps: [
          {
            id: "check",
            type: "switch@1",
            cases: [{ when: "${item.n > 1}", steps: [{ id: "big", type: "set@1", values: { size: "gross" } }] }],
            default: [{ id: "small", type: "set@1", values: { size: "klein" } }],
          },
          { id: "after", type: "set@1", values: { done: "ja" } },
        ],
      },
      { id: "guard", type: "try@1", steps: [{ id: "send", type: "mail/send@1", input: { to: ["a@example.test"], subject: "x" } }], catch: [{ id: "tell", type: "set@1", values: { note: "x" } }] },
    ]);
    const inSmall = valuesBefore(flow, "small", BLOCKS, "de").map((s) => s.reference);
    expect(inSmall).toContain("${item}");
    expect(inSmall).toContain("${steps.rows.output.rows}");
    expect(inSmall).not.toContain("${steps.big.output.size}");
    const after = valuesBefore(flow, "after", BLOCKS, "de");
    // A step of a case may not have run.
    expect(after.find((s) => s.reference === "${steps.big.output.size}")?.optional).toBe(true);
    expect(after.find((s) => s.reference === "${item}")?.label).toBe("Aktuelles Element der Schleife „Für jede Zeile“");
    expect(valuesBefore(flow, "rows", BLOCKS, "de").some((s) => s.reference.startsWith("${item"))).toBe(false);
    const caught = valuesBefore(flow, "tell", BLOCKS, "de");
    expect(caught.find((s) => s.reference === "${steps.send.error}")).toMatchObject({ optional: true });
  });

  it("lists the outputs of a step with the later steps that read them", () => {
    const outputs = outputsOf(READING, "text", BLOCKS, "de");
    expect(outputs.map((o) => o.reference)).toEqual(["${steps.text.output.page_count}", "${steps.text.output.pages}", "${steps.text.output.truncated}"]);
    expect(outputs.find((o) => o.reference.endsWith(".pages}"))?.usedIn).toEqual(["Rechnung verstehen"]);
    expect(usagesOf(READING, "text", BLOCKS).get("${steps.text.output}")).toEqual(["Rechnung verstehen"]);
    // A control step passes nothing on.
    expect(outputsOf(workflow([{ id: "w", type: "wait@1", duration: "1h" }]), "w", BLOCKS, "de")).toEqual([]);
  });
});

describe("steps with a dash in their id", () => {
  // The ids the editor gives new steps: `docs-pdf_text`, `artifact-put`, `llm-2`.
  const first = stepFromBlock(workflow([]), block("artifact.put@1"));
  const one = workflow([first]);
  const reader = stepFromBlock(one, block("docs/pdf_text@1"));
  const two = workflow([first, reader]);
  const model = stepFromBlock(workflow([first, reader, { id: "llm", type: "llm@1" }]), block("llm@1"));
  const approval = stepFromBlock(two, block("approval@1"));

  it("are read by index, as the expression language needs it", () => {
    expect([first.id, reader.id, model.id, approval.id]).toEqual(["artifact-put", "docs-pdf_text", "llm-2", "approval"]);
    expect(stepPath("docs-pdf_text")).toBe("steps['docs-pdf_text']");
    expect(stepPath("approval")).toBe("steps.approval");
    const flow = workflow([first, reader, { ...model, model: "standard", prompt: "Lies: ${steps['docs-pdf_text'].output.pages}" }]);
    const before = valuesBefore(flow, "llm-2", BLOCKS, "de").map((s) => s.reference);
    expect(before).toContain("${steps['docs-pdf_text'].output.pages}");
    expect(before).toContain("${steps['artifact-put'].output}");
    expect(before.some((r) => /steps\.[a-z0-9_]+-/.test(r))).toBe(false);
    // Read by index, the output counts as used and the reference as present.
    expect(outputsOf(flow, "docs-pdf_text", BLOCKS, "de").find((o) => o.reference.endsWith(".pages}"))?.usedIn).toHaveLength(1);
    expect(checkDefinition(flow, BLOCKS, "de").filter((p) => p.code === "FLOW-REF-MISSING")).toEqual([]);
    const missing = workflow([{ ...model, model: "standard", prompt: "${steps['gone-away'].output.text}" }]);
    expect(checkDefinition(missing, BLOCKS, "de").find((p) => p.code === "FLOW-REF-MISSING")?.values.value).toBe("steps['gone-away'].output.text");
    // A condition on such a step is read back as one.
    const when = writeCondition({ subject: "steps['docs-pdf_text'].output.page_count", comparison: "gt", value: "2" });
    expect(when).toBe("${steps['docs-pdf_text'].output.page_count > 2}");
    expect(readCondition(when ?? "")).toEqual({ subject: "steps['docs-pdf_text'].output.page_count", comparison: "gt", value: "2" });
  });
});

describe("the data of a model's prompt (pairs)", () => {
  it("takes a picked value per row, names its origin and keeps fixed rows", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    const sources = valuesBefore(READING, "ask", BLOCKS, "de");
    const pages = sources.find((s) => s.reference === "${steps.text.output.pages}");
    expect(pages).toBeDefined();
    const fields = fieldsOf(block("llm@1").schema, "de");
    expect(fields.find((f) => f.name === "input")).toMatchObject({ kind: "pairs", label: "Daten für die Anweisung" });
    render(
      <StepForm
        lang="de"
        step="Rechnung verstehen"
        title=""
        fields={fields}
        values={{ model: "standard", prompt: "Lies die Rechnung." }}
        problems={[]}
        focus={null}
        sources={sources}
        onApply={onApply}
        onCancel={vi.fn()}
      />,
    );
    const box = form("Rechnung verstehen");
    const input = box.querySelector('[id$="-f-input"]') as HTMLTextAreaElement;
    await user.type(input, "kunde = Huber{enter}seiten =");
    const insert = within(box).getByRole("button", { name: "Wert in „Daten für die Anweisung“ einfügen …" });
    await user.click(insert);
    await user.click(within(box).getByRole("button", { name: new RegExp(`^${pages!.label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`) }));
    expect(input.value).toBe("kunde = Huber\nseiten = ${steps.text.output.pages}");
    expect(box.querySelector('[id$="-f-input-origin"]')?.textContent).toBe(`Kommt aus: ${pages!.origin}`);
    // Without a row waiting for its value, the picked value gets a row of its own.
    await user.click(insert);
    await user.click(within(box).getByRole("button", { name: new RegExp(`^${pages!.label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`) }));
    expect(input.value).toBe("kunde = Huber\nseiten = ${steps.text.output.pages}\npages = ${steps.text.output.pages}");
    await user.click(within(box).getByRole("button", { name: "Übernehmen" }));
    expect(onApply.mock.calls[0]?.[1]).toMatchObject({
      input: { kunde: "Huber", seiten: "${steps.text.output.pages}", pages: "${steps.text.output.pages}" },
    });
  });
});

describe("the step form in the editor", () => {
  it("picks the file of an earlier step, names its origin and has no expert settings", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn<(definition: Definition) => void>();
    render(<Editor lang="de" initial={READING} blocks={BLOCKS} onChange={onChange} lockedBy={null} />);
    const jumps = within(screen.getByRole("region", { name: /Probleme/ })).getAllByRole("button", { name: "Zum Feld" });
    // The first problem is the content of "Anhang holen", the second the file of "PDF-Text lesen".
    await user.click(jumps[1]!);
    const box = form("PDF-Text lesen");
    expect(within(box).queryByText(/Experteneinstellungen/)).toBeNull();
    await user.click(within(box).getByRole("button", { name: "Datei aus einem früheren Schritt wählen …" }));
    const picker = within(box).getByRole("group", { name: "Werte für „Datei“" });
    expect(within(picker).getByText("Schritt „Anhang holen“")).toBeTruthy();
    await user.click(within(picker).getByRole("button", { name: /^Datei aus Schritt „Anhang holen“/ }));
    expect((box.querySelector('[id$="-f-artifact"]') as HTMLInputElement).value).toBe("Datei aus Schritt „Anhang holen“");
    expect(box.querySelector('[id$="-f-artifact-origin"]')?.textContent).toBe("Kommt aus: Datei aus Schritt „Anhang holen“");
    // What the step passes on, and where it is read.
    const outputs = within(box).getByRole("region", { name: "Das liefert dieser Schritt" });
    expect(within(outputs).getByText("verwendet in „Rechnung verstehen“")).toBeTruthy();
    await user.click(within(box).getByRole("button", { name: "Übernehmen" }));
    const saved = onChange.mock.calls.at(-1)?.[0] as { spec: { steps: { input?: unknown }[] } };
    expect(saved.spec.steps[1]?.input).toEqual({ artifact: "${steps.put.output}" });
  });
});

describe("what a step of set values delivers", () => {
  it("lists the names under „Werte“ as they are typed", async () => {
    const user = userEvent.setup();
    const initial: Definition = {
      apiVersion: "flow.papaia/v1beta1",
      kind: "Workflow",
      metadata: { name: "set-values" },
      spec: { triggers: [{ id: "form", type: "form@1" }], steps: [{ id: "keep", type: "set@1", title: "Merken", values: {} }] },
    };
    render(<Editor lang="de" initial={initial} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} />);
    await user.click(screen.getByRole("button", { name: "Aktionen für Merken" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const box = form("Merken");
    await user.type(within(box).getByRole("textbox", { name: "Werte" }), "kunde = Huber{Enter}betrag = 12");
    const outputs = within(box).getByRole("region", { name: "Das liefert dieser Schritt" });
    expect(within(outputs).getByText("kunde")).toBeTruthy();
    expect(within(outputs).getByText("betrag")).toBeTruthy();
  });
});

describe("settings rarely set and the models of the installation", () => {
  it("keeps copy, blind copy and the other rare settings of a mail behind „weitere Angaben“", async () => {
    const user = userEvent.setup();
    const initial = workflow([{ id: "mail", type: "mail/send@1", title: "Bestätigung", input: { to: ["a@example.test"], subject: "Hallo", text: "Danke." } }]);
    render(<Editor lang="de" initial={initial} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} />);
    await user.click(screen.getByRole("button", { name: "Aktionen für Bestätigung" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const box = form("Bestätigung");
    const more = within(box).getByRole("button", { name: /^\d+ weitere Angaben$/ });
    expect(within(box).queryByRole("textbox", { name: "Kopie an" })).toBeNull();
    await user.click(more);
    expect(within(box).getByRole("textbox", { name: "Kopie an" })).toBeTruthy();
    expect(within(box).getByRole("textbox", { name: "Antwort auf" })).toBeTruthy();
    // No field is named by its key.
    for (const key of ["cc", "bcc", "reply_to", "in_reply_to", "html", "attachments"]) {
      expect(within(box).queryByText(key, { exact: true })).toBeNull();
    }
    // Sending a mail needs a connection of the mail provider; the folder has none.
    expect(within(box).getByText(/^Keine passende Verbindung in diesem Ordner/)).toBeTruthy();
    // Only who manages connections is sent there.
    expect(within(box).queryByRole("link", { name: "Verbindungen einrichten" })).toBeNull();
  });

  it("sends who manages connections from a step without one to them", async () => {
    const user = userEvent.setup();
    const initial = workflow([{ id: "mail", type: "mail/send@1", title: "Bestätigung", input: { to: ["a@example.test"], subject: "Hallo", text: "Danke." } }]);
    render(<Editor lang="de" initial={initial} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} manageConnections />);
    await user.click(screen.getByRole("button", { name: "Aktionen für Bestätigung" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const box = form("Bestätigung");
    expect(within(box).getByText(/^Keine passende Verbindung in diesem Ordner\. Legen Sie eine/)).toBeTruthy();
    expect(within(box).getByRole("link", { name: "Verbindungen einrichten" }).getAttribute("href")).toBe("/admin/connections");
  });

  it("names what reading a PDF passes on in words, and asks for no connection", async () => {
    const user = userEvent.setup();
    render(<Editor lang="de" initial={READING} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} />);
    await user.click(screen.getByRole("button", { name: "Aktionen für PDF-Text lesen" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const box = form("PDF-Text lesen");
    const outputs = within(box).getByRole("region", { name: "Das liefert dieser Schritt" });
    expect(within(outputs).getByText(/^Anzahl Seiten/)).toBeTruthy();
    // What an output means and its example open on demand (feedback 2026-12-30).
    const pages = within(outputs).getByRole("button", { name: "Hilfe zu „Anzahl Seiten“" });
    const about = document.getElementById(pages.getAttribute("aria-controls") ?? "")!;
    expect(about.hidden).toBe(true);
    expect(about.textContent).toContain("Beispiel: 3");
    await user.click(pages);
    expect(about.hidden).toBe(false);
    expect(within(outputs).queryByText(/\(Beispiel:/)).toBeNull();
    // The block's example, too, stands behind its "i".
    const example = within(box).getByRole("button", { name: "Hilfe zu „Beispiel“" });
    expect(document.getElementById(example.getAttribute("aria-controls") ?? "")!.hidden).toBe(true);
    for (const key of ["pages", "page_count", "truncated"]) {
      expect(within(box).queryByText(new RegExp(`^${key}\\b`))).toBeNull();
    }
    expect(within(box).queryByText(/Keine passende Verbindung/)).toBeNull();
  });

  it("offers the models of the installation at „Modell“ and keeps free text", async () => {
    const raw = structuredClone(catalogue) as unknown as { entries: { type: string; input_schema?: { properties?: Record<string, Record<string, unknown>> } }[] };
    const model = raw.entries.find((e) => e.type === "llm@1")?.input_schema?.properties?.model;
    if (model !== undefined) {
      model["x-suggestions"] = ["eu-large", "local-small"];
    }
    const { blocks } = choicesOf(readCatalogue(raw), "de");
    const user = userEvent.setup();
    render(<Editor lang="de" initial={READING} blocks={blocks} onChange={vi.fn()} lockedBy={null} />);
    await user.click(screen.getByRole("button", { name: "Aktionen für Rechnung verstehen" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const field = within(form("Rechnung verstehen")).getByRole("combobox", { name: "Modell" }) as HTMLInputElement;
    expect(field.value).toBe("standard");
    const offered = document.getElementById(field.getAttribute("list") ?? "");
    expect([...(offered?.querySelectorAll("option") ?? [])].map((o) => o.getAttribute("value"))).toEqual(["eu-large", "local-small"]);
  });
});
