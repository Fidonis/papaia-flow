// License listing of every installed npm package (from package-lock.json, which
// records "license" and "dev" per package) checked against license-allowlist.toml.
// Runtime packages must be on `allowed`; dev-only packages may also use the
// `conditional` (weak copyleft) licenses. Anything else, or an empty license, fails.
import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";

const root = resolve(import.meta.dirname, "..");
const allowlistText = readFileSync(resolve(root, "../../license-allowlist.toml"), "utf8");
const section = (name) => {
  const m = allowlistText.match(new RegExp(`\\[${name}\\]\\s*\\nspdx = \\[([\\s\\S]*?)\\]`));
  return new Set([...(m ? m[1] : "").matchAll(/"([^"]+)"/g)].map((x) => x[1]));
};
const allowed = section("allowed");
const conditional = section("conditional");

const lock = JSON.parse(readFileSync(resolve(root, "package-lock.json"), "utf8"));
const rows = [];
const failures = [];
for (const [path, pkg] of Object.entries(lock.packages)) {
  if (!path) continue;
  const name = path.replace(/^.*node_modules\//, "");
  let license = pkg.license ?? "";
  if (!license) {
    try {
      license = JSON.parse(readFileSync(resolve(root, path, "package.json"), "utf8")).license ?? "";
    } catch {
      license = "";
    }
  }
  const scope = pkg.dev ? "dev" : "runtime";
  const alternatives = license.replace(/[()]/g, "").split(/\s+OR\s+/).map((s) => s.trim());
  const ok = alternatives.some((alt) =>
    alt.split(/\s+AND\s+/).every((a) => allowed.has(a) || (scope === "dev" && conditional.has(a))),
  );
  rows.push(`| ${name} | ${pkg.version} | ${license || "(none)"} | ${scope} | ${ok ? "ok" : "FAIL"} |`);
  if (!ok) failures.push(`${name}@${pkg.version}: ${license || "(none)"} (${scope})`);
}
rows.sort();
const out = ["| Package | Version | License | Scope | Check |", "|---|---|---|---|---|", ...rows].join("\n");
const target = process.argv[2];
if (target) writeFileSync(target, out + "\n");
console.log(`${rows.length} packages, ${failures.length} failures`);
if (failures.length) {
  console.error(failures.join("\n"));
  process.exit(1);
}
