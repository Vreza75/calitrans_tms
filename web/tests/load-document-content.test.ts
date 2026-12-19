// DOC-ACCESS-01: shared protected-content helper as used for official load
// documents - preview (allowlisted render in a new tab) and download
// (opaque bytes saved through a temporary link, never rendered).
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  isPreviewableFilename,
  openLoadDocument,
  PopupBlockedError,
  safeDownloadName,
  setTokenGetter,
  setUnauthorizedHandler,
} from "@/lib/api/client";

function fakeResponse(init: { ok?: boolean; status?: number; contentType?: string; body?: string; json?: unknown }): Response {
  const status = init.status ?? 200;
  return {
    ok: init.ok ?? status < 400,
    status,
    headers: { get: (name: string) => (name.toLowerCase() === "content-type" ? init.contentType ?? null : null) },
    blob: async () => new Blob([init.body ?? "%PDF-1.4"], { type: init.contentType ?? "application/pdf" }),
    json: async () => init.json ?? {},
  } as unknown as Response;
}

describe("openLoadDocument", () => {
  let createdBlobs: Blob[];

  beforeEach(() => {
    createdBlobs = [];
    setTokenGetter(() => "test-bearer-token");
    setUnauthorizedHandler(null);
    vi.stubGlobal("URL", class extends URL {
      static createObjectURL = vi.fn((blob: Blob) => {
        createdBlobs.push(blob);
        return "blob:mock-url";
      });
      static revokeObjectURL = vi.fn();
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("previews through the load-document endpoint with the bearer token", async () => {
    const tab = { close: vi.fn(), location: { href: "" } };
    vi.spyOn(window, "open").mockReturnValue(tab as unknown as Window);
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue(fakeResponse({ contentType: "application/pdf" }));

    await openLoadDocument("7", "42", "preview", "pod.pdf");

    const [url, init] = fetchSpy.mock.calls[0];
    expect(url).toBe("http://localhost:8000/api/v1/loads/7/documents/42/content");
    expect((init?.headers as Record<string, string>).Authorization).toBe("Bearer test-bearer-token");
    expect(url).not.toContain("/attachments/"); // never the Inbox evidence route
    expect(tab.location.href).toBe("blob:mock-url");
    expect(createdBlobs[0].type).toBe("application/pdf");
  });

  it("refuses to render a non-allowlisted type in a preview", async () => {
    const tab = { close: vi.fn(), location: { href: "" } };
    vi.spyOn(window, "open").mockReturnValue(tab as unknown as Window);
    vi.spyOn(globalThis, "fetch").mockResolvedValue(fakeResponse({ contentType: "text/html", body: "<script>x</script>" }));

    await openLoadDocument("7", "42", "preview", "pod.pdf");
    expect(createdBlobs[0].type).toBe("application/octet-stream");
  });

  it("downloads as opaque bytes through a temporary link with a cleaned name, opening no tab", async () => {
    vi.useFakeTimers();
    const openSpy = vi.spyOn(window, "open");
    vi.spyOn(globalThis, "fetch").mockResolvedValue(fakeResponse({ contentType: "application/pdf" }));
    const clicks: { download: string; href: string; inDocument: boolean }[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      clicks.push({ download: this.download, href: this.href, inDocument: document.body.contains(this) });
    });

    await openLoadDocument("7", "42", "download", "../Proof of Delivery.pdf");

    expect(openSpy).not.toHaveBeenCalled();
    expect(clicks).toEqual([{ download: "_Proof of Delivery.pdf", href: "blob:mock-url", inDocument: true }]);
    expect(createdBlobs[0].type).toBe("application/octet-stream");
    expect(document.querySelectorAll("a[download]")).toHaveLength(0); // link removed
    vi.advanceTimersByTime(30_000);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:mock-url");
  });

  it("surfaces the API refusal for a download and creates no blob", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      fakeResponse({ status: 409, json: { error: { code: "conflict", message: "This document is not available yet." } } }),
    );
    await expect(openLoadDocument("7", "42", "download", "pod.pdf")).rejects.toMatchObject({
      status: 409,
      message: "This document is not available yet.",
    });
    expect(URL.createObjectURL).not.toHaveBeenCalled();
  });

  it("closes the preview tab when the API refuses", async () => {
    const tab = { close: vi.fn(), location: { href: "" } };
    vi.spyOn(window, "open").mockReturnValue(tab as unknown as Window);
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      fakeResponse({ status: 404, json: { error: { code: "not_found", message: "Document not found for this load." } } }),
    );
    await expect(openLoadDocument("7", "42", "preview", "pod.pdf")).rejects.toMatchObject({ status: 404 });
    expect(tab.close).toHaveBeenCalledTimes(1);
  });

  it("reports a blocked popup without fetching", async () => {
    vi.spyOn(window, "open").mockReturnValue(null);
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    await expect(openLoadDocument("7", "42", "preview", "pod.pdf")).rejects.toBeInstanceOf(PopupBlockedError);
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("calls the unauthorized handler on 401", async () => {
    const onUnauthorized = vi.fn();
    setUnauthorizedHandler(onUnauthorized);
    vi.spyOn(globalThis, "fetch").mockResolvedValue(fakeResponse({ status: 401, json: { error: { message: "Sign in." } } }));
    await expect(openLoadDocument("7", "42", "download", "pod.pdf")).rejects.toMatchObject({ status: 401 });
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });
});

describe("preview allowlist and download names", () => {
  it.each([
    ["pod.pdf", true], ["SCAN.JPG", true], ["photo.jpeg", true], ["a.png", true], ["a.gif", true], ["a.webp", false],
    ["invoice.html", false], ["drawing.svg", false], ["notes.txt", false], ["archive.zip", false], ["noextension", false], ["", false],
  ])("%s previewable: %s", (name, expected) => {
    expect(isPreviewableFilename(name)).toBe(expected);
  });

  it.each([
    ["pod.pdf", "pod.pdf"],
    ["../../etc/passwd", "_.._etc_passwd"],
    ["a\\b.pdf", "a_b.pdf"],
    [".hidden.pdf", "hidden.pdf"],
    ["", "document"],
    [null, "document"],
  ])("%s -> %s", (name, expected) => {
    expect(safeDownloadName(name as string | null)).toBe(expected);
  });
});
