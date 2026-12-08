"""Authoritative email evidence checks for work-item mutations.

Routing confidence and mutation authorization are separate. Classification
may route a weak (sender-derived) customer to a corroborated existing load
for review, but a load mutation is authorized only by a customer that is

* verified: exactly one distinct explicit customer/document label in the
  email evidence, or
* confirmed: a current server-side record written by
  application.work_items.customer_confirmation for this intake and this
  exact evidence (stale records are rejected).

approved_fields["Customer"] can only contradict that customer, never supply
it, so an echoed parser value or a client flag authorizes nothing.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import column, select, table

from application.exceptions import ConflictError, NotFoundError
from repositories import customer_confirmation_repo
from services.load_matching_service import (
    CustomerEvidence,
    email_customer_evidence,
    resolve_load_match,
)
from utils.text_helpers import safe_str

EMAIL_INTAKE_SOURCES = frozenset({
    "operations_email", "operations_email_sent", "email_body", "email_combined",
})

# Load-identity outcomes reported before customer authorization.
_IDENTITY_BLOCKERS = frozenset({
    "conflicting_identifiers", "lookup_unavailable", "insufficient_evidence", "ambiguous",
})


def review_reason(reason: str) -> str:
    return f"Email load action requires review ({reason})."


def evidence_fingerprint(row, evidence: CustomerEvidence) -> str:
    """Bind a confirmation to the exact evidence it was made against."""
    blob = json.dumps({
        "subject": row["source_subject"] or "",
        "raw_text": row["raw_text"] or "",
        "status": evidence.status,
        "claims": list(evidence.claims),
    }, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def _authorizing_customer(conn, work_item_id: int, row, evidence: CustomerEvidence) -> tuple[str | None, str]:
    """(normalized customer, basis); customer is None when nothing authorizes."""
    if evidence.status == "verified":
        return evidence.customer, "verified_label"
    if evidence.status == "conflicting":
        return None, "conflicting_customer"
    confirmation = customer_confirmation_repo.latest_confirmation(conn, work_item_id)
    if confirmation is None:
        return None, "customer_unconfirmed"
    if confirmation.get("evidence_fingerprint") != evidence_fingerprint(row, evidence):
        return None, "customer_confirmation_stale"
    return safe_str(confirmation.get("normalized_customer")).strip().upper() or None, "server_confirmation"


def require_email_load_match(
    conn,
    work_item_id: int,
    *,
    approved_fields: dict[str, Any] | None = None,
    load_id: int | None = None,
) -> None:
    """Re-evaluate persisted intake evidence before an email-originated write.

    Caller-supplied identifiers or customers cannot replace persisted
    evidence, authorize an unverified customer, or turn a different load
    into an eligible update target.
    """
    intake = table("order_intake", column("id"), column("source"), column("source_subject"),
                   column("raw_text"), column("parsed_data"))
    statement = select(intake.c.source, intake.c.source_subject, intake.c.raw_text,
                       intake.c.parsed_data).where(intake.c.id == work_item_id).with_for_update()
    row = conn.execute(statement).mappings().first()
    if row is None:
        raise NotFoundError(f"Work item {work_item_id} not found.")
    if row["source"] not in EMAIL_INTAKE_SOURCES:
        return

    parsed = dict(row["parsed_data"] or {})
    supplied = approved_fields or {}
    identifiers = {key: supplied[key] for key in ("Booking Number", "Reference Number", "Container Number") if key in supplied}
    tokens = {key.lower().replace(" ", "_"): value for key, value in identifiers.items()}
    subject, body = row["source_subject"] or "", row["raw_text"] or ""

    evidence = email_customer_evidence(parsed, subject, body)
    authorizing, basis = _authorizing_customer(conn, work_item_id, row, evidence)
    result = resolve_load_match(tokens, parsed, subject, body, conn=conn, confirmed_customer=authorizing)

    if result.outcome in _IDENTITY_BLOCKERS:
        raise ConflictError(review_reason(result.outcome))
    if authorizing is None:
        raise ConflictError(review_reason(basis))
    approved_customer = safe_str(supplied.get("Customer")).strip()
    if approved_customer and approved_customer.upper() != authorizing:
        raise ConflictError(review_reason("customer_mismatch"))

    if load_id is None and result.outcome == "no_match":
        return
    if load_id is not None and result.load_id == load_id:
        return
    raise ConflictError(review_reason(result.outcome))
