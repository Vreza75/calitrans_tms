import { expect, test, type Page, type Request } from "@playwright/test";

// EI-1A-WEB-01: customer confirmation in the Operations Inbox, desktop and
// phone, against a stateful mocked FastAPI (same pattern as inbox.spec.ts).
// The real authority decisions are certified against PostgreSQL by
// tests/integration/operations_inbox/test_ei1a_web_confirmation_state.py and
// end to end by ei1a-integration-live.spec.ts; this spec proves the browser
// shows each state, sends exact decimal-string ids and refreshes the item.

const ITEM = "9007199254740995"; // 2^53 + 3
const OTHER_ITEM = "9007199254740996"; // adjacent: the same JavaScript number as ITEM
const ALPHA = "9007199254740993";
const BETA = "9007199254740994";
const FINGERPRINT = "f".repeat(64);

const DISPATCHER = { email: "dispatcher@calitrans.test", display_name: "Dispatcher", role: "dispatcher", permissions: ["work_item:manage"] };
const VIEWER = { email: "viewer@calitrans.test", display_name: "Viewer", role: "manager", permissions: [] as string[] };

type Candidate = { customer_id: string; company_name: string; suggested: boolean; selectable: boolean };
type State = Record<string, unknown> & { state: string; candidates: Candidate[] };

const CANDIDATES: Candidate[] = [
  { customer_id: ALPHA, company_name: "Adjacent Alpha", suggested: true, selectable: true },
  { customer_id: BETA, company_name: "Adjacent Beta", suggested: false, selectable: true },
  { customer_id: "12", company_name: "Twin Freight", suggested: false, selectable: false },
];

function needsConfirmation(id: string, overrides: Partial<State> = {}): State {
  return {
    work_item_id: id, applicable: true, state: "needs_confirmation", reason: "customer_unconfirmed",
    evidence_status: "weak", evidence_customer: "Example", authorized_customer_id: null, authorized_customer: null,
    latest_confirmation: null, candidates: CANDIDATES, candidates_truncated: false, can_confirm: true,
    confirmation_revision: "0", evidence_fingerprint: FINGERPRINT, ...overrides,
  };
}

function confirmedAs(id: string, candidate: Candidate): State {
  return needsConfirmation(id, {
    state: "confirmed", reason: "server_confirmation", authorized_customer_id: candidate.customer_id,
    authorized_customer: candidate.company_name, confirmation_revision: "9007199254741001",
    latest_confirmation: { confirmation_id: "9007199254741001", customer_id: candidate.customer_id,
      customer: candidate.company_name, actor: DISPATCHER.email, confirmed_at: "2026-12-20T13:00:00Z", current: true },
  });
}

function detail(id: string) {
  return {
    id, source_sender: "Elena Martinez <elena.martinez@example.com>", source_subject: `New booking ${id}`,
    source_received_at: "2026-12-20T12:00:00Z", original_email_body: "Please book one 40HC.",
    parsed_data: { Customer: "Example", "Booking Number": `EIW-${id.slice(-3)}` }, request_type: "New Booking",
    matched_load_id: null, conversation_key: `conv-${id}`, review_status: "Open", row_revision: "1", confidence_score: 70,
    attachments: { current: [], prior: [] }, communication_summary: { message_count: 1, last_message_at: null },
    order_draft: { exists: false }, allowed_actions: ["create_load", "close_work_item", "link_to_load"],
  };
}

type Backend = {
  states: Map<string, State>;
  confirmRequests: { path: string; body: unknown }[];
  createRequests: { path: string; body: unknown }[];
  detailGets: Map<string, number>;
  confirmReply?: (id: string, customer: string) => { status: number; body: unknown } | null;
};

async function mockBackend(page: Page, me = DISPATCHER, initial?: Map<string, State>): Promise<Backend> {
  const backend: Backend = {
    states: initial ?? new Map([[ITEM, needsConfirmation(ITEM)], [OTHER_ITEM, needsConfirmation(OTHER_ITEM)]]),
    confirmRequests: [], createRequests: [], detailGets: new Map(),
  };
  const idFrom = (request: Request) => /work-items\/(\d+)/.exec(new URL(request.url()).pathname)![1];

  await page.route("**/api/v1/auth/login", (route) => route.fulfill({ json: { token: "test-session-token", actor: me.email, role: me.role } }));
  await page.route("**/api/v1/me", (route) => route.fulfill({ json: me }));
  await page.route("**/api/v1/work-items/counts**", (route) => route.fulfill({ json: { counts: [{ queue: "New Orders", count: 2 }] } }));
  await page.route("**/api/v1/work-items?**", (route) => route.fulfill({ json: {
    items: [], page: 1, page_size: 25, total_items: 0, total_pages: 1, sort: { sort_by: "received_at", sort_direction: "desc" }, filters: {} } }));
  await page.route(/\/api\/v1\/work-items\/\d+\/conversation/, (route) =>
    route.fulfill({ json: { conversation_key: "c", messages: [], total_messages: 0 } }));
  await page.route(/\/api\/v1\/work-items\/\d+\/attachments$/, (route) => route.fulfill({ json: { current: [], prior: [] } }));
  await page.route(/\/api\/v1\/work-items\/\d+\/customer-confirmation/, (route) => {
    const id = idFrom(route.request());
    const state = backend.states.get(id)!;
    const term = (new URL(route.request().url()).searchParams.get("search") ?? "").toLowerCase();
    return route.fulfill({ json: term ? { ...state, candidates: state.candidates.filter((c) => c.company_name.toLowerCase().includes(term)) } : state });
  });
  await page.route(/\/api\/v1\/work-items\/\d+\/confirm-customer$/, async (route) => {
    const id = idFrom(route.request());
    const body = route.request().postDataJSON() as {
      customer: string; customer_id: string; expected_revision: string; expected_evidence_fingerprint: string;
    };
    backend.confirmRequests.push({ path: new URL(route.request().url()).pathname, body });
    const override = backend.confirmReply?.(id, body.customer);
    if (override) return route.fulfill({ status: override.status, json: override.body });
    // Behaves like the server's selection checks (P2-01, P2-02).
    const current = backend.states.get(id)!;
    const candidate = current.candidates.find((c) => c.customer_id === body.customer_id);
    const conflict = (reason: string) =>
      route.fulfill({ status: 409, json: { error: { code: "CONFLICT", message: `Email load action requires review (${reason}).`, details: {} } } });
    if (!candidate || candidate.company_name !== body.customer) return conflict("customer_identity_changed");
    if (body.expected_revision !== current.confirmation_revision) return conflict("customer_confirmation_conflict");
    if (body.expected_evidence_fingerprint !== current.evidence_fingerprint) return conflict("customer_evidence_changed");
    backend.states.set(id, confirmedAs(id, candidate));
    return route.fulfill({ json: { ok: true, work_item_id: id, customer: candidate.company_name, evidence_status: "weak",
      confirmation_id: "9007199254741001", customer_id: candidate.customer_id, recorded: true } });
  });
  await page.route(/\/api\/v1\/work-items\/\d+\/create-load$/, (route) => {
    backend.createRequests.push({ path: new URL(route.request().url()).pathname, body: route.request().postDataJSON() });
    return route.fulfill({ json: { ok: true, work_item_id: idFrom(route.request()), load_id: "9007199254741777", detail: "" } });
  });
  await page.route(/\/api\/v1\/work-items\/\d+$/, (route) => {
    const id = idFrom(route.request());
    backend.detailGets.set(id, (backend.detailGets.get(id) ?? 0) + 1);
    return route.fulfill({ json: detail(id) });
  });
  return backend;
}

async function openItem(page: Page, me: typeof DISPATCHER, id: string) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(me.email);
  await page.getByLabel("Password").fill("correct-password");
  await page.getByRole("button", { name: "Sign In" }).click();
  await page.waitForURL("**/app/**");
  await page.goto(`/app/inbox?id=${id}`);
  await expect(page.getByRole("region", { name: "Customer confirmation" })).toBeVisible();
}

const panel = (page: Page) => page.getByRole("region", { name: "Customer confirmation" });

test("an operator confirms the correct customer; the item refreshes and Create Load sends that customer", async ({ page }) => {
  const backend = await mockBackend(page);
  await openItem(page, DISPATCHER, ITEM);

  await expect(panel(page).getByText(/sender suggests “Example”/)).toBeVisible();
  await expect(panel(page).getByRole("button", { name: "Confirm customer" })).toBeDisabled();
  await expect(panel(page).getByRole("radio", { name: /Twin Freight/ })).toBeDisabled();
  const detailGetsBefore = backend.detailGets.get(ITEM) ?? 0;

  await panel(page).getByRole("radio", { name: /Adjacent Beta/ }).check();
  await panel(page).getByRole("button", { name: "Confirm Adjacent Beta" }).click();

  await expect(panel(page).getByText("Customer confirmed: Adjacent Beta.")).toBeVisible();
  await expect(panel(page).getByText("Confirmed", { exact: true })).toBeVisible();
  await expect(panel(page).getByText(`#${BETA}`)).toBeVisible();
  expect(backend.confirmRequests).toEqual([{
    path: `/api/v1/work-items/${ITEM}/confirm-customer`,
    body: { customer: "Adjacent Beta", customer_id: BETA, expected_revision: "0", expected_evidence_fingerprint: FINGERPRINT },
  }]);
  await expect.poll(() => backend.detailGets.get(ITEM) ?? 0).toBeGreaterThan(detailGetsBefore);

  await page.getByRole("region", { name: "Actions" }).getByRole("button", { name: "Create Load" }).click();
  await expect.poll(() => backend.createRequests.length).toBe(1);
  expect(backend.createRequests[0]).toEqual({
    path: `/api/v1/work-items/${ITEM}/create-load`,
    body: { approved_fields: { Customer: "Adjacent Beta", "Booking Number": "EIW-995" } },
  });
});

test("adjacent BIGINT work items and customers are never confused", async ({ page }) => {
  const backend = await mockBackend(page);
  await openItem(page, DISPATCHER, OTHER_ITEM);
  await expect(page.getByRole("heading", { name: `New booking ${OTHER_ITEM}` })).toBeVisible();
  const values = await panel(page).getByRole("radio").evaluateAll((els) => els.map((e) => (e as HTMLInputElement).value));
  expect(values).toEqual([ALPHA, BETA, "12"]);
  await panel(page).getByRole("radio", { name: /Adjacent Alpha/ }).check();
  await panel(page).getByRole("button", { name: "Confirm Adjacent Alpha" }).click();
  await expect(panel(page).getByText(`#${ALPHA}`)).toBeVisible();

  expect(backend.confirmRequests.map((r) => r.path)).toEqual([`/api/v1/work-items/${OTHER_ITEM}/confirm-customer`]);
  expect(backend.states.get(OTHER_ITEM)!.authorized_customer_id).toBe(ALPHA);
  expect(backend.states.get(ITEM)!.state).toBe("needs_confirmation");
});

test("an ineligible selection is refused with the reason and the state is re-read", async ({ page }) => {
  const backend = await mockBackend(page);
  backend.confirmReply = () => ({ status: 409, body: { error: { code: "CONFLICT", message: "Email load action requires review (customer_evidence_mismatch).", details: {} } } });
  await openItem(page, DISPATCHER, ITEM);
  const reads = () => page.evaluate(() => performance.getEntriesByType("resource").filter((e) => e.name.includes("customer-confirmation")).length);
  const before = await reads();

  await panel(page).getByRole("radio", { name: /Adjacent Alpha/ }).check();
  await panel(page).getByRole("button", { name: "Confirm Adjacent Alpha" }).click();
  await expect(panel(page).getByRole("alert")).toHaveText("That customer does not match the customer evidence in this email.");
  await expect.poll(reads).toBeGreaterThan(before);
  expect(backend.states.get(ITEM)!.state).toBe("needs_confirmation");
});

test("a second operator's confirmation from the same view is refused and shows the first one's choice", async ({ browser }) => {
  const shared = new Map([[ITEM, needsConfirmation(ITEM)]]);
  const first = await browser.newPage();
  const second = await browser.newPage();
  const backends = [await mockBackend(first, DISPATCHER, shared), await mockBackend(second, DISPATCHER, shared)];
  await openItem(first, DISPATCHER, ITEM);
  await openItem(second, DISPATCHER, ITEM);

  await panel(first).getByRole("radio", { name: /Adjacent Beta/ }).check();
  await panel(first).getByRole("button", { name: "Confirm Adjacent Beta" }).click();
  await expect(panel(first).getByText("Customer confirmed: Adjacent Beta.")).toBeVisible();

  await panel(second).getByRole("radio", { name: /Adjacent Alpha/ }).check();
  await panel(second).getByRole("button", { name: "Confirm Adjacent Alpha" }).click();
  await expect(panel(second).getByRole("alert")).toHaveText(/confirmed by someone else/);
  await expect(panel(second).getByText("Confirmed", { exact: true })).toBeVisible();
  await expect(panel(second).getByText(`#${BETA}`)).toBeVisible();
  // The refreshed state closes the picker; the reason stays on screen.
  await expect(panel(second).getByRole("radio")).toHaveCount(0);
  await expect(panel(second).getByRole("alert")).toHaveText(/confirmed by someone else/);
  expect(shared.get(ITEM)!.authorized_customer_id).toBe(BETA);
  expect(backends[1].confirmRequests[0].body).toMatchObject({ customer_id: ALPHA, expected_revision: "0" });
  await first.close();
  await second.close();
});

test("an unauthorized account is refused by the server and sees why", async ({ page }) => {
  const backend = await mockBackend(page);
  backend.confirmReply = () => ({ status: 403, body: { error: { code: "FORBIDDEN", message: "Your account is not currently authorized to confirm customers.", details: {} } } });
  await openItem(page, DISPATCHER, ITEM);
  await panel(page).getByRole("radio", { name: /Adjacent Beta/ }).check();
  await panel(page).getByRole("button", { name: "Confirm Adjacent Beta" }).click();
  await expect(panel(page).getByRole("alert")).toHaveText("Your account is not currently authorized to confirm customers.");
});

test("a role without confirmation rights sees the state but no confirmation control", async ({ page }) => {
  await mockBackend(page, VIEWER, new Map([[ITEM, needsConfirmation(ITEM, { can_confirm: false })]]));
  await openItem(page, VIEWER, ITEM);
  await expect(panel(page).getByText(/Your role cannot confirm customers/)).toBeVisible();
  await expect(panel(page).getByRole("radio")).toHaveCount(0);
  await expect(panel(page).getByRole("button", { name: /Confirm/ })).toHaveCount(0);
});

test("stale and conflicting evidence are explained", async ({ page }) => {
  const stale = needsConfirmation(ITEM, {
    state: "stale", reason: "customer_confirmation_stale",
    latest_confirmation: { ...(confirmedAs(ITEM, CANDIDATES[1]).latest_confirmation as object), current: false },
  });
  const conflicting = needsConfirmation(OTHER_ITEM, { state: "blocked", reason: "conflicting_customer", evidence_status: "conflicting", candidates: [], can_confirm: false });
  await mockBackend(page, DISPATCHER, new Map([[ITEM, stale], [OTHER_ITEM, conflicting]]));

  await openItem(page, DISPATCHER, ITEM);
  await expect(panel(page).getByText("Confirmation out of date")).toBeVisible();
  await expect(panel(page).getByText(/email changed after/)).toContainText("Adjacent Beta");
  await expect(panel(page).getByRole("radio")).toHaveCount(3);

  await page.goto(`/app/inbox?id=${OTHER_ITEM}`);
  await expect(panel(page).getByRole("alert")).toContainText("names more than one customer");
  await expect(panel(page).getByRole("radio")).toHaveCount(0);
});

test.describe("phone", () => {
  test.use({ viewport: { width: 393, height: 851 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2.75 });

  test("the confirmation control fits, has touch-sized rows and confirms on tap", async ({ page }) => {
    const backend = await mockBackend(page);
    await openItem(page, DISPATCHER, ITEM);
    await panel(page).scrollIntoViewIfNeeded();

    for (const name of ["Adjacent Alpha", "Adjacent Beta"]) {
      const row = panel(page).locator("label.inbox-customer__candidate", { hasText: name });
      const box = (await row.boundingBox())!;
      expect(box.height).toBeGreaterThanOrEqual(44);
      expect(box.x + box.width).toBeLessThanOrEqual(393);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(393);

    await panel(page).locator("label.inbox-customer__candidate", { hasText: "Adjacent Beta" }).tap();
    const confirm = panel(page).getByRole("button", { name: "Confirm Adjacent Beta" });
    const box = (await confirm.boundingBox())!;
    expect(box.height).toBeGreaterThanOrEqual(44);
    expect(box.x + box.width).toBeLessThanOrEqual(393);
    await confirm.tap();
    await expect(panel(page).getByText("Customer confirmed: Adjacent Beta.")).toBeVisible();
    expect(backend.confirmRequests).toHaveLength(1);
  });
});
