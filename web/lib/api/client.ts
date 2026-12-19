// Centralized FastAPI client. Every request goes through here - no ad
// hoc fetch() calls in components. Owns: base URL, auth header, JSON
// parsing, error normalization (api/errors.py's {"error": {...}}
// envelope -> ApiError), and 401 handling (clears the session and lets
// the caller/auth context redirect to /login - this module has no
// router access itself).
import type { ApiErrorEnvelope } from "./types";
import type { EntityId } from "./identifiers";

const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  status: number;
  code?: string;
  details?: Record<string, unknown>;

  constructor(status: number, message: string, code?: string, details?: Record<string, unknown>) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export type Unauthorized401Handler = () => void;

let onUnauthorized: Unauthorized401Handler | null = null;

// Set once by the auth context at app startup - avoids a circular
// import (auth context needs the client; the client should not import
// the auth context back).
export function setUnauthorizedHandler(handler: Unauthorized401Handler | null): void {
  onUnauthorized = handler;
}

let getToken: () => string | null = () => null;

export function setTokenGetter(getter: () => string | null): void {
  getToken = getter;
}

async function parseErrorBody(response: Response): Promise<ApiError> {
  let message = `Request failed with status ${response.status}.`;
  let code: string | undefined;
  let details: Record<string, unknown> | undefined;

  try {
    const body = (await response.json()) as ApiErrorEnvelope;
    if (body?.error?.message) {
      message = body.error.message;
      code = body.error.code;
      details = body.error.details;
    }
  } catch {
    // Response body was not JSON (or empty) - fall back to the generic
    // message above rather than throwing while building an error.
  }

  return new ApiError(response.status, message, code, details);
}

type RequestOptions = {
  method?: "GET" | "POST" | "PUT" | "DELETE";
  body?: unknown;
  signal?: AbortSignal;
};

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const token = getToken();
  const headers: Record<string, string> = { Accept: "application/json" };
  // FormData (Phase 10C: document upload) is sent as-is - fetch sets its
  // own Content-Type with the multipart boundary parameter, which a
  // manually-set "application/json" (or even a manually-set multipart
  // header without the boundary) would break.
  const isFormData = options.body instanceof FormData;
  if (options.body !== undefined && !isFormData) {
    headers["Content-Type"] = "application/json";
  }
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }

  const response = await fetch(`${API_BASE_URL}${path}`, {
    method: options.method ?? "GET",
    headers,
    body: options.body === undefined ? undefined : isFormData ? (options.body as FormData) : JSON.stringify(options.body),
    signal: options.signal,
  });

  if (response.status === 401) {
    onUnauthorized?.();
  }

  if (!response.ok) {
    throw await parseErrorBody(response);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

export const apiClient = {
  get: <T>(path: string, signal?: AbortSignal) => apiRequest<T>(path, { method: "GET", signal }),
  post: <T>(path: string, body?: unknown, signal?: AbortSignal) =>
    apiRequest<T>(path, { method: "POST", body, signal }),
  put: <T>(path: string, body?: unknown, signal?: AbortSignal) =>
    apiRequest<T>(path, { method: "PUT", body, signal }),
};

// Thrown when window.open() returns null (the browser's popup blocker
// rejected the new tab, or the call happened outside a user gesture).
// A distinct type so callers/tests can tell this apart from an ApiError -
// there was never a request to fail, so there is nothing to fetch.
export class PopupBlockedError extends Error {
  constructor() {
    super("Unable to open the attachment: the browser blocked the new tab. Allow popups for this site and try again.");
    this.name = "PopupBlockedError";
  }
}

// Content types a blob: URL may render as-is (DOC-ACCESS-01: shared by
// Inbox attachments and load documents). Bytes are untrusted: a blob: URL
// created on this page's origin renders with that origin's privileges, so
// an HTML or SVG file (even one mislabeled as a PDF) could run script with
// access to this page's sessionStorage, including the Bearer token. Only
// these inert-to-render types pass through; everything else is forced to
// application/octet-stream, so it downloads instead of rendering. Enforced
// on the blob the browser acts on, whatever Content-Type the server sent.
const RENDERABLE_TYPES = new Set(["application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp", "text/plain"]);

// File extensions the UI offers "Preview" for (the server decides the real
// type; RENDERABLE_TYPES still gates what is rendered).
const PREVIEWABLE_EXTENSIONS = new Set(["pdf", "png", "jpg", "jpeg", "gif"]);

export function isPreviewableFilename(filename: string | null | undefined): boolean {
  const extension = (filename ?? "").split(".").pop()?.toLowerCase() ?? "";
  return (filename ?? "").includes(".") && PREVIEWABLE_EXTENSIONS.has(extension);
}

export type ContentMode = "preview" | "download";

// A download name with no path separators, control characters or
// leading dots - the browser applies its own rules on top.
export function safeDownloadName(filename: string | null | undefined): string {
  const cleaned = (filename ?? "")
    .replace(/[\u0000-\u001f\u007f/\\]+/g, "_")
    .replace(/^\.+/, "")
    .trim()
    .slice(0, 150);
  return cleaned || "document";
}

async function fetchProtected(path: string): Promise<Response> {
  const token = getToken();
  const headers: Record<string, string> = {};
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  const response = await fetch(`${API_BASE_URL}${path}`, { headers });
  if (response.status === 401) {
    onUnauthorized?.();
  }
  if (!response.ok) {
    throw await parseErrorBody(response);
  }
  return response;
}

// Opens protected content (an API path that needs the Bearer token) either
// as a preview in a new tab or as a file download. A plain `<a href>`
// cannot work here for two independent reasons: (1) a relative href
// resolves against Next.js's own origin, not FastAPI's - broken whenever
// the two run on different origins (the default dev/prod topology, per
// CORS_ALLOWED_ORIGINS existing specifically to support that split); (2)
// even with the right origin, these endpoints require a Bearer token
// (api/auth.py's require_auth reads only the Authorization header, never a
// cookie) - a browser-native navigation can't attach one. So: fetch with
// the same auth header every other call uses, then hand the resulting
// bytes to the browser as a blob URL.
export async function openProtectedContent(
  path: string,
  options: { mode: ContentMode; filename?: string | null },
): Promise<void> {
  if (options.mode === "download") {
    await downloadProtectedContent(path, options.filename);
    return;
  }

  // Must open the tab synchronously, before the `await` below - calling
  // window.open() after an async gap loses the user-gesture context and
  // every major browser silently blocks it as a popup (no error, no
  // event - just nothing happens). Open a blank tab first, point it at
  // the blob once the fetch resolves. Deliberately no "noopener": this
  // function needs the window handle back to navigate it later, and the
  // target is always our own blob: URL, never an external/untrusted one,
  // so the opener-leak risk noopener guards against doesn't apply here.
  const tab = window.open("", "_blank");

  // window.open() returns null when the popup is blocked. Fetching the
  // bytes anyway and quietly dropping them would report success with
  // nothing having happened. Fail loudly instead, before spending a
  // network request on bytes that can never be shown.
  if (!tab) {
    throw new PopupBlockedError();
  }

  // Every failure path below (network error, non-2xx response, a body
  // read that fails mid-stream, or the final navigation itself throwing -
  // e.g. the user manually closed the blank tab before the fetch
  // resolved) must close the temporary tab rather than leaving an
  // orphaned about:blank window behind, and must never leave a created
  // object URL un-revoked.
  let blobUrl: string | null = null;
  try {
    const response = await fetchProtected(path);
    const reportedType = (response.headers.get("content-type") ?? "").split(";")[0].trim().toLowerCase();
    const safeType = RENDERABLE_TYPES.has(reportedType) ? reportedType : "application/octet-stream";

    const rawBlob = await response.blob();
    const blob = safeType === rawBlob.type ? rawBlob : new Blob([await rawBlob.arrayBuffer()], { type: safeType });
    blobUrl = URL.createObjectURL(blob);
    tab.location.href = blobUrl;
  } catch (error) {
    tab.close();
    if (blobUrl) {
      URL.revokeObjectURL(blobUrl);
    }
    throw error;
  }

  // Revoke once the tab has had time to load the blob - revoking
  // immediately can race the tab's own fetch of the object URL.
  const urlToRevoke = blobUrl;
  setTimeout(() => URL.revokeObjectURL(urlToRevoke), 30_000);
}

// Saves protected content as a file. The blob is always
// application/octet-stream, so nothing is rendered on this origin; the
// name comes from our own document record, cleaned by safeDownloadName.
async function downloadProtectedContent(path: string, filename?: string | null): Promise<void> {
  const response = await fetchProtected(path);
  const rawBlob = await response.blob();
  const blob = new Blob([await rawBlob.arrayBuffer()], { type: "application/octet-stream" });
  const blobUrl = URL.createObjectURL(blob);
  try {
    const link = document.createElement("a");
    link.href = blobUrl;
    link.download = safeDownloadName(filename);
    link.rel = "noopener";
    link.style.display = "none";
    document.body.appendChild(link);
    link.click();
    link.remove();
  } catch (error) {
    URL.revokeObjectURL(blobUrl);
    throw error;
  }
  setTimeout(() => URL.revokeObjectURL(blobUrl), 30_000);
}

// Inbox evidence: an email attachment, authorized through its work item
// (api/routers/attachments.py). Always a preview.
export async function openAttachment(attachmentRef: string, workItemId: string): Promise<void> {
  await openProtectedContent(
    `/api/v1/attachments/${encodeURIComponent(attachmentRef)}/content?work_item_id=${encodeURIComponent(workItemId)}`,
    { mode: "preview" },
  );
}

// Official load document (DOC-ACCESS-01): authorized through the load
// (LOAD_VIEW, document must belong to the load and be available -
// application/documents/queries.py). A separate endpoint and boundary from
// Inbox evidence.
export async function openLoadDocument(
  loadId: EntityId,
  documentId: EntityId,
  mode: ContentMode,
  filename?: string | null,
): Promise<void> {
  await openProtectedContent(
    `/api/v1/loads/${encodeURIComponent(loadId)}/documents/${encodeURIComponent(documentId)}/content`,
    { mode, filename },
  );
}
