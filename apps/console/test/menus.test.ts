// A menu panel of the kit opens below its summary, aligned to its end. A
// summary near the start of a narrow window would push the panel out of the
// window on the left, where its items cannot be reached (PLT-75-A6, found by
// the browser suite at 390 px on the specimen). The console moves such a panel
// to the start of its menu when it opens and when the window changes.
import { afterEach, describe, expect, it } from "vitest";
import { keepMenusInView, placeMenu } from "../src/menus";

afterEach(() => {
  document.body.innerHTML = "";
});

function menu(open: boolean, left: number, width = 192): { details: HTMLDetailsElement; panel: HTMLElement } {
  document.body.insertAdjacentHTML(
    "beforeend",
    `<details class="pk-menu"${open ? " open" : ""}><summary>…</summary><ul class="pk-menu-panel"><li><button>Teilen</button></li></ul></details>`,
  );
  const details = document.body.lastElementChild as HTMLDetailsElement;
  const panel = details.querySelector<HTMLElement>(".pk-menu-panel")!;
  panel.getBoundingClientRect = () => {
    const shifted = panel.style.left === "0px" ? 16 : left;
    return { left: shifted, right: shifted + width, top: 0, bottom: 40, width, height: 40, x: shifted, y: 0, toJSON: () => ({}) };
  };
  return { details, panel };
}

describe("menu panels stay in the window", () => {
  it("a panel that would start left of the window starts at its menu", () => {
    const { details, panel } = menu(true, -136);
    placeMenu(details, 390);
    expect(panel.style.left).toBe("0px");
    expect(panel.style.right).toBe("auto");
  });

  it("a panel inside the window keeps the kit's place, also after it moved once", () => {
    const { details, panel } = menu(true, -136);
    placeMenu(details, 390);
    panel.getBoundingClientRect = () => ({ left: 180, right: 372, top: 0, bottom: 40, width: 192, height: 40, x: 180, y: 0, toJSON: () => ({}) });
    placeMenu(details, 1440);
    expect(panel.style.left).toBe("");
    expect(panel.style.right).toBe("");
  });

  it("a panel whose start lies under the side bar starts at its menu", () => {
    const { details, panel } = menu(true, 40);
    const bar = document.createElement("nav");
    document.body.append(bar);
    document.elementFromPoint = (x: number) => (x < 64 && panel.style.left !== "0px" ? bar : panel);
    try {
      placeMenu(details, 1440);
      expect(panel.style.left).toBe("0px");
    } finally {
      // @ts-expect-error jsdom has no elementFromPoint of its own
      delete document.elementFromPoint;
    }
  });

  it("a closed menu is left as it is", () => {
    const { details, panel } = menu(false, -136);
    placeMenu(details, 390);
    expect(panel.style.left).toBe("");
  });

  it("places open menus at once, when one opens and when the window changes", () => {
    const first = menu(true, -136);
    const second = menu(false, -50);
    keepMenusInView(document, window);
    expect(first.panel.style.left).toBe("0px");
    second.details.open = true;
    second.details.dispatchEvent(new Event("toggle"));
    expect(second.panel.style.left).toBe("0px");
    first.panel.style.left = "";
    window.dispatchEvent(new Event("resize"));
    expect(first.panel.style.left).toBe("0px");
  });
});
