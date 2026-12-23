"use client";

import { useConflictNotice } from "@/lib/state/conflictNotices";

// LC-01B.2: the explanation of a refused, stale request (409). Lives in the
// per-record conflict store, not in the mutation that failed, so it survives
// the refresh the conflict triggers, a remount and a page reload.
export function ConflictNotice({ noticeKey }: { noticeKey: string }) {
  const { message, clear } = useConflictNotice(noticeKey);
  if (!message) return null;
  return (
    <div role="alert" className="field-error conflict-notice" data-testid="conflict-notice">
      <p>{message}</p>
      <p>The record has been refreshed - review the current values before trying again.</p>
      <button type="button" onClick={clear}>
        Dismiss
      </button>
    </div>
  );
}

/** True when an API error is a refused, stale request: a 409 the server
 *  marks `details.reason = "stale_version"` (api/errors.py). Other 409s - an
 *  invalid transition, a customer-authority or ambiguity refusal - keep their
 *  own explanations and never wait for a refresh. */
export function isStaleConflict(error: unknown): error is { status: number; message: string } {
  if (typeof error !== "object" || error === null) return false;
  const { status, details } = error as { status?: unknown; details?: { reason?: unknown } };
  return status === 409 && details?.reason === "stale_version";
}
