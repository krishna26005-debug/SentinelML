import { defineConfig, devices } from "@playwright/test";

/**
 * E2E runs against an already running stack (API :8000, worker, web :3000), all on loopback.
 * Start it with `python scripts/dev.py up` (or the commands in README) before `pnpm e2e`.
 */
export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  reporter: [["list"]],
  outputDir: "./test-results",
  use: {
    baseURL: process.env.SENTINEL_WEB_URL ?? "http://127.0.0.1:3000",
    trace: "retain-on-failure",
    colorScheme: "dark",
  },
  // SENTINEL_PW_CHANNEL=chrome|msedge uses an installed browser instead of Playwright's download.
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], ...(process.env.SENTINEL_PW_CHANNEL ? { channel: process.env.SENTINEL_PW_CHANNEL } : {}) } }],
});
