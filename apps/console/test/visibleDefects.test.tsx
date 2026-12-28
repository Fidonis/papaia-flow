// The visible defects of the console pages (FLOW-051): trigger labels and a
// choice as the trigger filter, workflow titles instead of names, durations
// people read, the request on the approval page, one heading on the tasks
// page, the overview with tasks and runs with a problem and the library as a
// list on a narrow screen. The appearance button is the kit shell's: it names
// the appearance it turns on (e2e/sign-in.spec.ts).
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import axe from "axe-core";
import { afterEach, describe, expect, it, vi } from "vitest";
import { folderText, formatDuration, TRIGGER_KINDS, triggerKind, triggerLabel } from "../src/labels";
import { Library, LIBRARY_TABLE_QUERY } from "../src/Library";
import type { Listing } from "../src/libraryApi";
import { RunPage } from "../src/RunPage";
import { parseRun, readProblemRuns, type Run } from "../src/runs";
import { Overview } from "../src/Start";
import { ApprovalPage, ownAddress, requestItems, studioEntry, TasksPage } from "../src/Tasks";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function answer(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

/** A fetch that answers by path (without the query) and records every address. */
function routes(table: Readonly<Record<string, unknown>>) {
  const seen: string[] = [];
  const fetcher = vi.fn(async (input: string) => {
    seen.push(input);
    const path = input.split("?", 1)[0] as string;
    return path in table ? answer(200, table[path]) : answer(404, { code: "FLOW-API-NOT-FOUND" });
  });
  return { fetcher, seen };
}

function media(matches: (query: string) => boolean) {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: matches(query),
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
}

describe("trigger labels", () => {
  it("map each trigger type to the kind of its run identity", () => {
    expect(triggerKind("manual@1")).toBe("manual");
    expect(triggerKind("form@1")).toBe("form");
    expect(triggerKind("form")).toBe("form");
    expect(triggerKind("api@1")).toBe("module");
    expect(triggerKind("mcp@1")).toBe("module");
    expect(triggerKind("schedule/cron@1")).toBe("schedule");
    expect(triggerKind("schedule")).toBe("schedule");
    expect(triggerKind("webhook/receive@1")).toBe("webhook");
    expect(triggerKind("workflow@1")).toBe("event");
    expect(triggerKind("paperless/document_added@1")).toBe("event");
  });

  it("say the kind in the page's language", () => {
    expect(triggerLabel("de", "form@1")).toBe("Formular");
    expect(triggerLabel("de", "schedule/cron@1")).toBe("Zeitplan");
    expect(triggerLabel("de", "mcp@1")).toBe("Aus einem Modul");
    expect(triggerLabel("en", "manual@1")).toBe("By hand");
    expect(TRIGGER_KINDS).toEqual(["manual", "form", "schedule", "webhook", "module", "event"]);
  });

  it("show an empty folder as a dash", () => {
    expect(folderText("")).toBe("–");
    expect(folderText("/")).toBe("–");
    expect(folderText("/personal")).toBe("/personal");
  });
});

describe("durations", () => {
  it("are said in the largest units that fit", () => {
    expect(formatDuration("de", 0.4)).toBe("0,4 s");
    expect(formatDuration("de", 12.5)).toBe("12,5 s");
    expect(formatDuration("de", 59.96)).toBe("1 min");
    expect(formatDuration("de", 90)).toBe("1 min 30 s");
    expect(formatDuration("de", 3600)).toBe("1 h");
    expect(formatDuration("de", 3660)).toBe("1 h 1 min");
    expect(formatDuration("de", 3 * 86400 + 7200)).toBe("3 d 2 h");
    expect(formatDuration("en", 1.25)).toBe("1.3 s");
    expect(formatDuration("en", 3600)).toBe("1 h");
    expect(formatDuration("de", null)).toBe("–");
  });
});

const LISTING: Listing = {
  workflows: [
    {
      workflow: "leave-request",
      title: "Urlaubsantrag",
      description: "",
      status: "active",
      triggers: ["form@1", "form@1"],
      last_run: null,
      owner: "Dana Dietrich",
      folder: "/personal",
    },
    {
      workflow: "weekly-overview",
      title: "Wochenübersicht",
      description: "",
      status: "draft",
      triggers: ["schedule/cron@1"],
      last_run: null,
      owner: "Anna Albrecht",
      folder: "",
    },
  ],
  folders: ["/personal"],
};

describe("Library", () => {
  it("shows trigger labels and a dash for an empty folder", async () => {
    render(<Library lang="de" csrf="c" read={async () => LISTING} />);
    const row = (await screen.findByText("Wochenübersicht")).closest("tr") as HTMLElement;
    expect(within(row).getByRole("cell", { name: "Zeitplan" })).toBeTruthy();
    // Last run and folder, and without figures the runs and the failed share (#66 study).
    expect(within(row).getAllByRole("cell", { name: "–" }).length).toBe(4);
    const first = screen.getByText("Urlaubsantrag").closest("tr") as HTMLElement;
    expect(within(first).getByRole("cell", { name: "Formular" })).toBeTruthy();
    expect(screen.queryByText(/schedule|form@1/)).toBeNull();
  });

  it("filters by trigger through a choice of the kinds", async () => {
    const read = vi.fn(async () => LISTING);
    render(<Library lang="de" csrf="c" read={read} />);
    await screen.findByText("Urlaubsantrag");
    const choice = screen.getByRole("combobox", { name: "Auslöser" });
    const options = within(choice).getAllByRole("option").map((o) => [(o as HTMLOptionElement).value, o.textContent]);
    expect(options).toEqual([
      ["", "Alle"],
      ["manual", "Von Hand"],
      ["form", "Formular"],
      ["schedule", "Zeitplan"],
      ["webhook", "Aufruf von außen"],
      ["module", "Aus einem Modul"],
      ["event", "Ereignis"],
    ]);
    fireEvent.change(choice, { target: { value: "schedule" } });
    await act(async () => {
      fireEvent.submit(screen.getByRole("search"));
    });
    expect(read).toHaveBeenLastCalledWith({ q: "", status: "", trigger: "schedule", folder: "" });
  });

  it("is a list of rows instead of a table on a narrow screen", async () => {
    media((query) => query !== LIBRARY_TABLE_QUERY);
    render(<Library lang="de" csrf="c" read={async () => LISTING} />);
    await screen.findByText("Urlaubsantrag");
    expect(screen.queryByRole("table")).toBeNull();
    const list = screen.getByRole("list", { name: "Abläufe" });
    // The rows of the list itself; each row's menu has its own items.
    const rows = [...list.children];
    expect(rows.length).toBe(2);
    const second = rows[1] as HTMLElement;
    expect(second.textContent).toContain("Wochenübersicht");
    expect(second.textContent).toContain("Entwurf");
    expect(second.textContent).toContain("Zeitplan");
    expect(second.textContent).toContain("Ordner: –");
    expect(within(second).getByRole("group")).toBeTruthy();
    expect(within(rows[0] as HTMLElement).getByLabelText("Weitere Aktionen für Urlaubsantrag")).toBeTruthy();
    // The title opens the editor, as in the table.
    const first = within(rows[0] as HTMLElement).getByRole("link", { name: "Urlaubsantrag" });
    expect(first.getAttribute("href")).toBe("/workflows/leave-request/edit");
  });

  it("stays a table on a wide screen", async () => {
    media((query) => query === LIBRARY_TABLE_QUERY);
    render(<Library lang="de" csrf="c" read={async () => LISTING} />);
    await screen.findByText("Urlaubsantrag");
    expect(screen.getByRole("table")).toBeTruthy();
  });
});

const RUN_BODY = {
  run_id: 7,
  workflow: "leave-request",
  workflow_title: "Urlaubsantrag",
  state: "failed",
  payload_view: "redacted",
  steps: [{ id: "freigabe", status: "succeeded", attempts: 1, duration_s: 3600 }],
};

describe("run view", () => {
  it("names the workflow by its title and says the duration in hours", async () => {
    const run = parseRun(RUN_BODY) as Run;
    expect(run.workflowTitle).toBe("Urlaubsantrag");
    render(<RunPage lang="de" runId="7" csrf="c" read={async () => ({ kind: "found", run })} />);
    const workflow = (await screen.findByText("Ablauf")).nextElementSibling as HTMLElement;
    expect(workflow.textContent).toBe("Urlaubsantrag");
    expect(screen.getByRole("cell", { name: "1 h" })).toBeTruthy();
    expect(screen.queryByText("3.600 s")).toBeNull();
  });

  it("falls back to the name without a title", () => {
    expect(parseRun({ ...RUN_BODY, workflow_title: undefined })?.workflowTitle).toBeNull();
    expect(parseRun({ ...RUN_BODY, workflow_title: "" })?.workflowTitle).toBeNull();
  });
});

const APPROVAL = {
  task: 1,
  run_id: 7,
  workflow: "leave-request",
  workflow_title: "Urlaubsantrag",
  title: "Urlaubsantrag von Ben freigeben",
  outcomes: ["approved", "rejected"],
  due_at: "2026-12-02T09:00:00+00:00",
  parameter_hash: "sha256:" + "0".repeat(64),
  parameters: {
    assignees: { persons: ["P-dana"] },
    outcomes: ["approved", "rejected"],
    due: "2bd",
    Zeitraum: "21.12.2026 bis 31.12.2026",
    Tage: 7,
    Vertretung_bekannt: true,
    Hinweise: ["Resturlaub", "Brückentag"],
    Details: { Abteilung: "Vertrieb" },
    form: { schema: { type: "object", properties: {} } },
  },
};

describe("approval page", () => {
  it("lists what is decided on without the step's own settings", () => {
    expect(requestItems("de", APPROVAL.parameters)).toEqual([
      ["Zeitraum", "21.12.2026 bis 31.12.2026"],
      ["Tage", "7"],
      ["Vertretung_bekannt", "Ja"],
      ["Hinweise", "Resturlaub, Brückentag"],
      ["Details", '{"Abteilung":"Vertrieb"}'],
    ]);
    // The details the author named come first, each under its own label.
    expect(requestItems("de", { assignees: { roles: ["leitung"] }, Tage: 3, details: { Name: "Anna Albrecht", Zeitraum: "2.–4.1.2027" } })).toEqual([
      ["Name", "Anna Albrecht"],
      ["Zeitraum", "2.–4.1.2027"],
      ["Tage", "3"],
    ]);
    // The title is the heading of the page and is not repeated as a row.
    expect(requestItems("de", { title: "Urlaub 2.1. bis 4.1.", Tage: 3 })).toEqual([["Tage", "3"]]);
    expect(requestItems("de", null)).toEqual([]);
    expect(requestItems("en", { reason: "validation", value: false })).toEqual([
      ["reason", "validation"],
      ["value", "No"],
    ]);
  });

  it("links an entry of Studio under Studio's origin from the catalog and leaves every other address as text", async () => {
    const { fetcher } = routes({
      "/api/v1/approvals/1": {
        ...APPROVAL,
        parameters: {
          ...APPROVAL.parameters,
          details: {
            Auftrag: "https://studio.firma.example/a/fahrauftraege/heute/17",
            Fremd: "https://boese.example/a/x/y/1",
            Anders: "https://studio.firma.example/admin",
          },
        },
      },
      "/auth/studio-origin": { origin: "https://studio.firma.example" },
    });
    render(<ApprovalPage lang="de" taskId="1" csrf="c" fetcher={fetcher} />);
    const request = await screen.findByRole("region", { name: "Antrag" });
    const link = await within(request).findByRole("link", { name: "Eintrag in Studio öffnen" });
    expect(link.getAttribute("href")).toBe("https://studio.firma.example/a/fahrauftraege/heute/17");
    expect(link.getAttribute("rel")).toBe("noopener noreferrer");
    expect(within(request).getAllByRole("link")).toHaveLength(1);
    expect(within(request).getByText("https://boese.example/a/x/y/1")).toBeTruthy();
    expect(within(request).getByText("https://studio.firma.example/admin")).toBeTruthy();
  });

  it("opens a file or page under one of the installation's own origins and nothing else", async () => {
    const { fetcher } = routes({
      "/api/v1/approvals/1": {
        ...APPROVAL,
        parameters: {
          ...APPROVAL.parameters,
          details: {
            Angebot: "https://cloud.firma.example/f/4711",
            Fremd: "https://cloud.firma.example.evil/f/4711",
            Pfad: "/angebote/2026/a.docx",
          },
        },
      },
      "/auth/studio-origin": { origin: null, own: ["https://cloud.firma.example", "https://studio.firma.example", "http://unsicher.example", 7] },
    });
    render(<ApprovalPage lang="de" taskId="1" csrf="c" fetcher={fetcher} />);
    const request = await screen.findByRole("region", { name: "Antrag" });
    const link = await within(request).findByRole("link", { name: "In cloud.firma.example öffnen" });
    expect(link.getAttribute("href")).toBe("https://cloud.firma.example/f/4711");
    expect(link.getAttribute("rel")).toBe("noopener noreferrer");
    expect(within(request).getAllByRole("link")).toHaveLength(1);
    expect(within(request).getByText("https://cloud.firma.example.evil/f/4711")).toBeTruthy();
    expect(within(request).getByText("/angebote/2026/a.docx")).toBeTruthy();
  });

  it("takes an address as the installation's own only as a whole https address without credentials", () => {
    const own = ["https://cloud.firma.example"];
    expect(ownAddress("https://cloud.firma.example/f/1", own)).toBe("cloud.firma.example");
    expect(ownAddress("https://user:pw@cloud.firma.example/f/1", own)).toBeNull();
    expect(ownAddress("https://cloud.firma.example:8443/f/1", own)).toBeNull();
    expect(ownAddress("siehe https://cloud.firma.example/f/1", own)).toBeNull();
    expect(ownAddress("https://cloud.firma.example/f/1 und mehr", own)).toBeNull();
    expect(ownAddress("http://cloud.firma.example/f/1", own)).toBeNull();
    expect(ownAddress("javascript:alert(1)", own)).toBeNull();
    expect(ownAddress("https://cloud.firma.example/f/1", [])).toBeNull();
  });

  it("links nothing without Studio in the catalog or outside its entries", () => {
    expect(studioEntry("https://studio.firma.example/a/x/y/1", null)).toBe(false);
    expect(studioEntry("https://studio.firma.example.evil/a/x/y/1", "https://studio.firma.example")).toBe(false);
    expect(studioEntry("https://studio.firma.example/a/x/y/1?next=//evil", "https://studio.firma.example")).toBe(false);
    expect(studioEntry("https://studio.firma.example/a/x/y/1", "https://studio.firma.example")).toBe(true);
  });

  it("shows the workflow title, the due date without a colon and the request", async () => {
    const { fetcher } = routes({ "/api/v1/approvals/1": APPROVAL });
    render(<ApprovalPage lang="de" taskId="1" csrf="c" fetcher={fetcher} />);
    await screen.findByRole("heading", { name: "Urlaubsantrag von Ben freigeben" });
    const terms = screen.getAllByRole("term").map((t) => t.textContent);
    expect(terms).toContain("Fällig");
    expect(terms).not.toContain("Fällig:");
    expect((screen.getByText("Ablauf").nextElementSibling as HTMLElement).textContent).toBe("Urlaubsantrag");
    const request = screen.getByRole("region", { name: "Antrag" });
    expect(within(request).getByText("21.12.2026 bis 31.12.2026")).toBeTruthy();
    expect(within(request).queryByText("2bd")).toBeNull();
    expect(within(request).queryByText("P-dana")).toBeNull();
  });

  it("leaves the request out when the step carries none", async () => {
    const { fetcher } = routes({ "/api/v1/approvals/1": { ...APPROVAL, workflow_title: null, parameters: { outcomes: ["approved"] } } });
    render(<ApprovalPage lang="de" taskId="1" csrf="c" fetcher={fetcher} />);
    await screen.findByRole("heading", { name: "Urlaubsantrag von Ben freigeben" });
    expect(screen.queryByRole("region", { name: "Antrag" })).toBeNull();
    expect((screen.getByText("Ablauf").nextElementSibling as HTMLElement).textContent).toBe("leave-request");
  });
});

const TASKS = {
  tasks: [
    {
      id: "flow:approval:1",
      source: "flow",
      source_label: "Flow",
      kind: "run_approval",
      title: "Urlaubsantrag von Ben freigeben",
      due_at: "2026-12-02T09:00:00+00:00",
      link: "/tasks/approvals/1",
    },
  ],
  count: 1,
  hints: [],
};

describe("tasks page", () => {
  it("has no second heading under the page title", async () => {
    const { fetcher } = routes({ "/auth/tasks": TASKS });
    render(<TasksPage lang="de" fetcher={fetcher} />);
    await screen.findByText("Urlaubsantrag von Ben freigeben");
    expect(screen.queryAllByRole("heading")).toEqual([]);
    expect(screen.getByText("1 offen")).toBeTruthy();
    expect(screen.getByRole("list", { name: "Meine Aufgaben" })).toBeTruthy();
  });
});

const RUNS = {
  runs: [
    { run_id: 9, workflow: "invoice-check", workflow_title: "Rechnungsprüfung", state: "paused", started_at: "2026-11-21T08:00:00Z" },
    { run_id: 7, workflow: "leave-request", workflow_title: "Urlaubsantrag", state: "failed", started_at: "2026-11-20T08:00:00Z", at_step_title: "Antrag prüfen" },
  ],
  next_before: null,
};

describe("overview", () => {
  it("reads runs with a problem for each state and keeps the newest five", async () => {
    const seen: string[] = [];
    const fetcher = vi.fn(async (input: string) => {
      seen.push(input);
      const state = new URL(input, "https://flow.test").searchParams.get("state");
      return answer(200, { runs: RUNS.runs.filter((r) => r.state === state) });
    });
    const runs = await readProblemRuns(fetcher);
    expect(runs).toEqual([
      { runId: 9, workflow: "invoice-check", title: "Rechnungsprüfung", state: "paused", startedAt: "2026-11-21T08:00:00Z", atStepTitle: null },
      { runId: 7, workflow: "leave-request", title: "Urlaubsantrag", state: "failed", startedAt: "2026-11-20T08:00:00Z", atStepTitle: "Antrag prüfen" },
    ]);
    expect(seen.sort()).toEqual([
      "/api/v1/runs?state=compensation_failed&limit=5",
      "/api/v1/runs?state=failed&limit=5",
      "/api/v1/runs?state=needs_review&limit=5",
      "/api/v1/runs?state=paused&limit=5",
    ]);
    expect(await readProblemRuns(async () => answer(403, {}))).toBe("hidden");
    expect(await readProblemRuns(async () => answer(503, {}))).toBeNull();
  });

  it("shows the person's tasks and the runs with a problem beside the welcome", async () => {
    const fetcher = vi.fn(async (input: string) => {
      if (input === "/auth/tasks") {
        return answer(200, TASKS);
      }
      if (input.startsWith("/api/v1/runs?")) {
        const state = new URL(input, "https://flow.test").searchParams.get("state");
        return answer(200, { runs: RUNS.runs.filter((r) => r.state === state) });
      }
      return answer(200, { forms: [] });
    });
    render(<Overview lang="de" name="Dana" roles={["flow-admin"]} storage={null} fetcher={fetcher} />);
    expect(screen.getByRole("heading", { name: "Willkommen in Flow" })).toBeTruthy();
    const tasks = await screen.findByRole("region", { name: "Meine Aufgaben" });
    const task = await within(tasks).findByRole("link", { name: "Urlaubsantrag von Ben freigeben" });
    expect(task.getAttribute("href")).toBe("/tasks/approvals/1");
    expect(within(tasks).getByRole("link", { name: "Alle Aufgaben" }).getAttribute("href")).toBe("/tasks");
    const problems = screen.getByRole("region", { name: "Läufe mit Problem" });
    const failed = await within(problems).findByRole("link", { name: "Urlaubsantrag" });
    expect(failed.getAttribute("href")).toBe("/runs/7");
    expect(within(problems).getByText(/Fehlgeschlagen/)).toBeTruthy();
    expect(within(problems).getByText(/Angehalten/)).toBeTruthy();
    // Runs of one workflow are told apart by their number and the step they stand at.
    const row = failed.closest("li") as HTMLElement;
    expect(row.textContent).toContain("Nr. 7");
    expect(row.textContent).toContain("steht bei Antrag prüfen");
  });

  it("says when nothing waits and leaves the runs out when the person may not see them", async () => {
    const fetcher = vi.fn(async (input: string) => {
      if (input === "/auth/tasks") {
        return answer(200, { tasks: [], count: 0, hints: [] });
      }
      if (input.startsWith("/api/v1/runs?")) {
        return answer(403, { code: "FLOW-API-FORBIDDEN" });
      }
      return answer(200, { forms: [] });
    });
    render(<Overview lang="de" name="Ben" roles={["flow-member"]} storage={null} fetcher={fetcher} />);
    const tasks = await screen.findByRole("region", { name: "Meine Aufgaben" });
    expect(await within(tasks).findByText("Sie haben keine offenen Aufgaben.")).toBeTruthy();
    await screen.findByText("Es gibt keine Abläufe, die Sie starten können.");
    expect(screen.queryByRole("region", { name: "Läufe mit Problem" })).toBeNull();
  });

  it("says that the runs are not readable when flow-api does not answer", async () => {
    const fetcher = vi.fn(async (input: string) =>
      input === "/auth/tasks" ? answer(200, TASKS) : answer(503, { code: "FLOW-API-UNAVAILABLE" }),
    );
    render(<Overview lang="de" name="Dana" roles={["flow-admin"]} storage={null} fetcher={fetcher} />);
    const problems = await screen.findByRole("region", { name: "Läufe mit Problem" });
    expect(await within(problems).findByText("Flow ist gerade nicht erreichbar.")).toBeTruthy();
  });

  it("shows no run block while all runs are fine", async () => {
    const fetcher = vi.fn(async (input: string) =>
      input === "/auth/tasks" ? answer(200, TASKS) : answer(200, { runs: [] }),
    );
    render(<Overview lang="de" name="Dana" roles={["flow-admin"]} storage={null} fetcher={fetcher} />);
    const problems = await screen.findByRole("region", { name: "Läufe mit Problem" });
    expect(await within(problems).findByText("Kein Lauf braucht gerade Ihre Aufmerksamkeit.")).toBeTruthy();
  });
});

describe("axe baseline of the changed pages", () => {
  // The rule tags of the kit's axe baseline (pk-audit, PLT-75-A1): WCAG 2.1 A and AA.
  const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];

  async function violations(): Promise<string[]> {
    const result = await axe.run(document.body, { runOnly: { type: "tag", values: TAGS }, resultTypes: ["violations"] });
    return result.violations.map((v) => `${v.impact ?? "unknown"} ${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
  }

  it("library as a list on a narrow screen", async () => {
    media((query) => query !== LIBRARY_TABLE_QUERY);
    render(<Library lang="de" csrf="c" read={async () => LISTING} />);
    await screen.findByText("Urlaubsantrag");
    expect(await violations()).toEqual([]);
  });

  it("library as a table with the trigger choice", async () => {
    render(<Library lang="de" csrf="c" read={async () => LISTING} />);
    await screen.findByText("Urlaubsantrag");
    expect(await violations()).toEqual([]);
  });

  it("overview with tasks and runs with a problem", async () => {
    const fetcher = vi.fn(async (input: string) => {
      if (input === "/auth/tasks") {
        return answer(200, TASKS);
      }
      const state = new URL(input, "https://flow.test").searchParams.get("state");
      return answer(200, { runs: RUNS.runs.filter((r) => r.state === state) });
    });
    render(<Overview lang="de" name="Dana" roles={["flow-admin"]} storage={null} fetcher={fetcher} />);
    await screen.findByRole("link", { name: "Urlaubsantrag" });
    await screen.findByRole("link", { name: "Urlaubsantrag von Ben freigeben" });
    expect(await violations()).toEqual([]);
  });

  it("approval with the request and the tasks page", async () => {
    const { fetcher } = routes({ "/api/v1/approvals/1": APPROVAL, "/auth/tasks": TASKS });
    render(<ApprovalPage lang="de" taskId="1" csrf="c" fetcher={fetcher} />);
    await screen.findByRole("region", { name: "Antrag" });
    expect(await violations()).toEqual([]);
    cleanup();
    render(<TasksPage lang="de" fetcher={fetcher} />);
    await screen.findByText("1 offen");
    expect(await violations()).toEqual([]);
  });
});
