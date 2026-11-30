// The outcomes of the editor's approval block on the task page (FL-08,
// FLO-09-A1; FLOW-111) against the stand-in API of e2e/server.py: approval 9
// carries the outcomes the planner writes, approve/reject, and is assigned to
// Ben. The page names them "Genehmigen" (primary) and "Ablehnen" (secondary,
// not red); clicking "Genehmigen" decides the task with the value approve.
// Screenshots at 1440 × 900 and 390 × 844 in both themes go to
// FLOW_E2E_SHOTS (default test-results/outcome-shots).
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";

const SHOTS = process.env.FLOW_E2E_SHOTS ?? "test-results/outcome-shots";
const SIZES = [
  { width: 1440, height: 900 },
  { width: 390, height: 844 },
] as const;

async function shoot(page: Page, name: string): Promise<void> {
  mkdirSync(SHOTS, { recursive: true });
  for (const size of SIZES) {
    await page.setViewportSize(size);
    await page.screenshot({ path: join(SHOTS, `${name}-${size.width}.png`), fullPage: true });
  }
  await page.setViewportSize(SIZES[0]);
}

/** The text and background colour of a button as the browser draws it. */
async function colours(page: Page, name: string): Promise<{ color: string; background: string }> {
  return page.getByRole("button", { name, exact: true }).evaluate((b) => {
    const style = getComputedStyle(b);
    return { color: style.color, background: style.backgroundColor };
  });
}

/** True for a colour whose red channel clearly dominates (a "danger" red). */
function reddish(rgb: string): boolean {
  const [r = 0, g = 0, b = 0] = (rgb.match(/\d+/g) ?? []).map(Number);
  return r > 150 && r > g * 1.6 && r > b * 1.6;
}

for (const theme of ["light", "dark"] as const) {
  test(`the approval block's outcomes read Genehmigen and Ablehnen (${theme})`, async ({ browser }) => {
    const context = await browser.newContext({ colorScheme: theme, locale: "de-DE", viewport: SIZES[0] });
    const page = await context.newPage();
    await page.goto("/tasks/approvals/9");
    await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
    await page.getByRole("button", { name: "Ben Berger" }).click();
    await expect(page.getByRole("heading", { name: "Urlaub freigeben" })).toBeVisible();

    const actions = page.locator("main form button");
    await expect(actions).toHaveText(["Genehmigen", "Ablehnen"]);
    await expect(page.getByRole("button", { name: "approve", exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "reject", exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Genehmigen" })).toHaveAttribute("data-pk-variant", "primary");
    await expect(page.getByRole("button", { name: "Ablehnen" })).toHaveAttribute("data-pk-variant", "secondary");
    const reject = await colours(page, "Ablehnen");
    expect(reddish(reject.color) || reddish(reject.background)).toBe(false);
    await shoot(page, `task-outcomes-${theme}`);
    await context.close();
  });
}

test("clicking Genehmigen decides the task of the approval block", async ({ page }) => {
  const sent: unknown[] = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && new URL(request.url()).pathname === "/auth/decision") {
      sent.push(request.postDataJSON());
    }
  });
  await page.goto("/tasks/approvals/9");
  await page.getByRole("button", { name: "Ben Berger" }).click();
  await page.getByRole("button", { name: "Genehmigen" }).click();
  await expect(page.getByText("Erledigt. Der Lauf geht weiter.")).toBeVisible();
  expect(new URL(page.url()).pathname).toBe("/tasks/approvals/9");
  // The value of the definition went to flow-api, not the label.
  expect(sent).toHaveLength(1);
  expect(sent[0]).toMatchObject({ task: 9, outcome: "approve" });

  // Decided once, a second decision is refused.
  await page.goto("/tasks/approvals/9");
  await page.getByRole("button", { name: "Genehmigen" }).click();
  await expect(page.locator('[role="alert"].pk-alert')).toContainText("Sie haben diese Freigabe schon entschieden.");
});
