import { describe, expect, it } from "vitest";
import { flowNeighbours, walkOrder } from "../../../src/editor/inspector/neighbours";
import type { Definition } from "../../../src/editor/structure";

const flow: Definition = {
  apiVersion: "flow.papaia/v1beta1",
  kind: "Workflow",
  metadata: { name: "n" },
  spec: {
    triggers: [{ id: "start", type: "manual@1" }],
    steps: [
      { id: "read", type: "set@1" },
      {
        id: "pick",
        type: "switch@1",
        cases: [{ when: "${true}", steps: [{ id: "a", type: "set@1" }, { id: "b", type: "set@1" }] }],
        default: [{ id: "c", type: "set@1" }],
      },
      { id: "file", type: "set@1" },
    ],
  },
};

describe("the steps around the open one (ADR 0213)", () => {
  it("names the trigger before the first step and the next step after it", () => {
    expect(flowNeighbours(flow, "start")).toEqual({ before: null, after: "read" });
    expect(flowNeighbours(flow, "read")).toEqual({ before: "start", after: "pick" });
    expect(flowNeighbours(flow, "file")).toEqual({ before: "pick", after: null });
  });

  it("leads from a lane to the step that holds it and on after it", () => {
    expect(flowNeighbours(flow, "a")).toEqual({ before: "pick", after: "b" });
    expect(flowNeighbours(flow, "b")).toEqual({ before: "a", after: "file" });
    expect(flowNeighbours(flow, "c")).toEqual({ before: "pick", after: "file" });
  });

  it("walks the triggers first, then the steps as written", () => {
    expect(walkOrder(flow)).toEqual(["start", "read", "pick", "a", "b", "c", "file"]);
    expect(flowNeighbours(flow, "gone")).toEqual({ before: null, after: null });
  });
});
