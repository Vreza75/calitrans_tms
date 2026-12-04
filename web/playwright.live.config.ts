import { defineConfig, devices } from "@playwright/test";

// Live tests only. Global setup verifies a disposable database and the
// configured service identities. Start a fresh frontend so its baked
// API and Supabase settings come from the same configuration.
export default defineConfig({
  testDir: "./e2e",
  testMatch: [
    "inbox-acceptance-live.spec.ts",
    "inbox-acceptance-round3.spec.ts",
    "inbox-attachment-link.spec.ts",
    "inbox-realtime.spec.ts",
  ],
  globalSetup: "./e2e/live-global-setup.ts",
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: 0,
  workers: 1,
  reporter: "list",
  use: {
    baseURL: "http://localhost:3000",
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: {
    command: "npm run dev",
    url: "http://localhost:3000",
    reuseExistingServer: false,
    timeout: 60_000,
  },
});
