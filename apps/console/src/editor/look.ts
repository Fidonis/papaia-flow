// How a block looks on the canvas and in the palette: the colour of its group
// and a symbol of the kit's sprite. A block of an add-on or a provider keeps
// the symbol of its group; a built-in block may have a symbol of its own. The
// colours are the kit's chart tokens (canvas.css), named here by group only.

import type { Group } from "./catalog";
import type { BlockChoice } from "./structure";

export const GROUP_SYMBOL: Readonly<Record<Group, string>> = {
  triggers: "flow",
  connections: "external-link",
  knowledge: "download",
  decisions: "check",
  control: "refresh-cw",
  data: "data",
};

// Built-in blocks by name (the type without its version).
const OWN_SYMBOL: Readonly<Record<string, string>> = {
  manual: "user",
  form: "pencil",
  api: "external-link",
  mcp: "assistant",
  workflow: "flow",
  approval: "circle-check",
  switch: "menu",
  validate: "check",
  llm: "assistant",
  notify: "bell",
  answer: "chat",
  wait: "clock",
  wait_signal: "clock",
  subflow: "flow",
  end: "circle-x",
  "artifact.put": "download",
  "artifact.get": "eye",
  "state.get": "data",
  "state.set": "data",
  emit: "bell",
};

const GROUPS: readonly Group[] = ["triggers", "connections", "knowledge", "decisions", "control", "data"];

export function groupOf(block: BlockChoice | undefined): Group {
  const group = block?.group;
  return GROUPS.find((g) => g === group) ?? (block?.kind === "trigger" ? "triggers" : "data");
}

export function symbolOf(block: BlockChoice | undefined): string {
  const group = groupOf(block);
  if (block === undefined || (group !== "triggers" && group !== "decisions" && group !== "control" && group !== "data")) {
    return GROUP_SYMBOL[group];
  }
  const name = block.type.split("@")[0] ?? "";
  return OWN_SYMBOL[name] ?? GROUP_SYMBOL[group];
}
