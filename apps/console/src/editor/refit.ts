// The computed canvas fits the workflow into its box when it first shows; the
// box changes when the palette folds, a test run's result opens below it, the
// settings of a step take their column, or the window changes. Then the
// workflow is fitted into the new box again, so no step lies outside of it.

import { useCallback, useEffect, useRef, type RefObject } from "react";
import type { FitViewOptions, ReactFlowInstance } from "@xyflow/react";

export function useRefit<T extends HTMLElement>(options: FitViewOptions): {
  readonly box: RefObject<T | null>;
  readonly onInit: (instance: ReactFlowInstance) => void;
} {
  const box = useRef<T>(null);
  const instance = useRef<ReactFlowInstance | null>(null);
  const fit = useRef(options);
  fit.current = options;
  const onInit = useCallback((given: ReactFlowInstance) => {
    instance.current = given;
  }, []);
  useEffect(() => {
    const element = box.current;
    if (element === null || typeof ResizeObserver === "undefined") {
      return undefined;
    }
    let last = "";
    const observer = new ResizeObserver(([entry]) => {
      const size = entry === undefined ? "" : `${Math.round(entry.contentRect.width)}x${Math.round(entry.contentRect.height)}`;
      if (size !== last) {
        const first = last === "";
        last = size;
        // The first size is the one the canvas fitted itself into already.
        // The canvas takes its own new size first; the fit follows a frame later.
        if (!first) {
          requestAnimationFrame(() => void instance.current?.fitView(fit.current));
        }
      }
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return { box, onInit };
}
