import { defineConfig, devices } from "@playwright/test";

// The console against the test issuer on loopback (e2e/server.py); `make
// console-e2e` builds dist/ first. FLOW_E2E_CONSOLE_PORT and
// FLOW_E2E_ISSUER_PORT move both servers; the specs read the same variables.
const consolePort = process.env.FLOW_E2E_CONSOLE_PORT ?? "63130";
const issuerPort = process.env.FLOW_E2E_ISSUER_PORT ?? "63131";

export default defineConfig({
  testDir: "e2e",
  timeout: 30000,
  workers: 1,
  forbidOnly: !!process.env.CI,
  use: { baseURL: `http://localhost:${consolePort}`, locale: "de-DE", trace: "retain-on-failure" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: {
    command: "uv run --locked python e2e/server.py",
    url: `http://127.0.0.1:${issuerPort}/.well-known/openid-configuration`,
    reuseExistingServer: false,
    timeout: 60000,
  },
});
