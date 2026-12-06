import { unlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { gotoAuthenticated } from "./fixtures/auth";
import { disposableDsn } from "./fixtures/live-env";
import { supabaseTarget } from "./fixtures/live-targets";
import { guardedRows, login } from "./fixtures/owner-operator-certification";
import { runDisposableSnippet, runPython } from "./fixtures/python-exec";

type Id = { id: number };
type Driver = { driver_id: number; enrollment_id: number; vehicle_history_id: number };
type Compliance = { item_id: number; new_version: number };
type Assignment = Id & { status: string; version: number };
type DomainEvent = Id & {
  event_type: string;
  aggregate_type: string;
  aggregate_id: string;
  payload: object;
  status: string;
  version: number | null;
  attempt_count: number;
};

function event(type: string, aggregate: string, id: number): DomainEvent {
  const [row] = guardedRows(
    "select id, event_type, aggregate_type, aggregate_id, payload, status, version, attempt_count from domain_events "
    + "where event_type=:type and aggregate_type=:aggregate and aggregate_id=:id order by id desc limit 1",
    { type, aggregate, id: String(id) },
  ) as DomainEvent[];
  expect(row).toBeDefined();
  return row;
}

function publish(maxEvents?: 1): string {
  const options = maxEvents ? ["--max-events", String(maxEvents)] : [];
  const project = supabaseTarget();
  return runPython(["-m", "web.e2e.fixtures.live_publisher", "process", ...options], disposableDsn(), {
    env: {
      CALITRANS_E2E_PUBLISH_ORIGIN: project.url.origin,
      CALITRANS_E2E_PUBLISH_CERT: project.fingerprint,
      CALITRANS_E2E_PUBLISH_KEY: project.key,
      CALITRANS_E2E_PUBLISH_CA_FILE: project.caFile,
    },
    secrets: [project.key],
  });
}

function complianceCommand(script: "enqueue_compliance_alerts" | "process_worker_jobs", ...args: string[]) {
  return runPython(["-c", [
    "import os, runpy, sys",
    "from db_client import require_destructive_test_target",
    'dsn = os.environ["CALITRANS_E2E_PYTHON_DSN"]',
    "require_destructive_test_target(dsn)",
    'os.environ["DATABASE_URL"] = dsn',
    "script = sys.argv.pop(1)",
    "runpy.run_module(f'scripts.{script}', run_name='__main__')",
  ].join("\n"), script, ...args], disposableDsn(), {
    env: { OWNER_OPERATOR_FEATURES_ENABLED: "true" },
  });
}

function queueAdditionalSweep(key: string) {
  runDisposableSnippet([
    "from repositories.worker_job_repo import enqueue_job",
    "enqueue_job(conn=checked, job_type='compliance.check_expirations', aggregate_type='compliance_alert_sweep',",
    "            aggregate_id='daily', payload={}, idempotency_key=sys.argv[1], actor='system:certification')",
    "checked.commit()",
  ].join("\n"), disposableDsn(), [key]);
}

function watchBroadcasts(page: Page) {
  type Frame = { topic: string; event: string; payload: { event_id: number } };
  const frames: Frame[] = [];
  const expected = supabaseTarget().url;
  page.on("websocket", (socket) => {
    const u = new URL(socket.url());
    if (u.protocol !== "wss:" || u.host !== expected.host || u.pathname !== "/realtime/v1/websocket") return;
    socket.on("framereceived", ({ payload }) => {
      const message = JSON.parse(payload.toString());
      const [,,, kind, body] = Array.isArray(message) ? message : [null, null, null, message.event, message.payload];
      const topic = Array.isArray(message) ? message[2] : message.topic;
      if (kind === "broadcast") frames.push({ topic, event: body.event, payload: body.payload });
    });
  });
  return {
    frames,
    async verify(row: DomainEvent, channel: string, metadata: object) {
      expect(row.payload).toEqual(metadata);
      await expect.poll(() => frames.filter((f) => f.payload.event_id === row.id), { timeout: 20_000 })
        .toEqual([{
          topic: `realtime:${channel}`,
          event: row.event_type,
          payload: {
            event_id: row.id, aggregate_type: row.aggregate_type, aggregate_id: row.aggregate_id,
            version: row.version, occurred_at: expect.any(String), metadata,
          },
        }]);
    },
  };
}

test("Stage C correlates committed assignment and compliance events with distinct live browser sessions", async ({ browser, request }) => {
  test.setTimeout(150_000);
  const controls = process.env.CALITRANS_E2E_STAGE_C_CONTROLS;
  if (process.env.CALITRANS_E2E_STAGE_C !== "1" || !controls) throw new Error("Stage C harness required");
  const manager = await login(request, "manager");
  const dispatcher = await login(request, "dispatcher");
  expect(manager.token === dispatcher.token).toBe(false);

  const name = "Synthetic Stage C Driver";
  const truck = "QA-STAGE-C";
  const driver = await manager.call<Driver>("POST", "/drivers", {
    driver_name: name, enrollment_started_at_unknown: true, truck_number: truck,
  });
  const driverPath = `/drivers/${driver.driver_id}`;
  await manager.call("POST", `/vehicle-history/${driver.vehicle_history_id}/suitability`, { expected_version: 1, decision: "Verified" });
  await manager.call("POST", "/compliance/item-types/CDL/mandatory", { expected_is_mandatory: false, is_mandatory: true });
  guardedRows("update compliance_requirement_configuration set approved=true");
  const [{ expiry }] = guardedRows("select (current_date + 20)::text as expiry") as { expiry: string }[];
  const store = (identifier: string, prior?: Compliance) => manager.call<Compliance>("POST", `${driverPath}/compliance`, {
    item_type: "CDL", identifier, expires_on: expiry,
    expected_current_item_id: prior?.item_id ?? null, expected_current_version: prior?.new_version ?? null,
  });
  const verify = (item: Compliance, decision: string) => manager.call<Compliance>("POST", `/compliance/${item.item_id}/verify`, {
    expected_version: item.new_version, decision,
  });
  const original = await store("QA-C-RESTRICTED");
  const verified = await verify({ ...original, new_version: 1 }, "Verified");
  const [load] = guardedRows(
    "insert into loads (type,status,port,driver_name,truck_assigned,booking_number) "
    + "values ('Import','Ready to Dispatch','Bayport','','','STAGE-C-BOARD') returning id",
  ) as Id[];
  const loadPath = `/loads/${load.id}`;
  publish();

  const managerContext = await browser.newContext();
  const dispatcherContext = await browser.newContext();
  try {
    const observer = await managerContext.newPage();
    const actor = await dispatcherContext.newPage();
    const managerWire = watchBroadcasts(observer);
    const dispatcherWire = watchBroadcasts(actor);
    for (const [page, role, session] of [[observer, "manager", manager], [actor, "dispatcher", dispatcher]] as const) {
      const me = page.waitForResponse((response) =>
        new URL(response.url()).pathname === "/api/v1/me" && response.request().method() === "GET"
        && new URL(response.frame().url()).pathname === "/app/dispatch").then((response) => response.json());
      await gotoAuthenticated(page, session.token, "/app/dispatch");
      expect(await me).toMatchObject({ role });
      await expect(page.getByText("Live updates connected")).toBeVisible();
    }
    const timeline = await managerContext.newPage();
    const timelineWire = watchBroadcasts(timeline);
    await gotoAuthenticated(timeline, manager.token, `/app${loadPath}`);
    await timeline.getByRole("button", { name: "Timeline", exact: true }).click();
    await expect(timeline.getByText("Live updates connected")).toBeVisible();
    await expect(timeline.getByText("No timeline events yet.")).toBeVisible();

    await dispatcher.call("POST", `${loadPath}/assign-driver`, {
      driver: name, driver_id: driver.driver_id, truck,
      planned_starts_at: "2098-01-01T08:00:00Z", planned_ends_at: "2098-01-01T09:00:00Z",
    });
    const [proposal] = await dispatcher.call<Assignment[]>("GET", `${loadPath}/assignments`);
    expect(proposal.status).toBe("Proposed");

    const proposed = event("assignment.status_changed", "driver_assignment", proposal.id);
    expect(proposed.status).toBe("pending");
    const metadata = { assignment_id: proposal.id, load_id: load.id, enrollment_id: driver.enrollment_id, status: "Proposed" };
    const [audit] = guardedRows(
      "select id, new_status, created_by, notes from status_events where load_id=:id order by id",
      { id: load.id },
    ) as { id: number; new_status: string; created_by: string; notes: string }[];
    expect(audit).toMatchObject({
      new_status: "Ready to Dispatch", created_by: "dispatcher.synthetic-qa@calitrans.invalid",
      notes: `Driver Name '' -> '${name}'; Truck Assigned '' -> '${truck}'`,
    });
    await expect(timeline.getByText("No timeline events yet.")).toBeVisible();
    const proposalRead = timeline.waitForResponse((response) =>
      new URL(response.url()).pathname === `/api/v1${loadPath}/timeline`
      && response.request().method() === "GET").then((response) => response.json());
    // Publish the proposal alone so a sibling load event cannot explain the refetch.
    expect(publish(1)).toContain(
      `id=${proposed.id} event_type=assignment.status_changed outcome=published`);
    await timelineWire.verify(proposed, "loads", metadata);
    await dispatcherWire.verify(proposed, "loads", metadata);
    expect(await proposalRead).toMatchObject({
      total_items: 1, items: [{ event_type: "status_change", title: audit.new_status, details: audit.notes, actor: audit.created_by }],
    });
    await expect(timeline.getByText(audit.notes, { exact: true })).toBeVisible();
    console.log(`Stage C Timeline load ${load.id}, proposal event ${proposed.id}, status audit ${audit.id}`);
    await timeline.close();
    publish();

    const observerCard = observer.locator(".dispatch-card").filter({ hasText: "STAGE-C-BOARD" });
    const historyStatus = (status: string) => observer.getByRole("cell", { name: status, exact: true });
    await observerCard.getByRole("button", { name: "Assign", exact: true }).click();
    await expect(historyStatus("Proposed")).toBeVisible();

    await test.step("Assignment commit, blocked publication, recovery and duplicate command", async () => {
      const accept = () => dispatcher.call("POST", `/assignments/${proposal.id}/accept`, { expected_version: proposal.version });
      expect(await accept()).toMatchObject({ changed: true });
      const accepted = event("assignment.status_changed", "driver_assignment", proposal.id);
      const metadata = { assignment_id: proposal.id, load_id: load.id, enrollment_id: driver.enrollment_id, status: "Accepted" };
      expect(accepted).toMatchObject({ status: "pending", attempt_count: 0, payload: metadata });
      expect(guardedRows("select status,version,enrollment_id from driver_assignments where id=:id", { id: proposal.id }))
        .toEqual([{ status: "Accepted", version: proposal.version + 1, enrollment_id: driver.enrollment_id }]);
      expect(await accept()).toMatchObject({ changed: false });
      await manager.call("POST", `/assignments/${proposal.id}/decline`,
        { expected_version: proposal.version, decline_reason: "Synthetic stale decision" }, 422);
      expect(event(accepted.event_type, accepted.aggregate_type, proposal.id).id).toBe(accepted.id);
      await expect(historyStatus("Proposed")).toBeVisible();

      const block = join(controls, "block-broadcast");
      writeFileSync(block, "", { flag: "wx" });
      try {
        expect(publish()).toContain(`id=${accepted.id} event_type=${accepted.event_type} outcome=retrying`);
        expect(event(accepted.event_type, accepted.aggregate_type, proposal.id))
          .toMatchObject({ id: accepted.id, status: "pending", attempt_count: 1 });
        expect(managerWire.frames.some((frame) => frame.payload.event_id === accepted.id)).toBe(false);
        await expect(historyStatus("Proposed")).toBeVisible();
      } finally {
        unlinkSync(block);
      }

      await expect.poll(() => guardedRows("select available_at <= now() as due from domain_events where id=:id",
        { id: accepted.id }), { timeout: 20_000 }).toEqual([{ due: true }]);
      const refreshed = observer.waitForResponse(`**/api/v1${loadPath}/assignments`);
      publish();
      await managerWire.verify(accepted, "loads", metadata);
      await dispatcherWire.verify(accepted, "loads", metadata);
      expect(await (await refreshed).json()).toEqual([expect.objectContaining({ id: proposal.id, status: "Accepted" })]);
      await expect(historyStatus("Accepted")).toBeVisible();
      expect(event(accepted.event_type, accepted.aggregate_type, proposal.id))
        .toMatchObject({ id: accepted.id, status: "published", attempt_count: 1 });
      expect(publish()).toContain("Nothing to process");
      console.log(`Stage C assignment ${proposal.id}, load ${load.id}, recovered event ${accepted.id}`);
    });

    for (const page of [observer, actor]) {
      await page.goto(`/app${driverPath}`);
      await page.getByRole("button", { name: "Compliance", exact: true }).click();
      await expect(page.getByText("Live updates connected")).toBeVisible();
    }
    await expect(observer.getByText("No compliance alerts.")).toBeVisible();
    await expect(actor.getByText("QA-C-RESTRICTED")).toHaveCount(0);
    await dispatcher.call("GET", `${driverPath}/compliance/alerts`, undefined, 403);
    await dispatcher.call("GET", `${driverPath}/compliance/history`, undefined, 403);

    await test.step("Compliance queue, exact alerts, role-safe broadcast and refetch", async () => {
      complianceCommand("enqueue_compliance_alerts", "enqueue");
      complianceCommand("enqueue_compliance_alerts", "enqueue");
      const jobs = () => guardedRows("select id,status from worker_jobs where job_type='compliance.check_expirations' order by id");
      expect(jobs()).toEqual([expect.objectContaining({ status: "pending" })]);
      const [{ id: jobId }] = jobs() as Id[];
      const drain = () => complianceCommand("process_worker_jobs", "process", "--max-jobs", "1");
      const alerts = (item: number) => guardedRows(
        "select threshold_days from driver_compliance_alerts where compliance_item_id=:id order by threshold_days", { id: item });
      const thresholds = [30, 60, 90].map((threshold_days) => ({ threshold_days }));
      drain();
      expect(jobs()).toEqual([{ id: jobId, status: "completed" }]);
      expect(alerts(original.item_id)).toEqual(thresholds);
      const alertEvent = event("driver.compliance_alerts_changed", "driver", driver.driver_id);
      expect(alertEvent.status).toBe("pending");
      await expect(observer.getByText("No compliance alerts.")).toBeVisible();
      const refetch = observer.waitForResponse(`**/api/v1${driverPath}/compliance/alerts`);
      publish();
      await managerWire.verify(alertEvent, "drivers", {});
      await dispatcherWire.verify(alertEvent, "drivers", {});
      expect(await (await refetch).json()).toEqual(expect.arrayContaining(thresholds.map((row) => expect.objectContaining({ ...row, compliance_item_id: original.item_id }))));
      await expect(observer.getByRole("cell", { name: "30 days" })).toBeVisible();
      await expect(actor.getByRole("cell", { name: "30 days" })).toHaveCount(0);
      expect(drain()).toContain("Nothing to process");
      queueAdditionalSweep("stage-c:repeat");
      drain();
      expect(alerts(original.item_id)).toEqual(thresholds);
      expect(event(alertEvent.event_type, alertEvent.aggregate_type, driver.driver_id).id).toBe(alertEvent.id);

      await verify({ ...verified, item_id: original.item_id }, "Rejected");
      const blocked = event("driver.eligibility_changed", "driver", driver.driver_id);
      const summary = actor.waitForResponse(`**/api/v1${driverPath}/compliance`);
      publish();
      await dispatcherWire.verify(blocked, "drivers", { driver_id: driver.driver_id, eligible: false });
      const [row] = await (await summary).json();
      expect(row).toEqual({ item_type: "CDL", is_current: true, eligible: false });
      await expect(actor.getByText("Ineligible for dispatch", { exact: true })).toBeVisible();

      // This screen has no replay contract. Close the old subscriber, publish
      // the missed renewal, then verify a new authenticated subscriber reads SQL-backed state.
      await observer.goto("about:blank");
      const rejected = await manager.call<object[]>("GET", `${driverPath}/compliance`);
      const [record] = rejected as { version: number }[];
      const renewal = await store("QA-C-RENEWED", { item_id: original.item_id, new_version: record.version });
      await verify({ ...renewal, new_version: 1 }, "Verified");
      queueAdditionalSweep("stage-c:renewal");
      const abandonedId = Number(runDisposableSnippet([
        "from repositories.worker_job_repo import claim_next_job",
        "job = claim_next_job(checked)",
        "assert job is not None and job['job_type'] == 'compliance.check_expirations'",
        "checked.commit()",
        "print(job['id'])",
      ].join("\n"), disposableDsn()));
      expect(guardedRows("select id from worker_jobs where idempotency_key='stage-c:renewal' and status='processing'"))
        .toEqual([{ id: abandonedId }]);
      expect(complianceCommand("process_worker_jobs", "process", "--max-jobs", "1", "--reclaim-stuck-minutes", "0"))
        .toContain("Reclaimed 1 stuck job");
      expect(guardedRows("select status from worker_jobs where id=:id", { id: abandonedId }))
        .toEqual([{ status: "completed" }]);
      expect(alerts(original.item_id)).toEqual(thresholds);
      expect(alerts(renewal.item_id)).toEqual(thresholds);
      const renewalEvent = event(alertEvent.event_type, alertEvent.aggregate_type, driver.driver_id);
      expect(renewalEvent.id).toBeGreaterThan(alertEvent.id);
      publish();
      await dispatcherWire.verify(renewalEvent, "drivers", {});
      expect(managerWire.frames.some((frame) => frame.payload.event_id === renewalEvent.id)).toBe(false);
      const reconnected = observer;
      const reconnectedWire = watchBroadcasts(reconnected);
      await reconnected.goto(`/app${driverPath}`);
      await reconnected.getByRole("button", { name: "Compliance", exact: true }).click();
      await expect(reconnected.getByText("Live updates connected")).toBeVisible();
      await expect(reconnected.getByRole("row", { name: /CDL Current 30 days/ })).toBeVisible();
      await expect(reconnected.getByRole("row", { name: /CDL Superseded.*30 days/ })).toBeVisible();
      expect(reconnectedWire.frames.some((frame) => frame.payload.event_id === renewalEvent.id)).toBe(false);
      expect(event(renewalEvent.event_type, renewalEvent.aggregate_type, driver.driver_id).status).toBe("published");
      expect(guardedRows("select id,is_current,supersedes_item_id from driver_compliance_items where driver_id=:id order by id",
        { id: driver.driver_id })).toEqual([
        { id: original.item_id, is_current: false, supersedes_item_id: null },
        { id: renewal.item_id, is_current: true, supersedes_item_id: original.item_id },
      ]);
      expect(guardedRows("select id from outbox_events")).toEqual([]);
      console.log(`Stage C job ${jobId}, driver ${driver.driver_id}, alert events ${alertEvent.id}/${renewalEvent.id}, eligibility event ${blocked.id}`);
    });
  } finally {
    await managerContext.close();
    await dispatcherContext.close();
  }
});
