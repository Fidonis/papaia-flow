// The console of a running delivery (FLO-01-A1, A4, A5, A6): the built image
// behind the edge of the standalone edition or the proxy of the platform,
// signing in at the identity provider of that installation (Keycloak's form).
// `make console-e2e-delivery` with FLOW_DELIVERY_URL, FLOW_DELIVERY_USER,
// FLOW_DELIVERY_PASSWORD and FLOW_DELIVERY_NAME of a person with a flow-* role
// and no pending action at the identity provider.
import { expect, test } from "@playwright/test";

const USER = process.env.FLOW_DELIVERY_USER ?? "";
const PASSWORD = process.env.FLOW_DELIVERY_PASSWORD ?? "";
const NAME = process.env.FLOW_DELIVERY_NAME ?? "";

test.skip(!USER || !PASSWORD || !NAME, "no person of the installation (FLOW_DELIVERY_USER, _PASSWORD, _NAME)");

test("a person signs in, sees the overview with her name and signs out", async ({ page, context, baseURL }) => {
  const authorize: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/protocol/openid-connect/auth?")) {
      authorize.push(request.url());
    }
  });
  await page.goto("/");
  await page.locator("#username").fill(USER);
  await page.locator("#password").fill(PASSWORD);
  await page.locator("#kc-login").click();

  // The overview of the console in the kit frame, served by the image.
  await expect(page.getByText(`Angemeldet als ${NAME}`)).toBeVisible();
  await expect(page.getByText(`Kontomenü für ${NAME}`, { exact: true })).toBeVisible();
  const asked = new URL(authorize[0] ?? "");
  expect(asked.searchParams.get("client_id")).toBe("flow-console");
  expect(asked.searchParams.get("code_challenge_method")).toBe("S256");

  // FLO-01-A4: no token where a script can read it.
  const stores = await page.evaluate(async () => ({
    local: Object.keys(localStorage).length,
    session: Object.keys(sessionStorage).length,
    databases: (await indexedDB.databases()).length,
    cookie: document.cookie,
  }));
  expect(stores).toEqual({ local: 0, session: 0, databases: 0, cookie: "" });
  const own = await context.cookies(baseURL ?? "");
  expect(own.map((c) => c.name)).toEqual(["__Host-flow_session"]);
  // The session answer of the console names her and her roles and holds no token.
  const session = await page.request.get("/auth/session");
  expect(session.status()).toBe(200);
  const who = await session.json();
  expect(who.name).toBe(NAME);
  expect(Array.isArray(who.roles) && who.roles.length > 0).toBe(true);
  for (const field of ["access_token", "id_token", "refresh_token"]) {
    expect(who).not.toHaveProperty(field);
  }
  const values: unknown[] = Object.values(who).flat();
  expect(values.filter((v) => typeof v === "string" && v.startsWith("eyJ"))).toEqual([]);
  // flow-api through the gateway answers with the session's token.
  const summary = await page.request.get("/api/v1/me/tasks/summary");
  expect(summary.status()).toBe(200);
  expect(Object.keys(await summary.json())).toEqual(expect.arrayContaining(["open", "overdue", "revision"]));

  // FLO-01-A5: after signing out the old session gets 401 and the sign-in.
  await page.getByText(`Kontomenü für ${NAME}`, { exact: true }).click();
  await page.getByRole("button", { name: "Abmelden" }).click();
  await expect(page.getByText(/^Sie sind abgemeldet\./)).toBeVisible();
  await context.addCookies(own);
  expect((await page.request.get("/auth/session")).status()).toBe(401);
  expect((await page.request.get("/api/v1/me/tasks/summary")).status()).toBe(401);
  await page.goto("/workflows");
  await expect(page.locator("#username")).toBeVisible();
});
