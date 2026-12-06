// Phase 10D-5C: compliance overview/detail workspace, 90/60/30-day
// alerts, eligibility/blocking-reasons, and vehicle suitability
// verification. Mirrors tests/driver-detail-forms.test.tsx's depth:
// permission-tiered rendering, mutation payload correctness, and
// conflict handling.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ComplianceAlertsList } from "@/components/drivers/ComplianceAlertsList";
import { ComplianceHistoryList } from "@/components/drivers/ComplianceHistoryList";
import { CompliancePanel } from "@/components/drivers/CompliancePanel";
import { EligibilityDetail } from "@/components/drivers/EligibilityDetail";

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
    constructor(status: number, message = "error") {
      super(message);
      this.status = status;
    }
  },
}));

vi.mock("@/lib/auth/AuthContext", () => ({
  useAuth: () => useAuthMock(),
}));

function withPermissions(granted: string[]) {
  useAuthMock.mockReturnValue({ hasPermission: (p: string) => granted.includes(p) });
}

function renderWithClient(ui: React.ReactElement) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(ui, { wrapper: ({ children }) => <QueryClientProvider client={queryClient}>{children}</QueryClientProvider> });
}

afterEach(() => vi.clearAllMocks());

const ITEM_TYPES = [
  { item_type: "CDL", display_name: "CDL", is_mandatory_for_dispatch: true, description: null },
  { item_type: "TWIC", display_name: "TWIC", is_mandatory_for_dispatch: false, description: null },
];

describe("CompliancePanel - permission gating", () => {
  it("shows a permission notice and fetches nothing without view_summary", () => {
    withPermissions([]);
    renderWithClient(<CompliancePanel driverId={7} />);
    expect(screen.getByRole("alert")).toHaveTextContent(/do not have permission/i);
    expect(getMock).not.toHaveBeenCalled();
  });
});

describe("CompliancePanel - dispatcher (summary tier)", () => {
  it("renders item-type rows with eligible/no-record status, no Actions column, no identifiers", async () => {
    withPermissions(["driver_compliance:view_summary"]);
    getMock.mockImplementation((url: string) => {
      if (url === "/api/v1/compliance/item-types") return Promise.resolve(ITEM_TYPES);
      if (url === "/api/v1/drivers/7/compliance") {
        return Promise.resolve([{ item_type: "CDL", is_current: true, eligible: true }]);
      }
      return Promise.resolve([]);
    });

    renderWithClient(<CompliancePanel driverId={7} />);

    expect(await screen.findByText("CDL")).toBeInTheDocument();
    expect(screen.getByText("Eligible")).toBeInTheDocument();
    expect(screen.getByText("No record")).toBeInTheDocument(); // TWIC has no row
    expect(screen.queryByText("Actions")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /add record/i })).not.toBeInTheDocument();
  });
});

describe("CompliancePanel - manager (sensitive + verify tier)", () => {
  function mockFetches(items: unknown[] = []) {
    getMock.mockImplementation((url: string) => {
      if (url === "/api/v1/compliance/item-types") return Promise.resolve(ITEM_TYPES);
      if (url === "/api/v1/drivers/7/compliance") return Promise.resolve(items);
      return Promise.resolve([]);
    });
  }

  it("renders identifier/expiry detail and an Add Record action for a missing item type", async () => {
    withPermissions(["driver_compliance:view_summary", "driver_compliance:view_sensitive", "driver_compliance:verify"]);
    mockFetches([]);

    renderWithClient(<CompliancePanel driverId={7} />);

    expect(await screen.findByText("Actions")).toBeInTheDocument();
    const addButtons = screen.getAllByRole("button", { name: /add record/i });
    expect(addButtons).toHaveLength(2); // CDL and TWIC both missing
  });

  it("submits the expected current ID and version alongside the renewal", async () => {
    withPermissions(["driver_compliance:view_summary", "driver_compliance:view_sensitive", "driver_compliance:verify"]);
    mockFetches([
      { id: 1, driver_id: 7, item_type: "CDL", identifier: "CDL-1", issued_on: "2026-01-01", expires_on: "2027-01-01", supersedes_item_id: null, status: "Verified", effective_status: "Verified", is_current: true, verified_by: 2, verified_at: "2026-01-02", version: 1 },
    ]);
    postMock.mockResolvedValue({ item_id: 2, supersedes_item_id: 1 });

    renderWithClient(<CompliancePanel driverId={7} />);

    const renewButton = await screen.findByRole("button", { name: /renew/i });
    fireEvent.click(renewButton);

    const form = await screen.findByRole("form", { name: /renew cdl record/i });
    fireEvent.change(within(form).getByLabelText("Identifier"), { target: { value: "CDL-2" } });

    fireEvent.click(screen.getByRole("button", { name: /submit renewal/i }));

    await waitFor(() =>
      expect(postMock).toHaveBeenCalledWith("/api/v1/drivers/7/compliance", expect.objectContaining({
        item_type: "CDL", identifier: "CDL-2", expected_current_item_id: 1, expected_current_version: 1,
      })),
    );
  });

  it("verify reads expected_version from the current record and surfaces a 409 as a conflict message", async () => {
    withPermissions(["driver_compliance:view_summary", "driver_compliance:view_sensitive", "driver_compliance:verify"]);
    mockFetches([
      { id: 1, driver_id: 7, item_type: "CDL", identifier: "CDL-1", issued_on: "2026-01-01", expires_on: "2027-01-01", supersedes_item_id: null, status: "Pending Verification", effective_status: "Pending Verification", is_current: true, verified_by: null, verified_at: null, version: 4 },
    ]);
    const { ApiError } = await import("@/lib/api/client");
    postMock.mockRejectedValue(new ApiError(409, "conflict"));

    renderWithClient(<CompliancePanel driverId={7} />);

    const verifyButton = await screen.findByRole("button", { name: /^verify$/i });
    fireEvent.click(verifyButton);

    await waitFor(() =>
      expect(postMock).toHaveBeenCalledWith("/api/v1/compliance/1/verify", { expected_version: 4, decision: "Verified" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(/changed by someone else/i);
  });

  it("distinguishes expiry from the recorded decision and allows reversal and reverification", async () => {
    withPermissions(["driver_compliance:view_summary", "driver_compliance:view_sensitive", "driver_compliance:verify"]);
    const item = { id: 1, driver_id: 7, item_type: "CDL", identifier: "CDL-1", expires_on: "2000-01-01",
      status: "Verified", effective_status: "Expired", is_current: true, version: 1 };
    mockFetches([item]);
    postMock.mockImplementation(async (_url, payload) => {
      item.status = payload.decision;
      item.effective_status = payload.decision === "Rejected" ? "Rejected" : "Expired";
      item.version += 1;
      return { item_id: 1, new_version: item.version };
    });
    renderWithClient(<CompliancePanel driverId={7} />);

    expect(await screen.findByText("Expired")).toBeInTheDocument();
    expect(screen.getByText(/Decision: Verified/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    await screen.findByText("Rejected");
    fireEvent.click(screen.getByRole("button", { name: "Reverify" }));
    await waitFor(() => expect(postMock).toHaveBeenNthCalledWith(2, "/api/v1/compliance/1/verify",
      { expected_version: 2, decision: "Verified" }));
    expect(await screen.findByText("Expired")).toBeInTheDocument();
  });
});

describe("ComplianceHistoryList / ComplianceAlertsList - sensitive-tier gating", () => {
  it("renders nothing and fetches nothing without view_sensitive", () => {
    withPermissions(["driver_compliance:view_summary"]);
    renderWithClient(
      <>
        <ComplianceHistoryList driverId={7} />
        <ComplianceAlertsList driverId={7} />
      </>,
    );
    expect(getMock).not.toHaveBeenCalled();
  });

  it("renders full history rows (identifier, dates) for a sensitive viewer", async () => {
    withPermissions(["driver_compliance:view_sensitive"]);
    getMock.mockResolvedValue([
      { id: 1, driver_id: 7, item_type: "CDL", identifier: "CDL-1", issued_on: "2026-01-01", expires_on: "2027-01-01", supersedes_item_id: null, status: "Verified", effective_status: "Verified", is_current: false, verified_by: 2, verified_at: "2026-01-02", version: 1 },
      { id: 2, driver_id: 7, item_type: "CDL", identifier: "CDL-2", issued_on: "2027-01-01", expires_on: "2028-01-01", supersedes_item_id: 1, status: "Pending Verification", effective_status: "Pending Verification", is_current: true, verified_by: null, verified_at: null, version: 1 },
    ]);
    renderWithClient(<ComplianceHistoryList driverId={7} />);
    expect(await screen.findByText("CDL-1")).toBeInTheDocument();
    expect(screen.getByText("CDL-2")).toBeInTheDocument();
  });

  it("renders an empty-state message when there are no alerts", async () => {
    withPermissions(["driver_compliance:view_sensitive"]);
    getMock.mockResolvedValue([]);
    renderWithClient(<ComplianceAlertsList driverId={7} />);
    expect(await screen.findByText(/no compliance alerts/i)).toBeInTheDocument();
  });

  it("labels current and superseded alerts by compliance type", async () => {
    withPermissions(["driver_compliance:view_sensitive"]);
    getMock.mockResolvedValue([
      { id: 1, compliance_item_id: 2, item_type: "CDL", is_current: false, threshold_days: 30, triggered_at: "2026-12-01", acknowledged_at: null, acknowledged_by: null },
      { id: 2, compliance_item_id: 3, item_type: "TWIC", is_current: true, threshold_days: 60, triggered_at: "2026-12-02", acknowledged_at: null, acknowledged_by: null },
    ]);
    renderWithClient(<ComplianceAlertsList driverId={7} />);
    expect(await screen.findByRole("row", { name: /CDL Superseded \(history\) 30 days/ })).toBeInTheDocument();
    expect(screen.getByRole("row", { name: /TWIC Current 60 days/ })).toBeInTheDocument();
  });
});

describe("EligibilityDetail", () => {
  it("renders nothing without view_summary", () => {
    withPermissions([]);
    renderWithClient(<EligibilityDetail driverId={7} />);
    expect(getMock).not.toHaveBeenCalled();
  });

  it("renders the decision and blocking reasons visible to a dispatcher", async () => {
    withPermissions(["driver_compliance:view_summary"]);
    getMock.mockResolvedValue({
      eligible: false,
      blocking_item_types: ["CDL"],
      decision: "INELIGIBLE",
      blocking_reasons: [{ code: "missing", item_type: "CDL" }],
    });
    renderWithClient(<EligibilityDetail driverId={7} />);
    expect(await screen.findByText(/ineligible for dispatch/i)).toBeInTheDocument();
    expect(screen.getByText(/CDL: missing/)).toBeInTheDocument();
  });
});
