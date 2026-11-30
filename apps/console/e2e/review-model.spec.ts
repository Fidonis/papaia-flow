// The review of a version marks the steps that depend on a model answer
// (FLO-45-A9, ADR 0159) against the stand-in API of e2e/server.py: release 21
// of Anna reads the answer of "Rechnung lesen" in a branch and in a
// notification, release 22 has no model step. The marked steps come from
// flow-api's own check of the definition.
import { expect, test, type Page } from "@playwright/test";

async function openReview(page: Page, release: number): Promise<void> {
  await page.goto(`/tasks/releases/${release}`);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: "Ben Berger" }).click();
  await expect(page.getByRole("heading", { name: "Was ändert sich" })).toBeVisible();
}

test("Ben sees the model-dependent steps with the notice before he decides", async ({ page }) => {
  await openReview(page, 21);
  const card = page.getByRole("article", { name: "Modellabhängige Schritte" });
  await expect(card).toBeVisible();
  const note = card.locator('.pk-alert[role="note"][data-pk-tone="warning"]');
  await expect(note).toContainText("Antwort eines Modells");
  await expect(note.locator("svg.pk-icon")).toHaveAttribute("aria-hidden", "true");
  const rows = card.getByRole("list", { name: "Modellabhängige Schritte" }).getByRole("listitem");
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(0)).toContainText("Ergebnis prüfen");
  await expect(rows.nth(1)).toContainText("Buchhaltung informieren");
  for (const row of [rows.nth(0), rows.nth(1)]) {
    await expect(row).toContainText("Antwort von: Rechnung lesen");
    await expect(row.locator(".pk-badge")).toHaveText("modellabhängig");
  }
  // The model step itself and the fixed end are not marked.
  await expect(card).not.toContainText("Abschließen");
  // The notice comes before the decision.
  await expect(page.getByRole("button", { name: "Freigeben" })).toBeVisible();
  const order = await page.evaluate(() => {
    const notice = document.querySelector("#review-model");
    const button = Array.from(document.querySelectorAll("button")).find((b) => b.textContent === "Freigeben");
    return notice !== null && button !== undefined && (notice.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;
  });
  expect(order).toBe(true);
});

test("a version without a model step shows no model notice", async ({ page }) => {
  await openReview(page, 22);
  await expect(page.getByText("Erste Version des Ablaufs.")).toBeVisible();
  await expect(page.getByRole("article", { name: "Modellabhängige Schritte" })).toHaveCount(0);
  await expect(page.getByText("modellabhängig")).toHaveCount(0);
});
