// Centralized FastAPI client. Every request goes through here - no ad
// hoc fetch() calls in components. Owns: base URL, auth header, JSON
// parsing, error normalization (api/errors.py's {"error": {...}}
// envelope -> ApiError), and 401 handling (clears the session and lets
// the caller/auth context redirect to /login - this module has no
// router access itself).
import type { ApiErrorEnvelope } from "./types";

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

// A credential transition ends the request session even if the token is reused.
let sessionGeneration = 0;
let getToken: () => string | null = () => null;

export function setTokenGetter(getter: () => string | null): void {
  getToken = getter;
  sessionGeneration += 1;
}

function assertRequestSession(generation: number, token: string | null): void {
  if (generation !== sessionGeneration || token !== getToken()) {
    throw new DOMException("The request session ended.", "AbortError");
  }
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
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  signal?: AbortSignal;
};

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const generation = sessionGeneration;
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

  assertRequestSession(generation, token);
  if (!response.ok) {
    const error = await parseErrorBody(response);
    assertRequestSession(generation, token);
    if (response.status === 401) onUnauthorized?.();
    throw error;
  }

  if (response.status === 204) {
    return undefined as T;
  }

  const data = (await response.json()) as T;
  assertRequestSession(generation, token);
  return data;
}

export const apiClient = {
  get: <T>(path: string, signal?: AbortSignal) => apiRequest<T>(path, { method: "GET", signal }),
  post: <T>(path: string, body?: unknown, signal?: AbortSignal) =>
    apiRequest<T>(path, { method: "POST", body, signal }),
  put: <T>(path: string, body?: unknown, signal?: AbortSignal) =>
    apiRequest<T>(path, { method: "PUT", body, signal }),
  patch: <T>(path: string, body?: unknown, signal?: AbortSignal) =>
    apiRequest<T>(path, { method: "PATCH", body, signal }),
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

// Opens an attachment in a new tab. A plain `<a href>` cannot work here for
// two independent reasons: (1) a relative href resolves against Next.js's
// own origin, not FastAPI's - broken whenever the two run on different
// origins (the default dev/prod topology, per CORS_ALLOWED_ORIGINS existing
// specifically to support that split); (2) even with the right origin, this
// endpoint requires a Bearer token (api/auth.py's require_auth reads only
// the Authorization header, never a cookie) - a browser-native navigation
// can't attach one. So: fetch with the same auth header every other call
// uses, then open the resulting bytes as a blob URL.
export async function openAttachment(attachmentRef: string, workItemId: number): Promise<void> {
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
  // attachment bytes anyway and quietly dropping them on the floor (the
  // old behavior: `if (tab) { tab.location.href = ... }`, then a plain
  // `return`) reports success to the caller with nothing having happened -
  // the dispatcher sees "Opening..." finish and has no idea the attachment
  // never opened. Fail loudly instead, before spending a network request
  // on bytes that can never be shown.
  if (!tab) {
    throw new PopupBlockedError();
  }

  const generation = sessionGeneration;
  const token = getToken();
  const headers: Record<string, string> = {};
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }

  // Every failure path below (network error, non-2xx response, a body
  // read that fails mid-stream, or the final navigation itself throwing -
  // e.g. the user manually closed the blank tab before the fetch
  // resolved) must close the temporary tab rather than leaving an
  // orphaned about:blank window behind, and must never leave a created
  // object URL un-revoked.
  let blobUrl: string | null = null;
  try {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/attachments/${encodeURIComponent(attachmentRef)}/content?work_item_id=${workItemId}`,
      { headers },
    );

    assertRequestSession(generation, token);
    if (!response.ok) {
      const error = await parseErrorBody(response);
      assertRequestSession(generation, token);
      if (response.status === 401) onUnauthorized?.();
      throw error;
    }

    // Security: attachment bytes are customer-supplied (email
    // attachments), not trusted content. A blob: URL created on this
    // page's origin renders with that origin's privileges - an HTML or
    // SVG attachment (even one mislabeled as a PDF) could execute script
    // with access to this page's sessionStorage, including the Bearer
    // token. Only a narrow allowlist of genuinely inert-to-render types is
    // passed through as-is; everything else is forced to a type no
    // browser will execute, so it downloads instead of rendering. This is
    // enforced on the blob the browser acts on, independent of whatever
    // Content-Type the server reports.
    const RENDERABLE_TYPES = new Set(["application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp", "text/plain"]);
    const reportedType = (response.headers.get("content-type") ?? "").split(";")[0].trim().toLowerCase();
    const safeType = RENDERABLE_TYPES.has(reportedType) ? reportedType : "application/octet-stream";

    const rawBlob = await response.blob();
    const blob = safeType === rawBlob.type ? rawBlob : new Blob([await rawBlob.arrayBuffer()], { type: safeType });
    assertRequestSession(generation, token);
    blobUrl = URL.createObjectURL(blob);
    tab.location.href = blobUrl;
  } catch (error) {
    tab.close();
    if (blobUrl) {
      URL.revokeObjectURL(blobUrl);
    }
    throw error;
  }

  // Reaching here means the try block above completed without throwing,
  // so blobUrl was always assigned - this guard only satisfies the
  // compiler's string|null narrowing, it is never expected to trigger.
  if (!blobUrl) return;

  // Revoke once the tab has had time to load the blob - revoking
  // immediately can race the tab's own fetch of the object URL.
  const urlToRevoke = blobUrl;
  setTimeout(() => URL.revokeObjectURL(urlToRevoke), 30_000);
}
