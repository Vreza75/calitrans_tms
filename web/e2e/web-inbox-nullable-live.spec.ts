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

// Nullable BIGINT identifiers across 2**53 (9007199254740992 and ...993 are
// different records). The raw response bodies the browser receives must
// carry the exact digits PostgreSQL stores. Seeded IDs arrive as strings.
type BigRow = { intake: string; load: string | null; case: string | null };

function isDetailResponse(r: Response, intake: string): boolean {
  const url = new URL(r.url());
  return r.url().startsWith(API_BASE) && url.pathname === `/api/v1/work-items/${intake}` && r.request().method() === "GET";
}

function hasField(body: string, field: string, value: string | null): boolean {
  return new RegExp(`"${field}":\\s*${value ?? "null"}(?=[,}])`).test(body);
}

test("BIGINT matched-load and case IDs reach the browser exactly", async ({ page }) => {
  const bigEmail = `web-inbox-big-${randomBytes(4).toString("hex")}@example.invalid`;
  seed("user", bigEmail, password);
  const data = seed<{ tag: string; rows: BigRow[] }>("bigint");

  await page.goto("/login");
  await page.getByLabel("Email").fill(bigEmail);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page).not.toHaveURL(/\/login/);
  await page.goto("/app/inbox");
  await expect(page.getByRole("heading", { name: "Operations Inbox" })).toBeVisible();

  await page.getByPlaceholder("Search subject, sender, booking, container, reference...").fill(data.tag);
  const listed = page.waitForResponse(isListResponse);
  await page.getByRole("button", { name: "Search", exact: true }).click();
  const list = await listed;
  expect(list.status()).toBe(200);
  const listBody = await list.text();
  for (const row of data.rows) {
    // Each item's literal digits, keyed to its own intake id.
    const item = listBody.match(new RegExp(`\\{"id":${row.intake},[^{}]*\\}`));
    expect(item, `list item ${row.intake}`).not.toBeNull();
    expect(hasField(item![0], "matched_load_id", row.load)).toBe(true);
    expect(hasField(item![0], "case_id", row.case)).toBe(true);
  }
  expect(listBody).toContain('"matched_load_id":9007199254740993');
  expect(listBody).not.toMatch(/"(matched_load_id|case_id)":\s*-?\d+\.\d/);

  for (const [index, row] of data.rows.entries()) {
    const detail = page.waitForResponse((r) => isDetailResponse(r, row.intake));
    await page.getByText(`${data.tag} item ${String(index).padStart(2, "0")}`).click();
    await expect(page).toHaveURL(new RegExp(`[?&]id=${row.intake}(?:&|$)`));
    const response = await detail;
    expect(response.status()).toBe(200);
    expect(hasField(await response.text(), "matched_load_id", row.load)).toBe(true);
    if (row.load === null) {
      await expect(page.getByText("No load matched yet.")).toBeVisible();
    } else if (row.load === "9007199254740992") {
      // 2**53 is exactly representable in a JavaScript number.
      await expect(page.getByText(`Matched to Load #${row.load}.`)).toBeVisible();
    }
    // 2**53 + 1 is exact on the wire (asserted above). A JavaScript number
    // cannot hold it, so the client renders 9007199254740992; changing the
    // Web identifier contract to strings is a separate compatibility decision.
  }
});
