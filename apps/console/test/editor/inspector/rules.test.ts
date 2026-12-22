import { describe, expect, it } from "vitest";
import { conditionRule, failureRule, onlySteers } from "../../../src/editor/inspector/rules";

describe("when the focus view offers the condition (ADR 0213, spec C 3.2)", () => {
  const rule = (type: string, list = "/spec/steps", stored = false, trigger = false) => conditionRule({ type, stored, trigger, list });

  it("closes it for an ordinary step and a trigger", () => {
    expect(rule("mail/send@1")).toEqual({ show: "collapsed" });
    expect(rule("set@1", "/spec/steps/0/steps")).toEqual({ show: "collapsed" });
    expect(rule("form@1", "/spec/triggers", false, true)).toEqual({ show: "collapsed" });
  });

  it("hides it where it means nothing: a branch, steering blocks and a step in a case", () => {
    for (const type of ["switch@1", "parallel@1", "batch@1", "for@1", "repeat@1", "end@1", "wait@1", "wait_signal@1"]) {
      expect(rule(type), type).toEqual({ show: "hidden" });
    }
    expect(rule("set@1", "/spec/steps/0/cases/1/steps")).toEqual({ show: "hidden" });
    expect(rule("set@1", "/spec/steps/0/default")).toEqual({ show: "hidden" });
  });

  it("always shows a stored condition, with the note that a step in a case runs only there", () => {
    expect(rule("switch@1", "/spec/steps", true)).toEqual({ show: "open" });
    expect(rule("set@1", "/spec/steps/0/cases/0/steps", true)).toEqual({ show: "open", inCase: true });
    expect(rule("form@1", "/spec/triggers", true, true)).toEqual({ show: "open" });
  });
});

describe("what \"Wenn etwas schiefgeht\" offers", () => {
  it("offers nothing on a trigger, an end and a branch", () => {
    expect(failureRule({ type: "form@1", trigger: true })).toEqual({ section: false, retry: false, key: false });
    expect(failureRule({ type: "end@1", trigger: false })).toEqual({ section: false, retry: false, key: false });
    expect(failureRule({ type: "switch@1", trigger: false })).toEqual({ section: false, retry: false, key: false });
  });

  it("offers everything for a block that does not say its effect", () => {
    expect(failureRule({ type: "acme/x@1", trigger: false })).toEqual({ section: true, retry: true, key: true });
  });

  it("follows effect and repeatability: no second attempt of what may act only once, a key for what writes or sends", () => {
    expect(failureRule({ type: "llm@1", trigger: false, effect: "read", repeatability: "safe" })).toEqual({ section: true, retry: true, key: false });
    expect(failureRule({ type: "notify@1", trigger: false, effect: "send", repeatability: "at_most_once" })).toEqual({ section: true, retry: false, key: true });
    expect(failureRule({ type: "x/y@1", trigger: false, effect: "write", repeatability: "idempotent" })).toEqual({ section: true, retry: true, key: true });
  });

  it("knows the blocks that only steer the run", () => {
    expect(onlySteers("switch@1")).toBe(true);
    expect(onlySteers("for@1")).toBe(true);
    expect(onlySteers("set@1")).toBe(false);
  });
});
