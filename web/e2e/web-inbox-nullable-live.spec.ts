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

// Identifiers are exact decimal strings in JSON; null stays a bare null.
function hasField(body: string, field: string, value: string | null): boolean {
  const literal = value === null ? "null" : `"${value}"`;
  return new RegExp(`"${field}":\\s*${literal}(?=[,}])`).test(body);
}

// Record matching response bodies from the start of a test. Registering
// waitForResponse just before an action races responses that are already
// under way (the search had rendered while the wait timed out); reading a
// body later can fail once Chromium discards it. Each body is read as it
// arrives; tests then wait for the UI and assert on the recorded raw body.
function recordBodies(page: Page, match: (r: Response) => boolean): string[] {
  const bodies: string[] = [];
  page.on("response", async (r) => {
    if (!match(r) || r.status() !== 200) return;
    try {
      bodies.push(await r.text());
    } catch {
      // superseded request; a later response carries the body
    }
  });
  return bodies;
}

async function recordedBody(bodies: string[], needle: string): Promise<string> {
  await expect.poll(() => bodies.some((b) => b.includes(needle)), { message: `response containing ${needle}` }).toBe(true);
  return bodies.filter((b) => b.includes(needle)).pop() as string;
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
  const listBodies = recordBodies(page, isListResponse);
  const detailBodies = recordBodies(page, (r) => data.rows.some((row) => isDetailResponse(r, row.intake)));
  await page.goto("/app/inbox");
  await expect(page.getByRole("heading", { name: "Operations Inbox" })).toBeVisible();

  await page.getByPlaceholder("Search subject, sender, booking, container, reference...").fill(data.tag);
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(page.getByText(`${data.tag} item 00`)).toBeVisible();
  const listBody = await recordedBody(listBodies, data.tag);
  for (const row of data.rows) {
    // Each item's literal digits, keyed to its own intake id.
    const item = listBody.match(new RegExp(`\\{"id":"${row.intake}",[^{}]*\\}`));
    expect(item, `list item ${row.intake}`).not.toBeNull();
    expect(hasField(item![0], "matched_load_id", row.load)).toBe(true);
    expect(hasField(item![0], "case_id", row.case)).toBe(true);
  }
  expect(listBody).toContain('"matched_load_id":"9007199254740993"');
  expect(listBody).not.toMatch(/"(id|matched_load_id|case_id)":\s*-?\d/); // never a JSON number

  for (const [index, row] of data.rows.entries()) {
    await page.getByText(`${data.tag} item ${String(index).padStart(2, "0")}`).click();
    await expect(page).toHaveURL(new RegExp(`[?&]id=${row.intake}(?:&|$)`));
    const detailBody = await recordedBody(detailBodies, `"id":"${row.intake}"`);
    expect(hasField(detailBody, "matched_load_id", row.load)).toBe(true);
    // Rendered exactly, including 2**53 + 1, which a JavaScript number
    // cannot hold: the client keeps the decimal string.
    if (row.load === null) {
      await expect(page.getByText("No load matched yet.")).toBeVisible();
    } else {
      await expect(page.getByText(`Matched to Load #${row.load}.`)).toBeVisible();
    }
  }
});

// The Update Load request must name exactly the work item's matched load.
// Number("9007199254740995") is 9007199254740996: the target (2**53 + 3)
// and its neighbour (2**53 + 4) collapse to one JavaScript number. Only the
// target may change.
type LoadState = { warehouse: string | null; communications: number };
type DbState = { intake_matched_load_id: string | null; loads: Record<string, LoadState> };

test("Update Load sends the exact BIGINT load ID and changes only that load", async ({ page }) => {
  const mutEmail = `web-inbox-mut-${randomBytes(4).toString("hex")}@example.invalid`;
  seed("user", mutEmail, password);
  const data = seed<{ tag: string; intake: string; target: string; neighbour: string; warehouse: string }>(
    "bigint_update",
  );

  await page.goto("/login");
  await page.getByLabel("Email").fill(mutEmail);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page).not.toHaveURL(/\/login/);

  const detail = page.waitForResponse((r) => isDetailResponse(r, data.intake));
  await page.goto(`/app/inbox?id=${data.intake}`);
  // Soft: a contract failure must not stop the click below, whose effect
  // on PostgreSQL is the evidence that matters.
  expect.soft(hasField(await (await detail).text(), "matched_load_id", data.target)).toBe(true);

  const updatePath = `/api/v1/work-items/${data.intake}/update-load`;
  const request = page.waitForRequest((r) => r.url().endsWith(updatePath) && r.method() === "POST");
  const response = page.waitForResponse((r) => r.url().endsWith(updatePath) && r.request().method() === "POST");
  await page.getByRole("button", { name: "Update Load", exact: true }).click();
  const body = (await request).postData() ?? "";
  const result = await response;
  const after = seed<DbState>("state", data.intake, data.target, data.neighbour);
  console.log(`update-load request ${body}`);
  console.log(`update-load response ${result.status()} ${await result.text()}`);
  console.log(`database after ${JSON.stringify(after)}`);

  // Exact decimal string on the wire - never a JavaScript number.
  expect.soft(body).toMatch(new RegExp(`"load_id":"${data.target}"`));
  expect(result.status()).toBe(200);
  expect(after.loads[data.target]).toEqual({ warehouse: data.warehouse, communications: 1 });
  expect(after.loads[data.neighbour]).toEqual({ warehouse: null, communications: 0 });
  expect(after.intake_matched_load_id).toBe(data.target);
  await expect(page.getByText(`Matched to Load #${data.target}.`)).toBeVisible();
});

test("Link sends the typed BIGINT load ID exactly and links only that load", async ({ page }) => {
  const linkEmail = `web-inbox-link-${randomBytes(4).toString("hex")}@example.invalid`;
  seed("user", linkEmail, password);
  const data = seed<{ tag: string; intake: string; target: string; neighbour: string }>("bigint_link");

  await page.goto("/login");
  await page.getByLabel("Email").fill(linkEmail);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page).not.toHaveURL(/\/login/);
  await page.goto(`/app/inbox?id=${data.intake}`);
  await expect(page.getByText("No load matched yet.")).toBeVisible();

  // Non-canonical input keeps the button disabled - nothing is sent.
  const input = page.getByLabel("Load ID to link");
  const button = page.getByRole("button", { name: "Link", exact: true });
  await input.fill("9.007199254740997e15");
  await expect(button).toBeDisabled();

  await input.fill(data.target);
  // LC-01B.2: Link waits until the selected target's version is known.
  await expect(page.getByTestId("link-target")).toContainText(`Load #${data.target}`);
  const linkPath = `/api/v1/work-items/${data.intake}/link-load`;
  const request = page.waitForRequest((r) => r.url().endsWith(linkPath) && r.method() === "POST");
  const response = page.waitForResponse((r) => r.url().endsWith(linkPath) && r.request().method() === "POST");
  await button.click();
  const body = (await request).postData() ?? "";
  const result = await response;
  const after = seed<DbState>("state", data.intake, data.target, data.neighbour);
  console.log(`link-load request ${body}`);
  console.log(`database after ${JSON.stringify(after)}`);

  // The exact decimal string (never a rounded JSON number), with the target
  // load's version as it was when the operator selected it (LC-01B.2).
  expect(body).toMatch(
    new RegExp(`^\\{"load_id":"${data.target}","expected_row_revision":"[1-9][0-9]*","expected_load_row_revision":"[1-9][0-9]*"\\}$`),
  );
  expect(result.status()).toBe(200);
  expect(after.intake_matched_load_id).toBe(data.target);
  await expect(page.getByText(`Matched to Load #${data.target}.`)).toBeVisible();
});

test("URL id -0 navigates to the canonical work item 0; non-canonical ids request nothing", async ({ page }) => {
  const zeroEmail = `web-inbox-zero-${randomBytes(4).toString("hex")}@example.invalid`;
  seed("user", zeroEmail, password);
  const data = seed<{ tag: string; intake: string }>("zero");

  const detailPaths: string[] = [];
  page.on("request", (r) => {
    const url = new URL(r.url());
    if (r.url().startsWith(API_BASE) && /^\/api\/v1\/work-items\/[^/]+$/.test(url.pathname) && url.pathname !== "/api/v1/work-items/counts") {
      detailPaths.push(url.pathname);
    }
  });

  await page.goto("/login");
  await page.getByLabel("Email").fill(zeroEmail);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page).not.toHaveURL(/\/login/);

  const zeroBodies = recordBodies(page, (r) => isDetailResponse(r, "0"));
  await page.goto("/app/inbox?id=-0");
  await expect(page.getByRole("heading", { name: `${data.tag} zero` })).toBeVisible();
  expect(hasField(await recordedBody(zeroBodies, '"id":"0"'), "id", "0")).toBe(true);

  // A non-canonical id selects nothing and sends no detail request.
  for (const raw of ["%2B7", "007", "1e3", "99999999999999999999"]) {
    await page.goto(`/app/inbox?id=${raw}`);
    await expect(page.getByRole("heading", { name: "Operations Inbox" })).toBeVisible();
  }
  expect(detailPaths.every((path) => path === "/api/v1/work-items/0")).toBe(true);
  expect(detailPaths.length).toBeGreaterThan(0);
});
