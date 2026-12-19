// Favourite workflows of the library (#63): a convenience of the person in
// this browser, kept in its local storage. Nothing depends on it; without
// storage the library shows no favourites and works as before.

const KEY = "flow-favourites";
const MAX = 200;
const NAME = /^[a-z][a-z0-9-]{0,62}$/;

export function readFavourites(): ReadonlySet<string> {
  try {
    const raw = window.localStorage.getItem(KEY);
    const list: unknown = raw === null ? [] : JSON.parse(raw);
    return new Set(Array.isArray(list) ? list.filter((n): n is string => typeof n === "string" && NAME.test(n)).slice(0, MAX) : []);
  } catch {
    return new Set();
  }
}

/** The favourites with `workflow` added or removed; kept when the browser allows it. */
export function toggleFavourite(current: ReadonlySet<string>, workflow: string): ReadonlySet<string> {
  const next = new Set(current);
  if (next.has(workflow)) {
    next.delete(workflow);
  } else if (NAME.test(workflow) && next.size < MAX) {
    next.add(workflow);
  }
  try {
    window.localStorage.setItem(KEY, JSON.stringify([...next]));
  } catch {
    // Not kept; the choice holds for this page.
  }
  return next;
}
