// Folded lanes of a large workflow (power-user round, 2026-12-30): the steps
// of a lane (a case of a branch, "Sonst", a loop's body, an error path) can
// be folded on the canvas to one line. Folding is a view of this browser, not
// a part of the definition. A lane is named by the id of the step that holds
// it and the rest of its pointer ("pruefen/cases/0/steps"), so it keeps its
// name when steps above it move.

import { MAIN, nestedLists, type Definition } from "./structure";

type Item = Readonly<Record<string, unknown>>;

function isItem(value: unknown): value is Item {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export const NO_FOLDS: ReadonlySet<string> = new Set();

/** The name of the lane at `at` of the step `stepId` at `pointer`. */
export function foldKey(stepId: string, pointer: string, at: string): string {
  return `${stepId}${at.slice(pointer.length)}`;
}

/** The ids of every step in the lane, the steps of its own lanes included. */
export function stepsInside(items: readonly unknown[], at: string): string[] {
  const out: string[] = [];
  items.forEach((item, index) => {
    if (!isItem(item)) {
      return;
    }
    out.push(String(item.id ?? ""));
    for (const [nested, inner] of nestedLists(item, `${at}/${index}`)) {
      out.push(...stepsInside(nested, inner));
    }
  });
  return out;
}

/** The lanes around each step, outermost first. */
function lanesAround(definition: Definition): Map<string, string[]> {
  const out = new Map<string, string[]>();
  const walk = (items: readonly unknown[], list: string, path: readonly string[]) => {
    items.forEach((item, index) => {
      if (!isItem(item)) {
        return;
      }
      const id = String(item.id ?? "");
      const pointer = `${list}/${index}`;
      out.set(id, [...path]);
      for (const [nested, at] of nestedLists(item, pointer)) {
        walk(nested, at, [...path, foldKey(id, pointer, at)]);
      }
    });
  };
  const spec = definition.spec;
  walk(isItem(spec) && Array.isArray(spec.steps) ? spec.steps : [], MAIN, []);
  return out;
}

/** The folds without the lanes around the step: it is shown on the canvas again. */
export function unfoldAround(definition: Definition, folded: ReadonlySet<string>, id: string): ReadonlySet<string> {
  const around = lanesAround(definition).get(id) ?? [];
  if (!around.some((key) => folded.has(key))) {
    return folded;
  }
  const next = new Set(folded);
  for (const key of around) {
    next.delete(key);
  }
  return next;
}

const KEY = "flow-editor-folds:";
/** The most folded lanes kept per workflow. */
const MOST = 200;

/** The lanes the person folded in this browser, for the workflow. */
export function readFolds(workflow: string): ReadonlySet<string> {
  if (workflow === "") {
    return NO_FOLDS;
  }
  try {
    const raw = window.localStorage.getItem(KEY + workflow);
    const value: unknown = raw === null ? [] : JSON.parse(raw);
    return Array.isArray(value) ? new Set(value.filter((v): v is string => typeof v === "string").slice(0, MOST)) : NO_FOLDS;
  } catch {
    return NO_FOLDS;
  }
}

export function writeFolds(workflow: string, folded: ReadonlySet<string>): void {
  if (workflow === "") {
    return;
  }
  try {
    if (folded.size === 0) {
      window.localStorage.removeItem(KEY + workflow);
    } else {
      window.localStorage.setItem(KEY + workflow, JSON.stringify([...folded].slice(0, MOST)));
    }
  } catch {
    // Without storage the lanes open unfolded next time.
  }
}
