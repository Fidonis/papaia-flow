// FLOW-063: the pages "Verbindungen", "Angebundene Dienste", "Not-Aus" and
// "Prüfspur" and "Mein Bereich" of the standalone edition (FLO-12-A1, A3,
// A4, A5; FLO-55-A3, A5; PLT-63-A5).
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuditPage, ConnectionsPage, EmergencyStopPage, ServicesPage } from "../src/AdminPages";
import { App } from "../src/App";
import { MePage } from "../src/MePage";

afterEach(cleanup);

const CSRF = "c".repeat(32);
const SECRET = "test-value-7f3a1c";

type Route = (url: string, init?: RequestInit) => { status: number; body: unknown } | undefined;

function server(route: Route) {
  const calls: { url: string; init: RequestInit | undefined; answer: string }[] = [];
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    const found = route(url, init) ?? { status: 404, body: {} };
    const answer = JSON.stringify(found.body);
    calls.push({ url, init, answer });
    return new Response(answer, { status: found.status });
  });
  return { fetcher, calls };
}

const CONNECTIONS = {
  connections: [
    {
      name: "crm-read",
      in_force: 1,
      latest: 1,
      state: "approved",
      folder: "/sales",
      provider: "http",
      effect: "read",
      hosts: ["crm.example.org:443"],
      data_class: "internal",
      use_rights: [{ id: 3, kind: "group", subject: "/flow/sales" }],
    },
  ],
};

describe("ConnectionsPage", () => {
  it("lists the connections and never asks for a secret", async () => {
    const { fetcher, calls } = server((url) => (url === "/api/v1/admin/connections" ? { status: 200, body: CONNECTIONS } : undefined));
    render(<ConnectionsPage lang="de" csrf={CSRF} fetcher={fetcher} />);
    const table = await screen.findByRole("table");
    const row = within(table).getAllByRole("row")[1]!;
    expect(within(row).getAllByRole("cell").map((c) => c.textContent)).toEqual([
      "crm-read",
      "/sales",
      "Lesen",
      "crm.example.org:443",
      "Intern",
      "Freigegeben",
      "/flow/sales",
    ]);
    expect(calls.every((c) => !c.url.includes("/secrets") || c.init?.method === "POST")).toBe(true);
  });

  it("creates a webhook connection without hosts (ADR 0201)", async () => {
    const { fetcher, calls } = server((url, init) => {
      if (url === "/api/v1/admin/connections") {
        return { status: 200, body: CONNECTIONS };
      }
      if (init?.method === "POST" && url === "/api/v1/connections") {
        return { status: 201, body: { name: "shop", version: 1 } };
      }
      return undefined;
    });
    render(<ConnectionsPage lang="de" csrf={CSRF} fetcher={fetcher} />);
    await screen.findByRole("table");
    fireEvent.change(screen.getByLabelText("Verbindung", { selector: "#c-name" }), { target: { value: "shop" } });
    fireEvent.change(screen.getByLabelText("Anbieter"), { target: { value: "webhook" } });
    fireEvent.change(screen.getByLabelText("Vertrag"), { target: { value: "webhook@1" } });
    expect((screen.getByLabelText("Ziele") as HTMLInputElement).required).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Anlegen" }));
    await waitFor(() => expect(calls.some((c) => c.url === "/api/v1/connections")).toBe(true));
    const created = calls.find((c) => c.url === "/api/v1/connections")!;
    expect(JSON.parse(String(created.init?.body)).hosts).toEqual([]);
  });

  it("creates, shares and sets a secret that appears in no answer and no page", async () => {
    const { fetcher, calls } = server((url, init) => {
      if (url === "/api/v1/admin/connections") {
        return { status: 200, body: CONNECTIONS };
      }
      if (init?.method === "POST" && url === "/api/v1/connections") {
        return { status: 201, body: { name: "crm-read", version: 2 } };
      }
      if (init?.method === "POST" && url === "/api/v1/connections/crm-read/use-rights") {
        return { status: 201, body: { id: 4, connection: "crm-read" } };
      }
      if (init?.method === "POST" && url === "/api/v1/connections/crm-read/secrets") {
        return { status: 200, body: { connection: "crm-read", name: "token", version: 1 } };
      }
      return undefined;
    });
    const { container } = render(<ConnectionsPage lang="de" csrf={CSRF} fetcher={fetcher} />);
    await screen.findByRole("table");

    fireEvent.change(screen.getByLabelText("Verbindung", { selector: "#c-name" }), { target: { value: "crm-read" } });
    fireEvent.change(screen.getByLabelText("Anbieter"), { target: { value: "http" } });
    fireEvent.change(screen.getByLabelText("Vertrag"), { target: { value: "http@1" } });
    fireEvent.change(screen.getByLabelText("Ziele"), { target: { value: "crm.example.org:443" } });
    fireEvent.change(screen.getByLabelText("Ordner"), { target: { value: "/sales" } });
    fireEvent.click(screen.getByRole("button", { name: "Anlegen" }));
    await waitFor(() => expect(calls.some((c) => c.url === "/api/v1/connections")).toBe(true));
    const created = calls.find((c) => c.url === "/api/v1/connections")!;
    expect(JSON.parse(String(created.init?.body))).toEqual({
      name: "crm-read",
      provider: "http",
      contract: "http@1",
      effect: "read",
      hosts: ["crm.example.org:443"],
      data_class: "internal",
      folder: "/sales",
    });
    expect(new Headers(created.init?.headers).get("X-Flow-CSRF")).toBe(CSRF);

    fireEvent.change(screen.getByLabelText("Gruppe oder Person"), { target: { value: "/flow/anna" } });
    fireEvent.click(screen.getByRole("button", { name: "Teilen" }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/use-rights"))).toBe(true));
    const shared = calls.find((c) => c.url.endsWith("/use-rights"))!;
    expect(JSON.parse(String(shared.init?.body))).toEqual({ kind: "group", subject: "/flow/anna" });

    const value = screen.getByLabelText("Wert") as HTMLInputElement;
    expect(value.type).toBe("password");
    fireEvent.change(screen.getByLabelText("Name des Geheimnisses"), { target: { value: "token" } });
    fireEvent.change(value, { target: { value: SECRET } });
    fireEvent.click(screen.getByRole("button", { name: "Geheimnis speichern" }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/secrets"))).toBe(true));
    await screen.findAllByText("Gespeichert.");
    // The value went out once, in the body of the one writing call ...
    const sent = calls.filter((c) => String(c.init?.body ?? "").includes(SECRET));
    expect(sent.map((c) => c.url)).toEqual(["/api/v1/connections/crm-read/secrets"]);
    // ... and is in no answer, in no field and nowhere on the page.
    expect(calls.some((c) => c.answer.includes(SECRET))).toBe(false);
    expect(value.value).toBe("");
    expect(container.innerHTML.includes(SECRET)).toBe(false);
    expect(calls.some((c) => c.url.includes("/secrets") && (c.init?.method ?? "GET") === "GET")).toBe(false);
  });

  it("refuses a create with an invalid name without a request", async () => {
    const { fetcher, calls } = server((url) => (url === "/api/v1/admin/connections" ? { status: 200, body: { connections: [] } } : undefined));
    render(<ConnectionsPage lang="en" csrf={CSRF} fetcher={fetcher} />);
    await screen.findByText("There is no connection yet.");
    fireEvent.change(screen.getByLabelText("Connection"), { target: { value: "CRM Read" } });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    expect(await screen.findByText("Check the name, targets and folder. Nothing was saved.")).toBeTruthy();
    expect(calls.map((c) => c.url)).toEqual(["/api/v1/admin/connections"]);
  });
});

describe("ServicesPage", () => {
  it("shows state and reason per service as the diagnosis reports them", async () => {
    const { fetcher } = server(() => ({
      status: 200,
      body: {
        connected_services: {
          mode: "standalone",
          services: [
            { id: "catalog", name: { de: "Katalog der Plattform", en: "Platform catalog" }, state: "not_connected" },
            {
              id: "model_gateway",
              name: { de: "Modell-Gateway", en: "Model gateway" },
              state: "disturbed",
              reason: { code: "unreachable", de: "Die Adresse antwortet nicht", en: "The address does not answer" },
            },
            { id: "studio", name: { de: "Studio", en: "Studio" }, state: "absent" },
          ],
        },
      },
    }));
    render(<ServicesPage lang="de" fetcher={fetcher} />);
    const rows = within(await screen.findByRole("table")).getAllByRole("row").slice(1);
    expect(rows.map((r) => within(r).getAllByRole("cell").map((c) => c.textContent))).toEqual([
      ["Katalog der Plattform", "Nicht angebunden", "–"],
      ["Modell-Gateway", "Gestört", "Die Adresse antwortet nicht"],
      ["Studio", "Nicht vorhanden", "–"],
    ]);
    expect(fetcher).toHaveBeenCalledWith("/api/v1/admin/settings", expect.anything());
  });
});

describe("EmergencyStopPage", () => {
  const FOLDERS = {
    folders: [
      { path: "/sales", title: "Vertrieb", parent: "/", depth: 1, may_create: true, may_manage: true, private: false },
      { path: "/home-anna", title: null, parent: "/", depth: 1, may_create: true, may_manage: true, private: true, holder: { id: "P-anna", name: "Anna Albrecht" } },
    ],
    default_folder: null,
    may_create_top: true,
  };
  const LIBRARY = {
    workflows: [
      { workflow: "offer", title: "Angebot senden", status: "active", folder: "/sales", triggers: [], last_run: null, owner: "P-o", description: "" },
      { workflow: "lead", title: "Lead anlegen", status: "draft", folder: "/sales", triggers: [], last_run: null, owner: "P-o", description: "" },
      { workflow: "mine", title: "Meine Notizen", status: "active", folder: "/home-anna", triggers: [], last_run: null, owner: "P-anna", description: "" },
    ],
    folders: ["/sales", "/home-anna"],
  };

  function stopServer(initial: string[]) {
    let on = initial;
    return server((url, init) => {
      if (url === "/api/v1/admin/emergency-stop") {
        const details = on.map((scope) => ({ scope, at: "2026-12-29T21:00:00+00:00", by: "Sebastian Wilhelm", reason: "Wartung" }));
        return { status: 200, body: { stopped: on.includes("global"), by: "global", notice: { de: "Flow ist durch den Not-Aus angehalten." }, switches: on, details } };
      }
      if (url.startsWith("/api/v1/folders")) {
        return { status: 200, body: FOLDERS };
      }
      if (url.startsWith("/api/v1/library")) {
        return { status: 200, body: LIBRARY };
      }
      if (url === "/api/v1/switches" && init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as { scope: string; on: boolean };
        // flow-api keeps a folder without its leading slash.
        const stored = body.scope.replace("folder:/", "folder:");
        on = body.on ? [...on, stored] : on.filter((s) => s !== stored);
        return { status: 200, body: { scope: body.scope, on: body.on } };
      }
      return undefined;
    });
  }

  it("chooses a folder from the list, says what it reaches and sets only with a reason after a confirmation (AR-48)", async () => {
    const { fetcher, calls } = stopServer([]);
    render(<EmergencyStopPage lang="de" csrf={CSRF} fetcher={fetcher} />);
    expect(await screen.findByText("Kein Not-Aus ist gesetzt. Flow arbeitet.")).toBeTruthy();
    const folder = await screen.findByLabelText("Ordner");
    await waitFor(() => expect(within(folder).getAllByRole("option").length).toBe(3));
    // A person's own folder names the person, in a group of its own.
    expect(within(folder).getByRole("option", { name: "Home-anna, persönlich für Anna Albrecht (/home-anna)" })).toBeTruthy();
    expect(folder.querySelectorAll("optgroup")[1]?.getAttribute("label")).toBe("Persönliche Ordner einzelner Personen");

    fireEvent.click(screen.getByRole("button", { name: "Not-Aus setzen" }));
    expect(await screen.findByText("Wählen Sie einen Ordner. Es wurde nichts geändert.")).toBeTruthy();
    fireEvent.change(folder, { target: { value: "/sales" } });
    expect(screen.getByRole("status").textContent).toBe("Betroffen2 Abläufe, davon 1 aktiv: Angebot senden, Lead anlegen");
    fireEvent.click(screen.getByRole("button", { name: "Not-Aus setzen" }));
    expect(await screen.findByText("Ein Grund ist nötig. Es wurde nichts geändert.")).toBeTruthy();
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.change(screen.getByLabelText("Grund"), { target: { value: "Prüfung" } });
    fireEvent.click(screen.getByRole("button", { name: "Not-Aus setzen" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("heading").textContent).toBe("Not-Aus für „Ordner Vertrieb (/sales)“ setzen?");
    fireEvent.click(within(dialog).getByRole("button", { name: "Not-Aus setzen" }));
    const row = await screen.findByText("Ordner Vertrieb (/sales)", { selector: "p, p *" });
    expect(row.closest("li")?.textContent).toContain("Grund: Wartung");
    const set = calls.find((c) => c.url === "/api/v1/switches")!;
    expect(JSON.parse(String(set.init?.body))).toEqual({ scope: "folder:/sales", on: true, reason: "Prüfung" });
  });

  it("halts one workflow chosen by its title", async () => {
    const { fetcher, calls } = stopServer([]);
    render(<EmergencyStopPage lang="de" csrf={CSRF} fetcher={fetcher} />);
    fireEvent.click(await screen.findByRole("radio", { name: "Ein einzelner Ablauf" }));
    const workflow = screen.getByLabelText("Ablauf");
    await waitFor(() => expect(within(workflow).getByRole("option", { name: "Meine Notizen" })).toBeTruthy());
    fireEvent.change(workflow, { target: { value: "mine" } });
    expect(screen.getByRole("status").textContent).toContain("Meine Notizen");
    fireEvent.change(screen.getByLabelText("Grund"), { target: { value: "Fehler" } });
    fireEvent.click(screen.getByRole("button", { name: "Not-Aus setzen" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Not-Aus setzen" }));
    await waitFor(() => expect(calls.some((c) => c.url === "/api/v1/switches")).toBe(true));
    expect(JSON.parse(String(calls.find((c) => c.url === "/api/v1/switches")!.init?.body))).toEqual({ scope: "workflow:mine", on: true, reason: "Fehler" });
  });

  it("shows the banner, who set each switch and why, and lifts one in its row only with a reason", async () => {
    const { fetcher, calls } = stopServer(["global"]);
    render(<EmergencyStopPage lang="de" csrf={CSRF} fetcher={fetcher} />);
    expect(await screen.findByText("Flow ist durch den Not-Aus angehalten.")).toBeTruthy();
    const list = screen.getByRole("list", { name: "Gerade angehalten" });
    expect(list.textContent).toContain("Ganz Flow");
    expect(list.textContent).toContain("Sebastian Wilhelm · Grund: Wartung");
    fireEvent.click(within(list).getByRole("button", { name: "Not-Aus für „Ganz Flow“ aufheben" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Not-Aus aufheben" }));
    expect(await within(dialog).findByText("Ein Grund ist nötig. Es wurde nichts geändert.")).toBeTruthy();
    expect(calls.some((c) => c.url === "/api/v1/switches")).toBe(false);
    fireEvent.change(within(dialog).getByLabelText("Grund"), { target: { value: "Prüfung beendet" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Not-Aus aufheben" }));
    await waitFor(() => expect(calls.filter((c) => c.url === "/api/v1/switches")).toHaveLength(1));
    expect(JSON.parse(String(calls.find((c) => c.url === "/api/v1/switches")!.init?.body))).toEqual({ scope: "global", on: false, reason: "Prüfung beendet" });
    expect(await screen.findByText("Kein Not-Aus ist gesetzt. Flow arbeitet.")).toBeTruthy();
  });
});

describe("AuditPage", () => {
  it("reads the audit trail newest first with filters and only reads", async () => {
    const { fetcher, calls } = server((url) =>
      url.startsWith("/api/v1/audit")
        ? { status: 200, body: { audit: [{ at: "2026-11-26T09:00:00+00:00", action: "kill_on", actor: "P-dana", reason: "Wartung", run: null, scope: "global", result: "done" }] } }
        : undefined,
    );
    render(<AuditPage lang="de" fetcher={fetcher} />);
    const row = within(await screen.findByRole("table")).getAllByRole("row")[1]!;
    expect(within(row).getAllByRole("cell").map((c) => c.textContent)).toEqual([
      new Date("2026-11-26T09:00:00+00:00").toLocaleString("de"),
      "Not-Aus gesetzt",
      "P-dana",
      "–",
      "–",
      "Erledigt",
      "Wartung",
      "Ganz Flow",
    ]);
    fireEvent.change(screen.getByLabelText("Person oder Dienst"), { target: { value: "P-dana" } });
    fireEvent.click(screen.getByRole("button", { name: "Filtern" }));
    await waitFor(() => expect(calls.map((c) => c.url)).toContain("/api/v1/audit?actor=P-dana"));
    expect(calls.every((c) => (c.init?.method ?? "GET") === "GET")).toBe(true);
  });

  it("names the person who started a run and the person who decided its approval", async () => {
    const digest = `sha256:${"a".repeat(64)}`;
    const rows = [
      { at: "2026-11-26T09:05:00+00:00", action: "approval.decided", actor: "P-ben", actor_name: "Ben Berger", run: 41, object: "approval_task/7", result: "done", reason: "Konsole" },
      { at: "2026-11-26T09:03:00+00:00", action: "approval.decided", actor: "P-anna", actor_name: "Anna Albrecht", run: 41, object: "approval_task/7", result: "denied", code: "FLOW-APPROVAL-SELF" },
      { at: "2026-11-26T09:00:00+00:00", action: "run.started", actor: "P-anna", actor_name: "Anna Albrecht", run: 41, result: "done", version: digest, reason: "form" },
      { at: "2026-11-26T08:00:00+00:00", action: "run.started", actor: "svc-flow-reports", run: 40, result: "done", version: digest, reason: "schedule" },
    ];
    const { fetcher, calls } = server((url) => (url.startsWith("/api/v1/audit") ? { status: 200, body: { audit: rows } } : undefined));
    render(<AuditPage lang="de" fetcher={fetcher} />);
    const table = await screen.findByRole("table");
    const cells = within(table)
      .getAllByRole("row")
      .slice(1)
      .map((r) => within(r).getAllByRole("cell").map((c) => c.textContent));
    expect(cells).toEqual([
      [new Date(rows[0]!.at).toLocaleString("de"), "Freigabe entschieden", "Ben Berger (P-ben)", "41", "Freigabeaufgabe 7", "Erledigt", "Konsole", "–"],
      [new Date(rows[1]!.at).toLocaleString("de"), "Freigabe entschieden", "Anna Albrecht (P-anna)", "41", "Freigabeaufgabe 7", "Abgelehnt: FLOW-APPROVAL-SELF", "–", "–"],
      [new Date(rows[2]!.at).toLocaleString("de"), "Lauf gestartet", "Anna Albrecht (P-anna)", "41", "Version sha256:aaaaaaaaaaaa", "Erledigt", "Formular", "–"],
      [new Date(rows[3]!.at).toLocaleString("de"), "Lauf gestartet", "svc-flow-reports", "40", "Version sha256:aaaaaaaaaaaa", "Erledigt", "Zeitplan", "–"],
    ]);
    expect(within(table).getAllByRole("link", { name: "41" })[0]!.getAttribute("href")).toBe("/runs/41");
    expect(table.querySelector("time")?.getAttribute("datetime")).toBe(rows[0]!.at);
    expect(screen.getByRole("region", { name: "Audit-Log" }).textContent).toContain("Anna Albrecht");
    fireEvent.change(screen.getByLabelText("Lauf"), { target: { value: "41" } });
    fireEvent.click(screen.getByRole("button", { name: "Filtern" }));
    await waitFor(() => expect(calls.map((c) => c.url)).toContain("/api/v1/audit?run=41"));
  });

  it("says so when no entry matches the filter", async () => {
    const { fetcher } = server((url) => (url.startsWith("/api/v1/audit") ? { status: 200, body: { audit: [] } } : undefined));
    render(<AuditPage lang="de" fetcher={fetcher} />);
    expect(await screen.findByText("Kein Eintrag passt zu diesem Filter.")).toBeTruthy();
  });

  it("points to the Manager in the stack", async () => {
    const { fetcher } = server(() => ({ status: 404, body: { code: "FLOW-API-NOT-FOUND" } }));
    render(<AuditPage lang="de" fetcher={fetcher} />);
    expect(await screen.findByText(/führt der Manager das Audit-Log/)).toBeTruthy();
  });
});

describe("every administration page", () => {
  const pages = [
    ["Verbindungen", (f: typeof fetch) => <ConnectionsPage lang="de" csrf={CSRF} fetcher={f} />],
    ["Angebundene Dienste", (f: typeof fetch) => <ServicesPage lang="de" fetcher={f} />],
    ["Not-Aus", (f: typeof fetch) => <EmergencyStopPage lang="de" csrf={CSRF} fetcher={f} />],
    ["Prüfspur", (f: typeof fetch) => <AuditPage lang="de" fetcher={f} />],
  ] as const;
  for (const [name, page] of pages) {
    it(`shows Kein Zugang on ${name} when flow-api answers 403`, async () => {
      const { fetcher, calls } = server(() => ({ status: 403, body: { code: "FLOW-ACCESS-DENIED" } }));
      render(page(fetcher as unknown as typeof fetch));
      const alert = await screen.findByRole("alert");
      expect(within(alert).getByRole("heading").textContent).toBe("Kein Zugang");
      expect(screen.queryByRole("form")).toBeNull();
      expect(screen.queryByRole("button")).toBeNull();
      expect(calls.every((c) => (c.init?.method ?? "GET") === "GET")).toBe(true);
    });
  }

  it("is reached through the routes of the console", async () => {
    for (const [path, heading] of [
      ["/admin/connections", "Verbindungen"],
      ["/admin/settings/services", "Angebundene Dienste"],
      ["/admin/emergency-stop", "Gerade angehalten"],
      ["/admin/audit", "Filter"],
    ] as const) {
      const stub = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) =>
        String(input) === "/api/v1/admin/connections"
          ? new Response(JSON.stringify({ connections: [] }), { status: 200 })
          : new Response(JSON.stringify({ stopped: false, switches: [], audit: [], connected_services: { services: [] } }), { status: 200 }),
      );
      render(
        <App lang="de" path={path} search="" go={() => undefined} read={async () => ({ kind: "signed-in", name: "Dana", roles: ["flow-admin"], csrf: CSRF })} />,
      );
      expect(await screen.findByRole("heading", { name: heading })).toBeTruthy();
      stub.mockRestore();
      cleanup();
    }
  });
});

describe("MePage", () => {
  const SETTINGS = {
    contract: "me-contract.v2",
    module: "flow",
    groups: {
      notifications: {
        etag: '"0123abcd"',
        values: { channels: ["mail"], mute_info: false, locale: "de", quiet_hours: null, digest: "off" },
        runtime: { options: { channels: [{ value: "mail", title: { de: "Mail: mail", en: "Mail: mail" } }, { value: "chat", title: { de: "Chat: chat", en: "Chat: chat" } }] } },
      },
      deputies: { etag: '"1"', count: 2 },
    },
  };

  it("shows the personal settings of Flow and saves the channels under If-Match", async () => {
    const { fetcher, calls } = server((url, init) => {
      if (url === "/api/v1/me/settings") {
        return { status: 200, body: SETTINGS };
      }
      if (url === "/api/v1/me/settings/notifications" && init?.method === "PUT") {
        return { status: 200, body: {} };
      }
      return undefined;
    });
    render(<MePage lang="de" csrf={CSRF} fetcher={fetcher} />);
    const chat = await screen.findByLabelText("Chat: chat");
    expect((screen.getByLabelText("Mail: mail") as HTMLInputElement).checked).toBe(true);
    expect(screen.getByText("2")).toBeTruthy();
    fireEvent.click(chat);
    fireEvent.click(screen.getByRole("button", { name: "Speichern" }));
    await screen.findByText("Gespeichert.");
    const put = calls.find((c) => c.init?.method === "PUT")!;
    expect(new Headers(put.init?.headers).get("If-Match")).toBe('"0123abcd"');
    expect(JSON.parse(String(put.init?.body))).toEqual({ channels: ["mail", "chat"], mute_info: false, locale: "de", quiet_hours: null, digest: "off" });
  });

  it("shows the delegation and the workflows that start by themselves under the account", async () => {
    const { fetcher } = server((url) => {
      if (url === "/api/v1/me/settings") {
        return { status: 200, body: SETTINGS };
      }
      if (url === "/api/v1/me/delegations") {
        return { status: 200, body: { delegations: [{ id: "d-1", state: "revoked", max_expires_at: "2027-01-01T09:00:00+00:00" }, { id: "d-2", state: "active", max_expires_at: "2027-05-01T09:00:00+00:00" }] } };
      }
      if (url === "/api/v1/me/owner-workflows") {
        return { status: 200, body: { workflows: [{ workflow: "weekly", title: "Wochenbericht" }, { workflow: "../bad", title: "x" }] } };
      }
      return undefined;
    });
    render(<MePage lang="de" csrf={CSRF} fetcher={fetcher} />);
    const link = await screen.findByRole("link", { name: "Wochenbericht" });
    expect(link.getAttribute("href")).toBe("/workflows/weekly/edit");
    expect(screen.queryByRole("link", { name: "x" })).toBeNull();
    expect(screen.getByText("Erteilt, gilt höchstens bis 1. Mai 2027.")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Vollmacht erneuern" }).getAttribute("href")).toBe("/delegation");
  });

  it("offers the grant when there is no delegation and no workflow uses it", async () => {
    const { fetcher } = server((url) => {
      if (url === "/api/v1/me/settings") {
        return { status: 200, body: SETTINGS };
      }
      if (url === "/api/v1/me/delegations") {
        return { status: 200, body: { delegations: [] } };
      }
      if (url === "/api/v1/me/owner-workflows") {
        return { status: 200, body: { workflows: [] } };
      }
      return undefined;
    });
    render(<MePage lang="de" csrf={CSRF} fetcher={fetcher} />);
    expect(await screen.findByText("Kein Ablauf startet von selbst unter Ihrem Konto.")).toBeTruthy();
    expect(screen.getByText(/Sie haben keine Vollmacht erteilt/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Vollmacht erteilen" }).getAttribute("href")).toBe("/delegation");
  });

  it("names Mein Bereich of the platform when the platform decides the channels", async () => {
    const { fetcher } = server(() => ({ status: 200, body: { groups: { deputies: { count: 0 } } } }));
    render(<MePage lang="en" csrf={CSRF} fetcher={fetcher} />);
    expect(await screen.findByText("You choose your channels in My area of the platform.")).toBeTruthy();
  });
});
