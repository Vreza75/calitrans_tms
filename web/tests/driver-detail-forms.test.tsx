// Phase 10D-5B: driver detail workspace forms - driver creation,
// profile/contact edit, availability, enrollment lifecycle, and
// vehicle/truck replacement. Mirrors tests/edit-form.test.tsx's depth:
// mutation consumers, unauthorized actions, stale/conflicting edits,
// failed requests, and pending-submission disabled states.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DriverAvailabilityControl } from "@/components/drivers/DriverAvailabilityControl";
import { DriverContactForm } from "@/components/drivers/DriverContactForm";
import { DriverCreateForm } from "@/components/drivers/DriverCreateForm";
import { DriverProfileForm } from "@/components/drivers/DriverProfileForm";
import { EnrollmentPanel } from "@/components/drivers/EnrollmentPanel";
import { VehiclePanel } from "@/components/drivers/VehiclePanel";
import type { DriverRosterEntry, DriverSensitive } from "@/lib/api/types";

const getMock = vi.fn();
const postMock = vi.fn();
const patchMock = vi.fn();
const useAuthMock = vi.fn();

vi.mock("@/lib/api/client", () => ({
  apiClient: {
    get: (...args: unknown[]) => getMock(...args),
    post: (...args: unknown[]) => postMock(...args),
    patch: (...args: unknown[]) => patchMock(...args),
  },
  ApiError: class ApiError extends Error {
    status: number;
    constructor(status: number, message = "error") {
      super(message);
      this.status = status;
    }
  },
}));

vi.mock("@/lib/auth/AuthContext", () => ({
  useAuth: () => useAuthMock(),
}));

function withPermission(canDo: boolean) {
  useAuthMock.mockReturnValue({ hasPermission: () => canDo });
}

function renderWithClient(ui: React.ReactElement) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(ui, { wrapper: ({ children }) => <QueryClientProvider client={queryClient}>{children}</QueryClientProvider> });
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
    enrollment_version: 3,
    vehicle_truck_number: "TX-100",
    updated_at: "2026-11-30T00:00:00Z",
    eligibility_summary: "eligible",
    ...overrides,
  };
}

function sensitiveDriver(overrides: Partial<DriverSensitive> = {}): DriverSensitive {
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
  } as DriverSensitive;
}

afterEach(() => vi.clearAllMocks());

describe("DriverContactForm", () => {
  it("renders nothing for an actor without driver:operational_edit (unauthorized)", () => {
    withPermission(false);
    renderWithClient(<DriverContactForm driver={operationalDriver()} />);
    expect(screen.queryByLabelText("Phone")).not.toBeInTheDocument();
  });

  it("keeps the untouched field live from the prop and the touched field as typed, across a prop refresh", () => {
    withPermission(true);
    const { rerender } = renderWithClient(<DriverContactForm driver={operationalDriver()} />);
    fireEvent.change(screen.getByLabelText("Phone"), { target: { value: "555-9999" } });

    const refreshed = operationalDriver({ email: "someone-else-set-this@example.com" });
    rerender(<DriverContactForm driver={refreshed} />);

    expect(screen.getByLabelText("Email")).toHaveValue("someone-else-set-this@example.com");
    expect(screen.getByLabelText("Phone")).toHaveValue("555-9999");
  });

  it("submits only the pinned version captured at edit-start, not a version refreshed afterward", async () => {
    withPermission(true);
    patchMock.mockResolvedValue({ ok: true });
    const original = operationalDriver({ updated_at: "2026-11-30T00:00:00Z" });
    const { rerender } = renderWithClient(<DriverContactForm driver={original} />);

    fireEvent.change(screen.getByLabelText("Phone"), { target: { value: "555-9999" } });
    const afterSomeonesSave = operationalDriver({ updated_at: "2026-11-30T01:00:00Z" });
    rerender(<DriverContactForm driver={afterSomeonesSave} />);

    screen.getByRole("button", { name: "Save Contact Info" }).click();

    await waitFor(() => expect(patchMock).toHaveBeenCalled());
    const [, body] = patchMock.mock.calls[0];
    expect(body.expected_updated_at).toBe("2026-11-30T00:00:00Z");
    expect(body.phone).toBe("555-9999");
  });

  it("on a 409, keeps the unsaved edit, shows the conflict message, and discard reloads the live value", async () => {
    withPermission(true);
    const { ApiError } = await import("@/lib/api/client");
    patchMock.mockRejectedValue(new ApiError(409, "conflict"));
    renderWithClient(<DriverContactForm driver={operationalDriver()} />);

    fireEvent.change(screen.getByLabelText("Phone"), { target: { value: "555-9999" } });
    screen.getByRole("button", { name: "Save Contact Info" }).click();

    await waitFor(() => expect(screen.getByText(/changed while you were editing/)).toBeInTheDocument());
    expect(screen.getByLabelText("Phone")).toHaveValue("555-9999");

    fireEvent.click(screen.getByRole("button", { name: /discard my edits/ }));
    expect(screen.getByLabelText("Phone")).toHaveValue(operationalDriver().phone);
  });

  it("disables inputs while pending and ignores a duplicate submit", async () => {
    withPermission(true);
    let resolvePatch!: (value: unknown) => void;
    patchMock.mockReturnValue(new Promise((resolve) => (resolvePatch = resolve)));
    renderWithClient(<DriverContactForm driver={operationalDriver()} />);

    fireEvent.change(screen.getByLabelText("Phone"), { target: { value: "555-9999" } });
    fireEvent.click(screen.getByRole("button", { name: "Save Contact Info" }));

    await waitFor(() => expect(screen.getByLabelText("Phone")).toBeDisabled());
    fireEvent.submit(screen.getByRole("form", { name: "Edit driver contact" }));
    expect(patchMock).toHaveBeenCalledTimes(1);

    resolvePatch({ ok: true });
    await waitFor(() => expect(screen.getByLabelText("Phone")).not.toBeDisabled());
  });
});

describe("DriverProfileForm", () => {
  it("renders nothing for an actor without master_data:edit (unauthorized)", () => {
    withPermission(false);
    renderWithClient(<DriverProfileForm driver={sensitiveDriver()} />);
    expect(screen.queryByLabelText("Driver Name")).not.toBeInTheDocument();
  });

  it("submits the pinned version and the touched field for an authorized manager/admin actor", async () => {
    withPermission(true);
    patchMock.mockResolvedValue({ ok: true });
    renderWithClient(<DriverProfileForm driver={sensitiveDriver()} />);

    fireEvent.change(screen.getByLabelText("License Number"), { target: { value: "D9999999" } });
    screen.getByRole("button", { name: "Save Profile" }).click();

    await waitFor(() => expect(patchMock).toHaveBeenCalled());
    const [, body] = patchMock.mock.calls[0];
    expect(body.driver_license).toBe("D9999999");
    expect(body.expected_updated_at).toBe(sensitiveDriver().updated_at);
  });
});

describe("DriverAvailabilityControl", () => {
  it("renders nothing for an actor without driver:operational_edit", () => {
    withPermission(false);
    renderWithClient(<DriverAvailabilityControl driver={operationalDriver()} />);
    expect(screen.queryByText("Set Active")).not.toBeInTheDocument();
  });

  it("renders nothing when the enrollment is not Active (e.g. Ended)", () => {
    withPermission(true);
    renderWithClient(<DriverAvailabilityControl driver={operationalDriver({ enrollment_status: "Ended" })} />);
    expect(screen.queryByText("Set Active")).not.toBeInTheDocument();
  });

  it("disables the button matching the current availability, and submits expected_version on the other", async () => {
    withPermission(true);
    postMock.mockResolvedValue({ ok: true });
    renderWithClient(<DriverAvailabilityControl driver={operationalDriver({ availability: "Active" })} />);

    expect(screen.getByRole("button", { name: "Set Active" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Set Inactive" }));

    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock).toHaveBeenCalledWith("/api/v1/enrollments/10/availability", {
      expected_version: 3,
      availability: "Inactive",
    });
  });

  it("shows a conflict-specific message on a 409 (not the generic failure message)", async () => {
    withPermission(true);
    const { ApiError } = await import("@/lib/api/client");
    postMock.mockRejectedValue(new ApiError(409, "conflict"));
    renderWithClient(<DriverAvailabilityControl driver={operationalDriver({ availability: "Active" })} />);

    fireEvent.click(screen.getByRole("button", { name: "Set Inactive" }));
    await waitFor(() =>
      expect(screen.getByText(/changed by someone else - the refreshed value/)).toBeInTheDocument(),
    );
  });
});

describe("EnrollmentPanel", () => {
  it("renders nothing for an actor without driver_enrollment:manage", () => {
    withPermission(false);
    renderWithClient(<EnrollmentPanel driver={operationalDriver()} />);
    expect(screen.queryByText("End Enrollment")).not.toBeInTheDocument();
  });

  it("shows the End Enrollment form when Active, blocks submit without a date or unknown flag, then submits with expected_version", async () => {
    withPermission(true);
    postMock.mockResolvedValue({ ok: true });
    renderWithClient(<EnrollmentPanel driver={operationalDriver({ enrollment_status: "Active" })} />);

    expect(screen.getByRole("button", { name: "End Enrollment" })).toBeDisabled();
    fireEvent.click(screen.getByLabelText("End date unknown"));
    fireEvent.click(screen.getByRole("button", { name: "End Enrollment" }));

    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock).toHaveBeenCalledWith("/api/v1/enrollments/10/end", {
      expected_version: 3,
      ended_at: null,
      ended_at_unknown: true,
    });
  });

  it("shows the Enroll form for a driver with no enrollment at all, and submits started_at_unknown", async () => {
    withPermission(true);
    postMock.mockResolvedValue({ enrollment_id: 2, driver_number: 1 });
    renderWithClient(<EnrollmentPanel driver={operationalDriver({ enrollment_id: null, enrollment_status: null })} />);

    expect(screen.getByRole("heading", { name: "Enroll" })).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Start date unknown"));
    fireEvent.click(screen.getByRole("button", { name: "Enroll" }));

    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock).toHaveBeenCalledWith("/api/v1/drivers/1/enrollments", {
      started_at: null,
      started_at_unknown: true,
    });
  });

  it("shows the Re-enroll form for an Ended enrollment, distinct from a never-enrolled driver", () => {
    withPermission(true);
    renderWithClient(<EnrollmentPanel driver={operationalDriver({ enrollment_status: "Ended" })} />);
    expect(screen.getByRole("heading", { name: "Re-enroll" })).toBeInTheDocument();
  });

  it("shows a specific conflict message when a concurrent writer already created an active enrollment", async () => {
    withPermission(true);
    const { ApiError } = await import("@/lib/api/client");
    postMock.mockRejectedValue(new ApiError(409, "conflict"));
    renderWithClient(<EnrollmentPanel driver={operationalDriver({ enrollment_id: null, enrollment_status: null })} />);

    fireEvent.click(screen.getByLabelText("Start date unknown"));
    fireEvent.click(screen.getByRole("button", { name: "Enroll" }));

    await waitFor(() => expect(screen.getByText(/already has an active enrollment/)).toBeInTheDocument());
  });
});

describe("VehiclePanel", () => {
  it("shows only truck_number for the operational (non-sensitive) shape, no sensitive fields", () => {
    withPermission(false);
    renderWithClient(<VehiclePanel driver={operationalDriver()} />);
    expect(screen.getByText("TX-100")).toBeInTheDocument();
    expect(screen.queryByText("VIN")).not.toBeInTheDocument();
  });

  it("shows the full sensitive vehicle detail for the sensitive shape", () => {
    withPermission(false);
    renderWithClient(<VehiclePanel driver={sensitiveDriver()} />);
    expect(screen.getByText("1HGCM82633A004352")).toBeInTheDocument();
    expect(screen.getByText("Verified")).toBeInTheDocument();
  });

  it("hides the Replace Truck form without driver_enrollment:manage even on the sensitive shape", () => {
    withPermission(false);
    renderWithClient(<VehiclePanel driver={sensitiveDriver()} />);
    expect(screen.queryByText("Replace Truck")).not.toBeInTheDocument();
  });

  it("submits the replace-truck payload with numeric fields converted and expected_enrollment_version pinned", async () => {
    withPermission(true);
    postMock.mockResolvedValue({ new_vehicle_history_id: 2, ended_vehicle_history_id: 1, new_enrollment_version: 4 });
    renderWithClient(<VehiclePanel driver={operationalDriver({ enrollment_version: 3 })} />);

    fireEvent.change(screen.getByLabelText("Truck Number"), { target: { value: "TX-200" } });
    fireEvent.change(screen.getByLabelText("Year"), { target: { value: "2024" } });
    fireEvent.click(screen.getByRole("button", { name: "Replace Truck" }));

    await waitFor(() => expect(postMock).toHaveBeenCalled());
    const [, body] = postMock.mock.calls[0];
    expect(body.expected_enrollment_version).toBe(3);
    expect(body.truck_number).toBe("TX-200");
    expect(body.truck_year).toBe(2024);
  });

  it("shows a conflict-specific message on a 409", async () => {
    withPermission(true);
    const { ApiError } = await import("@/lib/api/client");
    postMock.mockRejectedValue(new ApiError(409, "conflict"));
    renderWithClient(<VehiclePanel driver={operationalDriver()} />);

    fireEvent.change(screen.getByLabelText("Truck Number"), { target: { value: "TX-200" } });
    fireEvent.click(screen.getByRole("button", { name: "Replace Truck" }));
    expect(await screen.findByText(/enrollment was changed by someone else/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Replace Truck" })).toBeDisabled();
  });

  // Phase 10D-5C: current-vehicle suitability verification.
  function withOnly(granted: string[]) {
    useAuthMock.mockReturnValue({ hasPermission: (p: string) => granted.includes(p) });
  }

  const PENDING_VEHICLE = {
    id: 9, enrollment_id: 1, truck_number: "TX-100", vin: "1HGCM82633A004352", license_plate: "ABC-123",
    truck_year: 2020, truck_make: "Freightliner", truck_weight: 33000, truck_value: 90000,
    registration_number: "REG-1", registration_expires_on: "2027-01-01", last_inspection_on: "2026-06-01",
    inspection_result: "Pass", suitability_status: "Pending Verification", ended_at: null, ended_at_unknown: false,
    version: 2,
  };

  it("does not fetch vehicle history or show a suitability control without driver_compliance:view_sensitive", () => {
    withOnly(["driver_enrollment:manage"]);
    renderWithClient(<VehiclePanel driver={sensitiveDriver()} />);
    expect(getMock).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: /verify suitable/i })).not.toBeInTheDocument();
  });

  it("shows Verify Suitable/Reject for a Pending Verification current vehicle and submits its live version", async () => {
    withOnly(["driver_enrollment:manage", "driver_compliance:view_sensitive", "driver_compliance:verify"]);
    getMock.mockResolvedValue([PENDING_VEHICLE]);
    postMock.mockResolvedValue({ vehicle_history_id: 9, new_version: 3 });
    renderWithClient(<VehiclePanel driver={sensitiveDriver({ enrollment_id: 1 })} />);

    const verifyButton = await screen.findByRole("button", { name: "Verify Suitable" });
    fireEvent.click(verifyButton);

    await waitFor(() =>
      expect(postMock).toHaveBeenCalledWith(
        "/api/v1/vehicle-history/9/suitability",
        { expected_version: 2, decision: "Verified" },
      ),
    );
  });

  it("shows a conflict message when suitability verify races a concurrent truck replacement", async () => {
    withOnly(["driver_enrollment:manage", "driver_compliance:view_sensitive", "driver_compliance:verify"]);
    getMock.mockResolvedValue([PENDING_VEHICLE]);
    const { ApiError } = await import("@/lib/api/client");
    postMock.mockRejectedValue(new ApiError(409, "conflict"));
    renderWithClient(<VehiclePanel driver={sensitiveDriver({ enrollment_id: 1 })} />);

    fireEvent.click(await screen.findByRole("button", { name: "Reject" }));
    expect(await screen.findByText(/vehicle record was changed by someone else/)).toBeInTheDocument();
  });

  it("rejects and reverifies the same current vehicle with refreshed versions", async () => {
    withOnly(["driver_compliance:view_sensitive", "driver_compliance:verify"]);
    let vehicle = { ...PENDING_VEHICLE, suitability_status: "Verified" };
    getMock.mockImplementation(async () => [vehicle]);
    postMock.mockImplementation(async (_url, payload) => {
      vehicle = { ...vehicle, suitability_status: payload.decision, version: vehicle.version + 1 };
      return { vehicle_history_id: 9, new_version: vehicle.version };
    });
    renderWithClient(<VehiclePanel driver={sensitiveDriver({ enrollment_id: 1 })} />);

    fireEvent.click(await screen.findByRole("button", { name: "Reject" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Reject" })).toBeDisabled());
    await waitFor(() => expect(screen.getByRole("button", { name: "Reverify Suitability" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Reverify Suitability" }));
    await waitFor(() => expect(postMock).toHaveBeenNthCalledWith(2, "/api/v1/vehicle-history/9/suitability",
      { expected_version: 3, decision: "Verified" }));
  });

  it("keeps historical vehicles read-only even for a verifier", async () => {
    withOnly(["driver_compliance:view_sensitive", "driver_compliance:verify"]);
    getMock.mockResolvedValue([{ ...PENDING_VEHICLE, ended_at: "2026-01-01" }]);
    renderWithClient(<VehiclePanel driver={sensitiveDriver({ enrollment_id: 1 })} />);
    await waitFor(() => expect(getMock).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: /verify|reject/i })).not.toBeInTheDocument();
  });
});

describe("DriverCreateForm", () => {
  it("renders nothing for an actor without master_data:edit", () => {
    withPermission(false);
    renderWithClient(<DriverCreateForm onCreated={vi.fn()} />);
    expect(screen.queryByLabelText("Driver Name")).not.toBeInTheDocument();
  });

  it("keeps submit disabled until a name and either a start date or the unknown flag are provided", () => {
    withPermission(true);
    renderWithClient(<DriverCreateForm onCreated={vi.fn()} />);

    const submit = screen.getByRole("button", { name: "Create Driver" });
    expect(submit).toBeDisabled();

    fireEvent.change(screen.getByLabelText("Driver Name"), { target: { value: "New Driver" } });
    expect(submit).toBeDisabled();

    fireEvent.click(screen.getByLabelText("Start date unknown"));
    expect(submit).not.toBeDisabled();
  });

  it("submits the create-driver payload and calls onCreated with the new driver_id", async () => {
    withPermission(true);
    postMock.mockResolvedValue({ driver_id: 42, enrollment_id: 1, driver_number: 1, vehicle_history_id: null });
    const onCreated = vi.fn();
    renderWithClient(<DriverCreateForm onCreated={onCreated} />);

    fireEvent.change(screen.getByLabelText("Driver Name"), { target: { value: "New Driver" } });
    fireEvent.click(screen.getByLabelText("Start date unknown"));
    fireEvent.click(screen.getByRole("button", { name: "Create Driver" }));

    await waitFor(() => expect(onCreated).toHaveBeenCalledWith(42));
    expect(postMock).toHaveBeenCalledWith("/api/v1/drivers", expect.objectContaining({
      driver_name: "New Driver",
      enrollment_started_at: null,
      enrollment_started_at_unknown: true,
    }));
  });

  it("shows an error message and never calls onCreated when the request fails", async () => {
    withPermission(true);
    postMock.mockRejectedValue(new Error("boom"));
    const onCreated = vi.fn();
    renderWithClient(<DriverCreateForm onCreated={onCreated} />);

    fireEvent.change(screen.getByLabelText("Driver Name"), { target: { value: "New Driver" } });
    fireEvent.click(screen.getByLabelText("Start date unknown"));
    fireEvent.click(screen.getByRole("button", { name: "Create Driver" }));

    await waitFor(() => expect(screen.getByText("Unable to create this driver.")).toBeInTheDocument());
    expect(onCreated).not.toHaveBeenCalled();
  });
});

describe.each(["truck replacement", "enrollment termination"] as const)("%s draft target", (action) => {
  const truck = action === "truck replacement";
  const button = truck ? "Replace Truck" : "End Enrollment";
  const renderPanel = (driver: DriverRosterEntry) =>
    truck ? <VehiclePanel driver={driver} /> : <EnrollmentPanel driver={driver} />;
  const editDraft = () => {
    if (truck) fireEvent.change(screen.getByLabelText("Truck Number"), { target: { value: "TX-DRAFT" } });
    else fireEvent.click(screen.getByLabelText("End date unknown"));
  };

  it("keeps the original version after a refresh and requires discard after 409", async () => {
    withPermission(true);
    const { ApiError } = await import("@/lib/api/client");
    postMock.mockRejectedValueOnce(new ApiError(409, "conflict")).mockResolvedValueOnce({ ok: true });
    const view = renderWithClient(renderPanel(operationalDriver()));
    editDraft();
    view.rerender(renderPanel(operationalDriver({ enrollment_version: 4 })));
    fireEvent.click(screen.getByRole("button", { name: button }));
    await screen.findByRole("alert");
    const expectedField = truck ? "expected_enrollment_version" : "expected_version";
    expect(postMock).toHaveBeenNthCalledWith(1,
      "/api/v1/enrollments/10/" + (truck ? "replace-truck" : "end"), expect.objectContaining({ [expectedField]: 3 }));
    expect(screen.getByRole("button", { name: button })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: /discard .* draft/i }));
    editDraft();
    fireEvent.click(screen.getByRole("button", { name: button }));
    await waitFor(() => expect(postMock).toHaveBeenNthCalledWith(2,
      "/api/v1/enrollments/10/" + (truck ? "replace-truck" : "end"), expect.objectContaining({ [expectedField]: 4 })));
  });

  it("blocks and preserves the draft when the active enrollment changes", () => {
    withPermission(true);
    const view = renderWithClient(renderPanel(operationalDriver()));
    editDraft();
    view.rerender(renderPanel(operationalDriver({ enrollment_id: 11, enrollment_version: 1 })));
    expect(screen.getByRole("alert")).toHaveTextContent("The active enrollment changed");
    expect(screen.getByRole("button", { name: button })).toBeDisabled();
    fireEvent.submit(screen.getByRole("form"));
    expect(postMock).not.toHaveBeenCalled();
    if (truck) expect(screen.getByLabelText("Truck Number")).toHaveValue("TX-DRAFT");
    else expect(screen.getByLabelText("End date unknown")).toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: /discard .* draft/i }));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: button })).toBeDisabled();
  });
});

describe.each(["contact", "profile"] as const)("%s conflict recovery", (kind) => {
  it("blocks stale retries and pins a new token after explicit discard", async () => {
    withPermission(true);
    const { ApiError } = await import("@/lib/api/client");
    patchMock.mockRejectedValueOnce(new ApiError(409, "conflict")).mockResolvedValueOnce({ ok: true });
    const contact = kind === "contact";
    const label = contact ? "Phone" : "Driver Name";
    const button = contact ? "Save Contact Info" : "Save Profile";
    const version = "2026-11-30T01:00:00Z";
    const renderForm = (fresh: boolean) => {
      const changes = fresh ? { updated_at: version, phone: "555-2222", driver_name: "Fresh Name" } : {};
      return contact ? <DriverContactForm driver={operationalDriver(changes)} /> :
        <DriverProfileForm driver={sensitiveDriver(changes)} />;
    };
    const view = renderWithClient(renderForm(false));
    fireEvent.change(screen.getByLabelText(label), { target: { value: "Local draft" } });
    view.rerender(renderForm(true));
    fireEvent.click(screen.getByRole("button", { name: button }));
    await screen.findByRole("alert");
    expect(patchMock.mock.calls[0][1].expected_updated_at).toBe("2026-11-30T00:00:00Z");
    expect(screen.getByLabelText(label)).toHaveValue("Local draft");
    expect(screen.getByRole("button", { name: button })).toBeDisabled();
    fireEvent.submit(screen.getByRole("form"));
    expect(patchMock).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: /discard my edits/i }));
    expect(screen.getByLabelText(label)).toHaveValue(contact ? "555-2222" : "Fresh Name");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(label), { target: { value: "Reviewed edit" } });
    fireEvent.click(screen.getByRole("button", { name: button }));
    await waitFor(() => expect(patchMock.mock.calls[1][1].expected_updated_at).toBe(version));
  });
});
