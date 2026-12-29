// FLO-05-A1, A5, A6: every block of the catalogue opens a form generated
// from its schema (the built-in blocks, the shipped providers and the add-on
// links K1 and K2, as flow-api serves them: fixtures/catalogue.json, kept
// current by `make check-catalogue-fixture`); required fields stand in the
// standard view with label and help in both languages, the others under
// "Weitere Einstellungen", open; the value picker inserts a valid reference with its example;
// the schedule form writes the rule the provider runs in local time.
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { choicesOf, readCatalogue } from "../../src/editor/catalog";
import { Editor } from "../../src/editor/Editor";
import { checkDefinition, fieldsOf, missingTexts, preview, propertyTitles, sourcesOf, withValues } from "../../src/editor/form";
import { fromConfig, problemOf, ruleText, toConfig } from "../../src/editor/schedule";
import { StepForm } from "../../src/editor/StepForm";
import type { BlockChoice, Definition } from "../../src/editor/structure";
import catalogue from "../fixtures/catalogue.json";
import weekdays from "../fixtures/schedule-weekdays.json";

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

function workflow(triggers: unknown[], steps: unknown[]): Definition {
  return { apiVersion: "flow.papaia/v1beta1", kind: "Workflow", metadata: { name: "x", folder: "office" }, spec: { triggers, steps } };
}

describe("the example of a trigger", () => {
  it("names what the trigger hands on by its titles, never by its keys", () => {
    const b = block("files/new_file@1");
    render(
      <StepForm
        lang="de"
        step={b.name}
        title=""
        fields={fieldsOf(b.schema, "de")}
        values={{}}
        problems={[]}
        focus={null}
        example={b.example}
        outputTitles={propertyTitles(b.output, "de")}
        onApply={vi.fn()}
        onCancel={vi.fn()}
      />,
    );
    // The example stands behind its "i" (feedback 2026-12-30).
    const out = screen.getByRole("table", { name: "Das kommt heraus", hidden: true });
    expect(within(out).getByText("Pfad")).toBeTruthy();
    expect(within(out).getByText("Größe in Byte")).toBeTruthy();
    expect(within(out).queryByText("path")).toBeNull();
    expect(within(out).queryByText("mtime_ns")).toBeNull();
  });
});

describe("a form for every block of the catalogue (FLO-05-A1)", () => {
  it("reads every entry: built-in, shipped and both links", () => {
    expect(ENTRIES).toHaveLength(catalogue.entries.length);
    expect(ENTRIES.filter((e) => e.origin === "builtin")).toHaveLength(32);
    expect(ENTRIES.filter((e) => e.origin === "link").map((e) => e.link).sort()).toEqual(["paperless", "paperless", "paperless", "paperless", "qdrant", "qdrant"]);
    for (const entry of ENTRIES) {
      expect(entry.schema, entry.type).toBeDefined();
    }
  });

  it.each(ENTRIES.map((e) => [e.type, e] as const))("%s opens its generated form", (_type, entry) => {
    expect(missingTexts(entry.schema)).toEqual([]);
    for (const lang of ["de", "en"] as const) {
      const fields = fieldsOf(entry.schema, lang);
      for (const field of fields.filter((f) => f.required)) {
        expect(field.label, `${entry.type} ${field.name}`).not.toBe(field.name);
        expect(field.help).not.toBe("");
      }
    }
    const fields = fieldsOf(entry.schema, "de");
    const onApply = vi.fn();
    const schedule = entry.type.startsWith("schedule/cron@");
    render(
      <StepForm lang="de" step={entry.title.de} title="" fields={fields} values={{}} problems={[]} focus={null} schedule={schedule} onApply={onApply} onCancel={vi.fn()} />,
    );
    const form = screen.getByRole("form", { name: `Einstellungen für ${entry.title.de}` });
    const presets = form.querySelector<HTMLElement>('[id$="-presets"]');
    for (const field of fields.filter((f) => !(schedule && (f.name === "cron" || f.name === "timezone")))) {
      const control = form.querySelector(`[id$="-f-${field.name}"]`);
      expect(control, `${entry.type} ${field.name}`).not.toBeNull();
      // Required and main fields first; only optional ones the block fills itself wait behind
      // "n weitere Angaben, wie vorgegeben" (ADR 0213).
      expect(presets?.contains(control) ?? false, `${entry.type} ${field.name}`).toBe(!field.required && field.level !== "main" && (field.preset === true || field.rare === true));
      if (field.kind === "reference") {
        expect((control as HTMLInputElement).readOnly).toBe(true);
        const name = field.accepts === "file" ? "Datei aus einem früheren Schritt wählen …" : `Wert für „${field.label}“ wählen …`;
        expect(within(form).getAllByRole("button", { name }).length).toBeGreaterThan(0);
      }
    }
    if (presets !== null) {
      // A real button whose name is its visible text.
      const toggle = within(form).getByRole("button", { name: /^\d+ weitere Angaben?(, wie vorgegeben)?$/ });
      expect(toggle.getAttribute("aria-expanded")).toBe("false");
      expect(toggle.getAttribute("aria-label")).toBeNull();
    }
    expect(within(form).queryByText(/Weitere Einstellungen/)).toBeNull();
    expect(within(form).queryByText(/Experteneinstellungen/)).toBeNull();
  });

  it("writes the settings of a built-in block on the step and never its id or type", () => {
    const approval = block("approval@1");
    expect(approval.template).toEqual({ outcomes: ["approve", "reject"] });
    const start = workflow([{ id: "start", type: "manual@1" }], [{ id: "approval", type: "approval@1", outcomes: ["approve", "reject"] }]);
    const next = withValues(start, "approval", "step", { assignees: { roles: ["leads"] }, id: "other", due: "2d" }, ["assignees", "due"]);
    expect((next.spec as { steps: unknown[] }).steps[0]).toEqual({
      id: "approval",
      type: "approval@1",
      outcomes: ["approve", "reject"],
      assignees: { roles: ["leads"] },
      due: "2d",
    });
    expect(checkDefinition(next, BLOCKS, "de")).toEqual([]);
    expect(checkDefinition(start, BLOCKS, "de").map((p) => p.field)).toEqual(["assignees"]);
  });

  it("takes an empty object as given, as flow-api does, unless it names who decides or is notified", () => {
    const steps = [
      { id: "go-on", type: "set@1", values: {} },
      { id: "approval", type: "approval@1", outcomes: ["approve", "reject"], assignees: {} },
      { id: "notify", type: "notify@1", to: {}, text: "Hallo" },
    ];
    const found = checkDefinition(workflow([{ id: "start", type: "manual@1" }], steps), BLOCKS, "de").filter((p) => p.code === "FLOW-REQUIRED-MISSING");
    expect(found.map((p) => `${p.step}/${p.field ?? ""}`)).toEqual(["approval/assignees", "notify/to"]);
  });

  it("gives the instruction of a model several lines and a short field one", async () => {
    const user = userEvent.setup();
    const start = workflow([{ id: "start", type: "manual@1" }], [{ id: "ask", type: "llm@1", input: {} }]);
    render(<Editor lang="de" initial={start} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} />);
    await user.click(screen.getAllByRole("button", { name: "Zum Feld" })[0]!);
    const form = screen.getByRole("form", { name: /Einstellungen für/ });
    for (const summary of form.querySelectorAll("summary")) {
      await user.click(summary);
    }
    expect(within(form).getByRole("textbox", { name: "Auftrag" }).tagName).toBe("TEXTAREA");
    expect(within(form).getByRole("textbox", { name: "Rahmen" }).tagName).toBe("TEXTAREA");
    expect(within(form).getByRole("textbox", { name: "Modell" }).tagName).toBe("INPUT");
  });

  it("sets a person or a group, named values and a duration without an expression", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    const fields = [...fieldsOf(block("approval@1").schema, "de"), ...fieldsOf(block("set@1").schema, "de")];
    render(<StepForm lang="de" step="Freigabe" title="" fields={fields} values={{}} problems={[]} focus={null} onApply={onApply} onCancel={vi.fn()} />);
    const form = screen.getByRole("form", { name: "Einstellungen für Freigabe" });
    await user.selectOptions(within(form).getByRole("combobox", { name: "Art von „Wer entscheidet“" }), "Gruppe");
    // A field with suggestions of the directory is a combobox (round 2, no. 4).
    await user.type(within(form).getByRole("combobox", { name: "Wer entscheidet" }), "team-lead");
    await user.type(within(form).getByRole("textbox", { name: "Mögliche Entscheidungen" }), "ja, nein");
    await user.type(within(form).getByRole("textbox", { name: "Werte" }), "status = offen{Enter}stufe = 2");
    await user.type(within(form).getByRole("textbox", { name: "Frist" }), "3");
    await user.selectOptions(within(form).getByRole("combobox", { name: "Einheit von „Frist“" }), "Arbeitstage");
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));
    expect(onApply).toHaveBeenCalledWith("", expect.objectContaining({
      // A group is a group of the directory, never a role (FL-16, FLO-30).
      assignees: { groups: ["team-lead"] },
      outcomes: ["ja", "nein"],
      values: { status: "offen", stufe: "2" },
      due: "3bd",
    }), "");
  });

  it("offers Person, Gruppe and Rolle; a role comes from the installation's list (FLO-30)", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    const fields = fieldsOf(block("approval@1").schema, "de");
    render(<StepForm lang="de" step="Freigabe" title="" fields={fields} values={{}} problems={[]} focus={null} onApply={onApply} onCancel={vi.fn()} />);
    const form = screen.getByRole("form", { name: "Einstellungen für Freigabe" });
    const kind = within(form).getByRole("combobox", { name: "Art von „Wer entscheidet“" });
    expect(within(kind).getAllByRole("option").map((o) => o.textContent)).toEqual(["Person", "Gruppe", "Rolle"]);
    await user.selectOptions(kind, "Rolle");
    // No free text for a role: the four roles of the installation with their names.
    expect(within(form).queryByRole("textbox", { name: "Wer entscheidet" })).toBeNull();
    const role = within(form).getByRole("combobox", { name: "Wer entscheidet" });
    expect(within(role).getAllByRole("option").map((o) => [o.getAttribute("value"), o.textContent])).toEqual([
      ["", "Bitte wählen"],
      ["flow-member", "Mitglied"],
      ["flow-author", "Autorin oder Autor"],
      ["flow-reviewer", "Prüferin oder Prüfer"],
      ["flow-admin", "Verwaltung"],
    ]);
    await user.selectOptions(role, "flow-reviewer");
    await user.type(within(form).getByRole("textbox", { name: "Mögliche Entscheidungen" }), "ja, nein");
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));
    expect(onApply).toHaveBeenCalledWith("", expect.objectContaining({ assignees: { roles: ["flow-reviewer"] } }), "");
  });

  it("names the outcomes in words and stores their short names (round 2, no. 6)", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    const fields = fieldsOf(block("approval@1").schema, "de");
    render(
      <StepForm lang="de" step="Freigabe" title="" fields={fields} values={{ assignees: { roles: ["flow-reviewer"] }, outcomes: ["approve", "reject"] }} problems={[]} focus={null} onApply={onApply} onCancel={vi.fn()} />,
    );
    const form = screen.getByRole("form", { name: "Einstellungen für Freigabe" });
    const field = within(form).getByRole("textbox", { name: "Mögliche Entscheidungen" }) as HTMLInputElement;
    expect(field.value).toBe("Genehmigen, Ablehnen");
    await user.clear(field);
    await user.type(field, "Freigeben, Ablehnen, Rückfrage");
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));
    expect(onApply).toHaveBeenCalledWith("", expect.objectContaining({ outcomes: ["approve", "reject", "rueckfrage"] }), "");
  });

  it("shows a stored group and a stored role in their own kind", () => {
    const fields = fieldsOf(block("approval@1").schema, "de");
    const shownKind = (values: Record<string, unknown>): string => {
      const { unmount } = render(
        <StepForm lang="de" step="Freigabe" title="" fields={fields} values={values} problems={[]} focus={null} onApply={vi.fn()} onCancel={vi.fn()} />,
      );
      const kind = screen.getByRole("combobox", { name: "Art von „Wer entscheidet“" }) as HTMLSelectElement;
      const value = kind.value;
      unmount();
      return value;
    };
    expect(shownKind({ assignees: { groups: ["/sales/clerk"] }, outcomes: ["ja"] })).toBe("groups");
    expect(shownKind({ assignees: { roles: ["flow-reviewer"] }, outcomes: ["ja"] })).toBe("roles");
    expect(shownKind({ assignees: { persons: ["P-ben"] }, outcomes: ["ja"] })).toBe("persons");
  });

  it("names an assignee flow-api does not know at the field, in plain words", () => {
    const fields = fieldsOf(block("approval@1").schema, "de");
    const problems = [
      { code: "FLOW-APPROVAL-ASSIGNEE-UNKNOWN" as const, step: "approval", field: "assignees", values: { step: "Freigabe", kind: "Gruppe", name: "flow-prüfung" } },
    ];
    render(
      <StepForm
        lang="de"
        step="Freigabe"
        title=""
        fields={fields}
        values={{ assignees: { groups: ["flow-prüfung"] }, outcomes: ["ja"] }}
        problems={problems}
        focus={null}
        onApply={vi.fn()}
        onCancel={vi.fn()}
      />,
    );
    const form = screen.getByRole("form", { name: "Einstellungen für Freigabe" });
    expect(within(form).getByText(/Gruppe „flow-prüfung“/)).toBeTruthy();
    expect(within(form).queryByText(/FLOW-APPROVAL/)).toBeNull();
  });

  it("refuses a bad person, a bad pair and a bad duration in plain words", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    const fields = [...fieldsOf(block("notify@1").schema, "de"), ...fieldsOf(block("set@1").schema, "de"), ...fieldsOf(block("wait@1").schema, "de")];
    render(<StepForm lang="de" step="Schritt" title="" fields={fields} values={{}} problems={[]} focus={null} onApply={onApply} onCancel={vi.fn()} />);
    const form = screen.getByRole("form", { name: "Einstellungen für Schritt" });
    await user.type(within(form).getByRole("combobox", { name: "Empfänger" }), "zwei Wörter");
    await user.type(within(form).getByRole("textbox", { name: "Werte" }), "ohne Gleichheitszeichen");
    await user.type(within(form).getByRole("textbox", { name: "Dauer" }), "0");
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));
    expect(onApply).not.toHaveBeenCalled();
    expect(within(form).getByText(/Kennung einer Person oder den Namen einer Gruppe/)).toBeTruthy();
    expect(within(form).getByText(/je Zeile einen Namen/)).toBeTruthy();
    expect(within(form).getByText("Geben Sie eine ganze Zahl größer als 0 ein.")).toBeTruthy();
  });

  it("keeps a stored value the widget cannot show", () => {
    const fields = fieldsOf(block("notify@1").schema, "de");
    render(
      <StepForm
        lang="de"
        step="Melden"
        title=""
        fields={fields}
        values={{ to: { roles: ["a", "b"] }, text: "Hallo" }}
        problems={[]}
        focus={null}
        onApply={vi.fn()}
        onCancel={vi.fn()}
      />,
    );
    const to = screen.getByRole("textbox", { name: "Empfänger" }) as HTMLInputElement;
    expect(to.readOnly).toBe(true);
    expect(to.value).toBe('{"roles":["a","b"]}');
  });
});

describe("findings of flow-api about the assignees (FLO-05, FLO-30)", () => {
  it("lists them with the editor's own problems and jumps to the field", async () => {
    const user = userEvent.setup();
    const draft = workflow(
      [{ id: "start", type: "manual@1" }],
      [{ id: "approve", type: "approval@1", title: "Freigabe", assignees: { roles: ["einkauf"] }, outcomes: ["ja", "nein"] }],
    );
    const remote = [
      { code: "FLOW-APPROVAL-ASSIGNEE-UNKNOWN" as const, step: "approve", field: "assignees", values: { step: "Freigabe", kind: "Rolle", name: "einkauf" } },
    ];
    render(<Editor lang="de" initial={draft} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} remoteProblems={remote} />);
    const list = screen.getByRole("region", { name: "Probleme (1)" });
    expect(within(list).getByText(/Rolle „einkauf“/)).toBeTruthy();
    // The list folds to its count line and opens again.
    await user.click(within(list).getByRole("button", { name: "Ausblenden" }));
    expect(within(list).queryByRole("button", { name: "Zum Feld" })).toBeNull();
    await user.click(within(list).getByRole("button", { name: "Anzeigen" }));
    await user.click(within(list).getByRole("button", { name: "Zum Feld" }));
    expect(screen.getByRole("form", { name: "Einstellungen für Freigabe" })).toBeTruthy();
  });
});

describe("value picker (FLO-05-A5)", () => {
  const leave = workflow(
    [
      {
        id: "request",
        type: "form@1",
        input_schema: {
          type: "object",
          properties: {
            subject: { type: "string", title: "Betreff", examples: ["Urlaub im Mai"] },
            from: { type: "string", format: "date", title: "Von" },
          },
        },
      },
    ],
    [{ id: "notify", type: "notify@1", title: "Melden", to: { roles: ["hr"] } }],
  );

  it("offers the fields of the trigger with their examples or a placeholder of their type", () => {
    expect(sourcesOf(leave, BLOCKS, "de")).toEqual([
      { reference: "${trigger.data.subject}", label: "Betreff", sample: "Urlaub im Mai" },
      { reference: "${trigger.data.from}", label: "Von", sample: "2026-05-12" },
    ]);
    const archive = workflow([{ id: "added", type: "paperless/document_added@1" }], []);
    expect(sourcesOf(archive, BLOCKS, "en").map((s) => [s.label, s.sample])).toEqual([
      ["Added on", "2026-05-12"],
      ["Document number", "88"],
      ["Title", "Angebot 2026-114"],
    ]);
    expect(preview("Antrag ${trigger.data.subject} ab ${trigger.data.from}", sourcesOf(leave, BLOCKS, "de"))).toBe(
      "Antrag Urlaub im Mai ab 2026-05-12",
    );
  });

  it("inserts a valid reference into the step and previews the example", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn<(definition: Definition) => void>();
    render(<Editor lang="de" initial={leave} blocks={BLOCKS} onChange={onChange} lockedBy={null} />);
    await user.click(screen.getByRole("button", { name: "Aktionen für Melden" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const form = screen.getByRole("form", { name: "Einstellungen für Melden" });
    const message = within(form).getByRole("textbox", { name: "Nachricht" });
    await user.type(message, "Neuer Antrag:");
    await user.click(within(form).getByRole("button", { name: "Wert in „Nachricht“ einfügen …" }));
    await user.click(within(form).getByRole("button", { name: "Betreff (Beispiel: Urlaub im Mai)" }));
    expect((message as HTMLInputElement).value).toBe("Neuer Antrag: ${trigger.data.subject}");
    expect(message).toBe(document.activeElement);
    expect(within(form).getByText("So sieht es mit Beispielwerten aus: Neuer Antrag: Urlaub im Mai")).toBeTruthy();
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));
    const saved = onChange.mock.calls.at(-1)?.[0] as Definition;
    expect((saved.spec as { steps: Record<string, unknown>[] }).steps[0]?.text).toBe("Neuer Antrag: ${trigger.data.subject}");
    expect(checkDefinition(saved, BLOCKS, "de")).toEqual([]);
  });

  it("takes a list for a required reference field with the picker only", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    const sources = [{ reference: "${trigger.data.rows}", label: "Zeilen", sample: "[…]" }];
    render(
      <StepForm lang="de" step="Für jedes" title="" fields={fieldsOf(block("for@1").schema, "de")} values={{}} problems={[]} focus={null} sources={sources} onApply={onApply} onCancel={vi.fn()} />,
    );
    await user.click(screen.getByRole("button", { name: "Wert für „Elemente“ wählen …" }));
    await user.click(screen.getByRole("button", { name: "Zeilen (Beispiel: […])" }));
    expect((screen.getByRole("textbox", { name: "Elemente" }) as HTMLInputElement).value).toBe("Zeilen");
    await user.click(screen.getByRole("button", { name: "Übernehmen" }));
    expect(onApply).toHaveBeenCalledWith("", { items: "${trigger.data.rows}", max_parallel: "" }, "");
  });

  it("says so when there are no values before the step", async () => {
    const user = userEvent.setup();
    render(
      <StepForm lang="de" step="Melden" title="" fields={fieldsOf(block("notify@1").schema, "de")} values={{}} problems={[]} focus={null} onApply={vi.fn()} onCancel={vi.fn()} />,
    );
    await user.click(screen.getByRole("button", { name: "Wert in „Nachricht“ einfügen …" }));
    expect(screen.getByText("Vor diesem Schritt gibt es noch keine Werte.")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Schließen" }));
    expect(screen.queryByText("Vor diesem Schritt gibt es noch keine Werte.")).toBeNull();
  });
});

describe("schedule form (FLO-05-A6)", () => {
  it("writes weekdays 08:00 Europe/Berlin as the rule the provider test runs", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    const fields = fieldsOf(block("schedule/cron@1").schema, "de");
    render(<StepForm lang="de" step="Zeitplan" title="" fields={fields} values={{}} problems={[]} focus={null} schedule onApply={onApply} onCancel={vi.fn()} />);
    const form = screen.getByRole("form", { name: "Einstellungen für Zeitplan" });
    // The rule itself is never asked for as text.
    expect(within(form).queryByRole("textbox", { name: "Wiederholung" })).toBeNull();
    await user.selectOptions(within(form).getByRole("combobox", { name: "Wiederholung" }), "werktags (Montag bis Freitag)");
    const time = within(form).getByLabelText("Uhrzeit");
    await user.clear(time);
    await user.type(time, weekdays.form.time);
    const zone = within(form).getByRole("combobox", { name: "Zeitzone" });
    await user.clear(zone);
    await user.type(zone, weekdays.form.timezone);
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));
    expect(onApply).toHaveBeenCalledWith("", expect.objectContaining(weekdays.config), "");
  });

  it("opens the schedule of a trigger from its menu, which starts with the settings (ADR 0211)", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn<(definition: Definition) => void>();
    const timed = workflow([{ id: "schedule-cron", type: "schedule/cron@1" }], [{ id: "notify", type: "notify@1", to: { roles: ["office"] }, text: "x" }]);
    render(<Editor lang="de" initial={timed} blocks={BLOCKS} onChange={onChange} lockedBy={null} />);
    await user.click(screen.getByRole("button", { name: "Aktionen für Zeitplan" }));
    // A trigger is replaced, noted and removed from here too, never moved.
    expect(screen.getAllByRole("menuitem").map((m) => m.textContent)).toEqual(["Einstellungen …", "Auslöser ersetzen …", "Notiz …", "Auslöser entfernen"]);
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const form = screen.getByRole("form", { name: "Einstellungen für Zeitplan" });
    await user.selectOptions(within(form).getByRole("combobox", { name: "Wiederholung" }), "werktags (Montag bis Freitag)");
    const time = within(form).getByLabelText("Uhrzeit");
    await user.clear(time);
    await user.type(time, "08:00");
    const zone = within(form).getByRole("combobox", { name: "Zeitzone" });
    await user.clear(zone);
    await user.type(zone, "Europe/Berlin");
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));
    const saved = onChange.mock.calls.at(-1)?.[0] as Definition;
    expect((saved.spec as { triggers: Record<string, unknown>[] }).triggers[0]?.config).toEqual(weekdays.config);
  });

  it("says the rule of a schedule on its card", () => {
    const timed = workflow(
      [{ id: "schedule-cron", type: "schedule/cron@1", config: { cron: "0 8 * * 1-5", timezone: "Pacific/Chatham" } }],
      [{ id: "notify", type: "notify@1", to: { roles: ["office"] }, text: "x" }],
    );
    render(<Editor lang="de" initial={timed} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} />);
    // A zone other than the browser's is named.
    expect(screen.getByText("Werktags um 08:00 Uhr (Pacific/Chatham)")).toBeTruthy();
    // The browser's own zone is not: the rule fits the card's one line.
    expect(ruleText("de", { cron: "30 7 * * 1", timezone: "Europe/Berlin" }, "Europe/Berlin")).toBe("Jeden Montag um 07:30 Uhr");
    expect(ruleText("en", { cron: "0 6 15 * *", timezone: "UTC" }, "Europe/Berlin")).toBe("Monthly on day 15 at 06:00 (UTC)");
    expect(ruleText("de", { cron: "*/5 * * * *" })).toBeNull();
  });

  it("refuses an unknown time zone and keeps a rule it cannot show", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    const fields = fieldsOf(block("schedule/cron@1").schema, "de");
    const { unmount } = render(
      <StepForm lang="de" step="Zeitplan" title="" fields={fields} values={{ cron: "*/5 * * * *" }} problems={[]} focus={null} schedule onApply={onApply} onCancel={vi.fn()} />,
    );
    expect(screen.getByText(/Die bisherige Regel „\*\/5 \* \* \* \*“ lässt sich hier nicht darstellen/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Übernehmen" }));
    expect(onApply.mock.calls[0]?.[1]).not.toHaveProperty("cron");
    unmount();
    render(<StepForm lang="de" step="Zeitplan" title="" fields={fields} values={{ cron: "0 7 * * 1", timezone: "Europe/Berlin" }} problems={[]} focus={null} schedule onApply={onApply} onCancel={vi.fn()} />);
    expect((screen.getByRole("combobox", { name: "Wochentag" }) as HTMLSelectElement).value).toBe("1");
    const zone = screen.getByRole("combobox", { name: "Zeitzone" });
    await user.clear(zone);
    await user.type(zone, "Mars/Olympus");
    await user.click(screen.getByRole("button", { name: "Übernehmen" }));
    expect(onApply).toHaveBeenCalledTimes(1);
    expect(screen.getByText("Diese Zeitzone ist nicht bekannt. Geben Sie z. B. Europe/Berlin ein.")).toBeTruthy();
  });

  it("suggests the zones and says what UTC means for a German clock", () => {
    const fields = fieldsOf(block("schedule/cron@1").schema, "de");
    render(<StepForm lang="de" step="Zeitplan" title="" fields={fields} values={{ cron: "0 8 * * 1-5" }} problems={[]} focus={null} schedule onApply={vi.fn()} onCancel={vi.fn()} />);
    const zone = screen.getByRole("combobox", { name: "Zeitzone" }) as HTMLInputElement;
    expect(zone.value).toBe("UTC");
    const listed = [...(zone.list?.querySelectorAll("option") ?? [])].map((o) => o.value);
    expect(listed[0]).toBe("Europe/Berlin");
    expect(screen.getByText(/Mit UTC läuft 8 Uhr im Winter um 9 Uhr/)).toBeTruthy();
  });

  it("turns each repetition into a rule and back", () => {
    const cases = [
      [{ repeat: "daily", time: "06:30", timezone: "UTC" }, "30 6 * * *"],
      [{ repeat: "weekdays", time: "08:00", timezone: "Europe/Berlin" }, "0 8 * * 1-5"],
      [{ repeat: "weekly", time: "17:45", timezone: "Europe/Vienna", weekday: 7 }, "45 17 * * 0"],
      [{ repeat: "monthly", time: "00:00", timezone: "Europe/Berlin", day: 28 }, "0 0 28 * *"],
    ] as const;
    for (const [answers, cron] of cases) {
      expect(problemOf(answers)).toBeNull();
      expect(toConfig(answers)).toEqual({ cron, timezone: answers.timezone });
      expect(fromConfig(toConfig(answers))).toEqual(answers);
    }
    expect(problemOf({ repeat: "daily", time: "25:00", timezone: "UTC" })).toBe("time");
    expect(problemOf({ repeat: "weekly", time: "08:00", timezone: "UTC", weekday: 8 })).toBe("weekday");
    expect(problemOf({ repeat: "monthly", time: "08:00", timezone: "UTC", day: 31 })).toBe("day");
    expect(problemOf({ repeat: "daily", time: "08:00", timezone: "../etc" })).toBe("timezone");
    expect(fromConfig({ cron: "0 8 31 * *" })).toBeNull();
    expect(fromConfig({ cron: "0 8 * 1 *" })).toBeNull();
  });
});
