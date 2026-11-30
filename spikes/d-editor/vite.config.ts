import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  server: { host: "127.0.0.1", port: 56410, strictPort: true },
  test: {
    include: ["tests/**/*.test.ts"],
    globalSetup: ["tests/digest-server.ts"],
    testTimeout: 120000,
  },
});
