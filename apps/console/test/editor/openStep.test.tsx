import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Editor } from "../../src/editor/Editor";
import { hasStep, ownStepId, stepAddress, stepOfAddress } from "../../src/editor/openStep";
import { BLOCKS, fiveSteps } from "./fixtures";

afterEach(() => {
  cleanup();
  window.history.replaceState(null, "", "/");
});

// "Im Editor an diesem Schritt öffnen" from the run view (feedback 2026-12-30).
describe("opening the editor at a step of a run", () => {
  it("links a step by its own id, also one in a branch", () => {
    expect(ownStepId("pruefen")).toBe("pruefen");
    expect(ownStepId("write/check")).toBe("check");
    expect(ownStepId("check[0]/too-high")).toBe("too-high");
    expect(stepAddress("ust-id", "write/check")).toBe("/workflows/ust-id/edit?step=check");
  });

  it("reads ?step= once and takes out only its own parameter", () => {
    window.history.replaceState(null, "", "/workflows/w/edit?step=lead&trial=7");
    expect(stepOfAddress()).toBe("lead");
    expect(window.location.search).toBe("?trial=7");
    expect(stepOfAddress()).toBeNull();
  });

  it("reads no id a step cannot have", () => {
    window.history.replaceState(null, "", "/workflows/w/edit?step=%3Cb%3E");
    expect(stepOfAddress()).toBeNull();
    expect(window.location.search).toBe("");
  });

  it("knows the steps and triggers of the draft", () => {
    expect(hasStep(fiveSteps(), "mail")).toBe(true);
    expect(hasStep(fiveSteps(), "request")).toBe(true);
    expect(hasStep(fiveSteps(), "gone")).toBe(false);
  });

  it("opens the settings of the step from the start", () => {
    render(<Editor lang="de" initial={fiveSteps()} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} startAt="lead" />);
    expect(screen.getByRole("form", { name: "Einstellungen für Teamleitung" })).toBeTruthy();
  });
});
