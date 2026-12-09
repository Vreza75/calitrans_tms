"""Explicit, authoritative customer confirmation for email work items (EI-1A).

A sender-derived (weak) or absent customer never authorizes a load mutation,
and neither does approved_fields["Customer"] or any client-supplied flag.
The only way to authorize one is for an actor with WORK_ITEM_MANAGE to call
confirm_work_item_customer, which records the confirmation server-side,
bound to a fingerprint of the evidence it was made against. The mutation
guard (application.work_items.email_matching) reads that record under the
intake row lock and rejects it as stale if the evidence has since changed.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import column, select, table

from application.auth.models import AuthenticatedActor
from application.auth.permissions import Permission, require_permission
from application.exceptions import ConflictError, NotFoundError, ValidationError
from application.work_items.email_matching import (
    EMAIL_INTAKE_SOURCES,
    evidence_fingerprint,
    customer_key,
    review_reason,
)
from db_client import transaction
from repositories import customer_confirmation_repo
from services.load_matching_service import email_customer_evidence
from utils.text_helpers import safe_str


MAX_CUSTOMER_LENGTH = 200


@dataclass(frozen=True)
class CustomerConfirmation:
    ok: bool
    work_item_id: int
    customer: str
    evidence_status: str
    confirmation_id: int


def confirm_work_item_customer(
    work_item_id: int, customer: str, *, actor: AuthenticatedActor,
) -> CustomerConfirmation:
    require_permission(actor, Permission.WORK_ITEM_MANAGE)
    customer = " ".join(safe_str(customer).split())
    if not customer:
        raise ValidationError("A customer is required to confirm.")
    if len(customer) > MAX_CUSTOMER_LENGTH:
        raise ValidationError(f"Customer must be at most {MAX_CUSTOMER_LENGTH} characters.")

    intake = table("order_intake", column("id"), column("source"), column("source_subject"),
                   column("raw_text"), column("parsed_data"))
    with transaction() as conn:
        row = conn.execute(
            select(intake.c.id, intake.c.source, intake.c.source_subject, intake.c.raw_text, intake.c.parsed_data)
            .where(intake.c.id == int(work_item_id)).with_for_update()
        ).mappings().first()
        if row is None:
            raise NotFoundError(f"Work item {work_item_id} not found.")
        if row["source"] not in EMAIL_INTAKE_SOURCES:
            raise ValidationError("Customer confirmation applies to email work items only.")

        evidence = email_customer_evidence(
            dict(row["parsed_data"] or {}), row["source_subject"] or "", row["raw_text"] or "",
        )
        normalized = customer_key(customer)
        if evidence.status == "conflicting":
            raise ConflictError(review_reason("conflicting_customer"))
        if evidence.status == "verified" and normalized != customer_key(evidence.customer):
            raise ConflictError(review_reason("customer_evidence_mismatch"))

        matches = customer_confirmation_repo.find_customer_matches(conn, customer)
        if len(matches) != 1:
            reason = "customer_not_found" if not matches else "customer_ambiguous"
            raise ConflictError(review_reason(reason))
        record = matches[0]
        customer = record["company_name"]

        confirmation_id = customer_confirmation_repo.insert_confirmation(
            conn, intake_id=int(work_item_id), actor=actor.actor, role=str(actor.role.value),
            customer=customer, normalized_customer=normalized, customer_id=record["id"],
            evidence_fingerprint=evidence_fingerprint(row, evidence),
            evidence_status=evidence.status, claims=list(evidence.claims),
        )
    return CustomerConfirmation(True, int(work_item_id), customer, evidence.status, confirmation_id)
