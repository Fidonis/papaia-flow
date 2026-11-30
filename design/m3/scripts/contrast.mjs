// WCAG AA contrast check of the colour roles in src/papaia/tokens.css, light
// and dark. Text pairs need 4.5 : 1, focus rings and accents used as large
// marks need 3 : 1. Fails with exit code 1 if a pair is below its minimum.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const css = readFileSync(resolve(import.meta.dirname, "../src/papaia/tokens.css"), "utf8");

// Light values come from the plain :root blocks, dark ones from the explicit
// [data-theme="dark"] block (the media-query block carries the same values).
const varsOf = (text) => {
  const vars = {};
  for (const [, k, v] of text.matchAll(/--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})\s*;/g)) vars[k] = v.toLowerCase();
  return vars;
};
const light = Object.assign({}, ...[...css.matchAll(/^:root\s*\{([\s\S]*?)\n\}/gm)].map((m) => varsOf(m[1])));
const darkBlock = css.match(/^:root\[data-theme="dark"\]\s*\{([\s\S]*?)\n\}/m);
if (!darkBlock) throw new Error("dark block not found");
const dark = { ...light, ...varsOf(darkBlock[1]) };

const lum = (h) => {
  const c = [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16) / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
};
const ratio = (a, b) => {
  const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
};

// [foreground, background, minimum]
const PAIRS = [
  ["color-text", "color-bg", 4.5],
  ["color-text", "color-surface-raised", 4.5],
  ["color-text-muted", "color-bg", 4.5],
  ["color-text-muted", "color-surface-raised", 4.5],
  ["color-on-primary", "color-primary", 4.5],
  ["color-on-primary", "color-primary-hover", 4.5],
  ["color-on-primary-fill", "color-primary-fill", 4.5],
  ["color-on-primary-fill", "color-primary-fill-hover", 4.5],
  ["color-primary-fill", "color-surface-raised", 3],
  ["color-primary", "color-surface-raised", 4.5],
  ["color-primary-text", "color-primary-surface", 4.5],
  ["color-accent-text", "color-surface-raised", 4.5],
  ["color-accent-text", "color-accent-surface", 4.5],
  ["color-accent", "color-surface-raised", 3],
  ["color-accent", "color-bg", 3],
  ["color-focus", "color-bg", 3],
  ["color-brand-navy", "color-surface-raised", 3],
  // The logo is exempt (WCAG 1.4.11); listed so a rebrand that loses it shows up.
  ["color-brand-gold", "color-surface-raised", 2],
];

let fail = 0;
for (const [name, t] of [["light", light], ["dark", dark]]) {
  for (const [fg, bg, min] of PAIRS) {
    if (!t[fg] || !t[bg]) {
      console.log(`${name}: skip ${fg} on ${bg} (not a plain hex value)`);
      continue;
    }
    const r = ratio(t[fg], t[bg]);
    const ok = r >= min;
    if (!ok) fail++;
    console.log(`${name}: ${fg} ${t[fg]} on ${bg} ${t[bg]} = ${r.toFixed(2)} (min ${min}) ${ok ? "ok" : "FAIL"}`);
  }
}
if (fail) {
  console.error(`${fail} contrast pair(s) below WCAG AA`);
  process.exit(1);
}
