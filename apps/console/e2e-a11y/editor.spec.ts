// The editor of Flow as a builder (PLT-75-A8, FLO-13-A3): at 1280 × 800 with
// a step's settings open, the catalogue, the canvas and the settings are all
// in the window and can be used at the same time, none of their controls lies
// under another element; below 1024 px the fixed sentence and a link back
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

      const palette = page.getByRole("complementary", { name: "Bausteine" });
      const canvas = page.locator(".flow-editor-canvas");
      const settings = page.getByRole("form", { name: "Einstellungen für Antrag" });
      await expect(settings).toBeVisible();
      for (const [area, name] of [
        [palette, "catalogue"],
        [canvas, "canvas"],
        [settings, "settings"],
      ] as const) {
        await inWindow(page, area, name);
        expect(await area.evaluate(hiddenControls), `controls of the ${name} (FLO-13-A3)`).toEqual([]);
      }

      // Used one after the other while all three stay open.
      await palette.getByLabel("Bausteine suchen").fill("Freigabe");
      await expect(palette.getByRole("button", { name: "Freigabe" })).toBeVisible();
      await expect(settings).toBeVisible();
      await settings.getByLabel("Bezeichnung", { exact: true }).fill("Antrag prüfen");
      await expect(settings.getByLabel("Bezeichnung", { exact: true })).toHaveValue("Antrag prüfen");
      await canvas.getByRole("button", { name: "Aktionen für Kalender" }).focus();
      await expect(canvas.getByRole("button", { name: "Aktionen für Kalender" })).toBeFocused();
      await expect(palette).toBeVisible();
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
