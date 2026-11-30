// Whether a media query matches, kept up to date with the window. Without
// media queries (no layout engine, as in the unit tests) the fallback holds.
import { useCallback, useSyncExternalStore } from "react";

function list(query: string): MediaQueryList | null {
  return typeof window.matchMedia === "function" ? window.matchMedia(query) : null;
}

export function useMedia(query: string, fallback: boolean): boolean {
  const subscribe = useCallback(
    (changed: () => void) => {
      const media = list(query);
      media?.addEventListener("change", changed);
      return () => media?.removeEventListener("change", changed);
    },
    [query],
  );
  const snapshot = useCallback(() => list(query)?.matches ?? fallback, [query, fallback]);
  return useSyncExternalStore(subscribe, snapshot, () => fallback);
}
