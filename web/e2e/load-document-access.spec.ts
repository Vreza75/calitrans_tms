import { expect, test, type Page, type Route } from "@playwright/test";

// DOC-ACCESS-01: preview and download of official load documents in the
// Load Workspace. Mocked backend, same pattern as load-workspace.spec.ts -
// no live FastAPI/Postgres/Supabase. The server-side authorization,
// wrong-load, pending, integrity and missing-file refusals themselves are
// covered against a real database by tests/test_document_storage_*.py;
// these tests prove the browser sends the right request, renders each
// refusal, and opens/saves the bytes correctly on desktop and mobile.

const DISPATCHER_ME = {
  email: "dispatcher@calitrans.test",
  display_name: "Test Dispatcher",
  role: "dispatcher",
  permissions: ["load:view", "load:edit", "document:attach"],
};

// 1x1 transparent PNG.
const PNG_BYTES = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==",
  "base64",
);
const PDF_BYTES = Buffer.from("%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n");

type Doc = { id: string; filename: string; status: string };

function docRow(doc: Doc) {
  return { id: doc.id, document_type: "load_pdf", filename: doc.filename, source: "web", status: doc.status, created_at: "2026-12-19T12:00:00Z" };
}

function loadDetail(loadId = "1") {
  return {
    id: loadId, type: "Import", load_id: "1", booking_number: "BKG-001", reference_number: "REF-001", container_number: "CONT-001",
    customer: "Acme Imports", port: "Port of LA", warehouse: "Main Warehouse", address: "123 Harbor Blvd",
    document_cutoff: null, delivery_need_date: null, load_date: null, lfd: null, status: "Ready to Dispatch",
    driver_name: "", truck_assigned: "", chassis: "", size: "40", billing_notes: "", dispatcher_notes: "",
    invoice_status: "Not Invoiced", driver_pay_status: "Unpaid", closeout_stage: "Not Started", steamship_line: "MSC",
    vessel_name: "", terminal: "APM", pickup_appointment: null, delivery_appointment: null, empty_return_location: "",
    empty_return_date: null, parent_booking_key: "", container_sequence: null, container_total: null,
    created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-19T12:00:00Z", row_revision: "1",
  };
}

const empty = { items: [], page: 1, page_size: 50, total_items: 0, total_pages: 1, sort_by: "", sort_direction: "desc" };

type Recorder = { contentRequests: { url: string; authorization: string | undefined }[]; attachmentRequests: string[] };

async function mockBackend(page: Page, docs: () => Doc[], loadId = "1"): Promise<Recorder> {
  const recorder: Recorder = { contentRequests: [], attachmentRequests: [] };
  await page.route("**/api/v1/auth/login", (route) => route.fulfill({ json: { token: "test-session-token", actor: DISPATCHER_ME.email, role: "dispatcher" } }));
  await page.route("**/api/v1/me", (route) => route.fulfill({ json: DISPATCHER_ME }));
  await page.route(`**/api/v1/loads/${loadId}/detail`, (route) => route.fulfill({ json: loadDetail(loadId) }));
  await page.route(`**/api/v1/loads/${loadId}/communications**`, (route) => route.fulfill({ json: empty }));
  await page.route(`**/api/v1/loads/${loadId}/timeline**`, (route) => route.fulfill({ json: empty }));
  await page.route(`**/api/v1/loads/${loadId}/documents`, (route) => route.fulfill({ json: docs().map(docRow) }));
  // Official documents must never be fetched through the Inbox evidence route.
  await page.route("**/api/v1/attachments/**", (route) => {
    recorder.attachmentRequests.push(route.request().url());
    return route.fulfill({ status: 500, json: { error: { message: "wrong route" } } });
  });
  return recorder;
}

async function serveContent(page: Page, recorder: Recorder, handler: (documentId: string, route: Route) => Promise<void>, loadId = "1") {
  await page.route(`**/api/v1/loads/${loadId}/documents/*/content`, async (route) => {
    const request = route.request();
    recorder.contentRequests.push({ url: request.url(), authorization: await request.headerValue("authorization") ?? undefined });
    const documentId = /documents\/(\d+)\/content/.exec(request.url())![1];
    await handler(documentId, route);
  });
}

function refusal(status: number, code: string, message: string) {
  return { status, contentType: "application/json", body: JSON.stringify({ error: { code, message } }) };
}

async function openDocuments(page: Page, loadId = "1", fromLoadList = false) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(DISPATCHER_ME.email);
  await page.getByLabel("Password").fill("correct-password");
  await page.getByRole("button", { name: "Sign In" }).click();
  await page.waitForURL("**/app/**");
  if (fromLoadList) {
    await page.route("**/api/v1/loads/search**", (route) =>
      route.fulfill({ json: { ...empty, items: [loadDetail(loadId)], total_items: 1 } }));
    await page.goto("/app/loads");
    await page.getByRole("link", { name: "BKG-001" }).click();
    await page.waitForURL(`**/app/loads/${loadId}`);
  } else {
    await page.goto(`/app/loads/${loadId}`);
  }
  await page.getByRole("button", { name: "Documents" }).click();
}

test("upload, wait for finalization, then preview and download the stored bytes", async ({ page }) => {
  let docs: Doc[] = [];
  let listCallsSinceUpload = 0;
  const recorder = await mockBackend(page, () => {
    // The worker finalizes the upload in the background; the list reports
    // it pending first and available on a later poll.
    if (docs.length && docs[0].status === "pending" && ++listCallsSinceUpload >= 2) docs = [{ ...docs[0], status: "available" }];
    return docs;
  });
  await page.route("**/api/v1/loads/1/documents", (route) => {
    if (route.request().method() === "POST") {
      docs = [{ id: "11", filename: "scan.png", status: "pending" }];
      return route.fulfill({ json: { ok: true, document_id: "11", status: "pending" } });
    }
    return route.fallback();
  });
  await serveContent(page, recorder, async (_id, route) =>
    route.fulfill({ status: 200, contentType: "image/png", body: PNG_BYTES, headers: { "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store" } }),
  );

  await openDocuments(page);
  await page.locator('input[type="file"]').setInputFiles({ name: "scan.png", mimeType: "image/png", buffer: PNG_BYTES });

  await expect(page.getByText(/will be available shortly/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Download scan.png" })).toHaveCount(0);

  // Becomes available without a page reload (pending-only refresh).
  const preview = page.getByRole("button", { name: "Preview scan.png" });
  await expect(preview).toBeVisible({ timeout: 15_000 });

  const [popup] = await Promise.all([page.waitForEvent("popup"), preview.click()]);
  await popup.waitForURL((url) => url.protocol === "blob:");
  expect(await popup.evaluate(() => document.contentType)).toBe("image/png");
  await popup.close();

  const [download] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: "Download scan.png" }).click()]);
  expect(download.suggestedFilename()).toBe("scan.png");
  const saved = await download.path();
  const { readFile } = await import("node:fs/promises");
  expect(Buffer.compare(await readFile(saved), PNG_BYTES)).toBe(0);

  expect(recorder.contentRequests).toHaveLength(2);
  for (const request of recorder.contentRequests) {
    expect(request.url).toBe("http://localhost:8000/api/v1/loads/1/documents/11/content");
    expect(request.authorization).toBe("Bearer test-session-token");
  }
  expect(recorder.attachmentRequests).toEqual([]);
});

test("a PDF previews in a new tab and a non-previewable file offers download only", async ({ page }) => {
  const recorder = await mockBackend(page, () => [
    { id: "1", filename: "pod.pdf", status: "available" },
    { id: "2", filename: "rates.xlsx", status: "available" },
  ]);
  await serveContent(page, recorder, async (id, route) =>
    id === "1"
      ? route.fulfill({ status: 200, contentType: "application/pdf", body: PDF_BYTES })
      : route.fulfill({ status: 200, contentType: "application/octet-stream", body: Buffer.from("xlsx-bytes") }),
  );
  await openDocuments(page);

  const [popup] = await Promise.all([page.waitForEvent("popup"), page.getByRole("button", { name: "Preview pod.pdf" }).click()]);
  await popup.waitForURL((url) => url.protocol === "blob:");
  await popup.close();

  await expect(page.getByRole("button", { name: "Preview rates.xlsx" })).toHaveCount(0);
  const [download] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: "Download rates.xlsx" }).click()]);
  expect(download.suggestedFilename()).toBe("rates.xlsx");
});

test("pending and failed documents show their state and no open controls", async ({ page }) => {
  await mockBackend(page, () => [
    { id: "3", filename: "bol.pdf", status: "pending" },
    { id: "4", filename: "lost.pdf", status: "failed" },
  ]);
  await openDocuments(page);
  await expect(page.getByText(/will be available shortly/)).toBeVisible();
  await expect(page.getByText(/could not be stored\. Attach the file again/)).toBeVisible();
  await expect(page.getByRole("button", { name: /^(Preview|Download) / })).toHaveCount(0);
});

const REFUSALS: [string, number, string, string, string][] = [
  ["unauthorized role", 403, "forbidden", "Forbidden", "You do not have access to this document."],
  ["document of another load", 404, "not_found", "Document not found for this load.", "Document not found for this load."],
  ["missing stored content", 404, "not_found", "The document file is not available on this server.", "The document file is not available on this server."],
  ["not yet available", 409, "conflict", "This document is not available yet.", "This document is not available yet."],
  ["integrity failure", 400, "command_failed", "The stored document failed its integrity check.", "The stored document failed its integrity check."],
];

for (const [label, status, code, message, shown] of REFUSALS) {
  test(`refusal: ${label} (HTTP ${status}) is shown on the row for preview and download`, async ({ page, context }) => {
    const recorder = await mockBackend(page, () => [{ id: "5", filename: "pod.pdf", status: "available" }]);
    await serveContent(page, recorder, async (_id, route) => route.fulfill(refusal(status, code, message)));
    await openDocuments(page);

    // Preview: the blank tab opened inside the click is closed again.
    await page.getByRole("button", { name: "Preview pod.pdf" }).click();
    await expect(page.locator(".load-workspace__document-list [role=alert]")).toHaveText(shown);
    await expect.poll(() => context.pages().length).toBe(1);

    // Download: nothing is saved.
    let downloaded = false;
    page.on("download", () => (downloaded = true));
    await page.getByRole("button", { name: "Download pod.pdf" }).click();
    await expect(page.locator(".load-workspace__document-list [role=alert]")).toHaveText(shown);
    await expect(page.getByRole("button", { name: "Download pod.pdf" })).toBeEnabled();
    expect(downloaded).toBe(false);
    expect(recorder.attachmentRequests).toEqual([]);
  });
}

test.describe("mobile", () => {
  test.use({ viewport: { width: 393, height: 851 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2.75 });

  test("controls fit the screen, have touch-sized targets, and download on tap", async ({ page }) => {
    const recorder = await mockBackend(page, () => [
      { id: "6", filename: "Proof of Delivery - Container MSCU1234567 - very long scanned filename.pdf", status: "available" },
    ]);
    await serveContent(page, recorder, async (_id, route) => route.fulfill({ status: 200, contentType: "application/pdf", body: PDF_BYTES }));
    await openDocuments(page);

    const name = "Proof of Delivery - Container MSCU1234567 - very long scanned filename.pdf";
    for (const action of ["Preview", "Download"]) {
      const button = page.getByRole("button", { name: `${action} ${name}` });
      await expect(button).toBeVisible();
      const box = (await button.boundingBox())!;
      expect(box.height).toBeGreaterThanOrEqual(44);
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(393);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(393);

    const [download] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: `Download ${name}` }).tap()]);
    expect(download.suggestedFilename()).toBe(name);
  });
});

test("keyboard and mouse preserve adjacent BIGINT document IDs and the load route", async ({ page }) => {
  const loadId = "9007199254740993";
  const docs = [
    { id: "9007199254740992", filename: "first.pdf", status: "available" },
    { id: "9007199254740993", filename: "second.pdf", status: "available" },
  ];
  const recorder = await mockBackend(page, () => docs, loadId);
  await serveContent(page, recorder, async (id, route) =>
    route.fulfill({ contentType: "application/pdf", body: Buffer.from(id) }), loadId);
  await openDocuments(page, loadId, true);

  const first = page.getByRole("button", { name: "Download first.pdf" });
  const second = page.getByRole("button", { name: "Download second.pdf" });
  const [firstDownload] = await Promise.all([page.waitForEvent("download"), first.press("Enter")]);
  const [secondDownload] = await Promise.all([page.waitForEvent("download"), second.click()]);
  const { readFile } = await import("node:fs/promises");
  expect(await readFile(await firstDownload.path(), "utf8")).toBe(docs[0].id);
  expect(await readFile(await secondDownload.path(), "utf8")).toBe(docs[1].id);
  expect(recorder.contentRequests.map(({ url }) => new URL(url).pathname)).toEqual(
    docs.map(({ id }) => `/api/v1/loads/${loadId}/documents/${id}/content`),
  );
});
