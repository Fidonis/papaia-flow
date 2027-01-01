import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AccessDialog, type AccessOps } from "../src/FolderAccess";
import type { Directory } from "../src/directoryApi";
import { addBinding, addDataOwner, readBindings, readDesignations, reaches, revokeBinding, revokeDesignation, type Binding, type Designation, type Folder } from "../src/folderApi";

afterEach(cleanup);

const FOLDER: Folder = { path: "/fahrdienst", title: "Fahrdienst", parent: "/", depth: 1, may_create: true, may_manage: true, private: false };
const ANNA: Binding = { id: 7, kind: "person", subject: "P-anna", role: "owner" };
const DISPO: Binding = { id: 8, kind: "group", subject: "/dispo", role: "reviewer" };

const DIRECTORY: Directory = {
  search: async (kind) => (kind === "persons" ? [{ id: "P-ben", display: "Ben Beispiel (ben)" }] : [{ id: "/dispo", display: "/dispo" }]),
  names: async (ids) => (ids.includes("P-anna") ? [{ id: "P-anna", display: "Anna Muster (anna)" }] : []),
};

function ops(rows: readonly Binding[] | null = [ANNA, DISPO]): AccessOps & { readonly rows: Binding[] } {
  const kept = [...(rows ?? [])];
  return {
    rows: kept,
    list: vi.fn(async () => (rows === null ? null : [...kept])),
    add: vi.fn(async () => ({ ok: true as const })),
    revoke: vi.fn(async (id: number) => {
      kept.splice(kept.findIndex((b) => b.id === id), 1);
      return { ok: true as const };
    }),
  };
}

describe("who has which role in a folder", () => {
  it("lists the roles by name and in words", async () => {
    render(<AccessDialog lang="de" folder={FOLDER} ops={ops()} close={() => undefined} directory={DIRECTORY} />);
    const dialog = within(await screen.findByRole("dialog", { name: "Zugriff auf den Ordner „Fahrdienst“" }));
    const anna = within(await dialog.findByRole("row", { name: /Anna Muster \(anna\)/ }));
    expect(anna.getByText("Person")).toBeTruthy();
    expect(anna.getByText("Verwalten")).toBeTruthy();
    const dispo = within(dialog.getByRole("row", { name: /\/dispo/ }));
    expect(dispo.getByText("Gruppe")).toBeTruthy();
    expect(dispo.getByText("Prüfen und freigeben")).toBeTruthy();
    // Never the raw role or the id of a person the directory names.
    expect(dialog.queryByText("owner")).toBeNull();
    expect(dialog.queryByText("P-anna")).toBeNull();
  });

  it("gives a person chosen by name a role and says what the role does", async () => {
    const access = ops();
    render(<AccessDialog lang="de" folder={FOLDER} ops={access} close={() => undefined} directory={DIRECTORY} />);
    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByText("Sieht die Abläufe und startet sie.")).toBeTruthy();
    fireEvent.change(dialog.getByLabelText("Rolle"), { target: { value: "reviewer" } });
    expect(dialog.getByText(/Prüft eingereichte Versionen und gibt sie frei/)).toBeTruthy();
    vi.useFakeTimers();
    try {
      fireEvent.change(dialog.getByLabelText("Person"), { target: { value: "Ben" } });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(300);
      });
    } finally {
      vi.useRealTimers();
    }
    fireEvent.change(dialog.getByLabelText("Person"), { target: { value: "Ben Beispiel (ben)" } });
    await act(async () => {
      fireEvent.click(dialog.getByRole("button", { name: "Rolle vergeben" }));
    });
    // The id is sent, not the name.
    expect(access.add).toHaveBeenCalledWith("/fahrdienst", "person", "P-ben", "reviewer");
    expect(dialog.getByText("Die Rolle „Prüfen und freigeben“ ist vergeben. Sie gilt ab der nächsten Anfrage.")).toBeTruthy();
    expect(access.list).toHaveBeenCalledTimes(2);
  });

  it("asks before it takes a role away", async () => {
    const access = ops();
    render(<AccessDialog lang="de" folder={FOLDER} ops={access} close={() => undefined} directory={DIRECTORY} />);
    const dialog = within(await screen.findByRole("dialog"));
    fireEvent.click(await dialog.findByRole("button", { name: "/dispo: Rolle „Prüfen und freigeben“ entziehen" }));
    expect(access.revoke).not.toHaveBeenCalled();
    await act(async () => {
      fireEvent.click(dialog.getByRole("button", { name: "Wirklich entziehen" }));
    });
    expect(access.revoke).toHaveBeenCalledWith(8);
    expect(dialog.getByText("/dispo hat die Rolle „Prüfen und freigeben“ nicht mehr.")).toBeTruthy();
    expect(dialog.queryByRole("row", { name: /\/dispo/ })).toBeNull();
  });

  it("shows what flow-api refuses and names nobody chosen", async () => {
    const access = { ...ops([ANNA]), revoke: vi.fn(async () => ({ ok: false as const, code: "FLOW-API-ACCESS-CHANGE-REFUSED", text: "Der Ordner braucht eine verantwortliche Person." })) };
    render(<AccessDialog lang="de" folder={FOLDER} ops={access} close={() => undefined} directory={DIRECTORY} />);
    const dialog = within(await screen.findByRole("dialog"));
    await act(async () => {
      fireEvent.click(dialog.getByRole("button", { name: "Rolle vergeben" }));
    });
    expect(dialog.getByText("Bitte eine Person oder Gruppe wählen.")).toBeTruthy();
    expect(access.add).not.toHaveBeenCalled();
    fireEvent.click(await dialog.findByRole("button", { name: /Anna Muster.*entziehen/ }));
    await act(async () => {
      fireEvent.click(dialog.getByRole("button", { name: "Wirklich entziehen" }));
    });
    expect(dialog.getByText("Der Ordner braucht eine verantwortliche Person.")).toBeTruthy();
    expect(dialog.getByRole("row", { name: /Anna Muster/ })).toBeTruthy();
  });

  it("words the rule of two owners instead of the general refusal", async () => {
    const access = { ...ops([ANNA]), add: vi.fn(async () => ({ ok: false as const, code: "FLOW-API-ACCESS-CHANGE-REFUSED", text: "Die Änderung wurde abgelehnt.", detail: "shared_folder_needs_two_owners" })) };
    render(<AccessDialog lang="de" folder={FOLDER} ops={access} close={() => undefined} directory={DIRECTORY} />);
    const dialog = within(await screen.findByRole("dialog"));
    fireEvent.change(dialog.getByLabelText("Person"), { target: { value: "P-ben" } });
    await act(async () => {
      fireEvent.click(dialog.getByRole("button", { name: "Rolle vergeben" }));
    });
    expect(dialog.getByText(/braucht zwei Personen mit der Rolle „Verwalten“. Bitte zuerst eine zweite Person/)).toBeTruthy();
    expect(dialog.queryByText("Die Änderung wurde abgelehnt.")).toBeNull();
  });

  it("keeps a word that is no person and says so, and hints at a group nobody is known in", async () => {
    const access = {
      ...ops([ANNA]),
      add: vi.fn(async (_folder: string, kind: string) => (kind === "person" ? { ok: false as const, code: "FLOW-API-PERSON-UNKNOWN", text: "x" } : { ok: true as const, nobody: true as const })),
    };
    render(<AccessDialog lang="de" folder={FOLDER} ops={access} close={() => undefined} directory={DIRECTORY} />);
    const dialog = within(await screen.findByRole("dialog"));
    fireEvent.change(dialog.getByLabelText("Person"), { target: { value: "Sommer" } });
    await act(async () => {
      fireEvent.click(dialog.getByRole("button", { name: "Rolle vergeben" }));
    });
    expect(dialog.getByText(/^Diese Person kennt das Verzeichnis nicht\. Nichts wurde gespeichert\./)).toBeTruthy();
    expect((dialog.getByLabelText("Person") as HTMLInputElement).value).toBe("Sommer");
    fireEvent.change(dialog.getByLabelText("Teilen mit"), { target: { value: "group" } });
    fireEvent.change(dialog.getByLabelText("Gruppe"), { target: { value: "/sommer" } });
    await act(async () => {
      fireEvent.click(dialog.getByRole("button", { name: "Rolle vergeben" }));
    });
    expect(dialog.getByText(/ist vergeben.*In dieser Gruppe kennt das Verzeichnis noch niemanden/)).toBeTruthy();
  });

  it("says so when the roles cannot be read", async () => {
    render(<AccessDialog lang="de" folder={FOLDER} ops={ops(null)} close={() => undefined} directory={DIRECTORY} />);
    expect(await screen.findByText(/Die Rollen dieses Ordners konnten nicht geladen werden/)).toBeTruthy();
  });
});

describe("who answers for the data of a folder", () => {
  const OWN: Designation = { id: 21, kind: "data_owner", person: "P-anna", folder: "/fahrdienst" };
  const ALL: Designation = { id: 22, kind: "dpo", person: "P-dora", folder: "/" };

  function named(rows: readonly Designation[]) {
    const kept = [...rows];
    return {
      list: vi.fn(async () => [...kept]),
      add: vi.fn(async () => ({ ok: true as const })),
      revoke: vi.fn(async (id: number) => {
        kept.splice(kept.findIndex((d) => d.id === id), 1);
        return { ok: true as const };
      }),
    };
  }

  it("names who is named here and above, and ends only a naming of this folder", async () => {
    const own = named([OWN, ALL]);
    render(<AccessDialog lang="de" folder={FOLDER} ops={{ ...ops([]), named: own }} close={() => undefined} directory={DIRECTORY} />);
    const part = within(await screen.findByRole("region", { name: "Verantwortlich für die Daten" }));
    expect(await part.findByText(/Verantwortlich für die Daten: Anna Muster \(anna\)/)).toBeTruthy();
    expect(part.getByText(/Datenschutz: P-dora \(benannt für alle Ordner\)/)).toBeTruthy();
    expect(part.queryByRole("button", { name: /P-dora/ })).toBeNull();
    fireEvent.click(part.getByRole("button", { name: "Anna Muster (anna): Benennung aufheben" }));
    await act(async () => {
      fireEvent.click(part.getByRole("button", { name: "Wirklich entziehen" }));
    });
    expect(own.revoke).toHaveBeenCalledWith(21);
    expect(part.getByText("Anna Muster (anna) ist hier nicht mehr benannt.")).toBeTruthy();
    // Nobody answers for the data any more: the dialog says what follows.
    expect(part.getByText(/Abläufe mit solchen Daten können erst freigegeben werden/)).toBeTruthy();
  });

  it("names a person and asks for one first", async () => {
    const own = named([]);
    render(<AccessDialog lang="de" folder={FOLDER} ops={{ ...ops([]), named: own }} close={() => undefined} directory={DIRECTORY} />);
    const part = within(await screen.findByRole("region", { name: "Verantwortlich für die Daten" }));
    await act(async () => {
      fireEvent.click(part.getByRole("button", { name: "Person benennen" }));
    });
    expect(part.getByText("Bitte eine Person wählen.")).toBeTruthy();
    fireEvent.change(part.getByLabelText("Person, die für die Daten verantwortlich ist"), { target: { value: "P-ben" } });
    await act(async () => {
      fireEvent.click(part.getByRole("button", { name: "Person benennen" }));
    });
    expect(own.add).toHaveBeenCalledWith("/fahrdienst", "P-ben");
    expect(part.getByText("Die Person ist benannt.")).toBeTruthy();
  });

  it("reads what holds for the folder and sends the naming", async () => {
    const answer = (status: number, body: unknown) => vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) => new Response(JSON.stringify(body), { status }));
    const below: Designation = { id: 23, kind: "data_owner", person: "P-x", folder: "/fahrdienst/nord" };
    expect(await readDesignations("/fahrdienst", answer(200, { designations: [OWN, ALL, below] }))).toEqual([OWN, ALL]);
    expect(reaches("/fahr", "/fahrdienst")).toBe(false);
    const given = answer(201, { id: 1 });
    expect(await addDataOwner("/fahrdienst", "P-ben", "c", given)).toEqual({ ok: true });
    expect(JSON.parse(String((given.mock.calls[0] as [string, RequestInit])[1].body))).toEqual({ kind: "data_owner", person: "P-ben", folder: "/fahrdienst" });
    const taken = answer(200, { id: 21, revoked: true });
    expect(await revokeDesignation(21, "c", taken)).toEqual({ ok: true });
    expect(taken.mock.calls[0]?.[0]).toBe("/api/v1/access/designations/21/revoke");
  });
});

describe("the calls for roles in a folder", () => {
  const answer = (status: number, body: unknown) => vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) => new Response(JSON.stringify(body), { status }));

  it("reads the roles of one folder and drops what is no role", async () => {
    const fetcher = answer(200, { bindings: [{ ...ANNA, folder: "/fahrdienst", environment: "prod" }, { id: 9, kind: "person", subject: "x", role: "root" }] });
    expect(await readBindings("/fahr dienst", fetcher)).toEqual([{ ...ANNA, folder: "/fahrdienst", environment: "prod" }]);
    expect(fetcher.mock.calls[0]?.[0]).toBe("/api/v1/access/bindings?folder=%2Ffahr%20dienst");
    expect(await readBindings("/x", answer(403, { code: "FLOW-ACCESS-DENIED" }))).toBeNull();
  });

  it("gives and takes a role with the CSRF token", async () => {
    const given = answer(201, { id: 3 });
    expect(await addBinding("/fahrdienst", "group", "/dispo", "runner", "c-1", given)).toEqual({ ok: true });
    const sent = given.mock.calls[0] as [string, RequestInit];
    expect(sent[0]).toBe("/api/v1/access/bindings");
    expect(JSON.parse(String(sent[1].body))).toEqual({ kind: "group", subject: "/dispo", folder: "/fahrdienst", role: "runner" });
    expect((sent[1].headers as Record<string, string>)["X-Flow-CSRF"]).toBe("c-1");
    const taken = answer(200, { id: 3, revoked: true });
    expect(await revokeBinding(3, "c-1", taken)).toEqual({ ok: true });
    expect(taken.mock.calls[0]?.[0]).toBe("/api/v1/access/bindings/3/revoke");
    const refused = answer(409, { code: "FLOW-API-ACCESS-CHANGE-REFUSED", title: "Nicht möglich", detail: "binding_exists" });
    expect(await addBinding("/a", "person", "P-1", "owner", "c", refused)).toEqual({ ok: false, code: "FLOW-API-ACCESS-CHANGE-REFUSED", text: "Nicht möglich", detail: "binding_exists" });
  });
});
