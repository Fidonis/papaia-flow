import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { GuidedStartPage, Overview, slug, TemplatesPage } from "../src/Start";
import { readTemplates } from "../src/startApi";
import catalogue from "./fixtures/catalogue.json";

afterEach(cleanup);

type Route = { status: number; body: unknown };

/** A flow-api stand-in: answers by path and records every POST. */
function api(routes: Record<string, Route>) {
  const posts: { path: string; body: Record<string, unknown>; headers: Record<string, string> }[] = [];
  const fetcher = vi.fn(async (path: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      posts.push({ path, body: JSON.parse(String(init.body)), headers: init.headers as Record<string, string> });
    }
    const route = routes[`${init?.method ?? "GET"} ${path}`] ?? { status: 404, body: {} };
    return new Response(JSON.stringify(route.body), { status: route.status });
  });
  return { fetcher, posts };
}

class MemoryStorage {
  readonly items = new Map<string, string>();
  getItem(k: string) {
    return this.items.get(k) ?? null;
  }
  setItem(k: string, v: string) {
    this.items.set(k, v);
  }
}

// The folders the person may create workflows in (ADR 0210).
const folder = (path: string) => ({ path, title: null, parent: "/", depth: 1, may_create: true, may_manage: false, private: false });
const FOLDERS = {
  "GET /api/v1/folders?for=create": {
    status: 200,
    body: { folders: ["/office", "/personal", "/sales", "/team"].map(folder), default_folder: null, may_create_top: false },
  },
};
const ACCOUNTS = { "GET /api/v1/service-accounts": { status: 200, body: { service_accounts: ["svc-flow-hr"] } }, ...FOLDERS };
const CREATED = { "POST /api/v1/start/drafts": { status: 201, body: { workflow: "urlaubsantrag", state: "draft", start: "guided" } } };

// The folder field chooses a folder by itself once the list is there; a
// choice made before that would be overwritten, so the test waits for it.
async function pickFolder(path: string): Promise<void> {
  const field = (await screen.findByLabelText("Ordner")) as HTMLSelectElement;
  await waitFor(() => expect(field.value).not.toBe(""));
  fireEvent.change(field, { target: { value: path } });
}

describe("Overview", () => {
  it("welcomes an author with three ways and can be dismissed and brought back", () => {
    const storage = new MemoryStorage() as unknown as Storage;
    render(<Overview lang="de" name="Anna" roles={["flow-author"]} storage={storage} />);
    expect(screen.getByRole("heading", { name: "Willkommen in Flow" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Geführt einrichten" }).getAttribute("href")).toBe("/start");
    expect(screen.getByRole("link", { name: "Aus Vorlage" }).getAttribute("href")).toBe("/templates");
    expect(screen.getByRole("link", { name: "Leer beginnen" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Nicht mehr anzeigen" }));
    expect(screen.queryByRole("heading", { name: "Willkommen in Flow" })).toBeNull();
    cleanup();
    render(<Overview lang="de" name="Anna" roles={["flow-author"]} storage={storage} />);
    expect(screen.queryByRole("heading", { name: "Willkommen in Flow" })).toBeNull();
    cleanup();
    // "Hilfe › Begrüßung erneut zeigen" opens /?welcome=1.
    render(<Overview lang="de" name="Anna" roles={["flow-author"]} storage={storage} search="?welcome=1" />);
    expect(screen.getByRole("heading", { name: "Willkommen in Flow" })).toBeTruthy();
  });

  it("offers no new workflow without the right of an author, but tasks and startable workflows", async () => {
    const { fetcher } = api({
      "GET /api/v1/forms": { status: 200, body: { forms: [{ workflow: "urlaubsantrag", title: "Urlaubsantrag", fields: [] }] } },
    });
    render(<Overview lang="de" name="Cem" roles={["flow-user"]} storage={null} fetcher={fetcher} />);
    expect(screen.queryByRole("link", { name: "Geführt einrichten" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Leer beginnen" })).toBeNull();
    expect(screen.getByRole("link", { name: "Alle Aufgaben" }).getAttribute("href")).toBe("/tasks");
    const link = await screen.findByRole("link", { name: "Urlaubsantrag" });
    expect(link.getAttribute("href")).toBe("/forms/urlaubsantrag");
  });
});

describe("the figures on the overview", () => {
  const FIGURES = { runs: 128, succeeded: 117, failed: 6, open: 5, failureRate: 0.047, medianSeconds: null, p90Seconds: null, hoursSaved: 31.5, enough: true, minutesSaved: null, steps: [], versions: [], weeks: [], usage: null };

  it("shows an author what the workflows brought in 30 days", async () => {
    render(<Overview lang="de" name="Anna" roles={["flow-author"]} storage={null} figures={async () => FIGURES} />);
    const row = await screen.findByRole("region", { name: "Ihre Abläufe in den letzten 30 Tagen" });
    expect(row.textContent).toContain("Läufe128");
    expect(row.textContent).toContain("Erfolgreich117");
    expect(row.textContent).toContain("Anteil gescheitert4,7 %");
    expect(row.textContent).toContain("Gesparte Zeit31,5 h");
  });

  it("says where the time saved comes from and gives no share below five runs", async () => {
    const few = { ...FIGURES, runs: 3, succeeded: 3, failed: 0, failureRate: null, hoursSaved: null, enough: false };
    render(<Overview lang="de" name="Anna" roles={["flow-author"]} storage={null} figures={async () => few} />);
    const row = await screen.findByRole("region", { name: "Ihre Abläufe in den letzten 30 Tagen" });
    expect(row.textContent).toContain("ab fünf Läufen");
    // Not a bare dash: it says that the time is not set yet and where to set it.
    expect(row.textContent).toContain("Gesparte ZeitNoch offenTragen Sie im Ablauf unter „Weitere Einstellungen“ ein, wie viele Minuten ein Lauf spart.");
  });

  it("reads the figures from flow-api and shows nothing without them or to a person who does not build", async () => {
    const { fetcher } = api({ "GET /api/v1/figures?days=30": { status: 403, body: { code: "FLOW-API-FORBIDDEN" } } });
    render(<Overview lang="de" name="Anna" roles={["flow-author"]} storage={null} fetcher={fetcher} />);
    await screen.findByRole("heading", { name: "Meine Aufgaben" });
    await act(async () => {});
    expect(fetcher).toHaveBeenCalledWith("/api/v1/figures?days=30", expect.anything());
    expect(screen.queryByRole("region", { name: /Ihre Abläufe/ })).toBeNull();
    cleanup();
    const read = vi.fn(async () => FIGURES);
    render(<Overview lang="de" name="Cem" roles={["flow-user"]} storage={null} figures={read} />);
    await screen.findByRole("heading", { name: "Meine Aufgaben" });
    expect(read).not.toHaveBeenCalled();
    expect(screen.queryByRole("region", { name: /Ihre Abläufe/ })).toBeNull();
  });
});

describe("GuidedStartPage", () => {
  it("walks all questions inside the guide and creates a draft with trigger, step and approval", async () => {
    const { fetcher, posts } = api({ ...ACCOUNTS, ...CREATED });
    render(<GuidedStartPage lang="de" csrf="c" fetcher={fetcher} />);
    expect(screen.getByRole("heading", { name: "Wann soll der Ablauf starten?" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Weiter" }));
    expect(screen.getByRole("alert").textContent).toBe("Wählen Sie, wann der Ablauf starten soll.");
    fireEvent.click(screen.getByLabelText("Wenn jemand ein Formular ausfüllt"));
    fireEvent.click(screen.getByRole("button", { name: "Weiter" }));

    expect(screen.getByRole("heading", { name: "Was fragt das Formular?" })).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Bezeichnung von Feld 1"), { target: { value: "Von" } });
    fireEvent.change(screen.getByLabelText("Art von Feld 1"), { target: { value: "date" } });
    fireEvent.click(screen.getByRole("button", { name: "Feld hinzufügen" }));
    fireEvent.change(screen.getByLabelText("Bezeichnung von Feld 2"), { target: { value: "Grund" } });
    fireEvent.click(screen.getByRole("button", { name: "Weiter" }));

    expect(screen.getByRole("heading", { name: "Wer entscheidet?" })).toBeTruthy();
    fireEvent.click(screen.getByLabelText("Eine bestimmte Person"));
    fireEvent.change(screen.getByLabelText("Name der Person"), { target: { value: "P-ben" } });
    fireEvent.click(screen.getByRole("button", { name: "Weiter" }));

    expect(screen.getByRole("heading", { name: "Wer erfährt das Ergebnis?" })).toBeTruthy();
    fireEvent.click(screen.getByLabelText("Eine Person aus einer Gruppe"));
    fireEvent.change(screen.getByLabelText("Name der Gruppe"), { target: { value: "hr" } });
    fireEvent.click(screen.getByRole("button", { name: "Weiter" }));

    expect(screen.getByRole("heading", { name: "Wie heißt der Ablauf?" })).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Titel"), { target: { value: "Urlaubsantrag" } });
    expect((screen.getByLabelText("Kurzname") as HTMLInputElement).value).toBe("urlaubsantrag");
    await pickFolder("/personal");
    expect(screen.getByText(/laufen unter einem Dienstkonto/)).toBeTruthy();
    fireEvent.change(await screen.findByLabelText("Dienstkonto"), { target: { value: "svc-flow-hr" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Entwurf anlegen" }));
    });

    expect(posts).toHaveLength(1);
    expect(posts[0]?.path).toBe("/api/v1/start/drafts");
    expect(posts[0]?.headers["X-Flow-CSRF"]).toBe("c");
    expect(posts[0]?.body).toEqual({
      guided: {
        trigger: "form",
        fields: [
          { key: "von", label: "Von", type: "date", required: true },
          { key: "grund", label: "Grund", type: "text", required: false },
        ],
        approver: { kind: "person", subject: "P-ben" },
        result: { kind: "group", subject: "hr" },
      },
      name: "urlaubsantrag",
      folder: "personal",
      title: "Urlaubsantrag",
      service_account: "svc-flow-hr",
    });
    expect(screen.getByRole("status").textContent).toContain("Entwurf „Urlaubsantrag“ angelegt.");
    expect(screen.getByRole("link", { name: "Entwurf öffnen" }).getAttribute("href")).toBe("/workflows/urlaubsantrag/edit");
  });

  it("skips the form question, needs no account without waiting, and shows the refusal of flow-api", async () => {
    const { fetcher, posts } = api({
      ...ACCOUNTS,
      "POST /api/v1/start/drafts": { status: 403, body: { code: "FLOW-ACCESS-DENIED", title: "Kein Recht für diesen Ordner." } },
    });
    render(<GuidedStartPage lang="de" csrf="c" fetcher={fetcher} />);
    fireEvent.click(screen.getByLabelText("Wenn ich ihn starte"));
    fireEvent.click(screen.getByRole("button", { name: "Weiter" }));
    expect(screen.getByRole("heading", { name: "Wer entscheidet?" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Zurück" }));
    expect(screen.getByRole("heading", { name: "Wann soll der Ablauf starten?" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Weiter" }));
    fireEvent.click(screen.getByRole("button", { name: "Weiter" }));
    fireEvent.change(screen.getByLabelText("Name der Person"), { target: { value: "P-anna" } });
    fireEvent.click(screen.getByRole("button", { name: "Weiter" }));
    fireEvent.change(screen.getByLabelText("Titel"), { target: { value: "Bericht" } });
    expect(screen.queryByLabelText("Dienstkonto")).toBeNull();
    fireEvent.change(await screen.findByLabelText("Ordner"), { target: { value: "/team" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Entwurf anlegen" }));
    });
    expect(posts[0]?.body).toEqual({
      guided: { trigger: "manual", approver: { kind: "none" }, result: { kind: "person", subject: "P-anna" } },
      name: "bericht",
      folder: "team",
      title: "Bericht",
    });
    expect(screen.getByRole("alert").textContent).toBe("Kein Recht für diesen Ordner.");
  });

  it("offers the events of the integrations from the catalogue and asks their required settings", async () => {
    const entries: unknown[] = catalogue.entries;
    const archive = catalogue.entries.find((e) => e.type === "paperless/document_added@1");
    const tagged = {
      ...archive,
      config_schema: {
        type: "object",
        required: ["tag"],
        properties: {
          tag: { type: "string", "x-title": { de: "Schlagwort", en: "Tag" }, "x-description": { de: "Nur Dokumente mit diesem Schlagwort.", en: "x" } },
          limit: { type: "integer" },
        },
      },
    };
    const { fetcher, posts } = api({
      ...ACCOUNTS,
      ...CREATED,
      // A provider trigger and the schedule are not "something new in an integration".
      "GET /api/v1/catalogue": { status: 200, body: { entries: [...entries.filter((e) => e !== archive), tagged] } },
    });
    render(<GuidedStartPage lang="de" csrf="c" fetcher={fetcher} />);
    fireEvent.click(await screen.findByLabelText("Wenn in einer Anbindung etwas Neues eingeht"));
    const what = screen.getByLabelText("Was geht ein?");
    expect(within(what).getAllByRole("option").map((o) => o.textContent)).toEqual(["Bitte wählen", "paperless: Dokument hinzugefügt"]);
    fireEvent.click(screen.getByRole("button", { name: "Weiter" }));
    expect(screen.getByRole("alert").textContent).toBe("Wählen Sie, was eingeht, und füllen Sie die Pflichtfelder aus.");
    fireEvent.change(what, { target: { value: "paperless/document_added@1" } });
    expect(screen.queryByLabelText("limit")).toBeNull();
    fireEvent.change(screen.getByLabelText("Schlagwort"), { target: { value: "Rechnung" } });
    fireEvent.click(screen.getByRole("button", { name: "Weiter" }));
    fireEvent.click(screen.getByRole("button", { name: "Weiter" }));
    fireEvent.change(screen.getByLabelText("Name der Person"), { target: { value: "P-anna" } });
    fireEvent.click(screen.getByRole("button", { name: "Weiter" }));
    fireEvent.change(screen.getByLabelText("Titel"), { target: { value: "Rechnungen" } });
    fireEvent.change(await screen.findByLabelText("Ordner"), { target: { value: "/office" } });
    // Starting by itself, the workflow runs under a service account.
    fireEvent.change(await screen.findByLabelText("Dienstkonto"), { target: { value: "svc-flow-hr" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Entwurf anlegen" }));
    });
    expect(posts[0]?.body.guided).toEqual({
      trigger: "event",
      approver: { kind: "none" },
      result: { kind: "person", subject: "P-anna" },
      event: { type: "paperless/document_added@1", config: { tag: "Rechnung" } },
    });
    expect(posts[0]?.body.service_account).toBe("svc-flow-hr");
  });

  it("offers no event when the catalogue has no integration with one", async () => {
    const { fetcher } = api({ ...ACCOUNTS, "GET /api/v1/catalogue": { status: 200, body: { entries: [] } } });
    render(<GuidedStartPage lang="de" csrf="c" fetcher={fetcher} />);
    await screen.findByLabelText("Wenn ich ihn starte");
    await act(async () => Promise.resolve());
    expect(screen.queryByLabelText("Wenn in einer Anbindung etwas Neues eingeht")).toBeNull();
  });
});

const GALLERY = {
  templates: [
    {
      template: "leave-request",
      title: { de: "Urlaubsantrag", en: "Leave request" },
      description: { de: "Von, Bis, Grund.", en: "From, to, reason." },
    },
    {
      template: "weekly-overview",
      title: { de: "Wöchentliche Übersicht per Benachrichtigung", en: "Weekly overview by notification" },
      description: { de: "Montags.", en: "Mondays." },
      locked: {
        block: "schedule/cron@1",
        reason: { de: "Nicht verfügbar: Zu festen Zeiten ist in dieser Installation nicht vorhanden.", en: "x" },
      },
    },
    { template: "Bad Id", title: { de: "x" } },
  ],
};

describe("TemplatesPage", () => {
  it("locks a template with its reason and takes another into a draft", async () => {
    const { fetcher, posts } = api({
      ...ACCOUNTS,
      ...CREATED,
      "GET /api/v1/service-accounts": { status: 200, body: { service_accounts: ["svc-flow-hr", "svc-flow-it"] } },
      "GET /api/v1/start/templates": { status: 200, body: GALLERY },
    });
    render(<TemplatesPage lang="de" csrf="c" fetcher={fetcher} />);
    const items = within(await screen.findByRole("list")).getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(within(items[1]!).queryByRole("button")).toBeNull();
    expect(items[1]!.textContent).toContain("Gesperrt Nicht verfügbar: Zu festen Zeiten ist in dieser Installation nicht vorhanden.");
    fireEvent.click(screen.getByRole("button", { name: "Urlaubsantrag übernehmen" }));
    expect((screen.getByLabelText("Titel") as HTMLInputElement).value).toBe("Urlaubsantrag");
    await pickFolder("/personal");
    // The form takes the place of the tiles, with the keyboard in it.
    expect(screen.queryByRole("list")).toBeNull();
    expect(document.activeElement).toBe(screen.getByLabelText("Titel"));
    fireEvent.click(screen.getByRole("button", { name: "Entwurf anlegen" }));
    expect(screen.getByRole("alert").textContent).toBe("Wählen Sie ein Dienstkonto.");
    fireEvent.change(await screen.findByLabelText("Dienstkonto"), { target: { value: "svc-flow-hr" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Entwurf anlegen" }));
    });
    expect(posts[0]?.body).toEqual({
      template: "leave-request",
      name: "urlaubsantrag",
      folder: "personal",
      title: "Urlaubsantrag",
      service_account: "svc-flow-hr",
    });
    // The title, not the short name.
    expect(screen.getByRole("status").textContent).toContain("Entwurf „Urlaubsantrag“ angelegt");
  });

  it("asks who decides and who is told, and says when the name is taken", async () => {
    const who = [
      { name: "team-lead", title: { de: "Wer entscheidet über den Urlaub?", en: "Who decides?" } },
      { name: "hr", title: { de: "Wer erfährt die Entscheidung?", en: "Who is told?" } },
      { name: "Bad Name", title: { de: "x" } },
    ];
    const { fetcher, posts } = api({
      ...ACCOUNTS,
      "GET /api/v1/start/templates": { status: 200, body: { templates: [{ ...GALLERY.templates[0], who }] } },
      "POST /api/v1/start/drafts": { status: 409, body: { code: "FLOW-CLONE-NAME-TAKEN", title: "x" } },
    });
    render(<TemplatesPage lang="de" csrf="c" fetcher={fetcher} />);
    fireEvent.click(await screen.findByRole("button", { name: "Urlaubsantrag übernehmen" }));
    const folderField = (await screen.findByLabelText("Ordner")) as HTMLSelectElement;
    await waitFor(() => expect(folderField.value).not.toBe(""));
    // The only service account is chosen already.
    expect(((await screen.findByLabelText("Dienstkonto")) as HTMLSelectElement).value).toBe("svc-flow-hr");
    const send = async () => {
      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Entwurf anlegen" }));
      });
    };
    await send();
    expect(screen.getByRole("alert").textContent).toBe("Nennen Sie zu jeder Frage eine Gruppe oder eine Person.");
    expect(posts).toHaveLength(0);
    const decides = within(screen.getByRole("group", { name: "Wer entscheidet über den Urlaub?" }));
    fireEvent.change(decides.getAllByRole("combobox")[0] as HTMLElement, { target: { value: "person" } });
    fireEvent.change(decides.getByLabelText("Name der Person"), { target: { value: "P-ben" } });
    fireEvent.change(within(screen.getByRole("group", { name: "Wer erfährt die Entscheidung?" })).getByLabelText("Name der Gruppe"), { target: { value: " personal " } });
    await send();
    expect(posts[0]?.body).toMatchObject({ service_account: "svc-flow-hr", who: { "team-lead": { kind: "person", subject: "P-ben" }, hr: { kind: "group", subject: "personal" } } });
    expect(screen.getByRole("alert").textContent).toBe("Diesen Kurznamen hat schon ein Ablauf. Wählen Sie einen anderen.");
    expect(screen.getByLabelText("Kurzname").closest("details")?.open).toBe(true);
    await send();
    expect(posts[1]?.headers["Idempotency-Key"]).not.toBe(posts[0]?.headers["Idempotency-Key"]);
    fireEvent.click(screen.getByRole("button", { name: "Zurück zu den Vorlagen" }));
    expect(screen.getByRole("button", { name: "Urlaubsantrag übernehmen" })).toBeTruthy();
  });

  it("shows an administrator the way to the connections a locked template needs", async () => {
    const routes = { "GET /api/v1/start/templates": { status: 200, body: GALLERY } };
    render(<TemplatesPage lang="de" csrf="c" fetcher={api(routes).fetcher} roles={["flow-admin"]} />);
    const link = await screen.findByRole("link", { name: "Verbindungen einrichten" });
    expect(link.getAttribute("href")).toBe("/admin/connections");
    cleanup();
    render(<TemplatesPage lang="de" csrf="c" fetcher={api(routes).fetcher} roles={["flow-author"]} />);
    await screen.findByRole("list");
    expect(screen.queryByRole("link", { name: "Verbindungen einrichten" })).toBeNull();
  });

  it("takes an own template without a service account and removes one after asking (ADR 0189)", async () => {
    const own = {
      templates: [],
      own: [
        { own_template: 7, title: { de: "Angebot", en: "Offer" }, description: { de: "Mit Summe", en: "" }, removable: true },
        { own_template: 0, title: { de: "kaputt" } },
      ],
    };
    const { fetcher, posts } = api({ ...ACCOUNTS, ...CREATED, "GET /api/v1/start/templates": { status: 200, body: own }, "DELETE /api/v1/start/templates/7": { status: 200, body: {} } });
    render(<TemplatesPage lang="de" csrf="c" fetcher={fetcher} />);
    const section = within(await screen.findByRole("region", { name: "Eigene Vorlagen" }));
    expect(section.getAllByRole("listitem")).toHaveLength(1);
    fireEvent.click(section.getByRole("button", { name: "Angebot übernehmen" }));
    expect(screen.queryByLabelText("Dienstkonto")).toBeNull();
    const folderField = (await screen.findByLabelText("Ordner")) as HTMLSelectElement;
    await waitFor(() => expect(folderField.value).not.toBe(""));
    fireEvent.change(folderField, { target: { value: "/sales" } });
    await waitFor(() => expect(folderField.value).toBe("/sales"));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Entwurf anlegen" }));
    });
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]?.body).toEqual({ own_template: 7, name: "angebot", folder: "sales", title: "Angebot" });
    cleanup();
    render(<TemplatesPage lang="de" csrf="c" fetcher={fetcher} />);
    fireEvent.click(await screen.findByRole("button", { name: "Vorlage Angebot entfernen" }));
    expect(fetcher.mock.calls.some(([, init]) => init?.method === "DELETE")).toBe(false);
    const dialog = await screen.findByRole("dialog");
    await act(async () => {
      fireEvent.click(within(dialog).getByRole("button", { name: "Vorlage entfernen" }));
    });
    await waitFor(() => expect(fetcher.mock.calls.some(([path, init]) => init?.method === "DELETE" && path === "/api/v1/start/templates/7")).toBe(true));
  });

  const OFFER = {
    templates: [
      {
        template: "offer-from-word",
        title: { de: "Angebot aus einer Word-Vorlage", en: "Offer from a Word template" },
        description: { de: "Kunde und Positionen.", en: "Customer and items." },
        connections: [{ name: "ablage", provider: "files", title: { de: "Dateiablage", en: "File storage" } }, { name: "Bad Name" }],
      },
    ],
  };
  const takeOffer = async (connections: unknown[], roles: string[] = []) => {
    const { fetcher, posts } = api({
      ...ACCOUNTS,
      ...CREATED,
      "GET /api/v1/start/templates": { status: 200, body: OFFER },
      "GET /api/v1/editor/connections?folder=%2Fsales": { status: 200, body: { folder: "/sales", connections } },
    });
    render(<TemplatesPage lang="de" csrf="c" fetcher={fetcher} roles={roles} />);
    fireEvent.click(await screen.findByRole("button", { name: "Angebot aus einer Word-Vorlage übernehmen" }));
    const folderField = (await screen.findByLabelText("Ordner")) as HTMLSelectElement;
    await waitFor(() => expect(folderField.value).not.toBe(""));
    fireEvent.change(folderField, { target: { value: "/sales" } });
    fireEvent.change(await screen.findByLabelText("Dienstkonto"), { target: { value: "svc-flow-hr" } });
    return posts;
  };
  const create = async () => {
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Entwurf anlegen" }));
    });
  };

  it("asks for the connection a template needs among the fitting ones of the folder", async () => {
    const posts = await takeOffer([
      { name: "vertrieb", provider: "files" },
      { name: "archiv", provider: "files" },
      { name: "post", provider: "mail" },
    ]);
    const select = (await screen.findByLabelText("Verbindung für: Dateiablage")) as HTMLSelectElement;
    expect([...select.options].map((o) => o.value)).toEqual(["", "vertrieb", "archiv"]);
    await create();
    expect(screen.getByRole("alert").textContent).toBe("Wählen Sie die Verbindung, die der Ablauf nutzt.");
    expect(posts).toHaveLength(0);
    fireEvent.change(select, { target: { value: "archiv" } });
    await create();
    expect(posts[0]?.body).toMatchObject({ template: "offer-from-word", folder: "sales", connections: { ablage: "archiv" } });
  });

  it("takes the only fitting connection and says when there is none", async () => {
    const posts = await takeOffer([{ name: "vertrieb", provider: "files" }]);
    expect(((await screen.findByLabelText("Verbindung für: Dateiablage")) as HTMLSelectElement).value).toBe("vertrieb");
    await create();
    expect(posts[0]?.body.connections).toEqual({ ablage: "vertrieb" });
    cleanup();
    const none = await takeOffer([{ name: "post", provider: "mail" }], ["flow-admin"]);
    expect(await screen.findByText(/Dateiablage: Keine passende Verbindung/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Verbindungen einrichten" })).toBeTruthy();
    await create();
    expect(none).toHaveLength(0);
  });

  it("tells a person without the right of an author that they cannot create workflows", async () => {
    const { fetcher } = api({ "GET /api/v1/start/templates": { status: 403, body: { code: "FLOW-ACCESS-DENIED" } } });
    render(<TemplatesPage lang="de" csrf="c" fetcher={fetcher} />);
    expect((await screen.findByRole("alert")).textContent).toBe("Sie können keine neuen Abläufe anlegen.");
  });
});

describe("helpers", () => {
  it("makes names from titles", () => {
    expect(slug("Urlaubsantrag 2026")).toBe("urlaubsantrag-2026");
    expect(slug("Größe & Maß", "_")).toBe("groesse_mass");
    expect(slug("Café résumé")).toBe("cafe-resume");
    expect(slug("123 Start")).toBe("start");
    expect(slug("!!!")).toBe("");
  });

  it("reads templates in the page language and drops malformed entries", () => {
    expect(readTemplates(GALLERY, "en").map((t) => [t.id, t.title, t.locked])).toEqual([
      ["leave-request", "Leave request", null],
      ["weekly-overview", "Weekly overview by notification", "x"],
    ]);
  });
});
