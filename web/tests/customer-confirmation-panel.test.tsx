// EI-1A-WEB-01: customer confirmation in the Web Inbox - the panel renders the
// server's state, confirms only through confirm-customer, keeps every id an
// exact decimal string, and the detail view sends the authorized customer.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { CustomerConfirmationPanel } from "@/components/inbox/CustomerConfirmationPanel";
import { WorkItemDetail } from "@/components/inbox/WorkItemDetail";
import type { CustomerConfirmationState } from "@/lib/api/types";

const getMock = vi.fn();
const postMock = vi.fn();
let permissions: string[] = ["work_item:manage"];

vi.mock("@/lib/api/client", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api/client")>("@/lib/api/client");
  return { ...actual, apiClient: { get: (...a: unknown[]) => getMock(...a), post: (...a: unknown[]) => postMock(...a) } };
});

vi.mock("@/lib/auth/AuthContext", () => ({
  useAuth: () => ({ hasPermission: (permission: string) => permissions.includes(permission) }),
}));

const ITEM = "9007199254740995"; // 2^53 + 3: not representable as a JavaScript number
const ALPHA = "9007199254740993";
const BETA = "9007199254740994";
const FINGERPRINT = "a".repeat(64);

function baseState(overrides: Partial<CustomerConfirmationState> = {}): CustomerConfirmationState {
  return {
    work_item_id: ITEM,
    applicable: true,
    state: "needs_confirmation",
    reason: "customer_unconfirmed",
    evidence_status: "weak",
    evidence_customer: "Example",
    authorized_customer_id: null,
    authorized_customer: null,
    latest_confirmation: null,
    candidates: [
      { customer_id: ALPHA, company_name: "Adjacent Alpha", suggested: true, selectable: true },
      { customer_id: BETA, company_name: "Adjacent Beta", suggested: false, selectable: true },
      { customer_id: "12", company_name: "Twin Freight", suggested: false, selectable: false },
    ],
    candidates_truncated: false,
    can_confirm: true,
    confirmation_revision: "0",
    evidence_fingerprint: FINGERPRINT,
    ...overrides,
  };
}

const CONFIRMED_BETA = baseState({
  state: "confirmed",
  reason: "server_confirmation",
  authorized_customer_id: BETA,
  authorized_customer: "Adjacent Beta",
  latest_confirmation: {
    confirmation_id: "9007199254741001",
    customer_id: BETA,
    customer: "Adjacent Beta",
    actor: "dispatcher@calitrans.test",
    confirmed_at: "2026-12-20T13:00:00Z",
    current: true,
  },
});

let currentState: CustomerConfirmationState;

function routeGets(extra: Record<string, unknown> = {}) {
  getMock.mockImplementation(async (path: string) => {
    if (path.includes("/customer-confirmation")) return currentState;
    for (const [suffix, value] of Object.entries(extra)) if (path.endsWith(suffix)) return value;
    throw new Error(`unexpected GET ${path}`);
  });
}

function renderWith(node: React.ReactNode) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}>{node}</QueryClientProvider>);
}

describe("CustomerConfirmationPanel", () => {
  beforeEach(() => {
    permissions = ["work_item:manage"];
    currentState = baseState();
    routeGets();
  });

  afterEach(() => vi.clearAllMocks());

  it("explains weak evidence, lists the suggested candidate first and confirms the exact selection", async () => {
    postMock.mockImplementation(async () => {
      currentState = CONFIRMED_BETA;
      return { ok: true, work_item_id: ITEM, customer: "Adjacent Beta", evidence_status: "weak", confirmation_id: "9007199254741001" };
    });
    renderWith(<CustomerConfirmationPanel workItemId={ITEM} />);

    expect(await screen.findByText(/sender suggests “Example”/)).toBeInTheDocument();
    const radios = screen.getAllByRole("radio");
    expect(radios.map((r) => (r as HTMLInputElement).value)).toEqual([ALPHA, BETA, "12"]);
    const confirmButton = screen.getByRole("button", { name: "Confirm customer" });
    expect(confirmButton).toBeDisabled();

    fireEvent.click(screen.getByRole("radio", { name: /Adjacent Beta/ }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm Adjacent Beta" }));

    await waitFor(() =>
      expect(postMock).toHaveBeenCalledWith(`/api/v1/work-items/${ITEM}/confirm-customer`, {
        customer: "Adjacent Beta",
        customer_id: BETA,
        expected_revision: "0",
        expected_evidence_fingerprint: FINGERPRINT,
      }),
    );
    expect(await screen.findByText("Customer confirmed: Adjacent Beta.")).toBeInTheDocument();
    expect(screen.getByText(`#${BETA}`)).toBeInTheDocument();
    expect(getMock).toHaveBeenCalledWith(`/api/v1/work-items/${ITEM}/customer-confirmation`, expect.anything());
  });

  it("warns when the server's confirmed customer is not the one selected", async () => {
    postMock.mockImplementation(async () => {
      currentState = { ...CONFIRMED_BETA, authorized_customer_id: ALPHA, authorized_customer: "Adjacent Alpha" };
      return { ok: true, work_item_id: ITEM, customer: "Adjacent Alpha", evidence_status: "weak", confirmation_id: "1" };
    });
    renderWith(<CustomerConfirmationPanel workItemId={ITEM} />);
    fireEvent.click(await screen.findByRole("radio", { name: /Adjacent Beta/ }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm Adjacent Beta" }));
    expect(await screen.findByText(/not the one you selected/)).toBeInTheDocument();
  });

  it("disables a candidate whose name matches another record", async () => {
    renderWith(<CustomerConfirmationPanel workItemId={ITEM} />);
    expect(await screen.findByRole("radio", { name: /Twin Freight/ })).toBeDisabled();
    expect(screen.getByText("Name matches another customer record")).toBeInTheDocument();
  });

  it.each([
    [409, "Email load action requires review (customer_evidence_mismatch).", "does not match the customer evidence"],
    [409, "Email load action requires review (customer_confirmation_stale).", "Confirm the customer again"],
    [409, "Email load action requires review (customer_identity_changed).", "customer record changed while you were choosing"],
    [409, "Email load action requires review (customer_confirmation_conflict).", "confirmed by someone else"],
    [409, "Email load action requires review (customer_evidence_changed).", "email changed while you were choosing"],
    [403, "Your account is not currently authorized to confirm customers.", "not currently authorized"],
  ])("shows the refusal for HTTP %s", async (status, message, shown) => {
    const { ApiError } = await vi.importActual<typeof import("@/lib/api/client")>("@/lib/api/client");
    postMock.mockRejectedValue(new ApiError(status, message));
    renderWith(<CustomerConfirmationPanel workItemId={ITEM} />);
    fireEvent.click(await screen.findByRole("radio", { name: /Adjacent Alpha/ }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm Adjacent Alpha" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(shown);
  });

  it("keeps the refusal visible after the refreshed state closes the picker", async () => {
    const { ApiError } = await vi.importActual<typeof import("@/lib/api/client")>("@/lib/api/client");
    postMock.mockImplementation(async () => {
      currentState = CONFIRMED_BETA; // someone else confirmed meanwhile
      throw new ApiError(409, "Email load action requires review (customer_confirmation_conflict).");
    });
    renderWith(<CustomerConfirmationPanel workItemId={ITEM} />);
    fireEvent.click(await screen.findByRole("radio", { name: /Adjacent Alpha/ }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm Adjacent Alpha" }));
    expect(await screen.findByText("Confirmed", { exact: true })).toBeInTheDocument();
    expect(screen.queryByRole("radio")).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("confirmed by someone else");
  });

  it("shows a verified customer with nothing to confirm", async () => {
    currentState = baseState({
      state: "verified", reason: "verified_label", evidence_status: "verified",
      authorized_customer_id: ALPHA, authorized_customer: "Adjacent Alpha", candidates: [], can_confirm: false,
    });
    renderWith(<CustomerConfirmationPanel workItemId={ITEM} />);
    expect(await screen.findByText("Verified from email")).toBeInTheDocument();
    expect(screen.getByText(`#${ALPHA}`)).toBeInTheDocument();
    expect(screen.queryByRole("radio")).not.toBeInTheDocument();
  });

  it("changes a confirmed customer against the revision the operator is looking at", async () => {
    currentState = { ...CONFIRMED_BETA, confirmation_revision: "9007199254741001" };
    postMock.mockResolvedValue({ ok: true, work_item_id: ITEM, customer: "Adjacent Alpha", evidence_status: "weak",
      confirmation_id: "9007199254741002", customer_id: ALPHA, recorded: true });
    renderWith(<CustomerConfirmationPanel workItemId={ITEM} />);
    fireEvent.click(await screen.findByRole("button", { name: "Change customer" }));
    fireEvent.click(screen.getByRole("radio", { name: /Adjacent Alpha/ }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm Adjacent Alpha" }));
    await waitFor(() =>
      expect(postMock).toHaveBeenCalledWith(`/api/v1/work-items/${ITEM}/confirm-customer`, {
        customer: "Adjacent Alpha",
        customer_id: ALPHA,
        expected_revision: "9007199254741001",
        expected_evidence_fingerprint: FINGERPRINT,
      }),
    );
  });

  it("sends the revision and evidence presented when the customer was chosen, not a refreshed one", async () => {
    const { ApiError } = await vi.importActual<typeof import("@/lib/api/client")>("@/lib/api/client");
    postMock.mockRejectedValue(new ApiError(409, "Email load action requires review (customer_confirmation_conflict)."));
    renderWith(<CustomerConfirmationPanel workItemId={ITEM} />);
    fireEvent.click(await screen.findByRole("radio", { name: /Adjacent Beta/ }));

    // The state refreshes after the choice (here via a search), with a newer
    // revision and different evidence.
    currentState = baseState({ confirmation_revision: "9007199254741005", evidence_fingerprint: "b".repeat(64) });
    fireEvent.change(screen.getByLabelText("Find a customer"), { target: { value: "Adjacent" } });
    expect(await screen.findByText(/This item changed after you chose Adjacent Beta/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Confirm Adjacent Beta" }));
    await waitFor(() =>
      expect(postMock).toHaveBeenCalledWith(`/api/v1/work-items/${ITEM}/confirm-customer`, {
        customer: "Adjacent Beta",
        customer_id: BETA,
        expected_revision: "0",
        expected_evidence_fingerprint: FINGERPRINT,
      }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("confirmed by someone else");
  });

  it("after a refusal, clears the choice, keeps the reason, and re-chooses the same customer on refreshed state", async () => {
    const { ApiError } = await vi.importActual<typeof import("@/lib/api/client")>("@/lib/api/client");
    postMock.mockImplementationOnce(async () => {
      currentState = baseState({ confirmation_revision: "9007199254741007", evidence_fingerprint: "c".repeat(64) });
      throw new ApiError(409, "Email load action requires review (customer_evidence_changed).");
    });
    renderWith(<CustomerConfirmationPanel workItemId={ITEM} />);
    fireEvent.click(await screen.findByRole("radio", { name: /Adjacent Beta/ }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm Adjacent Beta" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("email changed while you were choosing");
    await waitFor(() => expect(screen.getByRole("radio", { name: /Adjacent Beta/ })).not.toBeChecked());
    expect(screen.getByRole("button", { name: "Confirm customer" })).toBeDisabled();

    postMock.mockResolvedValueOnce({ ok: true, work_item_id: ITEM, customer: "Adjacent Beta", evidence_status: "weak",
      confirmation_id: "9007199254741008", customer_id: BETA, recorded: true });
    fireEvent.click(screen.getByRole("radio", { name: /Adjacent Beta/ }));
    expect(screen.getByRole("alert")).toHaveTextContent("email changed while you were choosing");
    fireEvent.click(screen.getByRole("button", { name: "Confirm Adjacent Beta" }));
    await waitFor(() => expect(postMock).toHaveBeenCalledTimes(2));
    expect(postMock.mock.calls[1][1]).toEqual({
      customer: "Adjacent Beta",
      customer_id: BETA,
      expected_revision: "9007199254741007",
      expected_evidence_fingerprint: "c".repeat(64),
    });
  });

  it("re-choosing the checked customer after the item changed recaptures the current state", async () => {
    postMock.mockResolvedValue({ ok: true, work_item_id: ITEM, customer: "Adjacent Beta", evidence_status: "weak",
      confirmation_id: "9007199254741009", customer_id: BETA, recorded: true });
    renderWith(<CustomerConfirmationPanel workItemId={ITEM} />);
    fireEvent.click(await screen.findByRole("radio", { name: /Adjacent Beta/ }));
    currentState = baseState({ confirmation_revision: "9007199254741010", evidence_fingerprint: "d".repeat(64) });
    fireEvent.change(screen.getByLabelText("Find a customer"), { target: { value: "Adjacent" } });
    expect(await screen.findByText(/This item changed after you chose Adjacent Beta/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("radio", { name: /Adjacent Beta/ }));
    expect(screen.queryByText(/This item changed after you chose/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Confirm Adjacent Beta" }));
    await waitFor(() =>
      expect(postMock).toHaveBeenCalledWith(`/api/v1/work-items/${ITEM}/confirm-customer`, {
        customer: "Adjacent Beta",
        customer_id: BETA,
        expected_revision: "9007199254741010",
        expected_evidence_fingerprint: "d".repeat(64),
      }),
    );
  });

  it("lets a confirmed customer be changed only on request", async () => {
    currentState = CONFIRMED_BETA;
    renderWith(<CustomerConfirmationPanel workItemId={ITEM} />);
    expect(await screen.findByText(/by dispatcher@calitrans.test/)).toBeInTheDocument();
    expect(screen.queryByRole("radio")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Change customer" }));
    expect(screen.getAllByRole("radio")).toHaveLength(3);
  });

  it("explains a stale confirmation and offers the picker again", async () => {
    currentState = baseState({
      state: "stale", reason: "customer_confirmation_stale",
      latest_confirmation: { ...CONFIRMED_BETA.latest_confirmation!, current: false },
    });
    renderWith(<CustomerConfirmationPanel workItemId={ITEM} />);
    expect(await screen.findByText("Confirmation out of date")).toBeInTheDocument();
    expect(screen.getByText(/email changed after/)).toHaveTextContent("Adjacent Beta");
    expect(screen.getAllByRole("radio")).toHaveLength(3);
  });

  it.each([
    ["conflicting_customer", "names more than one customer"],
    ["customer_ambiguous", "matches more than one customer record"],
  ])("blocks %s with no picker", async (reason, shown) => {
    currentState = baseState({ state: "blocked", reason, candidates: [], can_confirm: false });
    renderWith(<CustomerConfirmationPanel workItemId={ITEM} />);
    expect(await screen.findByRole("alert")).toHaveTextContent(shown);
    expect(screen.queryByRole("radio")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Confirm/ })).not.toBeInTheDocument();
  });

  it("offers a retry when customer records are unavailable", async () => {
    currentState = baseState({ state: "blocked", reason: "lookup_unavailable", candidates: [], can_confirm: false });
    renderWith(<CustomerConfirmationPanel workItemId={ITEM} />);
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(getMock.mock.calls.filter(([p]) => String(p).includes("customer-confirmation")).length).toBeGreaterThan(1));
  });

  it("tells a role without confirmation rights to ask, with no picker", async () => {
    currentState = baseState({ can_confirm: false });
    renderWith(<CustomerConfirmationPanel workItemId={ITEM} />);
    expect(await screen.findByText(/Your role cannot confirm customers/)).toBeInTheDocument();
    expect(screen.queryByRole("radio")).not.toBeInTheDocument();
  });

  it("renders nothing for a non-email work item", async () => {
    currentState = baseState({ applicable: false, state: "not_applicable", candidates: [], can_confirm: false });
    const { container } = renderWith(<CustomerConfirmationPanel workItemId={ITEM} />);
    await waitFor(() => expect(getMock).toHaveBeenCalled());
    await waitFor(() => expect(container.querySelector("section")).toBeNull());
  });
});

describe("WorkItemDetail load actions after confirmation", () => {
  const detail = {
    id: ITEM, source_sender: "Elena <elena@example.com>", source_subject: "New booking", source_received_at: null,
    original_email_body: "", parsed_data: { Customer: "Example", "Booking Number": "EIW-1" },
    request_type: "New Booking", matched_load_id: null, conversation_key: "EIW-1", review_status: "Open",
    confidence_score: 80, attachments: { current: [], prior: [] },
    communication_summary: { message_count: 1, last_message_at: null }, order_draft: { exists: false },
    allowed_actions: ["create_load", "close_work_item", "link_to_load"],
  };

  beforeEach(() => {
    permissions = ["work_item:manage"];
    routeGets({
      [`/work-items/${ITEM}`]: detail,
      "/conversation?page=1&page_size=50": { messages: [], page: 1, page_size: 50, total_items: 0, total_pages: 1 },
      "/attachments": { current: [], prior: [] },
    });
    postMock.mockResolvedValue({ ok: true, work_item_id: ITEM, load_id: "9007199254741777" });
  });

  afterEach(() => vi.clearAllMocks());

  it("sends the authorized customer, not the parsed sender-derived one", async () => {
    currentState = CONFIRMED_BETA;
    renderWith(<WorkItemDetail workItemId={ITEM} />);
    await screen.findByText(`#${BETA}`);
    fireEvent.click(within(screen.getByRole("region", { name: "Actions" })).getByRole("button", { name: "Create Load" }));
    await waitFor(() =>
      expect(postMock).toHaveBeenCalledWith(`/api/v1/work-items/${ITEM}/create-load`, {
        approved_fields: { Customer: "Adjacent Beta", "Booking Number": "EIW-1" },
      }),
    );
  });

  it("does not carry a customer choice over to another work item", async () => {
    const OTHER = "9007199254740996";
    currentState = baseState();
    routeGets({
      [`/work-items/${ITEM}`]: detail,
      [`/work-items/${OTHER}`]: { ...detail, id: OTHER, source_subject: "Other booking" },
      "/conversation?page=1&page_size=50": { messages: [], page: 1, page_size: 50, total_items: 0, total_pages: 1 },
      "/attachments": { current: [], prior: [] },
    });
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const at = (id: string) => <QueryClientProvider client={queryClient}><WorkItemDetail workItemId={id} /></QueryClientProvider>;
    // Visit the other item first so it is cached: switching back then keeps
    // the detail view mounted (the case where a choice used to carry over).
    const view = render(at(OTHER));
    expect(await screen.findByRole("heading", { name: "Other booking" })).toBeInTheDocument();
    await screen.findByRole("radio", { name: /Adjacent Beta/ });
    view.rerender(at(ITEM));
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Other booking" })).not.toBeInTheDocument());
    fireEvent.click(await screen.findByRole("radio", { name: /Adjacent Beta/ }));
    expect(screen.getByRole("button", { name: "Confirm Adjacent Beta" })).toBeEnabled();

    view.rerender(at(OTHER));
    expect(await screen.findByRole("heading", { name: "Other booking" })).toBeInTheDocument();
    const beta = await screen.findByRole("radio", { name: /Adjacent Beta/ });
    expect(beta).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Confirm customer" })).toBeDisabled();
    expect(screen.queryByText(/This item changed after you chose/)).not.toBeInTheDocument();
    expect(postMock).not.toHaveBeenCalled();
  });

  it("explains a customer refusal on Create Load instead of the generic conflict notice", async () => {
    currentState = baseState();
    const { ApiError } = await vi.importActual<typeof import("@/lib/api/client")>("@/lib/api/client");
    postMock.mockRejectedValue(new ApiError(409, "Email load action requires review (customer_unconfirmed)."));
    renderWith(<WorkItemDetail workItemId={ITEM} />);
    const actions = await screen.findByRole("region", { name: "Actions" });
    fireEvent.click(within(actions).getByRole("button", { name: "Create Load" }));
    expect(await within(actions).findByRole("alert")).toHaveTextContent("Confirm the correct customer first");
    expect(postMock).toHaveBeenCalledWith(`/api/v1/work-items/${ITEM}/create-load`, {
      approved_fields: { Customer: "Example", "Booking Number": "EIW-1" },
    });
  });
});
