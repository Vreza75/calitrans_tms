
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import DriverDetailPage from "@/app/app/drivers/[id]/page";
import NewDriverPage from "@/app/app/drivers/new/page";
import { driverKeys } from "@/lib/api/queryKeys";
import { AuthProvider, useAuth } from "@/lib/auth/AuthContext";
import { QueryProvider } from "@/lib/query/QueryProvider";
import { useQueryClient } from "@tanstack/react-query";

let routeId = "1";
vi.mock("next/navigation", () => ({ useParams: () => ({ id: routeId }), useRouter: () => ({ push: vi.fn() }) }));
let publishDriverEvent: (eventType: string, payload: object) => void;
vi.mock("@/lib/realtime/client", () => ({
  subscribeToChannel: (topic: string, onEvent: typeof publishDriverEvent) => {
    if (topic === "drivers") publishDriverEvent = onEvent;
    return () => {};
  },
}));

function publish(eventType: string, eventId = 1) {
  publishDriverEvent(eventType, { event_id: eventId, aggregate_type: "driver", aggregate_id: "1" });
}

const complianceItem = { id: 41, item_type: "CDL", identifier: "PRIVATE-CDL", expires_on: null,
  is_current: true, version: 1, status: "Pending Verification", effective_status: "Pending Verification" };

function deferredResponse() {
  let resolve!: (response: Response) => void;
  const promise = new Promise<Response>((resolveResponse) => { resolve = resolveResponse; });
  return { promise, resolve };
}

type ComplianceFixture = {
  item: typeof complianceItem | null;
  alerts?: object[];
  write?: Promise<Response>;
  history?: Promise<Response>;
};

const driver = {
  driver_id: 1,
  driver_name: "Synthetic Driver",
  enrollment_id: 10,
  enrollment_status: "Active",
  enrollment_version: 3,
  driver_number: 70,
  vehicle_truck_number: "CURRENT-TRUCK",
  eligibility_summary: "eligible",
};
const enrollments = [
  { id: 10, driver_number: 70, status: "Active", availability: "Active" },
  { id: 9, driver_number: 69, status: "Ended", availability: "Inactive", ended_at: "2026-07-01" },
];

function renderPage(options: { visible?: boolean; view?: boolean; missing?: boolean; create?: boolean; compliance?: ComplianceFixture } = {}) {
  let nextRole = options.create ? "dispatcher" : "manager";
  const requests = vi.fn();
  sessionStorage.setItem("calitrans_web_session_token", nextRole);
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const path = new URL(String(input)).pathname;
    const role = new Headers(init?.headers).get("Authorization")?.replace("Bearer ", "");
    requests(path, role);
    if (path === "/api/v1/auth/login") return Response.json({ token: nextRole });
    if (path === "/api/v1/me") {
      const permissions = options.view === false ? [] : ["driver:operational_view"];
      if (role === "manager") permissions.push("driver_compliance:view_sensitive", "driver_enrollment:manage");
      if (options.compliance && ["manager", "dispatcher"].includes(role ?? "")) {
        permissions.push("driver_compliance:view_summary");
        if (role === "manager") permissions.push("driver_compliance:verify");
      }
      return Response.json({ role, permissions, owner_operator_workspace_visible: options.visible ?? true });
    }
    if (path === "/api/v1/drivers/1") {
      if (options.missing) return Response.json({ error: { message: "Driver not found." } }, { status: 404 });
      return Response.json(role === "manager" ? { ...driver, vehicle_vin: "PRIVATE-VIN" } : driver);
    }
    if (path === "/api/v1/drivers/1/enrollments") return Response.json(enrollments);
    if (path === "/api/v1/enrollments/9/vehicle-history") {
      return Response.json([{ id: 2, truck_number: "FORMER-TRUCK", vin: "HISTORY-VIN", ended_at: "2026-07-01" }]);
    }
    if (path === "/api/v1/enrollments/10/vehicle-history") {
      return Response.json([{ id: 3, truck_number: "HISTORY-CURRENT", vin: "CURRENT-HISTORY-VIN" }]);
    }
    if (options.compliance) {
      const { item, alerts, write, history } = options.compliance;
      if (init?.method === "POST") {
        requests("compliance payload", JSON.parse(String(init.body)));
        return write ?? Response.json({ item_id: 42 });
      }
      if (path.endsWith("/item-types")) return Response.json([{ item_type: "CDL", display_name: "CDL", is_mandatory_for_dispatch: true }]);
      if (path.endsWith("/eligibility")) return Response.json({ decision: "INELIGIBLE", blocking_reasons: [] });
      if (path.endsWith("/compliance")) return Response.json(!item ? [] : role === "manager" ? [item] : [{ item_type: "CDL", eligible: false }]);
      if (path.endsWith("/history")) return history ?? Response.json([]);
      if (path.endsWith("/alerts")) return Response.json(alerts ?? []);
    }
    throw new Error("Unexpected request " + path);
  });
  function SessionPage() {
    const auth = useAuth();
    const client = useQueryClient();
    return (
      <>
        <button onClick={() => auth.signOut()}>Sign out test session</button>
        <button onClick={() => void auth.signIn("test@example.test", "test")}>Sign in test session</button>
        <button onClick={() => requests("cached detail", client.getQueryData(driverKeys.detail(1)),
          client.getQueryData(driverKeys.vehicleHistory(10)))}>
          Inspect detail cache
        </button>
        <button onClick={() => requests("cached compliance history", client.getQueryData(driverKeys.complianceHistory(1)))}>
          Inspect compliance history cache
        </button>
        {auth.isAuthenticated && (options.create ? <NewDriverPage /> : <DriverDetailPage />)}
      </>
    );
  }
  render(<QueryProvider><AuthProvider><SessionPage /></AuthProvider></QueryProvider>);
  return { requests, setNextRole: (role: string) => { nextRole = role; } };
}

beforeEach(() => { routeId = "1"; sessionStorage.clear(); });
afterEach(() => vi.restoreAllMocks());

describe("direct driver detail route", () => {
  it.each([
    [{ visible: false }, "The owner-operator workspace is not yet enabled"],
    [{ view: false }, "You do not have permission to view this driver"],
  ])("gates the detail request for %j", async (options, notice) => {
    const { requests } = renderPage(options);
    expect(await screen.findByText(new RegExp(notice))).toBeInTheDocument();
    expect(requests.mock.calls.map(([path]) => path)).toEqual(["/api/v1/me"]);
  });

  it.each(["nope", "0", "-1", "1.5", "0x10", "1e2", "9007199254740993"])("rejects invalid ID %s before fetching", async (id) => {
    routeId = id;
    const { requests } = renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid driver ID");
    expect(requests.mock.calls.map(([path]) => path)).toEqual(["/api/v1/me"]);
  });

  it("shows a permission notice on the direct create route for a dispatcher", async () => {
    const { requests } = renderPage({ create: true });
    expect(await screen.findByRole("alert")).toHaveTextContent("You do not have permission to add drivers.");
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
    expect(requests.mock.calls.map(([path]) => path)).toEqual(["/api/v1/me"]);
  });

  it("shows a scoped error for a valid missing ID", async () => {
    renderPage({ missing: true });
    expect(await screen.findByRole("alert", {}, { timeout: 2500 })).toHaveTextContent("Driver not found.");
  });
});

describe("driver vehicle history and session boundaries", () => {
  it("opens former enrollment vehicles as read-only and returns to the latest enrollment", async () => {
    const { requests } = renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Enrollment" }, { timeout: 3000 }));
    fireEvent.click(await screen.findByRole("button", { name: "View vehicles for driver #69" }));
    expect(await screen.findByText("FORMER-TRUCK")).toBeInTheDocument();
    expect(requests).toHaveBeenCalledWith("/api/v1/enrollments/9/vehicle-history", "manager");
    expect(screen.queryByRole("form", { name: "Replace truck" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show latest enrollment history" }));
    expect(await screen.findByText("HISTORY-CURRENT")).toBeInTheDocument();
    expect(screen.getByText("CURRENT-TRUCK")).toBeInTheDocument();
  });

  it.each(["dispatcher", "accounting"])("clears manager data before switching to %s in the same tab", async (role) => {
    const { requests, setNextRole } = renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Vehicle" }, { timeout: 3000 }));
    expect(await screen.findByText("PRIVATE-VIN")).toBeInTheDocument();
    expect(await screen.findByText("CURRENT-HISTORY-VIN")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Sign out test session" }));
    fireEvent.click(screen.getByRole("button", { name: "Inspect detail cache" }));
    expect(requests).toHaveBeenCalledWith("cached detail", undefined, undefined);
    setNextRole(role);
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Sign in test session" })));
    await waitFor(() => expect(requests).toHaveBeenCalledWith("/api/v1/drivers/1", role));
    fireEvent.click(await screen.findByRole("button", { name: "Vehicle" }, { timeout: 3000 }));
    expect(await screen.findByText("CURRENT-TRUCK")).toBeInTheDocument();
    expect(screen.queryByText("PRIVATE-VIN")).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Vehicle History" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Enrollment" }));
    expect(await screen.findByRole("row", { name: /69 Ended/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /View vehicles/ })).not.toBeInTheDocument();
    expect(requests.mock.calls.filter(([path, actor]) =>
      path.includes("vehicle-history") && actor === role,
    )).toEqual([]);
  });
});


describe("compliance route with actual queries and realtime invalidation", () => {
  async function openCompliance() {
    fireEvent.click(await screen.findByRole("button", { name: "Compliance" }));
    await screen.findByRole("row", { name: /^CDL Yes/ });
  }

  it.each(["Add Record", "Renew"])("preserves and blocks a stale %s draft until discard", async (action) => {
    const fixture: ComplianceFixture = { item: action === "Renew" ? complianceItem : null };
    const { requests } = renderPage({ compliance: fixture });
    await openCompliance();
    fireEvent.click(screen.getByRole("button", { name: action }));
    const form = screen.getByRole("form");
    const input = within(form).getByLabelText("Identifier");
    fireEvent.change(input, { target: { value: "preserved draft" } });

    fixture.item = { ...complianceItem, version: 2, identifier: "NEWER-CDL" };
    await act(async () => publish("driver.eligibility_changed"));
    await screen.findByText(/NEWER-CDL/);
    expect(input).toHaveValue("preserved draft");
    expect(within(form).getByRole("button", { name: /submit renewal|add record/i })).toBeDisabled();
    expect(within(form).getByRole("alert")).toHaveTextContent(/discard/i);
    expect(requests.mock.calls.filter(([path]) => path === "compliance payload")).toEqual([]);

    fireEvent.click(within(form).getByRole("button", { name: "Discard Draft" }));
    fireEvent.click(screen.getByRole("button", { name: "Renew" }));
    fireEvent.change(screen.getByLabelText("Identifier"), { target: { value: "new draft" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit Renewal" }));
    await waitFor(() => expect(requests).toHaveBeenCalledWith("compliance payload", expect.objectContaining({
      expected_current_item_id: 41, expected_current_version: 2, identifier: "new draft",
    })));
  });

  it.each(["Add Record", "Renew"])("preserves and locks a %s draft after an API 409", async (action) => {
    const item = action === "Renew" ? complianceItem : null;
    const submit = action === "Renew" ? "Submit Renewal" : "Add Record";
    const fixture: ComplianceFixture = { item, write: Promise.resolve(Response.json({}, { status: 409 })) };
    const { requests } = renderPage({ compliance: fixture });
    await openCompliance();
    fireEvent.click(screen.getByRole("button", { name: action }));
    const form = screen.getByRole("form");
    fireEvent.change(within(form).getByLabelText("Identifier"), { target: { value: "draft" } });
    fireEvent.click(within(form).getByRole("button", { name: submit }));
    expect(await within(form).findByRole("alert")).toHaveTextContent(/discard/i);
    expect(requests).toHaveBeenCalledWith("compliance payload", expect.objectContaining({
      expected_current_item_id: item?.id ?? null, expected_current_version: item?.version ?? null, identifier: "draft",
    }));
    expect(within(form).getByLabelText("Identifier")).toHaveValue("draft");
    expect(within(form).getByRole("button", { name: submit })).toBeDisabled();
  });

  it("pins the current version at first input after refreshing an untouched form", async () => {
    const fixture: ComplianceFixture = { item: complianceItem };
    const { requests } = renderPage({ compliance: fixture });
    await openCompliance();
    fireEvent.click(screen.getByRole("button", { name: "Renew" }));
    fixture.item = { ...complianceItem, version: 2, identifier: "REFRESHED-CDL" };
    await act(async () => publish("driver.eligibility_changed"));
    await screen.findByText(/REFRESHED-CDL/);
    fireEvent.change(screen.getByLabelText("Identifier"), { target: { value: "first input" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit Renewal" }));
    await waitFor(() => expect(requests).toHaveBeenCalledWith("compliance payload", expect.objectContaining({
      expected_current_item_id: 41, expected_current_version: 2, identifier: "first input",
    })));
  });

  it("refetches and renders sweep alerts through the mounted query", async () => {
    const fixture: ComplianceFixture = { item: complianceItem, alerts: [] };
    renderPage({ compliance: fixture });
    await openCompliance();
    await screen.findByText("No compliance alerts.");
    fixture.alerts = [{ id: 1, compliance_item_id: 41, item_type: "CDL", is_current: true, threshold_days: 30,
      triggered_at: "synthetic time", acknowledged_at: null }];
    await act(async () => publish("driver.compliance_alerts_changed"));
    expect(await screen.findByRole("row", { name: /CDL Current 30 days/ })).toBeInTheDocument();
  });

  it("ignores an obsolete manager write 401 and late sensitive success after a role change", async () => {
    const write = deferredResponse();
    const history = deferredResponse();
    const { requests, setNextRole } = renderPage({
      compliance: { item: complianceItem, write: write.promise, history: history.promise },
    });
    await openCompliance();
    fireEvent.click(screen.getByRole("button", { name: "Verify" }));
    await waitFor(() => expect(requests).toHaveBeenCalledWith("/api/v1/compliance/41/verify", "manager"));
    expect(requests).toHaveBeenCalledWith("/api/v1/drivers/1/compliance/history", "manager");
    setNextRole("dispatcher");
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Sign in test session" })));
    await openCompliance();
    await act(async () => {
      write.resolve(Response.json({}, { status: 401 }));
      history.resolve(Response.json([{ ...complianceItem, identifier: "LATE-PRIVATE" }]));
    });
    expect(screen.getByText("Not eligible")).toBeInTheDocument();
    expect(screen.queryByText(/PRIVATE/)).not.toBeInTheDocument();
    expect(sessionStorage.getItem("calitrans_web_session_token")).toBe("dispatcher");
    fireEvent.click(screen.getByRole("button", { name: "Inspect compliance history cache" }));
    expect(requests).toHaveBeenCalledWith("cached compliance history", undefined);
    expect(requests.mock.calls.filter(([path, role]) =>
      /compliance\/(alerts|history)/.test(path) && role === "dispatcher")).toEqual([]);
  });

  it("still signs out on a current-session compliance 401", async () => {
    renderPage({ compliance: { item: complianceItem, write: Promise.resolve(Response.json({}, { status: 401 })) } });
    await openCompliance();
    fireEvent.click(screen.getByRole("button", { name: "Verify" }));
    await waitFor(() => expect(sessionStorage.getItem("calitrans_web_session_token")).toBeNull());
    expect(screen.queryByRole("button", { name: "Compliance" })).not.toBeInTheDocument();
  });
});
