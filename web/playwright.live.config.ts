import { defineConfig, devices } from "@playwright/test";

// Phase 10D-5E E03 remediation: the LIVE browser config, separate and
// executable on its own - never the default, never folded into
// playwright.config.ts's run. Covers exactly the specs that config's
// own testIgnore excludes: these require the real, persistent
// operational QA Postgres (127.0.0.1:5433/calitrans_qa) and, for
// inbox-realtime.spec.ts, a real local Supabase Realtime stack too -
// see docs/architecture/TESTING_MATRIX.md's mocked/live classification
// table for why they can never share a run with the mocked suite.
//
// globalSetup (./e2e/live-global-setup.ts) fails the entire run closed
// before any test executes unless a human has both explicitly opted in
// (CALITRANS_E2E_LIVE_CONFIRMED=1) and the QA Postgres target is
// actually reachable - never a silent timeout per test, never a silent
// run against whatever happens to be listening on that port.
//
// Run with: npm run test:e2e:live (after confirming the QA Postgres and,
// for the realtime spec, the local Supabase stack are up - see
// TESTING_MATRIX.md). Never run in PR CI (no persistent QA Postgres
// exists there) and never run against this phase's own evaluation
// without that infrastructure actually verified - test discovery
// (`--list`) is safe and was used to verify this config during Phase
// 10D-5E without ever executing a live test.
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
    reuseExistingServer: true,
    timeout: 60_000,
  },
});
