import { defineConfig, devices } from "@playwright/test";

// The console of a running delivery (e2e-delivery/) at FLOW_DELIVERY_URL.
// FLOW_DELIVERY_SELF_SIGNED=1 accepts the certificate of a test installation
// from its own Flow CA, which the test browser does not trust.
export default defineConfig({
  testDir: "e2e-delivery",
  timeout: 60000,
  workers: 1,
  forbidOnly: !!process.env.CI,
  use: {
    baseURL: process.env.FLOW_DELIVERY_URL ?? "https://flow.example.com",
    locale: "de-DE",
    ignoreHTTPSErrors: process.env.FLOW_DELIVERY_SELF_SIGNED === "1",
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
