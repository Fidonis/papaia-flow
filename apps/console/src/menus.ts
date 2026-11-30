// The panel of the kit's menu (classes.menu, classes.menuPanel) opens below its
// summary, aligned to the summary's end. Near the start of a narrow window that
// pushes it out of the window on the left, where its items cannot be reached
// (PLT-75-A6). Such a panel is aligned to the start of its menu instead, when
// the menu opens and when the window changes, on every page that loads the
// console. The specimen shows the kit's content unchanged, without the console.
import { classes } from "@papaia/kit";

const MENU = `details.${classes.menu}`;

/** Put the panel of an open menu back into the window, or back to the kit's place. */
export function placeMenu(details: HTMLDetailsElement, width: number): void {
  const panel = details.querySelector<HTMLElement>(`:scope > .${classes.menuPanel}`);
  if (panel === null || !details.open) {
    return;
  }
  panel.style.left = "";
  panel.style.right = "";
  const box = panel.getBoundingClientRect();
  if (box.left < 0 || box.right > width) {
    // Inline values win over the kit's inset-inline-end: 0; the console is written left to right.
    panel.style.left = "0px";
    panel.style.right = "auto";
  }
}

export function keepMenusInView(doc: Document = document, win: Window = window): void {
  const placeAll = () => {
    for (const details of doc.querySelectorAll<HTMLDetailsElement>(`${MENU}[open]`)) {
      placeMenu(details, win.innerWidth);
    }
  };
  // toggle does not bubble; it is caught on its way down.
  doc.addEventListener(
    "toggle",
    (event) => {
      const target = event.target;
      if (target instanceof HTMLDetailsElement && target.matches(MENU)) {
        placeMenu(target, win.innerWidth);
      }
    },
    true,
  );
  win.addEventListener("resize", placeAll);
  placeAll();
}
