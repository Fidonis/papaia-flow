// The editor pages (FL-04 no. 9 and 14, FLO-04-A1, A4, A8; ADR 0166): the
// routes, the draft saved under its revision, the conflict notice, the lock
// and the refusal of a block the person may not use. A stand-in of flow-api
// keeps the stored versions and the lock as the server does.
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { BLOCK_TYPE } from "../src/editor/Canvas";
import type { CatalogEntry } from "../src/editor/catalog";
import type { Definition } from "../src/editor/structure";
import type { SubmitApi } from "../src/submitApi";
import { draftApi, savedOf, type Draft, type DraftApi, type Lock, type Saved, type Scratch } from "../src/draftApi";
import { EditWorkflowPage, incompleteLine, NewWorkflowPage, retitle, workflowFolder } from "../src/EditorPage";
import { placeOf } from "../src/editor/place";
import { choicesOf, readCatalogue } from "../src/editor/catalog";
import fixture from "./fixtures/catalogue.json";
import type { FolderList } from "../src/folderApi";

// The folders the person may create workflows in (ADR 0210).
const FOLDERS = async (): Promise<FolderList> => ({
  folders: ["/office", "/personal"].map((path) => ({ path, title: null, parent: "/", depth: 1, may_create: true, may_manage: false, private: false })),
  default_folder: null,
  may_create_top: false,
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function entry(type: string, kind: "trigger" | "action", de: string, extra: Partial<CatalogEntry> = {}): CatalogEntry {
  return {
    type,
    kind,
    origin: type.includes("/") ? "provider" : "builtin",
    group: kind,
    title: { de, en: de },
    description: {},
    link: "",
    source: "",
    schema: undefined,
    settings: "own",
    output: undefined,
    locked: null,
    ...extra,
  };
}

const CATALOGUE: CatalogEntry[] = [
  entry("form@1", "trigger", "Formular ausgefüllt"),
  entry("approval@1", "action", "Genehmigung"),
  entry("mail/send@1", "action", "E-Mail senden"),
  entry("set@1", "action", "Werte setzen"),
  entry("crm/note@1", "action", "Notiz im CRM", {
    locked: { de: "Sie dürfen „K2“ nicht nutzen.", en: "You may not use “K2”." },
  }),
];

/** flow-api as far as the editor uses it: versions, revisions, one lock. */
/** When the stand-in says a draft was saved. */
const SAVED_AT = "2026-11-23T09:15:00Z";

class StandIn implements DraftApi {
  versions = new Map<string, { revision: string; document: Definition }[]>();
  locks = new Map<string, string>();
  saves: { workflow: string; revision: string }[] = [];
  released: string[] = [];
  next = 1;
  refuse: Saved | null = null;

  constructor(readonly person: string) {}

  catalogue = async (): Promise<CatalogEntry[]> => CATALOGUE;

  read = async (workflow: string): Promise<Draft | "missing"> => {
    const newest = this.versions.get(workflow)?.at(-1);
    if (newest === undefined) {
      return "missing";
    }
    const holder = this.locks.get(workflow);
    const lock = holder === undefined ? null : { holder, mine: holder === this.person };
    return { workflow, revision: newest.revision, document: newest.document, lock };
  };

  save = async (workflow: string, definition: Definition, revision: string): Promise<Saved> => {
    this.saves.push({ workflow, revision });
    if (this.refuse !== null) {
      return this.refuse;
    }
    const holder = this.locks.get(workflow);
    if (holder !== undefined && holder !== this.person) {
      return { kind: "locked", holder };
    }
    const stored = this.versions.get(workflow) ?? [];
    const current = stored.at(-1)?.revision ?? "";
    if (current !== revision) {
      return { kind: "conflict", by: "Ben Becker", revision: current };
    }
    const next = String(this.next++);
    this.versions.set(workflow, [...stored, { revision: next, document: JSON.parse(JSON.stringify(definition)) as Definition }]);
    this.locks.set(workflow, this.person);
    return { kind: "saved", revision: next, at: SAVED_AT };
  };

  lock = async (workflow: string): Promise<Lock> => {
    const holder = this.locks.get(workflow) ?? this.person;
    this.locks.set(workflow, holder);
    return { holder, mine: holder === this.person };
  };

  release = (workflow: string): void => {
    this.released.push(workflow);
    if (this.locks.get(workflow) === this.person) {
      this.locks.delete(workflow);
    }
  };

  // The person's scratch copies (ADR 0215).
  scratches = new Map<string, Scratch>();

  keepScratch = async (workflow: string, definition: Definition, revision: string): Promise<boolean> => {
    this.scratches.set(workflow, { document: JSON.parse(JSON.stringify(definition)) as Definition, baseRevision: revision, savedAt: SAVED_AT });
    return true;
  };

  scratch = async (workflow: string): Promise<Scratch | null> => this.scratches.get(workflow) ?? null;

  dropScratch = async (workflow: string): Promise<boolean> => this.scratches.delete(workflow);
}

function transfer(value: string): { dataTransfer: Partial<DataTransfer> } {
  return { dataTransfer: { types: [BLOCK_TYPE], getData: (t: string) => (t === BLOCK_TYPE ? value : ""), dropEffect: "none" } };
}

async function drop(point: string, block: string): Promise<void> {
  const target = await screen.findByRole("button", { name: point });
  fireEvent.dragOver(target, transfer(block));
  fireEvent.drop(target, transfer(block));
}

async function savedOnce(server: StandIn, count: number): Promise<void> {
  await waitFor(() => expect(server.saves.length).toBe(count), { timeout: 4000 });
  // The time of the stand-in's save, shown in the time zone the tests run in
  // (a fixed "10:15" held only in Central Europe and cost a wait of seconds elsewhere).
  const time = new Date(SAVED_AT).toLocaleTimeString("de", { hour: "2-digit", minute: "2-digit" });
  await screen.findByText(`Gespeichert ${time}`);
}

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

describe("routes of the editor", () => {
  function stubbed(): ReturnType<typeof vi.fn> {
    const calls = vi.fn(async (input: string) => {
      if (input === "/api/v1/catalogue") {
        const set = { type: "set@1", kind: "action", origin: "builtin", group: "action", title: { de: "Werte setzen", en: "Set values" } };
        return new Response(JSON.stringify({ entries: [set] }), { status: 200 });
      }
      if (input === "/api/v1/workflows/leave/draft") {
        return new Response(JSON.stringify({ revision: "4", document: STORED, lock: null }), { status: 200 });
      }
      if (input === "/api/v1/workflows/leave/edit-lock") {
        return new Response(JSON.stringify({ lock: { holder: "Anna", mine: true } }), { status: 200 });
      }
      return new Response("{}", { status: 404 });
    });
    vi.stubGlobal("fetch", calls);
    return calls;
  }

  it("opens the editor on a new draft at /workflows/new", async () => {
    stubbed();
    render(<App lang="de" read={async () => ({ kind: "signed-in", name: "Anna", roles: ["flow-author"], csrf: "c" })} path="/workflows/new" />);
    expect(await screen.findByLabelText("Titel")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Ablauf anlegen" })).toBeTruthy();
  });

  it("opens a stored workflow at /workflows/{id}/edit and takes its lock", async () => {
    const calls = stubbed();
    render(<App lang="de" read={async () => ({ kind: "signed-in", name: "Anna", roles: ["flow-author"], csrf: "c" })} path="/workflows/leave/edit" />);
    expect(await screen.findByRole("button", { name: "Aktionen für Werte setzen" })).toBeTruthy();
    const lock = calls.mock.calls.find(([address]) => address === "/api/v1/workflows/leave/edit-lock");
    expect((lock?.[1] as RequestInit).method).toBe("POST");
    expect(((lock?.[1] as RequestInit).headers as Record<string, string>)["X-Flow-CSRF"]).toBe("c");
  });

  it("keeps a path that is no workflow name away from the API", async () => {
    const calls = stubbed();
    render(<App lang="de" read={async () => ({ kind: "signed-in", name: "Anna", roles: [], csrf: "c" })} path="/workflows/..%2Fadmin/edit" />);
    expect(await screen.findByText("Angemeldet als Anna")).toBeTruthy();
    expect(calls).not.toHaveBeenCalled();
  });
});

describe("RA1 in the editor", () => {
  it("creates, builds, saves under the revision and reopens the same workflow", async () => {
    const user = userEvent.setup();
    const server = new StandIn("anna");
    const rename = vi.fn();
    render(<NewWorkflowPage lang="de" csrf="c" api={server} rename={rename} folders={FOLDERS} folderQuery={null} />);
    await user.type(await screen.findByLabelText("Titel"), "Urlaubsantrag");
    expect(screen.getByLabelText("Kurzname")).toHaveProperty("value", "urlaubsantrag");
    await user.selectOptions(await screen.findByLabelText("Ordner"), "/personal");
    await user.click(screen.getByRole("button", { name: "Ablauf anlegen" }));
    // Not stored yet: leaving the page asks first.
    const leaving = (): boolean => {
      const event = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(event);
      return event.defaultPrevented;
    };
    expect(leaving()).toBe(true);

    await drop("Auslöser einfügen", "form@1");
    await drop("Schritt nach Formular ausgefüllt einfügen", "approval@1");
    await drop("Schritt nach Genehmigung einfügen", "mail/send@1");
    await drop("Schritt nach E-Mail senden einfügen", "set@1");
    // One save a second after the last change: the first one creates it.
    await savedOnce(server, 1);
    expect(server.saves[0]).toEqual({ workflow: "urlaubsantrag", revision: "" });
    expect(rename).toHaveBeenCalledWith("/workflows/urlaubsantrag/edit", ["Neuer Ablauf", "Ablauf bearbeiten"]);
    expect(leaving()).toBe(false);

    // A further change goes under the revision just stored.
    await user.click(screen.getByRole("button", { name: "Rückgängig" }));
    await savedOnce(server, 2);
    expect(server.saves[1]).toEqual({ workflow: "urlaubsantrag", revision: "1" });
    await user.click(screen.getByRole("button", { name: "Wiederholen" }));
    await savedOnce(server, 3);
    cleanup();
    expect(server.released).toEqual(["urlaubsantrag"]);

    render(<EditWorkflowPage lang="de" csrf="c" api={server} workflow="urlaubsantrag" />);
    expect(await screen.findByRole("button", { name: "Aktionen für Werte setzen" })).toBeTruthy();
    const stored = server.versions.get("urlaubsantrag")?.at(-1)?.document as { metadata: unknown; spec: unknown };
    expect(stored.metadata).toEqual({ name: "urlaubsantrag", folder: "personal", title: "Urlaubsantrag" });
    expect(stored.spec).toEqual({
      data_class: "internal",
      run_as: { mode: "caller" },
      triggers: [{ id: "form", type: "form@1" }],
      steps: [
        { id: "approval", type: "approval@1" },
        { id: "mail-send", type: "mail/send@1" },
        { id: "set", type: "set@1" },
      ],
    });
    expect(server.locks.get("urlaubsantrag")).toBe("anna");
  }, 20000);

  it("checks title, short name and folder before the editor opens", async () => {
    const user = userEvent.setup();
    const none = async () => ({ folders: [], default_folder: null, may_create_top: false });
    render(<NewWorkflowPage lang="de" csrf="c" api={new StandIn("anna")} folders={none} folderQuery={null} />);
    await user.click(await screen.findByRole("button", { name: "Ablauf anlegen" }));
    // The message stands at the field, which takes the focus.
    const title = screen.getByLabelText("Titel");
    expect(title.getAttribute("aria-invalid")).toBe("true");
    expect(document.getElementById(title.getAttribute("aria-describedby") ?? "")?.textContent).toBe("Geben Sie einen Titel an.");
    await waitFor(() => expect(document.activeElement).toBe(title));
    await user.type(screen.getByLabelText("Titel"), "Bestellung");
    // No folder to create in: the hint instead of a free text field (ADR 0210).
    expect(await screen.findByText(/Sie dürfen in keinem Ordner Abläufe anlegen/)).toBeTruthy();
    expect(screen.queryByLabelText("Ordner")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Ablauf anlegen" }));
    expect(screen.getByText("Wählen Sie einen Ordner.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Auslöser einfügen" })).toBeNull();
  });

  it("starts in the folder of the address and remembers the folder chosen", async () => {
    const user = userEvent.setup();
    const server = new StandIn("anna");
    render(<NewWorkflowPage lang="de" csrf="c" api={server} folders={FOLDERS} folderQuery="/office" />);
    await user.type(await screen.findByLabelText("Titel"), "Rechnungen");
    await waitFor(() => expect((screen.getByLabelText("Ordner") as HTMLSelectElement).value).toBe("/office"));
    await user.click(screen.getByRole("button", { name: "Ablauf anlegen" }));
    expect(await screen.findByRole("button", { name: "Auslöser einfügen" })).toBeTruthy();
    expect(window.localStorage.getItem("flow.folder.last")).toBe("/office");
  });

  it("runs a new workflow under a chosen service account (FLO-05-A2)", async () => {
    const user = userEvent.setup();
    const server = new StandIn("anna");
    render(<NewWorkflowPage lang="de" csrf="c" api={server} accountsOf={async () => ["svc-flow-office"]} folders={FOLDERS} folderQuery={null} />);
    await user.type(await screen.findByLabelText("Titel"), "Rechnungen");
    await user.selectOptions(await screen.findByLabelText("Ordner"), "/office");
    await user.click(await screen.findByRole("radio", { name: /Ein Dienstkonto/ }));
    expect(screen.getByText("Er läuft unter dem Dienstkonto svc-flow-office.")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Ablauf anlegen" }));
    await drop("Auslöser einfügen", "form@1");
    await savedOnce(server, 1);
    const stored = server.versions.get("rechnungen")?.at(-1)?.document as { spec: { run_as: unknown } };
    expect(stored.spec.run_as).toEqual({ mode: "service", identity: "svc-flow-office" });
    // Same budget as the RA1 build above: one save waits out the debounce of a
    // second and savedOnce alone may wait up to eight seconds on a busy runner.
  }, 20000);
});

describe("the page Neuer Ablauf", () => {
  it("runs under the person's own account until a service account is chosen", async () => {
    const user = userEvent.setup();
    render(<NewWorkflowPage lang="de" csrf="c" api={new StandIn("anna")} accountsOf={async () => ["svc-flow-a", "svc-flow-b"]} folders={FOLDERS} folderQuery={null} />);
    const mine = await screen.findByRole("radio", { name: /Ich, unter meinem Konto/ });
    expect((mine as HTMLInputElement).checked).toBe(true);
    // The list of accounts appears only once a service account is chosen.
    expect(screen.queryByLabelText("Dienstkonto")).toBeNull();
    await user.click(await screen.findByRole("radio", { name: /Ein Dienstkonto/ }));
    const list = (await screen.findByLabelText("Dienstkonto")) as HTMLSelectElement;
    expect(list.value).toBe("svc-flow-a");
    await user.selectOptions(list, "svc-flow-b");
    await user.click(screen.getByRole("radio", { name: /Ich, unter meinem Konto/ }));
    expect(screen.queryByLabelText("Dienstkonto")).toBeNull();
  });

  it("says who gives the right when the person may use no service account", async () => {
    render(<NewWorkflowPage lang="de" csrf="c" api={new StandIn("anna")} accountsOf={async () => []} folders={FOLDERS} folderQuery={null} />);
    const account = await screen.findByRole("radio", { name: /Ein Dienstkonto/ });
    expect((account as HTMLInputElement).disabled).toBe(true);
    expect(screen.getByText(/die Verwaltung von Flow kann Ihnen das Recht geben/)).toBeTruthy();
  });

  it("keeps the short name under Erweitert, made from the title", async () => {
    const user = userEvent.setup();
    render(<NewWorkflowPage lang="de" csrf="c" api={new StandIn("anna")} folders={FOLDERS} folderQuery={null} />);
    await user.type(await screen.findByLabelText("Titel"), "Rechnung prüfen");
    const name = screen.getByLabelText("Kurzname") as HTMLInputElement;
    expect(name.value).toBe("rechnung-pruefen");
    expect(name.closest("details")?.querySelector("summary")?.textContent).toBe("Erweitert");
  });

  it("creates a folder right from the page and chooses it", async () => {
    const user = userEvent.setup();
    const paths = ["/office"];
    const folders = async (): Promise<FolderList> => ({
      folders: paths.map((path) => ({ path, title: path === "/einkauf" ? "Einkauf" : null, parent: "/", depth: 1, may_create: true, may_manage: true, private: false })),
      default_folder: null,
      may_create_top: true,
    });
    const newFolder = vi.fn(async (path: string) => {
      paths.push(path);
      return { ok: true as const };
    });
    render(<NewWorkflowPage lang="de" csrf="c" api={new StandIn("anna")} folders={folders} folderQuery={null} newFolder={newFolder} />);
    await user.click(await screen.findByRole("button", { name: "Neuer Ordner …" }));
    await user.type(within(screen.getByRole("dialog")).getByLabelText("Name"), "Einkauf");
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Ordner anlegen" }));
    expect(newFolder).toHaveBeenCalledWith("/einkauf", "Einkauf", "c");
    await waitFor(() => expect((screen.getByLabelText("Ordner") as HTMLSelectElement).value).toBe("/einkauf"));
    // A subfolder of the chosen folder is offered by its name.
    expect(screen.getByRole("button", { name: "Neuer Unterordner in „Einkauf“ …" })).toBeTruthy();
  });

  it("stores the chosen symbol of a new workflow", async () => {
    const user = userEvent.setup();
    const server = new StandIn("anna");
    render(<NewWorkflowPage lang="de" csrf="c" api={server} folders={FOLDERS} folderQuery={null} />);
    await user.type(await screen.findByLabelText("Titel"), "Wochenbericht");
    await user.click(screen.getByText("ändern"));
    expect((screen.getByRole("radio", { name: "Ablauf" }) as HTMLInputElement).checked).toBe(true);
    await user.click(screen.getByRole("radio", { name: "Kalender" }));
    await user.click(screen.getByRole("button", { name: "Ablauf anlegen" }));
    await drop("Auslöser einfügen", "form@1");
    await savedOnce(server, 1);
    const stored = server.versions.get("wochenbericht")?.at(-1)?.document as { metadata: Record<string, unknown> };
    expect(stored.metadata.icon).toBe("calendar");
  }, 20000);

  it("names the steps that follow on demand and the way to a template", async () => {
    const user = userEvent.setup();
    render(<NewWorkflowPage lang="de" csrf="c" api={new StandIn("anna")} folders={FOLDERS} folderQuery={null} />);
    const next = await screen.findByRole("complementary", { name: "So geht es weiter" });
    expect(within(next).queryAllByRole("listitem")).toHaveLength(0);
    const more = within(next).getByRole("button", { name: "Hilfe zu „So geht es weiter“" });
    expect(more.getAttribute("aria-expanded")).toBe("false");
    await user.click(more);
    expect(more.getAttribute("aria-expanded")).toBe("true");
    expect(within(next).getAllByRole("listitem")).toHaveLength(4);
    expect(within(next).getByRole("link", { name: "Zu den Vorlagen" }).getAttribute("href")).toBe("/templates");
  });
});

describe("help on demand on the new workflow page", () => {
  it("shows no lead and no explanation of the owners until asked, and keeps them as descriptions", async () => {
    const user = userEvent.setup();
    render(<NewWorkflowPage lang="de" csrf="c" api={new StandIn("anna")} folders={FOLDERS} folderQuery={null} />);
    await screen.findByRole("complementary", { name: "So geht es weiter" });
    const runAs = screen.getByRole("group", { name: "Wer führt den Ablauf aus?" });
    const about = document.getElementById("new-runas-about");
    expect(about?.hidden).toBe(true);
    await user.click(within(runAs).getByRole("button", { name: "Hilfe zu „Wer führt den Ablauf aus?“" }));
    expect(about?.hidden).toBe(false);
    expect(about?.textContent).toContain("Er darf genau das, was Sie dürfen.");
    expect(screen.queryByText(/^Geben Sie dem Ablauf einen Titel/, { selector: "form > p" })).toBeNull();
  });
});

describe("saving safely", () => {
  function storedIn(server: StandIn): void {
    server.versions.set("leave", [{ revision: "4", document: STORED }]);
  }

  it("shows the conflict notice and keeps the change in the window", async () => {
    const user = userEvent.setup();
    const server = new StandIn("anna");
    storedIn(server);
    const reload = vi.fn();
    render(<EditWorkflowPage lang="de" csrf="c" api={server} workflow="leave" reload={reload} />);
    await screen.findByRole("button", { name: "Aktionen für Werte setzen" });
    // Ben stores a version in between.
    server.versions.set("leave", [...(server.versions.get("leave") ?? []), { revision: "5", document: STORED }]);
    await drop("Schritt nach Werte setzen einfügen", "approval@1");
    const notice = await screen.findByRole("alert", undefined, { timeout: 4000 });
    expect(within(notice).getByText("Ben Becker hat diesen Entwurf inzwischen geändert.", { exact: false })).toBeTruthy();
    expect(within(notice).getByText("Ihre letzte Änderung wurde nicht gespeichert; sie liegt noch in diesem Fenster.")).toBeTruthy();
    expect(server.saves).toEqual([{ workflow: "leave", revision: "4" }]);
    expect(screen.getByRole("button", { name: "Aktionen für Genehmigung" })).toBeTruthy();
    await user.click(within(notice).getByRole("button", { name: "Neu laden" }));
    expect(reload).toHaveBeenCalled();
  });

  it("shows the result of a test run on the canvas after the silent sign-in (FLO-06)", async () => {
    const user = userEvent.setup();
    const server = new StandIn("anna");
    storedIn(server);
    const trialResult = vi.fn(async () => ({
      result: {
        kind: "ok" as const,
        value: {
          workflow: "leave",
          outcome: "succeeded",
          steps: [{ step: "set", state: "succeeded" as const, writes: false, input: { a: 1 }, output: { b: "fertig" }, approval: null, problemClass: null, problemCode: null, read: false }],
          notReached: [],
        },
      },
      input: { grund: "Urlaub" },
      approval: "approved" as const,
    }));
    render(<EditWorkflowPage lang="de" csrf="c" api={server} workflow="leave" trial="r1" trialResult={trialResult} />);
    const panel = await screen.findByRole("region", { name: /^Probelauf / });
    expect(trialResult).toHaveBeenCalledWith("r1");
    expect(within(panel).getByText("Urlaub")).toBeTruthy();
    await user.click(within(panel).getByRole("button", { name: "Probelauf ausblenden" }));
    expect(screen.queryByRole("region", { name: /^Probelauf / })).toBeNull();
    expect(await screen.findByRole("button", { name: "Aktionen für Werte setzen" })).toBeTruthy();
  });

  it("follows a running test run live until it answers (ADR 0226)", async () => {
    const server = new StandIn("anna");
    storedIn(server);
    const step = (state: "succeeded" | "waiting") => ({ step: "set", type: "llm@1", state, writes: false, input: { a: 1 }, output: state === "waiting" ? null : { b: "fertig" }, approval: null, problemClass: null, problemCode: null, read: true });
    const answers = [
      { running: true, steps: [step("waiting")] },
      { running: false, steps: [step("succeeded")] },
    ];
    const trialResult = vi.fn(async () => {
      const next = answers.shift() ?? { running: false, steps: [step("succeeded")] };
      return {
        result: { kind: "ok" as const, value: { workflow: "leave", outcome: next.running ? "running" : "succeeded", steps: next.steps, notReached: [] } },
        input: null,
        approval: null,
        running: next.running,
      };
    });
    render(<EditWorkflowPage lang="de" csrf="c" api={server} workflow="leave" trial="r3" trialResult={trialResult} />);
    const panel = await screen.findByRole("region", { name: /^Probelauf / });
    expect(within(panel).getByRole("status").textContent).toMatch(/fragt das Modell, seit \d+ s/);
    expect(within(panel).getByText("Das Modell antwortet gleich.", { exact: false })).toBeTruthy();
    expect((within(panel).getByRole("button", { name: /Nachspielen/ }) as HTMLButtonElement).disabled).toBe(true);
    // The page reads again and shows the answer once the walk is done.
    expect(await within(panel).findByText("fertig", undefined, { timeout: 3000 })).toBeTruthy();
    expect(within(panel).queryByRole("status")).toBeNull();
    expect(trialResult).toHaveBeenCalledTimes(2);
  });

  it("says so when the test run was refused, and keeps building", async () => {
    const server = new StandIn("anna");
    storedIn(server);
    const trialResult = vi.fn(async () => ({ result: { kind: "refused" as const, status: 422, code: "FLOW-X" }, input: null, approval: null }));
    render(<EditWorkflowPage lang="de" csrf="c" api={server} workflow="leave" trial="r2" trialResult={trialResult} />);
    expect(await screen.findByText("Der Probelauf konnte nicht starten. Es wurde nichts ausgeführt.")).toBeTruthy();
    expect(await screen.findByRole("button", { name: "Aktionen für Werte setzen" })).toBeTruthy();
  });

  it("only shows a workflow another person edits, and takes no lock", async () => {
    const server = new StandIn("ben");
    storedIn(server);
    server.locks.set("leave", "Anna Albrecht");
    const lock = vi.spyOn(server, "lock");
    render(<EditWorkflowPage lang="de" csrf="c" api={server} workflow="leave" />);
    expect(await screen.findByText("Wird von Anna Albrecht bearbeitet. Sie sehen den Ablauf nur lesend.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Rückgängig" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Aktionen für Werte setzen" })).toBeNull();
    expect(lock).not.toHaveBeenCalled();
    cleanup();
    expect(server.released).toEqual([]);
  });

  it("turns read-only when the server names another holder at the save", async () => {
    const server = new StandIn("anna");
    storedIn(server);
    render(<EditWorkflowPage lang="de" csrf="c" api={server} workflow="leave" />);
    await screen.findByRole("button", { name: "Aktionen für Werte setzen" });
    server.locks.set("leave", "Ben Becker");
    await drop("Schritt nach Werte setzen einfügen", "approval@1");
    expect(await screen.findByText("Wird von Ben Becker bearbeitet. Sie sehen den Ablauf nur lesend.", undefined, { timeout: 4000 })).toBeTruthy();
  });

  it("counts a block the person may not use and shows the server's refusal", async () => {
    const server = new StandIn("cem");
    storedIn(server);
    server.refuse = { kind: "refused", status: 403, problem: "Sie haben kein Nutzungsrecht an dieser Verbindung.", issues: 0 };
    render(<EditWorkflowPage lang="de" csrf="c" api={server} workflow="leave" />);
    expect(await screen.findByText("1 Baustein ist ausgeblendet: Sie dürfen „K2“ nicht nutzen.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Notiz im CRM/ })).toBeNull();
    await drop("Schritt nach Werte setzen einfügen", "crm/note@1");
    await drop("Schritt nach Werte setzen einfügen", "approval@1");
    expect(
      await screen.findByText("Nicht gespeichert: Sie haben kein Nutzungsrecht an dieser Verbindung.", undefined, { timeout: 4000 }),
    ).toBeTruthy();
  });

  it("says an incomplete draft is not saved yet", async () => {
    const server = new StandIn("anna");
    storedIn(server);
    server.refuse = { kind: "refused", status: 422, problem: "Die Definition ist ungültig.", issues: 2 };
    render(<EditWorkflowPage lang="de" csrf="c" api={server} workflow="leave" />);
    await drop("Schritt nach Werte setzen einfügen", "approval@1");
    expect(await screen.findByText(/^Noch nicht gespeichert/, undefined, { timeout: 4000 })).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("says in the findings what the status line says when the save is refused, never that the change is kept", async () => {
    const server = new StandIn("anna");
    // Without a scratch copy on the server: the change stays in this window only.
    server.keepScratch = async () => false;
    storedIn(server);
    server.refuse = { kind: "refused", status: 422, problem: "Die Definition ist ungültig.", issues: 1 };
    render(<EditWorkflowPage lang="de" csrf="c" api={server} workflow="leave" />);
    fireEvent.click(await screen.findByRole("button", { name: "Aktionen für Formular ausgefüllt" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Auslöser entfernen" }));
    expect(await screen.findByText(/^Noch nicht gespeichert: Der Ablauf ist noch unvollständig/, undefined, { timeout: 4000 })).toBeTruthy();
    const item = screen.getAllByRole("listitem").find((li) => li.textContent?.startsWith("Kein Auslöser") === true);
    expect(item?.textContent).toContain("Noch nicht gespeichert – wenn Sie die Seite jetzt verlassen, geht die Änderung verloren.");
    expect(screen.queryByText(/Ihre Änderung bleibt gespeichert/)).toBeNull();
    expect(screen.queryByText(/Einreichen ist gesperrt/)).toBeNull();
  });

  it("keeps an incomplete draft as the person's scratch copy and lets the page go", async () => {
    const server = new StandIn("anna");
    storedIn(server);
    server.refuse = { kind: "refused", status: 422, problem: "Die Definition ist ungültig.", issues: 1 };
    render(<EditWorkflowPage lang="de" csrf="c" api={server} workflow="leave" />);
    await drop("Schritt nach Werte setzen einfügen", "approval@1");
    expect(await screen.findByText(/Der Zwischenstand ist für Sie gesichert\.$/, undefined, { timeout: 4000 })).toBeTruthy();
    const kept = server.scratches.get("leave");
    expect(kept?.baseRevision).toBe("4");
    expect(JSON.stringify(kept?.document)).toContain("approval@1");
    const event = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(false);
  });

  it("offers the scratch copy when the editor opens, and opens or discards it", async () => {
    const user = userEvent.setup();
    const server = new StandIn("anna");
    storedIn(server);
    const stored = server.versions.get("leave")?.at(-1)?.document as Definition;
    const spec = stored.spec as { steps: unknown[] };
    const draft = { ...stored, spec: { ...spec, steps: [...spec.steps, { id: "approval", type: "approval@1" }] } };
    server.scratches.set("leave", { document: draft, baseRevision: "4", savedAt: SAVED_AT });
    const read = server.read;
    server.read = async (workflow: string) => {
      const found = await read(workflow);
      return found === "missing" ? found : { ...found, scratch: { savedAt: SAVED_AT, baseRevision: "4" } };
    };
    const { unmount } = render(<EditWorkflowPage lang="de" csrf="c" api={server} workflow="leave" />);
    expect(await screen.findByText(/^Es gibt eine ungespeicherte Fassung vom .+, die noch nicht gültig war\.$/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Aktionen für Genehmigung" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Ungespeicherte Fassung öffnen" }));
    expect(await screen.findByRole("button", { name: "Aktionen für Genehmigung" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Ungespeicherte Fassung öffnen" })).toBeNull();
    unmount();

    render(<EditWorkflowPage lang="de" csrf="c" api={server} workflow="leave" />);
    await user.click(await screen.findByRole("button", { name: "Verwerfen" }));
    await waitFor(() => expect(server.scratches.has("leave")).toBe(false));
  });

  it("says the stored version is the active one when no draft waits beside it, and that it stays active beside a draft", async () => {
    const server = new StandIn("anna");
    storedIn(server);
    const listed = async () => [{ workflow: "leave", title: "Urlaub", status: "active" }];
    const read = server.read;
    const withState = (state: string) => async (workflow: string) => {
      const found = await read(workflow);
      return found === "missing" ? found : { ...found, state };
    };
    const live = Object.assign(Object.create(server) as StandIn, { read: withState("active"), workflows: listed });
    const { unmount } = render(<EditWorkflowPage lang="de" csrf="c" api={live} workflow="leave" />);
    const line = await screen.findByText(/Diese Version ist aktiv\./);
    // An "Aktiv" badge beside it says the state at a glance.
    expect(line.textContent?.startsWith("Aktiv")).toBe(true);
    expect(screen.queryByText(/bis dieser Entwurf geprüft ist/)).toBeNull();
    // Nothing to submit until a change is stored as a new draft.
    expect(screen.getByText("Es gibt keinen neuen Entwurf zum Einreichen.")).toBeTruthy();
    unmount();
    const beside = Object.assign(Object.create(server) as StandIn, { read: withState("draft"), workflows: listed });
    render(<EditWorkflowPage lang="de" csrf="c" api={beside} workflow="leave" />);
    expect(await screen.findByText(/Aktiv bleibt die freigegebene Version, bis dieser Entwurf geprüft ist\.$/)).toBeTruthy();
  });

  it("opens a new workflow that has only a scratch copy", async () => {
    const server = new StandIn("anna");
    const document: Definition = {
      apiVersion: "flow.papaia/v1beta1",
      kind: "Workflow",
      metadata: { name: "neu", folder: "personal", title: "Neu" },
      spec: { data_class: "internal", run_as: { mode: "caller" }, triggers: [], steps: [{ id: "set", type: "set@1" }] },
    };
    server.scratches.set("neu", { document, baseRevision: "", savedAt: SAVED_AT });
    render(<EditWorkflowPage lang="de" csrf="c" api={server} workflow="neu" />);
    expect(await screen.findByRole("button", { name: "Aktionen für Werte setzen" })).toBeTruthy();
    expect(screen.queryByText("Diesen Ablauf gibt es nicht, oder Sie dürfen ihn nicht sehen.")).toBeNull();
  });

  it("names the step and the field of flow-api's first finding", () => {
    const { blocks } = choicesOf(readCatalogue(fixture), "de");
    const definition: Definition = {
      apiVersion: "flow.papaia/v1beta1",
      kind: "Workflow",
      metadata: { name: "leave" },
      spec: {
        triggers: [{ id: "form", type: "form@1" }],
        steps: [
          { id: "approve", type: "approval@1", title: "Freigabe" },
          { id: "mail", type: "mail/send@1", input: { subject: "x" } },
        ],
      },
    };
    const lead = placeOf(definition, "/spec/steps/0/assignees", blocks, "de");
    expect(lead?.step).toBe("Freigabe");
    expect(incompleteLine("de", ["FLOW-SCHEMA-REQUIRED"], lead)).toBe(`Noch nicht gespeichert: In „Freigabe“ fehlt „${lead?.field}“.`);
    expect(lead?.field).not.toBe("");
    expect(placeOf(definition, "/spec/steps/1/input/to", blocks, "de")).toEqual({ step: "Mail senden", field: "Empfänger", trigger: false });
    expect(placeOf(definition, "/metadata/owner", blocks, "de")).toBeNull();
  });

  it("names a person's run that takes too long as its own reason, not as a missing account", () => {
    const line = incompleteLine("de", ["FLOW-IDENTITY-SECTION-TOO-LONG"]);
    expect(line).toContain("dauert für eine Person zu lange");
    expect(line).not.toContain("braucht noch");
    expect(incompleteLine("de", ["FLOW-SCHEDULE-NO-SA"])).toContain("passende Identität");
  });

  it("names the account the run needs as the reason it is not saved, not that it is incomplete", async () => {
    const server = new StandIn("anna");
    // Without a scratch copy on the server: the change stays in this window only.
    server.keepScratch = async () => false;
    storedIn(server);
    server.refuse = { kind: "refused", status: 422, problem: "Die Definition ist ungültig.", issues: 1, codes: ["FLOW-SCHEDULE-NO-SA"] };
    render(<EditWorkflowPage lang="de" csrf="c" api={server} workflow="leave" />);
    await drop("Schritt nach Werte setzen einfügen", "approval@1");
    expect(
      await screen.findByText(
        "Noch nicht gespeichert: Der Ablauf braucht noch die passende Identität, etwa ein Dienstkonto. Sie stellen sie unter „Weitere Einstellungen › Identität“ ein.",
        undefined,
        { timeout: 4000 },
      ),
    ).toBeTruthy();
    expect(screen.queryByText(/unvollständig/)).toBeNull();
  });

  // flow-api's draft check as far as the shape goes: a step list has at least one step.
  function ifElseServer(): StandIn {
    const empty = (node: unknown): boolean =>
      Array.isArray(node) ? node.length === 0 || node.some(empty) : node !== null && typeof node === "object" && Object.values(node).some(empty);
    const server = new StandIn("anna");
    server.catalogue = async () => [...CATALOGUE, entry("switch@1", "action", "Verzweigung"), entry("end@1", "action", "Ende")];
    const save = server.save;
    server.save = async (workflow, definition, revision) => {
      server.refuse = empty((definition.spec as { steps: unknown }).steps)
        ? { kind: "refused", status: 422, problem: "Die Definition ist ungültig.", issues: 1 }
        : null;
      return save(workflow, definition, revision);
    };
    const branch = { id: "check", type: "switch@1", cases: [{ when: "${trigger.data.ok}", steps: [{ id: "set", type: "set@1" }] }] };
    server.versions.set("leave", [{ revision: "4", document: { ...STORED, spec: { ...(STORED.spec as object), steps: [branch] } } }]);
    return server;
  }

  it("stores an if/else without its empty \"Sonst\"", async () => {
    const server = ifElseServer();
    // The submission asks flow-api about the stored form of the draft too.
    const previews: string[] = [];
    const review: SubmitApi = {
      preview: async (definition) => {
        previews.push(definition);
        return null;
      },
      submit: async () => ({ kind: "refused", status: 500, problem: "" }) as never,
      latest: async () => null,
      stored: async () => null,
    };
    render(<EditWorkflowPage lang="de" csrf="c" api={server} review={review} workflow="leave" />);
    // The stored if/else has no "Sonst"; the editor shows it, empty.
    expect(await screen.findByText("Sonst: weiter")).toBeTruthy();
    // A stored draft opens as saved.
    expect(screen.getAllByRole("status").some((s) => s.textContent === "Gespeichert")).toBe(true);

    await drop("Schritt nach Verzweigung einfügen", "mail/send@1");
    await savedOnce(server, 1);
    const stored = server.versions.get("leave")?.at(-1)?.document.spec as { steps: Record<string, unknown>[] };
    expect(stored.steps.map((s) => s.type)).toEqual(["switch@1", "mail/send@1"]);
    expect(stored.steps[0]).not.toHaveProperty("default");
    await waitFor(() => expect(previews.length).toBeGreaterThan(0));
    for (const definition of previews) {
      expect(JSON.stringify((JSON.parse(definition) as { spec: unknown }).spec)).not.toContain('"default":[]');
    }
  });

  it("says a fresh branch is not saved yet", async () => {
    const server = ifElseServer();
    render(<EditWorkflowPage lang="de" csrf="c" api={server} workflow="leave" />);
    expect(await screen.findByText("Sonst: weiter")).toBeTruthy();
    // A fresh branch has a case without a step: flow-api refuses it, and the page says so.
    await drop("Schritt nach Verzweigung einfügen", "switch@1");
    expect(await screen.findByText(/^Noch nicht gespeichert: Der Ablauf ist noch unvollständig/, undefined, { timeout: 4000 })).toBeTruthy();
    expect(server.versions.get("leave")).toHaveLength(1);
  });

  it("says when the workflow is not there", async () => {
    render(<EditWorkflowPage lang="de" csrf="c" api={new StandIn("anna")} workflow="gone" />);
    expect(await screen.findByText("Diesen Ablauf gibt es nicht, oder Sie dürfen ihn nicht sehen.")).toBeTruthy();
  });
});

describe("title of the page", () => {
  it("turns „Neuer Ablauf“ into „Ablauf bearbeiten“ in the tab and the heading of the frame", () => {
    document.title = "Neuer Ablauf · Flow";
    const heading = document.createElement("h1");
    heading.textContent = "Neuer Ablauf";
    document.body.append(heading);
    retitle("Neuer Ablauf", "Ablauf bearbeiten");
    expect(document.title).toBe("Ablauf bearbeiten · Flow");
    expect(heading.textContent).toBe("Ablauf bearbeiten");
    heading.remove();
  });
});

describe("draft API", () => {
  function recording(status: number, body: unknown) {
    const calls: [string, RequestInit][] = [];
    const fetcher = async (input: string, init?: RequestInit): Promise<Response> => {
      calls.push([input, init ?? {}]);
      return new Response(JSON.stringify(body), { status });
    };
    return { calls, api: draftApi(fetcher) };
  }

  it("saves under If-Match, or If-None-Match for a new workflow, with the session token", async () => {
    const { calls, api } = recording(200, { revision: "8", saved_at: "2026-11-23T09:00:00Z" });
    expect(await api.save("leave", STORED, "7", "tok", "de")).toEqual({ kind: "saved", revision: "8", at: "2026-11-23T09:00:00Z" });
    await api.save("leave", STORED, "", "tok", "de");
    const [first, second] = calls;
    expect(first?.[0]).toBe("/api/v1/workflows/leave/draft");
    const headers = first?.[1].headers as Record<string, string>;
    expect([first?.[1].method, headers["If-Match"], headers["X-Flow-CSRF"]]).toEqual(["PUT", '"7"', "tok"]);
    expect(headers["Idempotency-Key"]).toMatch(/^[0-9a-f-]{36}$/);
    expect(JSON.parse(JSON.parse(String(first?.[1].body)).definition)).toEqual(STORED);
    const fresh = second?.[1].headers as Record<string, string>;
    expect([fresh["If-None-Match"], fresh["If-Match"]]).toEqual(["*", undefined]);
  });

  it("asks for the connections of the workflow's folder and keeps only plain names (FLO-12-A1)", async () => {
    const { calls, api } = recording(200, { folder: "/sales", connections: [{ name: "crm-read", provider: "crm" }, { name: "Bad Name" }, { name: 3 }] });
    expect(await api.connections?.("/sales/leads")).toEqual([{ name: "crm-read", provider: "crm" }]);
    expect(calls[0]?.[0]).toBe("/api/v1/editor/connections?folder=%2Fsales%2Fleads");
    expect(workflowFolder(STORED)).toBe("/hr");
    expect(workflowFolder({ metadata: { folder: "../x" } })).toBeNull();
    const refused = recording(403, { code: "FLOW-ACCESS-DENIED" });
    expect(await refused.api.connections?.("/sales")).toEqual([]);
  });

  it("asks flow-api about the assignees of the draft and keeps only findings it understands (FLO-30)", async () => {
    const issues = [
      { code: "FLOW-APPROVAL-ASSIGNEE-UNKNOWN", step: "approve", field: "assignees", severity: "error", values: { step: "Freigabe", kind: "role", name: "einkauf" } },
      { code: "FLOW-APPROVAL-GROUP-UNCHECKED", step: "approve", field: "assignees", severity: "warning", values: { step: "Freigabe", kind: "group", name: "/sales/clerk" } },
      { code: "FLOW-APPROVAL-ROLE-UNCHECKED", step: "approve", field: "assignees", severity: "warning", values: { step: "Freigabe", kind: "role", name: "flow-reviewer" } },
      { code: "FLOW-OTHER", step: "approve", field: "assignees", severity: "error", values: {} },
      { code: "FLOW-APPROVAL-ASSIGNEE-UNKNOWN", step: 7, field: "assignees", severity: "error", values: {} },
    ];
    const { calls, api } = recording(200, { issues });
    expect(await api.assignees?.(STORED, "tok", "de")).toEqual([
      { code: "FLOW-APPROVAL-ASSIGNEE-UNKNOWN", step: "approve", field: "assignees", values: { step: "Freigabe", kind: "Rolle", name: "einkauf" } },
      { code: "FLOW-APPROVAL-GROUP-UNCHECKED", step: "approve", field: "assignees", values: { step: "Freigabe", kind: "Gruppe", name: "/sales/clerk" } , warning: true },
      { code: "FLOW-APPROVAL-ROLE-UNCHECKED", step: "approve", field: "assignees", values: { step: "Freigabe", kind: "Rolle", name: "flow-reviewer" } , warning: true },
    ]);
    expect(calls[0]?.[0]).toBe("/api/v1/workflows/assignees");
    expect((calls[0]?.[1].headers as Record<string, string>)["X-Flow-CSRF"]).toBe("tok");
    const refused = recording(403, { code: "FLOW-ACCESS-DENIED" });
    expect(await refused.api.assignees?.(STORED, "tok", "de")).toEqual([]);
  });

  it("builds addresses from workflow names only", async () => {
    const { api } = recording(200, {});
    await expect(api.read("../admin")).rejects.toThrow();
    expect(() => api.release("a/b", "tok")).toThrow();
  });

  it("ends the lock with a request that outlives the page", () => {
    const { calls, api } = recording(200, { released: true });
    api.release("leave", "tok");
    expect(calls[0]?.[0]).toBe("/api/v1/workflows/leave/edit-lock/release");
    expect(calls[0]?.[1].keepalive).toBe(true);
  });

  it("reads conflict, lock and refusal from the problem", () => {
    expect(savedOf({ status: 412, body: { code: "FLOW-DRAFT-CONFLICT", by: "Ben", revision: "9" } })).toEqual({
      kind: "conflict",
      by: "Ben",
      revision: "9",
    });
    expect(savedOf({ status: 409, body: { code: "FLOW-DRAFT-LOCKED", holder: "Anna" } })).toEqual({ kind: "locked", holder: "Anna" });
    expect(savedOf({ status: 403, body: { code: "FLOW-ACCESS-NO-USE-RIGHT", title: "Kein Recht." } })).toEqual({
      kind: "refused",
      status: 403,
      problem: "Kein Recht.",
      issues: 0,
      codes: [],
    });
    expect(savedOf({ status: 200, body: { revision: "x" } }).kind).toBe("refused");
    // The codes of the findings, once each and only well-formed ones.
    const issues = [{ code: "FLOW-SCHEDULE-NO-SA" }, { code: "FLOW-SCHEDULE-NO-SA" }, { code: "<b>" }, "x", { code: "FLOW-IDENTITY-SECTION-TOO-LONG" }];
    expect(savedOf({ status: 422, body: { title: "Ungültig.", issues } })).toMatchObject({ issues: 5, codes: ["FLOW-SCHEDULE-NO-SA", "FLOW-IDENTITY-SECTION-TOO-LONG"] });
  });

  it("reads the lock of another person when taking it is refused", async () => {
    const { api } = recording(409, { code: "FLOW-DRAFT-LOCKED", holder: "Anna" });
    expect(await api.lock("leave", "tok")).toEqual({ holder: "Anna", mine: false });
  });
});
