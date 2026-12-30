// The administration pages (FLOW-063; FLO-12-A1, A3, A5) against the
// stand-in API of e2e/server.py. Dana administers Flow, Anna builds, Ben has
// no administration role. flow-api's own checks (four eyes on a connection,
// rights on every request) are its database tests.
import { spawnSync } from "node:child_process";
import { expect, test, type Browser, type Page } from "@playwright/test";

/** A picked block opens its settings; the test goes on in the canvas. */
async function closeSettings(page: Page): Promise<void> {
  const side = page.locator(".flow-editor-side");
  await expect(side).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(side).toBeHidden();
}

const SECRET = "e2e-secret-4f1d9b"; // test value only
const ADMIN_PAGES = ["/admin/connections", "/admin/settings", "/admin/settings/services", "/admin/emergency-stop", "/admin/audit"];

async function signIn(page: Page, path: string, who: string): Promise<void> {
  await page.goto(path);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: who }).click();
}

/** Every answer the browser receives on `page`, as text. */
function recordAnswers(page: Page): string[] {
  const seen: string[] = [];
  page.on("response", (response) => {
    void response
      .text()
      .then((body) => seen.push(`${response.url()}\n${body}`))
      .catch(() => undefined);
  });
  return seen;
}

async function personPage(browser: Browser, path: string, who: string): Promise<{ page: Page; seen: string[] }> {
  const context = await browser.newContext({ locale: "de-DE" });
  const page = await context.newPage();
  const seen = recordAnswers(page);
  await signIn(page, path, who);
  return { page, seen };
}

test("FLO-12-A1: Dana creates a connection with a secret and shares it; Anna chooses it in the editor; the secret is in no answer", async ({
  browser,
}) => {
  const dana = await personPage(browser, "/admin/connections", "Dana Dietrich");
  await expect(dana.page.getByRole("heading", { level: 1, name: "Verbindungen" })).toBeVisible();
  await dana.page.locator("#c-name").fill("crm-read");
  await dana.page.getByLabel("Anbieter", { exact: true }).fill("http");
  await dana.page.getByLabel("Vertrag", { exact: true }).fill("http@1");
  await dana.page.getByLabel("Ziele", { exact: true }).fill("crm.example.org:443");
  await dana.page.locator("#c-folder").fill("/personal");
  await dana.page.getByRole("button", { name: "Anlegen" }).click();
  await expect(dana.page.getByRole("cell", { name: "crm-read" })).toBeVisible();

  await dana.page.getByLabel("Teilen mit", { exact: true }).selectOption("person");
  await dana.page.getByLabel("Gruppe oder Person", { exact: true }).fill("u-anna");
  await dana.page.getByRole("button", { name: "Teilen" }).click();
  await expect(dana.page.getByRole("cell", { name: "u-anna" })).toBeVisible();

  await dana.page.getByLabel("Name des Geheimnisses", { exact: true }).fill("token");
  const value = dana.page.getByLabel("Wert", { exact: true });
  await expect(value).toHaveAttribute("type", "password");
  await value.fill(SECRET);
  await dana.page.getByRole("button", { name: "Geheimnis speichern" }).click();
  await expect(dana.page.getByText("Gespeichert.").last()).toBeVisible();
  await expect(value).toHaveValue("");
  await dana.page.reload();
  await expect(dana.page.getByRole("cell", { name: "crm-read" })).toBeVisible();

  const anna = await personPage(browser, "/workflows/new", "Anna Albrecht");
  await anna.page.getByLabel("Titel", { exact: true }).fill("Kundenabgleich");
  await anna.page.getByLabel("Ordner", { exact: true }).selectOption("/personal");
  await anna.page.getByRole("button", { name: "Ablauf anlegen" }).click();
  await anna.page.getByRole("button", { name: "Auslöser einfügen" }).click();
  await anna.page.getByRole("dialog", { name: "Baustein wählen" }).getByRole("button", { name: "Formular" }).click();
  await closeSettings(anna.page);
  await anna.page.getByRole("button", { name: "Schritt nach Formular einfügen" }).click();
  // A step of the connection's provider: only it offers the connection (FLOW-REL-CONNECTION-PROVIDER).
  await anna.page.getByRole("dialog", { name: "Baustein wählen" }).getByRole("button", { name: "Aus einer API lesen" }).click();
  await closeSettings(anna.page);
  await anna.page.getByRole("button", { name: "Aktionen für Aus einer API lesen" }).click();
  await anna.page.getByRole("menuitem", { name: "Einstellungen …" }).click();
  const choice = anna.page.getByLabel("Verbindung", { exact: true });
  await expect(choice.locator("option")).toHaveText(["Keine Verbindung", "crm-read"]);
  await choice.selectOption("crm-read");
  const saved = anna.page.waitForResponse((r) => r.request().method() === "PUT" && r.url().endsWith("/workflows/kundenabgleich/draft"));
  await anna.page.getByRole("button", { name: "Übernehmen" }).click();
  expect(JSON.parse(String((await saved).request().postData()))).toMatchObject({ definition: expect.stringContaining('"connection":"crm-read"') });

  // The test value is in no answer of the run and on no page.
  for (const page of [dana.page, anna.page]) {
    expect(await page.content()).not.toContain(SECRET);
  }
  const answers = [...dana.seen, ...anna.seen];
  expect(answers.length).toBeGreaterThan(10);
  expect(answers.filter((a) => a.includes(SECRET))).toEqual([]);
});

test("FLO-12-A3: the services page shows the states of the diagnosis command for a stand-in with one failing service", async ({ page }) => {
  const env = {
    ...process.env,
    PAPAIA_MODE: "standalone",
    FLOW_LLM_GATEWAY_URL: "http://127.0.0.1:63139/v1",
    FLOW_LLM_GATEWAY_KEY_FILE: "/run/secrets/gateway-key",
  };
  const run = spawnSync("uv", ["run", "--locked", "flow-doctor", "--services"], { env, encoding: "utf-8" });
  expect(run.status).toBe(1); // one service is disturbed
  const report = JSON.parse(run.stdout.trim().split("\n").at(-1) ?? "{}") as {
    services: { name: { de: string }; state: string; reason?: { de: string } }[];
  };
  const states: Record<string, string> = {
    connected: "Angebunden",
    not_connected: "Nicht angebunden",
    not_configured: "Nicht eingerichtet",
    absent: "Nicht vorhanden",
    disturbed: "Gestört",
  };
  const wanted = report.services.map((s) => [s.name.de, states[s.state], s.reason?.de ?? "–"]);
  expect(wanted.filter((row) => row[1] === "Gestört")).toEqual([["Modell-Gateway", "Gestört", "Die Adresse antwortet nicht"]]);

  await signIn(page, "/admin/settings/services", "Dana Dietrich");
  await expect(page.getByRole("heading", { level: 1, name: "Angebundene Dienste" })).toBeVisible();
  await expect(page.locator('nav.pk-nav a[aria-current="page"]')).toHaveAttribute("href", "/admin/settings");
  const rows = page.locator("table tbody tr");
  await expect(rows).toHaveCount(wanted.length);
  const shown = await rows.evaluateAll((trs) => trs.map((tr) => [...tr.querySelectorAll("td")].map((td) => td.textContent?.trim() ?? "")));
  expect(shown).toEqual(wanted);
});

test("PLT-63-A5: Not-Aus is the first entry of Verwaltung", async ({ page }) => {
  await signIn(page, "/admin/emergency-stop", "Dana Dietrich");
  await expect(page.getByRole("heading", { level: 1, name: "Not-Aus" })).toBeVisible();
  const group = page.locator("nav.pk-nav").getByRole("link", { name: "Not-Aus" });
  await expect(group).toHaveAttribute("href", "/admin/emergency-stop");
  const admin = await page
    .locator("nav.pk-nav a[href^='/admin/']")
    .evaluateAll((links) => links.map((a) => a.getAttribute("href")));
  expect(admin[0]).toBe("/admin/emergency-stop");
});

test("FLO-12-A5: Ben without the administration role gets Kein Zugang on every admin address and 403 from the API", async ({ page }) => {
  await signIn(page, "/", "Ben Berger");
  await expect(page.locator("nav.pk-nav a[href^='/admin/']")).toHaveCount(0);
  for (const path of ADMIN_PAGES) {
    await page.goto(path);
    await expect(page.getByRole("alert").getByRole("heading", { name: "Kein Zugang" })).toBeVisible();
  }
  for (const path of ["/api/v1/admin/connections", "/api/v1/admin/settings", "/api/v1/admin/emergency-stop", "/api/v1/audit"]) {
    const answer = await page.request.get(path);
    expect(answer.status(), path).toBe(403);
  }
});
