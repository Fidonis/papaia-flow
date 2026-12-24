import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { notesOf, settingsDraft, withSettings, WorkflowSettings } from "../../src/editor/WorkflowSettings";
import type { Definition } from "../../src/editor/structure";
import { VersionsPage } from "../../src/Versions";

afterEach(cleanup);

const BASE: Definition = {
  apiVersion: "flow.papaia/v1beta1",
  kind: "Workflow",
  metadata: { name: "leave", title: "Urlaub" },
  spec: { triggers: [], steps: [] },
};

describe("settings of the whole workflow", () => {
  it("reads and writes them back and removes what is left empty", () => {
    const set: Definition = {
      ...BASE,
      spec: { triggers: [], steps: [], on_failure: { workflow: "alarm", channel: "stable" }, timeout: "2h", concurrency: { key: "${trigger.data.customer}", max: 2, on_conflict: "reject" } },
    };
    expect(withSettings(BASE, settingsDraft(set)).spec).toEqual(set.spec);
    expect(withSettings(set, settingsDraft(BASE)).spec).toEqual(BASE.spec);
  });

  it("offers the other workflows as failure handler and counts all runs together without a key", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    render(
      <WorkflowSettings
        lang="de"
        definition={BASE}
        workflows={[
          { workflow: "leave", title: "Urlaub" },
          { workflow: "alarm", title: "Störung melden" },
        ]}
        readOnly={false}
        onApply={onApply}
      />,
    );
    const form = screen.getByRole("form", { name: "Ablauf" });
    const handler = within(form).getByLabelText("Wenn ein Lauf scheitert, starten");
    expect(within(handler).queryByRole("option", { name: "Urlaub" })).toBeNull();
    await user.selectOptions(handler, "alarm");
    await user.type(within(form).getByLabelText("Zeitlimit eines Laufs"), "0");
    await user.click(within(form).getByRole("button", { name: "Einstellungen übernehmen" }));
    expect(onApply).not.toHaveBeenCalled();
    await user.clear(within(form).getByLabelText("Zeitlimit eines Laufs"));
    await user.type(within(form).getByLabelText("Zeitlimit eines Laufs"), "30");
    await user.selectOptions(within(form).getByLabelText("Einheit für Zeitlimit eines Laufs"), "m");
    await user.type(within(form).getByLabelText("Gleichzeitig höchstens"), "1");
    await user.click(within(form).getByRole("button", { name: "Einstellungen übernehmen" }));
    expect((onApply.mock.calls[0]?.[0] as Definition).spec).toEqual({
      triggers: [],
      steps: [],
      on_failure: { workflow: "alarm" },
      timeout: "30m",
      concurrency: { key: "all", max: 1, on_conflict: "queue" },
    });
  });
});

describe("taking a workflow out of operation", () => {
  it("asks for a reason, confirms and sends it", async () => {
    const user = userEvent.setup();
    const takeOut = vi.fn(async () => ({ kind: "ok" as const, value: true as const }));
    render(<VersionsPage lang="de" csrf="c" workflow="leave" read={vi.fn(async () => ({ kind: "ok" as const, value: [] }))} takeOut={takeOut} />);
    const button = await screen.findByRole("button", { name: "Außer Betrieb nehmen" });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    await user.type(screen.getByLabelText("Grund"), "Ersetzt durch den neuen Antrag");
    await user.click(button);
    const dialog = screen.getByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Außer Betrieb nehmen" }));
    expect(takeOut).toHaveBeenCalledWith("leave", "Ersetzt durch den neuen Antrag", "c");
    expect(await screen.findByText("Der Ablauf ist außer Betrieb.")).toBeTruthy();
  });

  it("names why it was refused, in flow-api's words", async () => {
    const user = userEvent.setup();
    const takeOut = vi.fn(async () => ({
      kind: "refused" as const,
      status: 403,
      code: "FLOW-ACCESS-STAGE-G-ONLY",
      title: "Das dürfen Sie nur bei Workflows der Risikostufe G.",
      next: "Den Betrieb fragen.",
    }));
    render(<VersionsPage lang="de" csrf="c" workflow="leave" read={vi.fn(async () => ({ kind: "ok" as const, value: [] }))} takeOut={takeOut} />);
    await user.type(await screen.findByLabelText("Grund"), "Nicht mehr gebraucht");
    await user.click(screen.getByRole("button", { name: "Außer Betrieb nehmen" }));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Außer Betrieb nehmen" }));
    expect(await screen.findByText("Das dürfen Sie nur bei Workflows der Risikostufe G. Den Betrieb fragen.")).toBeTruthy();
  });
});

describe("tags of a workflow (#63)", () => {
  it("are the labels of its definition", () => {
    const draft = { ...settingsDraft(BASE), tags: "Finanzen, team: Einkauf, " };
    const next = withSettings(BASE, draft);
    expect((next.metadata as Record<string, unknown>).labels).toEqual({ Finanzen: "", team: "Einkauf" });
    expect(settingsDraft(next).tags).toBe("Finanzen, team: Einkauf");
    expect((withSettings(next, { ...draft, tags: "" }).metadata as Record<string, unknown>).labels).toBeUndefined();
  });
});

describe("the symbol of a workflow", () => {
  it("is stored in the metadata unless it is the default, and an unknown one reads as the default", () => {
    const next = withSettings(BASE, { ...settingsDraft(BASE), icon: "calendar" });
    expect((next.metadata as Record<string, unknown>).icon).toBe("calendar");
    expect(settingsDraft(next).icon).toBe("calendar");
    expect((withSettings(next, { ...settingsDraft(next), icon: "flow" }).metadata as Record<string, unknown>).icon).toBeUndefined();
    const odd = { ...BASE, metadata: { ...(BASE.metadata as Record<string, unknown>), icon: "rocket" } };
    expect(settingsDraft(odd).icon).toBe("flow");
  });
});

describe("minutes saved by a run (#63)", () => {
  it("are kept outside the behaviour and removed when empty", () => {
    const next = withSettings(BASE, { ...settingsDraft(BASE), saved: "15" });
    expect((next.spec as Record<string, unknown>).ui).toEqual({ minutes_saved: 15 });
    expect(settingsDraft(next).saved).toBe("15");
    expect((withSettings(next, { ...settingsDraft(next), saved: "" }).spec as Record<string, unknown>).ui).toBeUndefined();
  });

  it("keeps the notes of a run as one name and template per line (ADR 0187)", () => {
    const next = withSettings(BASE, { ...settingsDraft(BASE), notes: "bestellung = ${trigger.data.nummer}\nkunde = ${steps.a.output.name}" });
    expect((next.spec as Record<string, unknown>).notes).toEqual({ bestellung: "${trigger.data.nummer}", kunde: "${steps.a.output.name}" });
    expect(settingsDraft(next).notes).toBe("bestellung = ${trigger.data.nummer}\nkunde = ${steps.a.output.name}");
    expect((withSettings(next, { ...settingsDraft(next), notes: "" }).spec as Record<string, unknown>).notes).toBeUndefined();
    expect(notesOf("Bestellung = x")).toBeNull();
    expect(notesOf("a = x\na = y")).toBeNull();
    expect(notesOf(Array.from({ length: 11 }, (_, i) => `n${i} = x`).join("\n"))).toBeNull();
  });
});
