import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "tests/e2e",
  globalSetup: "./tests/e2e/stack/stack.ts",
  forbidOnly: true,
  fullyParallel: true,
  retries: 0,
  timeout: 30_000,
  expect: { timeout: 7_000 },
  use: { baseURL: "http://127.0.0.1:4173", actionTimeout: 7_000 },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: {
    command: "npm run preview -- --host 127.0.0.1",
    url: "http://127.0.0.1:4173",
    env: { API_ADDRESS: "http://127.0.0.1:18000" },
    reuseExistingServer: Boolean(process.env.E2E_KEEP),
  },
});
