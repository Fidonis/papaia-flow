import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ServiceAccountsPage, SettingsPage } from "../src/Admin";

afterEach(cleanup);

function answering(status: number, body: unknown) {
  return vi.fn(async () => new Response(JSON.stringify(body), { status }));
}

const ACCOUNTS = {
  service_accounts: [
    {
      account: "svc-flow-hr",
      purpose: "hr",
      responsible: ["P-dana"],
      users: [{ kind: "group", subject: "/flow/hr" }],
      targets: ["archive", "payroll"],
      workflows: [{ workflow: "leave", folder: "hr" }],
    },
    {
      account: "svc-flow-idle",
      purpose: "idle",
      responsible: [],
      users: [],
      targets: [],
      workflows: [],
    },
  ],
};

describe("ServiceAccountsPage", () => {
  it("shows name, purpose, responsible person, allowed targets and workflows per account", async () => {
    const fetcher = answering(200, ACCOUNTS);
    render(<ServiceAccountsPage lang="de" fetcher={fetcher} />);
    const table = await screen.findByRole("table");
    expect(
      within(table)
        .getAllByRole("columnheader")
        .map((c) => c.textContent),
    ).toEqual([
      "Name",
      "Zweck",
      "Verantwortliche Person",
      "Erlaubte Ziele",
      "Nutzende Abläufe",
    ]);
    const rows = within(table).getAllByRole("row").slice(1);
    expect(
      within(rows[0]!)
        .getAllByRole("cell")
        .map((c) => c.textContent),
    ).toEqual(["svc-flow-hr", "hr", "P-dana", "archive, payroll", "leave"]);
    expect(
      within(rows[1]!)
        .getAllByRole("cell")
        .map((c) => c.textContent),
    ).toEqual(["svc-flow-idle", "idle", "–", "–", "–"]);
    expect(fetcher).toHaveBeenCalledWith(
      "/api/v1/admin/service-accounts",
      expect.anything(),
    );
  });

  it("shows Kein Zugang when flow-api refuses", async () => {
    render(
      <ServiceAccountsPage
        lang="de"
        fetcher={answering(403, { code: "FLOW-ACCESS-DENIED" })}
      />,
    );
    const alert = await screen.findByRole("alert");
    expect(within(alert).getByRole("heading").textContent).toBe("Kein Zugang");
    expect(screen.queryByRole("table")).toBeNull();
  });
});

/** The value of a term of a description list. */
function value(term: string): string {
  const dt = screen.getByText(term, { selector: "dt" });
  return dt.nextElementSibling?.textContent ?? "";
}

describe("SettingsPage", () => {
  it("names a person directory that was never filled, also in the suite", async () => {
    const line =
      "Personenverzeichnis: Nicht eingerichtet. Benachrichtigungen erreichen niemanden, und statt Namen stehen Kennungen da.";
    const fetcher = answering(200, {
      connected_services: {
        mode: "suite",
        services: [
          {
            id: "directory",
            state: "not_configured",
            text: { de: line, en: "x" },
          },
        ],
      },
    });
    render(<SettingsPage lang="de" fetcher={fetcher} />);
    expect(await screen.findByText(line)).toBeTruthy();
    expect(
      screen.getByText(
        "Die Dienste der Plattform zeigt die Diagnose der Lieferung.",
      ),
    ).toBeTruthy();
  });

  it("lists the connected services in the page language", async () => {
    const fetcher = answering(200, {
      environment: "prod",
      connected_services: {
        mode: "standalone",
        services: [
          {
            id: "catalog",
            state: "not_connected",
            text: {
              de: "Katalog der Plattform: Nicht angebunden",
              en: "Platform catalog: Not connected",
            },
          },
          {
            id: "model_gateway",
            state: "connected",
            text: {
              de: "Modell-Gateway: Angebunden",
              en: "Model gateway: Connected",
            },
          },
        ],
      },
    });
    render(<SettingsPage lang="en" fetcher={fetcher} />);
    expect(
      await screen.findByRole("heading", { name: "Connected services" }),
    ).toBeTruthy();
    expect(screen.getAllByRole("listitem").map((i) => i.textContent)).toEqual([
      "Platform catalog: Not connected",
      "Model gateway: Connected",
    ]);
    expect(screen.getByText("Your own settings are in My area.")).toBeTruthy();
  });

  it("shows the release settings in force (FLO-58-A2)", async () => {
    const fetcher = answering(200, {
      connected_services: { mode: "standalone", services: [] },
      approvals: { four_eyes: "on", release_at_install: "off" },
    });
    render(<SettingsPage lang="de" fetcher={fetcher} />);
    expect(
      await screen.findByRole("heading", { name: "Freigaben" }),
    ).toBeTruthy();
    expect(value("Vier-Augen-Prinzip")).toBe("an");
    expect(value("Freigabe bei Installation")).toBe("aus");
    expect(
      screen.getByText(
        "Die Einstellungen kommen von der Plattform und vom Betrieb; Flow hat keine eigene.",
      ),
    ).toBeTruthy();
    cleanup();
    render(
      <SettingsPage
        lang="en"
        fetcher={answering(200, {
          connected_services: { mode: "suite", services: [] },
          approvals: { four_eyes: "off", release_at_install: "on" },
        })}
      />,
    );
    await screen.findByText("Four-eyes principle");
    expect(value("Four-eyes principle")).toBe("off");
    expect(value("Release at installation")).toBe("on");
  });

  it("shows four eyes on when the answer names no setting (fail closed)", async () => {
    render(
      <SettingsPage
        lang="de"
        fetcher={answering(200, {
          connected_services: { mode: "suite", services: [] },
          approvals: { four_eyes: "perhaps" },
        })}
      />,
    );
    await screen.findByText("Vier-Augen-Prinzip");
    expect(value("Vier-Augen-Prinzip")).toBe("an");
    expect(value("Freigabe bei Installation")).toBe("aus");
  });

  it("names the diagnosis in the stack and refuses without the administration role", async () => {
    render(
      <SettingsPage
        lang="de"
        fetcher={answering(200, {
          connected_services: { mode: "suite", services: [] },
        })}
      />,
    );
    expect(
      await screen.findByText(
        "Die Dienste der Plattform zeigt die Diagnose der Lieferung.",
      ),
    ).toBeTruthy();
    cleanup();
    render(<SettingsPage lang="de" fetcher={answering(403, {})} />);
    expect((await screen.findByRole("alert")).textContent).toContain(
      "Kein Zugang",
    );
  });
});
