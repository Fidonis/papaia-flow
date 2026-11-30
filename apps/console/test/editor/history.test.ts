import { describe, expect, it } from "vitest";
import { begin, record, redo, undo } from "../../src/editor/history";

describe("undo and redo", () => {
  it("walks five changes back and forth", () => {
    let history = begin(0);
    for (let n = 1; n <= 5; n += 1) {
      history = record(history, n);
    }
    for (let n = 4; n >= 0; n -= 1) {
      history = undo(history);
      expect(history.present).toBe(n);
    }
    expect(undo(history)).toBe(history);
    for (let n = 1; n <= 5; n += 1) {
      history = redo(history);
      expect(history.present).toBe(n);
    }
    expect(redo(history)).toBe(history);
  });

  it("drops the redo steps after a new change", () => {
    const history = record(undo(record(record(begin("a"), "b"), "c")), "d");
    expect(history.present).toBe("d");
    expect(history.future).toEqual([]);
    expect(undo(history).present).toBe("b");
  });

  it("keeps at most the limit of past states", () => {
    let history = begin(0, 3);
    for (let n = 1; n <= 10; n += 1) {
      history = record(history, n);
    }
    expect(history.past).toEqual([7, 8, 9]);
  });

  it("records nothing when the state is the same", () => {
    const history = begin("a");
    expect(record(history, "a")).toBe(history);
  });
});
