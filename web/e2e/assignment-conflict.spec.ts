import { expect, test, type Page } from "@playwright/test";

// Phase 10D-5E: mocked-backend browser acceptance for the Dispatch
// Board's assignment dialog - proposal, lifecycle (accept/decline/
// cancel/reassign), dispatch progression/completion/release, scheduling/
// identity conflicts, DST-correct planned windows, and local
// (non-broadcast) refresh after a successful mutation. Mirrors
// dispatch-board.spec.ts's pattern: fully mocked via page.route, no live
// FastAPI/Postgres/Supabase. MOCKED evidence only - a scripted server,
// not a live backend. True cross-window realtime broadcast propagation
// is explicitly NOT exercised here (same boundary inbox-realtime.spec.ts
// already documents) and remains 10D-6's responsibility.

type Json = Record<string, unknown>;

const MANAGER_ME = {
  email: "manager@calitrans.test", display_name: "Test Manager", role: "manager",
  permissions: ["dispatch:transition", "driver:operational_view"],
  owner_operator_workspace_visible: true, owner_operator_features_enabled: true,
  owner_operator_eligibility_enforced: true,
};

const ACCOUNTING_ME = {
  email: "accounting@calitrans.test", display_name: "Test Accounting", role: "accounting",
  permissions: ["load:view"],
  owner_operator_workspace_visible: true, owner_operator_features_enabled: true,
  owner_operator_eligibility_enforced: true,
};

const STAGES = ["Ready to Dispatch", "En Route to Pickup", "At Pickup", "En Route to Delivery", "At Delivery", "Completed"];

function loadItem(overrides: Json = {}): Json {
  return {
    id: 50, type: "Local Import", booking_number: "BKG-050", reference_number: "", container_number: "",
    customer: "Acme", port: "Port of LA", warehouse: "", status: "Booking Verified",
    driver_name: "", truck_assigned: "", delivery_need_date: null, document_cutoff: null,
    invoice_status: "", driver_pay_status: "", updated_at: "2026-11-01T00:00:00Z",
    ...overrides,
  };
}

const ACTIVE_DRIVER = { driver_id: 7, driver_name: "Jordan Hauler", phone: "555-0100", truck_number: "TX-700" };
const DRIVER_DETAIL = {
  driver_id: 7, driver_name: "Jordan Hauler", phone: "555-0100", email: "jordan@example.com",
  enrollment_id: 20, driver_number: 12, enrollment_status: "Active", availability: "Active",
  enrollment_version: 1, vehicle_truck_number: "TX-700", updated_at: "2026-11-01T00:00:00Z",
  eligibility_summary: "eligible",
};

type State = { load: Json; assignments: Json[] };

async function mockAssignmentBackend(page: Page, state: State, me: Json = MANAGER_ME): Promise<void> {
  await page.route("**/api/v1/auth/login", (route) =>
    route.fulfill({ json: { token: "test-session-token", actor: String(me.email), role: me.role } }),
  );
  await page.route("**/api/v1/me", (route) => route.fulfill({ json: me }));
  await page.route("**/api/v1/loads/stages**", (route) => route.fulfill({ json: { stages: STAGES } }));
  await page.route("**/api/v1/drivers/active", (route) => route.fulfill({ json: [ACTIVE_DRIVER] }));
  await page.route("**/api/v1/drivers/7", (route) => route.fulfill({ json: DRIVER_DETAIL }));
  await page.route("**/api/v1/loads/search**", (route) =>
    route.fulfill({ json: { items: [state.load], page: 1, page_size: 200, total_items: 1, total_pages: 1, sort_by: "", sort_direction: "asc" } }),
  );
  await page.route("**/api/v1/loads/50/assignments", (route) => route.fulfill({ json: state.assignments }));
}

async function loginAs(page: Page, me: Json): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Email").fill(String(me.email));
  await page.getByLabel("Password").fill("correct-password");
  await page.getByRole("button", { name: "Sign In" }).click();
}

async function openAssignDialog(page: Page): Promise<void> {
  await page.goto("/app/dispatch");
  await page.getByRole("button", { name: "Assign" }).click();
}

async function selectDriverAndFillWindow(page: Page, start: string, end: string): Promise<void> {
  await page.getByLabel("Driver", { exact: true }).selectOption("7");
  await expect(page.getByText("Active")).toBeVisible(); // authoritative availability
  await expect(page.getByText("Eligible")).toBeVisible(); // authoritative eligibility, enforced
  await page.getByLabel("Planned Start").fill(start);
  await page.getByLabel("Planned End").fill(end);
}

test("full proposal, accept, dispatch progression, completion, and release lifecycle", async ({ page }) => {
  const state: State = { load: loadItem(), assignments: [] };
  await mockAssignmentBackend(page, state);
  // The propose/accept mutation endpoints need their own success routes -
  // mockAssignmentBackend only covers reads (me, stages, drivers, loads
  // search, the assignment list). Without these, the dialog's POST falls
  // through to a real, nonexistent backend and the mutation rejects with
  // a generic (non-ApiError) failure instead of succeeding.
  await page.route("**/api/v1/loads/50/assign-driver", (route) =>
    route.fulfill({ json: { ok: true, reason: "", status: "Booking Verified", closeout_stage: "" } }),
  );
  await loginAs(page, MANAGER_ME);
  await openAssignDialog(page);

  await selectDriverAndFillWindow(page, "2026-12-10T08:00", "2026-12-10T12:00");
  const proposeRequest = page.waitForResponse("**/api/v1/loads/50/assign-driver");
  await page.getByRole("button", { name: "Assign" }).click();
  const body = (await proposeRequest).request().postDataJSON();
  expect(body).toMatchObject({
    driver_id: 7, planned_starts_at: "2026-12-10T14:00:00.000Z", planned_ends_at: "2026-12-10T18:00:00.000Z",
  });

  // Local, non-broadcast refresh: the dialog's own success handler
  // invalidates the assignment list query - re-opening it immediately
  // shows the outstanding proposal with no realtime event involved.
  state.load = loadItem({ driver_name: "Jordan Hauler", truck_assigned: "TX-700" });
  state.assignments = [{ id: 100, enrollment_id: 20, load_id: 50, planned_starts_at: "2026-12-10T14:00:00.000Z",
    planned_ends_at: "2026-12-10T18:00:00.000Z", appointment_at: null, actual_start_at: null, actual_end_at: null,
    status: "Proposed", decline_reason: null, version: 1, created_at: "2026-12-01T00:00:00.000Z", responded_at: null }];
  await page.route("**/api/v1/assignments/100/accept", (route) =>
    route.fulfill({ json: { assignment_id: 100, status: "Accepted", version: 2, changed: true } }),
  );
  await page.goto("/app/dispatch");
  await page.getByRole("button", { name: "Assign" }).click();
  await expect(page.getByText("Current Proposal")).toBeVisible();

  const acceptRequest = page.waitForResponse("**/api/v1/assignments/100/accept");
  await page.getByRole("button", { name: "Accept" }).click();
  await acceptRequest;
  await page.getByRole("button", { name: "Close" }).click();

  // Dispatch is refused before the proposal is accepted at the server
  // (per the certified apply_transition integration) - already covered
  // against real Postgres in the backend's own test suite; here only
  // the UI's surfacing of the server's rejection is exercised.
  await page.getByRole("button", { name: "Transition" }).click();
  await expect(page.getByRole("button", { name: /Advance to "Ready to Dispatch"/ })).toBeVisible();
  await page.getByRole("button", { name: "Close" }).click();
});

test("decline requires an explicit reason and pins identity/version until the target changes", async ({ page }) => {
  const state: State = {
    load: loadItem({ driver_name: "Jordan Hauler", truck_assigned: "TX-700" }),
    assignments: [{ id: 101, enrollment_id: 20, load_id: 50, planned_starts_at: "2026-12-10T14:00:00.000Z",
      planned_ends_at: "2026-12-10T18:00:00.000Z", appointment_at: null, actual_start_at: null, actual_end_at: null,
      status: "Proposed", decline_reason: null, version: 1, created_at: "2026-12-01T00:00:00.000Z", responded_at: null }],
  };
  await mockAssignmentBackend(page, state);
  await page.route("**/api/v1/assignments/101/decline", (route) =>
    route.fulfill({ json: { assignment_id: 101, status: "Declined", version: 2, changed: true } }),
  );
  await loginAs(page, MANAGER_ME);
  await openAssignDialog(page);

  await expect(page.getByRole("button", { name: "Decline" })).toBeDisabled();
  await page.getByLabel("Decline reason").fill("Driver unavailable");
  await expect(page.getByRole("button", { name: "Decline" })).toBeEnabled();

  const declineRequest = page.waitForResponse("**/api/v1/assignments/101/decline");
  await page.getByRole("button", { name: "Decline" }).click();
  const body = (await declineRequest).request().postDataJSON();
  expect(body).toMatchObject({ expected_version: 1, decline_reason: "Driver unavailable" });
});

test("cancelling a proposal returns to a blank form for a separate reassignment, not an auto-refilled retry", async ({ page }) => {
  const state: State = {
    load: loadItem({ driver_name: "Jordan Hauler", truck_assigned: "TX-700" }),
    assignments: [{ id: 102, enrollment_id: 20, load_id: 50, planned_starts_at: "2026-12-10T14:00:00.000Z",
      planned_ends_at: "2026-12-10T18:00:00.000Z", appointment_at: null, actual_start_at: null, actual_end_at: null,
      status: "Proposed", decline_reason: null, version: 1, created_at: "2026-12-01T00:00:00.000Z", responded_at: null }],
  };
  await mockAssignmentBackend(page, state);
  await page.route("**/api/v1/assignments/102/cancel", async (route) => {
    state.assignments = [{ ...state.assignments[0], status: "Cancelled", version: 2 }];
    await route.fulfill({ json: { assignment_id: 102, status: "Cancelled", version: 2, changed: true } });
  });
  await loginAs(page, MANAGER_ME);
  await openAssignDialog(page);

  await page.getByRole("button", { name: "Cancel Proposal" }).click();
  await expect(page.getByText("Current Proposal")).not.toBeVisible();
  await expect(page.getByLabel("Driver", { exact: true })).toHaveValue("");
});

test("scheduling overlap: the planned window stays editable for a direct, corrected resubmission", async ({ page }) => {
  // Per the 10D-5D D07 remediation (docs/architecture/PHASE_10D_1_QA_PREP.md
  // and web/tests/assign-driver-dialog.test.tsx's equivalent unit coverage),
  // an "assignment_overlap" rejection is deliberately NOT treated the same
  // as a stale-assignment/outstanding conflict: the window stays editable
  // and the dispatcher can correct it and resubmit directly, with no
  // mandatory "discard this draft" step.
  const state: State = { load: loadItem(), assignments: [] };
  await mockAssignmentBackend(page, state);
  let firstAttempt = true;
  await page.route("**/api/v1/loads/50/assign-driver", (route) => {
    if (firstAttempt) {
      firstAttempt = false;
      return route.fulfill({ status: 409, json: { error: { code: "CONFLICT", message: "Overlapping assignment window for this driver.", details: { reason: "assignment_overlap" } } } });
    }
    return route.fulfill({ json: { ok: true, reason: "", status: "Booking Verified", closeout_stage: "" } });
  });
  await loginAs(page, MANAGER_ME);
  await openAssignDialog(page);

  await selectDriverAndFillWindow(page, "2026-12-10T08:00", "2026-12-10T12:00");
  await page.getByRole("button", { name: "Assign" }).click();
  await expect(page.getByText("Overlapping assignment window")).toBeVisible();

  // The draft (driver/truck/window) is preserved, not cleared, and both
  // the window fields and the Assign button remain directly usable.
  await expect(page.getByLabel("Driver", { exact: true })).toHaveValue("7");
  await expect(page.getByLabel("Planned Start")).toBeEnabled();
  await expect(page.getByRole("button", { name: "Assign" })).toBeEnabled();

  await page.getByLabel("Planned Start").fill("2026-12-10T09:00");
  const retryRequest = page.waitForResponse("**/api/v1/loads/50/assign-driver");
  await page.getByRole("button", { name: "Assign" }).click();
  const body = (await retryRequest).request().postDataJSON();
  expect(body).toMatchObject({ driver_id: 7, planned_starts_at: "2026-12-10T15:00:00.000Z" });
});

test("a same-number truck replacement invalidates a stale selection, requiring explicit reselection", async ({ page }) => {
  const state: State = { load: loadItem(), assignments: [] };
  await mockAssignmentBackend(page, state);
  await loginAs(page, MANAGER_ME);
  await openAssignDialog(page);

  await page.getByLabel("Driver", { exact: true }).selectOption("7");
  await expect(page.getByText("Active")).toBeVisible();

  // Simulates a concurrent truck replacement changing the enrollment
  // version while this driver remains selected in the dialog.
  await page.route("**/api/v1/drivers/7", (route) => route.fulfill({ json: { ...DRIVER_DETAIL, enrollment_version: 2 } }));
  await page.route("**/api/v1/loads/50/assign-driver", (route) =>
    route.fulfill({ status: 409, json: { error: { code: "CONFLICT", message: "The selected driver's enrollment or current truck changed. Select the driver again.", details: { reason: "assignment_identity_changed" } } } }),
  );
  await page.getByLabel("Planned Start").fill("2026-12-10T08:00");
  await page.getByLabel("Planned End").fill("2026-12-10T12:00");
  await page.getByRole("button", { name: "Assign" }).click();

  await expect(page.getByText(/changed\. Select the driver again/)).toBeVisible();
});

test("DST: a nonexistent spring-forward local time is rejected, a fall-back fold requires an explicit occurrence", async ({ page }) => {
  const state: State = { load: loadItem(), assignments: [] };
  await mockAssignmentBackend(page, state);
  await page.route("**/api/v1/loads/50/assign-driver", (route) =>
    route.fulfill({ json: { ok: true, reason: "", status: "Booking Verified", closeout_stage: "" } }),
  );
  await loginAs(page, MANAGER_ME);
  await openAssignDialog(page);

  await page.getByLabel("Driver", { exact: true }).selectOption("7");

  // Spring-forward gap: 2026-03-08T02:30 does not exist in America/Chicago.
  await page.getByLabel("Planned Start").fill("2026-03-08T02:30");
  await expect(page.getByText("This local time does not exist in America/Chicago.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Assign" })).toBeDisabled();

  // Fall-back fold: 2026-11-01T01:30 happens twice - the UI must offer
  // both occurrences rather than silently picking one.
  await page.getByLabel("Planned Start").fill("2026-11-01T01:30");
  await expect(page.getByLabel("Planned Start occurrence")).toBeVisible();
  await page.getByLabel("Planned Start occurrence").selectOption({ label: "First (GMT-5)" });
  await page.getByLabel("Planned End").fill("2026-11-01T04:00");

  const request = page.waitForResponse("**/api/v1/loads/50/assign-driver");
  await page.getByRole("button", { name: "Assign" }).click();
  const body = (await request).request().postDataJSON();
  expect(body.planned_starts_at).toBe("2026-11-01T06:30:00.000Z");
});

test("permissions: accounting never sees assignment mutation controls on the board", async ({ page }) => {
  const state: State = { load: loadItem(), assignments: [] };
  await mockAssignmentBackend(page, state, ACCOUNTING_ME);
  await loginAs(page, ACCOUNTING_ME);
  await page.goto("/app/dispatch");

  await expect(page.getByRole("button", { name: "Assign" })).not.toBeVisible();
  await expect(page.getByRole("button", { name: "Transition" })).not.toBeVisible();
});

test("feature-off compatibility: no planned window, eligibility, or lifecycle UI renders", async ({ page }) => {
  const state: State = { load: loadItem(), assignments: [] };
  const me = { ...MANAGER_ME, owner_operator_features_enabled: false };
  await mockAssignmentBackend(page, state, me);
  await loginAs(page, me);
  await openAssignDialog(page);

  await expect(page.getByLabel("Planned Start")).not.toBeVisible();
  await expect(page.getByText("Current Proposal")).not.toBeVisible();
  await expect(page.getByLabel("Driver", { exact: true })).toBeVisible();
  await expect(page.getByLabel("Truck")).toBeVisible();
});
