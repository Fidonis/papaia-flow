import { defineConfig } from "@playwright/test";

const port = Number(process.env.DESIGN_PORT ?? 56420);

export default defineConfig({
  testDir: "e2e",
  timeout: 60000,
  use: { baseURL: `http://127.0.0.1:${port}`, viewport: { width: 1440, height: 900 }, locale: "de-DE", timezoneId: "Europe/Berlin" },
  webServer: { command: "npm run dev", url: `http://127.0.0.1:${port}`, reuseExistingServer: true },
});
