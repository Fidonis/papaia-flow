import { tmpdir } from "node:os";
import { join } from "node:path";

import { defineConfig, devices } from "@playwright/test";

// Accessibility, reflow and zoom of the built console (FLO-13, PLT-75;
// e2e-a11y/). `make console-a11y` builds dist/ and installs the kit's browser
// tools into .pk/ first. Two servers on loopback, both serving dist/ through
// flow-api's console gateway:
//
// - e2e/design_serve.py with the synthetic data of the design check and Dana
//   (flow-admin) signed in once: every page of ui/pages.yaml with something
//   on it. FLOW_A11Y_PORT is its console, the issuer takes the port after it.
// - e2e/server.py, which decides approvals and takes form submissions: the
//   tasks a person carries out (decide, fill in a form, change the language).
//   It takes the two ports after the design server.
const port = Number(process.env.FLOW_A11Y_PORT ?? "63150");
if (!Number.isInteger(port) || port < 1024 || port > 65531) {
  throw new Error("FLOW_A11Y_PORT must be a port between 1024 and 65531");
}
// One file per run: the workers load this file as well and inherit the run id.
process.env.FLOW_A11Y_RUN ??= String(process.pid);
const STORAGE_STATE = join(tmpdir(), `flow-a11y-${port}-${process.env.FLOW_A11Y_RUN}.json`);
process.env.FLOW_A11Y_STORAGE_STATE = STORAGE_STATE;
process.env.FLOW_A11Y_TASKS_URL = `http://localhost:${port + 2}`;

export default defineConfig({
  testDir: "e2e-a11y",
  timeout: 120000,
  workers: 1,
  forbidOnly: !!process.env.CI,
  outputDir: "test-results-a11y",
  globalTeardown: "./e2e-a11y/teardown.ts",
  // axe is injected as a script, as pk-conform does; the console's content security policy forbids that.
  use: { baseURL: `http://localhost:${port}`, locale: "de-DE", bypassCSP: true, trace: "retain-on-failure" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      command: `uv run --locked python e2e/design_serve.py --port ${port} --storage-state ${STORAGE_STATE}`,
      url: `http://127.0.0.1:${port + 1}/.well-known/openid-configuration`,
      reuseExistingServer: false,
      timeout: 60000,
    },
    {
      command: "uv run --locked python e2e/server.py",
      url: `http://127.0.0.1:${port + 3}/.well-known/openid-configuration`,
      env: { FLOW_E2E_CONSOLE_PORT: String(port + 2), FLOW_E2E_ISSUER_PORT: String(port + 3) },
      reuseExistingServer: false,
      timeout: 60000,
    },
  ],
});
