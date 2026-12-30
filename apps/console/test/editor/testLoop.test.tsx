import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Editor } from "../../src/editor/Editor";
import { TestLauncher, type LaunchRequest } from "../../src/editor/TestLauncher";
import { TrialPanel, type TrialShown } from "../../src/editor/TrialPanel";
import { armCarry, canonical, carryArmed, carryForget, carryIn, carryOut } from "../../src/editor/carry";
import { asksRerun } from "../../src/editor/trialKeys";
import { begin, record } from "../../src/editor/history";
import type { Result, Trial, TrialRequest, TrialSample } from "../../src/releaseApi";
import type { Definition } from "../../src/editor/structure";
import { BLOCKS, fiveSteps } from "./fixtures";

// The test loop for people who test a lot (power-user round, 2026-12-30).

afterEach(cleanup);
beforeEach(() => {
  window.sessionStorage.clear();
  window.localStorage.clear();
  armCarry("");
  carryForget("purchase");
});

const TRIAL: Trial = {
  workflow: "purchase",
  outcome: "succeeded",
  steps: [{ step: "request", state: "succeeded", writes: false, input: {}, output: { item: "Monitor" }, approval: null, problemClass: null, problemCode: null, read: false }],
  notReached: [],
};
const SHOWN: TrialShown = { trial: TRIAL, input: { item: "Monitor", price: 340 }, approval: "rejected" };

const sample = (): Promise<Result<TrialSample>> => Promise.resolve({ kind: "ok", value: { trigger: "request", input: { item: "Stuhl" }, placeholders: [] } });

function launcher(props: { last?: TrialShown | null; request?: LaunchRequest | null; prepare?: () => Promise<boolean> } = {}) {
  const run = vi.fn<(request: TrialRequest, csrf: string) => Promise<Result<string>>>(() => Promise.resolve({ kind: "ok", value: "https://id.example/authorize" }));
  const go = vi.fn();
  const prepare = props.prepare ?? vi.fn(() => Promise.resolve(true));
  const view = render(
    <TestLauncher lang="de" csrf="c1" workflow="purchase" prepare={prepare} run={run} sample={sample} go={go} definition={() => fiveSteps()} last={props.last ?? null} request={props.request ?? null} />,
  );
  return { run, go, prepare, view };
}

describe("again without the form", () => {
  it("runs the shown test run again with its input on request", async () => {
    const { run, go, view } = launcher({ last: SHOWN });
    view.rerender(
      <TestLauncher lang="de" csrf="c1" workflow="purchase" prepare={() => Promise.resolve(true)} run={run} sample={sample} go={go} definition={() => fiveSteps()} last={SHOWN} request={{ seq: 1, until: null, direct: true }} />,
    );
    await waitFor(() => expect(go).toHaveBeenCalledWith("https://id.example/authorize"));
    expect(run.mock.calls[0]?.[0]).toMatchObject({ workflow: "purchase", input: { item: "Monitor", price: 340 }, approval: "rejected", page: "editor" });
    expect(run.mock.calls[0]?.[0]).not.toHaveProperty("until");
    expect(screen.queryByRole("form")).toBeNull();
    // The undo history goes along across the sign-in.
    expect(carryArmed("purchase")).toBe(true);
  });

  it("stops after the step asked for and keeps that stop for the next time", async () => {
    const { run, go, view } = launcher({ last: SHOWN });
    view.rerender(
      <TestLauncher lang="de" csrf="c1" workflow="purchase" prepare={() => Promise.resolve(true)} run={run} sample={sample} go={go} definition={() => fiveSteps()} last={SHOWN} request={{ seq: 1, until: "lead", direct: true }} />,
    );
    await waitFor(() => expect(run).toHaveBeenCalledOnce());
    expect(run.mock.calls[0]?.[0].until).toBe("lead");
    cleanup();
    const again = launcher({ last: SHOWN });
    again.view.rerender(
      <TestLauncher lang="de" csrf="c1" workflow="purchase" prepare={() => Promise.resolve(true)} run={again.run} sample={sample} go={again.go} definition={() => fiveSteps()} last={SHOWN} request={{ seq: 1, until: null, direct: true }} />,
    );
    await waitFor(() => expect(again.run).toHaveBeenCalledOnce());
    expect(again.run.mock.calls[0]?.[0].until).toBe("lead");
  });

  it("opens the form with the stop chosen when there is no test run to repeat", async () => {
    const { run, view } = launcher();
    view.rerender(
      <TestLauncher lang="de" csrf="c1" workflow="purchase" prepare={() => Promise.resolve(true)} run={run} sample={sample} go={vi.fn()} definition={() => fiveSteps()} last={null} request={{ seq: 1, until: "lead", direct: true }} />,
    );
    const form = await screen.findByRole("form", { name: "Probelauf mit Beispieldaten" });
    expect((within(form).getByRole("combobox", { name: "Anhalten nach" }) as HTMLSelectElement).value).toBe("lead");
    expect(run).not.toHaveBeenCalled();
  });

  it("shows the refusal in the form when the draft could not be saved", async () => {
    const { run, view } = launcher({ last: SHOWN, prepare: () => Promise.resolve(false) });
    view.rerender(
      <TestLauncher lang="de" csrf="c1" workflow="purchase" prepare={() => Promise.resolve(false)} run={run} sample={sample} go={vi.fn()} definition={() => fiveSteps()} last={SHOWN} request={{ seq: 1, until: null, direct: true }} />,
    );
    expect(await screen.findByRole("form", { name: "Probelauf mit Beispieldaten" })).toBeTruthy();
    expect(run).not.toHaveBeenCalled();
  });

  it("Ctrl+Enter runs the last test run again, Cmd+Enter as well", async () => {
    const user = userEvent.setup();
    const { run } = launcher({ last: SHOWN });
    await user.keyboard("{Control>}{Enter}{/Control}");
    await waitFor(() => expect(run).toHaveBeenCalledOnce());
    expect(run.mock.calls[0]?.[0].input).toEqual({ item: "Monitor", price: 340 });
  });

  it("Ctrl+Enter opens the form without a test run and starts it from inside", async () => {
    const user = userEvent.setup();
    const { run } = launcher();
    await user.keyboard("{Meta>}{Enter}{/Meta}");
    const form = await screen.findByRole("form", { name: "Probelauf mit Beispieldaten" });
    const item = await within(form).findByRole("textbox", { name: "Item" });
    await user.click(item);
    await user.keyboard("{Control>}{Enter}{/Control}");
    await waitFor(() => expect(run).toHaveBeenCalledOnce());
  });

  it("names its keys for assistive technology", () => {
    launcher();
    expect(screen.getByRole("button", { name: "Testen" }).getAttribute("aria-keyshortcuts")).toBe("Control+Enter Meta+Enter");
  });
});

describe("the key of the test loop", () => {
  const key = (over: Partial<KeyboardEvent> = {}) =>
    ({ key: "Enter", ctrlKey: true, metaKey: false, altKey: false, shiftKey: false, repeat: false, defaultPrevented: false, target: document.body, ...over }) as KeyboardEvent;

  it("is Ctrl or Cmd with Enter, outside of fields", () => {
    expect(asksRerun(key())).toBe(true);
    expect(asksRerun(key({ ctrlKey: false, metaKey: true }))).toBe(true);
    expect(asksRerun(key({ ctrlKey: false }))).toBe(false);
    expect(asksRerun(key({ shiftKey: true }))).toBe(false);
    expect(asksRerun(key({ repeat: true }))).toBe(false);
    expect(asksRerun(key({ target: document.createElement("textarea") }))).toBe(false);
    expect(asksRerun(key({ defaultPrevented: true }))).toBe(false);
  });
});

describe("the panel of a test run", () => {
  function panel(onRerun?: () => void, shown: TrialShown = SHOWN) {
    return render(
      <TrialPanel lang="de" shown={shown} label={(id) => id} inspected={null} onInspect={vi.fn()} replay={null} onReplay={vi.fn()} onClose={vi.fn()} {...(onRerun === undefined ? {} : { onRerun })} />,
    );
  }

  it("offers to test again, not while the test run still walks", async () => {
    const user = userEvent.setup();
    const onRerun = vi.fn();
    const { unmount } = panel(onRerun);
    await user.click(screen.getByRole("button", { name: "Erneut testen" }));
    expect(onRerun).toHaveBeenCalledOnce();
    unmount();
    panel(onRerun, { ...SHOWN, running: true });
    expect((screen.getByRole("button", { name: "Erneut testen" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("folds to its first line and remembers it", async () => {
    const user = userEvent.setup();
    const { unmount } = panel();
    const fold = screen.getByRole("button", { name: "Einklappen" });
    expect(fold.getAttribute("aria-expanded")).toBe("true");
    await user.click(fold);
    expect(screen.getByRole("button", { name: "Ausklappen" }).getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("list", { name: "Schritte" })).toBeNull();
    unmount();
    panel();
    expect(screen.getByRole("button", { name: "Ausklappen" })).toBeTruthy();
  });
});

describe("Bis hier testen in the step menu", () => {
  it("starts a test run that stops after the step", async () => {
    const user = userEvent.setup();
    const onTestUntil = vi.fn();
    render(<Editor lang="de" initial={fiveSteps()} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} onTestUntil={onTestUntil} />);
    await user.click(screen.getByRole("button", { name: "Aktionen für Teamleitung" }));
    await user.click(screen.getByRole("menuitem", { name: "Bis hier testen" }));
    expect(onTestUntil).toHaveBeenCalledWith("lead");
  });

  it("is not offered on a step the engine runs inside another (set values)", async () => {
    const user = userEvent.setup();
    render(<Editor lang="de" initial={fiveSteps()} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} onTestUntil={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Aktionen für Prüfen" }));
    expect(screen.queryByRole("menuitem", { name: "Bis hier testen" })).toBeNull();
  });

  it("is not offered on the trigger or without a test launcher", async () => {
    const user = userEvent.setup();
    render(<Editor lang="de" initial={fiveSteps()} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} />);
    await user.click(screen.getByRole("button", { name: "Aktionen für Teamleitung" }));
    expect(screen.queryByRole("menuitem", { name: "Bis hier testen" })).toBeNull();
  });
});

describe("the summary of a test run", () => {
  it("says 1 Schritt for a single step", () => {
    render(<TrialPanel lang="de" shown={SHOWN} label={(id) => id} inspected={null} onInspect={vi.fn()} replay={null} onReplay={vi.fn()} onClose={vi.fn()} />);
    expect(screen.getByText(/Durchlaufen: 1 Schritt\./)).toBeTruthy();
  });
});

describe("from a shown test run back to the draft", () => {
  it("offers settings and Bis hier testen in the step menu while the test run is shown", async () => {
    const user = userEvent.setup();
    const onCloseTrial = vi.fn();
    const onTestUntil = vi.fn();
    render(<Editor lang="de" initial={fiveSteps()} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} trial={SHOWN} onCloseTrial={onCloseTrial} onTestUntil={onTestUntil} />);
    await user.click(screen.getByRole("button", { name: "Aktionen für Teamleitung" }));
    const menu = screen.getByRole("menu");
    expect(within(menu).queryByRole("menuitem", { name: "Löschen" })).toBeNull();
    await user.click(within(menu).getByRole("menuitem", { name: "Bis hier testen" }));
    expect(onTestUntil).toHaveBeenCalledWith("lead");
    await user.click(screen.getByRole("button", { name: "Aktionen für Teamleitung" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    expect(onCloseTrial).toHaveBeenCalledOnce();
  });

  it("opens the step's settings from its result", async () => {
    const user = userEvent.setup();
    const onEdit = vi.fn();
    render(<TrialPanel lang="de" shown={SHOWN} label={(id) => id} inspected="request" onInspect={vi.fn()} replay={null} onReplay={vi.fn()} onClose={vi.fn()} onEdit={onEdit} />);
    await user.click(screen.getByRole("button", { name: "Schritt bearbeiten" }));
    expect(onEdit).toHaveBeenCalledWith("request");
  });
});

describe("the undo history across the sign-in of a test run", () => {
  const changed = (d: Definition): Definition => {
    const next = structuredClone(d) as Definition & { spec: { steps: Record<string, unknown>[] } };
    next.spec.steps[0] = { ...next.spec.steps[0], title: "Geprüft" };
    return next;
  };

  it("comes back once when it leads to the draft the page opened", () => {
    const before = fiveSteps();
    const after = changed(before);
    expect(carryOut("purchase", record(begin(before), after))).toBe(true);
    // The draft comes back from the server with its keys in another order.
    const reloaded = JSON.parse(canonical(after)) as Definition;
    const back = carryIn("purchase", reloaded);
    expect(back?.past).toHaveLength(1);
    expect(back?.present).toBe(reloaded);
    // An editor mounted again while the page opens gets it as well.
    expect(window.sessionStorage.getItem("flow-editor-history:purchase")).toBeNull();
    expect(carryIn("purchase", reloaded)?.past).toHaveLength(1);
  });

  it("is dropped when the draft changed meanwhile", () => {
    const before = fiveSteps();
    carryOut("purchase", record(begin(before), changed(before)));
    expect(carryIn("purchase", before)).toBeNull();
  });

  it("lets the editor undo the change made before the test run", async () => {
    const user = userEvent.setup();
    const before = fiveSteps();
    const after = changed(before);
    carryOut("purchase", record(begin(before), after));
    render(<Editor lang="de" initial={after} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} carry={{ workflow: "purchase", restore: true }} />);
    const undo = screen.getByRole("button", { name: "Rückgängig" }) as HTMLButtonElement;
    expect(undo.disabled).toBe(false);
    await user.click(undo);
    expect(screen.getByRole("button", { name: "Aktionen für Prüfen" })).toBeTruthy();
  });

  it("is written when the page leaves for a test run, not on other ways out", () => {
    const before = fiveSteps();
    render(<Editor lang="de" initial={before} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} carry={{ workflow: "purchase", restore: false }} />);
    act(() => {
      window.dispatchEvent(new Event("pagehide"));
    });
    expect(window.sessionStorage.getItem("flow-editor-history:purchase")).toBeNull();
    armCarry("purchase");
    act(() => {
      window.dispatchEvent(new Event("pagehide"));
    });
    expect(window.sessionStorage.getItem("flow-editor-history:purchase")).not.toBeNull();
  });
});
