// Submitting a draft for review (FL-06, FLO-07-A1, FLO-07-A5, FLO-27-A4,
// FL-36; FLOW-092): the action in the editor and in a library row, the dialog
// with level, reasons, slots and deputy, the body of the submission, the
// disabled action with its reason and each refusal in plain text.
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import de from "../src/i18n/de.json";
import en from "../src/i18n/en.json";
import { BLOCK_TYPE } from "../src/editor/Canvas";
import type { CatalogEntry } from "../src/editor/catalog";
import type { Definition } from "../src/editor/structure";
import type { Draft, DraftApi, Lock, Saved } from "../src/draftApi";
import { EditWorkflowPage } from "../src/EditorPage";
import { Library } from "../src/Library";
import type { Listing } from "../src/libraryApi";
import { riskText, shownSlots, waitingLine } from "../src/submitText";
import {
  readPreview,
  REASONS,
  submitApi,
  submitBody,
  type Latest,
  type Preview,
  type SubmitApi,
  type SubmitRequest,
  type Submitted,
} from "../src/submitApi";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const STORED: Definition = {
  apiVersion: "flow.papaia/v1beta1",
  kind: "Workflow",
  metadata: { name: "leave", folder: "hr", title: "Urlaubsantrag" },
  spec: {
    data_class: "internal",
    run_as: { mode: "caller" },
    triggers: [{ id: "form", type: "form@1" }],
    steps: [{ id: "set", type: "set@1" }],
  },
};

const CATALOGUE: CatalogEntry[] = [
  {
    type: "set@1",
    kind: "action",
    origin: "builtin",
    group: "action",
    title: { de: "Werte setzen", en: "Set values" },
    description: {},
    link: "",
    source: "",
    schema: undefined,
    settings: "own",
    output: undefined,
    locked: null,
  },
];

/** flow-api's drafts as far as the editor uses them. */
class Drafts implements DraftApi {
  saves: string[] = [];
  revision = 4;
  constructor(public document: Definition = STORED) {}
  catalogue = async (): Promise<CatalogEntry[]> => CATALOGUE;
  read = async (workflow: string): Promise<Draft> => ({ workflow, revision: String(this.revision), document: this.document, lock: null });
  save = async (_workflow: string, definition: Definition): Promise<Saved> => {
    this.saves.push(JSON.stringify(definition));
    this.document = definition;
    this.revision += 1;
    return { kind: "saved", revision: String(this.revision), at: "2026-11-25T09:15:00Z" };
  };
  lock = async (): Promise<Lock> => ({ holder: "Anna", mine: true });
  release = (): void => undefined;
}

const LEVEL_T: Preview = {
  allowed: true,
  reason: null,
  level: "T",
  reasons: ["shared_folder", "not_only_manual"],
  slots: ["reviewer"],
  deputyRequired: false,
  deputy: null,
  fourEyes: true,
  changes: [{ kind: "step_added", name: "Werte setzen", from: "", to: "" }],
  lines: [
    { op: "=", text: "steps:" },
    { op: "+", text: "  - id: set" },
  ],
  cut: false,
  refused: [],
};

const LEVEL_H: Preview = {
  ...LEVEL_T,
  allowed: false,
  reason: "deputy_missing",
  level: "H",
  reasons: ["effect:write", "run_as:service"],
  slots: ["reviewer", "data_owner", "service_account"],
  deputyRequired: true,
  deputy: "P-bert",
};

/** The submission as the editor and the library call it. */
class Review implements SubmitApi {
  previews: string[] = [];
  sent: SubmitRequest[] = [];
  answer: Submitted = { kind: "ok", id: 7, state: "submitted", createdAt: "2026-11-25T09:16:00Z", slots: ["reviewer"] };
  newest: Latest | null = null;
  constructor(
    public shown: Preview | null = LEVEL_T,
    readonly order: string[] = [],
  ) {}
  preview = async (definition: string): Promise<Preview | null> => {
    this.previews.push(definition);
    this.order.push("preview");
    return this.shown;
  };
  submit = async (request: SubmitRequest): Promise<Submitted> => {
    this.sent.push(request);
    return this.answer;
  };
  latest = async (): Promise<Latest | null> => this.newest;
  stored = async (): Promise<string | null> => JSON.stringify(STORED);
}

function answer(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

async function editor(review: Review, drafts: Drafts = new Drafts()): Promise<void> {
  render(<EditWorkflowPage lang="de" csrf="c-1" api={drafts} review={review} workflow="leave" />);
  await screen.findByRole("button", { name: "Aktionen für Werte setzen" });
}

describe("submission client", () => {
  it("reads the preview of the plan answer field by field", () => {
    const read = readPreview({
      submission: {
        allowed: false,
        reason: "deputy_missing",
        risk_level: "H",
        risk_reasons: ["effect:write"],
        slots: ["service_account", "reviewer", "unknown", "data_owner"],
        deputy_required: true,
        deputy: "P-bert",
        four_eyes: false,
        change_class: "behaviour",
        changes: [{ kind: "step_added", name: "Ablage" }],
        compare: { lines: [{ op: "+", text: "x" }, { op: "?", text: "y" }], cut: true },
      },
    });
    expect(read).toEqual({
      allowed: false,
      reason: "deputy_missing",
      level: "H",
      reasons: ["effect:write"],
      slots: ["reviewer", "data_owner", "service_account"],
      deputyRequired: true,
      deputy: "P-bert",
      fourEyes: false,
      changes: [{ kind: "step_added", name: "Ablage", from: "", to: "" }],
      lines: [{ op: "+", text: "x" }],
      cut: true,
      refused: [],
    });
    // The codes of a refused release check, without anything that is not a code.
    const checked = readPreview({
      submission: { allowed: false, reason: "definition_invalid", refused: [{ code: "FLOW-RELEASE-LLM-TESTSET-MISSING", path: "/spec/steps/0" }, { code: "<b>" }] },
    });
    expect(checked?.refused).toEqual([{ code: "FLOW-RELEASE-LLM-TESTSET-MISSING", path: "/spec/steps/0" }]);
    // No compare for a caller who may not see the active version; an unknown reason is never "allowed".
    const hidden = readPreview({ submission: { allowed: false, reason: "odd", risk_level: null, changes: null, compare: null } });
    expect(hidden?.reason).toBe("definition_invalid");
    expect(hidden?.changes).toBeNull();
    expect(readPreview({})).toBeNull();
  });

  it("posts exactly definition, change note and deputy with the CSRF value", async () => {
    const fetcher = vi.fn(async () => answer(201, { id: 9, state: "submitted", created_at: "2026-11-25T09:00:00Z", slots: ["reviewer"] }));
    const api = submitApi(fetcher);
    const done = await api.submit({ definition: "{}", changeNote: " Neu ", deputy: " P-bert " }, "c-1", "de");
    expect(done).toEqual({ kind: "ok", id: 9, state: "submitted", createdAt: "2026-11-25T09:00:00Z", slots: ["reviewer"] });
    const [address, init] = fetcher.mock.calls[0] as unknown as [string, RequestInit];
    expect(address).toBe("/api/v1/releases");
    expect(JSON.parse(init.body as string)).toEqual({ definition: "{}", change_note: "Neu", deputy: "P-bert" });
    const headers = init.headers as Record<string, string>;
    expect(headers["X-Flow-CSRF"]).toBe("c-1");
    expect(headers["Idempotency-Key"]).toMatch(/.{8,}/);
    expect(init.credentials).toBe("same-origin");
    // No express path and no deputy when the workflow needs none.
    expect(submitBody({ definition: "{}", changeNote: "", deputy: null })).toEqual({ definition: "{}", change_note: "" });
    const refused = submitApi(async () => answer(422, { code: "FLOW-DEPUTY-REQUIRED", title: "Vertretung fehlt." }));
    expect(await refused.submit({ definition: "{}", changeNote: "", deputy: "P-x" }, "c", "de")).toEqual({
      kind: "refused",
      status: 422,
      code: "FLOW-DEPUTY-REQUIRED",
      title: "Vertretung fehlt.",
    });
  });

  it("asks the plan for the preview and reads the newest release with its rejection", async () => {
    const fetcher = vi.fn(async (address: string) => {
      if (address === "/api/v1/workflows/plan") {
        return answer(200, { ok: true, submission: { allowed: true, reason: null, risk_level: "T", slots: ["reviewer"] } });
      }
      if (address === "/api/v1/releases?workflow=leave") {
        return answer(200, { releases: [{ id: 4, state: "rejected" }] });
      }
      if (address === "/api/v1/releases/4") {
        return answer(200, {
          id: 4,
          state: "rejected",
          slots: ["reviewer"],
          created_at: "2026-11-24T08:00:00Z",
          decisions: [{ decision: "reject", person: "Ben Beispiel", decided_at: "2026-11-24T09:00:00Z", reason: "Ziel fehlt" }],
        });
      }
      if (address === "/api/v1/workflows/leave/draft") {
        return answer(200, { definition: "text" });
      }
      return answer(404, {});
    });
    const api = submitApi(fetcher);
    expect((await api.preview("{}", "c"))?.level).toBe("T");
    expect(await api.latest("leave")).toEqual({
      id: 4,
      state: "rejected",
      createdAt: "2026-11-24T08:00:00Z",
      slots: ["reviewer"],
      approved: [],
      rejectedBy: "Ben Beispiel",
      rejectedAt: "2026-11-24T09:00:00Z",
      rejectReason: "Ziel fehlt",
    });
    expect(await api.stored("leave")).toBe("text");
    expect(await api.latest("../x")).toBeNull();
    expect(await api.stored("../x")).toBeNull();
  });

  it("names the self approval of level G only while four eyes are off (E-18)", () => {
    expect(shownSlots({ slots: ["self"], fourEyes: false })).toEqual(["self"]);
    expect(shownSlots({ slots: ["self"], fourEyes: true })).toEqual([]);
    expect(riskText("de", "data_class:employee")).toBe("Datenklasse: Beschäftigtendaten");
    expect(riskText("de", "data_class:unknown_class")).toBe("Datenklasse: unknown_class");
    expect(riskText("de", "run_as:owner")).toBe("Läuft als: Konto der einreichenden Person, mit Vollmacht");
    expect(riskText("de", "effect:send")).toBe("Sendet an Personen oder Systeme");
    expect(riskText("en", "something")).toBe("Further reason: something");
    expect(waitingLine("de", { slots: ["reviewer", "data_owner"], createdAt: "" })).toBe(
      "Wartet auf Prüfung durch eine Person mit der Rolle Flow-Prüfer und die Datenverantwortung seit –",
    );
    // After the reviewer's approval the release waits for the data owner only.
    expect(waitingLine("de", { slots: ["reviewer", "data_owner"], approved: ["reviewer"], createdAt: "" })).toBe("Wartet auf Prüfung durch die Datenverantwortung seit –");
  });

  it("has a text for every reason and the same keys in German and English", () => {
    expect(Object.keys(en).sort()).toEqual(Object.keys(de).sort());
    for (const reason of REASONS) {
      expect(Object.keys(de)).toContain(`submit.why.${reason}`);
    }
  });
});

describe("submit from the editor", () => {
  it("shows the action beside Testen and submits at level T after showing level and slot", async () => {
    const user = userEvent.setup();
    const review = new Review();
    await editor(review);
    // "Testen" opens the test run's fields in the editor; its result comes back onto the canvas.
    expect(screen.getByRole("button", { name: "Testen" }).getAttribute("aria-expanded")).toBe("false");
    await user.click(screen.getByRole("button", { name: "Zur Prüfung einreichen" }));
    const dialog = await screen.findByRole("dialog", { name: "„leave“ zur Prüfung einreichen" });
    // The focus is in the dialog, on "Abbrechen".
    expect(document.activeElement?.textContent).toBe("Abbrechen");
    expect(within(dialog).getByText("Risikostufe T")).toBeTruthy();
    expect(within(dialog).getByText("Ordner, den mehrere Personen erreichen")).toBeTruthy();
    expect(within(dialog).getByRole("list", { name: "Prüfstellen" }).textContent).toBe("Prüfung");
    expect(within(dialog).getByText("Schritt hinzugefügt: Werte setzen")).toBeTruthy();
    expect(within(dialog).queryByLabelText("Vertretung (Personenkennung)")).toBeNull();
    await user.type(within(dialog).getByLabelText("Änderungsnotiz (freiwillig)"), "Werte ergänzt");
    await user.click(within(dialog).getByRole("button", { name: "Einreichen" }));
    expect(review.sent).toEqual([{ definition: JSON.stringify(STORED, null, 2), changeNote: "Werte ergänzt", deputy: null }]);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    // A confirmation in plain sight, the one status of the moment.
    const confirmed = screen.getByText(/^Eingereicht\. Wartet auf Prüfung durch eine Person mit der Rolle Flow-Prüfer seit /);
    expect(confirmed.closest('[role="status"]')).not.toBeNull();
    expect(screen.queryByText(/^Wartet auf Prüfung durch/)).toBeNull();
    // The focus is back on the action, which now names why it is disabled.
    const action = screen.getByRole("button", { name: "Zur Prüfung einreichen" });
    expect(document.activeElement).toBe(action);
    expect(action.getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByText("Eine Version dieses Ablaufs wartet bereits auf Prüfung.")).toBeTruthy();
  });

  it("asks for the deputy of a writing workflow at level H, filled with the stored one", async () => {
    const user = userEvent.setup();
    const review = new Review(LEVEL_H);
    await editor(review);
    await user.click(screen.getByRole("button", { name: "Zur Prüfung einreichen" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Risikostufe H")).toBeTruthy();
    expect(within(dialog).getByText("Schreibt in ein Zielsystem")).toBeTruthy();
    const slots = within(dialog).getByRole("list", { name: "Prüfstellen" });
    expect(within(slots).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Prüfung", "Datenverantwortung", "Dienstkonto"]);
    const deputy = within(dialog).getByLabelText("Vertretung (Personenkennung)");
    expect(deputy).toHaveProperty("value", "P-bert");
    await user.clear(deputy);
    await user.click(within(dialog).getByRole("button", { name: "Einreichen" }));
    expect(review.sent).toEqual([]);
    expect(within(dialog).getByText(/Nennen Sie eine Vertretung/)).toBeTruthy();
    expect(document.activeElement).toBe(deputy);
    await user.type(deputy, "P-cora");
    await user.click(within(dialog).getByRole("button", { name: "Einreichen" }));
    expect(review.sent).toEqual([{ definition: JSON.stringify(STORED, null, 2), changeNote: "", deputy: "P-cora" }]);
  });

  it("saves unsaved changes first", async () => {
    const order: string[] = [];
    const drafts = new Drafts();
    const save = drafts.save;
    drafts.save = async (...args) => {
      order.push("save");
      return save(...args);
    };
    const review = new Review(LEVEL_T, order);
    await editor(review, drafts);
    const point = await screen.findByRole("button", { name: "Schritt nach Werte setzen einfügen" });
    const transfer = { dataTransfer: { types: [BLOCK_TYPE], getData: (t: string) => (t === BLOCK_TYPE ? "set@1" : ""), dropEffect: "none" } };
    fireEvent.dragOver(point, transfer);
    fireEvent.drop(point, transfer);
    order.length = 0;
    fireEvent.click(screen.getByRole("button", { name: "Zur Prüfung einreichen" }));
    await screen.findByRole("dialog");
    expect(order.slice(0, 2)).toEqual(["save", "preview"]);
    expect(JSON.parse(review.previews.at(-1)!)).toEqual(JSON.parse(drafts.saves.at(-1)!));
  });

  it("shows the action disabled with its reason when flow-api says no", async () => {
    const user = userEvent.setup();
    const review = new Review({ ...LEVEL_T, allowed: false, reason: "no_edit_right" });
    await editor(review);
    const action = screen.getByRole("button", { name: "Zur Prüfung einreichen" });
    await waitFor(() => expect(action.getAttribute("aria-disabled")).toBe("true"));
    const reason = screen.getByText("Sie dürfen diesen Ablauf nicht bearbeiten und darum nicht einreichen.");
    expect(action.getAttribute("aria-describedby")).toBe(reason.id);
    // Still focusable, but nothing happens.
    action.focus();
    expect(document.activeElement).toBe(action);
    await user.keyboard("{Enter}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(review.sent).toEqual([]);
  });

  it("names the release check's reasons instead of an empty list of problems", async () => {
    const review = new Review({ ...LEVEL_T, allowed: false, reason: "definition_invalid", refused: [{ code: "FLOW-NO-SUCH-CODE", path: "" }] });
    await editor(review);
    const action = screen.getByRole("button", { name: "Zur Prüfung einreichen" });
    await waitFor(() => expect(action.getAttribute("aria-disabled")).toBe("true"));
    // One short button beside the action; the list opens on demand and describes the action.
    const why = screen.getByRole("button", { name: "1 Punkt fehlt vor dem Einreichen" });
    const list = document.getElementById(action.getAttribute("aria-describedby") ?? "")!;
    expect(list.textContent).toContain("Die Prüfung vor dem Einreichen lehnt den Entwurf ab:");
    expect(list.hidden).toBe(true);
    expect(why.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(why);
    expect(why.getAttribute("aria-expanded")).toBe("true");
    expect(list.hidden).toBe(false);
    expect(screen.queryByText(/stehen unter „Probleme“/)).toBeNull();
  });

  it("names the step in a reason of the release check, without a placeholder", async () => {
    const path = "/spec/steps/0/connection";
    const review = new Review({
      ...LEVEL_T,
      allowed: false,
      reason: "definition_invalid",
      refused: [
        { code: "FLOW-REL-UNKNOWN-CONNECTION", path },
        { code: "FLOW-REL-UNKNOWN-CONNECTION", path: "/spec/steps/99/connection" },
      ],
    });
    await editor(review);
    fireEvent.click(await screen.findByRole("button", { name: "2 Punkte fehlen vor dem Einreichen" }));
    const said = [...document.querySelectorAll(".flow-editor-submit-why-list li")].map((li) => li.textContent ?? "");
    const spec = STORED.spec as { steps: { id: string; title?: string }[] };
    expect(said[0]).toContain(`Die Verbindung im Schritt „${spec.steps[0]!.title ?? "Werte setzen"}“ ist in dieser Installation nicht eingerichtet.`);
    // A place that is gone: the general sentence, never "{step}".
    expect(said[1]).toContain("Im Ablauf stimmt etwas nicht.");
    expect(said.join()).not.toMatch(/[{}]/);
  });

  it("takes the person from a reason of the release check to the field that fixes it", async () => {
    const review = new Review({ ...LEVEL_T, allowed: false, reason: "definition_invalid", refused: [{ code: "FLOW-COMPLIANCE-CATEGORY-MISSING", path: "/spec" }] });
    await editor(review);
    const why = await screen.findByRole("button", { name: "1 Punkt fehlt vor dem Einreichen" });
    fireEvent.click(why);
    const fix = screen.getByRole("button", { name: "Hier eintragen" });
    fireEvent.click(fix);
    // The list closes, "Weitere Einstellungen" opens at the category under Regulation (EU) 2024/1689.
    expect(why.getAttribute("aria-expanded")).toBe("false");
    const field = await screen.findByRole("combobox", { name: "Einstufung nach der KI-Verordnung" });
    await waitFor(() => expect(document.activeElement).toBe(field));
    expect(field.closest("[data-flash]")).not.toBeNull();
    expect(document.getElementById("flow-editor-more-body")!.hidden).toBe(false);
  });

  it("offers no way for a reason without a place", async () => {
    const review = new Review({ ...LEVEL_T, allowed: false, reason: "definition_invalid", refused: [{ code: "FLOW-NO-SUCH-CODE", path: "" }] });
    await editor(review);
    fireEvent.click(await screen.findByRole("button", { name: "1 Punkt fehlt vor dem Einreichen" }));
    expect(screen.queryByRole("button", { name: "Hier eintragen" })).toBeNull();
  });

  it.each([
    [403, "FLOW-ACCESS-NO-ROLE", "Ihnen fehlt die Rolle für diese Aktion."],
    [409, "FLOW-API-CONFLICT", "Der Zustand hat sich inzwischen geändert."],
    [422, "FLOW-DEPUTY-REQUIRED", "Für diesen Ablauf fehlt eine Vertretung."],
    [422, "FLOW-API-DEFINITION-INVALID", "Die Definition ist ungültig."],
    [409, "FLOW-RELEASE-NOT-NEEDED", "Diese Änderung braucht keine Freigabe."],
  ])("shows the refusal %i %s in plain text and keeps the input", async (status, code, title) => {
    const user = userEvent.setup();
    const review = new Review();
    review.answer = { kind: "refused", status, code, title };
    await editor(review);
    await user.click(screen.getByRole("button", { name: "Zur Prüfung einreichen" }));
    const dialog = await screen.findByRole("dialog");
    await user.type(within(dialog).getByLabelText("Änderungsnotiz (freiwillig)"), "Notiz");
    await user.click(within(dialog).getByRole("button", { name: "Einreichen" }));
    const shown = await within(dialog).findByRole("alert");
    expect(shown.textContent).toContain(title);
    expect(shown.textContent).toContain("Es wurde nichts geändert.");
    expect(shown.textContent).toContain(code);
    expect(within(dialog).getByLabelText("Änderungsnotiz (freiwillig)")).toHaveProperty("value", "Notiz");
    expect(review.sent.length).toBe(1);
  });

  it("shows an unreachable flow-api in the dialog without a title", async () => {
    const user = userEvent.setup();
    const review = new Review();
    review.answer = { kind: "refused", status: 0, code: "", title: "" };
    await editor(review);
    await user.click(screen.getByRole("button", { name: "Zur Prüfung einreichen" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Einreichen" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Flow ist gerade nicht erreichbar");
  });

  it("reads „Neu einreichen“ after a rejection and keeps the band", async () => {
    const user = userEvent.setup();
    const review = new Review();
    review.newest = {
      id: 3,
      state: "rejected",
      createdAt: "2026-11-24T08:00:00Z",
      slots: ["reviewer"],
      rejectedBy: "Ben Beispiel",
      rejectedAt: "2026-11-24T09:00:00Z",
      rejectReason: "Ziel fehlt",
    };
    await editor(review);
    const band = await screen.findByText(/^Abgelehnt von Ben Beispiel am /);
    expect(band.textContent).toContain("Begründung: Ziel fehlt");
    await user.click(screen.getByRole("button", { name: "Neu einreichen" }));
    expect(await screen.findByRole("dialog")).toBeTruthy();
  });

  it("says in the editor that a reviewed version is not active yet and links the activation (round 2, no. 10)", async () => {
    const review = new Review();
    review.newest = { id: 7, state: "approved", createdAt: "2026-11-24T08:00:00Z", slots: ["reviewer"], rejectedBy: null, rejectedAt: null, rejectReason: null };
    await editor(review);
    expect((await screen.findByText(/geprüft, aber noch nicht aktiv/)).textContent).toContain("Diese Version ist geprüft, aber noch nicht aktiv.");
    expect(screen.getByRole("link", { name: "Zum Aktivieren" }).getAttribute("href")).toBe("/tasks/releases/7");
  });

  it("goes from the editor to a submitted draft by keyboard only", async () => {
    const user = userEvent.setup();
    const review = new Review();
    await editor(review);
    const action = screen.getByRole("button", { name: "Zur Prüfung einreichen" });
    action.focus();
    await user.keyboard("{Enter}");
    await screen.findByRole("dialog");
    await user.tab(); // from "Abbrechen" to "Einreichen"
    expect(document.activeElement?.textContent).toBe("Einreichen");
    await user.keyboard("{Enter}");
    await waitFor(() => expect(review.sent.length).toBe(1));
    await waitFor(() => expect(document.activeElement).toBe(action));
  });
});

describe("submit from a library row", () => {
  const LISTING: Listing = {
    workflows: [
      { workflow: "leave", title: "Urlaubsantrag", description: "", status: "draft", triggers: ["form@1"], last_run: null, owner: "P-anna", folder: "/hr", may_submit: true, reason: null },
      { workflow: "trip", title: "Reise", description: "", status: "draft", triggers: [], last_run: null, owner: "P-cem", folder: "/hr", may_submit: false, reason: "no_edit_right" },
      { workflow: "done", title: "Fertig", description: "", status: "active", triggers: [], last_run: null, owner: "P-anna", folder: "/hr", may_submit: false, reason: "no_draft" },
    ],
    folders: ["/hr"],
  };

  it("opens the same dialog from the row menu and submits", async () => {
    const user = userEvent.setup();
    const review = new Review();
    const read = vi.fn(async () => LISTING);
    render(<Library lang="de" csrf="c-1" read={read} review={review} />);
    await screen.findAllByText("Urlaubsantrag");
    fireEvent.click(screen.getAllByRole("button", { name: "Zur Prüfung einreichen", hidden: true })[0]!);
    const dialog = await screen.findByRole("dialog", { name: "„Urlaubsantrag“ zur Prüfung einreichen" });
    await user.click(within(dialog).getByRole("button", { name: "Einreichen" }));
    expect(review.sent).toEqual([{ definition: JSON.stringify(STORED), changeNote: "", deputy: null }]);
    expect(await screen.findByText(/^Eingereicht\. Wartet auf Prüfung durch /)).toBeTruthy();
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("links the activation of a reviewed workflow from its row (round 2, no. 10)", async () => {
    const approved: Listing = {
      workflows: [{ workflow: "leave", title: "Urlaubsantrag", description: "", status: "approved", triggers: ["form@1"], last_run: null, owner: "P-anna", folder: "/hr", approved_release: 9 }],
      folders: ["/hr"],
    };
    render(<Library lang="de" csrf="c-1" read={async () => approved} review={new Review()} />);
    const link = await screen.findByRole("link", { name: "„Urlaubsantrag“ aktivieren" });
    expect(link.getAttribute("href")).toBe("/tasks/releases/9");
  });

  it("shows the row action disabled with the reason and none without a new draft", async () => {
    render(<Library lang="de" csrf="c-1" read={async () => LISTING} review={new Review()} />);
    await screen.findAllByText("Reise");
    const items = screen.getAllByRole("button", { name: "Zur Prüfung einreichen", hidden: true });
    expect(items.length).toBe(2);
    const disabled = items.find((b) => b.getAttribute("aria-disabled") === "true");
    expect(disabled).toBeTruthy();
    expect(document.getElementById(disabled!.getAttribute("aria-describedby")!)?.textContent).toBe(
      "Sie dürfen diesen Ablauf nicht bearbeiten und darum nicht einreichen.",
    );
  });

  it("names flow-api's reason instead of the dialog when the preview says no", async () => {
    const review = new Review({ ...LEVEL_T, allowed: false, reason: "class_outside_role" });
    render(<Library lang="de" csrf="c-1" read={async () => LISTING} review={review} />);
    await screen.findAllByText("Urlaubsantrag");
    fireEvent.click(screen.getAllByRole("button", { name: "Zur Prüfung einreichen", hidden: true })[0]!);
    expect(await screen.findByText("Die Datenklasse des Ablaufs liegt über dem, was Ihre Rolle bauen darf.")).toBeTruthy();
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
