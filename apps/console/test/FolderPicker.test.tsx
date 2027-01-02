// The choice of the folder (ADR 0210): the rule of the folder chosen ahead,
// the list with display name and path, the hints without a folder, and the
// calls of folderApi.
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { FolderPicker } from "../src/FolderPicker";
import {
  copyWorkflow,
  folderName,
  lastFolder,
  moveWorkflow,
  preselect,
  readFolders,
  rememberFolder,
  renameFolder,
  toMetadata,
  toPath,
  type Folder,
  type FolderList,
} from "../src/folderApi";

afterEach(cleanup);

function folder(path: string, extra: Partial<Folder> = {}): Folder {
  return { path, title: null, parent: path.slice(0, path.lastIndexOf("/")) || "/", depth: path.split("/").length - 1, may_create: true, may_manage: false, private: false, ...extra };
}

const SALES = folder("/sales", { title: "Vertrieb" });
const OFFERS = folder("/sales/offers", { title: "Angebote" });
const MINE = folder("/mine", { private: true });
const SEEN = folder("/hr", { may_create: false });

describe("the folder chosen ahead", () => {
  const all = [SEEN, MINE, SALES, OFFERS];

  it("takes the address, then the default, then the last one, each only where the person may create", () => {
    expect(preselect(all, { query: "/sales/offers", defaultFolder: "/sales", lastUsed: "/mine" })).toBe("/sales/offers");
    // The definition's spelling works as well.
    expect(preselect(all, { query: "sales/offers" })).toBe("/sales/offers");
    expect(preselect(all, { query: "/hr", defaultFolder: "/sales", lastUsed: "/mine" })).toBe("/sales");
    expect(preselect(all, { query: "/nowhere", defaultFolder: null, lastUsed: "/sales/offers" })).toBe("/sales/offers");
  });

  it("takes the only folder, else a private one first, else the first; none without a folder", () => {
    expect(preselect([SEEN, SALES])).toBe("/sales");
    expect(preselect(all, { lastUsed: "/hr" })).toBe("/mine");
    expect(preselect([SALES, OFFERS])).toBe("/sales");
    expect(preselect([SEEN])).toBeNull();
    expect(preselect([])).toBeNull();
  });
});

describe("folderApi", () => {
  it("names a folder by its title or its segment and converts both spellings", () => {
    expect(folderName(SALES)).toBe("Vertrieb");
    expect(folderName(folder("/sales/eu-west"))).toBe("Eu-west");
    expect(toMetadata("/sales/eu")).toBe("sales/eu");
    expect(toPath("sales/eu")).toBe("/sales/eu");
    expect(toPath("")).toBe("");
  });

  it("reads the folders without the root and the check folder, and a default only from them", async () => {
    const body = { folders: [folder("/"), folder("/pruefordner"), SALES, { path: 3 }], default_folder: "/hr", may_create_top: true };
    const fetcher = vi.fn(async () => new Response(JSON.stringify(body), { status: 200 }));
    expect(await readFolders("create", fetcher)).toEqual({ folders: [SALES], default_folder: null, may_create_top: true });
    expect(fetcher).toHaveBeenCalledWith("/api/v1/folders?for=create", expect.anything());
    expect(await readFolders("view", async () => new Response("{}", { status: 500 }))).toBeNull();
    expect(await readFolders("view", async () => Promise.reject(new Error("offline")))).toBeNull();
  });

  it("renames by path, moves and copies with the access path and carries the tokens", async () => {
    const calls: { url: string; init: RequestInit }[] = [];
    const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init: init ?? {} });
      const ok = init?.method === "PUT" ? 200 : 201;
      return new Response("{}", { status: url.endsWith("/clone") ? 409 : ok });
    });
    expect(await renameFolder("/sales", "  ", "c-1", fetcher)).toEqual({ ok: true });
    expect(await moveWorkflow("leave", "hr/leave", "c-1", fetcher)).toEqual({ ok: true });
    expect(await copyWorkflow("leave", "leave-copy", "hr", "c-1", fetcher)).toEqual({ ok: false, code: "", text: "" });
    expect(calls.map((c) => [c.init.method, c.url, JSON.parse(String(c.init.body))])).toEqual([
      ["PUT", "/api/v1/access/folders/title", { path: "/sales", title: null }],
      ["POST", "/api/v1/workflows/leave/move", { folder: "/hr/leave" }],
      ["POST", "/api/v1/workflows/leave/clone", { new_name: "leave-copy", folder: "/hr" }],
    ]);
    expect((calls[0]?.init.headers as Record<string, string>)["X-Flow-CSRF"]).toBe("c-1");
  });

  it("remembers the last folder and lives without storage", () => {
    const values = new Map<string, string>();
    const store = { getItem: (k: string) => values.get(k) ?? null, setItem: (k: string, v: string) => void values.set(k, v) } as unknown as Storage;
    rememberFolder("/sales", store);
    expect(lastFolder(store)).toBe("/sales");
    const broken = {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("blocked");
      },
    } as unknown as Storage;
    expect(() => rememberFolder("/sales", broken)).not.toThrow();
    expect(lastFolder(broken)).toBeNull();
    expect(lastFolder(null)).toBeNull();
  });
});

describe("FolderPicker", () => {
  const list = (folders: Folder[], extra: Partial<FolderList> = {}): (() => Promise<FolderList>) => async () => ({ folders, default_folder: null, may_create_top: false, ...extra });

  it("offers the folders to create in with name and path and chooses the default ahead", async () => {
    const onChange = vi.fn();
    const load = list([SEEN, SALES, OFFERS, MINE], { default_folder: "/sales/offers" });
    render(<FolderPicker lang="de" value="" onChange={onChange} load={load} last={() => null} />);
    const select = (await screen.findByLabelText("Ordner")) as HTMLSelectElement;
    const options = [...select.options].map((o) => o.textContent);
    expect(options).toContain("Vertrieb · /sales (gemeinsam)");
    expect(options).toContain("  Angebote · /sales/offers (gemeinsam, Standard)");
    expect(options).toContain("Mine · /mine (nur für Sie)");
    expect(options.some((o) => o?.includes("/hr"))).toBe(false);
    expect(screen.getByText("Der Ordner bestimmt, wer den Ablauf sehen, starten und bearbeiten darf.")).toBeTruthy();
    await waitFor(() => expect(onChange).toHaveBeenCalledWith("/sales/offers"));
  });

  it("follows a choice and leaves out the folder a workflow comes from", async () => {
    const onChange = vi.fn();
    render(<FolderPicker lang="de" value="/sales" onChange={onChange} load={list([SALES, MINE])} exclude="/mine" last={() => null} />);
    const select = (await screen.findByLabelText("Ordner")) as HTMLSelectElement;
    expect([...select.options].map((o) => o.value)).toEqual(["/sales"]);
    expect(select.value).toBe("/sales");
    expect(onChange).not.toHaveBeenCalled();
  });

  it("says how to get a folder when there is none", async () => {
    render(<FolderPicker lang="de" value="" onChange={vi.fn()} load={list([SEEN], { may_create_top: true })} />);
    expect(await screen.findByText(/Legen Sie in der Bibliothek mit „Neuer Ordner …“ zuerst einen an/)).toBeTruthy();
    cleanup();
    render(<FolderPicker lang="en" value="" onChange={vi.fn()} load={list([])} />);
    expect(await screen.findByText(/Ask your administration to give you a folder/)).toBeTruthy();
  });

  it("offers a retry when the folders cannot be loaded", async () => {
    const load = vi.fn<() => Promise<FolderList | null>>().mockResolvedValueOnce(null).mockResolvedValue({ folders: [SALES], default_folder: null, may_create_top: false });
    const onChange = vi.fn();
    render(<FolderPicker lang="de" value="" onChange={onChange} load={load} last={() => null} />);
    expect(await screen.findByText("Die Ordner konnten nicht geladen werden.")).toBeTruthy();
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Erneut versuchen" }));
    });
    expect(await screen.findByLabelText("Ordner")).toBeTruthy();
    await waitFor(() => expect(onChange).toHaveBeenCalledWith("/sales"));
  });
});

describe("a choice made as soon as the list is there", () => {
  it("is not overwritten by the folder chosen ahead", async () => {
    const global = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean | undefined };
    const before = global.IS_REACT_ACT_ENVIRONMENT;
    let show: (list: FolderList) => void = () => undefined;
    const load = () => new Promise<FolderList>((resolve) => (show = resolve));
    function Page() {
      const [value, setValue] = useState("");
      return <FolderPicker lang="de" value={value} onChange={setValue} load={load} last={() => null} />;
    }
    const { container } = render(<Page />);
    // As in a browser: effects run after the list is shown, not together with it.
    global.IS_REACT_ACT_ENVIRONMENT = false;
    try {
      const shown = new Promise<HTMLSelectElement>((resolve) => {
        const watch = new MutationObserver(() => {
          const select = container.querySelector("select");
          if (select !== null) {
            watch.disconnect();
            select.value = "/sales/offers";
            select.dispatchEvent(new Event("change", { bubbles: true }));
            resolve(select);
          }
        });
        watch.observe(container, { childList: true, subtree: true });
      });
      show({ folders: [SALES, OFFERS], default_folder: "/sales", may_create_top: false } as FolderList);
      const select = await shown;
      await new Promise((resolve) => setTimeout(resolve, 50));
      expect(select.value).toBe("/sales/offers");
    } finally {
      global.IS_REACT_ACT_ENVIRONMENT = before;
    }
  });
});
