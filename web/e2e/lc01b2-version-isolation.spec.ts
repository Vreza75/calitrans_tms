import { expect, test, type Page } from "@playwright/test";

// LC-01B.2: exact BIGINT ids and mandatory version contracts in the browser,
// desktop and phone, against a stateful mocked FastAPI (same pattern as
// dispatch-board.spec.ts and inbox-customer-confirmation.spec.ts). The
// server-side guarantees - stale and missing versions refused with zero
// writes, competing writers - are certified against PostgreSQL by
// tests/integration/operations_inbox/test_lc01b2_concurrency.py; this spec
// proves the browser captures the version when the operator opens or
// selects a record, sends it with exact ids, keeps a stale-request
// explanation across refresh and reload, and carries nothing between records.

const LOAD = "9007199254740993"; // 2^53 + 1 - Number() would make it ...992
const OTHER_LOAD = "9007199254740992"; // 2^53, adjacent
const ITEM = "9007199254740995";
const OTHER_ITEM = "9007199254740996";
// Row revisions above 2^53: as JavaScript numbers V1 would collapse onto 2^53.
const V1 = "9007199254740993";
const V2 = "9007199254740994";
const V3 = "9007199254740995";
const STALE = "This load was changed by someone else. Refresh it and try again.";

const DISPATCHER = {
  email: "dispatcher@calitrans.test",
  display_name: "Dispatcher",
  role: "dispatcher",
  permissions: ["load:view", "load:edit", "load:verify", "load:cancel", "dispatch:transition", "work_item:manage"],
};

type Sent = { path: string; body: Record<string, unknown> };

function conflict(message = STALE) {
  return { status: 409, json: { error: { code: "CONFLICT", message, details: { reason: "stale_version" } } } };
}

async function login(page: Page) {
  await page.route("**/api/v1/auth/login", (route) =>
    route.fulfill({ json: { token: "test-session-token", actor: DISPATCHER.email, role: DISPATCHER.role } }),
  );
  await page.route("**/api/v1/me", (route) => route.fulfill({ json: DISPATCHER }));
  await page.goto("/login");
  await page.getByLabel("Email").fill(DISPATCHER.email);
  await page.getByLabel("Password").fill("correct-password");
  await page.getByRole("button", { name: "Sign In" }).click();
  await page.waitForURL("**/app/**");
}

// --- Dispatch Board -------------------------------------------------------

function boardLoad(state: { driver: string; truck: string; version: string }) {
  return {
    id: LOAD, type: "Import", booking_number: "BKG-BIG", reference_number: "", container_number: "",
    customer: "Acme", port: "Port of LA", warehouse: "Main", status: "Ready to Dispatch",
    driver_name: state.driver, truck_assigned: state.truck, delivery_need_date: null, document_cutoff: null,
    invoice_status: "", driver_pay_status: "", updated_at: "2026-12-22T16:00:00Z", row_revision: state.version,
  };
}

async function mockBoard(page: Page) {
  const server = { driver: "Ana", truck: "T-1", version: V1 };
  const sent: Sent[] = [];
  await page.route("**/api/v1/loads/stages**", (route) =>
    route.fulfill({ json: { stages: ["Ready to Dispatch", "En Route to Pickup", "Completed"] } }));
  await page.route("**/api/v1/drivers/active", (route) =>
    route.fulfill({ json: [{ driver_name: "Joe Driver", phone: "5551234567", truck_number: "T-100" }] }));
  await page.route("**/api/v1/loads/search**", (route) =>
    route.fulfill({ json: { items: [boardLoad(server)], page: 1, page_size: 200, total_items: 1, total_pages: 1,
      sort_by: "", sort_direction: "asc" } }));
  await page.route(/\/api\/v1\/loads\/\d+\/assign-driver$/, (route) => {
    const body = route.request().postDataJSON() as Record<string, unknown>;
    sent.push({ path: new URL(route.request().url()).pathname, body });
    // Behaves like the server: the version and assignment must match.
    if (body.expected_row_revision !== server.version || body.expected_driver !== server.driver) {
      return route.fulfill(conflict());
    }
    server.driver = String(body.driver);
    server.truck = String(body.truck);
    server.version = V3;
    return route.fulfill({ json: { ok: true, reason: "", status: "Ready to Dispatch", closeout_stage: "", row_revision: server.version } });
  });
  return { server, sent };
}

// --- Load workspace ---------------------------------------------------------

function loadDetail(id: string, version: string, status = "Ready to Dispatch") {
  return {
    id, type: "Import", load_id: id, booking_number: `BKG-${id.slice(-3)}`, reference_number: "", container_number: "",
    customer: "Acme", port: "", warehouse: "", address: "", document_cutoff: null, delivery_need_date: null,
    load_date: null, lfd: null, status, driver_name: "", truck_assigned: "", chassis: "", size: "",
    billing_notes: "", dispatcher_notes: "", invoice_status: "", driver_pay_status: "", closeout_stage: "",
    steamship_line: "", vessel_name: "", terminal: "", pickup_appointment: null, delivery_appointment: null,
    empty_return_location: "", empty_return_date: null, parent_booking_key: "", container_sequence: null,
    container_total: null, created_at: null, updated_at: "2026-12-22T16:00:00Z", row_revision: version,
  };
}

const emptyPage = { items: [], page: 1, page_size: 50, total_items: 0, total_pages: 1, sort_by: "", sort_direction: "desc" };

async function mockLoads(page: Page) {
  const versions = new Map([[LOAD, V1], [OTHER_LOAD, V1]]);
  const sent: Sent[] = [];
  const detailPaths: string[] = [];
  await page.route(/\/api\/v1\/loads\/\d+\/detail$/, (route) => {
    const id = /loads\/(\d+)\//.exec(route.request().url())![1];
    detailPaths.push(new URL(route.request().url()).pathname);
    return route.fulfill({ json: loadDetail(id, versions.get(id) ?? V1) });
  });
  await page.route(/\/api\/v1\/loads\/\d+\/(documents|communications|timeline)/, (route) =>
    route.fulfill({ json: route.request().url().includes("/documents") ? [] : emptyPage }));
  await page.route(/\/api\/v1\/loads\/\d+\/verify-booking$/, (route) => {
    const id = /loads\/(\d+)\//.exec(route.request().url())![1];
    const body = route.request().postDataJSON() as Record<string, unknown>;
    sent.push({ path: new URL(route.request().url()).pathname, body });
    if (body.expected_row_revision !== versions.get(id)) return route.fulfill(conflict());
    versions.set(id, V3);
    return route.fulfill({ json: { ok: true, load_id: id, status: "Booking Verified", reason: "", row_revision: versions.get(id) } });
  });
  return { versions, sent, detailPaths };
}

// --- Inbox --------------------------------------------------------------------

function summary(id: string) {
  return {
    id, created_at: "2026-12-20T12:00:00Z", source_received_at: "2026-12-20T12:00:00Z",
    source_subject: `Booking update ${id}`, source_sender: "ops@example.test", email_direction: "inbound",
    request_type: "Booking Update", work_queue: "Booking Updates", department_lane: "Dispatch", review_status: "Open",
    confidence_score: 80, matched_load_id: null, conversation_key: `conv-${id}`, case_id: null,
    customer: `Customer ${id.slice(-1)}`, booking_number: `BKG-${id.slice(-3)}`, container_number: "",
    reference_number: "", service_flow: "Import", attachment_count: 0,
  };
}

function itemDetail(id: string, reviewStatus: string, revision: string) {
  return {
    id, source_sender: "ops@example.test", source_subject: `Booking update ${id}`,
    source_received_at: "2026-12-20T12:00:00Z", original_email_body: "Please update.",
    parsed_data: { "Booking Number": `BKG-${id.slice(-3)}` }, request_type: "Booking Update",
    matched_load_id: null, conversation_key: `conv-${id}`, review_status: reviewStatus, row_revision: revision,
    confidence_score: 80,
    attachments: { current: [], prior: [] }, communication_summary: { message_count: 1, last_message_at: null },
    order_draft: { exists: false }, allowed_actions: ["close_work_item", "link_to_load", "update_existing_load"],
  };
}

const nextRevision = (v: string) => String(BigInt(v) + BigInt(1)); // exact: never through Number

const staleItem = () => ({ status: 409, json: { error: { code: "CONFLICT",
  message: "This work item changed since it was opened.", details: { reason: "stale_version", record: "work_item" } } } });
const staleLoad = () => ({ status: 409, json: { error: { code: "CONFLICT",
  message: "This load changed since it was selected.", details: { reason: "stale_version", record: "load" } } } });

// Behaves like the server (LC-01B.2-R2-CLOSURE, R2-P3-01): link and
// update-load check the work item's revision first, then the target load's
// against `loadVersions` (EI-1A order); close checks the work item. Every
// accepted write bumps the work item; update-load bumps the load only when
// it writes a field (`update.skipAll` models fill-blank-only skipping every
// field). Responses carry the revisions the write left, like the API.
async function mockInbox(page: Page, loadVersions: Map<string, string>) {
  const update = { skipAll: false };
  const reviewStatus = new Map([[ITEM, "Open"], [OTHER_ITEM, "Open"]]);
  const itemRevision = new Map([[ITEM, "7"], [OTHER_ITEM, "3"]]);
  const bump = (id: string) => itemRevision.set(id, String(Number(itemRevision.get(id)) + 1));
  const sent: Sent[] = [];
  await page.route("**/api/v1/work-items/counts**", (route) => route.fulfill({ json: { counts: [] } }));
  await page.route("**/api/v1/work-items?**", (route) => route.fulfill({ json: {
    items: [summary(ITEM), summary(OTHER_ITEM)], page: 1, page_size: 25, total_items: 2, total_pages: 1,
    sort: { sort_by: "received_at", sort_direction: "desc" }, filters: {} } }));
  await page.route(/\/api\/v1\/work-items\/\d+\/conversation/, (route) =>
    route.fulfill({ json: { conversation_key: "c", messages: [], total_messages: 0 } }));
  await page.route(/\/api\/v1\/work-items\/\d+\/attachments$/, (route) => route.fulfill({ json: { current: [], prior: [] } }));
  await page.route(/\/api\/v1\/work-items\/\d+\/customer-confirmation/, (route) =>
    route.fulfill({ json: { work_item_id: "0", applicable: false, state: "not_applicable", candidates: [] } }));
  await page.route(/\/api\/v1\/work-items\/\d+\/(link-load|update-load|close)$/, (route) => {
    const [, id, action] = /work-items\/(\d+)\/(link-load|update-load|close)$/.exec(new URL(route.request().url()).pathname)!;
    const body = route.request().postDataJSON() as Record<string, unknown>;
    sent.push({ path: new URL(route.request().url()).pathname, body });
    if (body.expected_row_revision !== itemRevision.get(id)) return route.fulfill(staleItem());
    if (action === "close") {
      reviewStatus.set(id, "Closed");
      bump(id);
      return route.fulfill({ json: { ok: true, work_item_id: id, detail: "Closed",
        work_item_row_revision: itemRevision.get(id), load_row_revision: null } });
    }
    const loadId = String(body.load_id);
    if (body.expected_load_row_revision !== loadVersions.get(loadId)) return route.fulfill(staleLoad());
    bump(id);
    if (action === "link-load") {
      return route.fulfill({ json: { ok: true, work_item_id: id, detail: `Linked to load ${loadId}`,
        work_item_row_revision: itemRevision.get(id), load_row_revision: loadVersions.get(loadId) } });
    }
    if (!update.skipAll) loadVersions.set(loadId, nextRevision(loadVersions.get(loadId)!));
    return route.fulfill({ json: { ok: true, load_id: loadId,
      updated_fields: update.skipAll ? [] : ["Booking Number"], skipped_fields: update.skipAll ? ["Booking Number"] : [],
      work_item_row_revision: itemRevision.get(id), load_row_revision: loadVersions.get(loadId) } });
  });
  await page.route(/\/api\/v1\/work-items\/\d+$/, (route) => {
    const id = /work-items\/(\d+)$/.exec(new URL(route.request().url()).pathname)![1];
    return route.fulfill({ json: itemDetail(id, reviewStatus.get(id) ?? "Open", itemRevision.get(id) ?? "1") });
  });
  return { reviewStatus, itemRevision, bump, sent, update };
}

// --- The scenarios, on desktop and phone ------------------------------------

function scenarios() {
  test("Dispatch: the assignment seen at open is sent; a stale refusal is explained across reload; the retry uses the refreshed load", async ({ page }) => {
    const board = await mockBoard(page);
    await login(page);
    await page.goto("/app/dispatch");

    await page.getByRole("button", { name: "Assign" }).click();
    // Someone else assigns the load while this dialog is open.
    board.server.driver = "Someone Else";
    board.server.truck = "T-999";
    board.server.version = V2;
    await page.getByRole("combobox", { name: "Driver" }).selectOption("Joe Driver");
    await page.getByRole("button", { name: "Assign", exact: true }).click();

    await expect(page.getByTestId("conflict-notice")).toContainText(STALE);
    expect(board.sent[0]).toEqual({
      path: `/api/v1/loads/${LOAD}/assign-driver`,
      body: { driver: "Joe Driver", truck: "T-100", expected_driver: "Ana", expected_truck: "T-1", expected_row_revision: V1 },
    });
    await expect(page.getByText("Driver: Someone Else")).toBeVisible(); // refreshed

    await page.reload();
    await expect(page.getByTestId("conflict-notice")).toContainText(STALE); // survives the reload

    await page.getByRole("button", { name: "Assign" }).click();
    await page.getByRole("combobox", { name: "Driver" }).selectOption("Joe Driver");
    await page.getByRole("button", { name: "Assign", exact: true }).click();
    await expect(page.getByText("Driver: Joe Driver")).toBeVisible();
    expect(board.sent[1].body).toMatchObject({ expected_driver: "Someone Else", expected_truck: "T-999", expected_row_revision: V2 });
    await expect(page.getByTestId("conflict-notice")).toHaveCount(0); // cleared by the successful action
  });

  test("Load workspace: exact id in the URL and requests; the version opened is sent; nothing carries to the adjacent load", async ({ page }) => {
    const loads = await mockLoads(page);
    await login(page);
    await page.goto(`/app/loads/${LOAD}`);
    await expect(page.getByRole("heading", { name: `Load BKG-${LOAD.slice(-3)}` })).toBeVisible();
    expect(loads.detailPaths).toContain(`/api/v1/loads/${LOAD}/detail`);
    expect(loads.detailPaths).not.toContain(`/api/v1/loads/${OTHER_LOAD}/detail`);

    // Another writer changes the load after it was opened.
    loads.versions.set(LOAD, V2);
    await page.getByLabel("Note (optional)").fill("checked");
    await page.getByRole("button", { name: "Mark Booking Verified" }).click();
    await expect(page.getByTestId("conflict-notice")).toContainText(STALE);
    expect(loads.sent[0]).toEqual({ path: `/api/v1/loads/${LOAD}/verify-booking`, body: { note: "checked", expected_row_revision: V1 } });

    await page.reload();
    await expect(page.getByTestId("conflict-notice")).toContainText(STALE);

    // The adjacent load (the same JavaScript number) shows none of it.
    await page.goto(`/app/loads/${OTHER_LOAD}`);
    await expect(page.getByRole("heading", { name: `Load BKG-${OTHER_LOAD.slice(-3)}` })).toBeVisible();
    await expect(page.getByTestId("conflict-notice")).toHaveCount(0);
    await expect(page.getByLabel("Note (optional)")).toHaveValue("");

    // Back on the first load, the retry is checked against the refreshed version.
    await page.goto(`/app/loads/${LOAD}`);
    await page.getByRole("button", { name: "Mark Booking Verified" }).click();
    await expect.poll(() => loads.sent.length).toBe(2);
    expect(loads.sent[1].body).toEqual({ note: "", expected_row_revision: V2 });
    await expect(page.getByTestId("conflict-notice")).toHaveCount(0);
  });

  test("Inbox: link sends the work item's revision and the exact target's at selection; a stale target is refused and the informed retry succeeds; own writes re-pin; close is checked; nothing carries to another item", async ({ page }) => {
    const loads = await mockLoads(page);
    const inbox = await mockInbox(page, loads.versions);
    await login(page);
    await page.goto(`/app/inbox?id=${ITEM}`);

    await page.getByLabel("Load ID to link").fill(LOAD);
    await expect(page.getByTestId("link-target")).toContainText(`Load #${LOAD}`);
    loads.versions.set(LOAD, V2); // changed after selection, before Link
    await page.getByRole("button", { name: "Link" }).click();
    await expect.poll(() => inbox.sent.length).toBe(1);
    expect(inbox.sent[0]).toEqual({
      path: `/api/v1/work-items/${ITEM}/link-load`,
      body: { load_id: LOAD, expected_row_revision: "7", expected_load_row_revision: V1 },
    });
    // Stale target: refused, explained; the target re-pins to the refreshed
    // load and the work item keeps the revision the operator opened.
    await expect(page.getByTestId("conflict-notice")).toContainText("changed since it was selected");
    await expect(page.getByRole("button", { name: "Link" })).toBeEnabled();
    await page.getByRole("button", { name: "Link" }).click();
    await expect.poll(() => inbox.sent.length).toBe(2);
    expect(inbox.sent[1].body).toEqual({ load_id: LOAD, expected_row_revision: "7", expected_load_row_revision: V2 });
    await expect(page.getByTestId("conflict-notice")).toHaveCount(0);

    // The operator's own link bumped the item to "8"; the panel adopts the
    // returned revision (no conflict). Then someone else changes the item
    // ("9") before Close.
    await expect(page.getByRole("button", { name: "Close", exact: true })).toBeEnabled();
    inbox.bump(ITEM);
    await page.getByRole("button", { name: "Close", exact: true }).click();
    await expect(page.getByTestId("conflict-notice")).toContainText("changed since it was opened");
    expect(inbox.sent[2]).toEqual({ path: `/api/v1/work-items/${ITEM}/close`, body: { reason: "", expected_row_revision: "8" } });

    // Selecting another item starts clean: no typed target, no notice.
    await page.getByRole("button", { name: new RegExp(`Booking update ${OTHER_ITEM}`) }).click();
    await expect(page).toHaveURL(new RegExp(`id=${OTHER_ITEM}`));
    await expect(page.getByRole("heading", { name: `Booking update ${OTHER_ITEM}` })).toBeVisible();
    await expect(page.getByLabel("Load ID to link")).toHaveValue("");
    await expect(page.getByTestId("conflict-notice")).toHaveCount(0);

    // Returning to the first item still explains its refused close.
    await page.goto(`/app/inbox?id=${ITEM}`);
    await expect(page.getByTestId("conflict-notice")).toContainText("changed since it was opened");
  });

  test("Inbox: a stale work item is refused on link and the informed retry succeeds with the refreshed item and the same target", async ({ page }) => {
    const loads = await mockLoads(page);
    const inbox = await mockInbox(page, loads.versions);
    await login(page);
    await page.goto(`/app/inbox?id=${ITEM}`);
    await page.getByLabel("Load ID to link").fill(LOAD);
    await expect(page.getByTestId("link-target")).toContainText(`Load #${LOAD}`);
    inbox.bump(ITEM); // someone else changed the work item ("8")
    await page.getByRole("button", { name: "Link" }).click();
    await expect(page.getByTestId("conflict-notice")).toContainText("changed since it was opened");
    expect(inbox.sent[0].body).toEqual({ load_id: LOAD, expected_row_revision: "7", expected_load_row_revision: V1 });
    await expect(page.getByRole("button", { name: "Link" })).toBeEnabled();
    await page.getByRole("button", { name: "Link" }).click();
    await expect.poll(() => inbox.sent.length).toBe(2);
    expect(inbox.sent[1].body).toEqual({ load_id: LOAD, expected_row_revision: "8", expected_load_row_revision: V1 });
    await expect(page.getByTestId("conflict-notice")).toHaveCount(0);
  });

  test("Inbox: Update Load stays usable after an all-fields-skipped update and after an ordinary update", async ({ page }) => {
    const loads = await mockLoads(page);
    const inbox = await mockInbox(page, loads.versions);
    await login(page);
    await page.goto(`/app/inbox?id=${ITEM}`);
    await page.getByLabel("Load ID to update").fill(LOAD);
    await expect(page.getByTestId("update-target")).toContainText(`Load #${LOAD}`);
    const updateButton = page.getByRole("button", { name: "Update Load" });

    // 1. Every field skipped: the item advances ("8"), the load does not (V1).
    inbox.update.skipAll = true;
    await updateButton.click();
    await expect.poll(() => inbox.sent.length).toBe(1);
    expect(inbox.sent[0].body).toMatchObject({ load_id: LOAD, expected_row_revision: "7", expected_load_row_revision: V1 });
    await expect(updateButton).toBeEnabled();

    // 2. An ordinary update from there: both advance (item "9", load V2).
    inbox.update.skipAll = false;
    await updateButton.click();
    await expect.poll(() => inbox.sent.length).toBe(2);
    expect(inbox.sent[1].body).toMatchObject({ expected_row_revision: "8", expected_load_row_revision: V1 });
    await expect(updateButton).toBeEnabled();

    // 3. And again, with what that update returned.
    await updateButton.click();
    await expect.poll(() => inbox.sent.length).toBe(3);
    expect(inbox.sent[2].body).toMatchObject({ expected_row_revision: "9", expected_load_row_revision: V2 });
    await expect(page.getByTestId("conflict-notice")).toHaveCount(0);
    await expect(updateButton).toBeEnabled();
  });
}

test.describe("desktop", () => {
  test.use({ viewport: { width: 1280, height: 900 } });
  scenarios();
});

test.describe("phone", () => {
  test.use({ viewport: { width: 393, height: 851 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2.75 });
  scenarios();
});
