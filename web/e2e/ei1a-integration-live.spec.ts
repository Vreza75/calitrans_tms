// EI-1A + EI-PREREQ-01 integration: genuine browser -> Next.js -> FastAPI ->
// disposable PostgreSQL. No request mocking. Opt-in only (EI1A_LIVE=1): it
// needs a FastAPI process on API_BASE bound to the verified disposable
// database, and seeds synthetic rows through the harness-gated test seeder
// tests/integration/operations_inbox/ei1a_browser_seed.py.
//
// Every blocked action asserts (a) the browser received a 409 from the real
// API, (b) the UI surfaced the review reason, and (c) a whole-table hash of
// loads, audits, intakes, drafts, documents, communications and domain
// events is unchanged.

import { execFileSync } from "node:child_process";
import { randomBytes } from "node:crypto";

import { expect, test, type Page } from "@playwright/test";

const LIVE = process.env.EI1A_LIVE === "1";
const PYTHON = process.env.EI1A_PYTHON ?? "python";
const REPO_ROOT = process.env.EI1A_REPO_ROOT ?? "..";
const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

test.skip(!LIVE, "Set EI1A_LIVE=1 with a live FastAPI bound to a disposable database.");
if (process.env.PW_CHROMIUM_PATH) {
  test.use({ launchOptions: { executablePath: process.env.PW_CHROMIUM_PATH } });
}
test.describe.configure({ mode: "serial" });

function seed<T>(...args: string[]): T {
  const out = execFileSync(PYTHON, ["-m", "tests.integration.operations_inbox.ei1a_browser_seed", ...args], {
    cwd: REPO_ROOT,
    env: process.env,
  });
  return JSON.parse(out.toString().trim().split("\n").pop() as string) as T;
}

type Snapshot = { sha256: string };
const snapshot = () => seed<Snapshot>("snapshot").sha256;

const email = `ei1a-browser-${randomBytes(4).toString("hex")}@example.invalid`;
const password = `Qa-${randomBytes(12).toString("hex")}`;

test.beforeAll(() => {
  seed("user", email, password);
});

async function login(page: Page) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page).not.toHaveURL(/\/login/);
}

async function openWorkItem(page: Page, id: number) {
  await page.goto(`/app/inbox?id=${id}`);
  await expect(page.getByRole("region", { name: "Actions" })).toBeVisible();
}

async function expectBlocked(page: Page, route: string, click: () => Promise<void>, reason: string) {
  const before = snapshot();
  const response = page.waitForResponse((r) => r.url().startsWith(API_BASE) && r.url().endsWith(route) && r.request().method() === "POST");
  await click();
  const res = await response;
  expect(res.status()).toBe(409);
  expect(((await res.json()) as { error: { message: string } }).error.message).toContain(reason);
  // The Web UI currently renders every 409 with one generic conflict notice
  // (components/inbox/WorkItemDetail.tsx actionErrorMessage); see the
  // documented UX finding. Assert the notice is shown in the Actions region.
  await expect(page.getByRole("region", { name: "Actions" }).getByRole("alert")).toBeVisible();
  expect(snapshot()).toBe(before);
}

test("P1-01: stale collapsed match cannot write the warehouse from the browser", async ({ page }) => {
  const { intake, load } = seed<{ intake: number; load: number }>("scenario", "p1_01");
  await login(page);
  await openWorkItem(page, intake);
  await expect(page.getByText(`Matched to Load #${load}.`)).toBeVisible();
  // allowed_actions runs the command guard's own decision against the load's
  // current state (EI-1A round 3, F4): the stale match is not offered at all.
  const actions = page.getByRole("region", { name: "Actions" });
  await expect(actions.getByRole("button", { name: "Update Load" })).toHaveCount(0);
  // The manual link path stays available and is refused by its command.
  await actions.getByPlaceholder("Load ID").fill(String(load));
  await expectBlocked(page, `/work-items/${intake}/link-load`,
    () => actions.getByRole("button", { name: "Link", exact: true }).click(), "conflicting_identifiers");
  expect(seed<{ warehouse: string | null }>("load", String(load)).warehouse).toBeNull();
});

test("Ambiguous existing booking blocks Create Load from the browser", async ({ page }) => {
  const { intake } = seed<{ intake: number }>("scenario", "ambiguous_create");
  await login(page);
  await openWorkItem(page, intake);
  await expectBlocked(page, `/work-items/${intake}/create-load`,
    () => page.getByRole("button", { name: "Create Load" }).click(), "ambiguous");
});

test("Explicit link of a follow-up to one child movement is blocked as ambiguous", async ({ page }) => {
  const { intake, child } = seed<{ intake: number; child: number }>("scenario", "child_link");
  await login(page);
  await openWorkItem(page, intake);
  const actions = page.getByRole("region", { name: "Actions" });
  await actions.getByPlaceholder("Load ID").fill(String(child));
  await expectBlocked(page, `/work-items/${intake}/link-load`,
    () => actions.getByRole("button", { name: "Link", exact: true }).click(), "ambiguous");
});

test("Valid new booking creates exactly one slotless load from the browser", async ({ page }) => {
  const { intake } = seed<{ intake: number }>("scenario", "valid_create");
  await login(page);
  await openWorkItem(page, intake);
  const response = page.waitForResponse((r) => r.url().endsWith(`/work-items/${intake}/create-load`));
  await page.getByRole("button", { name: "Create Load" }).click();
  expect((await response).status()).toBe(200);
  const { loads } = seed<{ loads: { id: number; source_movement_slot: number | null }[] }>("loads-for", String(intake));
  expect(loads).toHaveLength(1);
  expect(loads[0].source_movement_slot).toBeNull();
});

test("Weak sender customer cannot create until a server-side confirmation is recorded", async ({ page }) => {
  const { intake } = seed<{ intake: number }>("scenario", "weak_create");
  await login(page);
  await openWorkItem(page, intake);
  // The UI echoes parsed_data (sender-derived customer) - that alone is refused.
  await expectBlocked(page, `/work-items/${intake}/create-load`,
    () => page.getByRole("button", { name: "Create Load" }).click(), "customer_unconfirmed");

  // Explicit confirmation through the authenticated API, with this browser session's token.
  const token = await page.evaluate(() => window.sessionStorage.getItem("calitrans_web_session_token"));
  const confirmed = await page.request.post(`${API_BASE}/api/v1/work-items/${intake}/confirm-customer`, {
    headers: { Authorization: `Bearer ${token}` },
    data: { customer: "Synthetic EI Shipper" },
  });
  expect(confirmed.status()).toBe(200);
  expect((await confirmed.json()).evidence_status).toBe("weak");

  await openWorkItem(page, intake);
  const response = page.waitForResponse((r) => r.url().endsWith(`/work-items/${intake}/create-load`));
  await page.getByRole("button", { name: "Create Load" }).click();
  expect((await response).status()).toBe(200);
  const { loads } = seed<{ loads: { source_movement_slot: number | null; customer: string }[] }>("loads-for", String(intake));
  expect(loads).toHaveLength(1);
  expect(loads[0].source_movement_slot).toBeNull();
  expect(loads[0].customer).toBe("Synthetic EI Shipper");
});
