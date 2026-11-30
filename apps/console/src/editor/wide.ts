// Whether the window is wide enough to build (interface spec 5 and 6.1 no. 10):
// below 1024 CSS pixels the editor shows the fixed sentence of PLT-75-A8 and a
// link back instead of a layout that cannot be operated. Viewing and running
// what was built stays usable at 320 px on its own pages.

import { useSyncExternalStore } from "react";

export const WIDE_QUERY = "(min-width: 1024px)";

function query(): MediaQueryList | null {
  return typeof window.matchMedia === "function" ? window.matchMedia(WIDE_QUERY) : null;
}

function subscribe(changed: () => void): () => void {
  const list = query();
  list?.addEventListener("change", changed);
  return () => list?.removeEventListener("change", changed);
}

// Without media queries (no layout engine) the editor counts as wide.
function snapshot(): boolean {
  return query()?.matches ?? true;
}

export function useWide(): boolean {
  return useSyncExternalStore(subscribe, snapshot, () => true);
}
