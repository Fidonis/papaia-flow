// The symbols a workflow may show (metadata.icon): the closed list of the
// definition schema (WORKFLOW_ICONS in papaia_flow_definition.schema), each a
// drawing of the kit's sprite. A test compares both lists.
export const WORKFLOW_ICONS = [
  "flow",
  "mail",
  "mail-open",
  "inbox",
  "send",
  "reply-all",
  "file-text",
  "file-spreadsheet",
  "folder",
  "archive",
  "paperclip",
  "calendar",
  "clock",
  "bell",
  "chart-column",
  "chart-line",
  "database",
  "table",
  "server",
  "cloud",
  "shield-check",
  "key",
  "lock",
  "user",
  "house",
  "work",
  "flag",
  "pin",
  "sparkles",
  "messages-square",
  "presentation",
  "search",
  "settings",
  "plug",
] as const;

export type WorkflowIcon = (typeof WORKFLOW_ICONS)[number];

export const DEFAULT_ICON: WorkflowIcon = "flow";

/** The symbol to draw for a stored value: one of the list, else the default. */
export function iconOf(value: unknown): WorkflowIcon {
  return typeof value === "string" && (WORKFLOW_ICONS as readonly string[]).includes(value) ? (value as WorkflowIcon) : DEFAULT_ICON;
}
