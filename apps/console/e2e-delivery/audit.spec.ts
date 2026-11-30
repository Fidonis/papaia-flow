// The audit log of a standalone delivery names who started a run and who
// decided its approval (FL-37, FLO-52-A1; FLOW-113). One person starts an
// active workflow with a form trigger and an approval step through its form,
// a reviewer decides the approval in the browser, and an administrator
// filters /admin/audit on the run: the region "Audit-Log" names both persons
// with the time.
// `make console-e2e-delivery` with FLOW_DELIVERY_URL (and
// FLOW_DELIVERY_SELF_SIGNED=1 for an installation with its own Flow CA),
// FLOW_AUDIT_FORM (the title of the form in the list of forms) and
// FLOW_AUDIT_{STARTER,REVIEWER,ADMIN}_{USER,PASSWORD,NAME}: the starter may
// start the workflow, the reviewer is an assignee of its approval, the
// administrator holds flow-admin. FLOW_DELIVERY_SHOTS keeps the screenshots
// (default test-results/delivery-shots). editions/standalone/tests/
// test_audit_live.py runs it on a throw-away installation.
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Browser, type Page } from "@playwright/test";

type Who = "STARTER" | "REVIEWER" | "ADMIN";

function person(who: Who): { user: string; password: string; name: string } {
  return {
    user: process.env[`FLOW_AUDIT_${who}_USER`] ?? "",
    password: process.env[`FLOW_AUDIT_${who}_PASSWORD`] ?? "",
    name: process.env[`FLOW_AUDIT_${who}_NAME`] ?? "",
  };
}

const FORM = process.env.FLOW_AUDIT_FORM ?? "";
const SHOTS = process.env.FLOW_DELIVERY_SHOTS ?? "test-results/delivery-shots";

test.skip(
  !FORM || !person("STARTER").user || !person("REVIEWER").user || !person("ADMIN").user,
  "no form and persons (FLOW_AUDIT_FORM, FLOW_AUDIT_{STARTER,REVIEWER,ADMIN}_USER)",
);

function escaped(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** A page of its own for one person, signed in through the identity provider's form. */
async function signIn(browser: Browser, who: Who, path: string): Promise<Page> {
  const context = await browser.newContext({ locale: "de-DE", ignoreHTTPSErrors: process.env.FLOW_DELIVERY_SELF_SIGNED === "1" });
  const page = await context.newPage();
  const { user, password, name } = person(who);
  await page.goto(path);
  await page.locator("#username").fill(user);
  await page.locator("#password").fill(password);
  await page.locator("#kc-login").click();
  await expect(page.getByText(`Kontomenü für ${name}`, { exact: true })).toBeVisible();
  return page;
}

test("the audit log of a run names the person who started it and the person who decided its approval", async ({ browser }) => {
  test.setTimeout(300000);
  // The starter sends the form; every text field gets a short value.
  const starter = await signIn(browser, "STARTER", "/forms");
  await starter.getByRole("link", { name: new RegExp(escaped(FORM)) }).first().click();
  const send = starter.getByRole("button", { name: "Senden" });
  await expect(send).toBeVisible();
  const fields = starter.getByRole("textbox");
  for (let i = 0; i < (await fields.count()); i++) {
    await fields.nth(i).fill("Prüfung des Audit-Logs");
  }
  await send.click();
  await expect(starter.getByText("Gesendet.")).toBeVisible();
  await starter.getByRole("link", { name: "Stand des Laufs ansehen" }).click();
  await expect(starter).toHaveURL(/\/runs\/\d+$/);
  const run = new URL(starter.url()).pathname.split("/").pop() ?? "";

  // The reviewer decides the approval of this run; it reaches the list a
  // moment after the form was sent.
  const reviewer = await signIn(browser, "REVIEWER", "/tasks");
  const task = reviewer.getByRole("link", { name: /Freigabe im Ablauf/ }).first();
  await expect(async () => {
    await reviewer.goto("/tasks");
    await expect(task).toBeVisible({ timeout: 2000 });
  }).toPass({ timeout: 120000 });
  await task.click();
  await reviewer.getByRole("button", { name: "Genehmigen" }).click();
  await expect(reviewer.getByText("Erledigt. Der Lauf geht weiter.")).toBeVisible();

  // The administrator filters the audit log on the run.
  const admin = await signIn(browser, "ADMIN", "/admin/audit");
  await admin.getByLabel("Lauf").fill(run);
  await admin.getByRole("button", { name: "Filtern" }).click();
  const audit = admin.getByRole("region", { name: "Audit-Log" });
  await expect(audit).toContainText(person("STARTER").name);
  await expect(audit).toContainText(person("REVIEWER").name);
  await expect(audit).toContainText("Lauf gestartet");
  await expect(audit).toContainText("Freigabe entschieden");
  await expect(audit.locator("time").first()).toHaveAttribute("datetime", /^\d{4}-\d{2}-\d{2}T/);
  await expect(audit.getByRole("link", { name: run, exact: true }).first()).toBeVisible();
  mkdirSync(SHOTS, { recursive: true });
  await admin.screenshot({ path: join(SHOTS, `audit-run-${run}.png`), fullPage: true });
});
