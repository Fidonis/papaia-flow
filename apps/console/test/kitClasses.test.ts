// The console takes the class names of the kit's patterns and components from
// @papaia/kit (`classes`) instead of writing them as literal strings, so a
// renamed class of a new kit version fails the type check, not the page
// (PLT-24, FLO-02). Classes the kit does not carry are outside this rule.
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { classes, KIT_VERSION } from "@papaia/kit";
import { describe, expect, it } from "vitest";

const SRC = join(__dirname, "..", "src");
// A class token: not part of a custom property (--pk-…), a data attribute
// (data-pk-…) or a fragment (#pk-icon-…).
const TOKEN = /(?<![\w#-])pk-[a-z][a-z0-9-]*(?![\w-])/g;

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) {
      return sources(path);
    }
    return /\.(ts|tsx)$/.test(name) ? [path] : [];
  });
}

export function literalKitClasses(text: string, known: ReadonlySet<string>): string[] {
  return [...text.matchAll(TOKEN)].map((m) => m[0]).filter((token) => known.has(token));
}

describe("kit classes", () => {
  const known = new Set<string>(Object.values(classes));

  it("come from the kit 0.1.0 package", () => {
    expect(KIT_VERSION).toBe("0.1.0");
    expect(classes.btn).toBe("pk-btn");
    expect(known.size).toBeGreaterThan(40);
  });

  it("are never written as literal strings in the console sources", () => {
    const found = sources(SRC).flatMap((path) =>
      literalKitClasses(readFileSync(path, "utf-8"), known).map((c) => `${relative(SRC, path)}: ${c}`),
    );
    expect(found).toEqual([]);
  });

  it("are the only pk- classes of the console: no class the kit does not carry (FLOW-047)", () => {
    // pk-btn-primary, pk-btn--primary, pk-h, pk-dialog-backdrop, pk-label and
    // pk-notice drew nothing (or the frame's look) inside the content area.
    const foreign = sources(SRC).flatMap((path) =>
      [...readFileSync(path, "utf-8").matchAll(TOKEN)]
        .map((m) => m[0])
        .filter((token) => !known.has(token))
        .map((token) => `${relative(SRC, path)}: ${token}`),
    );
    expect(foreign).toEqual([]);
  });

  it("the rule finds a literal and leaves tokens, data attributes and fragments", () => {
    const sample = [
      'className="pk-btn"',
      "className={`${classes.field} pk-btn-primary`}",
      'data-pk-variant="primary"',
      "var(--pk-color-border)",
      "sprite.svg#pk-icon-check",
    ].join("\n");
    expect(literalKitClasses(sample, known)).toEqual(["pk-btn"]);
  });
});
