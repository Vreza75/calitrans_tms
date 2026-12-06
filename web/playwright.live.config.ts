import { defineConfig, devices } from "@playwright/test";

const port = process.env.CALITRANS_E2E_WEB_PORT ?? "3000";
if (!/^[1-9][0-9]{0,4}$/.test(port) || Number(port) > 65535) {
  throw new Error("Invalid live certification frontend port.");
}
const browserSpki = process.env.CALITRANS_E2E_BROWSER_CERT_SPKI;
if (browserSpki && !/^[A-Za-z0-9+/]{43}=$/.test(browserSpki)) {
  throw new Error("Invalid certification certificate public-key pin.");
}
const origin = port === "3000" ? "http://localhost:3000" : `http://127.0.0.1:${port}`;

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
    ...(process.env.CALITRANS_E2E_STAGE_C === "1" ? ["owner-operator-realtime.spec.ts"] : []),
    ...(process.env.CALITRANS_E2E_STAGE_B === "1" ? ["owner-operator-live.spec.ts"] : []),
  ],
  globalSetup: "./e2e/live-global-setup.ts",
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: 0,
  workers: 1,
  reporter: "list",
  use: {
    baseURL: origin,
    launchOptions: browserSpki ? {
      args: [`--ignore-certificate-errors-spki-list=${browserSpki}`],
    } : undefined,
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: {
    command: port === "3000" ? "npm run dev" : `npm run dev -- --hostname 127.0.0.1 --port ${port}`,
    url: origin,
    reuseExistingServer: false,
    timeout: 60_000,
  },
});
