// Approvals decided in the console (FLO-09-A1, FLO-10-A4; SE-48 b, ADR 0147)
// against the test issuer and the stand-in API of e2e/server.py: Anna started
// the run of approval 7, which is assigned to Anna and Ben. The console asks
// the issuer for flow:approval.decide for one decision only; the session never
// carries the scope.
import { expect, test, type Page } from "@playwright/test";

// FLOW_E2E_CONSOLE_PORT and FLOW_E2E_ISSUER_PORT move both servers (playwright.config.ts).
const ISSUER = `http://127.0.0.1:${process.env.FLOW_E2E_ISSUER_PORT ?? "63131"}`;
const CONSOLE = `http://localhost:${process.env.FLOW_E2E_CONSOLE_PORT ?? "63130"}`;
const DECIDE = "flow:approval.decide";

/** Scopes of every authorization request of the page, in order. */
function scopesAsked(page: Page): string[][] {
  const asked: string[][] = [];
  page.on("request", (request) => {
    if (request.url().startsWith(ISSUER + "/authorize?")) {
      asked.push((new URL(request.url()).searchParams.get("scope") ?? "").split(" "));
    }
  });
  return asked;
}

async function openApproval(page: Page, person: "Anna Albrecht" | "Ben Berger"): Promise<void> {
  await page.goto("/tasks/approvals/7");
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: person }).click();
  await expect(page.getByRole("heading", { name: "Bestellung freigeben" })).toBeVisible();
}

test("Anna's approval of the run she started is refused with the catalogue's words", async ({ page }) => {
  const asked = scopesAsked(page);
  await openApproval(page, "Anna Albrecht");
  await page.getByRole("button", { name: "Genehmigen" }).click();
  // FLOW-APPROVAL-SELF, in German, on the page she sees; the page stays.
  // The page's alert; the frame keeps an empty live region of its own.
  const alert = page.locator('[role="alert"].pk-alert');
  await expect(alert).toContainText("Den eigenen Lauf geben Sie nicht frei.");
  await expect(alert).toContainText("Bitten Sie eine andere zugewiesene Person.");
  await expect(page.getByRole("button", { name: "Genehmigen" })).toBeVisible();
  // The sign-in asked without the scope, the decision with it.
  expect(asked.map((s) => s.includes(DECIDE))).toEqual([false, true]);
  // The result was read once; the address keeps no id and no code.
  expect(new URL(page.url()).search).toBe("");
});

test("Ben approves with a comment in the console; the decision token is used for that call only", async ({ page, context }) => {
  const asked = scopesAsked(page);
  await openApproval(page, "Ben Berger");
  // FLO-09-A1: the console asks for a reason before it sends a rejection.
  await page.getByRole("button", { name: "Ablehnen" }).click();
  await expect(page.getByText("Bitte begründen Sie die Ablehnung im Kommentar.")).toBeVisible();
  expect(asked).toHaveLength(1);
  await page.getByLabel("Kommentar (Pflicht bei Ablehnung)", { exact: true }).fill("Passt so, bitte bestellen.");
  await page.getByRole("button", { name: "Genehmigen" }).click();
  await expect(page.getByText("Erledigt. Der Lauf geht weiter.")).toBeVisible();
  expect(new URL(page.url()).pathname).toBe("/tasks/approvals/7");
  expect(new URL(page.url()).search).toBe("");
  // Single sign-on: Ben signed in once, the decision needed no form.
  expect(asked.map((s) => s.includes(DECIDE))).toEqual([false, true]);

  // Nothing a script can read holds a token; the only cookie of the console
  // is the session cookie (PLT-29-A2).
  const stores = await page.evaluate(() => ({
    local: Object.keys(localStorage).length,
    session: Object.keys(sessionStorage).length,
    cookie: document.cookie,
  }));
  expect(stores).toEqual({ local: 0, session: 0, cookie: "" });
  const cookies = await context.cookies(CONSOLE);
  expect(cookies.map((c) => c.name)).toEqual(["__Host-flow_session"]);
  // The session goes on with its own token, which the API still accepts:
  // the decision scope never entered it.
  expect((await page.request.get("/api/v1/me/tasks/summary")).status()).toBe(200);

  // The run went on; its view names Ben's decision with his comment.
  await page.goto("/runs/42");
  const decisions = page.getByRole("region", { name: "Entscheidungen" });
  await expect(decisions).toContainText("genehmigt");
  await expect(decisions).toContainText("Passt so, bitte bestellen.");

  // Once decided, a second decision is refused in the catalogue's words.
  await page.goto("/tasks/approvals/7");
  await page.getByRole("button", { name: "Genehmigen" }).click();
  await expect(page.locator('[role="alert"].pk-alert')).toContainText("Sie haben diese Freigabe schon entschieden.");
});

test("FLO-09-A4: Ben finds the escalated approval with its original due date", async ({ page }) => {
  await page.goto("/tasks");
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: "Ben Berger" }).click();
  const task = page.getByRole("link", { name: "Eskaliert: Freigabe im Ablauf „purchase“" });
  await expect(task).toBeVisible();
  await task.click();
  await expect(page.getByRole("heading", { name: "Rechnung freigeben" })).toBeVisible();
  await expect(page.getByText("Eskaliert", { exact: true })).toBeVisible();
  await expect(page.getByText("Ursprünglich fällig")).toBeVisible();
  await expect(page.locator("time").first()).toHaveAttribute("datetime", /^2026-12-02T/);
});

test("FLO-09-A5: an approval address without a session asks for the sign-in first", async ({ page }) => {
  await page.goto("/tasks/approvals/7");
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Genehmigen" })).toHaveCount(0);
});
