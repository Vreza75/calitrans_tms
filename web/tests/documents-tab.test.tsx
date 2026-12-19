// DOC-ACCESS-01: DocumentsTab - preview/download controls only for
// available documents, clear pending/failed states, per-row opening and
// error states, and the load-document boundary (never the Inbox route).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DocumentsTab } from "@/components/load-workspace/DocumentsTab";

const getMock = vi.fn();
const openLoadDocumentMock = vi.fn();
const openAttachmentMock = vi.fn();
let permissions: string[] = [];

vi.mock("@/lib/api/client", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api/client")>("@/lib/api/client");
  return {
    ...actual,
    apiClient: { get: (...args: unknown[]) => getMock(...args), post: vi.fn() },
    openLoadDocument: (...args: unknown[]) => openLoadDocumentMock(...args),
    openAttachment: (...args: unknown[]) => openAttachmentMock(...args),
  };
});

vi.mock("@/lib/auth/AuthContext", () => ({
  useAuth: () => ({ hasPermission: (permission: string) => permissions.includes(permission) }),
}));

const DOCS = [
  { id: "1", document_type: "load_pdf", filename: "pod.pdf", source: "web", status: "available", created_at: "2026-12-19T10:00:00Z" },
  { id: "2", document_type: "load_pdf", filename: "rate.xlsx", source: "web", status: "available", created_at: "2026-12-19T10:01:00Z" },
  { id: "3", document_type: "load_pdf", filename: "bol.pdf", source: "web", status: "pending", created_at: "2026-12-19T10:02:00Z" },
  { id: "4", document_type: "load_pdf", filename: "lost.pdf", source: "web", status: "failed", created_at: "2026-12-19T10:03:00Z" },
];

function renderTab() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <DocumentsTab loadId={"7"} />
    </QueryClientProvider>,
  );
}

describe("DocumentsTab preview and download", () => {
  beforeEach(() => {
    permissions = ["load:view", "document:attach"];
    getMock.mockResolvedValue(DOCS);
    openLoadDocumentMock.mockResolvedValue(undefined);
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it("offers preview only for previewable available documents and download for every available one", async () => {
    renderTab();
    expect(await screen.findByRole("button", { name: "Preview pod.pdf" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Download pod.pdf" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Preview rate.xlsx" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Download rate.xlsx" })).toBeInTheDocument();
  });

  it("shows pending and failed documents without any open control", async () => {
    renderTab();
    expect(await screen.findByText(/will be available shortly/)).toBeInTheDocument();
    expect(screen.getByText(/could not be stored/)).toBeInTheDocument();
    for (const name of ["bol.pdf", "lost.pdf"]) {
      expect(screen.queryByRole("button", { name: `Preview ${name}` })).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: `Download ${name}` })).not.toBeInTheDocument();
    }
  });

  it("opens through the load-document helper, never the Inbox attachment route", async () => {
    renderTab();
    fireEvent.click(await screen.findByRole("button", { name: "Preview pod.pdf" }));
    await waitFor(() => expect(openLoadDocumentMock).toHaveBeenCalledWith("7", "1", "preview", "pod.pdf"));
    fireEvent.click(screen.getByRole("button", { name: "Download rate.xlsx" }));
    await waitFor(() => expect(openLoadDocumentMock).toHaveBeenCalledWith("7", "2", "download", "rate.xlsx"));
    expect(openAttachmentMock).not.toHaveBeenCalled();
  });

  it("shows a busy state while opening and disables that row's controls", async () => {
    let finish: () => void = () => {};
    openLoadDocumentMock.mockImplementation(() => new Promise<void>((resolve) => (finish = resolve)));
    renderTab();
    fireEvent.click(await screen.findByRole("button", { name: "Download pod.pdf" }));
    expect(await screen.findByText("Downloading...")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Preview pod.pdf" })).toBeDisabled();
    finish();
    await waitFor(() => expect(screen.getByRole("button", { name: "Download pod.pdf" })).toHaveTextContent("Download"));
  });

  it.each([
    [403, "Forbidden", "You do not have access to this document."],
    [404, "The document file is not available on this server.", "The document file is not available on this server."],
    [404, "Document not found for this load.", "Document not found for this load."],
    [409, "This document is not available yet.", "This document is not available yet."],
    [400, "The stored document failed its integrity check.", "The stored document failed its integrity check."],
  ])("shows the refusal for HTTP %s on that row", async (status, message, shown) => {
    const { ApiError } = await vi.importActual<typeof import("@/lib/api/client")>("@/lib/api/client");
    openLoadDocumentMock.mockRejectedValue(new ApiError(status, message));
    renderTab();
    fireEvent.click(await screen.findByRole("button", { name: "Preview pod.pdf" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(shown);
  });

  it("explains a blocked popup", async () => {
    const { PopupBlockedError } = await vi.importActual<typeof import("@/lib/api/client")>("@/lib/api/client");
    openLoadDocumentMock.mockRejectedValue(new PopupBlockedError());
    renderTab();
    fireEvent.click(await screen.findByRole("button", { name: "Preview pod.pdf" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/blocked the new tab/);
  });

  it("hides open controls from a role without load:view", async () => {
    permissions = ["document:attach"];
    renderTab();
    expect(await screen.findByText("pod.pdf")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Preview|Download/ })).not.toBeInTheDocument();
  });
});
