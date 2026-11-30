// FLO-37-A6: the block "Studio-App" of an approval offers only the apps
// Studio answers for the person (GET /auth/studio-apps, read with her
// exchanged token); standalone it is locked with its reason. The server
// keeps the app's id and refuses the block standalone; the form is no control.
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { choicesOf, readCatalogue } from "../../src/editor/catalog";
import { fieldsOf } from "../../src/editor/form";
import { StepForm } from "../../src/editor/StepForm";
import { loadStudioApps, readStudioApps, type StudioApps } from "../../src/editor/studioApps";
import catalogue from "../fixtures/catalogue.json";

afterEach(cleanup);

const { blocks } = choicesOf(readCatalogue(catalogue), "de");
const approval = blocks.find((b) => b.type === "approval@1");
const FIELDS = fieldsOf(approval?.schema, "de");

const READY: StudioApps = {
  state: "ready",
  apps: [
    { app_ref: "0b5c3d4e-0000-4000-8000-000000000001", name: "Einkauf", description: "Bestellungen freigeben" },
    { app_ref: "0b5c3d4e-0000-4000-8000-000000000002", name: "Urlaubsantrag", description: "" },
  ],
};

function form(values: Readonly<Record<string, unknown>>, apps: () => Promise<StudioApps>, onApply = vi.fn()) {
  render(<StepForm lang="de" step="Freigabe" title="" fields={FIELDS} values={values} problems={[]} focus={null} studioApps={apps} onApply={onApply} onCancel={vi.fn()} />);
  return screen.getByRole("form", { name: "Einstellungen für Freigabe" });
}

const BASE = { assignees: { persons: ["P-ben"] }, outcomes: ["approve", "reject"] };

describe("the block Studio-App (FLO-37-A6)", () => {
  it("is a field of the approval with its own widget", () => {
    const field = FIELDS.find((f) => f.name === "studio_app");
    expect(field).toMatchObject({ kind: "studio_app", label: "Studio-App", required: false });
  });

  it("offers only the apps Studio answers and writes the chosen id", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    const apps = vi.fn(() => Promise.resolve(READY));
    const box = form(BASE, apps, onApply);
    await user.click(within(box).getByText("Erweitert"));
    const choice = within(box).getByRole("combobox", { name: "Studio-App" });
    await waitFor(() => expect(within(choice).getAllByRole("option").map((o) => o.textContent)).toEqual(["Keine Studio-App", "Einkauf", "Urlaubsantrag"]));
    await user.selectOptions(choice, "Einkauf");
    await user.click(within(box).getByRole("button", { name: "Übernehmen" }));
    expect(onApply).toHaveBeenCalledWith("", expect.objectContaining({ studio_app: { app_ref: "0b5c3d4e-0000-4000-8000-000000000001" } }), "");
    expect(apps).toHaveBeenCalledTimes(1);
  });

  it("removes the app again with the empty choice", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    const box = form({ ...BASE, studio_app: { app_ref: "0b5c3d4e-0000-4000-8000-000000000002" } }, () => Promise.resolve(READY), onApply);
    const choice = within(box).getByRole("combobox", { name: "Studio-App" });
    await waitFor(() => expect((choice as HTMLSelectElement).value).toBe("0b5c3d4e-0000-4000-8000-000000000002"));
    await user.selectOptions(choice, "Keine Studio-App");
    await user.click(within(box).getByRole("button", { name: "Übernehmen" }));
    expect(onApply).toHaveBeenCalledWith("", expect.objectContaining({ studio_app: "" }), "");
  });

  it("is locked with its reason standalone and changes nothing", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    const locked: StudioApps = { state: "locked", reason: "Studio ist in dieser Installation nicht eingerichtet." };
    const box = form(BASE, () => Promise.resolve(locked), onApply);
    await user.click(within(box).getByText("Erweitert"));
    const choice = within(box).getByRole("combobox", { name: "Studio-App" });
    await waitFor(() => expect((choice as HTMLSelectElement).disabled).toBe(true));
    expect(within(box).getByText("Gesperrt: Studio ist in dieser Installation nicht eingerichtet.")).toBeTruthy();
    expect(choice.getAttribute("aria-describedby")).toContain("-lock");
    await user.click(within(box).getByRole("button", { name: "Übernehmen" }));
    expect(onApply.mock.calls[0]?.[1]).not.toHaveProperty("studio_app");
  });

  it("lets an app stored before be removed while the block is locked", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    const locked: StudioApps = { state: "locked", reason: "Studio ist in dieser Installation nicht eingerichtet." };
    const box = form({ ...BASE, studio_app: { app_ref: "purchase-app" } }, () => Promise.resolve(locked), onApply);
    const choice = within(box).getByRole("combobox", { name: "Studio-App" });
    await waitFor(() => expect((choice as HTMLSelectElement).disabled).toBe(false));
    // Only the stored app and the empty choice: nothing new can be chosen.
    expect(within(choice).getAllByRole("option").map((o) => o.textContent)).toEqual(["Keine Studio-App", "purchase-app"]);
    await user.selectOptions(choice, "Keine Studio-App");
    await user.click(within(box).getByRole("button", { name: "Übernehmen" }));
    expect(onApply).toHaveBeenCalledWith("", expect.objectContaining({ studio_app: "" }), "");
  });

  it("keeps an app stored before while locked when it is not removed", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    const locked: StudioApps = { state: "locked", reason: "Studio ist in dieser Installation nicht eingerichtet." };
    const box = form({ ...BASE, studio_app: { app_ref: "purchase-app" } }, () => Promise.resolve(locked), onApply);
    const choice = within(box).getByRole("combobox", { name: "Studio-App" });
    await waitFor(() => expect((choice as HTMLSelectElement).disabled).toBe(false));
    await user.click(within(box).getByRole("button", { name: "Übernehmen" }));
    expect(onApply.mock.calls[0]?.[1]).not.toHaveProperty("studio_app");
  });

  it("keeps an app already chosen while Studio cannot be asked", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    const stored = { app_ref: "purchase-app" };
    const box = form({ ...BASE, studio_app: stored }, () => Promise.resolve({ state: "unavailable", reason: "Studio ist gerade nicht erreichbar." }), onApply);
    const choice = within(box).getByRole("combobox", { name: "Studio-App" });
    await waitFor(() => expect(within(box).getByText("Studio ist gerade nicht erreichbar.")).toBeTruthy());
    expect((choice as HTMLSelectElement).disabled).toBe(true);
    await user.click(within(box).getByRole("button", { name: "Übernehmen" }));
    expect(onApply.mock.calls[0]?.[1]).not.toHaveProperty("studio_app");
  });
});

describe("the answer of GET /auth/studio-apps", () => {
  it("reads the apps, a lock and an outage; anything else is an outage", () => {
    expect(readStudioApps({ status: 200, body: { state: "ready", apps: READY.state === "ready" ? READY.apps : [] } }, "de")).toEqual(READY);
    expect(readStudioApps({ status: 200, body: { state: "locked", code: "FLOW-STUDIO-APP-LOCKED", reason: "Gesperrt.", apps: [] } }, "de")).toEqual({ state: "locked", reason: "Gesperrt." });
    // Studio keeps a description as free text up to 2000 characters.
    const item = (description: string) => ({ status: 200, body: { state: "ready", apps: [{ app_ref: "a1", name: "Einkauf", description }] } });
    expect(readStudioApps(item("Zeile 1\nZeile 2"), "de")).toEqual({ state: "ready", apps: [{ app_ref: "a1", name: "Einkauf", description: "Zeile 1 Zeile 2" }] });
    expect(readStudioApps(item("d".repeat(2000)), "de").state).toBe("ready");
    for (const bad of [
      item("d".repeat(2001)),
      item("a\u0000b"),
      { status: 401, body: {} },
      { status: 0, body: {} },
      { status: 200, body: { state: "ready", apps: [{ app_ref: "with space", name: "x", description: "" }] } },
      { status: 200, body: { state: "ready", apps: [{ app_ref: "a1", name: "", description: "" }] } },
      { status: 200, body: { state: "ready", apps: {} } },
      { status: 200, body: { state: "other" } },
    ]) {
      expect(readStudioApps(bad, "de").state, JSON.stringify(bad)).toBe("unavailable");
    }
  });

  it("asks the console's own route in the page's language", async () => {
    const fetcher = vi.fn(() => Promise.resolve(new Response(JSON.stringify({ state: "locked", code: "FLOW-STUDIO-APP-LOCKED", reason: "Locked.", apps: [] }), { status: 200 })));
    expect(await loadStudioApps(fetcher, "en")).toEqual({ state: "locked", reason: "Locked." });
    expect(fetcher).toHaveBeenCalledWith("/auth/studio-apps", expect.objectContaining({ credentials: "same-origin", headers: expect.objectContaining({ "Accept-Language": "en" }) }));
  });
});
