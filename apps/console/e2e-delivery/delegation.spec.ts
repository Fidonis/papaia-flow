// The grant page of the delegation flow.run in a browser (FLO-27, FLO-29;
// ADR 0139 with its addendum FLOW-107): against a running delivery, a
// person signed in at the console opens /delegation, clicks "Vollmacht
// erteilen", confirms with the password at the identity provider and the
// grant is recorded. The browser itself sends the POST of the form, so its
// Origin is the one the page lets the browser send (Referrer-Policy), never
// one set by hand. A form of another site posting to the page is refused
// and grants nothing.
// `make console-e2e-delivery` with the settings of delivery.spec.ts;
// FLOW_DELIVERY_FORM (optional) names the form of an active workflow with an
// approval step: after the grant the person sends it and the run waits for
// the approval instead of failing for a missing delegation.
import { expect, test, type APIRequestContext, type Page, type Request } from "@playwright/test";

const USER = process.env.FLOW_DELIVERY_USER ?? "";
const PASSWORD = process.env.FLOW_DELIVERY_PASSWORD ?? "";
const NAME = process.env.FLOW_DELIVERY_NAME ?? "";
const FORM = process.env.FLOW_DELIVERY_FORM ?? "";
// A second origin that is not the installation; the browser never asks a
// resolver for it, the test answers its page itself.
const CROSS_SITE = "https://cross-site.invalid";

test.skip(!USER || !PASSWORD || !NAME, "no person of the installation (FLOW_DELIVERY_USER, _PASSWORD, _NAME)");

type Grant = { status: number; origin: string | undefined };

/** POST /delegation as the browser sent it: status and Origin only. */
async function grants(page: Page, into: Grant[]): Promise<void> {
  page.on("requestfinished", async (request: Request) => {
    if (request.method() !== "POST" || new URL(request.url()).pathname !== "/delegation") {
      return;
    }
    const headers = await request.allHeaders();
    const response = await request.response();
    into.push({ status: response?.status() ?? 0, origin: headers["origin"] });
  });
}

async function signIn(page: Page): Promise<void> {
  await page.goto("/");
  await page.locator("#username").fill(USER);
  await page.locator("#password").fill(PASSWORD);
  await page.locator("#kc-login").click();
  await expect(page.getByText(`Angemeldet als ${NAME}`)).toBeVisible();
}

type Delegation = { id: string; purposes: string[]; state: string; granted_at: string };

async function delegations(request: APIRequestContext): Promise<Delegation[]> {
  const answer = await request.get("/api/v1/me/delegations");
  expect(answer.status()).toBe(200);
  return ((await answer.json()) as { delegations: Delegation[] }).delegations;
}

test("a person grants the delegation by clicking on the grant page", async ({ page, baseURL }) => {
  const origin = new URL(baseURL ?? "").origin;
  const seen: Grant[] = [];
  await grants(page, seen);
  await signIn(page);
  const before = new Set((await delegations(page.request)).map((d) => d.id));

  const card = await page.goto("/delegation");
  expect(card?.status()).toBe(200);
  await expect(page.getByRole("heading", { name: "Vollmacht für Ihre Abläufe" })).toBeVisible();
  await page.getByRole("button", { name: "Vollmacht erteilen" }).click();

  // From the browser's network log: the click posted the card's form with
  // the public origin and was answered with the way to the identity provider.
  await expect.poll(() => seen.length).toBe(1);
  expect(seen).toEqual([{ status: 303, origin }]);
  // The page lets the browser send its origin with the form.
  expect(card?.headers()["referrer-policy"]).toBe("same-origin");

  // The one password prompt of the grant, at the identity provider: its
  // re-authentication form names the person and asks for the password only.
  await expect(page.locator("#password")).toBeVisible();
  const name = page.locator("#username");
  if ((await name.count()) > 0 && (await name.isEditable())) {
    await name.fill(USER);
  }
  await page.locator("#password").fill(PASSWORD);
  await page.locator("#kc-login").click();
  await expect(page.getByRole("status")).toContainText(/^Vollmacht erteilt bis /);
  expect(seen).toHaveLength(1);

  // The grant is recorded for the person.
  const fresh = (await delegations(page.request)).filter((d) => !before.has(d.id));
  expect(fresh).toHaveLength(1);
  expect(fresh[0]).toMatchObject({ purposes: ["flow.run"], state: "active" });

  if (FORM) {
    // A run that waits for a person now runs in her name.
    await page.goto("/forms");
    await page.getByRole("link", { name: FORM }).first().click();
    await page.getByRole("button", { name: "Senden" }).click();
    await expect(page.getByText("Gesendet.")).toBeVisible();
    await expect(page.getByText(/FLOW-DELEGATION-REQUIRED|Vollmacht fehlt/)).toHaveCount(0);
    await page.getByRole("link", { name: "Stand des Laufs ansehen" }).click();
    await expect(page).toHaveURL(/\/runs\/\d+$/);
    const run = new URL(page.url()).pathname.split("/").pop() ?? "";
    const answer = await page.request.get(`/api/v1/runs/${run}`);
    expect(answer.status()).toBe(200);
    const body = JSON.stringify(await answer.json());
    expect(body).not.toContain("FLOW-DELEGATION-REQUIRED");
  }
});

test("a form of another site posting to the grant page grants nothing", async ({ page, baseURL }) => {
  const origin = new URL(baseURL ?? "").origin;
  const seen: Grant[] = [];
  await grants(page, seen);
  await signIn(page);
  const before = await delegations(page.request);

  // A page on a second origin submits a grant form for the signed-in person.
  await page.route(`${CROSS_SITE}/**`, (route) =>
    route.fulfill({
      status: 200,
      contentType: "text/html; charset=utf-8",
      body:
        `<!doctype html><html><body><form id="f" method="post" action="${origin}/delegation">` +
        '<input type="hidden" name="action" value="grant"></form>' +
        '<script>document.getElementById("f").submit();</script></body></html>',
    }),
  );
  const refused = page.waitForResponse(
    (response) => response.request().method() === "POST" && new URL(response.url()).pathname === "/delegation",
  );
  await page.goto(`${CROSS_SITE}/grant`);
  expect((await refused).status()).toBe(403);
  await expect(page.getByText("Diese Anfrage kommt nicht von der Erteilungsseite.")).toBeVisible();
  await expect.poll(() => seen.length).toBe(1);
  expect(seen).toEqual([{ status: 403, origin: CROSS_SITE }]);

  // No way to the identity provider and no grant.
  expect(new URL(page.url()).origin).toBe(origin);
  await page.goto("/");
  expect(await delegations(page.request)).toEqual(before);
});
