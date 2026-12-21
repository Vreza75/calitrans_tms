// EI-1A-WEB-01: operator wording for the server's canonical customer-authority
// reasons (application/work_items/email_matching.py). Display only - every
// decision is the server's; this never infers eligibility.

import { ApiError } from "@/lib/api/client";

const REASON_MESSAGES: Record<string, string> = {
  customer_unconfirmed: "The customer is not confirmed. Confirm the correct customer first.",
  customer_provenance_unverified: "The customer label in this email could not be verified. Confirm the correct customer first.",
  customer_confirmation_stale: "The email changed after the customer was confirmed. Confirm the customer again.",
  conflicting_customer: "This email names more than one customer, so no customer can be confirmed or acted on.",
  customer_ambiguous: "The customer named matches more than one customer record. The customer master must be corrected first.",
  customer_not_found: "That customer is not in the customer list.",
  customer_evidence_mismatch: "That customer does not match the customer evidence in this email.",
  customer_mismatch: "This action names a different customer than the confirmed one.",
  lookup_unavailable: "Customer records are unavailable right now. Try again shortly.",
  customer_identity_changed: "That customer record changed while you were choosing. Review the list and choose again.",
  customer_confirmation_conflict: "The customer was confirmed by someone else while you were choosing. Review the current customer before changing it.",
  customer_evidence_changed: "The email changed while you were choosing. Review the customer evidence and choose again.",
  customer_master_busy: "Customer records are being changed. Try again in a moment.",
  customer_master_guard_unavailable: "Customer protection is unavailable, so customer actions are refused. Contact an administrator.",
};

const REASON_PATTERN = /\((\w+)\)\.?\s*$/;

/** The canonical reason carried in an API error message, if any. */
export function reasonFromError(error: unknown): string | null {
  if (!(error instanceof ApiError)) return null;
  return REASON_PATTERN.exec(error.message)?.[1] ?? null;
}

/** Operator wording for a customer-authority reason, or null when the reason
 *  is not about the customer. */
export function customerReasonMessage(reason: string | null | undefined): string | null {
  return reason ? REASON_MESSAGES[reason] ?? null : null;
}
