// The focus view of a step in the browser (ADR 0213): at 1440 × 1000 and at
// 1280 × 800 the settings take most of the window, the canvas narrows to a
// column of context with the open step and its neighbours, and the text of
// those cards is drawn at 11 px or more on screen. Escape gives the canvas
// back and the focus to the step's card.
import { expect, test, type Page } from "@playwright/test";

/** A picked block opens its settings; the test goes on in the canvas. */
async function closeSettings(page: Page): Promise<void> {
  const side = page.locator(".flow-editor-side");
  await expect(side).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(side).toBeHidden();
}

async function signIn(page: Page, path: string): Promise<void> {
  await page.goto(path);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: "Anna Albrecht" }).click();
}

async function insert(page: Page, point: string, block: string): Promise<void> {
  await page.getByRole("button", { name: point }).click();
  await page.getByRole("dialog", { name: "Baustein wählen" }).getByRole("button", { name: block, exact: true }).click();
  await closeSettings(page);
}

/** Runs in the page: the smallest size on screen of a text in a card of the context column. */
function smallestCardText(canvas: Element): number {
  const viewport = canvas.querySelector<HTMLElement>(".react-flow__viewport");
  const frame = canvas.getBoundingClientRect();
  const scale = viewport === null ? 1 : new DOMMatrixReadOnly(getComputedStyle(viewport).transform).a;
  let smallest = Number.POSITIVE_INFINITY;
  for (const card of canvas.querySelectorAll<HTMLElement>(".flow-editor-step")) {
    const box = card.getBoundingClientRect();
    // Only the cards the column shows.
    if (box.right <= frame.left || box.left >= frame.right || box.bottom <= frame.top || box.top >= frame.bottom) continue;
    const walker = document.createTreeWalker(card, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
      const parent = node.parentElement;
      if (parent === null || (node.textContent ?? "").trim() === "" || parent.closest("[aria-hidden='true'], .pk-sr-only") !== null) continue;
      smallest = Math.min(smallest, parseFloat(getComputedStyle(parent).fontSize) * scale);
    }
  }
  return smallest;
}

for (const size of [
  { width: 1440, height: 1000 },
  { width: 1280, height: 800 },
]) {
  test(`at ${size.width} × ${size.height} the settings take most of the window and the cards stay readable`, async ({ page }) => {
    await page.setViewportSize(size);
    await signIn(page, "/workflows");
    await page.getByRole("link", { name: "Neuer Ablauf" }).click();
    await page.getByLabel("Titel", { exact: true }).fill(`Fokus ${size.width}`);
    await page.getByLabel("Ordner", { exact: true }).selectOption("/personal");
    await page.getByRole("radio", { name: /Ein Dienstkonto/ }).check();
    // The list appears only when more than one account is usable.
    const accounts = page.getByLabel("Dienstkonto", { exact: true });
    if ((await accounts.count()) > 0) {
      await accounts.selectOption("svc-flow-office");
    }
    await page.getByRole("button", { name: "Ablauf anlegen" }).click();
    await insert(page, "Auslöser einfügen", "Formular");
    await insert(page, "Schritt nach Formular einfügen", "Freigabe");
    await insert(page, "Schritt nach Freigabe einfügen", "Dokument ablegen");

    await page.getByRole("button", { name: "Aktionen für Freigabe" }).click();
    await page.getByRole("menuitem", { name: "Einstellungen …" }).click();
    const form = page.getByRole("form", { name: "Einstellungen für Freigabe" });
    await expect(form).toBeVisible();

    // The whole width: the workflow is not drawn beside the settings.
    const editor = (await page.locator(".flow-editor-body").boundingBox())!;
    const whole = (await page.locator(".flow-editor-side").boundingBox())!;
    expect(whole.width / editor.width, "share of the settings").toBeGreaterThan(0.9);
    // The editor's compact size: a text field is 2 rem high, not the kit's 2.5 rem.
    const name = (await form.getByRole("textbox", { name: "Bezeichnung" }).boundingBox())!;
    expect(name.height, "height of a text field").toBeLessThanOrEqual(33);
    // No card of the canvas shows through the settings: what lies at a card's
    // place is the form.
    const covered = await page.locator(".react-flow__node-step").evaluateAll((nodes) =>
      nodes.map((n) => {
        const r = n.getBoundingClientRect();
        const top = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
        return top === null || top.closest(".flow-editor-view") === null;
      }),
    );
    expect(covered.length).toBeGreaterThan(0);
    expect(covered.every(Boolean), "cards hidden behind the settings").toBe(true);

    // On demand the workflow shows beside them; the settings keep most of the window.
    await page.getByRole("button", { name: "Ablauf daneben zeigen" }).click();
    const side = (await page.locator(".flow-editor-side").boundingBox())!;
    expect(side.width / editor.width, "share of the settings").toBeGreaterThan(0.6);
    expect(side.height, "the settings fill the height").toBeGreaterThan(size.height * 0.5);

    // The context column shows the open step and its neighbours, readable.
    const canvas = page.locator(".flow-editor-canvas");
    const column = (await canvas.boundingBox())!;
    expect(column.width).toBeLessThanOrEqual(20 * 16 + 1);
    await expect(page.locator(".flow-editor-zoom")).toBeHidden();
    for (const name of ["Aktionen für Freigabe", "Aktionen für Formular", "Aktionen für Dokument ablegen"]) {
      await expect
        .poll(async () => {
          const box = await canvas.getByRole("button", { name }).boundingBox();
          const x = box === null ? -1 : box.x + box.width / 2;
          const y = box === null ? -1 : box.y + box.height / 2;
          return x >= column.x && x <= column.x + column.width && y >= column.y && y <= column.y + column.height;
        }, `${name} in the context column`)
        .toBe(true);
    }
    await expect.poll(() => canvas.evaluate(smallestCardText), "card text on screen in px").toBeGreaterThanOrEqual(11);

    // Back: the whole canvas, the focus on the step's card.
    await page.keyboard.press("Escape");
    await expect(form).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Aktionen für Freigabe" })).toBeFocused();
  });
}

test("a start field's checkbox stands on one line with its label", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await signIn(page, "/workflows");
  await page.getByRole("link", { name: "Neuer Ablauf" }).click();
  await page.getByLabel("Titel", { exact: true }).fill("Fokus Startfeld");
  await page.getByLabel("Ordner", { exact: true }).selectOption("/personal");
  await page.getByRole("radio", { name: /Ein Dienstkonto/ }).check();
  const accounts = page.getByLabel("Dienstkonto", { exact: true });
  if ((await accounts.count()) > 0) {
    await accounts.selectOption("svc-flow-office");
  }
  await page.getByRole("button", { name: "Ablauf anlegen" }).click();
  await page.getByRole("button", { name: "Auslöser einfügen" }).click();
  await page.getByRole("dialog", { name: "Baustein wählen" }).getByRole("button", { name: /^Von Hand starten/ }).click();
  await page.getByRole("button", { name: "Feld hinzufügen" }).click();

  const box = (await page.getByRole("checkbox", { name: "Pflichtangabe" }).boundingBox())!;
  const label = (await page.locator(".flow-start-field-check > label").first().boundingBox())!;
  expect(label.x, "the label after the box").toBeGreaterThan(box.x + box.width - 1);
  expect(Math.abs(label.y + label.height / 2 - (box.y + box.height / 2)), "on one line").toBeLessThan(6);
});

/** Runs in the page: the scale and offset of the canvas view. */
function viewOf(canvas: Element): string {
  const viewport = canvas.querySelector<HTMLElement>(".react-flow__viewport");
  return viewport === null ? "" : getComputedStyle(viewport).transform;
}

test("Escape with changes asks first, and the person's own view comes back after the focus view", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await signIn(page, "/workflows");
  await page.getByRole("link", { name: "Neuer Ablauf" }).click();
  await page.getByLabel("Titel", { exact: true }).fill("Fokus zurück");
  await page.getByLabel("Ordner", { exact: true }).selectOption("/personal");
  await page.getByRole("radio", { name: /Ein Dienstkonto/ }).check();
  // The list appears only when more than one account is usable.
  const accounts = page.getByLabel("Dienstkonto", { exact: true });
  if ((await accounts.count()) > 0) {
    await accounts.selectOption("svc-flow-office");
  }
  await page.getByRole("button", { name: "Ablauf anlegen" }).click();
  await insert(page, "Auslöser einfügen", "Formular");
  await insert(page, "Schritt nach Formular einfügen", "Freigabe");

  // The person's own scale.
  const canvas = page.locator(".flow-editor-canvas");
  // Smaller than the fit: the small workflow fits at the largest scale already.
  for (let n = 0; n < 2; n += 1) {
    await page.locator(".react-flow__controls-zoomout").click();
  }
  await page.waitForTimeout(400);
  const own = await canvas.evaluate(viewOf);

  await page.getByRole("button", { name: "Aktionen für Freigabe" }).click();
  await page.getByRole("menuitem", { name: "Einstellungen …" }).click();
  const form = page.getByRole("form", { name: "Einstellungen für Freigabe" });
  const name = form.getByRole("textbox", { name: "Bezeichnung" });
  await name.fill("Freigabe der Leitung");
  await name.press("Escape");
  const dialog = page.getByRole("dialog", { name: "Änderungen übernehmen?" });
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", { name: "Zurück" }).click();
  await expect(dialog).toHaveCount(0);
  // With the focus on a button of the form as well.
  await form.getByRole("button", { name: "Übernehmen" }).focus();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", { name: "Verwerfen" }).click();
  await expect(form).toHaveCount(0);
  await expect.poll(() => canvas.evaluate(viewOf), "the view the person left").toBe(own);
});

test("the note of a step opens over its settings and is kept", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await signIn(page, "/workflows");
  await page.getByRole("link", { name: "Neuer Ablauf" }).click();
  await page.getByLabel("Titel", { exact: true }).fill("Notiz im Fokus");
  await page.getByLabel("Ordner", { exact: true }).selectOption("/personal");
  await page.getByRole("button", { name: "Ablauf anlegen" }).click();
  await insert(page, "Auslöser einfügen", "Formular");
  await insert(page, "Schritt nach Formular einfügen", "Freigabe");

  await page.getByRole("button", { name: "Aktionen für Freigabe" }).click();
  await page.getByRole("menuitem", { name: "Einstellungen …" }).click();
  const form = page.getByRole("form", { name: "Einstellungen für Freigabe" });
  await form.getByRole("button", { name: "Notiz", exact: true }).click();
  const note = page.getByRole("dialog", { name: /Notiz/ });
  await expect(note).toBeVisible();
  // Visible on top: the point in its middle belongs to the note, not to the form below.
  const onTop = await note.evaluate((el) => {
    const box = el.getBoundingClientRect();
    return el.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
  });
  expect(onTop).toBe(true);
  await note.getByRole("textbox").fill("Leitung fragt bei Beträgen über 5000 Euro nach.");
  await note.getByRole("button", { name: "Notiz speichern" }).click();
  await expect(note).toHaveCount(0);
  await expect(form).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.locator(".flow-editor-note")).toContainText("Leitung fragt bei Beträgen über 5000 Euro nach.");
});
