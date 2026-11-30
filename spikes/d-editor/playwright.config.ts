import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "e2e",
  timeout: 120000,
  use: { baseURL: "http://127.0.0.1:56410", viewport: { width: 1400, height: 900 } },
  webServer: [
    { command: "npm run dev", url: "http://127.0.0.1:56410", reuseExistingServer: false },
    {
      command: "uv run --locked python digest/digest_api.py 56401",
      port: 56401,
      reuseExistingServer: false,
    },
  ],
});
