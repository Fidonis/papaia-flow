import { act, within, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { classOf } from "../src/Confirm";
import { ReviewPage } from "../src/Review";
import { readRelease, type Release, type Result } from "../src/releaseApi";
import actions from "../src/writingActions.json";

afterEach(cleanup);

function release(extra: Record<string, unknown> = {}): Release {
  const found = readRelease({
    id: 12,
    workflow: "ra1",
    state: "submitted",
    slots: ["reviewer"],
    submitter: "P-anna",
    created_at: "2026-11-22T09:00:00+00:00",
    activated_at: null,
    change_note: "",
    decisions: [],
    review: {
      changes: [
        { kind: "step_added", name: "Ablegen" },
        { kind: "step_moved", name: "Rechnung lesen", from: 1, to: 2 },
      ],
      compare: {
        lines: [
          { op: "=", text: "kind: Workflow" },
          { op: "-", text: "  duration: 1h" },
          { op: "+", text: "  duration: 2h" },
        ],
        cut: false,
      },
      version_before: "1.0",
    },
    self_review: false,
    ...extra,
  });
  if (found === null) {
    throw new Error("no release");
  }
  return found;
}

function shown(r: Release, send = vi.fn(), turnOn = vi.fn()) {
  const read = vi.fn(async (): Promise<Result<Release>> => ({ kind: "ok", value: r }));
  render(<ReviewPage lang="de" csrf="c" releaseId="12" slot="reviewer" read={read} send={send} turnOn={turnOn} />);
  return { read, send, turnOn };
}

function evaluated(extra: Record<string, unknown> = {}): Release {
  return release({
    submitter_name: "Anna Albrecht",
    evaluation: { state: "missing", code: "FLOW-RELEASE-LLM-EVALUATION-REQUIRED", open: false, finished_at: null, cases: 2, failed: [], may_start: true, ...extra },
  });
}

const APPROVE = { name: "Freigeben" };

describe("the test-set run of a version with a model step (issue 262)", () => {
  it("is not shown for a version without one", async () => {
    shown(release());
    expect(((await screen.findByRole("button", APPROVE)) as HTMLButtonElement).disabled).toBe(false);
    expect(screen.queryByText("Prüfsatz-Lauf des Modells")).toBeNull();
  });

  it("says before the click why Freigeben is shut, and keeps Ablehnen", async () => {
    shown(evaluated());
    const button = (await screen.findByRole("button", APPROVE)) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    const why = document.getElementById(button.getAttribute("aria-describedby") ?? "");
    expect(why?.textContent).toContain("Freigeben geht erst, wenn der Prüfsatz-Lauf des Modells bestanden ist.");
    // A rejection needs a reason, never the run.
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Passt nicht." } });
    expect((screen.getByRole("button", { name: "Ablehnen" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("starts the run once and follows it until it passed", async () => {
    vi.useFakeTimers();
    try {
      const read = vi.fn(async (): Promise<Result<Release>> => ({ kind: "ok", value: evaluated() }));
      const test = vi.fn(async () => ({ kind: "ok" as const, value: null }));
      render(<ReviewPage lang="de" csrf="c" releaseId="12" slot="reviewer" read={read} test={test} />);
      await act(async () => {});
      read.mockResolvedValue({ kind: "ok", value: evaluated({ state: "queued" }) });
      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Prüfsatz-Lauf starten" }));
      });
      expect(test).toHaveBeenCalledTimes(1);
      expect(test).toHaveBeenCalledWith(12, "c");
      expect(screen.getByText(/wartet darauf/)).toBeTruthy();
      expect(screen.queryByRole("button", { name: /Prüfsatz-Lauf/ })).toBeNull();
      // A read that fails in between leaves the page as it is.
      read.mockResolvedValueOnce({ kind: "refused", status: 0, code: "" });
      await act(async () => vi.advanceTimersByTimeAsync(3000));
      expect(screen.getByText(/wartet darauf/)).toBeTruthy();
      read.mockResolvedValue({ kind: "ok", value: evaluated({ state: "passed", code: null, open: true, finished_at: "2026-12-30T10:00:00Z" }) });
      await act(async () => vi.advanceTimersByTimeAsync(3000));
      expect(screen.getByText(/^Bestanden am/)).toBeTruthy();
      expect((screen.getByRole("button", APPROVE) as HTMLButtonElement).disabled).toBe(false);
      const reads = read.mock.calls.length;
      await act(async () => vi.advanceTimersByTimeAsync(9000));
      expect(read.mock.calls.length).toBe(reads);
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not go on saying that the run is running after the end of the session", async () => {
    vi.useFakeTimers();
    try {
      const read = vi.fn(async (): Promise<Result<Release>> => ({ kind: "ok", value: evaluated({ state: "running" }) }));
      render(<ReviewPage lang="de" csrf="c" releaseId="12" slot="reviewer" read={read} />);
      await act(async () => {});
      expect(screen.getByText(/Der Prüfsatz-Lauf läuft/)).toBeTruthy();
      read.mockResolvedValue({ kind: "refused", status: 401, code: "FLOW-API-UNAUTHENTICATED" });
      await act(async () => vi.advanceTimersByTimeAsync(3000));
      expect(screen.queryByText(/Der Prüfsatz-Lauf läuft/)).toBeNull();
      const reads = read.mock.calls.length;
      await act(async () => vi.advanceTimersByTimeAsync(9000));
      expect(read.mock.calls.length).toBe(reads);
    } finally {
      vi.useRealTimers();
    }
  });

  it("lists the failed cases by name and check", async () => {
    shown(
      evaluated({
        state: "failed",
        finished_at: "2026-12-30T10:00:00Z",
        failed: [
          { step: "Anfrage einordnen", case: 1, name: "angebot", check: "contains" },
          { step: "Anfrage einordnen", case: 2, name: "", check: "call:timeout" },
        ],
      }),
    );
    expect(await screen.findByText("Anfrage einordnen, Fall 1: angebot")).toBeTruthy();
    expect(screen.getByText("Ein verlangter Text fehlt in der Antwort.")).toBeTruthy();
    expect(screen.getByText("Anfrage einordnen, Fall 2")).toBeTruthy();
    expect(screen.getByText("Das Modell hat nicht geantwortet (timeout).")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Prüfsatz-Lauf noch einmal starten" })).toBeTruthy();
  });

  it("names who can start it to a reviewer who may not edit the workflow", async () => {
    shown(evaluated({ may_start: false }));
    expect(await screen.findByText(/wer den Ablauf bearbeiten darf, zum Beispiel Anna Albrecht\./)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Prüfsatz-Lauf/ })).toBeNull();
  });

  it.each([
    ["FLOW-RELEASE-LLM-ROUTE-UNKNOWN", /keine Modellroute hinterlegt/],
    ["FLOW-RELEASE-LLM-PROMPT-DYNAMIC", /liest Lauf-Daten/],
    ["FLOW-RELEASE-LLM-TESTSET-MISSING", /hat keinen Prüfsatz/],
  ])("offers no run that cannot help (%s)", async (code, words) => {
    shown(evaluated({ state: "impossible", code }));
    expect(await screen.findByText(words)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Prüfsatz-Lauf/ })).toBeNull();
  });

  it("warns of a stand-in result but leaves the decision to flow-control", async () => {
    shown(evaluated({ state: "passed", code: "FLOW-RELEASE-LLM-EVALUATION-STANDIN", open: true }));
    expect(await screen.findByText(/gegen einen Platzhalter statt des Modells/)).toBeTruthy();
    expect((screen.getByRole("button", APPROVE) as HTMLButtonElement).disabled).toBe(false);
  });

  it("shows the text and the next step of a refusal", async () => {
    const test = vi.fn(async (): Promise<Result<null>> => ({ kind: "refused", status: 403, code: "FLOW-ACCESS-NO-ROLE", title: "Dafür fehlt die Rolle.", next: "Bitten Sie die Autorin." }));
    const read = async (): Promise<Result<Release>> => ({ kind: "ok", value: evaluated() });
    render(<ReviewPage lang="de" csrf="c" releaseId="12" slot="reviewer" read={read} test={test} />);
    const start = await screen.findByRole("button", { name: "Prüfsatz-Lauf starten" });
    await act(async () => {
      fireEvent.click(start);
    });
    expect(screen.getByText(/Dafür fehlt die Rolle\./)).toBeTruthy();
    expect(screen.getByText(/Bitten Sie die Autorin\./)).toBeTruthy();
  });
});

describe("ReviewPage", () => {
  it("shows what changes in plain words and as a text compare", async () => {
    shown(release());
    expect(await screen.findByText("Schritt hinzugefügt: Ablegen")).toBeTruthy();
    expect(screen.getByText("Schritt verschoben: Rechnung lesen von 1 nach 2")).toBeTruthy();
    expect(screen.getByText("Verglichen mit Version 1.0.")).toBeTruthy();
    expect(screen.getByLabelText("entfernt").textContent).toContain("duration: 1h");
    expect(screen.getByLabelText("hinzugefügt").textContent).toContain("duration: 2h");
    expect(screen.getByRole("status").textContent).toMatch(/^Wartet auf Prüfung seit /);
  });

  it("says when no one can fill the service account slot any more (round 2, no. 11)", async () => {
    shown(
      release({
        slots: ["reviewer", "service_account"],
        review: { changes: [], compare: { lines: [], cut: false }, version_before: null, unfillable: { slot: "service_account", account: "svc-flow-demo" } },
      }),
    );
    expect(await screen.findByText(/Den Platz „Dienstkonto“ kann niemand mehr füllen: Das Recht „zuordnen“ für svc-flow-demo/)).toBeTruthy();
  });

  it("marks the steps that depend on a model answer with the notice (FLO-45-A9)", async () => {
    const r = release();
    shown(
      release({
        review: {
          changes: [],
          compare: { lines: [], cut: false },
          version_before: null,
          model_dependent: [
            { step: "Rechnung prüfen", models: ["Rechnung lesen"] },
            { step: "Mitteilen", models: ["Rechnung lesen", "Betrag schätzen"] },
            { step: 7, models: ["x"] },
            { step: "Ohne Modell", models: "Rechnung lesen" },
          ],
        },
      }),
    );
    const card = await screen.findByRole("article", { name: "Modellabhängige Schritte" });
    const note = card.querySelector(".pk-alert");
    expect(note?.getAttribute("role")).toBe("note");
    expect(note?.getAttribute("data-pk-tone")).toBe("warning");
    expect(note?.querySelector("svg.pk-icon")?.getAttribute("aria-hidden")).toBe("true");
    expect(note?.textContent).toContain("Antwort eines Modells");
    const list = screen.getByRole("list", { name: "Modellabhängige Schritte" });
    const rows = list.querySelectorAll("li");
    expect(rows).toHaveLength(3);
    expect(rows[0]!.textContent).toContain("Rechnung prüfen");
    expect(rows[0]!.textContent).toContain("Antwort von: Rechnung lesen");
    expect(rows[0]!.textContent).toContain("modellabhängig");
    expect(rows[1]!.textContent).toContain("Antwort von: Rechnung lesen, Betrag schätzen");
    expect(rows[2]!.textContent).toContain("Ohne Modell");
    expect(rows[2]!.textContent).not.toContain("Antwort von");
    expect(r.modelDependent).toEqual([]);
  });

  it("shows no model notice for a version without a model-dependent step", async () => {
    shown(release());
    await screen.findByText("Schritt hinzugefügt: Ablegen");
    expect(screen.queryByText("Modellabhängige Schritte")).toBeNull();
    expect(screen.queryByText("modellabhängig")).toBeNull();
  });

  it("shows no decision buttons on the own version, only the fixed text", async () => {
    shown(release({ self_review: true }));
    expect(await screen.findByText("Sie können Ihre eigene Version nicht prüfen.")).toBeTruthy();
    expect(screen.getByText("Es wurde nichts geändert.")).toBeTruthy();
    expect(screen.getByText("Bitten Sie eine zweite Person mit der Rolle Flow-Prüfer um die Prüfung.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Freigeben" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Ablehnen" })).toBeNull();
  });

  it("marks a decision by the author as self-reviewed (FLO-07-A3, OPS-18-A4)", async () => {
    shown(
      release({
        state: "approved",
        decisions: [
          { slot: "reviewer", person: "P-anna", decision: "approve", reason: null, decided_at: "2026-11-22T10:00:00+00:00", selbstfreigabe: true },
        ],
      }),
    );
    const decisions = await screen.findByRole("list", { name: "Entscheidungen" });
    expect(decisions.textContent).toContain("P-anna");
    expect(decisions.textContent).toContain("selbst geprüft");
  });

  it("shows no badge on a decision by a second person", async () => {
    shown(
      release({
        state: "approved",
        decisions: [
          { slot: "reviewer", person: "P-ben", decision: "approve", reason: null, decided_at: "2026-11-22T10:00:00+00:00", selbstfreigabe: false },
        ],
      }),
    );
    const decisions = await screen.findByRole("list", { name: "Entscheidungen" });
    expect(decisions.textContent).toContain("P-ben");
    expect(decisions.textContent).not.toContain("selbst geprüft");
  });

  it("names the reviewer by the display name of the directory (FLOW-108)", async () => {
    shown(
      release({
        state: "approved",
        submitter_name: "Anna Albers",
        decisions: [
          { slot: "reviewer", person: "P-ben", name: "Ben Berger", decision: "approve", reason: null, decided_at: "2026-11-22T10:00:00+00:00" },
        ],
      }),
    );
    const decisions = await screen.findByRole("list", { name: "Entscheidungen" });
    expect(decisions.textContent).toContain("Geprüft von Ben Berger");
    expect(decisions.textContent).not.toContain("P-ben");
  });

  it("names a reviewer without a display name by the id (FLOW-108)", async () => {
    shown(
      release({
        state: "rejected",
        decisions: [{ slot: "reviewer", person: "P-ben", name: "", decision: "reject", reason: "Betrag fehlt.", decided_at: "2026-11-22T10:00:00+00:00" }],
      }),
    );
    const decisions = await screen.findByRole("list", { name: "Entscheidungen" });
    expect(decisions.textContent).toContain("Abgelehnt von P-ben");
    expect(screen.getByRole("status").textContent).toBe("Abgelehnt von P-ben");
  });

  it("names the rejecting person and the submitter by their display names (FLOW-108)", async () => {
    const rejected = release({
      state: "rejected",
      submitter_name: "Anna Albers",
      decisions: [
        { slot: "reviewer", person: "P-ben", name: "Ben Berger", decision: "reject", reason: "Betrag fehlt.", decided_at: "2026-11-22T10:00:00+00:00" },
      ],
    });
    const send = vi.fn(async (): Promise<Result<Release>> => ({ kind: "ok", value: rejected }));
    const { read } = shown(release({ submitter_name: "Anna Albers" }), send);
    fireEvent.change(await screen.findByLabelText("Begründung (Pflicht bei Ablehnung)"), { target: { value: "Betrag fehlt." } });
    fireEvent.click(screen.getByRole("button", { name: "Ablehnen" }));
    expect(screen.getByRole("dialog").textContent).toContain("Anna Albers");
    read.mockResolvedValue({ kind: "ok", value: rejected });
    await act(async () => {
      fireEvent.click(screen.getAllByRole("button", { name: "Ablehnen" })[1]!);
    });
    expect(screen.getByRole("status").textContent).toBe("Abgelehnt von Ben Berger");
  });

  it("shows the fixed text when the API refuses the own review", async () => {
    const send = vi.fn(async () => ({ kind: "refused" as const, status: 403, code: "FLOW-REVIEW-SELF" }));
    shown(release(), send);
    fireEvent.click(await screen.findByRole("button", { name: "Freigeben" }));
    await act(async () => {
      fireEvent.click(screen.getAllByRole("button", { name: "Freigeben" })[1]!);
    });
    expect(screen.getByText("Sie können Ihre eigene Version nicht prüfen.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Freigeben" })).toBeNull();
  });

  it("rejects only with a reason, which the author sees afterwards", async () => {
    const rejected = release({
      state: "rejected",
      decisions: [{ slot: "reviewer", person: "P-ben", decision: "reject", reason: "Betrag fehlt.", decided_at: "2026-11-22T10:00:00+00:00" }],
    });
    const send = vi.fn(async (): Promise<Result<Release>> => ({ kind: "ok", value: rejected }));
    const { read } = shown(release(), send);
    const reject = (await screen.findByRole("button", { name: "Ablehnen" })) as HTMLButtonElement;
    expect(reject.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Begründung (Pflicht bei Ablehnung)"), { target: { value: "Betrag fehlt." } });
    fireEvent.click(reject);
    const dialog = screen.getByRole("dialog");
    expect(dialog.textContent).toContain("„ra1“");
    expect(dialog.textContent).toContain("P-anna");
    read.mockResolvedValue({ kind: "ok", value: rejected });
    await act(async () => {
      fireEvent.click(screen.getAllByRole("button", { name: "Ablehnen" })[1]!);
    });
    expect(send).toHaveBeenCalledWith(12, "reviewer", "reject", "Betrag fehlt.", "c");
    expect(screen.getByRole("status").textContent).toBe("Abgelehnt von P-ben");
    expect(screen.getByText("Begründung: Betrag fehlt.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Jetzt aktivieren" })).toBeNull();
  });

  it("activates a reviewed version after a confirmation that names the workflow", async () => {
    const turnOn = vi.fn(async () => ({ kind: "ok" as const, value: "2.0" }));
    const { read } = shown(release({ state: "approved" }), vi.fn(), turnOn);
    fireEvent.click(await screen.findByRole("button", { name: "Jetzt aktivieren" }));
    expect(screen.getByRole("status").textContent).toBe("Geprüft, aber noch nicht aktiv");
    const dialog = screen.getByRole("dialog");
    expect(dialog.getAttribute("data-action-class")).toBe("others");
    expect(dialog.textContent).toContain("Betrifft 1 Ablauf: „ra1“");
    expect(within(dialog).queryByRole("note")).toBeNull();
    expect(document.activeElement?.textContent).toBe("Abbrechen");
    read.mockResolvedValue({ kind: "ok", value: release({ state: "active", activated_at: "2026-11-22T11:00:00+00:00" }) });
    await act(async () => {
      fireEvent.click(screen.getAllByRole("button", { name: "Jetzt aktivieren" })[1]!);
    });
    expect(turnOn).toHaveBeenCalledWith(12, "c");
    expect(screen.getByRole("status").textContent).toMatch(/^Aktiv seit .* \(Version 2\.0\)$/);
  });

  it("says what the workflow does in order, links it and folds the text compare away (round 2, no. 9)", async () => {
    const review = {
      changes: [],
      compare: { lines: [], cut: false },
      version_before: null,
      outline: [
        { kind: "trigger", depth: 0, name: "hand", block: { de: "Von Hand starten", en: "Start by hand" } },
        { kind: "step", depth: 0, name: "Chef fragen", block: { de: "Freigabe", en: "Approval" } },
        { kind: "step", depth: 1, name: "tell", block: { de: "Benachrichtigen", en: "Notify" } },
        { kind: "step", depth: 1, name: "file", titled: false, block: { de: "Zwischenergebnis ablegen", en: "File" } },
      ],
    };
    shown(release({ review }), vi.fn(), vi.fn());
    const items = await screen.findAllByRole("listitem");
    expect(items.map((i) => i.textContent)).toContain("Start: hand (Von Hand starten)");
    expect(items.map((i) => i.textContent)).toContain("tell (Benachrichtigen)");
    // Without a title of its own only the block is named, not the id.
    expect(items.map((i) => i.textContent)).toContain("Zwischenergebnis ablegen");
    expect(screen.getByRole("link", { name: /im Editor ansehen/ }).getAttribute("href")).toBe("/workflows/ra1");
    expect(screen.getByText("Textvergleich der Definition zeigen").tagName).toBe("SUMMARY");
  });

  it("says before the activation that the files already in a folder start runs (round 2, no. 8)", async () => {
    const review = { changes: [], compare: { lines: [], cut: false }, version_before: null, existing_files: [{ directory: "eingang", subfolders: true }, { directory: "", subfolders: false }] };
    shown(release({ state: "approved", review }), vi.fn(), vi.fn());
    fireEvent.click(await screen.findByRole("button", { name: "Jetzt aktivieren" }));
    const notes = within(screen.getByRole("dialog")).getAllByRole("note");
    expect(notes.map((n) => n.textContent)).toEqual([
      "Achtung: Beim Aktivieren startet für jede Datei, die schon im Ordner „eingang“ oder in seinen Unterordnern liegt, ein Lauf, nicht nur für neue. Wer das nicht will, verschiebt die vorhandenen Dateien vorher.",
      "Achtung: Beim Aktivieren startet für jede Datei, die schon im Ordner der Verbindung liegt, ein Lauf, nicht nur für neue. Wer das nicht will, verschiebt die vorhandenen Dateien vorher.",
    ]);
  });

  it("after the own decision keeps the compare, drops the buttons and says what waits", async () => {
    const decided = release({
      slots: ["reviewer", "data_owner"],
      decisions: [{ slot: "reviewer", person: "P-ben", decision: "approve", reason: null, decided_at: "2026-11-22T10:00:00+00:00" }],
    });
    const send = vi.fn(async (): Promise<Result<Release>> => ({ kind: "ok", value: release({ review: {} }) }));
    const { read } = shown(release({ change_note: "Betrag jetzt Pflicht." }), send);
    expect(await screen.findByText("Notiz zur Änderung: Betrag jetzt Pflicht.")).toBeTruthy();
    expect(screen.getByText(/^Eingereicht von P-anna am /)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Freigeben" }));
    read.mockResolvedValue({ kind: "ok", value: decided });
    await act(async () => {
      fireEvent.click(screen.getAllByRole("button", { name: "Freigeben" })[1]!);
    });
    expect(screen.queryByRole("button", { name: "Freigeben" })).toBeNull();
    expect(screen.getByText(/Ihre Entscheidung ist gespeichert\. Die Version wartet noch auf weitere Prüfungen\./)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Zu meinen Aufgaben" }).getAttribute("href")).toBe("/tasks");
    expect(screen.getByLabelText("hinzugefügt").textContent).toContain("duration: 2h");
  });

  it("offers Aktivieren only to whom flow-api lets activate, and names the workflow by its title", async () => {
    shown(release({ state: "approved", may_activate: false, title: "Rechnung prüfen" }));
    expect(await screen.findByText(/Aktivieren darf bei dieser Version nur/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Jetzt aktivieren" })).toBeNull();
    cleanup();
    shown(release({ state: "submitted", title: "Rechnung prüfen" }));
    fireEvent.click(await screen.findByRole("button", { name: "Freigeben" }));
    expect(screen.getByRole("dialog").textContent).toContain("„Rechnung prüfen“");
  });

  it("cancels every dialog by button, Escape and a click beside it without a change", async () => {
    const turnOn = vi.fn();
    shown(release({ state: "approved" }), vi.fn(), turnOn);
    const open = async () => fireEvent.click(await screen.findByRole("button", { name: "Jetzt aktivieren" }));
    await open();
    fireEvent.click(screen.getByRole("button", { name: "Abbrechen" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    await open();
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    await open();
    fireEvent.click(screen.getByTestId("confirm-backdrop"));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(turnOn).not.toHaveBeenCalled();
  });

  it("classes every writing action of the console", () => {
    for (const action of Object.keys(actions) as (keyof typeof actions)[]) {
      expect(["reversible", "final", "others"]).toContain(classOf(action));
    }
  });
});
