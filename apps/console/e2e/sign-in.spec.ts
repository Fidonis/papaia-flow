// Sign-in of persons to the console through flow-api (FLO-01-A1, A3, A4, A5;
// PLT-29-A2) and the kit frame around it (FLO-02, PLT-28; ADR 0148) against
// the test issuer of e2e/server.py.
import { expect, test, type Page } from "@playwright/test";

// FLOW_E2E_CONSOLE_PORT and FLOW_E2E_ISSUER_PORT move both servers (playwright.config.ts).
const ISSUER = `http://127.0.0.1:${process.env.FLOW_E2E_ISSUER_PORT ?? "63131"}`;
const CONSOLE = `http://localhost:${process.env.FLOW_E2E_CONSOLE_PORT ?? "63130"}`;
// A route of flow-api every person with a flow role may read (FLO-01-A3, A5).
const SUMMARY = "/api/v1/me/tasks/summary";

async function signOutFromTheAccountMenu(page: Page): Promise<void> {
  await page.getByText("Kontomenü für Anna Albrecht").click();
  await page.getByRole("button", { name: "Abmelden" }).click();
}

async function signIn(page: Page, person: "Anna Albrecht" | "Carla Conrad", path = "/"): Promise<string[]> {
  const authorize: string[] = [];
  page.on("request", (request) => {
    if (request.url().startsWith(ISSUER + "/authorize?")) {
      authorize.push(request.url());
    }
  });
  await page.goto(path);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: person }).click();
  return authorize;
}

test("Anna signs in with PKCE S256 and sees her name; no token in the browser", async ({ page, context }) => {
  const authorize = await signIn(page, "Anna Albrecht", "/workflows");
  // Back on the page asked for: the flow library, with her name in the kit
  // frame's account menu (ADR 0148); "Angemeldet als" belongs to the overview.
  await expect(page.getByRole("heading", { level: 1, name: "Abläufe" })).toBeVisible();
  await expect(page.getByText("Kontomenü für Anna Albrecht", { exact: true })).toBeVisible();
  expect(new URL(page.url()).pathname).toBe("/workflows");
  const asked = new URL(authorize[0] ?? "");
  expect(asked.searchParams.get("code_challenge_method")).toBe("S256");
  expect(asked.searchParams.get("client_id")).toBe("flow-console");

  // FLO-01-A4: nothing a script can read holds a token.
  const stores = await page.evaluate(async () => ({
    local: Object.keys(localStorage).length,
    session: Object.keys(sessionStorage).length,
    databases: (await indexedDB.databases()).length,
    cookie: document.cookie,
  }));
  expect(stores).toEqual({ local: 0, session: 0, databases: 0, cookie: "" });

  // PLT-29-A2: the session cookie is HttpOnly, Secure and SameSite.
  const cookies = await context.cookies(CONSOLE);
  expect(cookies.map((c) => c.name)).toEqual(["__Host-flow_session"]);
  expect(cookies[0]).toMatchObject({ httpOnly: true, secure: true, sameSite: "Lax", path: "/" });
  expect(cookies[0]?.value).not.toMatch(/^eyJ/);
  expect(page.url()).not.toMatch(/code=|token/);

  // The console's session answer names her and holds no token; flow-api
  // answers through the gateway with the session's token.
  const session = await page.request.get("/auth/session");
  expect(session.status()).toBe(200);
  const who = await session.json();
  expect(who).toMatchObject({ name: "Anna Albrecht", roles: expect.arrayContaining([expect.stringMatching(/^flow-/)]) });
  for (const field of ["access_token", "id_token", "refresh_token"]) {
    expect(who).not.toHaveProperty(field);
  }
  expect(JSON.stringify(who)).not.toContain("eyJ");
  const api = await page.request.get(SUMMARY);
  expect(api.status()).toBe(200);
  expect(Object.keys(await api.json())).toEqual(expect.arrayContaining(["open", "overdue", "revision"]));

  // FLO-01-A2 in small: a second sign-in uses the issuer session, no form.
  await context.clearCookies({ domain: "localhost" });
  await page.goto("/");
  await expect(page.getByText("Angemeldet als Anna Albrecht")).toBeVisible();
});

test("signing out ends the session; the old session gets the sign-in page and 401", async ({ page, context }) => {
  await signIn(page, "Anna Albrecht");
  await expect(page.getByText("Angemeldet als Anna Albrecht")).toBeVisible();
  const old = await context.cookies(CONSOLE);
  await signOutFromTheAccountMenu(page);
  // The kit's signed-out page, without frame and data; the address holds no token.
  await expect(page.getByText(/^Sie sind abgemeldet\./)).toBeVisible();
  expect(new URL(page.url()).pathname).toBe("/_kit/signed-out");
  expect(page.url()).not.toMatch(/eyJ|id_token_hint/);
  // flow-api ended the issuer session too: signing in again asks for the form.
  await page.getByRole("link", { name: "Erneut anmelden" }).click();
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();

  await context.addCookies(old);
  expect((await page.request.get("/auth/session")).status()).toBe(401);
  expect((await page.request.get(SUMMARY)).status()).toBe(401);
  await page.goto("/workflows");
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
});

test("signing out elsewhere ends the console session through the back channel", async ({ page }) => {
  await signIn(page, "Anna Albrecht");
  await expect(page.getByText("Angemeldet als Anna Albrecht")).toBeVisible();
  // Another module ends the session at the issuer.
  await page.goto(ISSUER + "/logout");
  await expect(page.getByText("Signed out")).toBeVisible();
  expect((await page.request.get(CONSOLE + "/auth/session")).status()).toBe(401);
  expect((await page.request.get(CONSOLE + SUMMARY)).status()).toBe(401);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
});

test("a person without a flow role sees Kein Zugang and the API answers 403", async ({ page }) => {
  await signIn(page, "Carla Conrad");
  await expect(page.getByRole("heading", { name: "Kein Zugang" })).toBeVisible();
  await expect(page.getByText("Sie haben keinen Zugang zu Flow.")).toBeVisible();
  await expect(page.getByText("Zugang erhalten Sie über IT-Service, Telefon 100.")).toBeVisible();
  await expect(page.getByText(/^Kennung: /)).toBeVisible();
  expect((await page.request.get("/auth/session")).status()).toBe(403);
  expect((await page.request.get(SUMMARY)).status()).toBe(403);
});

test("the frame comes from the kit; the dark appearance is in the first byte", async ({ page }) => {
  await signIn(page, "Anna Albrecht");
  await expect(page.getByText("Angemeldet als Anna Albrecht")).toBeVisible();
  await expect(page.getByRole("heading", { level: 1, name: "Übersicht" })).toBeVisible();
  await expect(page.locator('meta[name="papaia-kit"]')).toHaveCount(1);
  const css = await page.evaluate(() => [...document.styleSheets].map((s) => s.href));
  // The kit's stylesheet comes first; the console's bundle adds only its own
  // layout sheets (editor canvas, submit dialog), no tokens.
  expect(css[0]).toMatch(/\/_kit\/[0-9.]+\/css\/papaia-kit\.css$/);
  expect(css.slice(1)).toEqual(css.slice(1).map(() => expect.stringMatching(/\/assets\/[\w-]+\.css$/)));
  // FLO-02-A1: the tokens in force are the kit's.
  const primary = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue("--pk-color-primary"));
  expect(primary.trim()).not.toBe("");

  await page.getByRole("button", { name: "Dunkler Modus" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  const first = await page.request.get("/");
  expect((await first.text()).split("\n")[1]).toBe('<html lang="de" data-theme="dark">');
  // Nothing of the choice is in browser storage (PLT-28-A3).
  expect(await page.evaluate(() => Object.keys(localStorage).length)).toBe(0);
});

// The kit shell names the switch by the appearance it turns on, also while the
// page follows the system (no stored choice): the console's pages and
// flow-api's own pages (the kit specimen, without the console's bundle) show
// the same label for the same state.
for (const [scheme, label, value] of [
  ["dark", "Heller Modus", "light"],
  ["light", "Dunkler Modus", "dark"],
] as const) {
  test(`with the system setting ${scheme} and no choice the switch reads ${label} on every page`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: scheme });
    await signIn(page, "Anna Albrecht");
    await expect(page.getByText("Angemeldet als Anna Albrecht")).toBeVisible();
    for (const path of ["/", "/workflows", "/_kit/specimen"]) {
      await page.goto(path);
      await expect(page.locator("html")).not.toHaveAttribute("data-theme", /.+/);
      const button = page.locator('form[action="/_kit/appearance"] button[name="appearance"]');
      await expect(button, path).toHaveAccessibleName(label);
      await expect(button, path).toHaveAttribute("value", value);
      await expect(button.locator("use"), path).toHaveAttribute("href", value === "light" ? /#pk-icon-sun$/ : /#pk-icon-moon$/);
    }
  });
}

test("on a phone the menu button reads Menü with the menu symbol", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await signIn(page, "Anna Albrecht");
  for (const path of ["/", "/_kit/specimen"]) {
    await page.goto(path);
    const menu = page.getByRole("button", { name: "Menü", exact: true });
    await expect(menu, path).toBeVisible();
    await expect(menu.locator("use"), path).toHaveAttribute("href", /#pk-icon-menu$/);
    const wide = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
    expect(wide, path).toBe(false);
  }
});
