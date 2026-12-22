// The computed canvas fits the workflow into its box when it first shows; the
// box changes when the palette folds, a test run's result opens below it, the
// settings of a step take their column, or the window changes. Then the
// workflow is fitted into the new box again when a step would lie outside of
// it or when it could be drawn larger again; a view the person zoomed or moved
// stays as it is, until the structure changes and a step falls out of view.
//
// With `minZoom` the steps are never drawn smaller than that, so their names
// and states stay readable: a workflow too long for the box then starts at
// its top, centred across, and the rest is reached by scrolling.

import { useCallback, useEffect, useRef, type RefObject } from "react";
import type { FitViewOptions, ReactFlowInstance, Viewport } from "@xyflow/react";

export interface Placement extends FitViewOptions {
  /** Steps are drawn at least at this scale; the view starts at the top instead. */
  readonly minZoom?: number;
}

/** Space above the first step when the workflow starts at the top of the box. */
const TOP = 24;

/**
 * After a change (of the structure or of the box): the whole width of the
 * workflow comes into the box, if need be below the usual least scale, but
 * never below WIDE_MIN, where the text of a card is still readable (11 px).
 * Wider than that, the view centres across on the step being worked on and
 * the rest is reached by scrolling. The height fits down to the usual least
 * scale; a longer workflow starts at its top and goes on below. A workflow
 * that became smaller is drawn larger again, up to WIDE_MAX.
 */
const WIDE_MIN = 0.6;
const WIDE_MAX = 1;

/**
 * The scale of the context column of the focus view (ADR 0213): the smallest
 * text of a card (the kit's 12 px) stays at 11 px or more on screen.
 */
export const FOCUS_ZOOM = 0.92;

/**
 * The view of the focus view's context column: the open step and the steps
 * before and after it, at FOCUS_ZOOM or larger (up to 1), centred on the open
 * step. Null when the open step has no node.
 */
export function focusView(instance: ReactFlowInstance, box: HTMLElement, ids: readonly string[]): { x: number; y: number; zoom: number } | null {
  const nodes = instance.getNodes().filter((n) => ids.includes(n.id));
  const own = instance.getNode(ids[0] ?? "");
  const width = box.clientWidth;
  const height = box.clientHeight;
  if (own === undefined || nodes.length === 0 || width <= 0 || height <= 0) {
    return null;
  }
  const bounds = instance.getNodesBounds(nodes);
  const pad = 1.2;
  const zoom = Math.max(FOCUS_ZOOM, Math.min(1, width / (bounds.width * pad), height / (bounds.height * pad)));
  const ownWidth = own.measured?.width ?? own.width ?? 0;
  const ownHeight = own.measured?.height ?? own.height ?? 0;
  const x = width / 2 - (own.position.x + ownWidth / 2) * zoom;
  // The neighbours fit: the middle of all of them; else the open step in the middle.
  const middle = bounds.height * zoom * pad <= height ? bounds.y + bounds.height / 2 : own.position.y + ownHeight / 2;
  const y = height / 2 - middle * zoom;
  return { x, y, zoom };
}

function wideView(instance: ReactFlowInstance, box: HTMLElement, options: Placement): { x: number; y: number; zoom: number } | null {
  const nodes = instance.getNodes();
  const bounds = nodes.length === 0 ? null : instance.getNodesBounds(nodes);
  const width = box.clientWidth;
  const height = box.clientHeight;
  if (bounds === null || bounds.width <= 0 || bounds.height <= 0 || width <= 0 || height <= 0 || options.minZoom === undefined) {
    return null;
  }
  const padding = typeof options.padding === "number" ? options.padding : 0.1;
  const across = width / (bounds.width * (1 + 2 * padding));
  const down = height / (bounds.height * (1 + 2 * padding));
  const zoom = Math.max(WIDE_MIN, Math.min(options.maxZoom ?? WIDE_MAX, WIDE_MAX, across, Math.max(down, options.minZoom)));
  let x = (width - bounds.width * zoom) / 2 - bounds.x * zoom;
  if (bounds.width * zoom * (1 + 2 * padding) > width) {
    const id = marked(box)?.getAttribute("data-id");
    const node = id === null || id === undefined ? undefined : instance.getNode(id);
    if (node !== undefined) {
      const middle = node.position.x + (node.measured?.width ?? node.width ?? 0) / 2;
      x = width / 2 - middle * zoom;
    }
  }
  const y = bounds.height * zoom <= height ? (height - bounds.height * zoom) / 2 - bounds.y * zoom : TOP - bounds.y * zoom;
  return { x, y, zoom };
}

/** The node of the step marked current or open, if any. */
function marked(box: HTMLElement): HTMLElement | null {
  const found = box.querySelector<HTMLElement>("[data-current], [data-selected]") ?? box.querySelector<HTMLElement>(".react-flow__node:focus-within");
  return found?.closest<HTMLElement>(".react-flow__node") ?? null;
}

/**
 * Fits the view again when a node lies outside the box or, unless the person
 * moved the view themselves, when the workflow could be drawn larger.
 * True when it did.
 */
function refitWide(instance: ReactFlowInstance, box: HTMLElement, options: Placement, own: boolean): boolean {
  const view = wideView(instance, box, options);
  if (view === null) {
    if (clipped(box)) {
      place(instance, box, options);
      return true;
    }
    return false;
  }
  const larger = view.zoom > instance.getViewport().zoom + 0.02;
  if (!clipped(box) && !(larger && !own)) {
    return false;
  }
  void instance.setViewport(view);
  return true;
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

/**
 * Whether a move of the view was the person's: an event of theirs that really
 * moved or scaled the view. A bare click on free space moves nothing.
 */
export function personMoved(event: unknown, from: Viewport | null, to: Viewport): boolean {
  if (event === null || event === undefined || from === null) {
    return false;
  }
  return Math.abs(from.x - to.x) > 0.5 || Math.abs(from.y - to.y) > 0.5 || Math.abs(from.zoom - to.zoom) > 0.001;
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
  /**
   * Told when the person scales the view with a button: from then on a new
   * size of the box keeps their view. A change of the structure still fits again.
   */
  readonly moved: (event: unknown) => void;
  /** The start of a move of the view (an event of the person's, or `null` when it moves on its own). */
  readonly moveStart: (event: unknown, viewport: Viewport) => void;
  /**
   * The end of that move: only a view the person really moved or scaled is
   * theirs; a bare click on free space moves nothing.
   */
  readonly moveEnd: (event: unknown, viewport: Viewport) => void;
  /** "Ansicht einpassen": the view is the fit's again, a new box fits it again. */
  readonly fitted: () => void;
  /**
   * The nodes the focus view shows (the open step first, then its
   * neighbours), or null outside it. While set, a new size of the box fits
   * these nodes instead of the whole workflow.
   */
  readonly focusOn: (ids: readonly string[] | null) => void;
} {
  const box = useRef<T>(null);
  const instance = useRef<ReactFlowInstance | null>(null);
  const focused = useRef<readonly string[] | null>(null);
  // The person has moved or scaled the view themselves.
  const own = useRef(false);
  const fit = useRef(options);
  fit.current = options;
  // The view before the focus view opened, given back when it closes unless
  // the structure changed meanwhile.
  const before = useRef<{ readonly viewport: Viewport; readonly own: boolean; readonly shape: string } | null>(null);
  const onInit = useCallback((given: ReactFlowInstance) => {
    instance.current = given;
    // The first placement, once the steps are measured.
    requestAnimationFrame(() => {
      const view = box.current === null || focused.current === null ? null : focusView(given, box.current, focused.current);
      if (view !== null) {
        void given.setViewport(view);
      } else if (box.current !== null) {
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
        if (!first && focused.current !== null) {
          requestAnimationFrame(() => {
            if (instance.current !== null && focused.current !== null) {
              const view = focusView(instance.current, element, focused.current);
              if (view !== null) {
                void instance.current.setViewport(view);
              }
            }
          });
        } else if (!first && !own.current) {
          requestAnimationFrame(() => {
            // The focus view may have opened meanwhile: it places the view itself.
            if (focused.current === null && instance.current !== null && refitWide(instance.current, element, fit.current, false)) {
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
    if (focused.current !== null) {
      // The focus view after a change of the steps: the open step and its
      // neighbours again, once the new cards are measured.
      const view = element === null || instance.current === null ? null : focusView(instance.current, element, focused.current);
      if (view !== null && instance.current !== null) {
        void instance.current.setViewport(view);
      }
      return;
    }
    if (element !== null && instance.current !== null && refitWide(instance.current, element, fit.current, own.current)) {
      own.current = false;
      requestAnimationFrame(() => show(element, instance.current, true));
    }
  }, []);
  const moved = useCallback((event: unknown) => {
    if (event !== null && event !== undefined) {
      own.current = true;
    }
  }, []);
  // The view when the person began to move it; null for a move of its own.
  const began = useRef<Viewport | null>(null);
  const moveStart = useCallback((event: unknown, viewport: Viewport) => {
    began.current = event === null || event === undefined ? null : { ...viewport };
  }, []);
  const moveEnd = useCallback((event: unknown, viewport: Viewport) => {
    const from = began.current;
    began.current = null;
    if (personMoved(event, from, viewport)) {
      own.current = true;
    }
  }, []);
  const fitted = useCallback(() => {
    own.current = false;
  }, []);
  const focusOn = useCallback((ids: readonly string[] | null) => {
    const was = focused.current;
    // Set at once, so no fit of the whole workflow runs in between.
    focused.current = ids;
    const element = box.current;
    if (element === null || instance.current === null) {
      return;
    }
    if (ids !== null && was === null) {
      before.current = { viewport: instance.current.getViewport(), own: own.current, shape: shapeOf(instance.current) };
    }
    if (ids !== null) {
      // Once the column has its new size and the nodes are measured.
      requestAnimationFrame(() =>
        requestAnimationFrame(() => {
          if (instance.current !== null && focused.current === ids) {
            const view = focusView(instance.current, element, ids);
            if (view !== null) {
              void instance.current.setViewport(view);
            }
          }
        }),
      );
    } else if (was !== null) {
      const kept = before.current;
      before.current = null;
      const given = instance.current;
      // Once the canvas has its width again and the steps an "Übernehmen"
      // may have added are drawn.
      requestAnimationFrame(() =>
        requestAnimationFrame(() => {
          if (focused.current !== null) {
            return;
          }
          if (kept !== null && shapeOf(given) === kept.shape) {
            // Back from the focus view: exactly the view the person left.
            own.current = kept.own;
            void given.setViewport(kept.viewport);
          } else {
            // The structure changed meanwhile: the whole workflow again.
            own.current = false;
            place(given, element, fit.current);
          }
        }),
      );
    }
  }, []);
  return { box, onInit, reveal, refit, moved, moveStart, moveEnd, fitted, focusOn };
}

/** The steps on the canvas, by id: equal when the structure did not change. */
function shapeOf(given: ReactFlowInstance): string {
  return given
    .getNodes()
    .map((n) => n.id)
    .join("|");
}

/**
 * Moves the view, at its scale, so the step marked current or open is inside
 * the box; with `hiddenOnly` only when its middle lies outside of it.
 */
function show(element: HTMLElement | null, given: ReactFlowInstance | null, hiddenOnly = false): void {
  {
    const node = element === null ? null : marked(element);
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
