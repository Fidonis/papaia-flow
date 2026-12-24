// The run list (FLOW-052, FLO-08): /runs with filters by state, workflow and
// start time over GET /api/v1/runs. flow-api decides which runs a person sees;
// the page shows what it answers and checks every filter before it asks.
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import axe from "axe-core";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { FormPage } from "../src/Forms";
import { RunsPage } from "../src/RunList";
import {
  filterSearch,
  NO_FILTER,
  parseRunFilter,
  readRunList,
  runListAddress,
  type RunFilter,
  type RunListAnswer,
} from "../src/runs";
import type { SessionState } from "../src/session";
import LISTED from "./fixtures/run-list.json";

type Row = (typeof LISTED.runs)[number];

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function answer(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

// What flow-api answers on GET /api/v1/runs; test_run_list.py of
// flow-services checks that its run_list_body builds exactly this answer.
const [PAUSED, FAILED, UNNAMED, UNKNOWN] = LISTED.runs as [Row, Row, Row, Row];
const ROWS = [PAUSED, FAILED];

const WORKFLOWS = [
  { workflow: "leave-request", title: "Urlaubsantrag" },
  { workflow: "invoice-check", title: "Rechnungsprüfung" },
];

function media(wide: boolean) {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: wide,
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
  }));
}

describe("filters of the run list", () => {
  it("searches by a note and drops a search that names no note (ADR 0187)", () => {
    const { filter } = parseRunFilter("?note=bestellung%3A%204711");
    expect(filter.note).toBe("bestellung: 4711");
    expect(runListAddress(filter, null)).toContain("note=bestellung%3A+4711");
    for (const search of ["?note=4711", "?note=Bestellung%3A4711", "?note=bestellung%3A"]) {
      expect(parseRunFilter(search)).toEqual({ filter: NO_FILTER, invalid: true });
    }
  });

  it("reads state, workflow and the days of the start from the address", () => {
    expect(parseRunFilter("?state=failed&workflow=leave-request&from=2026-11-01&to=2026-11-20")).toEqual({
      filter: { state: "failed", workflow: "leave-request", from: "2026-11-01", to: "2026-11-20", note: "" },
      invalid: false,
    });
    expect(parseRunFilter("")).toEqual({ filter: NO_FILTER, invalid: false });
    expect(parseRunFilter("?state=&workflow=")).toEqual({ filter: NO_FILTER, invalid: false });
  });

  it("drops every value it does not know and says so", () => {
    for (const search of [
      "?state=exploded",
      "?workflow=Leave%20Request",
      "?workflow=" + "a".repeat(64),
      "?from=2026-02-30",
      "?to=20.11.2026",
      "?from=2026-11-20&to=2026-11-01",
      "?run_id=7",
    ]) {
      expect(parseRunFilter(search)).toEqual({ filter: NO_FILTER, invalid: true });
    }
    // A valid filter stays when another one is dropped.
    expect(parseRunFilter("?state=failed&from=nope")).toEqual({
      filter: { ...NO_FILTER, state: "failed" },
      invalid: true,
    });
  });

  it("asks flow-api with its own names, the whole days in the browser's time zone and a page size", () => {
    const filter: RunFilter = { state: "failed", workflow: "leave-request", from: "2026-11-01", to: "2026-11-20", note: "" };
    const address = new URL(runListAddress(filter, null), "https://flow.test");
    expect(address.pathname).toBe("/api/v1/runs");
    expect(Object.fromEntries(address.searchParams)).toEqual({
      state: "failed",
      workflow: "leave-request",
      since: new Date(2026, 10, 1, 0, 0, 0, 0).toISOString(),
      until: new Date(2026, 10, 20, 23, 59, 59, 999).toISOString(),
      limit: "25",
    });
    expect(runListAddress(NO_FILTER, 7)).toBe("/api/v1/runs?limit=25&before=7");
  });

  it("writes the address of a filter without the empty fields", () => {
    expect(filterSearch({ ...NO_FILTER, state: "failed", to: "2026-11-20" })).toBe("?state=failed&to=2026-11-20");
    expect(filterSearch(NO_FILTER)).toBe("");
  });
});

describe("reading the run list", () => {
  it("reads the answer of flow-api with who each run ran as, and keeps only well-formed rows", async () => {
    const fetcher = vi.fn(async () =>
      answer(200, { ...LISTED, runs: [...LISTED.runs, { run_id: "x" }, { run_id: 3, workflow: "x" }] }),
    );
    const read = await readRunList(NO_FILTER, null, fetcher);
    expect(read).toEqual({
      kind: "ok",
      nextBefore: 4,
      runs: [
        {
          runId: 9,
          workflow: "invoice-check",
          title: "Rechnungsprüfung",
          state: "paused",
          startedAt: "2026-11-21T07:30:00+00:00",
          identity: { kind: "service", subject: "svc-flow-accounting", name: "svc-flow-accounting" },
          finishedAt: null,
          atStep: "ablegen",
          atStepTitle: "Im Archiv ablegen",
        },
        {
          runId: 7,
          workflow: "leave-request",
          title: "Urlaubsantrag",
          state: "failed",
          startedAt: "2026-11-20T08:00:00+00:00",
          identity: { kind: "person", subject: "5f0c1e2a-1111-4222-8333-944455556666", name: "Anna Albrecht" },
          finishedAt: "2026-11-20T08:00:14+00:00",
          atStep: null,
          atStepTitle: null,
        },
        {
          runId: 6,
          workflow: "leave-request",
          title: "Urlaubsantrag",
          state: "succeeded",
          startedAt: "2026-11-19T10:15:00+00:00",
          identity: { kind: "person", subject: "7d1e2f3a-2222-4333-8444-a55566667777", name: "Person 7d1e2f3a" },
          finishedAt: "2026-11-19T10:19:30+00:00",
          atStep: null,
          atStepTitle: null,
        },
        {
          runId: 5,
          workflow: "nightly-export",
          title: "nightly-export",
          state: "succeeded",
          startedAt: "2026-11-18T02:00:00+00:00",
          identity: null,
          finishedAt: "2026-11-18T02:00:42+00:00",
          atStep: null,
          atStepTitle: null,
        },
      ],
    });
    expect(fetcher).toHaveBeenCalledWith("/api/v1/runs?limit=25", {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
  });

  it("tells a refusal, a rejected filter and an unreachable flow-api apart", async () => {
    expect(await readRunList(NO_FILTER, null, async () => answer(403, {}))).toEqual({ kind: "hidden" });
    expect(await readRunList(NO_FILTER, null, async () => answer(401, {}))).toEqual({ kind: "signed-out" });
    expect(await readRunList(NO_FILTER, null, async () => answer(400, {}))).toEqual({ kind: "invalid" });
    expect(await readRunList(NO_FILTER, null, async () => answer(503, {}))).toEqual({ kind: "unreachable" });
    expect(
      await readRunList(NO_FILTER, null, async () => {
        throw new TypeError("offline");
      }),
    ).toEqual({ kind: "unreachable" });
    expect(await readRunList(NO_FILTER, null, async () => answer(200, []))).toEqual({ kind: "unreachable" });
  });
});

function page(
  search: string,
  runs: (filter: RunFilter, before: number | null) => Promise<RunListAnswer>,
  wide = true,
) {
  media(wide);
  const go = vi.fn();
  const read = vi.fn(runs);
  render(<RunsPage lang="de" search={search} read={read} readWorkflows={async () => WORKFLOWS} go={go} />);
  return { go, read };
}

const ok = (rows: readonly unknown[] = ROWS, nextBefore: number | null = null) =>
  async (): Promise<RunListAnswer> => {
    const parsed = await readRunList(NO_FILTER, null, async () => answer(200, { runs: rows, next_before: nextBefore }));
    return parsed;
  };

describe("the run list page", () => {
  it("shows each run with its workflow title linked to the run view, state, start and identity", async () => {
    page("", ok([PAUSED, FAILED, UNNAMED, UNKNOWN]));
    const table = await screen.findByRole("table");
    const rows = within(table).getAllByRole("row");
    expect(rows.map((r) => r.textContent)).toEqual([
      "AblaufNr.ZustandGestartetDauerSteht beiGestartet von",
      // A held run has no duration yet and names the step it stands at by its title.
      expect.stringMatching(/^Rechnungsprüfung9Angehalten.+–Im Archiv ablegenDienstkonto svc-flow-accounting$/),
      expect.stringMatching(/^Urlaubsantrag7Fehlgeschlagen.+14 s–Anna Albrecht$/),
      expect.stringMatching(/^Urlaubsantrag6Erfolgreich.+4 min 30 s–Person 7d1e2f3a$/),
      expect.stringMatching(/^nightly-export5Erfolgreich.+42 s–Nicht benannt$/),
    ]);
    expect(within(table).getAllByRole("link", { name: "Urlaubsantrag" }).map((a) => a.getAttribute("href"))).toEqual([
      "/runs/7",
      "/runs/6",
    ]);
    // The frame names the page: the content has no heading of its own.
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
    // Why a starter shows as a code or without a name (#66 study, 15 of 100).
    expect(screen.getByText(/^„Person“ mit einer Kennung: /)).toBeTruthy();
    expect(screen.getByText(/^„Nicht benannt“: /)).toBeTruthy();
  });

  it("is a list of rows on a narrow screen", async () => {
    page("", ok(), false);
    const list = await screen.findByRole("list", { name: "Läufe" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(within(rows[0] as HTMLElement).getByRole("link", { name: "Rechnungsprüfung" }).getAttribute("href")).toBe("/runs/9");
    expect(rows[1]?.textContent).toContain("Fehlgeschlagen");
    expect(rows[1]?.textContent).toContain("Nr. 7");
    expect(rows[1]?.textContent).toContain("Anna Albrecht");
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("reads the filter of the address, fills the form with it and asks flow-api with it", async () => {
    const { read } = page("?state=failed&workflow=leave-request&from=2026-11-01&to=2026-11-20", ok([FAILED]));
    await screen.findByRole("table");
    expect(read).toHaveBeenCalledWith(
      { state: "failed", workflow: "leave-request", from: "2026-11-01", to: "2026-11-20", note: "" },
      null,
    );
    expect((screen.getByLabelText("Zustand") as HTMLSelectElement).value).toBe("failed");
    expect((screen.getByLabelText("Ablauf") as HTMLSelectElement).value).toBe("leave-request");
    expect((screen.getByLabelText("Gestartet ab") as HTMLInputElement).value).toBe("2026-11-01");
    expect((screen.getByLabelText("Gestartet bis") as HTMLInputElement).value).toBe("2026-11-20");
    // The workflows of the library are offered by title.
    const workflow = screen.getByLabelText("Ablauf") as HTMLSelectElement;
    expect([...workflow.options].map((o) => [o.value, o.text])).toEqual([
      ["", "Alle"],
      ["invoice-check", "Rechnungsprüfung"],
      ["leave-request", "Urlaubsantrag"],
    ]);
    expect(screen.getByRole("link", { name: "Filter zurücksetzen" }).getAttribute("href")).toBe("/runs");
  });

  it("opens the address of the chosen filters", async () => {
    const { go } = page("", ok());
    await screen.findByRole("table");
    fireEvent.change(screen.getByLabelText("Zustand"), { target: { value: "paused" } });
    fireEvent.change(screen.getByLabelText("Ablauf"), { target: { value: "invoice-check" } });
    fireEvent.change(screen.getByLabelText("Gestartet ab"), { target: { value: "2026-11-01" } });
    fireEvent.click(screen.getByRole("button", { name: "Filter anwenden" }));
    expect(go).toHaveBeenCalledWith("/runs?state=paused&workflow=invoice-check&from=2026-11-01");
  });

  it("keeps a start after the end from being applied and says why", async () => {
    const { go } = page("", ok());
    await screen.findByRole("table");
    fireEvent.change(screen.getByLabelText("Gestartet ab"), { target: { value: "2026-11-20" } });
    fireEvent.change(screen.getByLabelText("Gestartet bis"), { target: { value: "2026-11-01" } });
    fireEvent.click(screen.getByRole("button", { name: "Filter anwenden" }));
    expect(go).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toContain("„Gestartet ab“ liegt nach „Gestartet bis“.");
  });

  it("says when a filter of the address was not applied", async () => {
    const { read } = page("?state=exploded", ok());
    await screen.findByRole("table");
    expect(read).toHaveBeenCalledWith(NO_FILTER, null);
    expect(screen.getByText("Ein Filter in der Adresse war ungültig und wurde nicht angewendet.")).toBeTruthy();
  });

  it("loads the next page after the last run shown", async () => {
    const { read } = page(
      "?state=failed",
      vi
        .fn<(f: RunFilter, b: number | null) => Promise<RunListAnswer>>()
        .mockImplementationOnce(ok([PAUSED], 9))
        .mockImplementationOnce(ok([FAILED], null)),
    );
    await screen.findByRole("table");
    fireEvent.click(screen.getByRole("button", { name: "Weitere Läufe laden" }));
    expect(await screen.findByRole("link", { name: "Urlaubsantrag" })).toBeTruthy();
    expect(read).toHaveBeenLastCalledWith({ ...NO_FILTER, state: "failed" }, 9);
    expect(screen.getAllByRole("row")).toHaveLength(3);
    expect(screen.queryByRole("button", { name: "Weitere Läufe laden" })).toBeNull();
  });

  it("tells no runs at all from no run matching the filters", async () => {
    page("", ok([]));
    expect(await screen.findByText("Es gibt keine Läufe, die Sie sehen dürfen.")).toBeTruthy();
    cleanup();
    page("?state=failed", ok([]));
    expect(await screen.findByText("Kein Lauf passt zu den Filtern.")).toBeTruthy();
  });

  it("does not call the list empty while older runs are still to be scanned", async () => {
    const { read } = page(
      "",
      vi
        .fn<(f: RunFilter, b: number | null) => Promise<RunListAnswer>>()
        .mockImplementationOnce(ok([], 40))
        .mockImplementationOnce(ok([FAILED], 7))
        .mockImplementationOnce(ok([], null)),
    );
    expect(await screen.findByText("Unter den neuesten Läufen ist keiner, den Sie sehen dürfen.")).toBeTruthy();
    expect(screen.queryByText("Es gibt keine Läufe, die Sie sehen dürfen.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Ältere Läufe laden" }));
    expect(await screen.findByRole("link", { name: "Urlaubsantrag" })).toBeTruthy();
    expect(read).toHaveBeenLastCalledWith(NO_FILTER, 40);
    // flow-api names the last run it scanned also on its last page: the
    // page that follows is empty, so the button goes and the page says so.
    fireEvent.click(screen.getByRole("button", { name: "Weitere Läufe laden" }));
    expect(await screen.findByText("Es gibt keine weiteren Läufe.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Läufe laden/ })).toBeNull();
    expect(screen.getAllByRole("row")).toHaveLength(2);
  });

  it("says that no run matched the filters so far when older runs are still to be scanned", async () => {
    const { read } = page(
      "?state=failed",
      vi
        .fn<(f: RunFilter, b: number | null) => Promise<RunListAnswer>>()
        .mockImplementationOnce(ok([], 40))
        .mockImplementationOnce(ok([], null)),
    );
    expect(await screen.findByText("Unter den neuesten Läufen passt keiner zu den Filtern.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Ältere Läufe laden" }));
    expect(await screen.findByText("Kein Lauf passt zu den Filtern.")).toBeTruthy();
    expect(read).toHaveBeenLastCalledWith({ ...NO_FILTER, state: "failed" }, 40);
    expect(screen.queryByRole("button", { name: /Läufe laden/ })).toBeNull();
    expect(screen.queryByText("Es gibt keine weiteren Läufe.")).toBeNull();
  });

  it("shows a refusal of flow-api without any run, and offers a retry when it is unreachable", async () => {
    page("", async () => ({ kind: "hidden" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Sie haben keine Einsicht in Läufe.");
    expect(screen.queryByRole("table")).toBeNull();
    cleanup();
    const { read } = page(
      "",
      vi
        .fn<(f: RunFilter, b: number | null) => Promise<RunListAnswer>>()
        .mockResolvedValueOnce({ kind: "unreachable" })
        .mockImplementationOnce(ok()),
    );
    fireEvent.click(await screen.findByRole("button", { name: "Erneut versuchen" }));
    expect(await screen.findByRole("table")).toBeTruthy();
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("has no axe violations (WCAG 2.1 A/AA) as a table, as a list and with a refused range", async () => {
    const violations = async () => {
      const result = await axe.run(document.body, {
        runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"] },
        resultTypes: ["violations"],
      });
      return result.violations.map((v) => v.id);
    };
    page("?state=failed&from=2026-11-01", ok(ROWS, 7));
    await screen.findByRole("table");
    fireEvent.change(screen.getByLabelText("Gestartet bis"), { target: { value: "2026-10-01" } });
    fireEvent.click(screen.getByRole("button", { name: "Filter anwenden" }));
    expect(await violations()).toEqual([]);
    cleanup();
    page("?state=exploded", ok(), false);
    await screen.findByRole("list", { name: "Läufe" });
    expect(await violations()).toEqual([]);
  });

  it("renders the texts of flow-api as text, never as markup", async () => {
    page("", ok([{ ...FAILED, workflow_title: "<img src=x onerror=alert(1)>" }]));
    expect(await screen.findByRole("link", { name: "<img src=x onerror=alert(1)>" })).toBeTruthy();
    expect(document.querySelector("img")).toBeNull();
  });
});

const SIGNED_IN: SessionState = { kind: "signed-in", name: "Anna Albrecht", roles: ["flow-member"], csrf: "c" };

describe("links to the run list", () => {
  it("serves /runs as the run list, not as the fallback page", async () => {
    media(true);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string) =>
        input.startsWith("/api/v1/runs?") ? answer(200, { runs: ROWS, next_before: null }) : answer(200, { workflows: [], folders: [] }),
      ),
    );
    render(<App lang="de" read={async () => SIGNED_IN} go={vi.fn()} path="/runs" search="?state=failed" />);
    expect(await screen.findByRole("link", { name: "Urlaubsantrag" })).toBeTruthy();
    expect(screen.queryByText("Angemeldet als Anna Albrecht")).toBeNull();
  });

  it("links a sent form to the run it started", async () => {
    const fetcher = vi.fn(async (input: string, init?: RequestInit) =>
      init?.method === "POST"
        ? answer(201, { run_id: 42 })
        : answer(200, { forms: [{ workflow: "leave-request", title: "Urlaubsantrag", fields: [] }] }),
    );
    render(<FormPage lang="de" name="leave-request" csrf="tok" fetcher={fetcher} />);
    fireEvent.click(await screen.findByRole("button", { name: "Senden" }));
    const link = await screen.findByRole("link", { name: "Stand des Laufs ansehen" });
    expect(link.getAttribute("href")).toBe("/runs/42");
  });

  it("links a sent form to the run list when flow-api names no run", async () => {
    const fetcher = vi.fn(async (_input: string, init?: RequestInit) =>
      init?.method === "POST"
        ? answer(201, {})
        : answer(200, { forms: [{ workflow: "leave-request", title: "Urlaubsantrag", fields: [] }] }),
    );
    render(<FormPage lang="de" name="leave-request" csrf="tok" fetcher={fetcher} />);
    fireEvent.click(await screen.findByRole("button", { name: "Senden" }));
    const link = await screen.findByRole("link", { name: "Stand unter „Läufe“ ansehen" });
    expect(link.getAttribute("href")).toBe("/runs");
  });

  it("leads from the overview's runs with a problem to the run list", async () => {
    media(true);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string) => {
        if (input.startsWith("/api/v1/runs?")) {
          return answer(200, { runs: [], next_before: null });
        }
        return answer(200, input === "/auth/tasks" ? { tasks: [] } : { forms: [] });
      }),
    );
    render(<App lang="de" read={async () => SIGNED_IN} go={vi.fn()} path="/" search="" />);
    await act(async () => {});
    const all = await screen.findByRole("link", { name: "Alle Läufe" });
    expect(all.getAttribute("href")).toBe("/runs");
  });
});

describe("opening a run by its number", () => {
  it("goes to the run view of a number, also with a leading #", async () => {
    const { go } = page("", ok());
    await screen.findByRole("table");
    const field = screen.getByRole("textbox", { name: "Laufnummer" });
    fireEvent.change(field, { target: { value: " #42 " } });
    fireEvent.click(screen.getByRole("button", { name: "Öffnen" }));
    expect(go).toHaveBeenCalledWith("/runs/42");
  });

  it("says what a number is and goes nowhere for anything else", async () => {
    const { go } = page("", ok());
    await screen.findByRole("table");
    const field = screen.getByRole("textbox", { name: "Laufnummer" });
    fireEvent.change(field, { target: { value: "../admin" } });
    fireEvent.click(screen.getByRole("button", { name: "Öffnen" }));
    expect(go).not.toHaveBeenCalled();
    expect(field.getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByText(/zum Beispiel 4711/)).toBeTruthy();
  });
});
