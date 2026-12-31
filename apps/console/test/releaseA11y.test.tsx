// Accessibility of the test run, review and versions pages (FLO-13, PLT-75):
// axe-core with the tags of the kit's baseline over their main states.
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import axe from "axe-core";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ReviewPage } from "../src/Review";
import { TestRunPage } from "../src/TestRun";
import { VersionsPage } from "../src/Versions";
import { readRelease, readTrial, type Release } from "../src/releaseApi";
import { EditorSubmit } from "../src/EditorSubmit";
import { SubmitDialog } from "../src/SubmitDialog";
import type { Preview, SubmitApi } from "../src/submitApi";

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];

afterEach(() => {
  cleanup();
  document.documentElement.removeAttribute("data-theme");
});

async function violations(): Promise<string[]> {
  const result = await axe.run(document.body, { runOnly: { type: "tag", values: TAGS }, resultTypes: ["violations"] });
  return result.violations.map((v) => `${v.impact ?? "unknown"} ${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
}

const RELEASE = readRelease({
  id: 3,
  workflow: "ra1",
  state: "submitted",
  submitter: "P-anna",
  decisions: [],
  review: {
    changes: [{ kind: "step_changed", name: "Warten" }],
    compare: { lines: [{ op: "+", text: "a" }] },
    model_dependent: [{ step: "Mitteilen", models: ["Lesen"] }],
  },
}) as Release;

describe("release pages", () => {
  it("has no violations in the result of a failed test run", async () => {
    const trial = readTrial({
      outcome: "failed",
      steps: [
        { step: "a", state: "would_send", writes: true, input: { x: 1 } },
        { step: "b", state: "failed", problem: { class: "expression" } },
      ],
      not_reached: ["c"],
    });
    const result = vi.fn(async () => ({ result: { kind: "ok" as const, value: trial }, input: { x: 1 }, approval: "approved" as const }));
    render(<TestRunPage lang="de" csrf="c" workflow="ra1" trial="r-1" result={result} forget={vi.fn()} />);
    await screen.findByRole("table");
    expect(await violations()).toEqual([]);
  });

  it("has no violations when the test run asks for a new sign-in", async () => {
    const result = vi.fn(async () => ({
      result: { kind: "refused" as const, status: 401, code: "FLOW-TRIAL-SIGN-IN-REQUIRED" },
      input: null,
      approval: null,
    }));
    render(<TestRunPage lang="de" csrf="c" workflow="ra1" trial="r-1" result={result} forget={vi.fn()} />);
    await screen.findByRole("link", { name: "Erneut anmelden" });
    expect(await violations()).toEqual([]);
  });

  it("has no violations in the review with its dialog open", async () => {
    render(<ReviewPage lang="de" csrf="c" releaseId="3" slot="reviewer" read={vi.fn(async () => ({ kind: "ok" as const, value: RELEASE }))} />);
    await screen.findByRole("article", { name: "Modellabhängige Schritte" });
    expect(await violations()).toEqual([]);
    fireEvent.click(await screen.findByRole("button", { name: "Freigeben" }));
    expect(await violations()).toEqual([]);
  });

  it("has no violations in the version list", async () => {
    const versions = [
      { version: "1.1", active: true, changeNote: "", createdAt: "" },
      { version: "1.0", active: false, changeNote: "", createdAt: "" },
    ];
    await act(async () => {
      render(<VersionsPage lang="de" csrf="c" workflow="ra1" read={vi.fn(async () => ({ kind: "ok" as const, value: versions }))} />);
    });
    await screen.findByRole("table");
    expect(await violations()).toEqual([]);
  });

  const PREVIEW: Preview = {
    allowed: true,
    reason: null,
    level: "T",
    reasons: ["shared_folder"],
    slots: ["reviewer"],
    deputyRequired: false,
    deputy: null,
    fourEyes: true,
    changes: [{ kind: "step_added", name: "Ablage", from: "", to: "" }],
    lines: [{ op: "+", text: "a" }],
    cut: false,
    refused: [],
  };
  const DEPUTY: Preview = { ...PREVIEW, level: "H", reasons: ["effect:write"], slots: ["reviewer", "data_owner"], deputyRequired: true, deputy: "P-bert" };
  const API: SubmitApi = {
    preview: vi.fn(async () => ({ ...PREVIEW, allowed: false, reason: "no_edit_right" as const })),
    submit: vi.fn(async () => ({ kind: "refused" as const, status: 422, code: "FLOW-DEPUTY-REQUIRED", title: "Vertretung fehlt." })),
    latest: vi.fn(async () => null),
    stored: vi.fn(async () => null),
  };

  for (const theme of ["light", "dark"]) {
    for (const [name, preview] of [
      ["level T", PREVIEW],
      ["level H with deputy", DEPUTY],
    ] as const) {
      it(`has no violations in the submit dialog at ${name}, ${theme} theme`, async () => {
        document.documentElement.setAttribute("data-theme", theme);
        render(<SubmitDialog lang="de" csrf="c" name="ra1" definition="{}" preview={preview} api={API} onDone={vi.fn()} onCancel={vi.fn()} />);
        await screen.findByRole("dialog");
        expect(await violations()).toEqual([]);
        fireEvent.click(screen.getByRole("button", { name: "Einreichen" }));
        await screen.findByRole("alert");
        expect(await violations()).toEqual([]);
      });
    }

    it(`has no violations in the disabled action with its reason, ${theme} theme`, async () => {
      document.documentElement.setAttribute("data-theme", theme);
      render(<EditorSubmit lang="de" csrf="c" workflow="ra1" api={API} current={() => "{}"} prepare={async () => true} saves={1} at={() => ({})} blocked={null} />);
      await screen.findByText("Sie dürfen diesen Ablauf nicht bearbeiten und darum nicht einreichen.");
      expect(await violations()).toEqual([]);
    });
  }
});
