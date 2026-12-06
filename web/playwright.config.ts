import { defineConfig, devices } from "@playwright/test";

// Phase 10 STEP 39 / 10D-5E E03 remediation: this is the MOCKED browser
// config. One browser E2E flow (login -> loads -> load detail) plus the
// rest of e2e/ - the backend and Supabase realtime are mocked per-test
// via page.route. This suite must never require a live FastAPI process,
// live Postgres, or live Supabase project, so it runs the same in CI as
// it does locally. The separate, deliberately-not-default
// playwright.live.config.ts covers the live-only specs below - see that
// file and docs/architecture/TESTING_MATRIX.md for why they are never
// folded into this one.
//
// Live-only specs (require the persistent operational QA Postgres at
// 127.0.0.1:5433/calitrans_qa - see docs/architecture/TESTING_MATRIX.md's
// own mocked/live classification table) are excluded from the default
// run via testIgnore below, not by hand-picking file args on the CLI
// each time. Run them deliberately and separately via
// playwright.live.config.ts, with that QA Postgres target confirmed
// reachable first - never assume it, and never run destructive/
// truncating operations against it as if it were disposable (it is
// not; see TESTING_MATRIX.md).
export default defineConfig({
  testDir: "./e2e",
  testIgnore: [
    "owner-operator-live.spec.ts",
    "owner-operator-realtime.spec.ts",
    "inbox-acceptance-live.spec.ts",
    "inbox-acceptance-round3.spec.ts",
    "inbox-attachment-link.spec.ts",
    "inbox-realtime.spec.ts",
  ],
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  // Phase 10D-5E Codex-review E03-B remediation: zero retries
  // unconditionally - a prior version bumped this to 1 in CI, which is
  // exactly the retry-masked-PASS risk this whole remediation exists to
  // close. PR CI and any deliberate "mocked certification" run must both
  // be first-attempt results.
  retries: 0,
  // Controlled, not left to Playwright's own CPU-derived default (half
  // the machine's core count - 6 on a 12-core dev box). Phase 10D-5E E02
  // remediation measured this suite at 54/54 passing, repeatably, cold,
  // at exactly this worker count against the prebuilt server below
  // (docs/architecture/PHASE_10D_1_QA_PREP.md has the evidence) - an
  // explicit number means the suite's concurrency profile doesn't
  // silently change (and re-expose cold-start contention) just because
  // it happens to run on a machine with a different core count.
  workers: process.env.CI ? 4 : 6,
  reporter: "list",
  use: {
    baseURL: "http://localhost:3000",
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  // Phase 10D-5E E02 remediation: prebuilt (next build && next start),
  // not next dev. Evidence (docs/architecture/PHASE_10D_1_QA_PREP.md):
  // two cold, 6-worker, zero-retry runs against the prebuilt server
  // both passed 54/54 in ~40s; the equivalent dev-server cold run also
  // passed 54/54 but took 3.1 minutes (4.6x slower, 11-20s per test vs
  // 2-7s) - next dev compiles each route on first request, which is
  // exactly the cold-start contention class TECH_DEBT #16 and this
  // phase's E01/E02 findings root-caused. Prebuilt removes that latency
  // class structurally instead of relying solely on this phase's
  // per-route networkidle waits to catch every future instance of it.
  // reuseExistingServer still lets a developer's own `npm run dev`
  // (already listening on :3000) take precedence locally for fast
  // iteration - this command only runs when nothing is already serving.
  // Phase 10D-5E Codex-review E03-B remediation: CALITRANS_E2E_MOCKED_CERTIFY=1
  // (npm run test:e2e:mocked:certify) forces a fresh boot even locally,
  // same reasoning as playwright.live.config.ts's CALITRANS_E2E_LIVE_CERTIFY -
  // a certification result must never silently reuse whatever a
  // developer happened to leave running.
  webServer: {
    command: "npm run build && npm run start",
    url: "http://localhost:3000",
    reuseExistingServer: !process.env.CI && !process.env.CALITRANS_E2E_MOCKED_CERTIFY,
    timeout: 180_000,
  },
});
