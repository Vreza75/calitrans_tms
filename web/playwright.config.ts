import { defineConfig, devices } from "@playwright/test";

// Phase 10 STEP 39: one browser E2E flow (login -> loads -> load detail).
// The backend and Supabase realtime are mocked per-test via page.route -
// this suite must never require a live FastAPI process or live Supabase
// project, so it runs the same in CI as it does locally.
//
// Live-only specs (require the persistent operational QA Postgres at
// 127.0.0.1:5433/calitrans_qa - see docs/architecture/TESTING_MATRIX.md's
// own mocked/live classification table) are excluded from the default
// run via testIgnore below, not by hand-picking file args on the CLI
// each time. Run them deliberately and separately, with that QA
// Postgres target confirmed reachable first - never assume it, and
// never run destructive/truncating operations against it as if it were
// disposable (it is not; see TESTING_MATRIX.md).
export default defineConfig({
  testDir: "./e2e",
  testIgnore: [
    "inbox-acceptance-live.spec.ts",
    "inbox-acceptance-round3.spec.ts",
    "inbox-attachment-link.spec.ts",
    "inbox-realtime.spec.ts",
  ],
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: "list",
  use: {
    baseURL: "http://localhost:3000",
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: {
    command: "npm run dev",
    url: "http://localhost:3000",
    reuseExistingServer: !process.env.CI,
    timeout: 60_000,
  },
});
