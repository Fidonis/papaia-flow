// The task page of a running delivery (FL-08, FLO-09-A1; FLOW-111): the
// person of delivery.spec.ts opens an approval waiting for her, sees its
// outcomes as "Genehmigen" (primary) and "Ablehnen" (secondary), whichever
// spelling the definition uses (the approval block's approve/reject or
// approved/rejected), and decides it by clicking "Genehmigen".
// `make console-e2e-delivery` with the settings of delivery.spec.ts and
// FLOW_DELIVERY_APPROVAL: the task id of an approval assigned to that person
// in a run another person started (for example a run of the acceptance's
// waiting workflow). The test decides the task. FLOW_DELIVERY_SHOTS keeps the
// screenshots (default test-results/delivery-shots).
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";

const USER = process.env.FLOW_DELIVERY_USER ?? "";
const PASSWORD = process.env.FLOW_DELIVERY_PASSWORD ?? "";
const APPROVAL = process.env.FLOW_DELIVERY_APPROVAL ?? "";
const SHOTS = process.env.FLOW_DELIVERY_SHOTS ?? "test-results/delivery-shots";

test.skip(!USER || !PASSWORD, "no person of the installation (FLOW_DELIVERY_USER, _PASSWORD)");
test.skip(!/^[0-9]{1,18}$/.test(APPROVAL), "no approval waiting for the person (FLOW_DELIVERY_APPROVAL)");

async function shoot(page: Page, name: string): Promise<void> {
  mkdirSync(SHOTS, { recursive: true });
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: width === 1440 ? 900 : 844 });
    await page.screenshot({ path: join(SHOTS, `${name}-${width}.png`), fullPage: true });
  }
  await page.setViewportSize({ width: 1440, height: 900 });
}

test("the task page shows Genehmigen as the primary action and clicking it decides the task", async ({ page }) => {
  const sent: unknown[] = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && new URL(request.url()).pathname === "/auth/decision") {
      sent.push(request.postDataJSON());
    }
  });
  await page.goto(`/tasks/approvals/${APPROVAL}`);
  await page.locator("#username").fill(USER);
  await page.locator("#password").fill(PASSWORD);
  await page.locator("#kc-login").click();

  const approve = page.getByRole("button", { name: "Genehmigen", exact: true });
  await expect(approve).toBeVisible();
  await expect(approve).toHaveAttribute("data-pk-variant", "primary");
  await expect(page.getByRole("button", { name: "Ablehnen", exact: true })).toHaveAttribute("data-pk-variant", "secondary");
  for (const raw of ["approve", "approved", "reject", "rejected"]) {
    await expect(page.getByRole("button", { name: raw, exact: true })).toHaveCount(0);
  }
  await shoot(page, "task-outcomes");

  await approve.click();
  await expect(page.getByText("Erledigt. Der Lauf geht weiter.")).toBeVisible();
  expect(sent).toHaveLength(1);
  expect(sent[0]).toMatchObject({ task: Number(APPROVAL) });
  expect(["approve", "approved"]).toContain((sent[0] as { outcome?: string }).outcome);
});
