import react from "@vitejs/plugin-react";
import { execSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { defineConfig } from "vite";

// Version shown at the bottom of the sidebar: the product version from the
// workspace pyproject.toml and the commit the designs were built from.
const version = /^version\s*=\s*"([^"]+)"/m.exec(readFileSync(resolve(import.meta.dirname, "../../pyproject.toml"), "utf8"))?.[1] ?? "0.0.0";
let commit = "";
try {
  commit = execSync("git rev-parse --short HEAD", { cwd: import.meta.dirname }).toString().trim();
} catch {
  // Not a git checkout: the version line shows no commit.
}

const port = Number(process.env.DESIGN_PORT ?? 56420);

export default defineConfig({
  plugins: [react()],
  define: { __FLOW_VERSION__: JSON.stringify(version), __FLOW_COMMIT__: JSON.stringify(commit) },
  server: { host: "127.0.0.1", port, strictPort: true },
  preview: { host: "127.0.0.1", port, strictPort: true },
});
