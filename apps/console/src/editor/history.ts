// Undo and redo of the editor (oberflaeche 6.1 no. 9, FLO-04-A9): every
// change is a new state; undo and redo walk the states without changing them.

export interface History<T> {
  readonly past: readonly T[];
  readonly present: T;
  readonly future: readonly T[];
  readonly limit: number;
}

export const HISTORY_LIMIT = 100;

export function begin<T>(present: T, limit: number = HISTORY_LIMIT): History<T> {
  return { past: [], present, future: [], limit };
}

/** A new state; the states that could be redone are dropped. */
export function record<T>(history: History<T>, next: T): History<T> {
  if (Object.is(next, history.present)) {
    return history;
  }
  return {
    past: [...history.past, history.present].slice(-history.limit),
    present: next,
    future: [],
    limit: history.limit,
  };
}

export function undo<T>(history: History<T>): History<T> {
  const previous = history.past.at(-1);
  if (history.past.length === 0) {
    return history;
  }
  return {
    past: history.past.slice(0, -1),
    present: previous as T,
    future: [history.present, ...history.future],
    limit: history.limit,
  };
}

export function redo<T>(history: History<T>): History<T> {
  if (history.future.length === 0) {
    return history;
  }
  const [next, ...rest] = history.future;
  return { past: [...history.past, history.present], present: next as T, future: rest, limit: history.limit };
}
