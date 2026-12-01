
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import DriverDetailPage from "@/app/app/drivers/[id]/page";
import NewDriverPage from "@/app/app/drivers/new/page";
import { driverKeys } from "@/lib/api/queryKeys";
import { AuthProvider, useAuth } from "@/lib/auth/AuthContext";
import { QueryProvider } from "@/lib/query/QueryProvider";
import { useQueryClient } from "@tanstack/react-query";

let routeId = "1";
vi.mock("next/navigation", () => ({ useParams: () => ({ id: routeId }), useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@/lib/realtime/useRealtimeChannels", () => ({
  useRealtimeChannels: () => "disconnected",
}));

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

function renderPage(options: { visible?: boolean; view?: boolean; missing?: boolean; create?: boolean } = {}) {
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
