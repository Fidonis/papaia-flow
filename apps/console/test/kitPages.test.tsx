// The pages of the console are built from the kit's patterns and components
// (FLOW-047; PLT-76, oberfl 2.6 and 3.5): section heads with counts, list
// rows, cards, tiles, badges with state symbols, description lists, the empty,
// loading, error and state patterns, one primary button per view and the kit's
// dialog. Texts, order, field names and test hooks stay as they were.
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ServiceAccountsPage, SettingsPage } from "../src/Admin";
import { App } from "../src/App";
import { Confirm } from "../src/Confirm";
import { FormPage, FormsPage } from "../src/Forms";
import { Library } from "../src/Library";
import type { Listing } from "../src/libraryApi";
import { RunPage } from "../src/RunPage";
import type { Run, RunStep } from "../src/runs";
import { GuidedStartPage, Overview, TemplatesPage } from "../src/Start";
import { ApprovalPage, ReauthPage, TasksPage } from "../src/Tasks";
import { TrialResult } from "../src/TestRun";
import { VersionsPage } from "../src/Versions";

afterEach(cleanup);

type Route = { status: number; body: unknown };

function api(routes: Record<string, Route>) {
  return vi.fn(async (path: string, init?: RequestInit) => {
    const route = routes[`${init?.method ?? "GET"} ${path}`];
    return route === undefined
      ? new Response("{}", { status: 404 })
      : new Response(JSON.stringify(route.body), { status: route.status });
  });
}

function storage(): Storage {
  const values = new Map<string, string>();
  return {
    get length() {
      return values.size;
    },
    clear: () => values.clear(),
    getItem: (k) => values.get(k) ?? null,
    key: () => null,
    removeItem: (k) => values.delete(k),
    setItem: (k, v) => values.set(k, v),
  };
}

/** Every primary button or button link inside `root`. */
function primaries(root: ParentNode = document): Element[] {
  return [...root.querySelectorAll('.pk-btn[data-pk-variant="primary"]')];
}

/** The symbol names of the kit's sprite drawn inside `root`. */
function symbols(root: ParentNode): string[] {
  return [...root.querySelectorAll("svg.pk-icon")].map((s) => s.getAttribute("data-pk-symbol") ?? "");
}

describe("frame states of the console", () => {
  it("loads with the kit's loading pattern and fails with the error alert and a retry", async () => {
    let answer: (v: { kind: "unreachable" }) => void = () => undefined;
    render(<App lang="de" read={() => new Promise((r) => (answer = r))} go={vi.fn()} path="/" search="" />);
    const loading = screen.getByRole("status");
    expect(loading.className).toBe("pk-loading");
    expect(loading.getAttribute("aria-busy")).toBe("true");
    expect(symbols(loading)).toEqual(["loader"]);
    await act(async () => answer({ kind: "unreachable" }));
    const alert = screen.getByRole("alert");
    expect(alert.className).toBe("pk-alert");
    expect(alert.getAttribute("data-pk-tone")).toBe("error");
    expect(symbols(alert)).toEqual(["circle-x"]);
  });

  it("says no access with the kit's state page", async () => {
    render(
      <App lang="de" read={async () => ({ kind: "no-access", name: "Carla", contact: "IT-Service", reference: "k-1", csrf: "" })} go={vi.fn()} path="/" search="" />,
    );
    await screen.findByText("Sie haben keinen Zugang zu Flow.");
    const page = document.querySelector(".pk-state-page");
    expect(page).not.toBeNull();
    expect(page?.querySelector('[data-pk-part="id"] code')?.textContent).toBe("k-1");
  });
});

describe("overview and guided start", () => {
  it("welcomes an author with the kit's welcome: one primary way, two more, and dismiss", () => {
    render(<Overview lang="de" name="Anna" roles={["flow-author"]} storage={storage()} />);
    expect(document.querySelector("p.pk-lead")?.textContent).toBe("Angemeldet als Anna");
    const welcome = document.querySelector("section.pk-welcome");
    expect(welcome).not.toBeNull();
    const actions = welcome?.querySelector(".pk-welcome-actions");
    expect(primaries(welcome as Element).map((a) => a.textContent)).toEqual(["Geführt einrichten"]);
    expect([...(actions?.querySelectorAll(".pk-btn") ?? [])].map((b) => [b.textContent, b.getAttribute("data-pk-variant")])).toEqual([
      ["Geführt einrichten", "primary"],
      ["Aus Vorlage", "secondary"],
      ["Leer beginnen", "secondary"],
      ["Nicht mehr anzeigen", "ghost"],
    ]);
  });

  it("offers a member the tasks and the startable workflows as sections with list rows", async () => {
    const fetcher = api({ "GET /api/v1/forms": { status: 200, body: { forms: [{ workflow: "urlaub", title: "Urlaub" }] } } });
    render(<Overview lang="de" name="Ben" roles={["flow-member"]} storage={storage()} fetcher={fetcher} />);
    await screen.findByRole("link", { name: "Urlaub" });
    const heads = [...document.querySelectorAll(".pk-section-head h2")].map((h) => h.textContent);
    // FLOW-051: the tasks and the runs with a problem come before the workflows to start;
    // the terms close the page (#66 study).
    expect(heads).toEqual(["Meine Aufgaben", "Läufe mit Problem", "Startbare Abläufe", "Was bedeuten die Begriffe?"]);
    const all = screen.getByRole("link", { name: "Alle Aufgaben" });
    expect(all.className).toBe("pk-btn");
    expect(all.closest(".pk-section-head")).not.toBeNull();
    expect(screen.getByRole("link", { name: "Urlaub" }).className).toBe("pk-list-link");
  });

  it("shows the empty pattern when there is nothing to start", async () => {
    const fetcher = api({ "GET /api/v1/forms": { status: 200, body: { forms: [] } } });
    render(<Overview lang="de" name="Ben" roles={["flow-member"]} storage={storage()} fetcher={fetcher} />);
    const empty = (await screen.findByText("Es gibt keine Abläufe, die Sie starten können.")).closest(".pk-empty");
    expect(empty?.getAttribute("data-pk-state")).toBe("empty");
  });

  it("asks each question once, with kit fields and one primary button", () => {
    render(<GuidedStartPage lang="de" csrf="c" fetcher={api({})} />);
    expect(screen.getAllByText("Wann soll der Ablauf starten?")).toHaveLength(1);
    expect(screen.getByRole("radiogroup", { name: "Wann soll der Ablauf starten?" }).className).toBe("pk-field");
    expect(primaries().map((b) => b.textContent)).toEqual(["Weiter"]);
    expect(screen.getByRole("button", { name: "Weiter" }).closest(".pk-form-actions")).not.toBeNull();
    fireEvent.click(screen.getByLabelText("Wenn ich ihn starte"));
    fireEvent.click(screen.getByRole("button", { name: "Weiter" }));
    expect(primaries().map((b) => b.textContent)).toEqual(["Weiter"]);
    expect(screen.getByRole("button", { name: "Zurück" }).getAttribute("data-pk-variant")).toBe("secondary");
  });

  it("puts every text field of the placement in a kit field with its label", async () => {
    const folders = { folders: [{ path: "/team", title: null, parent: "/", depth: 1, may_create: true, may_manage: false, private: false }], default_folder: null, may_create_top: false };
    render(<GuidedStartPage lang="de" csrf="c" fetcher={api({ "GET /api/v1/folders?for=create": { status: 200, body: folders } })} />);
    fireEvent.click(screen.getByLabelText("Wenn ich ihn starte"));
    fireEvent.click(screen.getByRole("button", { name: "Weiter" }));
    fireEvent.click(screen.getByRole("button", { name: "Weiter" }));
    fireEvent.change(screen.getByLabelText("Name der Person"), { target: { value: "P-anna" } });
    fireEvent.click(screen.getByRole("button", { name: "Weiter" }));
    await screen.findByLabelText("Ordner");
    for (const label of ["Titel", "Kurzname", "Ordner"]) {
      expect(screen.getByLabelText(label).closest(".pk-field")).not.toBeNull();
    }
    expect(primaries().map((b) => b.textContent)).toEqual(["Entwurf anlegen"]);
  });
});

const GALLERY = {
  templates: [
    { template: "urlaub", title: { de: "Urlaubsantrag", en: "Leave" }, description: { de: "Ein Formular.", en: "A form." } },
    { template: "bericht", title: { de: "Bericht", en: "Report" }, description: { de: "Zu festen Zeiten.", en: "On a schedule." }, locked: { reason: { de: "Nicht verfügbar.", en: "Not available." } } },
  ],
};

describe("templates", () => {
  it("are a tile grid; a locked template is a tile without access and without a button", async () => {
    const fetcher = api({ "GET /api/v1/start/templates": { status: 200, body: GALLERY }, "GET /api/v1/service-accounts": { status: 200, body: { service_accounts: [] } } });
    render(<TemplatesPage lang="de" csrf="c" fetcher={fetcher} />);
    const list = await screen.findByRole("list");
    expect(list.className).toBe("pk-tiles");
    const tiles = within(list).getAllByRole("listitem");
    expect(tiles.map((t) => [t.className, t.getAttribute("data-pk-state")])).toEqual([
      ["pk-tile", "open"],
      ["pk-tile", "no_access"],
    ]);
    expect(tiles[0]?.querySelector("h3.pk-tile-name")?.textContent).toBe("Urlaubsantrag");
    expect(tiles[0]?.querySelector(".pk-tile-purpose")?.textContent).toBe("Ein Formular.");
    expect(symbols(tiles[1]!.querySelector(".pk-tile-status")!)).toEqual(["lock"]);
    fireEvent.click(screen.getByRole("button", { name: "Urlaubsantrag übernehmen" }));
    expect(primaries().map((b) => b.textContent)).toEqual(["Entwurf anlegen"]);
    expect(screen.getByLabelText("Titel").closest(".pk-field")).not.toBeNull();
  });
});

const TASKS = {
  count: 2,
  hints: ["Studio ist gerade nicht erreichbar. Aufgaben aus Studio sind gerade nicht abrufbar."],
  tasks: [
    { id: "flow:approval:7", source: "flow", source_label: "Flow", kind: "run_approval", title: "Bestellung freigeben", due_at: "2026-12-02T09:00:00+00:00", link: "/tasks/approvals/7" },
    { id: "data:1", source: "data", source_label: "Data", kind: "", title: "Kennzahl prüfen", due_at: null, link: null },
  ],
};

describe("tasks", () => {
  it("are list rows with the module and the due date with weekday, counted under the page title", async () => {
    render(<TasksPage lang="de" fetcher={api({ "GET /auth/tasks": { status: 200, body: TASKS } })} />);
    await screen.findByRole("link", { name: "Bestellung freigeben" });
    // FLOW-051: the frame's page title is the one heading "Meine Aufgaben".
    expect(document.querySelector(".pk-section-head")).toBeNull();
    expect(document.querySelector("p.pk-lead")?.textContent).toBe("2 offen");
    const rows = [...document.querySelectorAll("ul.pk-list > li.pk-list-row")];
    expect(rows).toHaveLength(2);
    expect(rows[0]?.hasAttribute("data-pk-linked")).toBe(true);
    expect(screen.getByRole("link", { name: "Bestellung freigeben" }).className).toBe("pk-list-link");
    const meta = rows[0]?.querySelector(".pk-list-meta");
    expect(meta?.textContent).toContain("aus Flow");
    expect(meta?.querySelector("[data-pk-weekday]")?.textContent).toBe("Mi., ");
    // #66 study: a task past its due date also carries the overdue clock.
    expect(symbols(rows[0]!)).toEqual(["check", "clock"]);
    expect(screen.getByRole("status").className).toBe("pk-alert");
  });

  it("says nothing to do with the empty pattern", async () => {
    render(<TasksPage lang="de" fetcher={api({ "GET /auth/tasks": { status: 200, body: { count: 0, hints: [], tasks: [] } } })} />);
    expect((await screen.findByText("Sie haben keine offenen Aufgaben.")).closest(".pk-empty")).not.toBeNull();
  });
});

const APPROVAL = {
  task: 7,
  workflow: "purchase",
  title: "Bestellung freigeben",
  outcomes: ["approved", "rejected"],
  due_at: "2026-12-02T09:00:00+00:00",
  parameter_hash: "sha256:abc",
};

describe("approval and new sign-in", () => {
  it("shows the approval with a description list and the first outcome as the one primary button", async () => {
    render(<ApprovalPage lang="de" taskId="7" csrf="c" fetcher={api({ "GET /api/v1/approvals/7": { status: 200, body: APPROVAL } })} />);
    const approve = await screen.findByRole("button", { name: "Genehmigen" });
    expect(document.querySelector("dl.pk-dl")).not.toBeNull();
    expect(primaries()).toEqual([approve]);
    expect(approve.closest(".pk-form-actions")).not.toBeNull();
  });

  it("says a refused approval with the kit's error alert", async () => {
    render(<ApprovalPage lang="de" taskId="7" csrf="c" fetcher={api({ "GET /api/v1/approvals/7": { status: 404, body: {} } })} />);
    const alert = await screen.findByRole("alert");
    expect(alert.className).toBe("pk-alert");
    expect(alert.getAttribute("data-pk-tone")).toBe("error");
  });

  it("asks for the new sign-in with one primary button", () => {
    render(<ReauthPage lang="de" runId="7" csrf="c" fetcher={api({})} />);
    expect(primaries().map((b) => b.textContent)).toEqual([screen.getByRole("button").textContent]);
  });
});

const FORMS = {
  forms: [
    {
      workflow: "urlaub",
      title: "Urlaubsantrag",
      description: "Urlaub beantragen.",
      fields: [{ name: "von", label: "Erster Tag", kind: "date", required: true }],
    },
  ],
};

describe("forms", () => {
  it("list the forms as list rows with the description as meta line", async () => {
    render(<FormsPage lang="de" fetcher={api({ "GET /api/v1/forms": { status: 200, body: FORMS } })} />);
    const link = await screen.findByRole("link", { name: "Urlaubsantrag" });
    const row = link.closest("li.pk-list-row");
    expect(row?.querySelector(".pk-list-meta")?.textContent).toBe("Urlaub beantragen.");
  });

  it("say no forms with the empty pattern", async () => {
    render(<FormsPage lang="de" fetcher={api({ "GET /api/v1/forms": { status: 200, body: { forms: [] } } })} />);
    expect((await screen.findByText(/keine Formulare/)).closest(".pk-empty")).not.toBeNull();
  });

  it("send with one primary button and put the focus on the error summary", async () => {
    render(<FormPage lang="de" name="urlaub" csrf="c" fetcher={api({ "GET /api/v1/forms": { status: 200, body: FORMS } })} />);
    const send = await screen.findByRole("button", { name: "Senden" });
    expect(primaries()).toEqual([send]);
    fireEvent.click(send);
    const summary = await screen.findByRole("alert");
    expect(summary.className).toBe("pk-error-summary");
    expect(document.activeElement).toBe(summary);
    const link = within(summary).getByRole("link", { name: "Erster Tag" });
    expect(link.getAttribute("href")).toBe("#field-von");
  });
});

const LISTING: Listing = {
  folders: ["/a"],
  workflows: [
    { workflow: "x", title: "Auftrag X", description: "", status: "active", triggers: ["manual"], last_run: null, owner: "Anna", folder: "/a" },
    { workflow: "y", title: "Auftrag Y", description: "", status: "draft", triggers: [], last_run: null, owner: "Ben", folder: "/a" },
  ],
};

describe("library", () => {
  it("shows the state as a badge, the folders as a tree and the share in the menu of the row", async () => {
    render(<Library lang="de" csrf="c" read={async () => LISTING} send={vi.fn()} />);
    await screen.findByText("Auftrag X");
    const badges = [...document.querySelectorAll("td .pk-badge")].map((b) => [b.textContent, b.getAttribute("data-pk-tone")]);
    expect(badges).toEqual([
      ["Aktiv", "success"],
      ["Entwurf", "neutral"],
    ]);
    expect(screen.getByRole("button", { name: "/a" }).closest("nav ul.flow-folder-tree")).not.toBeNull();
    expect(screen.getByRole("table").closest(".pk-table-scroll")).not.toBeNull();
    const menus = [...document.querySelectorAll("td details.pk-menu")];
    expect(menus).toHaveLength(2);
    expect(menus[0]?.querySelector("summary")?.getAttribute("aria-label")).toBe("Weitere Aktionen für Auftrag X");
    expect(menus[0]?.querySelector(".pk-menu-item")?.textContent).toBe("Teilen");
    expect(primaries()).toEqual([]);
  });

  it("shows no workflows with the empty pattern and an unreachable Flow with the error alert", async () => {
    render(<Library lang="de" csrf="c" read={async () => ({ folders: [], workflows: [] })} send={vi.fn()} />);
    expect((await screen.findByText("Keine Abläufe gefunden.")).closest(".pk-empty")).not.toBeNull();
    cleanup();
    render(<Library lang="de" csrf="c" read={async () => null} send={vi.fn()} />);
    const alert = await screen.findByRole("alert");
    expect(alert.className).toBe("pk-alert");
  });
});

const ANNA = { kind: "person", subject: "a", name: "Anna Beispiel" } as const;

function step(id: string, extra: Partial<RunStep> = {}): RunStep {
  return { id, status: "succeeded", attempts: 1, durationS: 1, identity: ANNA, writes: false, provider: null, problem: null, output: null, ...extra };
}

function run(extra: Partial<Run> = {}): Run {
  return {
    runId: 42,
    workflow: "Rechnungseingang",
    workflowTitle: null,
    state: "succeeded",
    waitReason: null,
    version: "3",
    startedAt: "2026-11-22T09:14:00+00:00",
    origin: { trigger: "manual", module: null },
    identity: ANNA,
    payloadView: "full",
    input: {},
    output: null,
    notes: {},
    traceId: null,
    steps: [step("lesen"), step("ablegen", { status: "failed" })],
    problem: null,
    actions: [],
    held: false,
    tree: null,
    technical: false,
    ...extra,
  };
}

describe("run view", () => {
  it("shows the run as a description list with a state badge and the steps with state symbols", async () => {
    render(<RunPage lang="de" runId="42" csrf="c" read={async () => ({ kind: "found", run: run() })} />);
    const table = await screen.findByRole("table");
    expect(table.closest(".pk-table-scroll")).not.toBeNull();
    const dl = document.querySelector("dl.pk-dl");
    expect(dl?.querySelector("dd .pk-badge")?.getAttribute("data-pk-tone")).toBe("success");
    const states = [...table.querySelectorAll("tbody .pk-badge")];
    expect(states.map((s) => [s.getAttribute("data-pk-tone"), symbols(s)[0]])).toEqual([
      ["success", "circle-check"],
      ["error", "circle-x"],
    ]);
  });

  it("shows a failed run with the kit's error block and the next action", async () => {
    const problem = { code: "FLOW-TARGET-UNREACHABLE", next: "resume", attempts: 3, step: "ablegen" } as const;
    render(<RunPage lang="de" runId="42" csrf="c" read={async () => ({ kind: "found", run: run({ state: "failed", problem, actions: ["resume", "cancel"] }) })} />);
    const alert = await screen.findByRole("alert");
    expect(symbols(alert)).toEqual(["circle-x"]);
    expect(alert.querySelector('[data-pk-part="id"] code')?.textContent).toBe("FLOW-TARGET-UNREACHABLE 42");
    expect(primaries().map((b) => b.textContent)).toEqual(["Fortsetzen"]);
  });

  it("says an unknown run with the kit's state page", async () => {
    render(<RunPage lang="de" runId="42" csrf="c" read={async () => ({ kind: "hidden" })} />);
    expect((await screen.findByText("Diese Seite gibt es nicht, oder Sie dürfen sie nicht sehen.")).closest(".pk-state-page")).not.toBeNull();
  });
});

describe("administration", () => {
  it("shows the settings as cards, each service with its state as a badge", async () => {
    const body = {
      connected_services: {
        mode: "standalone",
        services: [
          { id: "mail", text: { de: "Mail: verbunden", en: "Mail: connected" } },
          {
            id: "catalog",
            name: { de: "Katalog der Plattform", en: "Platform catalogue" },
            state: "not_connected",
            note: { de: "Es stehen nur eingebaute Bausteine zur Verfügung.", en: "Only built-in blocks are available." },
            text: { de: "Katalog der Plattform: Nicht angebunden. Es stehen nur eingebaute Bausteine zur Verfügung.", en: "x" },
          },
        ],
      },
    };
    render(<SettingsPage lang="de" fetcher={api({ "GET /api/v1/admin/settings": { status: 200, body } })} />);
    const heading = await screen.findByRole("heading", { name: "Angebundene Dienste" });
    expect(heading.closest("article.pk-card")).not.toBeNull();
    // A line without name and state is shown as it comes.
    expect(screen.getByText("Mail: verbunden")).toBeTruthy();
    const catalog = document.querySelector("[data-service='catalog']");
    expect(catalog?.textContent).toContain("Katalog der Plattform");
    expect(catalog?.querySelector(".pk-badge")?.textContent).toBe("Nicht angebunden");
    expect(catalog?.querySelector(".flow-settings-note")?.textContent).toBe("Es stehen nur eingebaute Bausteine zur Verfügung.");
    // No button that repeats the heading.
    expect(screen.getByRole("link", { name: "Details" }).getAttribute("href")).toBe("/admin/settings/services");
  });

  it("shows the service accounts in the table pattern and a refusal as state page", async () => {
    const body = { service_accounts: [{ account: "svc-a", purpose: "p", responsible: [], targets: [], workflows: [] }] };
    render(<ServiceAccountsPage lang="de" fetcher={api({ "GET /api/v1/admin/service-accounts": { status: 200, body } })} />);
    expect((await screen.findByRole("table")).closest(".pk-table-scroll")?.getAttribute("tabindex")).toBe("0");
    cleanup();
    render(<ServiceAccountsPage lang="de" fetcher={api({ "GET /api/v1/admin/service-accounts": { status: 403, body: {} } })} />);
    expect((await screen.findByRole("alert")).className).toBe("pk-state-page");
  });
});

describe("dialogs, test run and versions", () => {
  it("confirm in the kit's dialog with the focus on Abbrechen", () => {
    render(
      <Confirm lang="de" action="version.restore" title="Version wiederherstellen?" confirm="Wiederherstellen" onConfirm={vi.fn()} onCancel={vi.fn()}>
        <p>Folge.</p>
      </Confirm>,
    );
    const dialog = screen.getByRole("dialog");
    expect(dialog.tagName).toBe("DIALOG");
    expect(dialog.className).toBe("pk-dialog");
    expect(dialog.querySelector(".pk-dialog-actions")).not.toBeNull();
    expect(document.activeElement?.textContent).toBe("Abbrechen");
    expect(document.querySelector(".pk-dialog-backdrop")).toBeNull();
  });

  it("show the test run result as a card with the Probelauf badge and state symbols", () => {
    const trial = {
      workflow: "ra1",
      outcome: "failed",
      steps: [{ step: "lesen", state: "succeeded" as const, writes: false, approval: null, input: {}, output: {}, problemClass: null, problemCode: null, read: false }],
      notReached: ["ablegen"],
    };
    render(<TrialResult lang="de" trial={trial} />);
    const card = screen.getByRole("heading", { name: /Ergebnis/ }).closest("article.pk-card");
    expect(card).not.toBeNull();
    expect(card?.querySelector(".pk-card-head .pk-badge")?.textContent).toBe("Probelauf");
    expect(symbols(card!.querySelector("tbody")!)).toEqual(["circle-check", "clock"]);
  });

  it("mark the active version with a badge", async () => {
    const read = async () => ({ kind: "ok" as const, value: [{ version: "1.1", active: true, changeNote: "", createdAt: "" }] });
    render(<VersionsPage lang="de" csrf="c" workflow="ra1" read={read} />);
    const table = await screen.findByRole("table");
    expect(table.querySelector(".pk-badge")?.textContent).toBe("Aktiv");
    expect(table.closest(".pk-table-scroll")).not.toBeNull();
  });
});
