// The editor of Flow as a builder (PLT-75-A8, FLO-13-A3 as of ADR 0213 and
// its addendum 1): at 1280 × 800 with a step's settings open in the focus
// view, the settings take the whole width and the hidden canvas takes no
// focus; with "Ablauf daneben zeigen" the catalogue's rail, the canvas as a
// column of context and the settings are all in the window and can be used
// at the same time, none of their controls lies under another element; the catalogue opens over the context column and leaves
// the settings as they are. Below 1024 px the fixed sentence and a link back
// stand in place of an unusable layout. Both themes.
import { expect, test, type Locator, type Page } from "@playwright/test";

import { EDITORS, layoutAt, NARROW_SENTENCE, open, THEMES } from "./checks";

const EDITOR = "/workflows/leave-request/edit";

/** Runs in the page: the controls of an area that lie outside the window or under another element. */
function hiddenControls(area: Element): string[] {
  const found: string[] = [];
  const controls = area.querySelectorAll<HTMLElement>('a[href], button, input:not([type="hidden"]), select, textarea, summary');
  for (const el of controls) {
    const box = el.getBoundingClientRect();
    if (box.width === 0 || box.height === 0 || getComputedStyle(el).visibility === "hidden") continue;
    const name = (el.getAttribute("aria-label") ?? el.textContent ?? el.id).replace(/\s+/g, " ").trim().slice(0, 40);
    const x = box.left + box.width / 2;
    const y = box.top + box.height / 2;
    // A control of the canvas outside its frame is reached by panning; the frame is checked as a whole.
    const frame = el.closest(".react-flow")?.getBoundingClientRect() ?? null;
    const inFrame = frame === null || (x >= frame.left && x <= frame.right && y >= frame.top && y <= frame.bottom);
    if (!inFrame) continue;
    // A control of a list that scrolls on its own is reached by scrolling it;
    // the list itself is checked as an area.
    const list = el.closest(".flow-editor-palette")?.getBoundingClientRect() ?? null;
    if (list !== null && (y < list.top || y > list.bottom)) continue;
    // So is a control of the settings below their head or above their foot,
    // which stay in place while the settings scroll.
    const side = el.closest(".flow-editor-side");
    if (side !== null && el.closest(".flow-focus-head, .flow-focus-foot") === null) {
      const frame = side.getBoundingClientRect();
      const head = side.querySelector(".flow-focus-head")?.getBoundingClientRect().bottom ?? frame.top;
      const foot = side.querySelector(".flow-focus-foot")?.getBoundingClientRect().top ?? frame.bottom;
      if (y < head || y > foot) continue;
    }
    if (x < 0 || y < 0 || x > window.innerWidth || y > window.innerHeight) {
      found.push(`${name}: outside the window`);
      continue;
    }
    const top = document.elementFromPoint(x, y);
    if (top === null || (top !== el && !el.contains(top) && !top.contains(el))) {
      found.push(`${name}: under ${top?.tagName.toLowerCase() ?? "nothing"}`);
    }
    if (el.closest("[inert]") !== null) found.push(`${name}: inert`);
  }
  return found;
}

async function inWindow(page: Page, area: Locator, name: string): Promise<void> {
  const box = await area.boundingBox();
  expect(box, `${name} is shown`).not.toBeNull();
  const size = page.viewportSize()!;
  expect(box!.x >= 0 && box!.y >= 0 && box!.x + box!.width <= size.width + 1, `${name} lies in the window`).toBe(true);
  expect(box!.y, `${name} starts in the window`).toBeLessThan(size.height);
}

test("the editor is on the page list", () => {
  expect(EDITORS).toContain(EDITOR);
});

for (const theme of THEMES) {
  test.describe(`${theme} theme`, () => {
    test.use({ colorScheme: theme, reducedMotion: "reduce" });

    test("at 1280 × 800 with a step open, catalogue, canvas and settings can be used at once", async ({ page }) => {
      await page.setViewportSize({ width: 1280, height: 800 });
      await open(page, EDITOR, theme);
      await page.getByRole("button", { name: "Aktionen für Antrag" }).click();
      await page.getByRole("menuitem", { name: "Einstellungen …" }).click();

      const rail = page.locator(".flow-editor-rail");
      const canvas = page.locator(".flow-editor-canvas");
      const settings = page.getByRole("form", { name: "Einstellungen für Antrag" });
      await expect(settings).toBeVisible();
      // The form takes the whole width; the canvas behind it is out of reach (addendum 1).
      expect(await canvas.evaluate((c) => c.closest("[inert]") !== null), "the hidden canvas is inert").toBe(true);
      // On demand the workflow shows beside the settings.
      await page.getByRole("button", { name: "Ablauf daneben zeigen" }).click();
      for (const [area, name] of [
        [rail, "catalogue's rail"],
        [canvas, "canvas"],
        [settings, "settings"],
      ] as const) {
        await inWindow(page, area, name);
        expect(await area.evaluate(hiddenControls), `controls of the ${name} (FLO-13-A3)`).toEqual([]);
      }

      // The catalogue opens over the context column; the settings stay usable beside it.
      await rail.getByRole("button", { name: "Bausteine zeigen" }).click();
      const palette = page.getByRole("complementary", { name: "Bausteine" });
      await inWindow(page, palette, "catalogue");
      expect(await palette.evaluate(hiddenControls), "controls of the catalogue (FLO-13-A3)").toEqual([]);
      expect(await settings.evaluate(hiddenControls), "controls of the settings beside the catalogue").toEqual([]);
      await palette.getByLabel("Bausteine suchen").fill("Freigabe");
      await expect(palette.getByRole("button", { name: "Freigabe" })).toBeVisible();
      await settings.getByLabel("Bezeichnung", { exact: true }).fill("Antrag prüfen");
      await expect(settings.getByLabel("Bezeichnung", { exact: true })).toHaveValue("Antrag prüfen");
      await expect(palette).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(palette).toHaveCount(0);
      await canvas.getByRole("button", { name: "Aktionen für Antrag" }).focus();
      await expect(canvas.getByRole("button", { name: "Aktionen für Antrag" })).toBeFocused();
      await expect(settings).toBeVisible();
    });

    test("below 1024 px the fixed sentence and a link back, no unusable layout", async ({ page }) => {
      await page.setViewportSize({ width: 320, height: 640 });
      await open(page, EDITOR, theme);
      await expect(page.getByText(NARROW_SENTENCE, { exact: true })).toBeVisible();
      const back = page.locator("#pk-main").getByRole("link").filter({ hasNotText: "Zum Inhalt" });
      await expect(back.first()).toBeVisible();
      await expect(page.locator(".flow-editor-canvas")).toHaveCount(0);
      expect(await layoutAt(page, { width: 320, height: 640 }), "320 px (PLT-75-A8)").toEqual([]);
    });
  });
}
