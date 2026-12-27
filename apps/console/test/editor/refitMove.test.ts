import { describe, expect, it } from "vitest";
import { FOCUS_ZOOM, personMoved } from "../../src/editor/refit";

describe("a view the person moved stays theirs (backlog: refit)", () => {
  const at = { x: 10, y: 20, zoom: 1 };

  it("counts only a real move or scale by the person", () => {
    const click = new MouseEvent("mousedown");
    expect(personMoved(click, at, { ...at })).toBe(false);
    expect(personMoved(click, at, { ...at, x: 10.3 })).toBe(false);
    expect(personMoved(click, at, { ...at, y: 60 })).toBe(true);
    expect(personMoved(click, at, { ...at, zoom: 1.2 })).toBe(true);
  });

  it("never counts a move the view made on its own", () => {
    expect(personMoved(null, at, { ...at, x: 300 })).toBe(false);
    expect(personMoved(new MouseEvent("mousedown"), null, { ...at, x: 300 })).toBe(false);
  });

  it("draws the cards of the focus view at a scale where 12 px text is 11 px or more", () => {
    expect(12 * FOCUS_ZOOM).toBeGreaterThanOrEqual(11);
  });
});
