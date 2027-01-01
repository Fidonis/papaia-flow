import { act, waitFor, within, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { Library, type FolderOps } from "../src/Library";
import type { Folder, FolderList } from "../src/folderApi";
import { CHECK_FOLDER, endOfDay, query, readLibrary, share, withoutCheckFolder, type Filter, type Listing } from "../src/libraryApi";

afterEach(cleanup);

const LISTING: Listing = {
  workflows: [
    {
      workflow: "x",
      title: "Auftrag X",
      description: "",
      status: "active",
      triggers: ["manual@1"],
      last_run: null,
      owner: "P-anna",
      folder: "/a",
    },
  ],
  folders: ["/a", "/b"],
};

// What flow-api answers an administrator who asked for the check folder
// (include_check=true); the console never asks and never shows it (FLO-20-A3).
const WITH_CHECK: Listing = {
  workflows: [
    ...LISTING.workflows,
    { ...LISTING.workflows[0]!, workflow: "smoke-example", title: "Auftrag Prüfung", folder: "/pruefordner" },
    { ...LISTING.workflows[0]!, workflow: "smoke-deep", title: "Auftrag tief", folder: "/pruefordner/x" },
  ],
  folders: ["/a", "/b", "/pruefordner", "/pruefordner/x"],
};

function answer(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

describe("the symbol of a workflow in the library", () => {
  it("draws the stored symbol before the title, and the default for an unknown one", async () => {
    const shown: Listing = {
      workflows: [
        { ...LISTING.workflows[0]!, workflow: "a", title: "Mit Symbol", icon: "calendar" },
        { ...LISTING.workflows[0]!, workflow: "b", title: "Unbekannt", icon: "rocket" },
      ],
      folders: ["/a"],
    };
    render(<Library lang="de" csrf="c" read={async () => shown} figuresOf={async () => new Map()} />);
    const link = await screen.findByRole("link", { name: /Mit Symbol/ });
    expect(link.querySelector("[data-pk-symbol]")?.getAttribute("data-pk-symbol")).toBe("calendar");
    const other = screen.getByRole("link", { name: /Unbekannt/ });
    expect(other.querySelector("[data-pk-symbol]")?.getAttribute("data-pk-symbol")).toBe("flow");
  });
});

describe("sorting and the run columns (study, 10 of 100)", () => {
  const two: Listing = {
    workflows: [
      { ...LISTING.workflows[0]!, workflow: "a", title: "Beta", owner: "Zoe" },
      { ...LISTING.workflows[0]!, workflow: "b", title: "alpha", owner: "Anna" },
      { ...LISTING.workflows[0]!, workflow: "c", title: "Gamma", owner: "Mia" },
    ],
    folders: [],
  };
  const figures = new Map([
    ["a", { runs: 12, failureRate: 0.25 }],
    ["b", { runs: 40, failureRate: null }],
  ]);

  it("sorts by a header, again the other way, and keeps rows without a value last", async () => {
    render(<Library lang="de" csrf="c" read={async () => two} figuresOf={async () => figures} />);
    await screen.findByText("Beta");
    const titles = () => screen.getAllByRole("link", { name: /bearbeiten$/ }).map((a) => a.textContent);
    await waitFor(() => expect(screen.getAllByRole("cell", { name: "12" })).toHaveLength(1));
    expect(screen.getByRole("cell", { name: "25 %" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Nach Titel sortieren" }));
    expect(titles()).toEqual(["alpha", "Beta", "Gamma"]);
    expect(screen.getByRole("button", { name: "Nach Titel sortieren" }).closest("th")?.getAttribute("aria-sort")).toBe("ascending");
    fireEvent.click(screen.getByRole("button", { name: "Nach Titel sortieren" }));
    expect(titles()).toEqual(["Gamma", "Beta", "alpha"]);
    // A number sorts the largest first; a workflow without runs comes last.
    fireEvent.click(screen.getByRole("button", { name: "Nach Läufe (30 Tage) sortieren" }));
    expect(titles()).toEqual(["alpha", "Beta", "Gamma"]);
    fireEvent.click(screen.getByRole("button", { name: "Nach Fehlerquote sortieren" }));
    expect(titles()).toEqual(["Beta", "alpha", "Gamma"]);
  });

  it("names the owner by the name flow-api gives, not by the id", async () => {
    const named: Listing = {
      workflows: [{ ...LISTING.workflows[0]!, workflow: "a", title: "Beta", owner: "4f1c2d3e-0000-4000-8000-000000000001", owner_name: "Anna Huber" }],
      folders: [],
    };
    render(<Library lang="de" csrf="c" read={async () => named} figuresOf={async () => figures} />);
    expect(await screen.findByRole("cell", { name: "Anna Huber" })).toBeTruthy();
    expect(screen.queryByText("4f1c2d3e-0000-4000-8000-000000000001")).toBeNull();
  });

  it("says „Unbekannte Person“ for an owner the directory names nobody, never the id", async () => {
    const nameless: Listing = {
      workflows: [{ ...LISTING.workflows[0]!, workflow: "a", title: "Beta", owner: "4f1c2d3e-0000-4000-8000-000000000001", owner_name: "" }],
      folders: [],
    };
    render(<Library lang="de" csrf="c" read={async () => nameless} figuresOf={async () => figures} />);
    const cell = await screen.findByRole("cell", { name: "Unbekannte Person" });
    expect(cell.querySelector("[title]")?.getAttribute("title")).toBe("Kennung beginnt mit 4f1c2d3e");
    expect(screen.queryByText(/4f1c2d3e-0000/)).toBeNull();
  });
});

describe("library client", () => {
  it("leaves empty filters out of the query", () => {
    expect(query({ q: "", status: "", trigger: "", folder: "" })).toBe("");
    expect(query({ q: "Rechnung prüfen", status: "active", trigger: "", folder: "/a" })).toBe(
      "?q=Rechnung+pr%C3%BCfen&status=active&folder=%2Fa",
    );
  });

  it("reads the library with the session cookie and survives an outage", async () => {
    const fetcher = vi.fn(async () => answer(200, LISTING));
    const empty: Filter = { q: "", status: "", trigger: "", folder: "" };
    expect(await readLibrary(empty, fetcher)).toEqual(LISTING);
    expect(fetcher).toHaveBeenCalledWith("/api/v1/library", expect.objectContaining({ credentials: "same-origin" }));
    expect(await readLibrary(empty, async () => answer(502, {}))).toBeNull();
    expect(await readLibrary(empty, async () => Promise.reject(new Error("down")))).toBeNull();
  });

  it("shares with the synchronizer token and a fresh key, and reports the refusal text", async () => {
    const fetcher = vi.fn(async () =>
      answer(403, { code: "FLOW-ACCESS-SHARE-BEYOND-OWN", title: "Sie können kein Recht vergeben, das Sie selbst nicht haben." }),
    );
    const outcome = await share({ workflow: "x", kind: "person", subject: " P-cem ", level: "review", until: null }, "c-1", fetcher);
    expect(outcome).toEqual({
      ok: false,
      code: "FLOW-ACCESS-SHARE-BEYOND-OWN",
      text: "Sie können kein Recht vergeben, das Sie selbst nicht haben.",
    });
    const init = (fetcher.mock.calls[0] as unknown as [string, RequestInit])[1];
    const headers = init.headers as Record<string, string>;
    expect(headers["X-Flow-CSRF"]).toBe("c-1");
    expect(headers["Idempotency-Key"]).toMatch(/^[0-9a-f-]{36}$/);
    expect(JSON.parse(init.body as string)).toEqual({ workflow: "x", kind: "person", subject: "P-cem", level: "review" });
    expect(await share({ workflow: "x", kind: "group", subject: "/g", level: "run", until: null }, "c", async () => answer(201, { id: 1 }))).toEqual({ ok: true });
    expect(await share({ workflow: "x", kind: "group", subject: "/g", level: "run", until: null }, "c", async () => answer(201, { id: 1, nobody_known: true }))).toEqual({ ok: true, nobody: true });
  });

  it("leaves the check folder and its workflows out of every listing", async () => {
    expect(CHECK_FOLDER).toBe("/pruefordner");
    expect(withoutCheckFolder(WITH_CHECK)).toEqual(LISTING);
    expect(withoutCheckFolder({ workflows: [], folders: ["/pruefordner-alt"] }).folders).toEqual(["/pruefordner-alt"]);
    const fetcher = vi.fn(async () => answer(200, WITH_CHECK));
    expect(await readLibrary({ q: "", status: "", trigger: "", folder: "/pruefordner" }, fetcher)).toEqual(LISTING);
    const url = (fetcher.mock.calls[0] as unknown as [string])[0];
    expect(url).not.toContain("include_check");
  });

  it("ends a share at the end of the chosen day and refuses other input", () => {
    expect(endOfDay("2026-12-31")).toBe(new Date(2026, 11, 31, 23, 59, 59).toISOString());
    expect(endOfDay("31.12.2026")).toBeNull();
  });
});

describe("Library", () => {
  it("shows the columns of the library and filters by folder", async () => {
    const read = vi.fn(async () => LISTING);
    render(<Library lang="de" csrf="c" read={read} />);
    expect(await screen.findByText("Auftrag X")).toBeTruthy();
    // Each header sorts by its column, as the kit's table pattern does (#66 study).
    for (const column of ["Titel", "Status", "Auslöser", "Letzter Lauf", "Eigentümerin", "Ordner", "Läufe (30 Tage)", "Fehlerquote"]) {
      expect(screen.getByRole("button", { name: `Nach ${column} sortieren` }).closest("th")?.textContent).toBe(column);
    }
    expect(screen.getByRole("cell", { name: "Aktiv" })).toBeTruthy();
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "/b" }));
    });
    expect(read).toHaveBeenLastCalledWith({ q: "", status: "", trigger: "", folder: "/b" });
  });

  it("searches and filters by status and trigger", async () => {
    const read = vi.fn(async () => LISTING);
    render(<Library lang="de" csrf="c" read={read} />);
    await screen.findByText("Auftrag X");
    fireEvent.change(screen.getByLabelText("Suche"), { target: { value: "Auftrag" } });
    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "draft" } });
    fireEvent.change(screen.getByLabelText("Auslöser"), { target: { value: "manual" } });
    await act(async () => {
      fireEvent.submit(screen.getByRole("search"));
    });
    expect(read).toHaveBeenLastCalledWith({ q: "Auftrag", status: "draft", trigger: "manual", folder: "" });
  });

  it("applies a choice at once and the search after a pause", async () => {
    const read = vi.fn(async () => LISTING);
    render(<Library lang="de" csrf="c" read={read} />);
    await screen.findByText("Auftrag X");
    await act(async () => {
      fireEvent.change(screen.getByLabelText("Status"), { target: { value: "active" } });
    });
    expect(read).toHaveBeenLastCalledWith({ q: "", status: "active", trigger: "", folder: "" });
    fireEvent.change(screen.getByLabelText("Suche"), { target: { value: "Rechnung" } });
    await waitFor(() => expect(read).toHaveBeenLastCalledWith({ q: "Rechnung", status: "active", trigger: "", folder: "" }));
  });

  it("shows the check folder in no view, filter or search", async () => {
    const read = vi.fn(async () => WITH_CHECK);
    render(<Library lang="de" csrf="c" read={read} />);
    expect(await screen.findByText("Auftrag X")).toBeTruthy();
    const hidden = () => {
      expect(screen.queryByText("Auftrag Prüfung")).toBeNull();
      expect(screen.queryByText("Auftrag tief")).toBeNull();
      expect(screen.queryByText(/pruefordner/)).toBeNull();
      expect(screen.queryByRole("button", { name: "/pruefordner" })).toBeNull();
    };
    hidden();
    fireEvent.change(screen.getByLabelText("Suche"), { target: { value: "Prüfung" } });
    await act(async () => {
      fireEvent.submit(screen.getByRole("search"));
    });
    hidden();
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "/b" }));
    });
    hidden();
  });

  it("says when nothing is found and when flow-api is not reachable", async () => {
    render(<Library lang="de" csrf="c" read={async () => ({ workflows: [], folders: [] })} />);
    expect(await screen.findByText("Keine Abläufe gefunden.")).toBeTruthy();
    cleanup();
    render(<Library lang="de" csrf="c" read={async () => null} />);
    expect(await screen.findByText("Flow ist gerade nicht erreichbar.")).toBeTruthy();
  });

  it("shares in a dialog with the sentence of the level and shows a refusal", async () => {
    const send = vi.fn(async () => ({ ok: false as const, code: "FLOW-ACCESS-SHARE-BEYOND-OWN", text: "Sie können kein Recht vergeben, das Sie selbst nicht haben." }));
    render(<Library lang="de" csrf="c-9" read={async () => LISTING} send={send} />);
    fireEvent.click(await screen.findByRole("button", { name: "Teilen" }));
    const dialog = screen.getByRole("dialog", { name: "Auftrag X teilen" });
    expect(dialog).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Person oder Gruppe"), { target: { value: "Cem" } });
    fireEvent.change(screen.getByLabelText("Stufe"), { target: { value: "review" } });
    expect(screen.getByText("Cem kann diesen Ablauf prüfen. Rechte in den Zielsystemen bleiben unverändert.")).toBeTruthy();
    await act(async () => {
      fireEvent.click(screen.getAllByRole("button", { name: "Teilen" }).at(-1) as HTMLElement);
    });
    expect(send).toHaveBeenCalledWith({ workflow: "x", kind: "person", subject: "Cem", level: "review", until: null }, "c-9");
    expect(screen.getByRole("alert").textContent).toBe("Sie können kein Recht vergeben, das Sie selbst nicht haben.");
    fireEvent.click(screen.getByRole("button", { name: "Schließen" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("lists who the workflow is shared with by name and ends a share after a question", async () => {
    const rows = [
      { id: 3, kind: "person" as const, subject: "P-cem", level: "review" as const, until: null },
      { id: 4, kind: "group" as const, subject: "/dispo", level: "run" as const, until: "2020-01-31T22:59:59Z" },
    ];
    const shares = {
      list: vi.fn(async () => [...rows]),
      revoke: vi.fn(async () => {
        rows.splice(0, 1);
        return { ok: true as const };
      }),
    };
    const directory = { search: async () => [], names: async (ids: readonly string[]) => (ids.includes("P-cem") ? [{ id: "P-cem", display: "Cem Demir (cem)" }] : []) };
    render(<Library lang="de" csrf="c-5" read={async () => LISTING} shares={shares} directory={directory} />);
    fireEvent.click(await screen.findByRole("button", { name: "Teilen" }));
    const part = within(await screen.findByRole("region", { name: "Geteilt mit" }));
    expect(await part.findByText(/Cem Demir \(cem\): Prüfen/)).toBeTruthy();
    expect(part.getByText(/\/dispo: Ausführen, abgelaufen am/)).toBeTruthy();
    expect(shares.list).toHaveBeenCalledWith("x");
    fireEvent.click(part.getByRole("button", { name: "Teilen mit Cem Demir (cem) beenden" }));
    expect(shares.revoke).not.toHaveBeenCalled();
    await act(async () => {
      fireEvent.click(part.getByRole("button", { name: "Wirklich beenden" }));
    });
    expect(shares.revoke).toHaveBeenCalledWith(3, "c-5");
    expect(screen.getByText("Mit Cem Demir (cem) ist der Ablauf nicht mehr geteilt.")).toBeTruthy();
    expect(part.queryByText(/Cem Demir/)).toBeNull();
  });

  it("takes back the confirmation of a share once a share is ended", async () => {
    const rows = [{ id: 3, kind: "group" as const, subject: "/dispo", level: "run" as const, until: null }];
    const shares = { list: vi.fn(async () => [...rows]), revoke: vi.fn(async () => ({ ok: true as const })) };
    render(<Library lang="de" csrf="c" read={async () => LISTING} send={async () => ({ ok: true as const })} shares={shares} />);
    fireEvent.click(await screen.findByRole("button", { name: "Teilen" }));
    fireEvent.change(screen.getByLabelText("Person oder Gruppe"), { target: { value: "P-cem" } });
    await act(async () => {
      fireEvent.click(screen.getAllByRole("button", { name: "Teilen" }).at(-1) as HTMLElement);
    });
    expect(screen.getByText("Geteilt.")).toBeTruthy();
    const part = within(await screen.findByRole("region", { name: "Geteilt mit" }));
    fireEvent.click(part.getByRole("button", { name: "Teilen mit /dispo beenden" }));
    await act(async () => {
      fireEvent.click(part.getByRole("button", { name: "Wirklich beenden" }));
    });
    expect(screen.queryByText("Geteilt.")).toBeNull();
    expect(screen.getByText("Mit /dispo ist der Ablauf nicht mehr geteilt.")).toBeTruthy();
  });

  it("confirms a share", async () => {
    render(<Library lang="en" csrf="c" read={async () => LISTING} send={async () => ({ ok: true as const })} />);
    fireEvent.click(await screen.findByRole("button", { name: "Share" }));
    fireEvent.change(screen.getByLabelText("Person or group"), { target: { value: "/sales" } });
    fireEvent.change(screen.getByLabelText("Valid until"), { target: { value: "2026-12-31" } });
    await act(async () => {
      fireEvent.click(screen.getAllByRole("button", { name: "Share" }).at(-1) as HTMLElement);
    });
    expect(screen.getByRole("status").textContent).toBe("Shared.");
  });

  it("says when nobody is known in the group it shared with", async () => {
    render(<Library lang="en" csrf="c" read={async () => LISTING} send={async () => ({ ok: true as const, nobody: true as const })} />);
    fireEvent.click(await screen.findByRole("button", { name: "Share" }));
    fireEvent.change(screen.getByLabelText("Person or group"), { target: { value: "/sales" } });
    await act(async () => {
      fireEvent.click(screen.getAllByRole("button", { name: "Share" }).at(-1) as HTMLElement);
    });
    expect(screen.getByText(/Flow knows nobody in this group yet/)).toBeTruthy();
  });
});

describe("App", () => {
  it("shows the library on /workflows", async () => {
    const original = globalThis.fetch;
    globalThis.fetch = vi.fn(async () => answer(200, LISTING)) as typeof fetch;
    try {
      render(<App lang="de" path="/workflows" read={async () => ({ kind: "signed-in", name: "Anna", roles: [], csrf: "c" })} />);
      expect(await screen.findByText("Auftrag X")).toBeTruthy();
    } finally {
      globalThis.fetch = original;
    }
  });
});

describe("tags and kept workflows (#63)", () => {
  const TAGGED: Listing = {
    workflows: [
      { ...LISTING.workflows[0]!, workflow: "a", title: "Auftrag A", tags: ["Finanzen"] },
      { ...LISTING.workflows[0]!, workflow: "b", title: "Auftrag B", tags: [] },
    ],
    folders: ["/a"],
  };
  afterEach(() => window.localStorage.clear());

  it("filters by a tag of a workflow and clears the filter again", async () => {
    const read = vi.fn(async () => TAGGED);
    render(<Library lang="de" csrf="c" read={read} />);
    fireEvent.click((await screen.findAllByRole("button", { name: "Abläufe mit Schlagwort Finanzen zeigen" }))[0]!);
    await waitFor(() => expect(read).toHaveBeenLastCalledWith(expect.objectContaining({ tag: "Finanzen" })));
    expect(query({ q: "", status: "", trigger: "", folder: "", tag: "Finanzen" })).toBe("?tag=Finanzen");
    fireEvent.click(screen.getByRole("button", { name: "Schlagwort-Filter aufheben" }));
    await waitFor(() => expect(read).toHaveBeenLastCalledWith(expect.objectContaining({ tag: "" })));
  });

  it("keeps a workflow in this browser, lists it first and shows only kept ones on request", async () => {
    render(<Library lang="de" csrf="c" read={async () => TAGGED} />);
    const keep = (await screen.findAllByRole("button", { name: "Auftrag B merken" }))[0]!;
    fireEvent.click(keep);
    expect(keep.getAttribute("aria-pressed")).toBe("true");
    expect(JSON.parse(window.localStorage.getItem("flow-favourites") ?? "[]")).toEqual(["b"]);
    // The link to the requests for workflows stands above the list.
    const titles = () =>
      screen
        .getAllByRole("link")
        .filter((l) => l.getAttribute("href") !== "/workflows/requests")
        .map((l) => l.textContent);
    expect(titles()[0]).toBe("Auftrag B");
    fireEvent.click(screen.getByLabelText("Nur gemerkte"));
    expect(titles()).toEqual(["Auftrag B"]);
  });
});

describe("bundles in the library (#63)", () => {
  it("downloads the signed bundle of a workflow from its menu", async () => {
    const take = vi.fn(async () => new Blob(["{}"]));
    const keep = vi.fn();
    render(<Library lang="de" csrf="c" read={async () => LISTING} bundles={{ take, bring: vi.fn(), keep }} />);
    fireEvent.click((await screen.findAllByRole("button", { name: "Als Paket herunterladen" }))[0]!);
    await waitFor(() => expect(keep).toHaveBeenCalledWith("x", expect.any(Blob)));
    expect(take).toHaveBeenCalledWith("x");
  });

  it("keeps an active workflow as a template and says why it was refused (ADR 0189)", async () => {
    const keepTemplate = vi
      .fn()
      .mockResolvedValueOnce({ ok: false, code: "FLOW-BUNDLE-PERSONS", problem: "" })
      .mockResolvedValueOnce({ ok: true, code: "", problem: "" });
    render(<Library lang="de" csrf="c" read={async () => LISTING} keepTemplate={keepTemplate} />);
    fireEvent.click((await screen.findAllByRole("button", { name: "Als Vorlage speichern" }))[0]!);
    const dialog = within(screen.getByRole("dialog"));
    fireEvent.change(dialog.getByLabelText("Beschreibung (optional)"), { target: { value: "Für alle" } });
    fireEvent.click(dialog.getByRole("button", { name: "Als Vorlage speichern" }));
    expect(await dialog.findByText(/nennt Personen direkt/)).toBeTruthy();
    fireEvent.click(dialog.getByRole("button", { name: "Als Vorlage speichern" }));
    expect(await screen.findByText(/Die Vorlage ist gespeichert/)).toBeTruthy();
    expect(keepTemplate).toHaveBeenLastCalledWith("x", { title: LISTING.workflows[0]!.title, description: "Für alle" }, "c", "de");
  });

  it("imports a bundle file as drafts and names an unknown signer in plain words", async () => {
    const bring = vi
      .fn()
      .mockResolvedValueOnce({ kind: "refused", code: "FLOW-BUNDLE-UNKNOWN-SIGNER" })
      .mockResolvedValueOnce({ kind: "ok", workflow: "x", version: "1.0", ready: false, drafts: ["x-copy"], untrusted: false });
    render(<Library lang="de" csrf="c" read={async () => LISTING} bundles={{ take: vi.fn(), bring, keep: vi.fn() }} />);
    fireEvent.click(await screen.findByRole("button", { name: "Paket importieren" }));
    const file = new File(['{"format": 2}'], "x.bundle.json", { type: "application/json" });
    fireEvent.change(screen.getByLabelText("Paketdatei"), { target: { files: [file] } });
    fireEvent.click(screen.getByRole("button", { name: "Importieren" }));
    expect(await screen.findByText(/nicht von einer vertrauten Stelle signiert/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Importieren" }));
    expect(await screen.findByText(/Es fehlt noch etwas/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "x-copy" }).getAttribute("href")).toBe("/workflows/x-copy/edit");
    expect(bring).toHaveBeenLastCalledWith('{"format": 2}', "c");
  });
});

// -- folders: the tree, its menu and moving and copying a workflow (ADR 0210) ----

describe("folders in the library", () => {
  const folder = (path: string, extra: Partial<Folder> = {}): Folder => ({ path, title: null, parent: "/", depth: path.split("/").length - 1, may_create: true, may_manage: false, private: false, ...extra });
  const TREE: FolderList = {
    folders: [folder("/a", { title: "Abteilung A", may_manage: true }), folder("/b"), folder("/b/leer", { title: "Leer" })],
    default_folder: null,
    may_create_top: true,
  };
  const tree = async () => TREE;
  const ops = (): FolderOps => ({
    create: vi.fn(async () => ({ ok: true as const })),
    rename: vi.fn(async () => ({ ok: true as const })),
    move: vi.fn(async () => ({ ok: true as const })),
    copy: vi.fn(async () => ({ ok: true as const })),
  });

  it("shows every folder the person sees, empty ones too, by display name", async () => {
    const read = vi.fn(async () => LISTING);
    render(<Library lang="de" csrf="c" read={read} folders={tree} />);
    const nav = within(await screen.findByRole("navigation", { name: "Ordner" }));
    expect(await nav.findByRole("button", { name: "Abteilung A" })).toBeTruthy();
    expect(nav.getByRole("button", { name: "Leer" }).getAttribute("title")).toBe("/b/leer");
    await act(async () => {
      fireEvent.click(nav.getByRole("button", { name: "Leer" }));
    });
    expect(read).toHaveBeenLastCalledWith({ q: "", status: "", trigger: "", folder: "/b/leer" });
    // A new workflow starts in the folder shown.
    expect(nav.getByRole("link", { name: "Neuer Ablauf in diesem Ordner" }).getAttribute("href")).toBe("/workflows/new?folder=%2Fb%2Fleer");
    // Only the owner of a folder gets its menu.
    expect(nav.getByLabelText("Ordner „Abteilung A“: weitere Aktionen")).toBeTruthy();
    expect(nav.queryByLabelText("Ordner „B“: weitere Aktionen")).toBeNull();
  });

  it("opens who has which role from the menu of a folder the person owns", async () => {
    const list = vi.fn(async () => [{ id: 1, kind: "group" as const, subject: "/dispo", role: "runner" as const }]);
    const accessOps = vi.fn(() => ({ list, add: vi.fn(), revoke: vi.fn() }));
    render(<Library lang="de" csrf="c-9" read={async () => LISTING} folders={tree} accessOps={accessOps} />);
    fireEvent.click(await screen.findByRole("button", { name: "Zugriff …" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Zugriff auf den Ordner „Abteilung A“" }));
    expect(await dialog.findByRole("row", { name: /\/dispo/ })).toBeTruthy();
    expect(accessOps).toHaveBeenCalledWith("c-9");
    expect(list).toHaveBeenCalledWith("/a");
  });

  it("renames the display name only and creates a subfolder with a name", async () => {
    const folderOps = ops();
    const folders = vi.fn(tree);
    render(<Library lang="de" csrf="c-2" read={async () => LISTING} folders={folders} folderOps={folderOps} />);
    fireEvent.click(await screen.findByRole("button", { name: "Umbenennen …" }));
    const rename = within(screen.getByRole("dialog", { name: "Ordner „Abteilung A“ umbenennen" }));
    expect(rename.getByText(/Der Pfad \/a, die Rechte, die Freigaben und der Verlauf bleiben unverändert/)).toBeTruthy();
    fireEvent.change(rename.getByLabelText("Name"), { target: { value: "Einkauf" } });
    await act(async () => {
      fireEvent.click(rename.getByRole("button", { name: "Namen speichern" }));
    });
    expect(folderOps.rename).toHaveBeenCalledWith("/a", "Einkauf", "c-2");
    expect(screen.getByText("Der Name des Ordners ist geändert.")).toBeTruthy();
    expect(folders).toHaveBeenCalledTimes(2);

    fireEvent.click(screen.getByRole("button", { name: "Neuer Unterordner …" }));
    const create = within(screen.getByRole("dialog", { name: "Neuer Unterordner …" }));
    fireEvent.change(create.getByLabelText("Name"), { target: { value: "Bestellungen EU" } });
    expect((create.getByLabelText("Kurzname im Pfad") as HTMLInputElement).value).toBe("bestellungen-eu");
    await act(async () => {
      fireEvent.click(create.getByRole("button", { name: "Ordner anlegen" }));
    });
    expect(folderOps.create).toHaveBeenCalledWith("/a/bestellungen-eu", "c-2");
    expect(folderOps.rename).toHaveBeenLastCalledWith("/a/bestellungen-eu", "Bestellungen EU", "c-2");
    expect(screen.getByText("Der Ordner /a/bestellungen-eu ist angelegt.")).toBeTruthy();
  });

  it("moves an active workflow as a draft and says that the active version stays", async () => {
    const folderOps = ops();
    const read = vi.fn(async () => ({ ...LISTING, workflows: [{ ...LISTING.workflows[0]!, may_edit: true, has_active: true }] }));
    render(<Library lang="de" csrf="c-3" read={read} folders={tree} targets={tree} folderOps={folderOps} />);
    fireEvent.click(await screen.findByRole("button", { name: "In Ordner verschieben …" }));
    const dialog = within(screen.getByRole("dialog", { name: "„Auftrag X“ in einen anderen Ordner verschieben" }));
    expect(dialog.getByText(/Die aktive Version läuft im bisherigen Ordner weiter, bis die verschobene Version freigegeben ist/)).toBeTruthy();
    const select = (await dialog.findByLabelText("Ordner")) as HTMLSelectElement;
    // Not into the folder it is in.
    expect([...select.options].map((o) => o.value)).not.toContain("/a");
    fireEvent.change(select, { target: { value: "/b/leer" } });
    await act(async () => {
      fireEvent.click(dialog.getByRole("button", { name: "Verschieben" }));
    });
    expect(folderOps.move).toHaveBeenCalledWith("x", "/b/leer", "c-3");
    expect(screen.getByText(/Als Entwurf in „Leer“ gespeichert/)).toBeTruthy();
  });

  it("says that the active version runs on also while a newer one is in review", async () => {
    // The status reads in_review, yet a version runs: has_active decides the note.
    const row = { ...LISTING.workflows[0]!, status: "in_review" as const, may_edit: true, has_active: true };
    render(<Library lang="de" csrf="c" read={async () => ({ ...LISTING, workflows: [row] })} folders={tree} targets={tree} />);
    fireEvent.click(await screen.findByRole("button", { name: "In Ordner verschieben …" }));
    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByText(/Die aktive Version läuft im bisherigen Ordner weiter/)).toBeTruthy();
    expect(dialog.getByText(/wartet gerade auf ihre Prüfung/)).toBeTruthy();
    cleanup();

    // A draft that never ran: neither note.
    const draft = { ...LISTING.workflows[0]!, status: "draft" as const, may_edit: true, has_active: false };
    render(<Library lang="de" csrf="c" read={async () => ({ ...LISTING, workflows: [draft] })} folders={tree} targets={tree} />);
    fireEvent.click(await screen.findByRole("button", { name: "In Ordner verschieben …" }));
    const plain = within(screen.getByRole("dialog"));
    expect(plain.getByText(/wird als Entwurf im neuen Ordner gespeichert/)).toBeTruthy();
    expect(plain.queryByText(/Die aktive Version läuft/)).toBeNull();
    expect(plain.queryByText(/wartet gerade auf ihre Prüfung/)).toBeNull();
  });

  it("keeps a new folder whose name could not be set and says so", async () => {
    const folderOps = { ...ops(), rename: vi.fn(async () => ({ ok: false as const, code: "FLOW-X", text: "kaputt" })) };
    render(<Library lang="de" csrf="c" read={async () => LISTING} folders={tree} folderOps={folderOps} />);
    fireEvent.click(await screen.findByRole("button", { name: "Neuer Ordner …" }));
    const create = within(screen.getByRole("dialog"));
    fireEvent.change(create.getByLabelText("Name"), { target: { value: "Einkauf" } });
    await act(async () => {
      fireEvent.click(create.getByRole("button", { name: "Ordner anlegen" }));
    });
    expect(folderOps.create).toHaveBeenCalledWith("/einkauf", "c");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByText(/Der Ordner \/einkauf ist angelegt, sein Name konnte aber nicht gesetzt werden/)).toBeTruthy();
  });

  it("copies into a folder and opens the copy; without the own right both stay disabled", async () => {
    const folderOps = ops();
    const go = vi.fn();
    render(<Library lang="de" csrf="c-4" read={async () => LISTING} folders={tree} targets={tree} folderOps={folderOps} go={go} />);
    fireEvent.click(await screen.findByRole("button", { name: "Kopieren …" }));
    const dialog = within(screen.getByRole("dialog", { name: "„Auftrag X“ kopieren" }));
    expect((dialog.getByLabelText("Kurzname") as HTMLInputElement).value).toBe("x-kopie");
    // The copy starts in the folder of the workflow.
    await waitFor(() => expect((dialog.getByLabelText("Ordner") as HTMLSelectElement).value).toBe("/a"));
    await act(async () => {
      fireEvent.click(dialog.getByRole("button", { name: "Kopie anlegen" }));
    });
    expect(folderOps.copy).toHaveBeenCalledWith("x", "x-kopie", "/a", "c-4");
    expect(go).toHaveBeenCalledWith("/workflows/x-kopie/edit");
    cleanup();

    const denied = { ...LISTING, workflows: [{ ...LISTING.workflows[0]!, may_edit: false }] };
    render(<Library lang="de" csrf="c" read={async () => denied} folders={tree} folderOps={folderOps} />);
    const move = await screen.findByRole("button", { name: "In Ordner verschieben …" });
    expect(move.getAttribute("aria-disabled")).toBe("true");
    fireEvent.click(move);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("button", { name: "Kopieren …" }).getAttribute("aria-disabled")).toBe("true");
  });
});
