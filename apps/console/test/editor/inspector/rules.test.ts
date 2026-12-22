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
  const none = { section: false, onError: false, timeout: false, retry: false, key: false, safe: false };

  it("offers nothing on a trigger, an end and a branch", () => {
    expect(failureRule({ type: "form@1", trigger: true })).toEqual(none);
    expect(failureRule({ type: "end@1", trigger: false })).toEqual(none);
    expect(failureRule({ type: "switch@1", trigger: false })).toEqual(none);
  });

  it("offers no time limit and no attempts for a value step, whose run the planner works out itself", () => {
    for (const type of ["set@1", "transform@1", "data@1", "block@1", "try@1"]) {
      expect(failureRule({ type, trigger: false })).toEqual(none);
    }
  });

  it("offers attempts without a key only for what the planner repeats as it is", () => {
    expect(failureRule({ type: "llm@1", trigger: false, effect: "read" })).toEqual({ section: true, onError: true, timeout: true, retry: true, key: false, safe: true });
    expect(failureRule({ type: "state.get@1", trigger: false })).toMatchObject({ retry: true, key: false, safe: true });
  });

  it("offers the key beside the attempts for every other step, a read included", () => {
    expect(failureRule({ type: "notify@1", trigger: false, effect: "send" })).toEqual({ section: true, onError: true, timeout: true, retry: true, key: true, safe: false });
    expect(failureRule({ type: "http/get@1", trigger: false, effect: "read" })).toEqual({ section: true, onError: true, timeout: true, retry: true, key: true, safe: false, reads: true });
  });

  it("offers one attempt only for a wait, an approval, a batch and a subflow", () => {
    for (const type of ["approval@1", "wait_signal@1", "batch@1", "subflow@1"]) {
      expect(failureRule({ type, trigger: false })).toMatchObject({ section: true, timeout: true, retry: false, key: false });
    }
  });

  it("offers no time limit where the planner does not use it: a wait and a review", () => {
    for (const type of ["wait@1", "validate@1"]) {
      expect(failureRule({ type, trigger: false })).toMatchObject({ timeout: false, retry: false, key: false });
    }
  });

  it("offers \"Bei Fehler\" only where the run honours it", () => {
    expect(failureRule({ type: "subflow@1", trigger: false })).toMatchObject({ onError: false, timeout: true, retry: false, key: false });
    expect(failureRule({ type: "set@1", trigger: false }).onError).toBe(false);
    expect(failureRule({ type: "mail/send@1", trigger: false }).onError).toBe(true);
  });

  it("knows the blocks that only steer the run", () => {
    expect(onlySteers("switch@1")).toBe(true);
    expect(onlySteers("for@1")).toBe(true);
    expect(onlySteers("set@1")).toBe(false);
  });
});
