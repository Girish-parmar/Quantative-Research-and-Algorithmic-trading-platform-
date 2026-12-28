import { tmpdir } from "node:os";
import { defineConfig, devices } from "@playwright/test";

const chrome = devices["Desktop Chrome"];
/**
 * Before a release: E2E_RELEASE=1 npm run test:e2e -- --project=webkit, and so on, one after the other, because the
 * emergency button in one would stop the accounts of another. The other browsers come with the container of Playwright.
 */
const release = [
  { name: "firefox", use: devices["Desktop Firefox"] },
  { name: "webkit", use: { ...devices["Desktop Safari"], baseURL: "https://127.0.0.1:4174", ignoreHTTPSErrors: true } },
  { name: "phone", use: { ...chrome, viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true } },
  { name: "wide", use: { ...chrome, viewport: { width: 1440, height: 900 } } },
];

const API_ADDRESS = "http://127.0.0.1:18000";
const server = { reuseExistingServer: Boolean(process.env.E2E_KEEP) };
/** Two addresses of one page are wanted here, so they pass the lock of Vite. */
const twice = process.env.E2E_RELEASE ? " --bypass-lock" : "";
/** Safari sends the cookie of the login only over HTTPS, also to this computer. The certificate is made up and new each time. */
const E2E_CERTIFICATE = `${tmpdir()}/quantdesk-e2e-certificate`;
const certificate = `mkdir -p ${E2E_CERTIFICATE} && openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=127.0.0.1 -keyout ${E2E_CERTIFICATE}/key.pem -out ${E2E_CERTIFICATE}/cert.pem`;

export default defineConfig({
  testDir: "tests/e2e",
  globalSetup: "./tests/e2e/stack/stack.ts",
  forbidOnly: true,
  fullyParallel: true,
  retries: 0,
  timeout: 30_000,
  expect: { timeout: 7_000 },
  use: { baseURL: "http://127.0.0.1:4173", actionTimeout: 7_000 },
  projects: [{ name: "chromium", use: chrome }, ...(process.env.E2E_RELEASE ? release : [])],
  webServer: [
    { ...server, command: `npm run preview -- --host 127.0.0.1${twice}`, url: "http://127.0.0.1:4173", env: { API_ADDRESS } },
    ...(process.env.E2E_RELEASE ? [{ ...server, command: `${certificate} && npm run preview -- --host 127.0.0.1 --port 4174${twice}`, url: "https://127.0.0.1:4174", ignoreHTTPSErrors: true, env: { API_ADDRESS, E2E_CERTIFICATE } }] : []),
  ],
});
