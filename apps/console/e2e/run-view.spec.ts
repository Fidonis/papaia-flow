// The run view (FLOW-066; FLO-08, FLO-31) against the stand-in API of
// e2e/server.py: Anna's run 8 holds after three attempts of its writing step
// "ablegen". The run tree on the computed canvas shows the state of each
// step; only flow-admin (Dana) reads the "Technische Angaben", and flow-api
// refuses them to Anna; "Fortsetzen" asks in the kit's dialog and continues
// the run once, so the archive gets exactly one entry.
import { expect, test, type Page } from "@playwright/test";

async function signIn(page: Page, person: string, path: string): Promise<void> {
  await page.goto(path);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: person }).click();
}

function node(page: Page, name: string) {
  return page.getByRole("region", { name: "Schrittbaum" }).locator("[data-step]").filter({ hasText: name });
}

async function status(page: Page, path: string): Promise<number> {
  return page.evaluate(async (url) => (await fetch(url, { credentials: "same-origin" })).status, path);
}

test("the run tree shows each step of the version with its state in this run", async ({ page }) => {
  await signIn(page, "Anna Albrecht", "/runs/8");
  const tree = page.getByRole("region", { name: "Schrittbaum" });
  await expect(tree).toBeVisible();
  // The drawing takes the width of the tree, not a zero-wide column of the
  // editor's grid, and a step is drawn inside it.
  const outer = await tree.boundingBox();
  const drawing = await tree.locator(".react-flow").boundingBox();
  expect(outer !== null && drawing !== null && drawing.width > outer.width * 0.9).toBe(true);
  const first = await node(page, "Rechnung lesen").boundingBox();
  expect(first !== null && outer !== null && first.x >= outer.x && first.x + first.width <= outer.x + outer.width).toBe(true);
  await expect(node(page, "Von Hand")).toBeVisible();
  await expect(node(page, "Rechnung lesen")).toContainText("Erfolgreich");
  await expect(node(page, "Im Archiv ablegen")).toContainText("Noch nicht gestartet");
  // The error path was not needed so far.
  await expect(node(page, "Buchhaltung informieren")).toContainText("Nicht durchlaufen");
  // Read only: nothing on the canvas can be pressed or moved.
  await expect(tree.getByRole("button")).toHaveCount(0);
  // The list of steps stays below the tree.
  await expect(page.getByRole("table", { name: "Schritte" })).toBeVisible();
  // The console's own sheet (the main area at full width) and the canvas's
  // come after the kit's, and are in force: the graph library's variables
  // point at the kit's tokens.
  const css = await page.evaluate(() => [...document.styleSheets].map((s) => s.href));
  expect(css).toEqual([
    expect.stringMatching(/\/_kit\/[0-9.]+\/css\/papaia-kit\.css$/),
    expect.stringMatching(/\/assets\/[A-Za-z0-9_-]+\.css$/),
    expect.stringMatching(/\/assets\/[A-Za-z0-9_-]+\.css$/),
  ]);
  expect(await page.locator("#pk-main").evaluate((e) => getComputedStyle(e).maxWidth)).toBe("none");
  const stroke = await tree.locator(".react-flow").evaluate((e) => getComputedStyle(e).getPropertyValue("--xy-edge-stroke-width"));
  expect(stroke.trim()).toBe("1.5");
});

test("a step opens to its details, the held one from the start, and its result copies", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await signIn(page, "Anna Albrecht", "/runs/8");
  const steps = page.getByRole("table", { name: "Schritte" });
  // The step that holds the run is open, with its error.
  const held = steps.getByRole("button", { name: "Im Archiv ablegen", exact: true });
  await expect(held).toHaveAttribute("aria-expanded", "true");
  await expect(steps.locator(`#${await held.getAttribute("aria-controls")}`)).toContainText("FLOW-TARGET-UNREACHABLE");
  // A step is named by its title; its id stays in the details to copy.
  await expect(steps.locator(`#${await held.getAttribute("aria-controls")}`)).toContainText("ablegen");
  // Another step opens on request and shows its result as JSON to copy.
  const read = steps.getByRole("button", { name: "Rechnung lesen", exact: true });
  await read.click();
  await expect(read).toHaveAttribute("aria-expanded", "true");
  const panel = steps.locator(`#${await read.getAttribute("aria-controls")}`);
  await expect(panel.locator("pre")).toContainText('"betrag": 1234');
  await panel.getByRole("button", { name: "Ergebnis von Rechnung lesen kopieren" }).click();
  await expect(panel.getByText("Kopiert")).toBeVisible();
  expect(JSON.parse(await page.evaluate(() => navigator.clipboard.readText()))).toEqual({ betrag: 1234 });
  // A held run waits for a person: the page does not read it again by itself.
  await expect(page.getByText(/aktualisiert sich alle 5 Sekunden/)).toHaveCount(0);
});

test("only flow-admin reads the technical details, and they carry no payload", async ({ page, browser }) => {
  await signIn(page, "Anna Albrecht", "/runs/8");
  await expect(page.getByRole("table", { name: "Schritte" })).toBeVisible();
  await expect(page.getByText("Technische Angaben")).toHaveCount(0);
  // The control is flow-api's, not the page's: it refuses the details to Anna.
  expect(await status(page, "/api/v1/runs/8/details")).toBe(403);

  const dana = await (await browser.newContext()).newPage();
  await signIn(dana, "Dana Dietrich", "/runs/8");
  const summary = dana.getByText("Technische Angaben", { exact: true });
  await expect(summary).toBeVisible();
  await summary.click();
  const section = dana.locator("details.flow-technical");
  await expect(section).toContainText("6f1c2d3e-4a5b-4c6d-8e7f-8091a2b3c4d5");
  await expect(section).toContainText("4bf92f3577b34da6a3ce929d0e0e4736");
  await expect(section).toContainText("HTTP-503");
  await expect(section).toContainText("retries_exhausted");
  await expect(section.getByRole("table", { name: "Technische Angaben je Schritt" })).toBeVisible();
  const shown = (await section.textContent()) ?? "";
  expect(shown).not.toContain("R-2026-0815");
  expect(shown).not.toContain("1234");
  expect(await status(dana, "/api/v1/runs/8/details")).toBe(200);
  await dana.context().close();
});

test("Fortsetzen asks in the kit's dialog and ends the held run without a second write", async ({ page }) => {
  const continued: string[] = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && request.url().endsWith("/api/v1/runs/8/continue")) {
      continued.push(request.url());
    }
  });
  await signIn(page, "Anna Albrecht", "/runs/8");
  await expect(page.locator(".pk-error")).toContainText("Zielsystem nicht erreichbar.");

  // Escape leaves the dialog and sends nothing.
  await page.getByRole("button", { name: "Fortsetzen" }).click();
  const dialog = page.getByRole("dialog", { name: "Lauf fortsetzen?" });
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText("Der Schritt „Im Archiv ablegen“ schreibt in archiv. Fortsetzen?");
  await expect(dialog.getByRole("button", { name: "Abbrechen" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  expect(continued).toEqual([]);

  await page.getByRole("button", { name: "Fortsetzen" }).click();
  await dialog.getByRole("button", { name: "Ja, fortsetzen" }).click();
  await expect(page.locator("dd .pk-badge")).toHaveText("Erfolgreich");
  await expect(page.getByRole("button", { name: "Fortsetzen" })).toHaveCount(0);
  await expect(node(page, "Im Archiv ablegen")).toContainText("Erfolgreich");
  expect(continued).toHaveLength(1);
  const archive = await page.evaluate(async () => (await fetch("/api/v1/test/archive")).json());
  expect(archive).toEqual({ entries: 1 });

  await page.reload();
  await expect(page.locator("dd .pk-badge")).toHaveText("Erfolgreich");
  await expect(page.getByRole("button", { name: "Fortsetzen" })).toHaveCount(0);
  expect(continued).toHaveLength(1);
});

// Debugging (feedback 2026-12-30): run 9 failed at its step "done" before
// that step began. The page names the step by its block, says why in plain
// words and takes the person to the step in the editor with the run's data.
test("a run that failed before its step began leads to that step in the editor, with its data", async ({ page }) => {
  await signIn(page, "Anna Albrecht", "/runs/9");
  const error = page.locator(".pk-error");
  await expect(error).toContainText("konnte nicht beginnen. Ein Wert im Schritt lässt sich mit dieser Eingabe nicht berechnen.");
  // Steps without a title carry the name of their block, not their id.
  const steps = page.getByRole("table", { name: "Schritte" });
  await expect(steps.getByRole("button", { name: "pruefen", exact: true })).toHaveCount(0);
  // The step the run stopped at has a row, open, with its reason and the way to the editor.
  const failed = steps.locator("tr.flow-run-step-problem button");
  await expect(failed).toHaveAttribute("aria-expanded", "true");
  const panel = steps.locator(`#${await failed.getAttribute("aria-controls")}`);
  await expect(panel).toContainText("Der Schritt hat nicht begonnen");
  await expect(panel.getByRole("link", { name: "Im Editor an diesem Schritt öffnen" })).toHaveAttribute("href", "/workflows/antrag/edit?step=done");
  // One click from the error: the editor at the step, the run's input handed over.
  await error.getByRole("link", { name: "Mit den Daten dieses Laufs testen" }).click();
  await expect(page.getByRole("form", { name: "Einstellungen für Ablegen" })).toBeVisible();
  expect(new URL(page.url()).search).toBe("");
});

test("the redacted view says why it offers no test with the run's data and shows no stray outline", async ({ page }) => {
  await signIn(page, "Dana Dietrich", "/runs/9");
  const error = page.locator(".pk-error");
  await expect(error).toContainText("Ihre Rolle sieht sie nicht");
  await expect(error.getByRole("link", { name: "Mit den Daten dieses Laufs testen" })).toHaveCount(0);
  await expect(page.locator(".flow-run-notes")).toHaveCount(0);
});
