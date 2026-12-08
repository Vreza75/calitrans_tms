// WEB-INBOX-01: genuine browser -> Next.js -> FastAPI -> disposable
// PostgreSQL queue navigation over a page that mixes matched/unmatched work
// items, nullable case ids and null received times. No request mocking.
// Opt-in only (WEB_INBOX_LIVE=1): needs a live FastAPI on API_BASE bound to
// the verified disposable database, seeded through the harness-gated
// tests/integration/operations_inbox/web_inbox_browser_seed.py.

import { execFileSync } from "node:child_process";
import { randomBytes } from "node:crypto";

import { expect, test, type Page, type Response } from "@playwright/test";

const LIVE = process.env.WEB_INBOX_LIVE === "1";
const PYTHON = process.env.WEB_INBOX_PYTHON ?? "python";
const REPO_ROOT = process.env.WEB_INBOX_REPO_ROOT ?? "..";
const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

test.skip(!LIVE, "Set WEB_INBOX_LIVE=1 with a live FastAPI bound to a disposable database.");
if (process.env.PW_CHROMIUM_PATH) {
  test.use({ launchOptions: { executablePath: process.env.PW_CHROMIUM_PATH } });
}

type Row = { intake: number; load: number | null; case: number | null };
type Seeded = { tag: string; matched: Row[]; unmatched: Row[] };

function seed<T>(...args: string[]): T {
  const out = execFileSync(PYTHON, ["-m", "tests.integration.operations_inbox.web_inbox_browser_seed", ...args], {
    cwd: REPO_ROOT,
    env: process.env,
  });
  return JSON.parse(out.toString().trim().split("\n").pop() as string) as T;
}

const email = `web-inbox-${randomBytes(4).toString("hex")}@example.invalid`;
const password = `Qa-${randomBytes(12).toString("hex")}`;

function isListResponse(r: Response): boolean {
  const url = new URL(r.url());
  return r.url().startsWith(API_BASE) && url.pathname === "/api/v1/work-items" && r.request().method() === "GET";
}

test("queue navigation over mixed matched/unmatched and nullable rows", async ({ page }) => {
  seed("user", email, password);
  const data = seed<Seeded>("mixed", "27");
  const failures: string[] = [];
  page.on("response", (r) => {
    if (isListResponse(r) && r.status() !== 200) failures.push(`${r.status()} ${r.url()}`);
  });

  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page).not.toHaveURL(/\/login/);

  await page.goto("/app/inbox");
  await expect(page.getByRole("heading", { name: "Operations Inbox" })).toBeVisible();

  const search = async (p: Page, term: string) => {
    await p.getByPlaceholder("Search subject, sender, booking, container, reference...").fill(term);
    const listed = p.waitForResponse(isListResponse);
    await p.getByRole("button", { name: "Search", exact: true }).click();
    return listed;
  };

  const first = await search(page, data.tag);
  expect(first.status()).toBe(200);
  await expect(page.getByText("Page 1 of 2 (27 total)")).toBeVisible();

  let listed = page.waitForResponse(isListResponse);
  await page.getByRole("button", { name: "Next", exact: true }).click();
  expect((await listed).status()).toBe(200);
  await expect(page.getByText("Page 2 of 2 (27 total)")).toBeVisible();
  await expect(page.locator(".inbox-work-item-list li")).toHaveCount(2);

  // Page 1 is served from the query cache - no new request is expected.
  await page.getByRole("button", { name: "Previous", exact: true }).click();
  await expect(page.getByText("Page 1 of 2 (27 total)")).toBeVisible();

  const matched = data.matched[0];
  await page.getByText(`${data.tag} item 01`).click();
  await expect(page).toHaveURL(new RegExp(`[?&]id=${matched.intake}(?:&|$)`));
  await expect(page.getByText(`Matched to Load #${matched.load}.`)).toBeVisible();

  // item 02 is unmatched with a received time; null-received rows sort last.
  await page.getByText(`${data.tag} item 02`).click();
  await expect(page).toHaveURL(new RegExp(`[?&]id=${data.unmatched[1].intake}(?:&|$)`));
  await expect(page.getByText("No load matched yet.")).toBeVisible();

  const queues = page.getByRole("complementary", { name: "Operations queues" });
  listed = page.waitForResponse(isListResponse);
  await queues.getByRole("button", { name: /Existing Load Updates/ }).click();
  expect((await listed).status()).toBe(200);  // queue + the active search term
  await expect(page.getByText(`(${data.matched.length} total)`)).toBeVisible();

  listed = page.waitForResponse(isListResponse);
  await queues.getByRole("button", { name: /New Orders/ }).click();
  expect((await listed).status()).toBe(200);
  await expect(page.getByText(`(${data.unmatched.length} total)`)).toBeVisible();

  expect(failures).toEqual([]);
});
