// The cases of a branch (switch@1) as conditions a person puts together: a
// value of the trigger or an earlier step, a comparison and a value. Each
// condition is written as the case's `when` expression and read back from it;
// an expression the form cannot show stays as text and is kept as it is.

/** The comparisons of a condition. */
export const COMPARISONS = ["eq", "ne", "gt", "lt", "contains", "empty", "filled"] as const;
export type Comparison = (typeof COMPARISONS)[number];

/** Comparisons that need no value of their own. */
export const UNARY: ReadonlySet<Comparison> = new Set(["empty", "filled"]);

export interface Condition {
  /** The value compared: a path such as `trigger.data.days` or `steps.lead.output.decision`. */
  readonly subject: string;
  readonly comparison: Comparison;
  /** The value it is compared with, as typed; empty for a comparison without one. */
  readonly value: string;
}

// A step whose id has a dash is read by index: `steps['docs-pdf_text'].output.x`.
const PATH = "[a-z][a-z0-9_]*(?:\\['[a-z][a-z0-9_-]*'\\])?(?:\\.[A-Za-z_][A-Za-z0-9_-]*)+";
const LITERAL = "'(?:[^'\\\\]|\\\\.)*'|-?\\d+(?:\\.\\d+)?|true|false";
const BINARY = new RegExp(`^\\$\\{\\s*(${PATH})\\s*(==|!=|>|<)\\s*(${LITERAL})\\s*\\}$`);
const CONTAINS = new RegExp(`^\\$\\{\\s*(${PATH})\\.contains\\((${LITERAL})\\)\\s*\\}$`);
const SIZE = new RegExp(`^\\$\\{\\s*size\\((${PATH})\\)\\s*(==|>)\\s*0\\s*\\}$`);
const SUBJECT = new RegExp(`^${PATH}$`);

const OPERATORS: Readonly<Record<string, Comparison>> = { "==": "eq", "!=": "ne", ">": "gt", "<": "lt" };
const SYMBOLS: Readonly<Partial<Record<Comparison, string>>> = { eq: "==", ne: "!=", gt: ">", lt: "<" };

/** A literal of an expression as the value a person typed. */
function unquote(literal: string): string {
  return literal.startsWith("'") ? literal.slice(1, -1).replace(/\\(.)/g, "$1") : literal;
}

/** A typed value as a literal: numbers and yes/no as they are, anything else as text. */
export function literal(value: string): string {
  const typed = value.trim();
  if (/^-?\d+(\.\d+)?$/.test(typed) || typed === "true" || typed === "false") {
    return typed;
  }
  return `'${typed.replace(/\\/g, "\\\\").replace(/'/g, "\\'")}'`;
}

/** The condition of a `when` expression, or null when the form cannot show it. */
export function readCondition(when: string): Condition | null {
  const binary = BINARY.exec(when);
  if (binary !== null) {
    return { subject: binary[1] ?? "", comparison: OPERATORS[binary[2] ?? ""] ?? "eq", value: unquote(binary[3] ?? "") };
  }
  const contains = CONTAINS.exec(when);
  if (contains !== null) {
    return { subject: contains[1] ?? "", comparison: "contains", value: unquote(contains[2] ?? "") };
  }
  const size = SIZE.exec(when);
  if (size !== null) {
    return { subject: size[1] ?? "", comparison: size[2] === "==" ? "empty" : "filled", value: "" };
  }
  return null;
}

/** The `when` expression of a condition, or null while it is incomplete. */
export function writeCondition(condition: Condition): string | null {
  const subject = condition.subject.trim();
  if (!SUBJECT.test(subject)) {
    return null;
  }
  if (condition.comparison === "empty" || condition.comparison === "filled") {
    return `\${size(${subject}) ${condition.comparison === "empty" ? "==" : ">"} 0}`;
  }
  if (condition.value.trim() === "") {
    return null;
  }
  if (condition.comparison === "contains") {
    return `\${${subject}.contains(${literal(condition.value)})}`;
  }
  return `\${${subject} ${SYMBOLS[condition.comparison] ?? "=="} ${literal(condition.value)}}`;
}

/** The path of a picked value: `${trigger.data.days}` becomes `trigger.data.days`. */
export function subjectOf(reference: string): string {
  const inner = /^\$\{\s*(.+?)\s*\}$/.exec(reference);
  return inner?.[1] ?? reference;
}

/** The short name of a subject for the canvas: its last part. */
export function subjectName(subject: string): string {
  const parts = subject.split(".");
  return parts[parts.length - 1] ?? subject;
}
