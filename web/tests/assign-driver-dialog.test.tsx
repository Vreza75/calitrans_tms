// Phase 10D-5D: the Dispatch Board's AssignDriverDialog, extended with
// stable driver-id selection, an explicit planned window, authoritative
// availability/eligibility/vehicle display, outstanding-assignment
// lifecycle actions/history, and cancel-then-reassign. Mirrors
// tests/driver-detail-forms.test.tsx's depth.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DispatchCard } from "@/components/dispatch/DispatchCard";
import { invalidateForEvent } from "@/lib/realtime/invalidationMap";
import { AssignDriverDialog } from "@/components/dispatch/AssignDriverDialog";
import { loadKeys } from "@/lib/api/queryKeys";
import type { LoadListItem } from "@/lib/api/types";

const getMock = vi.fn();
const postMock = vi.fn();
const useAuthMock = vi.fn();

vi.mock("@/lib/api/client", () => ({
  apiClient: {
    get: (...args: unknown[]) => getMock(...args),
    post: (...args: unknown[]) => postMock(...args),
  },
  ApiError: class ApiError extends Error {
    status: number;
    details?: { reason: string };
    constructor(status: number, message = "error", reason?: string) {
      super(message);
      this.status = status;
      this.details = reason ? { reason } : undefined;
    }
  },
}));

vi.mock("@/lib/auth/AuthContext", () => ({
  useAuth: () => useAuthMock(),
}));

function withFlags(overrides: { featuresEnabled?: boolean; eligibilityEnforced?: boolean } = {}) {
  useAuthMock.mockReturnValue({
    currentUser: {
      owner_operator_features_enabled: overrides.featuresEnabled ?? false,
      owner_operator_eligibility_enforced: overrides.eligibilityEnforced ?? false,
    },
    hasPermission: () => true,
  });
}

function renderWithClient(ui: React.ReactElement) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 30_000 } } });
  return { queryClient, ...render(ui, { wrapper: ({ children }) => <QueryClientProvider client={queryClient}>{children}</QueryClientProvider> }) };
}

afterEach(() => vi.clearAllMocks());

function load(overrides: Partial<LoadListItem> = {}): LoadListItem {
  return {
    id: 42, type: "Local Import", booking_number: "BKG-042", reference_number: "", container_number: "",
    customer: "Acme", port: "Port of LA", warehouse: "", status: "Booking Verified",
    driver_name: "", truck_assigned: "", delivery_need_date: null, document_cutoff: null,
    invoice_status: "", driver_pay_status: "", updated_at: null,
    ...overrides,
  };
}

const JOHN_A = { driver_id: 101, driver_name: "John Smith", phone: "555-0101", truck_number: "TX-101" };
const JOHN_B = { driver_id: 102, driver_name: "John Smith", phone: "555-0102", truck_number: "TX-102" };
const DRIVERS = [JOHN_A, JOHN_B];

function mockDefaultFetches(overrides: Record<string, unknown> = {}) {
  getMock.mockImplementation((url: string) => {
    if (url === "/api/v1/drivers/active") return Promise.resolve(overrides.drivers ?? DRIVERS);
    if (url.startsWith("/api/v1/drivers/")) {
      const driver = DRIVERS.find((candidate) => url.endsWith("/" + candidate.driver_id));
      return Promise.resolve({ driver_id: driver?.driver_id, driver_name: driver?.driver_name,
        vehicle_truck_number: driver?.truck_number, enrollment_id: 10, enrollment_version: 1,
        enrollment_status: "Active", eligibility_summary: "eligible",
        ...(overrides.driverDetail as object ?? {}) });
    }
    if (url.endsWith("/assignments")) return Promise.resolve(overrides.assignments ?? []);
    throw new Error(`Unexpected GET ${url}`);
  });
}

describe("AssignDriverDialog - feature-off compatibility", () => {
  it("renders the legacy form with no window/eligibility/lifecycle UI when the flag is off", async () => {
    withFlags({ featuresEnabled: false });
    mockDefaultFetches();
    renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);

    await screen.findByLabelText("Driver");
    expect(screen.queryByLabelText("Planned Start")).not.toBeInTheDocument();
    expect(screen.queryByText("Availability")).not.toBeInTheDocument();
    expect(screen.queryByText("Current Proposal")).not.toBeInTheDocument();
    expect(screen.queryByText("Assignment History")).not.toBeInTheDocument();
    // Feature-off compatibility: the legacy GET /assignments call this
    // dialog makes only when featuresEnabled is true never fires.
    expect(getMock).not.toHaveBeenCalledWith(expect.stringMatching(/\/assignments$/), expect.anything());
  });

  it("still sends driver_id (harmless when the flag is off) alongside the unchanged legacy payload shape", async () => {
    withFlags({ featuresEnabled: false });
    mockDefaultFetches();
    postMock.mockResolvedValue({ ok: true, reason: "", status: "Booking Verified", closeout_stage: "" });
    const onClose = vi.fn();
    renderWithClient(<AssignDriverDialog load={load()} onClose={onClose} />);

    await screen.findByLabelText("Driver");
    fireEvent.change(screen.getByLabelText("Driver"), { target: { value: "101" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Assign" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Assign" }));

    await waitFor(() => expect(postMock).toHaveBeenCalled());
    const [, body] = postMock.mock.calls[0];
    expect(body).toMatchObject({
      driver: "John Smith", truck: "TX-101", driver_id: 101,
      planned_starts_at: null, planned_ends_at: null,
    });
    expect(onClose).toHaveBeenCalled();
  });
});

describe("AssignDriverDialog - duplicate driver names resolved by id", () => {
  it("selects the correct same-named driver's own truck by driver_id, never by name match", async () => {
    withFlags({ featuresEnabled: false });
    mockDefaultFetches();
    renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);

    await screen.findByLabelText("Driver");
    fireEvent.change(screen.getByLabelText("Driver"), { target: { value: "102" } });
    expect(screen.getByLabelText("Truck")).toHaveValue("TX-102");

    fireEvent.change(screen.getByLabelText("Driver"), { target: { value: "101" } });
    expect(screen.getByLabelText("Truck")).toHaveValue("TX-101");
  });

  it("submits the selected duplicate-named driver's correct driver_id", async () => {
    withFlags({ featuresEnabled: true });
    mockDefaultFetches({ driverDetail: { driver_id: 102, driver_name: "John Smith", availability: "Active", eligibility_summary: "eligible" } });
    postMock.mockResolvedValue({ ok: true, reason: "", status: "Booking Verified", closeout_stage: "" });
    renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);

    await screen.findByLabelText("Driver");
    fireEvent.change(screen.getByLabelText("Driver"), { target: { value: "102" } });
    fireEvent.change(await screen.findByLabelText("Planned Start"), { target: { value: "2026-12-10T08:00" } });
    fireEvent.change(screen.getByLabelText("Planned End"), { target: { value: "2026-12-10T12:00" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Assign" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Assign" }));

    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock.mock.calls[0][1]).toMatchObject({ driver_id: 102, truck: "TX-102" });
  });
});

describe("AssignDriverDialog - planned-window validation and timezone correctness", () => {
  it("requires both start and end before enabling submit once a driver is selected", async () => {
    withFlags({ featuresEnabled: true });
    mockDefaultFetches({ driverDetail: { availability: "Active", eligibility_summary: "eligible" } });
    renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);

    await screen.findByLabelText("Driver");
    fireEvent.change(screen.getByLabelText("Driver"), { target: { value: "101" } });
    expect(screen.getByRole("button", { name: "Assign" })).toBeDisabled();
    expect(screen.getByText(/explicit planned start and end/i)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Planned Start"), { target: { value: "2026-12-10T08:00" } });
    expect(screen.getByRole("button", { name: "Assign" })).toBeDisabled();

    fireEvent.change(screen.getByLabelText("Planned End"), { target: { value: "2026-12-10T12:00" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Assign" })).toBeEnabled());
  });

  it("rejects an end time at or before the start time, client-side, before ever submitting", async () => {
    withFlags({ featuresEnabled: true });
    mockDefaultFetches({ driverDetail: { availability: "Active", eligibility_summary: "eligible" } });
    renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);

    await screen.findByLabelText("Driver");
    fireEvent.change(screen.getByLabelText("Driver"), { target: { value: "101" } });
    fireEvent.change(screen.getByLabelText("Planned Start"), { target: { value: "2026-12-10T12:00" } });
    fireEvent.change(screen.getByLabelText("Planned End"), { target: { value: "2026-12-10T08:00" } });

    expect(screen.getByText(/end must be after the planned start/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Assign" })).toBeDisabled();
    expect(postMock).not.toHaveBeenCalled();
  });

  it("converts the local planned window to an unambiguous UTC instant regardless of host timezone", async () => {
    const originalTz = process.env.TZ;
    process.env.TZ = "America/Chicago"; // CDT in December is actually CST (-06:00)
    try {
      withFlags({ featuresEnabled: true });
      mockDefaultFetches({ driverDetail: { availability: "Active", eligibility_summary: "eligible" } });
      postMock.mockResolvedValue({ ok: true, reason: "", status: "Booking Verified", closeout_stage: "" });
      renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);

      await screen.findByLabelText("Driver");
      fireEvent.change(screen.getByLabelText("Driver"), { target: { value: "101" } });
      fireEvent.change(screen.getByLabelText("Planned Start"), { target: { value: "2026-12-10T08:00" } });
      fireEvent.change(screen.getByLabelText("Planned End"), { target: { value: "2026-12-10T12:00" } });
      await waitFor(() => expect(screen.getByRole("button", { name: "Assign" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Assign" }));

      await waitFor(() => expect(postMock).toHaveBeenCalled());
      const [, body] = postMock.mock.calls[0];
      expect(body.planned_starts_at).toBe("2026-12-10T14:00:00.000Z");
      expect(body.planned_ends_at).toBe("2026-12-10T18:00:00.000Z");
    } finally {
      if (originalTz === undefined) delete process.env.TZ;
      else process.env.TZ = originalTz;
    }
  });
});

describe("AssignDriverDialog - authoritative availability/eligibility/vehicle display", () => {
  it("renders the server-computed availability, vehicle, and eligibility badge for the selected driver", async () => {
    withFlags({ featuresEnabled: true, eligibilityEnforced: true });
    mockDefaultFetches({
      driverDetail: { availability: "Inactive", vehicle_truck_number: "TX-900", eligibility_summary: "ineligible:CDL" },
    });
    renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);

    await screen.findByLabelText("Driver");
    fireEvent.change(screen.getByLabelText("Driver"), { target: { value: "101" } });

    expect(await screen.findByText("Inactive")).toBeInTheDocument();
    expect(screen.getByText("TX-900")).toBeInTheDocument();
    expect(screen.getByText(/Ineligible \(CDL\)/)).toBeInTheDocument();
    expect(screen.queryByText("(not enforced)")).not.toBeInTheDocument();
  });

  it("notes when eligibility is not currently enforced", async () => {
    withFlags({ featuresEnabled: true, eligibilityEnforced: false });
    mockDefaultFetches({ driverDetail: { availability: "Active", eligibility_summary: "eligible" } });
    renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);

    await screen.findByLabelText("Driver");
    fireEvent.change(screen.getByLabelText("Driver"), { target: { value: "101" } });

    expect(await screen.findByText("(not enforced)")).toBeInTheDocument();
  });
});

describe("AssignDriverDialog - outstanding assignment lifecycle and history", () => {
  it("shows Accept/Decline/Cancel for a Proposed assignment and hides the propose form", async () => {
    withFlags({ featuresEnabled: true });
    mockDefaultFetches({
      assignments: [
        { id: 7, enrollment_id: 1, load_id: 42, planned_starts_at: "2026-12-10T14:00:00.000Z",
          planned_ends_at: "2026-12-10T18:00:00.000Z", appointment_at: null, actual_start_at: null,
          actual_end_at: null, status: "Proposed", decline_reason: null, version: 1,
          created_at: "2026-12-01T00:00:00.000Z", responded_at: null },
      ],
    });
    renderWithClient(<AssignDriverDialog load={load({ driver_name: "John Smith", truck_assigned: "TX-101" })} onClose={vi.fn()} />);

    await screen.findByText("Current Proposal");
    expect(screen.queryByLabelText("Driver")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Accept" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Decline" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cancel Proposal" })).toBeInTheDocument();
  });

  it("hides Decline for an Accepted assignment (that transition stays disabled per the plan)", async () => {
    withFlags({ featuresEnabled: true });
    mockDefaultFetches({
      assignments: [
        { id: 7, enrollment_id: 1, load_id: 42, planned_starts_at: "2026-12-10T14:00:00.000Z",
          planned_ends_at: "2026-12-10T18:00:00.000Z", appointment_at: null, actual_start_at: null,
          actual_end_at: null, status: "Accepted", decline_reason: null, version: 2,
          created_at: "2026-12-01T00:00:00.000Z", responded_at: "2026-12-01T01:00:00.000Z" },
      ],
    });
    renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);

    await screen.findByText("Current Proposal");
    expect(screen.queryByRole("button", { name: "Accept" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Decline" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cancel Proposal" })).toBeInTheDocument();
  });

  it("submits the live version at accept-click time and surfaces a stale-version 409 as a conflict message", async () => {
    withFlags({ featuresEnabled: true });
    mockDefaultFetches({
      assignments: [
        { id: 7, enrollment_id: 1, load_id: 42, planned_starts_at: "2026-12-10T14:00:00.000Z",
          planned_ends_at: "2026-12-10T18:00:00.000Z", appointment_at: null, actual_start_at: null,
          actual_end_at: null, status: "Proposed", decline_reason: null, version: 3,
          created_at: "2026-12-01T00:00:00.000Z", responded_at: null },
      ],
    });
    const { ApiError } = await import("@/lib/api/client");
    postMock.mockRejectedValue(new ApiError(409, "This assignment was changed by someone else. Refresh and try again."));
    renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);

    await screen.findByText("Current Proposal");
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));

    await waitFor(() => expect(postMock).toHaveBeenCalledWith("/api/v1/assignments/7/accept", { expected_version: 3 }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/changed by someone else/i);
  });

  it("requires a non-blank reason before Decline is enabled", async () => {
    withFlags({ featuresEnabled: true });
    mockDefaultFetches({
      assignments: [
        { id: 7, enrollment_id: 1, load_id: 42, planned_starts_at: "2026-12-10T14:00:00.000Z",
          planned_ends_at: "2026-12-10T18:00:00.000Z", appointment_at: null, actual_start_at: null,
          actual_end_at: null, status: "Proposed", decline_reason: null, version: 1,
          created_at: "2026-12-01T00:00:00.000Z", responded_at: null },
      ],
    });
    renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);

    await screen.findByText("Current Proposal");
    expect(screen.getByRole("button", { name: "Decline" })).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Decline reason"), { target: { value: "driver unavailable" } });
    expect(screen.getByRole("button", { name: "Decline" })).not.toBeDisabled();
  });

  it("renders full assignment history, including declined/cancelled rows", async () => {
    withFlags({ featuresEnabled: true });
    mockDefaultFetches({
      assignments: [
        { id: 5, enrollment_id: 1, load_id: 42, planned_starts_at: "2026-12-09T14:00:00.000Z",
          planned_ends_at: "2026-12-09T18:00:00.000Z", appointment_at: null, actual_start_at: null,
          actual_end_at: null, status: "Declined", decline_reason: "no longer available", version: 2,
          created_at: "2026-11-30T00:00:00.000Z", responded_at: "2026-11-30T01:00:00.000Z" },
      ],
    });
    renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);

    await screen.findByText("Assignment History");
    expect(screen.getByText("Declined")).toBeInTheDocument();
    expect(screen.getByText("no longer available")).toBeInTheDocument();
    // No outstanding assignment (Declined is terminal) - the propose form is shown, not the lifecycle panel.
    expect(screen.getByLabelText("Driver")).toBeInTheDocument();
  });

  it("empty history renders a plain message, not an empty table", async () => {
    withFlags({ featuresEnabled: true });
    mockDefaultFetches({ assignments: [] });
    renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);
    expect(await screen.findByText("No assignment history for this load.")).toBeInTheDocument();
  });
});

describe("AssignDriverDialog - cancellation followed by a separate reassignment proposal", () => {
  it("returns to a blank propose form after cancelling, rather than auto-refilling the cancelled driver", async () => {
    withFlags({ featuresEnabled: true });
    let outstanding = true;
    getMock.mockImplementation((url: string) => {
      if (url === "/api/v1/drivers/active") return Promise.resolve(DRIVERS);
      if (url.endsWith("/assignments")) {
        return Promise.resolve(
          outstanding
            ? [{ id: 7, enrollment_id: 1, load_id: 42, planned_starts_at: "2026-12-10T14:00:00.000Z",
                planned_ends_at: "2026-12-10T18:00:00.000Z", appointment_at: null, actual_start_at: null,
                actual_end_at: null, status: "Proposed", decline_reason: null, version: 1,
                created_at: "2026-12-01T00:00:00.000Z", responded_at: null }]
            : [],
        );
      }
      throw new Error(`Unexpected GET ${url}`);
    });
    postMock.mockImplementation(async () => {
      outstanding = false;
      return { assignment_id: 7, status: "Cancelled", version: 2, changed: true };
    });
    renderWithClient(<AssignDriverDialog load={load({ driver_name: "John Smith", truck_assigned: "TX-101" })} onClose={vi.fn()} />);

    await screen.findByText("Current Proposal");
    fireEvent.click(screen.getByRole("button", { name: "Cancel Proposal" }));

    await screen.findByLabelText("Driver");
    expect(screen.getByLabelText("Driver")).toHaveValue("");
    expect(screen.queryByText("Current Proposal")).not.toBeInTheDocument();
  });
});

describe("AssignDriverDialog - scheduling, eligibility, and maintenance conflicts on proposal", () => {
  it("displays a scheduling-overlap conflict verbatim", async () => {
    withFlags({ featuresEnabled: true });
    mockDefaultFetches({ driverDetail: { availability: "Active", eligibility_summary: "eligible" } });
    const { ApiError } = await import("@/lib/api/client");
    postMock.mockRejectedValue(new ApiError(409, "Overlapping assignment window for this driver.", "assignment_overlap"));
    renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);

    await screen.findByLabelText("Driver");
    fireEvent.change(screen.getByLabelText("Driver"), { target: { value: "101" } });
    fireEvent.change(screen.getByLabelText("Planned Start"), { target: { value: "2026-12-10T08:00" } });
    fireEvent.change(screen.getByLabelText("Planned End"), { target: { value: "2026-12-10T12:00" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Assign" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Assign" }));

    expect(await screen.findByText(/overlapping assignment window/i)).toBeInTheDocument();
    expect(screen.getByLabelText("Planned Start")).toBeEnabled();
    expect(screen.getByLabelText("Planned End")).toHaveValue("2026-12-10T12:00");
    postMock.mockResolvedValue({});
    fireEvent.change(screen.getByLabelText("Planned Start"), { target: { value: "2026-12-10T09:00" } });
    fireEvent.click(screen.getByRole("button", { name: "Assign" }));
    await waitFor(() => expect(postMock).toHaveBeenLastCalledWith("/api/v1/loads/42/assign-driver",
      expect.objectContaining({ planned_starts_at: "2026-12-10T15:00:00.000Z", expected_driver: "" })));
  });

  it("displays an eligibility-block validation error verbatim", async () => {
    withFlags({ featuresEnabled: true, eligibilityEnforced: true });
    mockDefaultFetches({ driverDetail: { availability: "Active", eligibility_summary: "ineligible:CDL" } });
    const { ApiError } = await import("@/lib/api/client");
    postMock.mockRejectedValue(new ApiError(422, "Driver 101 is not eligible for dispatch (INELIGIBLE): ['COMPLIANCE_EXPIRED']."));
    renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);

    await screen.findByLabelText("Driver");
    fireEvent.change(screen.getByLabelText("Driver"), { target: { value: "101" } });
    fireEvent.change(screen.getByLabelText("Planned Start"), { target: { value: "2026-12-10T08:00" } });
    fireEvent.change(screen.getByLabelText("Planned End"), { target: { value: "2026-12-10T12:00" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Assign" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Assign" }));

    expect(await screen.findByText(/not eligible for dispatch/i)).toBeInTheDocument();
  });

  it("displays a maintenance-mode block verbatim", async () => {
    withFlags({ featuresEnabled: true });
    mockDefaultFetches({ driverDetail: { availability: "Active", eligibility_summary: "eligible" } });
    const { ApiError } = await import("@/lib/api/client");
    postMock.mockRejectedValue(new ApiError(400, "The owner-operator domain is in maintenance mode."));
    renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);

    await screen.findByLabelText("Driver");
    fireEvent.change(screen.getByLabelText("Driver"), { target: { value: "101" } });
    fireEvent.change(screen.getByLabelText("Planned Start"), { target: { value: "2026-12-10T08:00" } });
    fireEvent.change(screen.getByLabelText("Planned End"), { target: { value: "2026-12-10T12:00" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Assign" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Assign" }));

    expect(await screen.findByText(/maintenance mode/i)).toBeInTheDocument();
  });

  it("shows an unauthorized actor's 403 verbatim without crashing", async () => {
    withFlags({ featuresEnabled: false });
    mockDefaultFetches();
    const { ApiError } = await import("@/lib/api/client");
    postMock.mockRejectedValue(new ApiError(403, "You do not have permission to perform this action."));
    renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);

    await screen.findByLabelText("Driver");
    fireEvent.change(screen.getByLabelText("Driver"), { target: { value: "101" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Assign" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Assign" }));

    expect(await screen.findByText(/do not have permission/i)).toBeInTheDocument();
  });
});

describe("AssignDriverDialog - stale draft preserved across a background refresh, explicit discard required", () => {
  it("keeps the pinned expected_driver/expected_truck captured at first edit, not the load prop refreshed afterward", async () => {
    withFlags({ featuresEnabled: false });
    mockDefaultFetches();
    postMock.mockResolvedValue({ ok: true, reason: "", status: "Booking Verified", closeout_stage: "" });
    const { rerender } = renderWithClient(
      <AssignDriverDialog load={load({ driver_name: "Original Driver", truck_assigned: "TX-000" })} onClose={vi.fn()} />,
    );

    await screen.findByLabelText("Driver");
    fireEvent.change(screen.getByLabelText("Driver"), { target: { value: "101" } });

    const refreshed = load({ driver_name: "Someone Else", truck_assigned: "TX-999" });
    rerender(<AssignDriverDialog load={refreshed} onClose={vi.fn()} />);

    await waitFor(() => expect(screen.getByRole("button", { name: "Assign" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Assign" }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    const [, body] = postMock.mock.calls[0];
    expect(body.expected_driver).toBe("Original Driver");
    expect(body.expected_truck).toBe("TX-000");
  });

  it("preserves the draft and blocks resubmission on a 409 until explicit discard", async () => {
    withFlags({ featuresEnabled: false });
    mockDefaultFetches();
    const { ApiError } = await import("@/lib/api/client");
    postMock.mockRejectedValue(new ApiError(409, "This load's driver assignment was changed by someone else. Refresh and try again.", "stale_assignment"));
    renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);

    await screen.findByLabelText("Driver");
    fireEvent.change(screen.getByLabelText("Driver"), { target: { value: "101" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Assign" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Assign" }));

    expect(await screen.findByText(/was changed by someone else/i)).toBeInTheDocument();
    expect(screen.getByLabelText("Driver")).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: /discard this draft/i }));
    expect(screen.getByLabelText("Driver")).not.toBeDisabled();
    expect(screen.getByLabelText("Driver")).toHaveValue("");
  });
});

describe("AssignDriverDialog - realtime refresh", () => {
  it("submits the refetched version after a realtime-driven invalidation, not the one read at mount", async () => {
    withFlags({ featuresEnabled: true });
    let version = 1;
    getMock.mockImplementation((url: string) => {
      if (url === "/api/v1/drivers/active") return Promise.resolve(DRIVERS);
      if (url.endsWith("/assignments")) {
        return Promise.resolve([
          { id: 7, enrollment_id: 1, load_id: 42, planned_starts_at: "2026-12-10T14:00:00.000Z",
            planned_ends_at: "2026-12-10T18:00:00.000Z", appointment_at: null, actual_start_at: null,
            actual_end_at: null, status: "Proposed", decline_reason: null, version,
            created_at: "2026-12-01T00:00:00.000Z", responded_at: null },
        ]);
      }
      throw new Error(`Unexpected GET ${url}`);
    });
    postMock.mockResolvedValue({ assignment_id: 7, status: "Accepted", version: 6, changed: true });
    const { queryClient } = renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);

    await screen.findByText("Current Proposal");

    // Simulates a concurrent accept elsewhere bumping the row's version,
    // then the realtime invalidation map's handling of
    // assignment.status_changed (lib/realtime/invalidationMap.ts)
    // invalidating loadKeys.assignments(42) - the dialog's query
    // refetches and picks up the live row, exactly as production would.
    version = 5;
    await queryClient.invalidateQueries({ queryKey: loadKeys.assignments(42) });
    await waitFor(() => expect(getMock).toHaveBeenCalledTimes(3)); // active drivers + 2 assignment fetches

    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    await waitFor(() =>
      expect(postMock).toHaveBeenCalledWith("/api/v1/assignments/7/accept", { expected_version: 5 }),
    );
  });
});

const proposal = {
  id: 7, version: 1, status: "Proposed", load_id: 42, enrollment_id: 10,
  planned_starts_at: "2026-12-10T14:00:00Z", planned_ends_at: "2026-12-10T18:00:00Z",
};

function setWindow(start = "2026-12-10T08:00", end = "2026-12-10T12:00") {
  fireEvent.change(screen.getByLabelText("Planned Start"), { target: { value: start } });
  fireEvent.change(screen.getByLabelText("Planned End"), { target: { value: end } });
}

async function publishChange(client: QueryClient, type: string, aggregate_type: string, id: string) {
  await act(async () => invalidateForEvent(client, type, {
    event_id: 1, aggregate_type, aggregate_id: id, occurred_at: "", version: null, metadata: { load_id: 42 },
  }));
}

it("runs proposal, acceptance, ordinary dispatch transition and completed release from the card without broadcast", async () => {
  withFlags({ featuresEnabled: true });
  const state = { assignments: [] as typeof proposal[] };
  mockDefaultFetches(state);
  const fetch = getMock.getMockImplementation()!;
  getMock.mockImplementation((url: string) => url.includes("/stages") ?
    Promise.resolve({ stages: ["Ready to Dispatch", "En Route to Pickup", "Completed"] }) : fetch(url));
  postMock.mockImplementation(async (url: string) => {
    if (url.endsWith("assign-driver")) state.assignments = [proposal];
    if (url.endsWith("accept")) state.assignments = [{ ...proposal, version: 2, status: "Accepted" }];
    if (url.endsWith("release")) state.assignments = [{ ...proposal, version: 4, status: "Released" }];
    return { ok: true };
  });
  const { rerender, queryClient } = renderWithClient(<DispatchCard load={load()} />);
  fireEvent.click(screen.getByRole("button", { name: "Assign" }));
  await screen.findByText("No assignment history for this load.");
  fireEvent.change(await screen.findByLabelText("Driver"), { target: { value: "101" } });
  setWindow();
  await waitFor(() => expect(screen.getByRole("button", { name: "Assign" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Assign" }));
  await screen.findByRole("button", { name: "Transition" });
  fireEvent.click(screen.getByRole("button", { name: "Assign" }));
  fireEvent.click(await screen.findByRole("button", { name: "Accept" }));
  await screen.findAllByText("Accepted");
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  fireEvent.click(screen.getByRole("button", { name: "Transition" }));
  fireEvent.click(await screen.findByRole("button", { name: /Advance to "Ready to Dispatch"/ }));
  await waitFor(() => expect(postMock).toHaveBeenCalledWith("/api/v1/loads/42/transition",
    expect.objectContaining({ new_status: "Ready to Dispatch", override: false })));
  await screen.findByRole("button", { name: "Transition" });

  state.assignments = [{ ...proposal, version: 3, status: "Completed" }];
  rerender(<DispatchCard load={load({ status: "Completed" })} />);
  await publishChange(queryClient, "assignment.status_changed", "driver_assignment", "7");
  fireEvent.click(screen.getByRole("button", { name: "Assign" }));
  fireEvent.click(await screen.findByRole("button", { name: "Release Assignment" }));
  await waitFor(() => expect(postMock).toHaveBeenCalledWith("/api/v1/assignments/7/release", { expected_version: 3 }));
  await screen.findByText("Released");
});

it.each([{ id: 7, version: 8 }, { id: 8, version: 1 }, { id: 7, version: 2, status: "Cancelled" }])(
  "preserves an obsolete decline reason until explicit discard (%j)", async (replacement) => {
    withFlags({ featuresEnabled: true });
    const state = { assignments: [proposal] };
    mockDefaultFetches(state);
    const { queryClient } = renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);
    fireEvent.change(await screen.findByLabelText("Decline reason"), { target: { value: "original reason" } });
    state.assignments = [{ ...proposal, ...replacement }];
    await publishChange(queryClient, "assignment.status_changed", "driver_assignment", String(replacement.id));
    expect(await screen.findByText("original reason")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Decline$/ })).not.toBeInTheDocument();
    expect(postMock).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Discard decline draft" }));
    expect(screen.queryByText("original reason")).not.toBeInTheDocument();
  },
);

it.each([false, true])("uses current preconditions after an untouched refresh with features=%s", async (featuresEnabled) => {
  withFlags({ featuresEnabled });
  mockDefaultFetches();
  postMock.mockResolvedValue({ ok: true });
  const { rerender } = renderWithClient(<AssignDriverDialog
    load={load({ driver_name: "Old", truck_assigned: "OLD" })} onClose={vi.fn()} />);
  await screen.findByLabelText("Driver");
  rerender(<AssignDriverDialog load={load({ driver_name: "New", truck_assigned: "NEW" })} onClose={vi.fn()} />);
  if (featuresEnabled) {
    expect(screen.getByRole("button", { name: "Assign" })).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Driver"), { target: { value: "101" } });
    setWindow();
  } else {
    expect(screen.getByLabelText("Truck")).toHaveValue("NEW");
  }
  await waitFor(() => expect(screen.getByRole("button", { name: "Assign" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Assign" }));
  await waitFor(() => expect(postMock).toHaveBeenCalledWith("/api/v1/loads/42/assign-driver",
    expect.objectContaining({ expected_driver: "New", expected_truck: "NEW",
      driver: featuresEnabled ? "John Smith" : "New", truck: featuresEnabled ? "TX-101" : "NEW" })));
});

it("requires stable ID and explicit reselection after the same-number vehicle changes", async () => {
  withFlags({ featuresEnabled: true });
  const state = { drivers: [...DRIVERS, { driver_id: null, driver_name: "No ID", truck_number: "X" }],
    driverDetail: { enrollment_version: 1 } };
  mockDefaultFetches(state);
  postMock.mockResolvedValue({ ok: true });
  const { queryClient, rerender } = renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);
  fireEvent.change(await screen.findByLabelText("Driver"), { target: { value: "101" } });
  expect(screen.queryByRole("option", { name: /No ID/ })).not.toBeInTheDocument();
  setWindow();
  await waitFor(() => expect(screen.getByRole("button", { name: "Assign" })).toBeEnabled());
  state.driverDetail = { enrollment_version: 2 };
  rerender(<AssignDriverDialog load={load({ driver_name: "New", truck_assigned: "NEW" })} onClose={vi.fn()} />);
  await publishChange(queryClient, "driver.eligibility_changed", "driver", "101");
  const reselect = await screen.findByRole("button", { name: "Reselect current driver" });
  expect(screen.getByRole("button", { name: "Assign" })).toBeDisabled();
  fireEvent.click(reselect);
  await waitFor(() => expect(screen.getByRole("button", { name: "Assign" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Assign" }));
  await waitFor(() => expect(postMock).toHaveBeenCalledWith("/api/v1/loads/42/assign-driver",
    expect.objectContaining({ driver_id: 101, truck: "TX-101", expected_enrollment_version: 2,
      expected_driver: "", expected_truck: "" })));
});

it("blocks DST gaps and requires choosing the repeated time before submission", async () => {
  withFlags({ featuresEnabled: true });
  mockDefaultFetches();
  postMock.mockResolvedValue({ ok: true });
  renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);
  fireEvent.change(await screen.findByLabelText("Driver"), { target: { value: "101" } });
  setWindow("2026-03-08T02:30", "2026-03-08T04:00");
  expect(screen.getByText(/local time does not exist/i)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Assign" })).toBeDisabled();
  setWindow("2026-11-01T01:30", "2026-11-01T02:00");
  expect(screen.getByRole("button", { name: "Assign" })).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Planned Start occurrence"), { target: { value: "2026-11-01T07:30:00.000Z" } });
  await waitFor(() => expect(screen.getByRole("button", { name: "Assign" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Assign" }));
  await waitFor(() => expect(postMock).toHaveBeenCalledWith("/api/v1/loads/42/assign-driver",
    expect.objectContaining({ planned_starts_at: "2026-11-01T07:30:00.000Z" })));
});


it("refreshes assignments on a proposal conflict without waiting on realtime", async () => {
  withFlags({ featuresEnabled: true });
  const state = { assignments: [] as typeof proposal[] };
  mockDefaultFetches(state);
  const { ApiError } = await import("@/lib/api/client");
  const conflict = new ApiError(409, "Load already has an outstanding assignment.");
  Object.assign(conflict, { details: { reason: "assignment_outstanding" } });
  postMock.mockImplementation(async () => {
    state.assignments = [proposal];
    throw conflict;
  });
  renderWithClient(<AssignDriverDialog load={load()} onClose={vi.fn()} />);
  await screen.findByText("No assignment history for this load.");
  fireEvent.change(await screen.findByLabelText("Driver"), { target: { value: "101" } });
  setWindow();
  await waitFor(() => expect(screen.getByRole("button", { name: "Assign" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Assign" }));
  expect(await screen.findByRole("button", { name: "Accept" })).toBeInTheDocument();
  expect(getMock.mock.calls.filter(([url]) => url.endsWith("/assignments"))).toHaveLength(2);
});
