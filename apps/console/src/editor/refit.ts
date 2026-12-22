// The computed canvas fits the workflow into its box when it first shows; the
// box changes when the palette folds, a test run's result opens below it, the
// settings of a step take their column, or the window changes. Then the
// workflow is fitted into the new box again, but only when a step would lie
// outside of it: a view the person zoomed or moved stays as it is otherwise.
//
// With `minZoom` the steps are never drawn smaller than that, so their names
// and states stay readable: a workflow too long for the box then starts at
// its top, centred across, and the rest is reached by scrolling.

import { useCallback, useEffect, useRef, type RefObject } from "react";
import type { FitViewOptions, ReactFlowInstance } from "@xyflow/react";

export interface Placement extends FitViewOptions {
  /** Steps are drawn at least at this scale; the view starts at the top instead. */
  readonly minZoom?: number;
}

/** Space above the first step when the workflow starts at the top of the box. */
const TOP = 24;

/**
 * After a change (of the structure or of the box): the whole width of the
 * workflow comes into the box, if need be below the usual least scale down
 * to WIDE_MIN, so no lane lies beside the view; the height fits down to the
 * usual least scale, a longer workflow starts at its top and goes on below.
 */
const WIDE_MIN = 0.5;

function placeWide(instance: ReactFlowInstance, box: HTMLElement, options: Placement): void {
  const nodes = instance.getNodes();
  const bounds = nodes.length === 0 ? null : instance.getNodesBounds(nodes);
  const width = box.clientWidth;
  const height = box.clientHeight;
  if (bounds === null || bounds.width <= 0 || bounds.height <= 0 || width <= 0 || height <= 0 || options.minZoom === undefined) {
    place(instance, box, options);
    return;
  }
  const padding = typeof options.padding === "number" ? options.padding : 0.1;
  const across = width / (bounds.width * (1 + 2 * padding));
  const down = height / (bounds.height * (1 + 2 * padding));
  const zoom = Math.max(WIDE_MIN, Math.min(options.maxZoom ?? 1, across, Math.max(down, options.minZoom)));
  const x = (width - bounds.width * zoom) / 2 - bounds.x * zoom;
  const y = bounds.height * zoom <= height ? (height - bounds.height * zoom) / 2 - bounds.y * zoom : TOP - bounds.y * zoom;
  void instance.setViewport({ x, y, zoom });
}

/** Fits the workflow into the box, or shows its top at the least scale. */
export function place(instance: ReactFlowInstance, box: HTMLElement, options: Placement): void {
  const nodes = instance.getNodes();
  if (nodes.length === 0 || options.minZoom === undefined) {
    void instance.fitView(options);
    return;
  }
  const bounds = instance.getNodesBounds(nodes);
  const width = box.clientWidth;
  const height = box.clientHeight;
  if (bounds.width <= 0 || bounds.height <= 0 || width <= 0 || height <= 0) {
    void instance.fitView(options);
    return;
  }
  const padding = typeof options.padding === "number" ? options.padding : 0.1;
  const fits = Math.min(width / (bounds.width * (1 + 2 * padding)), height / (bounds.height * (1 + 2 * padding)), options.maxZoom ?? 1);
  const zoom = Math.max(fits, options.minZoom);
  const x = (width - bounds.width * zoom) / 2 - bounds.x * zoom;
  const y = fits >= options.minZoom ? (height - bounds.height * zoom) / 2 - bounds.y * zoom : TOP - bounds.y * zoom;
  void instance.setViewport({ x, y, zoom });
}

export function useRefit<T extends HTMLElement>(
  options: Placement,
): {
  readonly box: RefObject<T | null>;
  readonly onInit: (instance: ReactFlowInstance) => void;
  /** Moves the view, at its scale, so the step marked current is inside the box. */
  readonly reveal: () => void;
  /** Fits the view again when a step lies outside of it. */
  readonly refit: () => void;
} {
  const box = useRef<T>(null);
  const instance = useRef<ReactFlowInstance | null>(null);
  const fit = useRef(options);
  fit.current = options;
  const onInit = useCallback((given: ReactFlowInstance) => {
    instance.current = given;
    // The first placement, once the steps are measured.
    requestAnimationFrame(() => {
      if (box.current !== null) {
        place(given, box.current, fit.current);
      }
    });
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
        // The first size is the one the canvas placed itself into already.
        // The canvas takes its own new size first; the fit follows a frame later.
        if (!first) {
          requestAnimationFrame(() => {
            if (instance.current !== null && clipped(element)) {
              placeWide(instance.current, element, fit.current);
              // The step being worked on stays in view after the new fit,
              // moved only when the fit hid it: the rest stays where the fit put it.
              requestAnimationFrame(() => show(element, instance.current, true));
            }
          });
        }
      }
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const reveal = useCallback(() => show(box.current, instance.current), []);
  // After a change of the structure the view fits again when steps fell out of
  // it; the step being worked on stays in view.
  const refit = useCallback(() => {
    const element = box.current;
    if (element !== null && instance.current !== null && clipped(element)) {
      placeWide(instance.current, element, fit.current);
      requestAnimationFrame(() => show(element, instance.current, true));
    }
  }, []);
  return { box, onInit, reveal, refit };
}

/**
 * Moves the view, at its scale, so the step marked current or open is inside
 * the box; with `hiddenOnly` only when its middle lies outside of it.
 */
function show(element: HTMLElement | null, given: ReactFlowInstance | null, hiddenOnly = false): void {
  {
    const marked =
      element?.querySelector<HTMLElement>("[data-current], [data-selected]") ?? element?.querySelector<HTMLElement>(".react-flow__node:focus-within") ?? null;
    const node = marked?.closest<HTMLElement>(".react-flow__node") ?? marked;
    if (element === null || given === null || node === null) {
      return;
    }
    const frame = element.getBoundingClientRect();
    const r = node.getBoundingClientRect();
    const x = (r.left + r.right) / 2;
    const y = (r.top + r.bottom) / 2;
    if (hiddenOnly && x >= frame.left && x <= frame.right && y >= frame.top && y <= frame.bottom) {
      return;
    }
    const margin = 32;
    let dx = 0;
    let dy = 0;
    if (r.top < frame.top + margin) {
      dy = frame.top + margin - r.top;
    } else if (r.bottom > frame.bottom - margin) {
      dy = frame.bottom - margin - r.bottom;
    }
    if (r.left < frame.left + margin) {
      dx = frame.left + margin - r.left;
    } else if (r.right > frame.right - margin) {
      dx = frame.right - margin - r.right;
    }
    if (dx !== 0 || dy !== 0) {
      const view = given.getViewport();
      void given.setViewport({ x: view.x + dx, y: view.y + dy, zoom: view.zoom });
    }
  }
}

/** True when a node of the canvas lies (partly) outside of its box. */
function clipped(box: HTMLElement): boolean {
  const frame = box.getBoundingClientRect();
  return [...box.querySelectorAll(".react-flow__node")].some((node) => {
    const r = node.getBoundingClientRect();
    return r.left < frame.left - 1 || r.right > frame.right + 1 || r.top < frame.top - 1 || r.bottom > frame.bottom + 1;
  });
}
