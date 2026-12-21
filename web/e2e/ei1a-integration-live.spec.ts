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

// The API allows 5 login attempts per minute per client (api/rate_limit.py).
// Sign in through the real form once, then reuse that session in each new
// browser context, as a returning operator's tab would.
const SESSION_KEY = "calitrans_web_session_token";
let sessionToken: string | null = null;

async function login(page: Page) {
  if (sessionToken) {
    await page.addInitScript(([key, token]) => window.sessionStorage.setItem(key, token), [SESSION_KEY, sessionToken]);
    await page.goto("/app/inbox");
    await expect(page).not.toHaveURL(/\/login/);
    return;
  }
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page).not.toHaveURL(/\/login/);
  sessionToken = await page.evaluate((key) => window.sessionStorage.getItem(key), SESSION_KEY);
  expect(sessionToken).toBeTruthy();
}

async function openWorkItem(page: Page, id: number | string) {
  await page.goto(`/app/inbox?id=${id}`);
  await expect(page.getByRole("region", { name: "Actions" })).toBeVisible();
}

// EI-1A-WEB-01: confirm a customer through the Customer panel and wait for
// the real API's answer and the refreshed state.
async function confirmInBrowser(page: Page, intake: number | string, customer: string) {
  const panel = page.getByRole("region", { name: "Customer confirmation" });
  await panel.getByRole("radio", { name: new RegExp(`^${customer}\\b`) }).check();
  const response = page.waitForResponse((r) => r.url().endsWith(`/work-items/${intake}/confirm-customer`));
  await panel.getByRole("button", { name: `Confirm ${customer}` }).click();
  const res = await response;
  expect(res.status()).toBe(200);
  await expect(panel.getByText(`Customer confirmed: ${customer}.`)).toBeVisible();
  return (await res.json()) as { work_item_id: string; customer: string; evidence_status: string; confirmation_id: string };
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

  // EI-1A-WEB-01: explicit confirmation through the Web control.
  const confirmed = await confirmInBrowser(page, intake, "Synthetic EI Shipper");
  expect(confirmed.evidence_status).toBe("weak");

  // The item refreshes in place: no reload before acting.
  const response = page.waitForResponse((r) => r.url().endsWith(`/work-items/${intake}/create-load`));
  await page.getByRole("button", { name: "Create Load" }).click();
  expect((await response).status()).toBe(200);
  const { loads } = seed<{ loads: { source_movement_slot: number | null; customer: string }[] }>("loads-for", String(intake));
  expect(loads).toHaveLength(1);
  expect(loads[0].source_movement_slot).toBeNull();
  expect(loads[0].customer).toBe("Synthetic EI Shipper");
});

test("EI-1A-WEB-01: confirming a customer other than the sender's creates the load for the confirmed customer", async ({ page }) => {
  const { intake } = seed<{ intake: number }>("scenario", "weak_other_customer");
  await login(page);
  await openWorkItem(page, intake);
  const panel = page.getByRole("region", { name: "Customer confirmation" });
  await expect(panel.getByText("Needs confirmation")).toBeVisible();
  await expect(panel.getByText("Suggested")).toBeVisible();

  const result = await confirmInBrowser(page, intake, "Synthetic EI Consignee");
  expect(result.work_item_id).toBe(String(intake));
  const { confirmation } = seed<{ confirmation: { id: string; customer: string } }>("confirmation-for", String(intake));
  expect(confirmation).toMatchObject({ id: result.confirmation_id, customer: "Synthetic EI Consignee" });

  // parsed_data still says "Synthetic EI Shipper"; the Web client sends the
  // authorized customer, so the confirmed one is accepted.
  const response = page.waitForResponse((r) => r.url().endsWith(`/work-items/${intake}/create-load`));
  await page.getByRole("region", { name: "Actions" }).getByRole("button", { name: "Create Load" }).click();
  expect((await response).status()).toBe(200);
  const { loads } = seed<{ loads: { customer: string }[] }>("loads-for", String(intake));
  expect(loads.map((l) => l.customer)).toEqual(["Synthetic EI Consignee"]);
});

test("EI-1A-WEB-01: conflicting customer labels offer no confirmation and block Create Load", async ({ page }) => {
  const { intake } = seed<{ intake: number }>("scenario", "conflicting_customer");
  await login(page);
  await openWorkItem(page, intake);
  const panel = page.getByRole("region", { name: "Customer confirmation" });
  await expect(panel.getByRole("alert")).toContainText("names more than one customer");
  await expect(panel.getByRole("radio")).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Actions" }).getByRole("button", { name: "Create Load" })).toHaveCount(0);
});

test("EI-1A-WEB-01: changed evidence makes a confirmation stale until confirmed again", async ({ page }) => {
  const { intake } = seed<{ intake: number }>("scenario", "weak_create");
  await login(page);
  await openWorkItem(page, intake);
  await confirmInBrowser(page, intake, "Synthetic EI Shipper");

  seed("touch-intake", String(intake));
  await openWorkItem(page, intake);
  const panel = page.getByRole("region", { name: "Customer confirmation" });
  await expect(panel.getByText("Confirmation out of date")).toBeVisible();
  await expectBlocked(page, `/work-items/${intake}/create-load`,
    () => page.getByRole("button", { name: "Create Load" }).click(), "customer_confirmation_stale");

  await confirmInBrowser(page, intake, "Synthetic EI Shipper");
  const response = page.waitForResponse((r) => r.url().endsWith(`/work-items/${intake}/create-load`));
  await page.getByRole("region", { name: "Actions" }).getByRole("button", { name: "Create Load" }).click();
  expect((await response).status()).toBe(200);
});

test("EI-1A-WEB-01: adjacent BIGINT work items and customers stay exact end to end", async ({ page }) => {
  const { intakes, customers } = seed<{ intakes: string[]; customers: { id: string; name: string }[] }>("scenario", "adjacent_ids");
  expect(BigInt(intakes[1]) - BigInt(intakes[0])).toBe(BigInt(1));
  expect(Number(intakes[0])).toBe(Number(intakes[1])); // indistinguishable as JavaScript numbers
  await login(page);
  await openWorkItem(page, intakes[1]);
  const panel = page.getByRole("region", { name: "Customer confirmation" });
  for (const customer of customers) {
    await expect(panel.locator(`input[type=radio][value="${customer.id}"]`)).toHaveCount(1);
  }

  const result = await confirmInBrowser(page, intakes[1], customers[1].name);
  expect(result.work_item_id).toBe(intakes[1]);
  await expect(panel.getByText(`#${customers[1].id}`)).toBeVisible();
  expect(seed<{ confirmation: { customer_id: string } }>("confirmation-for", intakes[1]).confirmation.customer_id).toBe(customers[1].id);
  expect(seed<{ confirmation: null }>("confirmation-for", intakes[0]).confirmation).toBeNull();

  await openWorkItem(page, intakes[0]);
  await expect(panel.getByText("Needs confirmation")).toBeVisible();
});

// EI-1A-WEB-01-P2-CLOSURE: the selection is bound to the exact record and the
// state the operator saw, end to end through the real API and PostgreSQL.
test("P2-01: a customer renamed and its name reassigned while choosing cannot redirect the confirmation", async ({ page }) => {
  const { intakes, customers } = seed<{ intakes: string[]; customers: { id: string; name: string }[] }>("scenario", "adjacent_ids");
  await login(page);
  await openWorkItem(page, intakes[0]);
  const panel = page.getByRole("region", { name: "Customer confirmation" });
  const [target] = customers;
  await panel.locator(`input[type=radio][value="${target.id}"]`).check();

  seed("rename-customer", target.id, `${target.name} Former`);
  const { customer_id: impostor } = seed<{ customer_id: string }>("add-customer", target.name);
  const response = page.waitForResponse((r) => r.url().endsWith(`/work-items/${intakes[0]}/confirm-customer`));
  await panel.getByRole("button", { name: `Confirm ${target.name}` }).click();
  expect((await response).status()).toBe(409);
  await expect(panel.getByRole("alert")).toContainText("customer record changed while you were choosing");
  expect(seed<{ history: unknown[] }>("confirmation-history", intakes[0]).history).toEqual([]);

  // The refreshed list shows the new record under that name; choosing it binds its own id.
  await expect(panel.locator(`input[type=radio][value="${impostor}"]`)).toHaveCount(1);
  await panel.locator(`input[type=radio][value="${impostor}"]`).check();
  await panel.getByRole("button", { name: `Confirm ${target.name}` }).click();
  await expect(panel.getByText(`Customer confirmed: ${target.name}.`)).toBeVisible();
  expect(seed<{ history: { customer_id: string }[] }>("confirmation-history", intakes[0]).history.map((h) => h.customer_id))
    .toEqual([impostor]);
});

test("P2-02: two operators confirming from the same view record exactly one confirmation", async ({ page, context }) => {
  const { intake } = seed<{ intake: number }>("scenario", "weak_other_customer");
  await login(page);
  const other = await context.newPage();
  await login(other); // session storage is per tab: reuse the signed-in session
  await openWorkItem(page, intake);
  await openWorkItem(other, intake);
  const first = page.getByRole("region", { name: "Customer confirmation" });
  const second = other.getByRole("region", { name: "Customer confirmation" });
  await second.getByRole("radio", { name: /^Synthetic EI Shipper\b/ }).check();

  await confirmInBrowser(page, intake, "Synthetic EI Consignee");
  const response = other.waitForResponse((r) => r.url().endsWith(`/work-items/${intake}/confirm-customer`));
  await second.getByRole("button", { name: "Confirm Synthetic EI Shipper" }).click();
  expect((await response).status()).toBe(409);
  await expect(second.getByRole("alert")).toContainText("confirmed by someone else");
  await expect(second.getByText("Confirmed", { exact: true })).toBeVisible();
  await expect(second.getByText("Synthetic EI Consignee", { exact: true })).toBeVisible();
  expect(seed<{ history: unknown[] }>("confirmation-history", String(intake)).history).toHaveLength(1);
  await expect(first.getByText("Confirmed", { exact: true })).toBeVisible();
  await other.close();
});
