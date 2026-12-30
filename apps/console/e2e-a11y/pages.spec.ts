// Every page of ui/pages.yaml in both themes (PLT-75-A1, A4, A6, A7, A11;
// FLO-13-A1, A2): axe at rest, with every menu and every dialog of the page
// open (the dialogs through the control that opens them; closing one puts the
// focus back on that control, A2), the structure of the page, no transition
// with reduced motion, and reflow at 390 and 320 px and at 200 % zoom with
// the text spacing of WCAG 1.4.12 forced. The builders are checked for their
// layout in editor.spec.ts.
import { expect, test, type Locator, type Page } from "@playwright/test";

import {
  axeFindings,
  axeRun,
  collectMotion,
  EDITORS,
  landmarkFindings,
  layoutAt,
  open,
  PAGES,
  quiet,
  TEXT_SPACING,
  THEMES,
} from "./checks";

/** A dialog of a page and the steps that open it; the last step returns the control that opened it. */
interface Opener {
  name: string;
  open: (page: Page) => Promise<Locator>;
  /** what is open afterwards, when it is no dialog or menu (the editor's settings panel) */
  shown?: (page: Page) => Locator;
}

const button = (name: string) => async (page: Page) => {
  const control = page.getByRole("button", { name, exact: true });
  await control.click();
  return control;
};

const DIALOGS: Record<string, Opener[]> = {
  "/runs/7": [{ name: "resume", open: button("Fortsetzen") }],
  "/workflows": [
    {
      name: "share",
      open: async (page) => {
        const summary = page.locator('summary[aria-label="Weitere Aktionen für Urlaubsantrag"]');
        await summary.click();
        await summary.locator("xpath=..").getByRole("button", { name: "Teilen" }).click();
        return summary;
      },
    },
  ],
  "/admin/emergency-stop": [
    {
      name: "set",
      open: async (page) => {
        // The page starts with "Ordner"; the whole of Flow needs no folder list (ADR 0225).
        await page.getByRole("radio", { name: "Ganz Flow" }).check();
        await page.locator("#h-reason").fill("Wartung");
        return button("Not-Aus setzen")(page);
      },
    },
    {
      name: "clear",
      // Each active stop is lifted from its row; the reason is asked in the dialog (ADR 0225).
      open: async (page) => {
        const lift = page.getByRole("button", { name: /^Not-Aus für .* aufheben$/ }).first();
        await lift.click();
        return lift;
      },
    },
  ],
  "/workflows/leave-request/edit": [
    { name: "insert", open: button("Schritt nach Antrag einfügen") },
    {
      name: "step-menu",
      open: async (page) => {
        const control = page.getByRole("button", { name: "Aktionen für Antrag" });
        await control.click();
        await expect(page.getByRole("menu")).toBeVisible();
        return control;
      },
    },
    {
      name: "settings",
      open: async (page) => {
        const control = page.getByRole("button", { name: "Aktionen für Antrag" });
        await control.click();
        await page.getByRole("menuitem", { name: "Einstellungen …" }).click();
        return control;
      },
      shown: (page) => page.getByRole("form", { name: "Einstellungen für Antrag" }),
    },
    // The step finder (power-user round, 2026-12-30): a combobox in a small dialog.
    { name: "finder", open: button("Schritt suchen") },
  ],
};

for (const path of Object.keys(DIALOGS)) {
  test(`the dialogs of ${path} are on the page list`, () => {
    expect(PAGES).toContain(path);
  });
}

// The kit's reference content of /_kit/specimen, which flow-api serves unchanged (the design
// check compares it with the kit): its menu sample stands open at the start of a line, and the
// kit's panel opens to the left of it, out of every window narrower than the page. The kit places
// its panels; the console keeps its own menus in the window (src/menus.ts). These are the only
// layout findings accepted, on this page only; each must still be found, or the entry is stale.
const KIT_REFERENCE: Readonly<Record<string, readonly string[]>> = {
  "/_kit/specimen": ['outside the window: a.pk-menu-item "Als CSV exportieren"', 'outside the window: button.pk-menu-item "Löschen"'],
};

/** The layout findings of a page at one size, the accepted findings of the kit's reference content taken out. */
async function layoutOf(page: Page, path: string, size: { width: number; height: number }): Promise<string[]> {
  const found = await layoutAt(page, size);
  const accepted = KIT_REFERENCE[path] ?? [];
  for (const entry of accepted) expect(found, `accepted finding still found on ${path}`).toContain(entry);
  return found.filter((f) => !accepted.includes(f));
}

const OPEN = "dialog[open], [role='dialog'], [role='menu']";
// The menus of the frame and of the pages (kit: details.pk-switcher, .pk-account, .pk-menu).
const MENUS = "details.pk-switcher, details.pk-account, details.pk-menu";

for (const theme of THEMES) {
  test.describe(`${theme} theme`, () => {
    test.use({ colorScheme: theme, reducedMotion: "reduce", viewport: { width: 1440, height: 900 } });

    for (const path of PAGES) {
      test(`${path}: axe at rest, with menus and dialogs; structure; motion; reflow; zoom`, async ({ page }) => {
        await open(page, path, theme);
        const runs = [await axeRun(page, path, theme, "rest")];

        expect(await landmarkFindings(page), "structure of the page (PLT-75-A4)").toEqual([]);
        expect(await page.evaluate(collectMotion), "transitions with reduced motion (PLT-75-A11)").toEqual([]);

        // Every menu of the page open (Escape closes it and leaves the focus on its summary), then
        // every other disclosure of the page.
        const menus = page.locator(`:is(${MENUS}) > summary:visible`);
        for (let i = 0; i < (await menus.count()); i++) {
          const summary = menus.nth(i);
          await summary.click();
          await expect(summary.locator("xpath=..")).toHaveAttribute("open", "");
          runs.push(await axeRun(page, path, theme, `menu ${i + 1} open`));
          await page.keyboard.press("Escape");
          await expect(summary.locator("xpath=..")).not.toHaveAttribute("open", "");
          await expect(summary, "focus back on the menu after Escape (PLT-75-A2)").toBeFocused();
        }
        const disclosures = await page.evaluate((menuSelector) => {
          const closed = [...document.querySelectorAll<HTMLDetailsElement>("details:not([open])")].filter(
            (d) => !d.matches(menuSelector) && d.querySelector("summary")?.checkVisibility() === true,
          );
          for (const d of closed) d.open = true;
          return closed.length;
        }, MENUS);
        if (disclosures > 0) runs.push(await axeRun(page, path, theme, "disclosures open"));

        for (const opener of DIALOGS[path] ?? []) {
          await open(page, path, theme);
          const control = await opener.open(page);
          const shown = opener.shown?.(page) ?? page.locator(OPEN).filter({ visible: true });
          await expect(shown.first()).toBeVisible();
          runs.push(await axeRun(page, path, theme, `${opener.name} open`));
          await page.keyboard.press("Escape");
          await expect(shown).toHaveCount(0);
          await expect(control, `focus back after closing ${opener.name} (PLT-75-A2)`).toBeFocused();
        }
        expect(axeFindings(runs), "axe, kit baseline (PLT-75-A1, FLO-13-A1)").toEqual([]);

        if (EDITORS.includes(path)) return;
        await open(page, path, theme);
        expect(await layoutOf(page, path, { width: 390, height: 844 }), "390 px (FLO-13-A2)").toEqual([]);
        expect(await layoutOf(page, path, { width: 320, height: 640 }), "320 px (PLT-75-A6)").toEqual([]);

        // 200 % of 1280 × 800 is a window of 640 × 400 CSS pixels; then the text spacing forced.
        await page.setViewportSize({ width: 1280, height: 800 });
        await open(page, path, theme);
        expect(await layoutOf(page, path, { width: 640, height: 400 }), "200 % zoom (PLT-75-A7)").toEqual([]);
        await page.addStyleTag({ content: TEXT_SPACING });
        await quiet(page);
        expect(await layoutOf(page, path, { width: 640, height: 400 }), "200 % zoom, text spacing (PLT-75-A7)").toEqual([]);
      });
    }
  });
}
