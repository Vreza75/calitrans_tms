import { expect, test, type Page } from "@playwright/test";

// Phase 10D-5E: mocked-backend browser acceptance for the owner-operator
// workspace (roster, driver/enrollment/vehicle management, compliance
// lifecycle, permissions, session isolation, feature flags, maintenance,
// navigation). Mirrors dispatch-board.spec.ts's pattern exactly: the
// FastAPI backend is fully mocked via page.route, no live Postgres/
// Supabase - this suite runs identically in CI as it does locally. This
// is MOCKED evidence only - it proves the UI drives the certified
// application/{drivers,enrollments,compliance}.py commands correctly
// against a scripted server, not that a live backend/Postgres/Supabase
// chain behaves correctly end to end. Live cross-process/cross-window
// certification is 10D-6's responsibility (see inbox-realtime.spec.ts's
// own documented boundary for the precedent this suite follows).

type Me = Record<string, unknown>;

function baseMe(overrides: Me = {}): Me {
  return {
    email: "manager@calitrans.test", display_name: "Test Manager", role: "manager",
    permissions: [
      "driver:operational_view", "driver:operational_edit", "driver_enrollment:manage",
      "driver_compliance:view_summary", "driver_compliance:view_sensitive", "driver_compliance:verify",
      "master_data:edit", "dispatch:transition",
    ],
    owner_operator_workspace_visible: true, owner_operator_features_enabled: true,
    owner_operator_eligibility_enforced: false,
    ...overrides,
  };
}

const DISPATCHER_ME = baseMe({
  email: "dispatcher@calitrans.test", display_name: "Test Dispatcher", role: "dispatcher",
  permissions: ["driver:operational_view", "driver:operational_edit", "driver_compliance:view_summary", "dispatch:transition"],
});

function driverOperational(overrides: Me = {}): Me {
  return {
    driver_id: 7, driver_name: "Jordan Hauler", phone: "555-0100", email: "jordan@example.com",
    enrollment_id: 20, driver_number: 12, enrollment_status: "Active", availability: "Active",
    enrollment_version: 1, vehicle_truck_number: "TX-700", updated_at: "2026-11-01T00:00:00Z",
    eligibility_summary: "eligible",
    ...overrides,
  };
}

function driverSensitive(overrides: Me = {}): Me {
  return {
    ...driverOperational(),
    carrier_id: null, driver_license: "D5551234", dob: "1985-01-01", dashcam_number: null,
    connector_type: null, motive_id: null, vehicle_vin: "1HGCM82633A004352", vehicle_license_plate: "ABC-700",
    vehicle_truck_year: 2021, vehicle_truck_make: "Freightliner", vehicle_truck_weight: 33000,
    vehicle_truck_value: 90000, vehicle_registration_number: "REG-700", vehicle_registration_expires_on: "2027-06-01",
    vehicle_last_inspection_on: "2026-06-01", vehicle_inspection_result: "Pass", vehicle_suitability_status: "Verified",
    ...overrides,
  };
}

const ITEM_TYPES = [
  { item_type: "CDL", display_name: "CDL", is_mandatory_for_dispatch: true, description: null },
  { item_type: "TWIC", display_name: "TWIC", is_mandatory_for_dispatch: false, description: null },
];

type BackendState = {
  me: Me;
  roster: Me[];
  detail: Me;
  enrollments: Me[];
  vehicleHistory: Me[];
  compliance: Me[];
  complianceHistory: Me[];
  alerts: Me[];
};

function defaultState(): BackendState {
  return {
    me: baseMe(),
    roster: [driverSensitive()],
    detail: driverSensitive(),
    enrollments: [{ id: 20, driver_id: 7, driver_number: 12, started_at: "2026-01-01", started_at_unknown: false,
      ended_at: null, ended_at_unknown: false, status: "Active", availability: "Active", version: 1 }],
    vehicleHistory: [{ id: 30, enrollment_id: 20, truck_number: "TX-700", vin: "1HGCM82633A004352",
      license_plate: "ABC-700", truck_year: 2021, truck_make: "Freightliner", truck_weight: 33000, truck_value: 90000,
      registration_number: "REG-700", registration_expires_on: "2027-06-01", last_inspection_on: "2026-06-01",
      inspection_result: "Pass", suitability_status: "Verified", ended_at: null, ended_at_unknown: false, version: 1 }],
    compliance: [],
    complianceHistory: [],
    alerts: [],
  };
}

async function mockOwnerOperatorBackend(page: Page, state: BackendState): Promise<void> {
  await page.route("**/api/v1/auth/login", (route) =>
    route.fulfill({ json: { token: "test-session-token", actor: String(state.me.email), role: state.me.role } }),
  );
  await page.route("**/api/v1/me", (route) => route.fulfill({ json: state.me }));
  await page.route("**/api/v1/drivers/active", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/v1/drivers?**", (route) => route.fulfill({ json: state.roster }));
  await page.route("**/api/v1/drivers/7", (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    return route.fulfill({ json: state.detail });
  });
  await page.route("**/api/v1/drivers", (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    return route.fulfill({ json: { driver_id: 7, enrollment_id: 20, driver_number: 12, vehicle_history_id: 30 } });
  });
  await page.route("**/api/v1/drivers/7/profile", (route) => route.fulfill({ json: { ok: true } }));
  await page.route("**/api/v1/drivers/7/contact", (route) => route.fulfill({ json: { ok: true } }));
  await page.route("**/api/v1/drivers/7/enrollments", (route) => {
    if (route.request().method() === "POST") {
      return route.fulfill({ json: { enrollment_id: 21, driver_number: 12 } });
    }
    return route.fulfill({ json: state.enrollments });
  });
  await page.route("**/api/v1/enrollments/20/end", (route) => route.fulfill({ json: { ok: true } }));
  await page.route("**/api/v1/enrollments/20/availability", (route) => route.fulfill({ json: { ok: true } }));
  await page.route("**/api/v1/enrollments/20/replace-truck", (route) =>
    route.fulfill({ json: { new_vehicle_history_id: 31, ended_vehicle_history_id: 30, new_enrollment_version: 2 } }),
  );
  await page.route("**/api/v1/enrollments/20/vehicle-history", (route) => route.fulfill({ json: state.vehicleHistory }));
  await page.route("**/api/v1/compliance/item-types", (route) => route.fulfill({ json: ITEM_TYPES }));
  await page.route("**/api/v1/drivers/7/compliance", (route) => {
    if (route.request().method() === "POST") return route.fulfill({ json: { item_id: 40, supersedes_item_id: null } });
    return route.fulfill({ json: state.compliance });
  });
  await page.route("**/api/v1/drivers/7/compliance/history", (route) => route.fulfill({ json: state.complianceHistory }));
  await page.route("**/api/v1/drivers/7/compliance/alerts", (route) => route.fulfill({ json: state.alerts }));
  await page.route("**/api/v1/compliance/40/verify", (route) => route.fulfill({ json: { item_id: 40, new_version: 2 } }));
  await page.route("**/api/v1/vehicle-history/30/suitability", (route) =>
    route.fulfill({ json: { vehicle_history_id: 30, new_version: 2 } }),
  );
  await page.route("**/api/v1/drivers/7/eligibility", (route) =>
    route.fulfill({ json: { eligible: true, blocking_item_types: [], decision: "ELIGIBLE", blocking_reasons: [] } }),
  );
}

async function loginAs(page: Page, me: Me): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Email").fill(String(me.email));
  await page.getByLabel("Password").fill("correct-password");
  await page.getByRole("button", { name: "Sign In" }).click();
}

test("driver onboarding: create a driver with its first enrollment", async ({ page }) => {
  const state = defaultState();
  state.roster = [];
  await mockOwnerOperatorBackend(page, state);
  await loginAs(page, state.me);

  await page.goto("/app/drivers");
  await expect(page.getByRole("heading", { name: "Drivers" })).toBeVisible();
  await page.getByRole("link", { name: "Add Driver" }).click();

  await page.getByLabel("Driver Name").fill("New Owner Operator");
  await page.getByLabel("Start date unknown").check();
  const createResponse = page.waitForResponse("**/api/v1/drivers");
  await page.getByRole("button", { name: "Create Driver" }).click();
  const body = (await createResponse).request().postDataJSON();
  expect(body).toMatchObject({ driver_name: "New Owner Operator", enrollment_started_at: null, enrollment_started_at_unknown: true });
});

test("driver roster to detail: enrollment, vehicle, and compliance tabs are reachable", async ({ page }) => {
  const state = defaultState();
  await mockOwnerOperatorBackend(page, state);
  await loginAs(page, state.me);

  await page.goto("/app/drivers");
  await page.getByRole("link", { name: "Jordan Hauler" }).click();
  // Investigated (not an arbitrary timeout bump): trace analysis under
  // parallel-worker contention showed the click and RSC navigation both
  // complete in under 1s every time - the flake is entirely downstream,
  // in the detail route's own JS chunk (~2s+ to fetch under contention,
  // before it can even mount and fire its GET /api/v1/drivers/7). The
  // default 5s assertion timeout can be shorter than that chunk-load
  // time alone under heavy parallel load. Waiting for the network to
  // actually go idle - an event, not a guessed duration - absorbs
  // exactly that, however long it takes, instead of guessing a bigger
  // fixed number for an unrelated assertion.
  await page.waitForLoadState("networkidle");
  await expect(page.getByRole("heading", { name: "Jordan Hauler" })).toBeVisible();

  await page.getByRole("button", { name: "Enrollment" }).click();
  await expect(page.getByRole("heading", { name: "End Enrollment" })).toBeVisible();

  await page.getByRole("button", { name: "Vehicle", exact: true }).click();
  // Scoped with .first(): the current-vehicle display (<dd>) and the
  // vehicle history table (<td>) both legitimately show "TX-700" on this
  // tab - this assertion only needs to confirm the tab rendered truck
  // data, not disambiguate between the two.
  await expect(page.getByText("TX-700").first()).toBeVisible();

  await page.getByRole("button", { name: "Compliance" }).click();
  await expect(page.getByText("CDL")).toBeVisible();
  await expect(page.getByText("TWIC")).toBeVisible();
});

test("enrollment lifecycle: end the current enrollment, then re-enroll as a separate action", async ({ page }) => {
  const state = defaultState();
  await mockOwnerOperatorBackend(page, state);
  // State is updated inside the route handler, synchronously with the
  // fulfilled response - not after awaiting it in the test body. The
  // real app invalidates and refetches the driver detail/enrollment
  // queries immediately on mutation success, racing the test's own
  // continuation; updating `state` only after `await endRequest`
  // resolves is too late to guarantee the refetch observes it.
  await page.route("**/api/v1/enrollments/20/end", async (route) => {
    state.enrollments = [{ ...state.enrollments[0], status: "Ended", ended_at_unknown: true }];
    state.detail = driverSensitive({ enrollment_status: "Ended" });
    await route.fulfill({ json: { ok: true } });
  });
  // Re-enroll's own route also updates state synchronously, the same
  // rule the comment above describes - otherwise the post-invalidation
  // refetch below would observe the still-Ended detail instead of the
  // new enrollment, and the resulting-UI-state assertions would pass
  // for the wrong reason (a GET that was never actually exercised).
  await page.route("**/api/v1/drivers/7/enrollments", async (route) => {
    if (route.request().method() !== "POST") return route.fulfill({ json: state.enrollments });
    state.enrollments = [...state.enrollments, { id: 21, driver_id: 7, driver_number: 12, started_at: null,
      started_at_unknown: true, ended_at: null, ended_at_unknown: false, status: "Active", availability: "Active", version: 1 }];
    state.detail = driverSensitive({ enrollment_id: 21, enrollment_version: 1, enrollment_status: "Active" });
    await route.fulfill({ json: { enrollment_id: 21, driver_number: 12 } });
  });
  await loginAs(page, state.me);
  await page.goto("/app/drivers/7");
  await page.getByRole("button", { name: "Enrollment" }).click();

  const endRequest = page.waitForResponse("**/api/v1/enrollments/20/end");
  await page.getByLabel("End date unknown").check();
  await page.getByRole("button", { name: "End Enrollment" }).click();
  const endBody = (await endRequest).request().postDataJSON();
  expect(endBody).toMatchObject({ expected_version: 1, ended_at_unknown: true });

  // Resulting UI state after the mutation's own refetch: the detail
  // header reflects Ended (not just the request that was sent), and the
  // panel has swapped from the End-enrollment form to the Re-enroll form.
  // Scoped to the "Enrollment" row specifically - "Active"/"Ended" would
  // otherwise also match the separate Availability row.
  const enrollmentStatusRow = page.locator(".detail-grid__row").filter({ hasText: "Enrollment" });
  await expect(enrollmentStatusRow).toHaveText(/Ended/);
  await expect(page.getByRole("heading", { name: "Re-enroll" })).toBeVisible();

  await page.getByLabel("Start date unknown").check();
  const enrollRequest = page.waitForResponse("**/api/v1/drivers/7/enrollments");
  await page.getByRole("button", { name: "Re-enroll" }).click();
  const enrollBody = (await enrollRequest).request().postDataJSON();
  expect(enrollBody).toMatchObject({ started_at: null, started_at_unknown: true });

  // Resulting UI state after re-enrollment's own refetch: the detail
  // header is back to Active and the panel has swapped back to the
  // End-enrollment form - re-enrolling is a real, separate enrollment,
  // not a cosmetic re-label of the ended one.
  await expect(enrollmentStatusRow).toHaveText(/Active/);
  await expect(page.getByRole("heading", { name: "End Enrollment" })).toBeVisible();

  // New enrollment identity, not a mutated row: the history table
  // (keyed by enrollment.id, see EnrollmentHistoryList.tsx) now carries
  // two separate rows for this driver - the original enrollment #20,
  // Ended, and the new enrollment #21, Active. A reactivation of the
  // same row would still show only one row; two rows is the only UI
  // signal that a genuinely distinct enrollment record was created.
  const historyRows = page.locator(".data-table tbody tr");
  await expect(historyRows).toHaveCount(2);
  await expect(historyRows.nth(0)).toContainText("Ended");
  await expect(historyRows.nth(1)).toContainText("Active");
});

test("vehicle management: truck replacement is visible in current-vehicle display and history", async ({ page }) => {
  const state = defaultState();
  await mockOwnerOperatorBackend(page, state);
  // Mirrors application/enrollments/commands.py::replace_truck: ends the
  // current vehicle-history row and starts a new one Pending
  // Verification, and the driver detail projection's own truck/VIN
  // fields move to the replacement - updated synchronously in the
  // route handler (TECH_DEBT #16 precedent) so the post-success refetch
  // this test asserts on observes the real new state, not the stale
  // defaultState() fixture.
  await page.route("**/api/v1/enrollments/20/replace-truck", async (route) => {
    state.vehicleHistory = [
      { ...state.vehicleHistory[0], ended_at: "2026-12-03", ended_at_unknown: false },
      { id: 31, enrollment_id: 20, truck_number: "TX-800", vin: null, license_plate: null, truck_year: null,
        truck_make: null, truck_weight: null, truck_value: null, registration_number: null,
        registration_expires_on: null, last_inspection_on: null, inspection_result: null,
        suitability_status: "Pending Verification", ended_at: null, ended_at_unknown: false, version: 1 },
    ];
    state.detail = driverSensitive({ enrollment_version: 2, vehicle_truck_number: "TX-800", vehicle_vin: null,
      vehicle_license_plate: null, vehicle_truck_year: null, vehicle_truck_make: null,
      vehicle_suitability_status: "Pending Verification" });
    await route.fulfill({ json: { new_vehicle_history_id: 31, ended_vehicle_history_id: 30, new_enrollment_version: 2 } });
  });
  await loginAs(page, state.me);
  await page.goto("/app/drivers/7");
  await page.getByRole("button", { name: "Vehicle", exact: true }).click();

  await page.getByLabel("Truck Number").fill("TX-800");
  const replaceRequest = page.waitForResponse("**/api/v1/enrollments/20/replace-truck");
  await page.getByRole("button", { name: "Replace Truck" }).click();
  const body = (await replaceRequest).request().postDataJSON();
  expect(body).toMatchObject({ expected_enrollment_version: 1, truck_number: "TX-800" });

  // Resulting UI state after the mutation's own refetch, not just the
  // request sent: the current-vehicle display shows the new truck
  // number and its not-yet-verified suitability, and the history table
  // carries both the newly-ended previous truck and the new current row.
  const currentVehicleRow = page.locator(".detail-grid__row").filter({ hasText: "Truck Number" });
  await expect(currentVehicleRow).toHaveText(/TX-800/);
  await expect(page.getByText("This replacement truck has not been verified suitable for dispatch.")).toBeVisible();
  const historyTable = page.locator(".data-table");
  await expect(historyTable.getByRole("row", { name: /TX-700/ })).toContainText("2026-12-03");
  await expect(historyTable.getByRole("row", { name: /TX-800/ })).toContainText("Current");
});

test("compliance lifecycle: creation, verification, reversal, and expiration are all visible", async ({ page }) => {
  const state = defaultState();
  // state.compliance mirrors the real overview endpoint's contract:
  // current records only, one per item_type. state.complianceHistory
  // mirrors the separate history endpoint: every cycle, current and
  // superseded (see ComplianceHistoryList.tsx's own comment). The CDL
  // item starts identical in both since it is, at this point, the only
  // cycle that exists.
  state.compliance = [
    { id: 40, driver_id: 7, item_type: "CDL", identifier: "CDL-1", issued_on: "2020-01-01", expires_on: "2020-06-01",
      supersedes_item_id: null, status: "Verified", effective_status: "Expired", is_current: true,
      verified_by: 2, verified_at: "2020-01-02T00:00:00Z", version: 1 },
  ];
  state.complianceHistory = [...state.compliance];
  await mockOwnerOperatorBackend(page, state);
  // Both mutations update state synchronously in the route handler
  // (TECH_DEBT #16 precedent), registered after mockOwnerOperatorBackend
  // so these override its defaults (Playwright dispatches to the most
  // recently registered matching route) - the post-success refetch this
  // test asserts on then observes the real new record, not the stale
  // fixture the earlier default handlers would have kept returning.
  await page.route("**/api/v1/compliance/40/verify", async (route) => {
    state.compliance = [{ ...state.compliance[0], status: "Rejected", effective_status: "Rejected", version: 2 }];
    state.complianceHistory = [{ ...state.complianceHistory[0], status: "Rejected", effective_status: "Rejected", version: 2 }];
    await route.fulfill({ json: { item_id: 40, new_version: 2 } });
  });
  await page.route("**/api/v1/drivers/7/compliance", async (route) => {
    if (route.request().method() !== "POST") return route.fulfill({ json: state.compliance });
    const body = route.request().postDataJSON() as { item_type: string; identifier: string | null };
    if (body.item_type === "CDL") {
      // Renewal: supersedes the current (now-Rejected) CDL cycle. The
      // superseded row drops out of the current-only overview but stays
      // in history, not_current - proving a real new cycle exists
      // rather than the old row being relabeled in place.
      const superseded = { ...state.compliance[0], is_current: false };
      const renewed = { id: 42, driver_id: 7, item_type: "CDL", identifier: body.identifier, issued_on: null,
        expires_on: null, supersedes_item_id: 40, status: "Pending Verification",
        effective_status: "Pending Verification", is_current: true, verified_by: null, verified_at: null, version: 1 };
      state.compliance = [renewed];
      state.complianceHistory = [superseded, renewed];
      await route.fulfill({ json: { item_id: 42, supersedes_item_id: 40 } });
      return;
    }
    const created = { id: 41, driver_id: 7, item_type: "TWIC", identifier: body.identifier, issued_on: null,
      expires_on: null, supersedes_item_id: null, status: "Pending Verification",
      effective_status: "Pending Verification", is_current: true, verified_by: null, verified_at: null, version: 1 };
    state.compliance = [...state.compliance, created];
    state.complianceHistory = [...state.complianceHistory, created];
    await route.fulfill({ json: { item_id: 41, supersedes_item_id: null } });
  });
  await loginAs(page, state.me);
  await page.goto("/app/drivers/7");
  await page.getByRole("button", { name: "Compliance" }).click();

  // Expiration: the recorded decision (Verified) and the effective,
  // date-driven status (Expired) are both visible and distinct.
  await expect(page.getByText("Expired")).toBeVisible();
  await expect(page.getByText(/Decision: Verified/)).toBeVisible();

  // Reversal: a Verified-but-expired item can still be acted on (is_current).
  await expect(page.getByRole("button", { name: "Reverify" })).toBeVisible();
  const verifyRequest = page.waitForResponse("**/api/v1/compliance/40/verify");
  await page.getByRole("button", { name: "Reject" }).click();
  const verifyBody = (await verifyRequest).request().postDataJSON();
  expect(verifyBody).toMatchObject({ expected_version: 1, decision: "Rejected" });

  // Resulting UI state after the reject mutation's own refetch: the CDL
  // row shows Rejected (not the pre-mutation Expired/Verified pair), and
  // Reject is now disabled - rejecting an already-rejected record is a
  // no-op the UI should not offer.
  // Scoped to the Overview table specifically (CompliancePanel's own
  // <table>, the first of the two .data-table elements on this tab -
  // the second is ComplianceHistoryList's, which also carries a "CDL"
  // row once any history exists and would otherwise make a page-wide
  // search ambiguous). Within that table, scoped via the item-name
  // <td> specifically, not the row's whole accessible name - a "Renew
  // CDL record"/"Add TWIC record" form row (rendered as a sibling <tr>
  // while open) carries the same item name in its own aria-label, which
  // would otherwise make getByRole("row", { name }) ambiguous too.
  const overviewTable = page.locator(".data-table").first();
  const cdlRow = overviewTable.locator("tr").filter({ has: page.locator("td", { hasText: "CDL" }) });
  await expect(cdlRow).toContainText("Rejected");
  await expect(cdlRow.getByRole("button", { name: "Reject" })).toBeDisabled();

  // Actual renewal: a Rejected-but-current CDL record can still be
  // renewed (is_current), opening a fresh cycle rather than editing the
  // rejected one in place.
  await cdlRow.getByRole("button", { name: "Renew" }).click();
  await page.getByLabel("Identifier").fill("CDL-2");
  const renewRequest = page.waitForResponse("**/api/v1/drivers/7/compliance");
  await page.getByRole("button", { name: "Submit Renewal" }).click();
  const renewBody = (await renewRequest).request().postDataJSON();
  expect(renewBody).toMatchObject({ item_type: "CDL", expected_current_item_id: 40, expected_current_version: 2, identifier: "CDL-2" });

  // Resulting UI state after the renewal's own refetch: the overview's
  // CDL row shows the new cycle (Pending Verification, CDL-2), not the
  // superseded Rejected one - "Renew" again confirms a current record
  // still exists to renew from.
  await expect(cdlRow).toContainText("Pending Verification");
  await expect(cdlRow).toContainText("CDL-2");
  await expect(cdlRow).not.toContainText("Rejected");
  await expect(cdlRow.getByRole("button", { name: "Renew" })).toBeVisible();

  // Superseded history: the separate Compliance History table (not the
  // current-only overview above) still carries the Rejected cycle
  // (Current: No) alongside the new one (Current: Yes) - a renewal
  // creates a new cycle, it does not erase the old one's record.
  const historyTable = page.locator(".data-table").last();
  const supersededHistoryRow = historyTable.getByRole("row", { name: /CDL-1/ });
  await expect(supersededHistoryRow).toContainText("Rejected");
  await expect(supersededHistoryRow).toContainText("No");
  const currentHistoryRow = historyTable.getByRole("row", { name: /CDL-2/ });
  await expect(currentHistoryRow).toContainText("Pending Verification");
  await expect(currentHistoryRow).toContainText("Yes");

  // Creation/renewal for the still-missing TWIC item type.
  await page.getByRole("button", { name: "Add Record" }).nth(0).click();
  await page.getByLabel("Identifier").fill("TWIC-1");
  const createRequest = page.waitForResponse("**/api/v1/drivers/7/compliance");
  await page.getByRole("button", { name: "Add Record" }).last().click();
  const createBody = (await createRequest).request().postDataJSON();
  expect(createBody).toMatchObject({ identifier: "TWIC-1" });

  // Resulting UI state after the create mutation's own refetch: the
  // TWIC row has moved from "No record" to the new Pending Verification
  // item, with its own Verify/Reject actions now available (is_current).
  const twicRow = overviewTable.locator("tr").filter({ has: page.locator("td", { hasText: "TWIC" }) });
  await expect(twicRow).toContainText("Pending Verification");
  await expect(twicRow).toContainText("TWIC-1");
  await expect(twicRow.getByRole("button", { name: "Verify" })).toBeVisible();
});

test("permissions: dispatcher sees the compliance summary tier only, never sensitive fields or write actions", async ({ page }) => {
  const state = defaultState();
  state.me = DISPATCHER_ME;
  state.roster = [driverOperational()];
  state.detail = driverOperational();
  state.compliance = [{ item_type: "CDL", is_current: true, eligible: true }];
  await mockOwnerOperatorBackend(page, state);
  await loginAs(page, state.me);

  await page.goto("/app/drivers");
  await expect(page.getByText("VIN")).not.toBeVisible();
  await page.getByRole("link", { name: "Jordan Hauler" }).click();
  await page.getByRole("button", { name: "Compliance" }).click();

  await expect(page.getByRole("row", { name: /CDL/ }).getByText("Eligible", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Add Record" })).not.toBeVisible();
  await expect(page.getByText("no identifier")).not.toBeVisible();
});

test("session change: signing in as a different role never leaves the prior role's sensitive data on screen", async ({ page }) => {
  const state = defaultState();
  await mockOwnerOperatorBackend(page, state);
  await loginAs(page, state.me);
  await page.goto("/app/drivers/7");
  await page.getByRole("button", { name: "Vehicle", exact: true }).click();
  // Scoped with .first(): the current-vehicle display and the vehicle
  // history table both legitimately show the VIN here.
  await expect(page.getByText("1HGCM82633A004352").first()).toBeVisible(); // manager sees the VIN

  await page.getByRole("button", { name: "Sign Out" }).click();
  state.me = DISPATCHER_ME;
  state.detail = driverOperational();
  await loginAs(page, state.me);
  await page.goto("/app/drivers/7");
  await expect(page.getByText("1HGCM82633A004352")).not.toBeVisible();
});

test("feature flag: the Drivers nav entry and workspace are hidden when owner_operator_workspace_visible is false", async ({ page }) => {
  const state = defaultState();
  state.me = baseMe({ owner_operator_workspace_visible: false });
  await mockOwnerOperatorBackend(page, state);
  await loginAs(page, state.me);
  await page.goto("/app/dispatch");

  await expect(page.getByRole("link", { name: "Drivers" })).not.toBeVisible();
  await page.goto("/app/drivers");
  await expect(page.getByText("not yet enabled for this environment")).toBeVisible();
});

test("maintenance mode: a write is rejected with the server's maintenance message, reads still work", async ({ page }) => {
  const state = defaultState();
  await mockOwnerOperatorBackend(page, state);
  await page.route("**/api/v1/compliance/40/verify", (route) =>
    route.fulfill({ status: 400, json: { error: { code: "COMMAND_FAILED", message: "The owner-operator domain is in maintenance mode.", details: {} } } }),
  );
  state.compliance = [
    { id: 40, driver_id: 7, item_type: "CDL", identifier: "CDL-1", issued_on: "2026-01-01", expires_on: "2027-01-01",
      supersedes_item_id: null, status: "Pending Verification", effective_status: "Pending Verification",
      is_current: true, verified_by: null, verified_at: null, version: 1 },
  ];
  await loginAs(page, state.me);
  await page.goto("/app/drivers/7");
  await page.getByRole("button", { name: "Compliance" }).click();
  await page.getByRole("button", { name: "Verify" }).click();

  await expect(page.getByText("maintenance mode")).toBeVisible();
  // Reads are unaffected by maintenance mode.
  await expect(page.getByRole("cell", { name: "CDL", exact: true })).toBeVisible();
});

test("navigation and responsive layout: the roster is usable at a mobile viewport without horizontal page overflow", async ({ page }) => {
  const state = defaultState();
  await mockOwnerOperatorBackend(page, state);
  await loginAs(page, state.me);
  await page.setViewportSize({ width: 390, height: 844 });

  await page.goto("/app/dispatch");
  await page.getByRole("link", { name: "Drivers" }).click();
  await expect(page.getByRole("heading", { name: "Drivers" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Jordan Hauler" })).toBeVisible();

  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
  expect(overflow).toBe(false);
});

test("existing workspace regression: the Dispatch Board still renders unaffected by the owner-operator workspace", async ({ page }) => {
  const state = defaultState();
  await mockOwnerOperatorBackend(page, state);
  await page.route("**/api/v1/loads/stages**", (route) => route.fulfill({ json: { stages: ["Ready to Dispatch"] } }));
  await page.route("**/api/v1/loads/search**", (route) =>
    route.fulfill({ json: { items: [], page: 1, page_size: 200, total_items: 0, total_pages: 1, sort_by: "", sort_direction: "asc" } }),
  );
  await loginAs(page, state.me);
  await page.goto("/app/dispatch");
  await expect(page.getByRole("heading", { name: "Dispatch Board" })).toBeVisible();
});
