"use client";

import { useEffect, useState } from "react";

import { customerReasonMessage, reasonFromError } from "@/components/inbox/customerAuthority";
import { ApiError } from "@/lib/api/client";
import type { EntityId } from "@/lib/api/identifiers";
import type { ConfirmationCandidate, CustomerConfirmationState } from "@/lib/api/types";
import { useConfirmCustomer, useCustomerConfirmation } from "@/lib/api/useInbox";

// EI-1A-WEB-01: explicit customer confirmation for an email work item.
// Shows the server's customer authority and lets an authorized operator
// confirm one of the customer-master records the server offers. Customer
// and work-item ids stay exact decimal strings (EntityId); nothing here
// decides eligibility - confirm-customer re-decides under lock.

const SEARCH_DELAY_MS = 300;

// What the operator chose, bound to the state that was on screen when they
// chose it. Confirm sends exactly this - never a later refreshed revision or
// fingerprint - so the server refuses the choice if anything changed since.
type Selection = {
  customerId: EntityId;
  customer: string;
  revision: string;
  fingerprint: string;
};

function confirmErrorMessage(error: unknown): string {
  const reason = customerReasonMessage(reasonFromError(error));
  if (reason) return reason;
  if (error instanceof ApiError) {
    if (error.status === 403) return "Your account is not currently authorized to confirm customers.";
    if (error.status === 404) return "This work item is no longer available.";
    if (error.status === 409) return "The customer evidence changed. The list has been refreshed.";
    if (error.status === 422 || error.status === 400) return error.message;
  }
  return "Unable to confirm the customer. Try again.";
}

function describeEvidence(state: CustomerConfirmationState): string {
  if (state.reason === "customer_provenance_unverified")
    return "This email names a customer, but its original spelling was not kept, so it is not verified.";
  if (state.evidence_status === "weak" && state.evidence_customer)
    return `The sender suggests “${state.evidence_customer}”, but nothing in the email verifies it.`;
  if (state.evidence_status === "none") return "This email does not name a customer.";
  return "The customer is not verified by this email.";
}

function formatWhen(value: string | null | undefined): string {
  return value ? new Date(value).toLocaleString() : "";
}

export function CustomerConfirmationPanel({ workItemId }: { workItemId: EntityId }) {
  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const [selection, setSelection] = useState<Selection | null>(null);
  const [changing, setChanging] = useState(false);
  const [confirmedId, setConfirmedId] = useState<EntityId | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => setSearch(searchInput), SEARCH_DELAY_MS);
    return () => clearTimeout(timer);
  }, [searchInput]);

  const { data: state, isLoading, isError, refetch, isFetching } = useCustomerConfirmation(workItemId, search);
  const confirm = useConfirmCustomer(workItemId);

  if (isLoading) return <section aria-label="Customer confirmation" className="inbox-customer"><p role="status">Checking customer...</p></section>;
  if (isError || !state)
    return (
      <section aria-label="Customer confirmation" className="inbox-customer">
        <h3>Customer</h3>
        <p role="alert" className="field-error">Unable to check the customer for this work item.</p>
        <button type="button" onClick={() => refetch()}>Retry</button>
      </section>
    );
  if (!state.applicable) return null;

  const selectedId = selection?.customerId ?? null;
  const selectionOutdated =
    selection !== null &&
    (selection.revision !== state.confirmation_revision || selection.fingerprint !== state.evidence_fingerprint);

  function choose(candidate: ConfirmationCandidate) {
    if (!state) return;
    setSelection({
      customerId: candidate.customer_id,
      customer: candidate.company_name,
      revision: state.confirmation_revision,
      fingerprint: state.evidence_fingerprint,
    });
  }
  const showPicker = state.can_confirm && (state.state !== "confirmed" || changing);
  const confirmedOther =
    confirmedId !== null && state.state === "confirmed" && state.authorized_customer_id !== confirmedId;

  function handleConfirm() {
    if (!selection) return;
    const target = selection.customerId;
    // The exact record and the exact state presented when it was chosen: the
    // server refuses the confirmation if either changed since.
    confirm.mutate(
      {
        customer: selection.customer,
        customer_id: selection.customerId,
        expected_revision: selection.revision,
        expected_evidence_fingerprint: selection.fingerprint,
      },
      {
        onSuccess: () => {
          setConfirmedId(target);
          setSelection(null);
          setChanging(false);
          setSearchInput("");
          setSearch("");
        },
        // A refused choice is spent: clear it so the operator can choose again
        // (the same customer included) from the refreshed state. The refusal
        // stays visible through confirm.error until the next attempt.
        onError: () => setSelection(null),
      },
    );
  }

  return (
    <section aria-label="Customer confirmation" className="inbox-customer">
      <h3>Customer</h3>

      {state.state === "verified" && (
        <p className="inbox-customer__status">
          <span className="status-badge status-badge--ok">Verified from email</span>{" "}
          <strong>{state.authorized_customer}</strong>
          {state.authorized_customer_id && <span className="inbox-customer__id"> #{state.authorized_customer_id}</span>}
        </p>
      )}

      {state.state === "confirmed" && (
        <p className="inbox-customer__status">
          <span className="status-badge status-badge--ok">Confirmed</span> <strong>{state.authorized_customer}</strong>
          {state.authorized_customer_id && <span className="inbox-customer__id"> #{state.authorized_customer_id}</span>}
          {state.latest_confirmation && (
            <span className="inbox-customer__meta">
              {" "}by {state.latest_confirmation.actor} · {formatWhen(state.latest_confirmation.confirmed_at)}
            </span>
          )}
        </p>
      )}

      {state.state === "needs_confirmation" && (
        <p className="inbox-customer__status">
          <span className="status-badge status-badge--warn">Needs confirmation</span> {describeEvidence(state)}
        </p>
      )}

      {state.state === "stale" && (
        <p className="inbox-customer__status">
          <span className="status-badge status-badge--warn">Confirmation out of date</span>{" "}
          The email changed after{" "}
          <strong>{state.latest_confirmation?.customer || "the customer"}</strong> was confirmed
          {state.latest_confirmation?.actor ? ` by ${state.latest_confirmation.actor}` : ""}. Confirm the customer again.
        </p>
      )}

      {state.state === "blocked" && (
        <div role="alert" className="inbox-customer__status">
          <p>
            <span className="status-badge status-badge--error">Cannot confirm</span>{" "}
            {customerReasonMessage(state.reason) ?? "The customer cannot be confirmed for this email."}
          </p>
          {state.reason === "lookup_unavailable" && (
            <button type="button" onClick={() => refetch()} disabled={isFetching}>
              {isFetching ? "Checking..." : "Retry"}
            </button>
          )}
        </div>
      )}

      {confirm.isSuccess && !confirmedOther && state.state === "confirmed" && (
        <p role="status" className="inline-status">Customer confirmed: {state.authorized_customer}.</p>
      )}
      {confirmedOther && (
        <p role="alert" className="field-error">
          The confirmed customer is not the one you selected. Check the customer before acting.
        </p>
      )}

      {/* Outside the picker: a refusal re-reads the state, which may close the
          picker (e.g. someone else confirmed); the reason must stay visible. */}
      {confirm.isError && (
        <p role="alert" className="field-error">{confirmErrorMessage(confirm.error)}</p>
      )}

      {!state.can_confirm && (state.state === "needs_confirmation" || state.state === "stale") && (
        <p className="inline-status">Your role cannot confirm customers. Ask a dispatcher or manager.</p>
      )}

      {state.state === "confirmed" && state.can_confirm && !changing && (
        <button type="button" className="button-secondary" onClick={() => setChanging(true)}>
          Change customer
        </button>
      )}

      {showPicker && (
        <div className="inbox-customer__picker">
          <label htmlFor={`customer-search-${workItemId}`}>Find a customer</label>
          <input
            id={`customer-search-${workItemId}`}
            type="search"
            value={searchInput}
            maxLength={200}
            placeholder="Type to filter"
            onChange={(event) => setSearchInput(event.target.value)}
          />
          {state.candidates.length === 0 ? (
            <p className="inbox-detail__empty">
              {search ? "No eligible customer matches that search." : "No customer record is eligible for this email."}
            </p>
          ) : (
            <fieldset className="inbox-customer__candidates">
              <legend>Select the correct customer</legend>
              {state.candidates.map((candidate) => (
                <label
                  key={candidate.customer_id}
                  className={`inbox-customer__candidate${candidate.selectable ? "" : " inbox-customer__candidate--disabled"}`}
                >
                  <input
                    type="radio"
                    name={`customer-${workItemId}`}
                    value={candidate.customer_id}
                    checked={selectedId === candidate.customer_id}
                    disabled={!candidate.selectable || confirm.isPending}
                    onChange={() => choose(candidate)}
                    // Re-choosing an already-checked customer (after the item
                    // changed) recaptures the current revision and evidence.
                    onClick={() => choose(candidate)}
                  />
                  <span className="inbox-customer__candidate-name">{candidate.company_name}</span>
                  {candidate.suggested && <span className="status-badge">Suggested</span>}
                  <span className="inbox-customer__id">#{candidate.customer_id}</span>
                  {!candidate.selectable && (
                    <span className="inbox-customer__note">Name matches another customer record</span>
                  )}
                </label>
              ))}
            </fieldset>
          )}
          {state.candidates_truncated && (
            <p className="inline-status">Showing the first {state.candidates.length} customers. Type to narrow the list.</p>
          )}
          {selectionOutdated && (
            <p role="status" className="inline-status">
              This item changed after you chose {selection?.customer}. Confirming that choice will be refused; review
              the customer above and choose again.
            </p>
          )}
          <div className="inbox-customer__buttons">
            <button type="button" disabled={!selection || confirm.isPending} onClick={handleConfirm}>
              {confirm.isPending ? "Confirming..." : selection ? `Confirm ${selection.customer}` : "Confirm customer"}
            </button>
            {changing && (
              <button type="button" className="button-secondary" onClick={() => { setChanging(false); setSelection(null); }}>
                Cancel
              </button>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
