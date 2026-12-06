// Stage B runs only through the disposable live certification profile.
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { gotoAuthenticated } from "./fixtures/auth";
import { disposableDsn } from "./fixtures/live-env";
import { fastApiOrigin } from "./fixtures/live-targets";
import { runDisposableSnippet } from "./fixtures/python-exec";
import { DISPATCHER_EMAIL, DISPATCHER_PASSWORD } from "./fixtures/synthetic-credentials";

const driverName = "Synthetic Stage B Driver";
const truck = "QA-STAGE-B";
const stages = ["En Route to Pickup", "At Pickup", "En Route to Delivery", "At Delivery", "Returning Empty", "Completed"];

type Driver = { driver_id: number; enrollment_id: number; driver_number: number; vehicle_history_id: number };
type Enrollment = { id: number; version: number };
type Compliance = { item_id: number; new_version: number };
type Assignment = { id: number; version: number; status: string };

function guardedRows(sql: string, params: Record<string, number | string> = {}): unknown[] {
  return JSON.parse(runDisposableSnippet([
    "import json",
    "from sqlalchemy import text",
    "result = checked.execute(text(sys.argv[1]), json.loads(sys.argv[2]))",
    "rows = [dict(row) for row in result.mappings()] if result.returns_rows else []",
    "checked.commit()",
    "print(json.dumps(rows, default=str))",
  ].join("\n"), disposableDsn(), [sql, JSON.stringify(params)]));
}

async function login(request: APIRequestContext, role: "manager" | "dispatcher" | "accounting") {
  const email = role === "dispatcher" ? DISPATCHER_EMAIL : `${role}.synthetic-qa@calitrans.invalid`;
  const password = role === "dispatcher" ? DISPATCHER_PASSWORD : process.env[`CERT_${role.toUpperCase()}_PASSWORD`];
  if (!password) throw new Error(`Missing run-owned ${role} credentials`);
  const response = await request.post(new URL("/api/v1/auth/login", fastApiOrigin()).href, { data: { email, password } });
  expect(response.status()).toBe(200);
  const { token } = await response.json() as { token: string };
  expect(typeof token).toBe("string");
  async function call<T>(method: string, path: string, data?: object, status = 200): Promise<T> {
    const result = await request.fetch(new URL(`/api/v1${path}`, fastApiOrigin()).href, {
      method, headers: { Authorization: `Bearer ${token}` }, data, maxRedirects: 0,
    });
    expect(result.status(), `${method} ${path}`).toBe(status);
    return result.json() as Promise<T>;
  }
  expect(await call("GET", "/me")).toMatchObject({ email, role });
  return { token, call };
}

function loadCard(page: Page, suffix: string) {
  return page.locator(".dispatch-card").filter({ hasText: `STAGE-B-${suffix}` });
}

test("Stage B owner-operator and dispatch workflows persist through the real API and UI", async ({ page, browser, request }) => {
  test.setTimeout(150_000);
  if (process.env.CALITRANS_E2E_STAGE_B !== "1") throw new Error("Stage B harness profile required");
  const manager = await login(request, "manager");
  const dispatcher = await login(request, "dispatcher");
  const accounting = await login(request, "accounting");
  const create = (truckNumber: string) => manager.call<Driver>("POST", "/drivers", {
    driver_name: driverName, enrollment_started_at_unknown: true, truck_number: truckNumber,
  });
  const driver = await create(truck);
  const duplicate = await create("QA-STAGE-B-OTHER");
  const driverPath = `/drivers/${driver.driver_id}`;
  const vehicle = (id: number, version: number, decision: string) =>
    manager.call<{ new_version: number }>("POST", `/vehicle-history/${id}/suitability`, { expected_version: version, decision });
  const eligibility = () => manager.call("GET", `${driverPath}/eligibility`);

  let active!: Enrollment;
  let vehicleId!: number;
  let staleEnrollmentVersion!: number;
  let suitabilityVersion!: number;
  await test.step("Driver, re-enrollment and truck history", async () => {
    await gotoAuthenticated(page, manager.token, `/app${driverPath}`);
    await expect(page.getByRole("heading", { name: driverName })).toBeVisible();
    const before = await manager.call<{ updated_at: string }>("GET", driverPath);
    await manager.call("PATCH", `${driverPath}/profile`, {
      expected_updated_at: before.updated_at, driver_license: "QA-LICENSE",
    });
    const detail = await manager.call<{ updated_at: string }>("GET", driverPath);
    expect(detail).toMatchObject({ driver_license: "QA-LICENSE" });
    expect(detail.updated_at).not.toBe(before.updated_at);
    const update = (number: string) => manager.call("PATCH", `${driverPath}/contact`, {
      expected_updated_at: detail.updated_at, phone: number,
    });
    await update("202-555-0113");
    await manager.call("PATCH", `${driverPath}/contact`, {
      expected_updated_at: detail.updated_at, phone: "202-555-0114",
    }, 409);
    expect(guardedRows("select phone from drivers where id=:id", { id: driver.driver_id })).toEqual([{ phone: "202-555-0113" }]);

    await manager.call("POST", `/enrollments/${driver.enrollment_id}/availability`, { expected_version: 1, availability: "Inactive" });
    expect(await manager.call("GET", driverPath)).toMatchObject({ availability: "Inactive" });
    await page.reload();
    await page.getByRole("button", { name: "Enrollment", exact: true }).click();
    await page.getByLabel("End date unknown").check();
    await page.getByRole("button", { name: "End Enrollment" }).click();
    await expect(page.getByRole("heading", { name: "Re-enroll" })).toBeVisible();
    await page.getByLabel("Start date unknown").check();
    await page.getByRole("button", { name: "Re-enroll" }).click();
    await expect(page.getByRole("heading", { name: "End Enrollment" })).toBeVisible();
    const enrollments = guardedRows("select id, driver_number, version, status from driver_enrollments where driver_id=:id order by id", { id: driver.driver_id }) as (Enrollment & { driver_number: number; status: string })[];
    expect(enrollments).toEqual([
      expect.objectContaining({ id: driver.enrollment_id, driver_number: driver.driver_number, status: "Ended", version: 3 }),
      expect.objectContaining({ status: "Active", version: 1 }),
    ]);
    active = enrollments[1];
    expect(enrollments[1].driver_number).not.toBe(driver.driver_number);

    const replace = (version: number) => manager.call<{ new_vehicle_history_id: number; new_enrollment_version: number }>(
      "POST", `/enrollments/${active.id}/replace-truck`, { expected_enrollment_version: version, truck_number: truck },
    );
    const first = await replace(active.version);
    staleEnrollmentVersion = first.new_enrollment_version;
    const second = await replace(staleEnrollmentVersion);
    vehicleId = second.new_vehicle_history_id;
    expect(vehicleId).not.toBe(first.new_vehicle_history_id);
    expect(guardedRows("select id, truck_number, ended_at is null and not ended_at_unknown as current from driver_vehicle_history where enrollment_id=:id order by id", { id: active.id })).toEqual([
      { id: first.new_vehicle_history_id, truck_number: truck, current: false },
      { id: vehicleId, truck_number: truck, current: true },
    ]);
    suitabilityVersion = (await vehicle(vehicleId, 1, "Verified")).new_version;
    await page.reload();
    await page.getByRole("button", { name: "Vehicle", exact: true }).click();
    await expect(page.getByRole("row", { name: /QA-STAGE-B.*Current/ })).toBeVisible();
  });

  await test.step("Compliance renewal, eligibility and sensitive role projections", async () => {
    expect(await eligibility()).toMatchObject({ decision: "UNCONFIGURED", eligible: false });
    await manager.call("POST", "/compliance/item-types/CDL/mandatory", { expected_is_mandatory: false, is_mandatory: true });
    // Changing the mandatory set revokes any previous approval.
    guardedRows("update compliance_requirement_configuration set approved=true");
    expect(await eligibility()).toMatchObject({ decision: "INELIGIBLE", blocking_item_types: ["CDL"] });
    const save = (identifier: string, item: number | null, version: number | null, expires: string) =>
      manager.call<Compliance>("POST", `${driverPath}/compliance`, {
        item_type: "CDL", identifier, expected_current_item_id: item, expected_current_version: version, expires_on: expires,
      });
    const first = await save("QA-CDL-OLD", null, null, "2000-01-01");
    const verify = (item: number, version: number, decision: string, status = 200) =>
      manager.call<Compliance>("POST", `/compliance/${item}/verify`, { expected_version: version, decision }, status);
    const verified = await verify(first.item_id, 1, "Verified");
    expect(await manager.call("GET", `${driverPath}/compliance`)).toEqual([expect.objectContaining({ identifier: "QA-CDL-OLD", effective_status: "Expired" })]);
    await verify(first.item_id, 1, "Rejected", 409);
    const reversed = await verify(first.item_id, verified.new_version, "Rejected");
    const renewed = await save("QA-CDL-NEW", first.item_id, reversed.new_version, "2099-01-01");
    await verify(renewed.item_id, 1, "Verified");
    expect(await eligibility()).toMatchObject({ decision: "ELIGIBLE", eligible: true });
    expect(guardedRows("select id, status, is_current, supersedes_item_id from driver_compliance_items where driver_id=:id order by id", { id: driver.driver_id })).toEqual([
      { id: first.item_id, status: "Rejected", is_current: false, supersedes_item_id: null },
      { id: renewed.item_id, status: "Verified", is_current: true, supersedes_item_id: first.item_id },
    ]);
    await page.reload();
    await page.getByRole("button", { name: "Compliance", exact: true }).click();
    await expect(page.getByRole("row", { name: /Commercial Driver/ })).toContainText("QA-CDL-NEW");
    const summary = await dispatcher.call<object[]>("GET", `${driverPath}/compliance`);
    expect(summary).toHaveLength(1);
    expect(summary[0]).not.toHaveProperty("identifier");
    expect(await dispatcher.call("GET", driverPath)).not.toHaveProperty("driver_license");
    await dispatcher.call("GET", `${driverPath}/compliance/history`, undefined, 403);
    await dispatcher.call("POST", `/compliance/${renewed.item_id}/verify`, { expected_version: 2, decision: "Rejected" }, 403);
    const context = await browser.newContext();
    try {
      const dispatcherPage = await context.newPage();
      await gotoAuthenticated(dispatcherPage, dispatcher.token, `/app${driverPath}`);
      await dispatcherPage.getByRole("button", { name: "Compliance", exact: true }).click();
      await expect(dispatcherPage.getByRole("row", { name: /Commercial Driver/ })).toContainText("Eligible");
      await expect(dispatcherPage.getByText("QA-CDL-NEW")).toHaveCount(0);
      await expect(dispatcherPage.getByRole("button", { name: "Verify", exact: true })).toHaveCount(0);
    } finally {
      await context.close();
    }
  });

  await test.step("Dispatch and assignment conflicts, completion, release and roles", async () => {
    const loads = guardedRows(
      "insert into loads (type, status, port, driver_name, truck_assigned, booking_number) select 'Import', 'Ready to Dispatch', 'Bayport', '', '', 'STAGE-B-' || label from unnest(array['FIRST','SECOND','BOARD']) as label returning id, booking_number",
    ) as { id: number; booking_number: string }[];
    const load = (label: string) => loads.find((entry) => entry.booking_number === `STAGE-B-${label}`)!.id;
    const assignments = (id: number) => dispatcher.call<Assignment[]>("GET", `/loads/${id}/assignments`);
    const proposeBody = {
      driver: driverName, driver_id: driver.driver_id, truck,
      planned_starts_at: "2098-01-01T08:00:00Z", planned_ends_at: "2098-01-01T09:00:00Z",
    };
    await accounting.call("POST", `/loads/${load("FIRST")}/assign-driver`, proposeBody, 403);
    await dispatcher.call("POST", `/loads/${load("FIRST")}/assign-driver`, {
      ...proposeBody, expected_enrollment_id: active.id, expected_enrollment_version: staleEnrollmentVersion,
    }, 409);
    expect(await assignments(load("FIRST"))).toEqual([]);
    const race = await Promise.all(["FIRST", "SECOND"].map(async (label) => {
      const token = dispatcher.token;
      const response = await request.post(new URL(`/api/v1/loads/${load(label)}/assign-driver`, fastApiOrigin()).href,
        { data: proposeBody, headers: { Authorization: `Bearer ${token}` } });
      return { id: load(label), status: response.status() };
    }));
    expect(race.map(({ status }) => status).sort()).toEqual([200, 409]);
    const winner = race.find(({ status }) => status === 200)!.id;
    const loser = race.find(({ status }) => status === 409)!.id;
    expect(await assignments(loser)).toEqual([]);
    expect(guardedRows("select driver_name, truck_assigned from loads where id=:id", { id: loser })).toEqual([{ driver_name: "", truck_assigned: "" }]);
    const [proposal] = await assignments(winner);
    expect(guardedRows("select enrollment_id, status, version from driver_assignments where id=:id", { id: proposal.id })).toEqual([
      { enrollment_id: active.id, status: "Proposed", version: 1 },
    ]);
    expect(active.id).not.toBe(duplicate.enrollment_id);
    const change = (action: string, version: number, status = 200, fields = {}) =>
      dispatcher.call("POST", `/assignments/${proposal.id}/${action}`, { expected_version: version, ...fields }, status);
    suitabilityVersion = (await vehicle(vehicleId, suitabilityVersion, "Rejected")).new_version;
    await change("accept", 1, 422);
    expect(await assignments(winner)).toEqual([expect.objectContaining({ status: "Proposed", version: 1 })]);
    await change("decline", 1, 200, { decline_reason: "Synthetic unavailable window" });
    expect(await assignments(winner)).toEqual([expect.objectContaining({ status: "Declined", decline_reason: "Synthetic unavailable window" })]);
    expect(guardedRows("select status, decline_reason from driver_assignments where id=:id", { id: proposal.id })).toEqual([
      { status: "Declined", decline_reason: "Synthetic unavailable window" },
    ]);
    suitabilityVersion = (await vehicle(vehicleId, suitabilityVersion, "Verified")).new_version;

    await dispatcher.call("POST", `/loads/${winner}/assign-driver`, proposeBody);
    const replacement = (await assignments(winner)).find(({ status }) => status === "Proposed")!;
    expect(replacement.id).not.toBe(proposal.id);
    await dispatcher.call("POST", `/assignments/${replacement.id}/cancel`, { expected_version: replacement.version });
    expect(await assignments(winner)).toEqual(expect.arrayContaining([
      expect.objectContaining({ id: proposal.id, status: "Declined" }),
      expect.objectContaining({ id: replacement.id, status: "Cancelled" }),
    ]));

    const board = load("BOARD");
    await gotoAuthenticated(page, dispatcher.token, "/app/dispatch");
    const card = loadCard(page, "BOARD");
    await card.getByRole("button", { name: "Assign", exact: true }).click();
    await page.getByLabel("Driver", { exact: true }).selectOption(String(driver.driver_id));
    await page.getByLabel("Planned Start").fill("2098-01-01T02:00");
    await page.getByLabel("Planned End").fill("2098-01-01T03:00");
    const submitted = page.waitForResponse(`**/api/v1/loads/${board}/assign-driver`);
    await card.getByRole("button", { name: "Assign", exact: true }).click();
    expect((await submitted).status()).toBe(200);
    expect(await assignments(board)).toEqual([expect.objectContaining({ status: "Proposed" })]);
    await expect(card.getByLabel("Planned Start")).toHaveCount(0);
    await card.getByRole("button", { name: "Assign", exact: true }).click();
    await page.getByRole("button", { name: "Accept", exact: true }).click();
    await expect(page.getByRole("definition").filter({ hasText: "Accepted" })).toBeVisible();
    await page.getByRole("button", { name: "Close", exact: true }).click();

    suitabilityVersion = (await vehicle(vehicleId, suitabilityVersion, "Rejected")).new_version;
    await dispatcher.call("POST", `/loads/${board}/transition`, { new_status: stages[0] }, 422);
    expect(await assignments(board)).toEqual([expect.objectContaining({ status: "Accepted", version: 2 })]);
    await vehicle(vehicleId, suitabilityVersion, "Verified");
    for (const stage of stages) {
      await card.getByRole("button", { name: "Transition" }).click();
      await page.getByRole("button", { name: `Advance to "${stage}"` }).click();
      await expect(card.locator(".status-badge")).toHaveText(stage);
    }
    await card.getByRole("button", { name: "Assign", exact: true }).click();
    await expect(page.getByRole("cell", { name: "Completed", exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Release Assignment" }).click();
    await expect(page.getByRole("cell", { name: "Released", exact: true })).toBeVisible();
    expect(guardedRows("select status, actual_end_at is not null as ended from driver_assignments where load_id=:id", { id: board })).toEqual([
      { status: "Released", ended: true },
    ]);
    expect(guardedRows("select status from loads where id=:id", { id: board })).toEqual([{ status: "Completed" }]);
    const timeline = guardedRows(
      "select new_status from status_events where load_id=:id and old_status is distinct from new_status order by id",
      { id: board },
    );
    expect(timeline.slice(-stages.length)).toEqual(stages.map((new_status) => ({ new_status })));
    expect(guardedRows("select event_type from outbox_events")).toEqual([]);
    await page.goto(`/app/loads/${board}`);
    await expect(page.getByRole("heading", { name: "Load STAGE-B-BOARD" })).toBeVisible();
    await page.getByRole("button", { name: "Timeline" }).click();
    await expect(page.locator(".load-workspace__timeline-list").getByText(/Completed/).first()).toBeVisible();
    await gotoAuthenticated(page, accounting.token, "/app/dispatch");
    await expect(loadCard(page, "BOARD").locator(".status-badge")).toHaveText("Completed");
    await expect(loadCard(page, "BOARD").getByRole("button", { name: "Assign", exact: true })).toHaveCount(0);
  });
});
