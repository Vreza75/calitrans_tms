import { defineConfig, devices } from "@playwright/test";

// Phase 10D-5E Codex-review E03 remediation: the LIVE browser config,
// separate and executable on its own - never the default, never folded
// into playwright.config.ts's run. Covers exactly the specs that
// config's own testIgnore excludes: these require the real, persistent
// operational QA Postgres (127.0.0.1:5433/calitrans_qa), a real FastAPI
// backend, and, for inbox-realtime.spec.ts, a real local Supabase
// Realtime stack too - see docs/architecture/TESTING_MATRIX.md's
// mocked/live classification table for why they can never share a run
// with the mocked suite.
//
// globalSetup (./e2e/live-global-setup.ts) fails the entire run closed
// before any test executes unless a human has both explicitly opted in
// (CALITRANS_E2E_LIVE_CONFIRMED=1) and every target's actual identity -
// not merely a reachable port - checks out: the Postgres connection's
// own current_database(), the FastAPI backend's own auth contract, and
// the Supabase stack's own REST root. Never a silent timeout per test,
// never a silent run against whatever happens to be listening.
//
// Two modes, kept deliberately separate rather than one config that
// quietly behaves differently:
//   - Developer mode (npm run test:e2e:live): reuseExistingServer is
//     true - a developer's own already-running `npm run dev`, already
//     pointed at whatever they're iterating against, is reused. Fast,
//     convenient, NOT a certification result.
//   - Certification mode (npm run test:e2e:live:certify, sets
//     CALITRANS_E2E_LIVE_CERTIFY=1): reuseExistingServer is forced
//     false - a developer's already-running server, however it happens
//     to be configured, is never silently reused for a result anyone
//     will cite. This mode always boots its own fresh `npm run dev`
//     inheriting the shell's own already-exported live env vars (the
//     same requirement every live spec already has - see
//     inbox-realtime.spec.ts's own runRealtimePublisher()). Combined
//     with this file's existing retries: 0 and forbidOnly, a
//     certification run is a first-attempt result or it produced no
//     result at all - it is never a retry-smoothed one.
//
// Run with: npm run test:e2e:live (or :certify) after confirming the QA
// Postgres, FastAPI, and (for the realtime spec) the local Supabase
// stack are up - see TESTING_MATRIX.md. Never run in PR CI (no
// persistent QA Postgres exists there) and never run against this
// phase's own evaluation without that infrastructure actually verified -
// test discovery (`--list`) is safe and was used to verify this config
// during Phase 10D-5E without ever executing a live test.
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
    reuseExistingServer: !process.env.CALITRANS_E2E_LIVE_CERTIFY,
    timeout: 60_000,
  },
});
