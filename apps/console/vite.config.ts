import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// flow-api serves the built console (FLOW_CONSOLE_DIR) under its own origin;
// the bundle has no inline script or style, so the content policy needs no
// 'unsafe-inline' (FL-01). flow-api renders the kit frame and finds the entry
// script in the manifest (dist/.vite/manifest.json, ADR 0148).
export default defineConfig({
  plugins: [react()],
  build: { outDir: "dist", assetsDir: "assets", manifest: true, modulePreload: { polyfill: false }, sourcemap: false },
  server: { host: "127.0.0.1", port: 63122, strictPort: true },
});
