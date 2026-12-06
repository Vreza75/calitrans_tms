// Phase 10D-5A: driver roster workspace. Covers the four things this
// subphase is explicitly required to test - the roster consumer itself
// (search/loading/error/empty), the role-based response-shape
// projection (DriverOperationalOut vs DriverSensitiveOut), mixed
// eligibility states rendered together (never assume a single-state
// fixture), and OWNER_OPERATOR_WORKSPACE_VISIBLE feature visibility -
// mirroring the Mixed/empty-collection and Default-state regression
// categories in DEFINITION_OF_DONE.md.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import DriversPage from "@/app/app/drivers/page";
import type { DriverRosterEntry } from "@/lib/api/types";

const getMock = vi.fn();
const useAuthMock = vi.fn();

vi.mock("@/lib/api/client", () => ({
  apiClient: { get: (...args: unknown[]) => getMock(...args) },
}));

vi.mock("@/lib/auth/AuthContext", () => ({
  useAuth: () => useAuthMock(),
}));

// Mirrors tests/realtime-hook-integration.test.tsx's boundary - mock the
// transport, not the hook, so useRealtimeChannels' real invalidation
// wiring still runs; no live Supabase connection in CI.
vi.mock("@/lib/realtime/client", () => ({
  subscribeToChannel: (_topic: string, _onEvent: unknown, onStatus: (s: string) => void) => {
    onStatus("connected");
    return () => {};
  },
}));

function renderPage() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <DriversPage />
    </QueryClientProvider>,
  );
}

function withAuth(overrides: { visible?: boolean; canView?: boolean } = {}) {
  useAuthMock.mockReturnValue({
    currentUser: { owner_operator_workspace_visible: overrides.visible ?? true },
    hasPermission: () => overrides.canView ?? true,
  });
}

function operationalDriver(overrides: Partial<DriverRosterEntry> = {}): DriverRosterEntry {
  return {
    driver_id: 1,
    driver_name: "Alice Operator",
    phone: "555-1111",
    email: "alice@example.com",
    enrollment_id: 10,
    driver_number: 7,
    enrollment_status: "Active",
    availability: "Active",
    enrollment_version: 1,
    vehicle_truck_number: "TX-100",
    updated_at: "2026-11-30T00:00:00Z",
    eligibility_summary: "eligible",
    ...overrides,
  };
}

function sensitiveDriver(overrides: Partial<DriverRosterEntry> = {}): DriverRosterEntry {
  return {
    ...operationalDriver(),
    carrier_id: null,
    driver_license: "D1234567",
    dob: "1980-01-01",
    dashcam_number: null,
    connector_type: null,
    motive_id: null,
    vehicle_vin: "1HGCM82633A004352",
    vehicle_license_plate: "ABC-123",
    vehicle_truck_year: 2020,
    vehicle_truck_make: "Freightliner",
    vehicle_truck_weight: 33000,
    vehicle_truck_value: 90000,
    vehicle_registration_number: "REG-1",
    vehicle_registration_expires_on: "2027-01-01",
    vehicle_last_inspection_on: "2026-06-01",
    vehicle_inspection_result: "Pass",
    vehicle_suitability_status: "Verified",
    ...overrides,
  };
}

afterEach(() => {
  vi.clearAllMocks();
});

describe("DriversPage - feature visibility (OWNER_OPERATOR_WORKSPACE_VISIBLE)", () => {
  it("shows a not-yet-enabled notice and never fetches the roster when the flag is off - the actual production default", () => {
    withAuth({ visible: false });
    renderPage();
    expect(screen.getByText(/not yet enabled/)).toBeInTheDocument();
    expect(getMock).not.toHaveBeenCalled();
  });

  it("renders the roster when the flag is on and the actor has permission", async () => {
    getMock.mockResolvedValue([operationalDriver()]);
    withAuth({ visible: true, canView: true });
    renderPage();
    expect(await screen.findByText("Alice Operator")).toBeInTheDocument();
  });
});

describe("DriversPage - permission projection", () => {
  it("shows a restricted message and never fetches when the actor lacks driver:operational_view", () => {
    withAuth({ visible: true, canView: false });
    renderPage();
    expect(screen.getByText(/do not have permission/)).toBeInTheDocument();
    expect(getMock).not.toHaveBeenCalled();
  });
});

describe("DriverRosterTable - role-projected response shape", () => {
  it("renders only the operational columns for the operational (non-sensitive) shape", async () => {
    getMock.mockResolvedValue([operationalDriver()]);
    withAuth();
    renderPage();
    await screen.findByText("Alice Operator");
    expect(screen.queryByText("VIN")).not.toBeInTheDocument();
    expect(screen.queryByText("License Plate")).not.toBeInTheDocument();
  });

  it("renders the sensitive columns (VIN, license plate) when the server returns the sensitive shape", async () => {
    getMock.mockResolvedValue([sensitiveDriver()]);
    withAuth();
    renderPage();
    await screen.findByText("Alice Operator");
    expect(screen.getByText("1HGCM82633A004352")).toBeInTheDocument();
    expect(screen.getByText("ABC-123")).toBeInTheDocument();
  });
});

describe("DriverRosterTable - mixed eligibility states", () => {
  it("renders the correct badge for eligible, ineligible-with-code, unconfigured and restricted, all in the same roster", async () => {
    getMock.mockResolvedValue([
      operationalDriver({ driver_id: 1, driver_name: "Eligible Driver", eligibility_summary: "eligible" }),
      operationalDriver({ driver_id: 2, driver_name: "Ineligible Driver", eligibility_summary: "ineligible:CDL" }),
      operationalDriver({ driver_id: 3, driver_name: "Unconfigured Driver", eligibility_summary: "unconfigured" }),
      operationalDriver({ driver_id: 4, driver_name: "Restricted Driver", eligibility_summary: "restricted" }),
    ]);
    withAuth();
    renderPage();

    await screen.findByText("Eligible Driver");
    expect(screen.getByText("Eligible")).toBeInTheDocument();
    expect(screen.getByText("Ineligible (CDL)")).toBeInTheDocument();
    expect(screen.getByText("Not Configured")).toBeInTheDocument();
    expect(screen.getByText("Restricted")).toBeInTheDocument();
  });
});

describe("DriversPage - roster consumer: search, loading, error, empty", () => {
  it("passes the search term to GET /api/v1/drivers as a query param, never filtering client-side", async () => {
    getMock.mockResolvedValue([operationalDriver()]);
    withAuth();
    renderPage();
    await screen.findByText("Alice Operator");

    fireEvent.change(screen.getByPlaceholderText("Search driver name..."), { target: { value: "Smith" } });

    await waitFor(() =>
      expect(getMock).toHaveBeenLastCalledWith(expect.stringContaining("search=Smith"), expect.anything()),
    );
  });

  it("shows a loading state before the first response resolves", () => {
    getMock.mockReturnValue(new Promise(() => {}));
    withAuth();
    renderPage();
    expect(screen.getByText("Loading drivers...")).toBeInTheDocument();
  });

  it("shows an empty-state message when no drivers match - the true empty-collection case, not just a happy path", async () => {
    getMock.mockResolvedValue([]);
    withAuth();
    renderPage();
    expect(await screen.findByText(/no drivers match/i)).toBeInTheDocument();
  });

  it("shows an error state when the request fails", async () => {
    getMock.mockRejectedValue(new Error("boom"));
    withAuth();
    renderPage();
    expect(await screen.findByText(/unable to load the driver roster/i)).toBeInTheDocument();
  });
});
