// The checks of the accessibility suite (FLO-13, PLT-75). The kit's own parts
// come from its npm package, unpacked and digest-checked into .pk/ by
// scripts/design-tools.sh (Node strips types only outside node_modules): the
// axe baseline with the known list (K5 e), the landmark rules (A4) and the
// reflow rule of pk-conform. The rest is measured here, each as a function
// that runs in the page and returns plain data, and a pure judgement of it.
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { expect, type Page } from "@playwright/test";

import { KIT_VERSION } from "../../../.pk/package/src/index.ts";
import { AXE_TAGS, evaluateAxe, parseKnownList, REPORT_TAGS, type AxeRun, type AxeViolation } from "../../../.pk/package/src/conform/a11y.ts";
import { collectLandmarks, collectReflow, settle } from "../../../.pk/package/src/conform/collect.ts";
import { checkLandmarks, checkReflow, type Finding } from "../../../.pk/package/src/conform/landmarks.ts";
import { axeSource } from "../../../.pk/package/src/conform/run.ts";

export type { Finding };
export type Theme = "light" | "dark";
export const THEMES: readonly Theme[] = ["light", "dark"];

const HERE = dirname(fileURLToPath(import.meta.url));
export const ROOT = resolve(HERE, "..", "..", "..");

/** The pages of ui/pages.yaml with the sample ids of the synthetic data, as the design job opens them. */
export const PAGES: readonly string[] = execFileSync("uv", ["run", "--locked", "python", "scripts/check_design.py", "--pages"], {
  cwd: ROOT,
  encoding: "utf-8",
})
  .split("\n")
  .filter((line) => line.startsWith("/"));

/** The builders are checked at 1280 × 800 and for their sentence below 1024 px (PLT-75-A8), not for reflow. */
export const EDITORS: readonly string[] = PAGES.filter((p) => /^\/workflows\/[^/]+\/edit$/.test(p));

export const NARROW_SENTENCE = "Zum Bauen wird ein breiteres Fenster gebraucht.";

// WCAG 1.4.12: the text spacing a person may force with a style sheet.
export const TEXT_SPACING = `* { line-height: 1.5 !important; letter-spacing: 0.12em !important; word-spacing: 0.16em !important; }
p { margin-bottom: 2em !important; }`;

/** Open a page of the console in one theme, as pk-conform does: data-theme set, fonts and transitions settled.
 * A session of the design server ends after a while; the person signs in again as Dana (flow-admin). */
export async function open(page: Page, path: string, theme: Theme): Promise<void> {
  let response = await page.goto(path, { waitUntil: "load" });
  if (await page.getByRole("heading", { name: "Sign in" }).isVisible()) {
    await page.getByRole("button", { name: "Dana Dietrich" }).click();
    await page.waitForURL((url) => url.pathname === path.split("?")[0]);
    response = await page.goto(path, { waitUntil: "load" });
  }
  expect(response?.status(), `${path} answers`).toBe(200);
  await page.evaluate((t) => document.documentElement.setAttribute("data-theme", t), theme);
  await quiet(page);
}

/** Wait until the page has read its data and nothing moves (the specimen shows its loading pattern for good). */
export async function quiet(page: Page): Promise<void> {
  await page.waitForLoadState("networkidle");
  if (new URL(page.url()).pathname !== "/_kit/specimen") await expect(page.locator('[data-pk-state="loading"]')).toHaveCount(0);
  await steady(page);
}

/**
 * Runs in the page: waits until the drawings (React Flow) keep their view. A
 * drawing fits itself again a few frames after its box has changed
 * (src/editor/refit.ts), and its view is still before that fit as well: so the
 * view has to stay the same over several frames. Without a drawing there is
 * nothing to wait for.
 */
async function drawingsStill(): Promise<void> {
  const view = (): string => [...document.querySelectorAll<HTMLElement>(".react-flow__viewport")].map((v) => v.style.transform).join("|");
  let last = view();
  if (last === "") return;
  for (let frame = 0, still = 0; frame < 120 && still < 6; frame++) {
    await new Promise((done) => requestAnimationFrame(done));
    const now = view();
    still = now === last ? still + 1 : 0;
    last = now;
  }
}

/** The kit's settle, bounded: an animation that never runs (in a closed box) never finishes either.
 * Then the drawings, which the settle does not wait for: a layout read before they have fitted their
 * new box finds their steps under the content that follows the box. */
export async function steady(page: Page): Promise<void> {
  await Promise.race([page.evaluate(settle), page.waitForTimeout(2000)]);
  await page.evaluate(drawingsStill);
}

// ---------------------------------------------------------------------------
// axe with the kit's baseline (PLT-75-A1, FLO-13-A1)
// ---------------------------------------------------------------------------

const AXE_VERSION = (JSON.parse(readFileSync(join(ROOT, ".pk", "package", "package.json"), "utf-8")) as { peerDependencies: Record<string, string> })
  .peerDependencies["axe-core"]!;
let axe: string | undefined;

interface AxeRaw {
  violations: { id: string; impact?: AxeViolation["impact"]; tags: string[]; nodes: { target: unknown[] }[] }[];
}

/** axe-core in the version the kit pins, with the kit's tags, on the page as it is now. */
export async function axeRun(page: Page, path: string, theme: Theme, state: string): Promise<AxeRun> {
  axe ??= axeSource(AXE_VERSION);
  await steady(page);
  if (!(await page.evaluate(() => "axe" in window))) await page.addScriptTag({ content: axe });
  const raw = (await page.evaluate(async (tags) => {
    const run = (window as unknown as { axe: { run: (ctx: Document, o: object) => Promise<unknown> } }).axe;
    return run.run(document, { runOnly: { type: "tag", values: tags }, resultTypes: ["violations"] });
  }, [...AXE_TAGS, ...REPORT_TAGS])) as AxeRaw;
  return {
    page: path,
    theme,
    state,
    violations: raw.violations.map((v) => ({
      id: v.id,
      impact: v.impact ?? null,
      tags: v.tags,
      nodes: v.nodes.length,
      targets: v.nodes.slice(0, 10).map((n) => n.target.map(String).join(" ")),
    })),
  };
}

const KNOWN = parseKnownList(readFileSync(join(ROOT, "ui", "a11y-known.yaml"), "utf-8"));

/** No critical or serious violation, every other one listed with its ticket in ui/a11y-known.yaml. */
export function axeFindings(runs: AxeRun[]): string[] {
  const result = evaluateAxe(runs, KNOWN);
  return [...result.blocking, ...result.unlisted].map(
    (v) => `${v.impact ?? "?"} ${v.id} on ${v.page} (${v.theme}, ${v.state}): ${(v.targets ?? []).join(", ")}`,
  );
}

// ---------------------------------------------------------------------------
// Structure (PLT-75-A4) and reflow (PLT-75-A6, A7; FLO-13-A2)
// ---------------------------------------------------------------------------

export async function landmarkFindings(page: Page): Promise<Finding[]> {
  return checkLandmarks(await page.evaluate(collectLandmarks), { lang: "de", kitVersion: KIT_VERSION });
}

export interface Layout {
  scrollWidth: number;
  innerWidth: number;
  /** text cut off by its own box or by a box around it that does not scroll */
  clipped: string[];
  /** text or a control outside the window, not inside a box that scrolls */
  outside: string[];
  /** text under another element that is not fixed to the window */
  covered: string[];
}

/** Runs in the page: what of the page cannot be read or reached at the current window size. */
export function collectLayout(): Layout {
  const CONTROLS = 'a[href], button, input:not([type="hidden"]), select, textarea, summary';
  const width = window.innerWidth;
  const height = window.innerHeight;
  const hidden = (el: Element): boolean => {
    const s = getComputedStyle(el);
    const box = el.getBoundingClientRect();
    return (
      s.display === "none" ||
      s.visibility === "hidden" ||
      box.width === 0 ||
      box.height === 0 ||
      el.closest("svg, script, style, template, [hidden], [inert], dialog:not([open]), details:not([open]) > :not(summary)") !== null ||
      // visually hidden texts for screen readers: clipped to one pixel on purpose
      el.closest(".pk-sr-only, .pk-skip:not(:focus)") !== null
    );
  };
  const scrolls = (s: CSSStyleDeclaration, axis: "x" | "y"): boolean =>
    ["auto", "scroll"].includes(axis === "x" ? s.overflowX : s.overflowY);
  const cuts = (s: CSSStyleDeclaration, axis: "x" | "y"): boolean => ["hidden", "clip"].includes(axis === "x" ? s.overflowX : s.overflowY);
  const describe = (el: Element): string => {
    const label = (el.getAttribute("aria-label") ?? el.textContent ?? "").replace(/\s+/g, " ").trim().slice(0, 40);
    return `${el.tagName.toLowerCase()}${el.classList[0] ? "." + el.classList[0] : ""} "${label}"`;
  };
  const ownText = (el: Element): boolean =>
    [...el.childNodes].some((n) => n.nodeType === Node.TEXT_NODE && (n.textContent ?? "").trim() !== "");
  const clipped: string[] = [];
  const outside: string[] = [];
  const covered: string[] = [];
  const candidates = [...document.body.querySelectorAll("*")].filter((el) => !hidden(el) && (ownText(el) || el.matches(CONTROLS)));
  for (const el of candidates) {
    const box = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    const self =
      ownText(el) &&
      !el.matches("input, select, textarea") &&
      ((cuts(s, "x") && el.scrollWidth > el.clientWidth + 1) || (cuts(s, "y") && el.scrollHeight > el.clientHeight + 1));
    let cutBy: Element | null = null;
    let inScroller = false;
    for (let up = el.parentElement; up && up !== document.documentElement; up = up.parentElement) {
      const u = getComputedStyle(up);
      // A box that scrolls, or the canvas of the editor and the run tree, which the person pans.
      if (scrolls(u, "x") || scrolls(u, "y") || up.classList.contains("react-flow")) {
        inScroller = true;
        break;
      }
      const r = up.getBoundingClientRect();
      if ((cuts(u, "x") && (box.left < r.left - 1 || box.right > r.right + 1)) || (cuts(u, "y") && (box.top < r.top - 1 || box.bottom > r.bottom + 1))) {
        cutBy = up;
        break;
      }
    }
    if (self || cutBy) clipped.push(describe(el));
    if (!inScroller && (box.left < -1 || box.right > width + 1)) outside.push(describe(el));
  }
  // Covered: the middle of each text box in the window, after scrolling through the page.
  const fixed = (el: Element | null): boolean => {
    for (let n = el; n; n = n.parentElement) if (["fixed", "sticky"].includes(getComputedStyle(n).position)) return true;
    return false;
  };
  // A link stretched over its row or card (the kit's list and tile links) lies over the row's
  // text with a pseudo element that paints nothing; text is hidden only by a box that paints.
  const clear = (st: CSSStyleDeclaration): boolean => /^(transparent|rgba\(.*,\s*0\))$/.test(st.backgroundColor);
  const paints = (el: Element, x: number, y: number): boolean => {
    const r = el.getBoundingClientRect();
    if (x >= r.left && x <= r.right && y >= r.top && y <= r.bottom) return !clear(getComputedStyle(el)) || ownText(el);
    return !clear(getComputedStyle(el, "::before")) || !clear(getComputedStyle(el, "::after"));
  };
  const texts = candidates.filter((el) => ownText(el) && !fixed(el));
  const seen = new Set<Element>();
  const pageHeight = document.documentElement.scrollHeight;
  for (let y = 0; y < pageHeight; y += Math.max(100, height - 100)) {
    window.scrollTo(0, y);
    for (const el of texts) {
      if (seen.has(el)) continue;
      const box = el.getBoundingClientRect();
      const x = box.left + Math.min(box.width / 2, 8);
      const middle = box.top + box.height / 2;
      if (middle < 1 || middle > height - 1 || x < 0 || x > width - 1) continue;
      seen.add(el);
      const top = document.elementFromPoint(x, middle);
      if (!top || top === el || el.contains(top) || top.contains(el) || fixed(top) || !paints(top, x, middle)) continue;
      covered.push(`${describe(el)} under ${describe(top)}`);
    }
  }
  window.scrollTo(0, 0);
  return { scrollWidth: document.documentElement.scrollWidth, innerWidth: width, clipped, outside, covered };
}

/** Kein waagerechtes Rollen, kein abgeschnittener oder überdeckter Text, jede Funktion erreichbar. */
export function layoutFindings(layout: Layout): string[] {
  return [
    ...checkReflow(layout).map((f) => f.message),
    ...layout.clipped.map((w) => `clipped: ${w}`),
    ...layout.outside.map((w) => `outside the window: ${w}`),
    ...layout.covered.map((w) => `covered: ${w}`),
  ];
}

export async function layoutAt(page: Page, size: { width: number; height: number }): Promise<string[]> {
  await page.setViewportSize(size);
  await steady(page);
  return layoutFindings(await page.evaluate(collectLayout));
}

export { collectReflow };

// ---------------------------------------------------------------------------
// Focus outline (PLT-75-A3)
// ---------------------------------------------------------------------------

export interface Ring {
  where: string;
  style: string;
  width: number;
  /** outline colour and the background next to it, as rgba 0..255 */
  color: number[];
  background: number[];
}

/** Runs in the page: the computed outline of the focused element and the background it is drawn on. */
export function collectRing(): Ring | null {
  const el = document.activeElement;
  if (!el || el === document.body) return null;
  const canvas = document.createElement("canvas");
  canvas.width = 1;
  canvas.height = 1;
  const paint = canvas.getContext("2d", { willReadFrequently: true })!;
  const channels = (css: string): number[] => {
    paint.clearRect(0, 0, 1, 1);
    paint.fillStyle = "black";
    paint.fillStyle = css;
    paint.fillRect(0, 0, 1, 1);
    return [...paint.getImageData(0, 0, 1, 1).data];
  };
  // A link stretched over its card, tile or row draws the ring on its ::after box, which covers
  // the whole card (the kit's equivalent of the outline); it is measured there.
  const own = getComputedStyle(el);
  const after = getComputedStyle(el, "::after");
  const stretched = (own.outlineStyle === "none" || own.outlineWidth === "0px") && after.outlineStyle !== "none" && after.content !== "none";
  const s = stretched ? after : own;
  // The outline is drawn outside the border box (offset >= 0): next to it lies the parent's background.
  const start = parseFloat(s.outlineOffset) >= 0 ? el.parentElement : el;
  const layers: number[][] = [];
  for (let n: Element | null = start; n; n = n.parentElement) {
    const c = channels(getComputedStyle(n).backgroundColor);
    if (c[3]! > 0) layers.push(c);
    if (c[3] === 255) break;
  }
  let bg = [255, 255, 255];
  for (const c of layers.reverse()) {
    const a = c[3]! / 255;
    bg = bg.map((v, i) => Math.round(c[i]! * a + v * (1 - a)));
  }
  const label = (el.getAttribute("aria-label") ?? el.textContent ?? "").replace(/\s+/g, " ").trim().slice(0, 40);
  return {
    where: `${el.tagName.toLowerCase()} "${label}"`,
    style: s.outlineStyle,
    width: parseFloat(s.outlineWidth) || 0,
    color: channels(s.outlineColor),
    background: [...bg, 255],
  };
}

function luminance([r, g, b]: number[]): number {
  const lin = (v: number): number => {
    const c = v / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * lin(r!) + 0.7152 * lin(g!) + 0.0722 * lin(b!);
}

export function contrast(a: number[], b: number[]): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}

/** Mindestens 2 px, Kontrast zum angrenzenden Hintergrund mindestens 3:1, nie `outline: none`. */
export function ringFindings(ring: Ring): string[] {
  const found: string[] = [];
  if (ring.style === "none" || ring.width === 0) return [`${ring.where}: no focus outline`];
  if (ring.width < 2) found.push(`${ring.where}: focus outline ${ring.width} px, at least 2 px`);
  const a = ring.color[3]! / 255;
  const drawn = ring.color.slice(0, 3).map((v, i) => Math.round(v * a + ring.background[i]! * (1 - a)));
  const ratio = contrast(drawn, ring.background);
  if (ratio < 3) found.push(`${ring.where}: focus outline contrast ${ratio.toFixed(2)}:1, at least 3:1`);
  return found;
}

// ---------------------------------------------------------------------------
// Keyboard (PLT-75-A2): tab order and no trap
// ---------------------------------------------------------------------------

interface Stop {
  /** position of the element in the order it was first reached; -1 on the document itself, -2 on the stop before */
  index: number;
  /** the element comes after the previous stop in the document (reading order) */
  follows: boolean;
  where: string;
}

/** Runs in the page: where the focus is, against the stops reached before. */
function tabStop(): Stop {
  const store = window as unknown as { flowA11yStops?: Element[] };
  const stops = (store.flowA11yStops ??= []);
  const el = document.activeElement;
  if (!el || el === document.body) return { index: -1, follows: true, where: "document" };
  const known = stops.indexOf(el);
  const last = stops.at(-1);
  // Tab moves through the parts of a date field inside the one element.
  if (el === last) return { index: -2, follows: true, where: "same element" };
  const follows = last === undefined || known === 0 || (last.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;
  if (known < 0) stops.push(el);
  const label = (el.getAttribute("aria-label") ?? el.textContent ?? "").replace(/\s+/g, " ").trim().slice(0, 40);
  return { index: known < 0 ? stops.length - 1 : known, follows, where: `${el.tagName.toLowerCase()} "${label}"` };
}

/** Runs in the page: how many stops Tab can reach at most. */
function tabbable(): number {
  return [...document.querySelectorAll<HTMLElement>("a[href], button, input, select, textarea, summary, [tabindex]")].filter(
    (el) => el.tabIndex >= 0 && !(el as HTMLButtonElement).disabled,
  ).length;
}

/** Tab from the top of the page until the first stop comes again; the findings on the way. */
export async function tabThrough(page: Page): Promise<{ wrapped: boolean; stops: number; findings: string[] }> {
  // The walk starts at the top of the document as after loading. Where the page put the focus
  // somewhere on load, a marker at the start of body takes it and leaves; Tab starts from there.
  await page.evaluate(() => {
    if (document.activeElement === null || document.activeElement === document.body) return;
    const marker = document.createElement("span");
    marker.tabIndex = -1;
    document.body.prepend(marker);
    marker.focus();
    marker.remove();
  });
  await page.evaluate(() => window.scrollTo(0, 0));
  // A date field takes one press per part; a trap keeps the focus for every press.
  const limit = (await page.evaluate(tabbable)) * 4 + 5;
  const findings: string[] = [];
  let stops = 0;
  for (let i = 0; i < limit; i++) {
    await page.keyboard.press("Tab");
    const stop = await page.evaluate(tabStop);
    if (stop.index < 0) continue;
    if (stop.index === 0 && stops > 0) return { wrapped: true, stops, findings };
    stops++;
    if (!stop.follows) findings.push(`${stop.where}: reached before the stop above it in the page`);
    const ring = await page.evaluate(collectRing);
    if (ring) findings.push(...ringFindings(ring));
  }
  return { wrapped: false, stops, findings };
}

// ---------------------------------------------------------------------------
// Motion (PLT-75-A11)
// ---------------------------------------------------------------------------

/** Runs in the page: transitions and animations longer than 0.01 s, loading indicators aside. */
export function collectMotion(): string[] {
  const seconds = (list: string): number => Math.max(0, ...list.split(",").map((t) => (t.trim().endsWith("ms") ? parseFloat(t) / 1000 : parseFloat(t) || 0)));
  const found: string[] = [];
  for (const el of document.querySelectorAll("*")) {
    if (el.closest('[data-pk-state="loading"], [aria-busy="true"]')) continue;
    const s = getComputedStyle(el);
    const transition = seconds(s.transitionDuration);
    const animation = s.animationName === "none" ? 0 : seconds(s.animationDuration);
    if (transition > 0.01 || animation > 0.01) {
      found.push(`${el.tagName.toLowerCase()}${el.classList[0] ? "." + el.classList[0] : ""}: ${Math.max(transition, animation)} s`);
    }
  }
  return found;
}
