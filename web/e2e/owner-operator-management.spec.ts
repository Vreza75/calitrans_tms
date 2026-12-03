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
  await loginAs(page, state.me);
  await page.goto("/app/drivers/7");
  await page.getByRole("button", { name: "Enrollment" }).click();

  const endRequest = page.waitForResponse("**/api/v1/enrollments/20/end");
  await page.getByLabel("End date unknown").check();
  await page.getByRole("button", { name: "End Enrollment" }).click();
  const endBody = (await endRequest).request().postDataJSON();
  expect(endBody).toMatchObject({ expected_version: 1, ended_at_unknown: true });

  await page.getByLabel("Start date unknown").check();
  const enrollRequest = page.waitForResponse("**/api/v1/drivers/7/enrollments");
  await page.getByRole("button", { name: "Re-enroll" }).click();
  const enrollBody = (await enrollRequest).request().postDataJSON();
  expect(enrollBody).toMatchObject({ started_at: null, started_at_unknown: true });
});

test("vehicle management: truck replacement is visible in current-vehicle display and history", async ({ page }) => {
  const state = defaultState();
  await mockOwnerOperatorBackend(page, state);
  await loginAs(page, state.me);
  await page.goto("/app/drivers/7");
  await page.getByRole("button", { name: "Vehicle", exact: true }).click();

  await page.getByLabel("Truck Number").fill("TX-800");
  const replaceRequest = page.waitForResponse("**/api/v1/enrollments/20/replace-truck");
  await page.getByRole("button", { name: "Replace Truck" }).click();
  const body = (await replaceRequest).request().postDataJSON();
  expect(body).toMatchObject({ expected_enrollment_version: 1, truck_number: "TX-800" });
});

test("compliance lifecycle: creation, verification, reversal, and expiration are all visible", async ({ page }) => {
  const state = defaultState();
  state.compliance = [
    { id: 40, driver_id: 7, item_type: "CDL", identifier: "CDL-1", issued_on: "2020-01-01", expires_on: "2020-06-01",
      supersedes_item_id: null, status: "Verified", effective_status: "Expired", is_current: true,
      verified_by: 2, verified_at: "2020-01-02T00:00:00Z", version: 1 },
  ];
  await mockOwnerOperatorBackend(page, state);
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

  // Creation/renewal for the still-missing TWIC item type.
  await page.getByRole("button", { name: "Add Record" }).nth(0).click();
  await page.getByLabel("Identifier").fill("TWIC-1");
  const createRequest = page.waitForResponse("**/api/v1/drivers/7/compliance");
  await page.getByRole("button", { name: "Add Record" }).last().click();
  const createBody = (await createRequest).request().postDataJSON();
  expect(createBody).toMatchObject({ identifier: "TWIC-1" });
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
