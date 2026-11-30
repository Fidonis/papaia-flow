// Tab through every page of ui/pages.yaml in both themes (PLT-75-A2, A3):
// every stop shows a focus outline of at least 2 px with 3:1 against the
// background next to it, the stops follow the reading order of the page, and
// Tab comes back to the first stop (no keyboard trap).
import { expect, test } from "@playwright/test";

import { open, PAGES, tabThrough, THEMES } from "./checks";

for (const theme of THEMES) {
  test.describe(`${theme} theme`, () => {
    test.use({ colorScheme: theme, reducedMotion: "reduce", viewport: { width: 1440, height: 900 } });

    for (const path of PAGES) {
      test(`${path}: tab order, focus outline, no keyboard trap`, async ({ page }) => {
        await open(page, path, theme);
        const walk = await tabThrough(page);
        expect(walk.stops, "the page has stops").toBeGreaterThan(0);
        expect(walk.findings, "focus outline and order (PLT-75-A2, A3)").toEqual([]);
        expect(walk.wrapped, "Tab comes back to the first stop (no keyboard trap, PLT-75-A2)").toBe(true);
      });
    }
  });
}
