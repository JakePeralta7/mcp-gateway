import { defineConfig, devices } from "@playwright/test";

// Browser E2E runs against a real gateway serving the built SPA (web/dist).
const baseURL = process.env.E2E_BASE_URL ?? "http://127.0.0.1:8001";

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  use: {
    baseURL,
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
