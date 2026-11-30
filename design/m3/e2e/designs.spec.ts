// Smoke test of the clickable designs (rounds 2 and 3): papaia shell, onboarding,
// inserting without red, the smart text field, the mailbox rule builder with
// its test on 20 mails, branch conditions on the pills, node menu with undo,
// moving and collapsing, palette, test run on the canvas, release with the
// configured risk names, run views, and no console errors. Screenshots go to
// SHOTS (default: test-results/shots), the main screens in light and dark.
// Round 3: papaia brand and app switcher, flow library with filters and
// sharing (no rights escalation), form designer, released forms, the filled-in
// form, the Studio preview, notes on steps, mailbox
// enterprise settings and the branding settings.
// Round 5: theme row and version like papaia Manager, task context, tiles
// and list for forms and templates, switching into the Studio stand-in,
// people and groups from Keycloak.
// After round 5: mobile task card with a fresh sign-in and no decision in the
// list (ADR 0071); purpose and legal basis in the release review;
// "Wissen nachschlagen" v2 with topic, pinned sources, identity and the
// map's outcomes as fixed branches (ADR 0072).
import { expect, test, type Page } from "@playwright/test";

const shots = process.env.SHOTS ?? "test-results/shots";
const errors: string[] = [];

test.beforeEach(({ page }) => {
  errors.length = 0;
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  page.on("pageerror", (e) => errors.push(String(e)));
});
test.afterEach(() => {
  expect(errors, errors.join("\n")).toEqual([]);
});

const asRole = async (page: Page, id: "sachbearbeitung" | "pruefung" | "admin" | "datenverantwortung") => {
  await page.getByTestId("role").click();
  await page.getByTestId(`role-${id}`).click();
};

/** Opens a flow and waits until the canvas has its first view, so that
 * positions read by a test do not change under it. */
const openEditor = async (page: Page, id: string) => {
  await page.goto(`/#/editor/${id}`);
  await expect(page.locator('.canvas[data-view="ready"]')).toBeVisible({ timeout: 30000 });
};

const theme = (page: Page, t: "light" | "dark") =>
  page.addInitScript((v) => window.localStorage.setItem("flow-design.v2.theme", JSON.stringify(v)), t);

for (const t of ["light", "dark"] as const) {
  test(`main screens in ${t}`, async ({ page }) => {
    await theme(page, t);
    await page.goto("/#/");
    await expect(page.getByTestId("welcome")).toBeVisible();
    await page.screenshot({ path: `${shots}/${t}-01-uebersicht.png` });
    await openEditor(page, "r1");
    await expect(page.getByTestId("step-freigabe")).toBeVisible();
    await page.screenshot({ path: `${shots}/${t}-02-editor-r1.png` });
    await page.getByTestId("step-t").locator(".node__main").click();
    await expect(page.getByText("Welche Mails?", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Regel", exact: true }).click();
    await page.getByLabel("Feld").selectOption("betreff");
    await page.getByLabel(/Wert für Betreff/).fill("Angebot");
    await page.keyboard.press("Enter");
    await page.getByRole("button", { name: "Mit den letzten 20 Mails prüfen", exact: true }).click();
    await expect(page.getByText(/Von 20 Mails hätten/)).toBeVisible();
    await page.screenshot({ path: `${shots}/${t}-03-postfach-regeln.png` });
    await page.goto("/#/vorlagen");
    await page.screenshot({ path: `${shots}/${t}-04-vorlagen.png` });
    await page.goto("/#/editor/neu-leer");
    await expect(page.getByText("Wann soll es losgehen?")).toBeVisible();
    await page.screenshot({ path: `${shots}/${t}-05-leer.png` });
  });
}

test("welcome can be dismissed and restarted from help", async ({ page }) => {
  await page.goto("/#/");
  await page.getByRole("button", { name: "Nicht mehr zeigen" }).click();
  await expect(page.getByTestId("welcome")).toHaveCount(0);
  await page.getByTestId("help").click();
  await page.getByTestId("restart-tour").click();
  await expect(page.getByTestId("welcome")).toBeVisible();
});

test("a new step shows no red until test; values with @", async ({ page }) => {
  await openEditor(page, "r1");
  await expect(page.getByTestId("step-wissen")).toBeVisible();
  const before = await page.locator(".node").count();
  await page.getByTestId("rail-menschen").click();
  // The flyout slides in: start the drag only once the block stands still
  // (hover waits for a stable element; force is only for the hidden "+").
  await page.getByTestId("block-freigabe").hover();
  await page.getByTestId("block-freigabe").dragTo(page.getByTestId("drop-root@1"), { force: true });
  await expect(page.locator(".node")).toHaveCount(before + 1);
  await expect(page.locator(".setup-chip").first()).toContainText("Einrichten · 0 von 2");
  await expect(page.locator(".node.has-error")).toHaveCount(0);
  await expect(page.locator(".panel .field__error")).toHaveCount(0);
  await page.screenshot({ path: `${shots}/10-neu-ohne-rot.png` });
  // Leaving a required field empty shows its message only after blur.
  const who = page.locator(".panel select").first();
  await who.focus();
  await page.getByLabel("Name des Schritts").focus();
  await expect(page.locator(".panel .field__error").first()).toBeVisible();
  // Smart field: "@" inserts a value token, the sample shows below.
  const box = page.locator(".panel .smart__input").first();
  await box.click();
  await page.keyboard.type("Antwort auf ");
  await page.keyboard.press("@");
  await page.getByRole("dialog", { name: "Wert aus einem früheren Schritt einfügen" }).getByRole("option", { name: /Betreff/ }).first().click();
  await expect(box.locator(".token")).toHaveCount(1);
  await expect(page.getByText("Mit Beispieldaten:")).toBeVisible();
  await page.screenshot({ path: `${shots}/11-wert-mit-at.png` });
});

test("branch pill shows its condition and opens the sentence builder", async ({ page }) => {
  await openEditor(page, "r1");
  const pill = page.locator(".pill-node", { hasText: "Spam" }).first();
  await expect(pill).toContainText("Kategorie");
  await pill.click();
  await expect(page.getByText("„Spam“ gilt, wenn")).toBeVisible();
  await page.screenshot({ path: `${shots}/12-weg-bedingung.png` });
});

test("node menu: delete with undo, duplicate, move, collapse", async ({ page }) => {
  await openEditor(page, "r1");
  const before = await page.locator(".node").count();
  await page.getByTestId("step-einordnen").hover();
  await page.getByRole("button", { name: "Aktionen für „Anfrage einordnen“" }).click();
  await page.screenshot({ path: `${shots}/13-schritt-menue.png` });
  await page.getByRole("menuitem", { name: "Löschen" }).click();
  await expect(page.locator(".node")).toHaveCount(before - 1);
  await expect(page.getByText("Schritt gelöscht")).toBeVisible();
  await page.getByRole("button", { name: "Rückgängig" }).last().click();
  await expect(page.locator(".node")).toHaveCount(before);
  // Duplicate.
  await page.getByTestId("step-einordnen").hover();
  await page.getByRole("button", { name: "Aktionen für „Anfrage einordnen“" }).click();
  await page.getByRole("menuitem", { name: "Duplizieren" }).click();
  await expect(page.locator(".node")).toHaveCount(before + 1);
  // Move: pick a target +.
  await page.getByTestId("step-einordnen").hover();
  await page.getByRole("button", { name: "Aktionen für „Anfrage einordnen“" }).first().click();
  await page.getByRole("menuitem", { name: "Verschieben …" }).click();
  await expect(page.locator(".drop-wrap.is-armed").first()).toBeVisible();
  await page.screenshot({ path: `${shots}/14-verschieben.png` });
  await page.getByTestId("drop-spam#1@0").click();
  await expect(page.getByText("„Anfrage einordnen“ verschieben")).toHaveCount(0);
  // Collapse a decision into a summary.
  await page.getByRole("button", { name: "„Ist es Spam?“ einklappen" }).click();
  // The moved step now sits in the "Sonst" branch of the decision.
  await expect(page.locator(".summary-node")).toContainText("3 Schritte");
});

test("palette inserts after the selected step; Ctrl+K changes orientation", async ({ page }) => {
  await openEditor(page, "r4");
  await page.locator(".node__main").nth(1).click();
  await page.locator(".canvas").click({ position: { x: 5, y: 5 } }).catch(() => undefined);
  await page.locator(".node__main").nth(1).click();
  await page.keyboard.press("/");
  await expect(page.getByRole("dialog", { name: "Baustein einfügen" })).toBeVisible();
  await page.keyboard.type("Benach");
  await page.screenshot({ path: `${shots}/15-palette.png` });
  await page.keyboard.press("Enter");
  await expect(page.getByLabel("Name des Schritts")).toHaveAttribute("placeholder", "Benachrichtigen");
  await page.keyboard.press("Escape");
  await page.locator(".canvas").click({ position: { x: 20, y: 300 } });
  await page.keyboard.press("Control+k");
  await page.keyboard.type("links nach rechts");
  await page.keyboard.press("Enter");
  await page.waitForTimeout(400);
  await page.screenshot({ path: `${shots}/16-waagrecht.png` });
});

test("test run on the canvas, then submit with configured risk names", async ({ page }) => {
  await openEditor(page, "r1");
  await expect(page.getByTestId("submit")).toHaveClass(/btn--secondary/);
  await page.getByTestId("test-run").click();
  await expect(page.locator(".node.test-läuft").first()).toBeVisible();
  await page.waitForTimeout(1600);
  await page.screenshot({ path: `${shots}/17-test-laeuft.png` });
  await expect(page.getByTestId("test-banner")).toContainText("Test bestanden", { timeout: 15000 });
  await expect(page.getByTestId("submit")).toHaveClass(/btn--primary/);
  await page.locator(".test-chip__btn").first().click();
  await expect(page.getByRole("dialog", { name: "Ein- und Ausgang im Test" })).toBeVisible();
  await page.waitForTimeout(400);
  await page.screenshot({ path: `${shots}/18-test-ergebnis.png` });
  // R1 is active and unchanged: nothing to release. R4 is a new version.
  await openEditor(page, "r4");
  await page.getByTestId("submit").click();
  await expect(page.getByTestId("risk-level")).toHaveText("mittel");
  await page.screenshot({ path: `${shots}/19-einreichen.png` });
});

test("admin renames a risk level; the release dialog uses it", async ({ page }) => {
  await page.goto("/#/");
  await asRole(page, "admin");
  await page.goto("/#/einstellungen");
  await page.getByTestId("level-T").fill("moderat");
  await page.getByRole("radiogroup", { name: "Farbe der Stufe T" }).getByRole("radio", { name: "Gelb" }).click();
  await page.getByTestId("levels-save").click();
  await page.screenshot({ path: `${shots}/20-risikostufen.png` });
  await openEditor(page, "r4");
  await page.getByTestId("submit").click();
  await expect(page.getByTestId("risk-level")).toHaveText("moderat");
});

test("empty flow: trigger tiles and a drafted flow marked for review", async ({ page }) => {
  await page.goto("/#/editor/neu-nl");
  await page.getByLabel("Beschreibung des Ablaufs").fill("Wenn eine Mail kommt: einordnen, Antwort entwerfen, freigeben lassen und senden.");
  await page.getByTestId("nl-draft").click();
  await expect(page.locator(".badge", { hasText: "bitte prüfen" }).first()).toBeVisible();
  await page.screenshot({ path: `${shots}/21-entwurf-bitte-pruefen.png` });
});

test("guided first steps", async ({ page }) => {
  await page.goto("/#/editor/neu-tour?gefuehrt");
  await expect(page.getByText("Erste Schritte · 1 von 6")).toBeVisible();
  await page.getByTestId("start-formular-ausloeser").click();
  await expect(page.getByText("Erste Schritte · 2 von 6")).toBeVisible();
  await page.screenshot({ path: `${shots}/22-erste-schritte.png` });
});

test("run view per role and task list", async ({ page }) => {
  await page.goto("/#/laeufe/L-20481");
  await page.screenshot({ path: `${shots}/23-lauf-voll.png` });
  await asRole(page, "pruefung");
  await expect(page.getByText(/geschwärzt/).first()).toBeVisible();
  await asRole(page, "admin");
  await expect(page.getByText("Inhalt zurückgehalten")).toBeVisible();
  await asRole(page, "sachbearbeitung");
  await page.goto("/#/aufgaben");
  await expect(page.getByRole("heading", { name: "Aufgaben", level: 1 })).toBeVisible();
  await page.screenshot({ path: `${shots}/24-aufgaben.png` });
  await openEditor(page, "r1");
  await page.getByTestId("rail-systeme").click();
  await expect(page.getByTestId("block-datensatz")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await asRole(page, "admin");
  await page.getByTestId("rail-systeme").click();
  await expect(page.getByTestId("block-datensatz")).toBeVisible();
});

// --- Round 3 -----------------------------------------------------------------------------

for (const t of ["light", "dark"] as const) {
  test(`round 3 screens in ${t}`, async ({ page }) => {
    await theme(page, t);
    await page.goto("/#/ablaeufe");
    await expect(page.getByTestId("lib-table")).toBeVisible();
    await page.screenshot({ path: `${shots}/${t}-r3-01-ablaeufe.png`, animations: "disabled" });
    await page.getByTestId("view-cards").click();
    await page.screenshot({ path: `${shots}/${t}-r3-02-ablaeufe-karten.png`, animations: "disabled" });
    await page.getByTestId("lib-menu-r1").click();
    await page.getByTestId("lib-share-r1").click();
    await expect(page.getByTestId("share-dialog")).toBeVisible();
    await page.screenshot({ path: `${shots}/${t}-r3-03-teilen.png`, animations: "disabled" });
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("share-dialog")).toHaveCount(0);
    await page.goto("/#/formulare");
    await expect(page.getByTestId("forms")).toBeVisible();
    await page.screenshot({ path: `${shots}/${t}-r3-04-formulare.png`, animations: "disabled" });
    await page.goto("/#/formular/urlaubsantrag");
    await expect(page.getByTestId("formpage")).toBeVisible();
    await page.screenshot({ path: `${shots}/${t}-r3-05-formular-ausfuellen.png`, animations: "disabled" });
    await page.goto("/#/studio");
    await expect(page.getByTestId("studio-preview")).toBeVisible();
    await page.screenshot({ path: `${shots}/${t}-r3-06-studio.png`, animations: "disabled" });
    await openEditor(page, "urlaub-flow");
    await page.getByTestId("published-btn").click();
    await expect(page.getByTestId("published")).toBeVisible();
    await page.screenshot({ path: `${shots}/${t}-r3-07-veroeffentlicht.png`, animations: "disabled" });
    await page.keyboard.press("Escape");
    await page.getByTestId("step-t").locator(".node__main").click();
    await page.getByTestId("design-form").click();
    await expect(page.getByTestId("form-designer")).toBeVisible();
    await page.screenshot({ path: `${shots}/${t}-r3-08-formular-gestalten.png`, animations: "disabled" });
    await page.keyboard.press("Escape");
    await openEditor(page, "r1");
    await page.getByTestId("step-t").locator(".node__main").click();
    await page.getByTestId("enterprise").locator("summary").first().click();
    await page.getByText("Sicherheit und Anhänge", { exact: true }).click();
    await page.screenshot({ path: `${shots}/${t}-r3-09-postfach-sicherheit.png`, animations: "disabled" });
    await page.getByTestId("step-einordnen").hover();
    await page.getByRole("button", { name: "Aktionen für „Anfrage einordnen“" }).click();
    await page.getByRole("menuitem", { name: "Notiz anheften" }).click();
    await page.locator(".note__text").first().fill("**Wichtig:** Spam-Regel mit dem Vertrieb abstimmen");
    await page.screenshot({ path: `${shots}/${t}-r3-10-notiz.png`, animations: "disabled" });
  });
}

test("brand: papaia mark with 'by Fidonis' and an app switcher", async ({ page }) => {
  await page.goto("/#/");
  await expect(page.getByTestId("brand")).toContainText("papaia");
  await expect(page.getByTestId("brand")).toContainText("by Fidonis");
  await expect(page.locator(".papaia-mark").first()).toBeVisible();
  await page.getByTestId("app-switch").click();
  await expect(page.getByTestId("app-studio")).toBeVisible();
  // Manager is listed only for people entitled to it (administration).
  await expect(page.getByTestId("app-manager")).toHaveCount(0);
  await page.getByTestId("app-studio").click();
  await expect(page.getByTestId("studio-preview")).toBeVisible();
  await expect(page.getByTestId("studio-tile-urlaubsantrag")).toBeVisible();
});

test("library: filters, search, duplicate and archive", async ({ page }) => {
  await page.goto("/#/ablaeufe");
  const count = page.getByTestId("lib-count");
  await expect(count).toBeVisible();
  await page.getByTestId("f-status").selectOption("aktiv");
  await expect(page.getByTestId("lib-row-r1")).toBeVisible();
  await expect(page.getByTestId("lib-row-r7")).toHaveCount(0);
  await page.getByTestId("f-status").selectOption("alle");
  await page.getByTestId("lib-search").fill("Urlaub");
  await expect(page.getByTestId("lib-row-urlaub-flow")).toBeVisible();
  await expect(page.getByTestId("lib-row-r1")).toHaveCount(0);
  await page.getByTestId("lib-search").fill("");
  await page.getByTestId("f-shared").check();
  await expect(page.getByTestId("lib-row-urlaub-flow")).toBeVisible();
  await page.getByTestId("f-shared").uncheck();
  await page.getByTestId("lib-menu-r1").click();
  await page.getByTestId("lib-dup-r1").click();
  await expect(page.getByText(/dupliziert/)).toBeVisible();
});

test("sharing: no grant above your own rights; admin may", async ({ page }) => {
  await page.goto("/#/ablaeufe");
  await page.getByTestId("lib-menu-r1").click();
  await page.getByTestId("lib-share-r1").click();
  await page.getByTestId("share-pick").selectOption("p-rita");
  await page.getByTestId("share-role").selectOption("pruefen");
  await expect(page.getByTestId("share-over")).toBeVisible();
  await expect(page.getByTestId("share-add")).toBeDisabled();
  await page.getByTestId("share-role").selectOption("ausfuehren");
  await expect(page.getByTestId("share-over")).toHaveCount(0);
  await page.getByTestId("share-add").click();
  await expect(page.getByTestId("share-list")).toContainText("Starten");
  await page.getByTestId("share-save").click();
  await expect(page.getByText(/Freigaben für/)).toBeVisible();
  await asRole(page, "admin");
  await page.getByTestId("lib-menu-r1").click();
  await page.getByTestId("lib-share-r1").click();
  await page.getByTestId("share-pick").selectOption("p-adam");
  await page.getByTestId("share-role").selectOption("pruefen");
  await expect(page.getByTestId("share-over")).toHaveCount(0);
});

test("form designer: add a field, conditional field, preview, fill in", async ({ page }) => {
  await openEditor(page, "urlaub-flow");
  await page.getByTestId("step-t").locator(".node__main").click();
  await page.getByTestId("design-form").click();
  const d = page.getByTestId("form-designer");
  await d.getByText("Feld hinzufügen").click();
  await d.getByTestId("add-E-Mail").click();
  await d.getByTestId("field-label").fill("Vertretung (E-Mail)");
  await page.getByTestId("form-preview-tab").click();
  await expect(page.getByTestId("formview").getByText("Vertretung (E-Mail)")).toBeVisible();
  await page.getByTestId("form-save").click();
  await expect(page.getByTestId("formfields")).toContainText("Vertretung (E-Mail)");
  await page.goto("/#/formular/urlaubsantrag");
  await page.getByTestId("form-submit").click();
  await expect(page.locator(".formview .field__error").first()).toBeVisible();
});

test("notes sit beside their step; steps have no free position", async ({ page }) => {
  await openEditor(page, "r1");
  // Free arrangement was withdrawn after round 4: no tools for it.
  for (const id of ["add-note", "add-frame", "rearrange", "coachmark"]) await expect(page.getByTestId(id)).toHaveCount(0);
  const node = page.getByTestId("step-einordnen");
  // Dragging a step does not move it against the others (at most the view pans).
  const offset = async () => {
    const a = (await node.boundingBox())!;
    const t = (await page.getByTestId("step-t").boundingBox())!;
    return { x: a.x - t.x, y: a.y - t.y };
  };
  const before = await offset();
  const b = (await node.boundingBox())!;
  await page.mouse.move(b.x + 140, b.y + 20);
  await page.mouse.down();
  await page.mouse.move(b.x + 380, b.y + 100, { steps: 12 });
  await page.mouse.up();
  const after = await offset();
  expect(Math.abs(after.x - before.x) + Math.abs(after.y - before.y)).toBeLessThan(2);
  // A note is attached to a step and placed beside it by the layout.
  await node.hover();
  await page.getByRole("button", { name: "Aktionen für „Anfrage einordnen“" }).click();
  await page.getByRole("menuitem", { name: "Notiz anheften" }).click();
  const note = page.locator(".note");
  await expect(note).toHaveCount(1);
  await note.locator(".note__text").fill("Mit dem Vertrieb abstimmen");
  const s = (await node.boundingBox())!;
  const n = (await note.boundingBox())!;
  expect(n.x).toBeGreaterThanOrEqual(s.x + s.width);
  expect(Math.abs(n.y - s.y)).toBeLessThan(s.height);
  // The note follows its step when the orientation changes.
  await page.getByTestId("more").click();
  await page.getByRole("radio", { name: "Von links" }).click();
  await page.keyboard.press("Escape");
  await expect.poll(async () => {
    const a = (await node.boundingBox())!;
    const b = (await note.boundingBox())!;
    return b.y >= a.y + a.height && Math.abs(b.x - a.x) < a.width;
  }).toBe(true);
  // Notes are cosmetic: no review needed.
  await page.getByTestId("submit").click();
  await expect(page.getByTestId("change-lines")).toContainText("Notizen geändert");
  await expect(page.getByRole("dialog")).toHaveAccessibleName("Änderung übernehmen");
});

// --- Round 4: the P0 findings of the round-3 reviews ---------------------------------

test("P0 four eyes: moving a step in the logic is listed and needs review", async ({ page }) => {
  await openEditor(page, "r1");
  // Steps and targets that are on screen at 1440 × 900.
  await page.getByTestId("step-einordnen").hover();
  await page.getByRole("button", { name: "Aktionen für „Anfrage einordnen“" }).click();
  await page.getByRole("menuitem", { name: "Verschieben …" }).click();
  await page.getByTestId("drop-spam#1@0").click();
  await page.getByTestId("submit").click();
  await expect(page.getByTestId("change-lines")).toContainText("Schritt verschoben: „Anfrage einordnen“");
  await expect(page.getByRole("dialog")).toHaveAccessibleName("Zur Freigabe einreichen");
  await expect(page.getByRole("button", { name: "Übernehmen", exact: true })).toHaveCount(0);
});

test("P0 test respects the trigger filter; the 20 mails are test samples", async ({ page }) => {
  await openEditor(page, "r1");
  await page.getByTestId("step-t").locator(".node__main").click();
  await page.getByText("Mails aus dem eigenen Team ignorieren").click();
  await expect(page.getByRole("switch", { name: "Mails aus dem eigenen Team ignorieren" })).toHaveAttribute("aria-checked", "true");
  await expect(page.getByTestId("mailcheck-inline")).toContainText("von 20 würden starten");
  await expect(page.getByText("Filter geändert. Als Nächstes: mit den letzten 20 Mails prüfen")).toBeVisible();
  await page.getByTestId("test-options").click();
  await expect(page.getByRole("menu", { name: "Testdaten" })).toBeVisible();
  await expect(page.getByRole("menuitemradio")).toHaveCount(22);
  await page.getByRole("menuitemradio", { name: /Werbemail/ }).click();
  await page.getByTestId("test-run").click();
  await expect(page.getByTestId("test-filtered")).toContainText("Würde nicht starten", { timeout: 15000 });
  await expect(page.getByTestId("test-banner")).not.toContainText("Test bestanden");
  await expect(page.getByTestId("submit")).toHaveClass(/btn--secondary/);
});

test("P0 reviewer: who must approve, configured level, read-only view, confirm and next task", async ({ page }) => {
  await page.goto("/#/");
  await asRole(page, "datenverantwortung");
  await page.goto("/#/aufgaben/a6");
  await expect(page.getByTestId("review-slots")).toBeVisible();
  await expect(page.getByText("Wer muss zustimmen?")).toBeVisible();
  await expect(page.getByTestId("review-level")).not.toHaveText(/^[GTHK]$/);
  await expect(page.getByTestId("review-diff")).toBeVisible();
  await page.getByTestId("review-open").click();
  await expect(page.getByTestId("review-banner")).toBeVisible();
  await expect(page.getByTestId("submit")).toHaveCount(0);
  await page.goBack();
  await page.getByTestId("decide-approve").click();
  await expect(page.getByTestId("decide-confirm")).toBeVisible();
  await page.getByTestId("decide-confirm").click();
  await expect(page.getByTestId("task-done")).toBeVisible();
});

test("P0 readiness: an empty 'who may submit' blocks; after submit it waits for review", async ({ page }) => {
  await openEditor(page, "r4");
  await page.getByTestId("step-t").locator(".node__main").click();
  await expect(page.getByTestId("warn-wer")).toBeVisible();
  await page.getByTestId("submit").click();
  await page.getByRole("button", { name: "Einreichen", exact: true }).last().click();
  await expect(page.getByText("Eingereicht. Wartet auf Prüfung")).toBeVisible();
});

test("P0 readiness: a new form without 'who may submit' is not ready", async ({ page }) => {
  await page.goto("/#/editor/neu-leer");
  await page.getByTestId("start-formular-ausloeser").click();
  await page.getByTestId("submit").click();
  await expect(page.getByText(/Wer darf das Formular abschicken/).first()).toBeVisible();
});

test("P0 natural-language draft reports what it recognised", async ({ page }) => {
  await page.goto("/#/editor/neu-nl");
  await page
    .getByLabel("Beschreibung des Ablaufs")
    .fill("Wenn ein Formular abgeschickt wird: Teamleitung genehmigt, Mail an personal@beispiel.de, Kaffee kochen");
  await page.getByTestId("nl-draft").click();
  await expect(page.getByTestId("nl-result")).toContainText("3 von 4 Teilen erkannt");
  await expect(page.getByTestId("nl-result")).toContainText("Kaffee kochen");
  await expect(page.getByText(/Nicht erkannt: „Kaffee kochen“/).first()).toBeVisible();
  await expect(page.getByTestId("step-t")).toContainText("Formular");
});

// --- Round 4: P1 checks and screenshots -------------------------------------------

test("P1 sharing warns before a large group and explains effective access", async ({ page }) => {
  await page.goto("/#/ablaeufe");
  await page.getByTestId("lib-menu-r1").click();
  await page.getByTestId("lib-share-r1").click();
  await page.getByTestId("share-search").fill("Alle");
  await page.getByTestId("share-pick").selectOption("g-alle");
  await expect(page.getByTestId("share-big")).toContainText("142 Personen");
  await expect(page.getByText("Direkt geteilt mit")).toBeVisible();
  await page.getByTestId("share-effective").locator("summary").click();
  await expect(page.getByTestId("share-effective")).toContainText("auch die");
});

test("P1 works agreement: a personal mailbox needs a purpose", async ({ page }) => {
  await page.goto("/#/");
  await asRole(page, "admin");
  await page.goto("/#/einstellungen");
  await expect(page.getByRole("heading", { level: 1, name: "Einstellungen" })).toBeVisible();
  await page.getByTestId("gov-personal").check();
  await expect(page.getByTestId("gov-save")).toBeDisabled();
  await page.getByTestId("gov-purpose").fill("Vertretung im Urlaub, Zustimmung liegt vor");
  await expect(page.getByTestId("gov-save")).toBeEnabled();
  await page.getByTestId("gov-subject").fill("m.mueller@kunde.example");
  await page.getByTestId("gov-search").click();
  await expect(page.getByTestId("gov-found")).toContainText("Löschstopp");
});

test("P1 suite: Manager only for admins and opens a placeholder; nav count has a name", async ({ page }) => {
  await page.goto("/#/");
  await expect(page.getByTestId("nav-aufgaben")).toHaveAccessibleName(/Aufgaben, \d+ neu/);
  await page.getByTestId("app-switch").click();
  await expect(page.getByTestId("app-manager")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await asRole(page, "admin");
  await page.getByTestId("app-switch").click();
  await page.getByTestId("app-manager").click();
  await expect(page.getByTestId("manager-placeholder")).toBeVisible();
});

for (const t of ["light", "dark"] as const) {
  test(`round 4 screens in ${t}`, async ({ page }) => {
    await theme(page, t);
    await openEditor(page, "r1");
    await page.getByTestId("step-t").locator(".node__main").click();
    await page.screenshot({ path: `${shots}/${t}-r4-01-welche-mails.png`, animations: "disabled" });
    await page.getByTestId("enterprise").locator("summary").first().click();
    await page.getByText("Sicherheit und Anhänge", { exact: true }).click();
    await page.screenshot({ path: `${shots}/${t}-r4-02-unternehmenseinstellungen.png`, animations: "disabled" });
    await page.getByTestId("test-options").click();
    await page.getByRole("menuitemradio", { name: /Werbemail/ }).click();
    await page.getByTestId("test-run").click();
    await expect(page.getByTestId("test-filtered")).toBeVisible({ timeout: 15000 });
    await page.screenshot({ path: `${shots}/${t}-r4-03-test-gefiltert.png`, animations: "disabled" });
    await openEditor(page, "r1");
    await page.getByTestId("step-einordnen").hover();
    await page.getByRole("button", { name: "Aktionen für „Anfrage einordnen“" }).click();
    await page.getByRole("menuitem", { name: "Verschieben …" }).click();
    await page.screenshot({ path: `${shots}/${t}-r4-04-verschieben.png`, animations: "disabled" });
    await page.getByTestId("drop-spam#1@0").click();
    await page.getByTestId("submit").click();
    await page.screenshot({ path: `${shots}/${t}-r4-05-einreichen-verschoben.png`, animations: "disabled" });
    await page.goto("/#/");
    await asRole(page, "datenverantwortung");
    await page.goto("/#/aufgaben/a6");
    await expect(page.getByTestId("review-slots")).toBeVisible();
    await page.screenshot({ path: `${shots}/${t}-r4-06-pruefaufgabe.png`, fullPage: true, animations: "disabled" });
    await page.getByTestId("decide-approve").click();
    await page.screenshot({ path: `${shots}/${t}-r4-07-zustimmen-bestaetigen.png`, animations: "disabled" });
    await page.goto("/#/pruefen/r7");
    await expect(page.getByTestId("review-banner")).toBeVisible();
    await page.screenshot({ path: `${shots}/${t}-r4-08-pruefansicht.png`, animations: "disabled" });
    await page.goto("/#/editor/neu-nl");
    await page.getByLabel("Beschreibung des Ablaufs").fill("Wenn ein Formular abgeschickt wird: Teamleitung genehmigt, Mail an personal@beispiel.de, Kaffee kochen");
    await page.getByTestId("nl-draft").click();
    await expect(page.getByTestId("nl-result")).toBeVisible();
    await page.screenshot({ path: `${shots}/${t}-r4-09-entwurf-erkannt.png`, animations: "disabled" });
    await asRole(page, "admin");
    await page.goto("/#/einstellungen");
    await page.screenshot({ path: `${shots}/${t}-r4-10-einstellungen.png`, fullPage: true, animations: "disabled" });
    await page.goto("/#/ablaeufe");
    await page.getByTestId("lib-menu-r1").click();
    await page.getByTestId("lib-share-r1").click();
    await page.getByTestId("share-pick").selectOption("g-alle");
    await page.screenshot({ path: `${shots}/${t}-r4-11-teilen.png`, animations: "disabled" });
  });
}

// --- A moved step stays in sight (client report after round 4) ---------------------

/** The box lies fully in the visible part of the canvas (left of the side panel). */
const inView = async (page: Page, testId: string) =>
  page.evaluate((tid) => {
    const b = document.querySelector(`[data-testid="${tid}"]`)?.getBoundingClientRect();
    const c = document.querySelector(".canvas")!.getBoundingClientRect();
    const right = Math.min(c.right, document.querySelector(".panel")?.getBoundingClientRect().left ?? Infinity);
    return !!b && b.left >= c.left && b.top >= c.top && b.right <= right && b.bottom <= c.bottom;
  }, testId);
const overlaps = (page: Page) =>
  page.locator(".react-flow__node-step, .react-flow__node-note").evaluateAll((es) => {
    const r = es.map((e) => [e.getAttribute("data-id"), e.getBoundingClientRect()] as const);
    const out: string[] = [];
    for (let i = 0; i < r.length; i++)
      for (let j = i + 1; j < r.length; j++) {
        const [a, p] = r[i]!;
        const [b, q] = r[j]!;
        if (Math.min(p.right, q.right) - Math.max(p.left, q.left) > 10 && Math.min(p.bottom, q.bottom) - Math.max(p.top, q.top) > 10) out.push(`${a}/${b}`);
      }
    return out;
  });

for (const vp of [
  { width: 1440, height: 900 },
  { width: 1280, height: 800 },
]) {
  test(`⋯ › Verschieben keeps the step in sight at ${vp.width} × ${vp.height}`, async ({ page }) => {
    await page.setViewportSize(vp);
    await openEditor(page, "r1");
    await page.getByTestId("step-einordnen").hover();
    await page.getByRole("button", { name: "Aktionen für „Anfrage einordnen“" }).click();
    await page.getByRole("menuitem", { name: "Notiz anheften" }).click();
    await page.keyboard.press("Escape");
    await page.getByTestId("step-einordnen").hover();
    await page.getByRole("button", { name: "Aktionen für „Anfrage einordnen“" }).click();
    await page.getByRole("menuitem", { name: "Verschieben …" }).click();
    await page.getByTestId("drop-spam#1@0").click();
    await expect.poll(() => inView(page, "step-einordnen")).toBe(true);
    expect(await overlaps(page)).toEqual([]);
  });
}

test("theme row and version at the bottom of the sidebar, dark like papaia Manager", async ({ page }) => {
  await theme(page, "light");
  await page.goto("/#/");
  await expect(page.getByTestId("version")).toContainText(/Version \d+\.\d+\.\d+/);
  await page.getByTestId("theme").click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  const bg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  expect(bg).toBe("rgb(16, 18, 20)"); // papaia Manager base-200 #101214
  // Polled: the button fades to its new colour.
  await expect.poll(() => page.locator(".btn--primary").first().evaluate((e) => getComputedStyle(e).backgroundColor)).toBe("rgb(43, 111, 168)"); // papaia Manager primary #2b6fa8
  await page.screenshot({ path: `${shots}/dark-r5-01-shell.png` });
  await page.getByTestId("theme").click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  // The editor keeps both in its narrow rail.
  await openEditor(page, "r1");
  await expect(page.getByTestId("version")).toBeVisible();
  await expect(page.getByTestId("theme")).toBeVisible();
});

test("tasks: context with origin, history and outcome; can be always on or off", async ({ page }) => {
  await page.goto("/#/aufgaben/a1");
  const ctx = page.getByTestId("task-context");
  await expect(ctx).toBeVisible();
  await expect(ctx).toContainText("m.mueller@kunde.example");
  await expect(ctx).toContainText("Unterlagen gesucht");
  await expect(ctx).toContainText("Wartungsverträge 2026");
  await expect(ctx).toContainText("Wenn Sie ablehnen");
  await page.screenshot({ path: `${shots}/light-r5-02-task-context.png` });
  await page.getByTestId("ctx-always").click();
  await expect(ctx).toHaveCount(0);
  await page.getByTestId("ctx-toggle").click();
  await expect(page.getByTestId("task-context")).toBeVisible();
  await page.reload();
  await expect(page.getByTestId("task-context")).toHaveCount(0);
});

test("forms and templates: tiles or list; access and hosting explained", async ({ page }) => {
  await page.goto("/#/formulare");
  await expect(page.getByTestId("forms")).toBeVisible();
  await page.getByTestId("forms-view-list").click();
  await expect(page.getByTestId("forms-table")).toBeVisible();
  await expect(page.getByTestId("form-row-urlaubsantrag")).toContainText("Nur angemeldet");
  await page.getByTestId("forms-how").click();
  await expect(page.getByTestId("forms-how-panel")).toContainText("Keycloak");
  await page.screenshot({ path: `${shots}/light-r5-03-forms-list.png` });
  await page.getByTestId("form-row-urlaubsantrag").getByRole("button", { name: "Teilen" }).click();
  await expect(page.getByTestId("share-dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await page.goto("/#/vorlagen");
  await page.getByTestId("tpl-view-list").click();
  await expect(page.getByTestId("tpl-table")).toBeVisible();
  await page.getByTestId("tpl-view-cards").click();
  await expect(page.locator(".tpl-grid")).toBeVisible();
});

test("app switcher: Studio stand-in has its own navigation and shared inbox, and switches back", async ({ page }) => {
  await page.goto("/#/");
  await page.getByTestId("app-switch").click();
  await page.getByTestId("app-studio").click();
  await expect(page.getByTestId("brand")).toContainText("Studio");
  await expect(page.getByTestId("nav-studio-meine")).toBeVisible();
  await expect(page.getByTestId("nav-aufgaben")).toHaveCount(0);
  await page.getByTestId("nav-studio-aufgaben").click();
  await expect(page.getByTestId("studio-inbox")).toContainText("Studio");
  await page.getByTestId("studio-task-a1").click();
  await expect(page.getByTestId("brand")).toContainText("Flow");
  await expect(page.getByTestId("task-context")).toBeVisible();
  await page.getByTestId("app-switch").click();
  await expect(page.getByTestId("app-flow")).toHaveAttribute("aria-current", "page");
});

test("people and groups come from Keycloak", async ({ page }) => {
  await page.goto("/#/");
  await asRole(page, "admin");
  await page.goto("/#/einstellungen");
  await expect(page.getByTestId("directory")).toContainText("Keycloak");
  await page.goto("/#/ablaeufe");
  await expect(page.getByText("Entra ID")).toHaveCount(0);
});

test("mobile task card: the list never decides, a decision needs a fresh sign-in", async ({ page }) => {
  await page.goto("/#/aufgaben");
  await page.getByTestId("open-mobile").click();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByTestId("mobile-list")).toBeVisible();
  await expect(page.getByTestId("mobile-list").getByRole("button")).toHaveCount(0);
  await page.screenshot({ path: `${shots}/mobile-list.png`, fullPage: true });
  await page.getByTestId("mobile-card-a1").click();
  await expect(page.getByTestId("mobile-context")).toContainText("Woher");
  await expect(page.getByTestId("decide-approve")).toHaveCount(0);
  await page.getByTestId("mobile-decide").click();
  await expect(page.getByTestId("mobile-reauth")).toContainText("Anmeldung bestätigen");
  await page.screenshot({ path: `${shots}/mobile-reauth.png`, fullPage: true });
  await page.getByTestId("mobile-reauth-ok").click();
  await page.getByTestId("decide-approve").click();
  await page.getByTestId("decide-confirm").click();
  await expect(page.getByTestId("mobile-done")).toContainText("protokolliert");
  await page.goto("/#/mobil");
  await expect(page.getByTestId("mobile-card-a1")).toHaveCount(0);
  const width = await page.evaluate(() => document.documentElement.scrollWidth);
  expect(width).toBeLessThanOrEqual(390);
});

test("version reviews stay on a large screen", async ({ page }) => {
  await page.goto("/#/");
  await asRole(page, "pruefung");
  await page.setViewportSize({ width: 390, height: 844 });
  await page.evaluate(() => (window.location.hash = "#/mobil/a4"));
  await expect(page.getByTestId("mobile-desk")).toBeVisible();
  await expect(page.getByTestId("mobile-decide")).toHaveCount(0);
});

test("release review shows purpose, legal basis and gaps as fixed sentences", async ({ page }) => {
  await page.goto("/#/");
  await asRole(page, "pruefung");
  await page.goto("/#/aufgaben/a4");
  const explain = page.getByTestId("review-explain");
  await expect(explain).toContainText("Zweck: „Anschaffungen beantragen und genehmigen“.");
  await expect(explain).toContainText("rechtliche Verpflichtung (Art. 6 Abs. 1 lit. c DSGVO), § 147 AO");
  await expect(explain).toContainText("Aufbewahrung: Buchungsbeleg.");
  await page.screenshot({ path: `${shots}/release-explain.png`, fullPage: true });
});

test("employee data: works council slot, gaps block, advice does not", async ({ page }) => {
  await page.goto("/#/");
  await asRole(page, "datenverantwortung");
  await page.goto("/#/aufgaben/a6");
  const explain = page.getByTestId("review-explain");
  await expect(explain).toContainText("Betroffene: Beschäftigte.");
  await expect(explain).toContainText("Betriebsrat: Zustimmung nötig.");
  await expect(explain.locator(".explain--advice")).toContainText("C-34/21");
  await expect(explain.locator(".explain--gap")).toHaveCount(0);
  await expect(page.getByTestId("review-slots")).toContainText("Betriebsrat");
  await page.screenshot({ path: `${shots}/release-works-council.png`, fullPage: true });
});

test("knowledge lookup: topic, pinned sources, whose rights, fixed outcomes", async ({ page }) => {
  await openEditor(page, "r1");
  await page.locator(".node__main", { hasText: "Passende Unterlagen suchen" }).click();
  // R1 starts by mail, not by a person: the map does not answer for it yet (C3).
  await expect(page.getByTestId("lookup-identity")).toContainText("nicht durch eine Person");
  await expect(page.locator("select#f-wissen-thema")).toHaveValue("Vertrieb › Preise und Verträge");
  await expect(page.getByRole("list", { name: "Gewählt" })).toContainText("Dokumente › Verträge");
  await expect(page.locator(".branches__title")).toHaveText("Ausgänge");
  await expect(page.locator(".branch-edit input")).toHaveCount(3);
  await expect(page.locator(".branch-edit input").nth(1)).toHaveValue("Nichts gefunden");
  await expect(page.locator(".branch-edit input").nth(1)).toBeDisabled();
  await page.screenshot({ path: `${shots}/lookup-v2.png` });

  await openEditor(page, "r4");
  await page.locator(".node__main").nth(1).click();
  await page.keyboard.press("/");
  await page.keyboard.type("Wissen");
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("lookup-identity")).toContainText("mit den Rechten der Person, die den Ablauf startet");
  await expect(page.getByLabel("Erlaubte Quellen · Pflicht")).toBeVisible();
});
