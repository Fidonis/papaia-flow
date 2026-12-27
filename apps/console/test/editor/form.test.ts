import { describe, expect, it } from "vitest";
import { choicesOf, readCatalogue } from "../../src/editor/catalog";
import { checkDefinition, fieldsOf, missingTexts, withValues } from "../../src/editor/form";
import type { BlockChoice, Definition } from "../../src/editor/structure";
import { validationMessage } from "../../src/i18n/validation";
import { ENTRIES } from "./catalog.fixtures";

const { blocks } = choicesOf(readCatalogue({ entries: ENTRIES }), "de");
const mail = blocks.find((b) => b.type === "mail/send@1")!;

function draft(input: Record<string, unknown>): Definition {
  return {
    apiVersion: "flow.papaia/v1beta1",
    kind: "Workflow",
    metadata: { name: "notice" },
    spec: {
      triggers: [{ id: "form", type: "form@1" }],
      steps: [
        { id: "lead", type: "approval@1" },
        { id: "mail-send", type: "mail/send@1", title: "Bestätigung", input },
      ],
    },
  };
}

describe("form from the block schema", () => {
  it("makes one field per simple property with label and help in the page language", () => {
    const fields = fieldsOf(mail.schema, "de");
    expect(fields.map((f) => [f.name, f.kind, f.label, f.required])).toEqual([
      ["to", "text", "Empfänger", true],
      ["subject", "text", "Betreff", true],
      ["priority", "choice", "Wichtigkeit", false],
      ["copies", "integer", "Kopien", false],
      ["urgent", "boolean", "Dringend", false],
      ["headers", "json", "Kopfzeilen", false],
    ]);
    expect(fields[0]?.help).toBe("Adresse, an die die Nachricht geht.");
    expect(fields[2]?.options).toEqual([
      { value: "low", label: "niedrig" },
      { value: "normal", label: "normal" },
      { value: "high", label: "hoch" },
    ]);
    expect(fields[3]).toMatchObject({ min: 0, max: 5 });
    expect(fieldsOf(mail.schema, "en")[1]?.label).toBe("Subject");
  });

  it("shows a nested value as JSON under the further settings, never as an expression", () => {
    expect(fieldsOf(mail.schema, "de").find((f) => f.name === "headers")).toMatchObject({ kind: "json", label: "Kopfzeilen", level: "more" });
  });

  it("names every required field without label or help in both languages", () => {
    expect(missingTexts(mail.schema)).toEqual([]);
    expect(
      missingTexts({
        type: "object",
        required: ["a", "b"],
        properties: { a: { type: "string", "x-title": { de: "A" } }, b: { type: "string", title: "B" } },
      }),
    ).toEqual(["a: label en", "a: help de", "a: help en", "b: label de", "b: label en", "b: help de", "b: help en"]);
  });

  it("writes the values to the step and leaves empty ones out", () => {
    const next = withValues(draft({}), "mail-send", "input", { to: "a@example.test", subject: "", copies: 2, urgent: false });
    const steps = (next.spec as { steps: { input?: unknown }[] }).steps;
    expect(steps[1]?.input).toEqual({ to: "a@example.test", copies: 2, urgent: false });
  });
});

describe("plain check of the configuration", () => {
  it("reports a missing required value at its step and field", () => {
    expect(checkDefinition(draft({ to: "a@example.test" }), blocks, "de")).toEqual([
      { code: "FLOW-REQUIRED-MISSING", step: "mail-send", field: "subject", values: { step: "Bestätigung", field: "Betreff", kind: "Schritt" } },
    ]);
  });

  it("reports a value taken from a step that is not there", () => {
    const problems = checkDefinition(draft({ to: "${steps.gone.output.mail}", subject: "Antrag ${steps.lead.output.outcome}" }), blocks, "de");
    expect(problems).toEqual([
      { code: "FLOW-REF-MISSING", step: "mail-send", field: "to", values: { step: "Bestätigung", value: "steps.gone.output.mail" } },
    ]);
  });

  it("finds nothing in a complete configuration", () => {
    expect(checkDefinition(draft({ to: "a@example.test", subject: "Hallo" }), blocks, "de")).toEqual([]);
  });
});

describe("check of the trigger (ADR 0211)", () => {
  const withTriggers = (triggers: unknown[], input: Record<string, unknown>, when?: string): Definition => {
    const base = draft(input);
    const spec = base.spec as Record<string, unknown>;
    const steps = (spec.steps as Record<string, unknown>[]).map((s) => (s.id === "mail-send" && when !== undefined ? { ...s, when } : s));
    return { ...base, spec: { ...spec, triggers, steps, run_as: { mode: "service", identity: "svc-flow-office" } } };
  };
  const reading = { to: "${trigger.data.mail}", subject: "Antrag ${trigger.data['number']}" };
  // A field no trigger of the workflow ever brought: "den der Auslöser nicht liefert".
  const LABELS: Record<string, string> = { to: "Empfänger", subject: "Betreff", when: "Bedingung" };
  // A value without a name of its trigger is named by the field that reads it, never by its key alone.
  const missing = (field: string, value: string, read: string, warning = true) => ({
    code: "FLOW-TRIGGER-FIELD-UNKNOWN",
    step: "mail-send",
    field,
    values: { step: "Bestätigung", value, read },
    ...(value === `${read} aus dem Auslöser` ? { what: `Der Schritt „Bestätigung“ liest im Feld „${LABELS[field] ?? field}“ einen Wert, den der Auslöser nicht liefert.` } : {}),
    ...(warning ? { warning: true } : {}),
  });

  it("names a draft without a trigger first, and every read of the trigger's data as a warning", () => {
    expect(checkDefinition(withTriggers([], reading, "${trigger.data.amount > 5}"), blocks, "de")).toEqual([
      { code: "FLOW-TRIGGER-MISSING", step: "", field: "", values: {} },
      missing("to", "mail aus dem Auslöser", "mail"),
      missing("subject", "number aus dem Auslöser", "number"),
      missing("when", "amount aus dem Auslöser", "amount"),
    ]);
  });

  it("names a field a built-in trigger does not declare as a warning, by its title", () => {
    const form = { id: "form", type: "form@1", input_schema: { type: "object", properties: { mail: { type: "string" } } } };
    expect(checkDefinition(withTriggers([form], { to: "${trigger.data.mail}", subject: "${trigger.data.number}" }), blocks, "de")).toEqual([
      missing("subject", "number aus dem Auslöser", "number"),
    ]);
  });

  it("takes the fields every declaring trigger brings, as flow-api does, and blocks then", () => {
    const one: BlockChoice = { type: "acme/one@1", kind: "trigger", name: "Eins", output: { type: "object", properties: { mail: { title: "E-Mail" }, number: {} } } };
    const two: BlockChoice = { type: "acme/two@1", kind: "trigger", name: "Zwei", output: { anyOf: [{ properties: { mail: {}, x: {} } }, { properties: { mail: {} } }] } };
    const open: BlockChoice = { type: "acme/open@1", kind: "trigger", name: "Offen", output: { type: "object" } };
    const all = [...blocks, one, two, open];
    const triggers = [
      { id: "one", type: "acme/one@1" },
      { id: "two", type: "acme/two@1" },
      { id: "wide", type: "acme/open@1" },
    ];
    expect(checkDefinition(withTriggers(triggers, reading), all, "de")).toEqual([missing("subject", "number aus dem Auslöser", "number", false)]);
    // Only open data: any field may be right.
    expect(checkDefinition(withTriggers([{ id: "wide", type: "acme/open@1" }], reading), all, "de")).toEqual([]);
  });

  it("reads the trigger's data also in a step's name and in the cases of a branch", () => {
    const base = withTriggers([], { to: "a@example.test", subject: "Hallo" });
    const spec = base.spec as Record<string, unknown>;
    const steps = [
      ...(spec.steps as unknown[]),
      { id: "kind", type: "switch@1", title: "Rechnung ${trigger.data.invoice}", cases: [{ when: "${trigger.data.type == 'pdf'}", steps: [{ id: "noop", type: "set@1" }] }] },
    ];
    const found = checkDefinition({ ...base, spec: { ...spec, steps } }, blocks, "de").filter((p) => p.step === "kind");
    expect(found.map((p) => [p.field, p.values.read])).toEqual([
      ["title", "invoice"],
      ["cases", "type"],
    ]);
  });

  it("takes a start by hand, over the interface or as a function without start fields as bringing no data", () => {
    for (const type of ["manual@1", "api@1", "mcp@1"]) {
      const found = checkDefinition(withTriggers([{ id: "start", type }], { to: "a@example.test", subject: "${trigger.data.betreff}" }), blocks, "de");
      expect(found.map((p) => [p.code, p.values.read, p.warning])).toEqual([["FLOW-TRIGGER-FIELD-UNKNOWN", "betreff", true]]);
    }
  });

  it("names nothing while no trigger declares data, and ignores trigger.id and trigger.started_by", () => {
    expect(checkDefinition(withTriggers([{ id: "form", type: "form@1" }], reading), blocks, "de")).toEqual([]);
    const form = { id: "form", type: "form@1", input_schema: { type: "object", properties: {} } };
    expect(checkDefinition(withTriggers([form], { to: "${trigger.started_by}", subject: "${trigger.id}" }), blocks, "de")).toEqual([]);
  });

  it("names a missing value of a trigger as one of the trigger, not of a step", () => {
    const cron: BlockChoice = {
      type: "schedule/cron@1",
      kind: "trigger",
      name: "Zeitplan",
      schema: { type: "object", required: ["cron"], properties: { cron: { type: "string", title: "Wiederholung" } } },
      output: { type: "object", properties: {} },
    };
    const found = checkDefinition(withTriggers([{ id: "cron", type: "schedule/cron@1" }], { to: "a@example.test", subject: "Hallo" }), [...blocks, cron], "de");
    expect(found).toEqual([{ code: "FLOW-REQUIRED-MISSING", step: "cron", field: "cron", values: { step: "Zeitplan", field: "Wiederholung", kind: "Auslöser" } }]);
    expect(validationMessage("de", "FLOW-REQUIRED-MISSING", found[0]!.values).what).toBe("Im Auslöser „Zeitplan“ fehlt „Wiederholung“.");
  });

  it("names the identity a trigger needs, as flow-api's check of run_as", () => {
    const at = (code: string, step: string, name: string) => ({ code, step, field: "", values: { step: name } });
    const base = draft({ to: "a@example.test", subject: "Hallo" });
    const spec = base.spec as Record<string, unknown>;
    const as = (run_as: unknown, triggers: unknown[]) => checkDefinition({ ...base, spec: { ...spec, run_as, triggers } }, blocks, "de");
    const caller = { mode: "caller" };
    expect(as(caller, [{ id: "cron", type: "schedule/cron@1", title: "Morgens" }])).toEqual([at("FLOW-SCHEDULE-NO-SA", "cron", "Morgens")]);
    expect(as(caller, [{ id: "hook", type: "webhook/receive@1", title: "Shop" }])).toEqual([at("FLOW-IDENTITY-SERVICE-REQUIRED", "hook", "Shop")]);
    expect(as(caller, [{ id: "mail", type: "mail/received@1", title: "Post" }])).toEqual([at("FLOW-EVENT-NO-SA", "mail", "Post")]);
    expect(as({ mode: "service", identity: "svc-flow-office" }, [{ id: "p", type: "webhook@1", title: "Person" }])).toEqual([at("FLOW-IDENTITY-WEBHOOK-PERSON", "p", "Person")]);
    expect(as({ mode: "service", identity: "svc-flow-office" }, [{ id: "cron", type: "schedule/cron@1" }])).toEqual([]);
    expect(as(caller, [{ id: "form", type: "form@1" }])).toEqual([]);
  });
});

describe("the time a person's run may take (FLOW-IDENTITY-SECTION-TOO-LONG)", () => {
  it("is not named by the editor's own check: flow-api checks it only on some installations", () => {
    const steps = ["a", "b", "c"].map((id) => ({ id, type: "set@1" }));
    const flow: Definition = { apiVersion: "flow.papaia/v1beta1", kind: "Workflow", metadata: { name: "long" }, spec: { run_as: { mode: "caller" }, triggers: [{ id: "start", type: "manual@1" }], steps } };
    expect(checkDefinition(flow, blocks, "de").filter((p) => p.code === "FLOW-IDENTITY-SECTION-TOO-LONG")).toEqual([]);
  });

  it("says in plain words what is too long and what to do", () => {
    const message = validationMessage("de", "FLOW-IDENTITY-SECTION-TOO-LONG", {});
    expect(message.what).toContain("höchstens 10 Minuten");
    expect(message.todo).toContain("Weitere Einstellungen › Identität");
    expect(`${message.what} ${message.todo}`).not.toMatch(/caller|run_as/);
  });
});

describe("order of the fields", () => {
  it("follows x-order of the catalogue, whose stored keys keep no order", () => {
    const schema = {
      type: "object",
      "x-order": ["directory", "pattern", "settle_s", "exclude"],
      properties: { exclude: { type: "array", items: { type: "string" } }, pattern: { type: "string" }, settle_s: { type: "number" }, directory: { type: "string" } },
    };
    expect(fieldsOf(schema, "de").map((f) => f.name)).toEqual(["directory", "pattern", "settle_s", "exclude"]);
    const { "x-order": _, ...plain } = schema;
    expect(fieldsOf(plain, "de").map((f) => f.name)).toEqual(["exclude", "pattern", "settle_s", "directory"]);
  });
});


describe("a block that acts through a connection (round 2, no. 8)", () => {
  const files: BlockChoice = { type: "nextcloud/file-added@1", kind: "trigger", name: "Neue Datei im Ordner", connects: true };
  const draft = (connection?: string): Definition =>
    ({
      apiVersion: "flow.papaia.de/v1",
      kind: "Workflow",
      metadata: { name: "dateien", title: "Dateien" },
      spec: { triggers: [{ id: "neu", type: "nextcloud/file-added@1", ...(connection === undefined ? {} : { connection }) }], steps: [] },
    }) as unknown as Definition;

  it("warns at the connection while the step names none, and the warning has a text", () => {
    const found = checkDefinition(draft(), [files], "de").filter((p) => p.code === "FLOW-CONNECTION-MISSING");
    expect(found).toEqual([{ code: "FLOW-CONNECTION-MISSING", step: "neu", field: "connection", values: { step: "Neue Datei im Ordner", kind: "Auslöser" }, warning: true }]);
    expect(validationMessage("de", "FLOW-CONNECTION-MISSING", found[0]?.values ?? {}).what).toContain("„Neue Datei im Ordner“ hat keine Verbindung");
    expect(checkDefinition(draft("nextcloud-team"), [files], "de").some((p) => p.code === "FLOW-CONNECTION-MISSING")).toBe(false);
  });
});
