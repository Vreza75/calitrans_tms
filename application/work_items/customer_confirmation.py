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
from application.auth.models import Role
from application.auth.permissions import ROLE_PERMISSIONS
from application.exceptions import AuthorizationError, ConflictError, NotFoundError, ValidationError
from application.work_items.email_matching import (
    EMAIL_INTAKE_SOURCES,
    evidence_fingerprint,
    resolve_label_identity,
    customer_key,
    review_reason,
)
from db_client import transaction
from repositories import customer_confirmation_repo, user_repo
from services.load_matching_service import email_customer_evidence
from utils.text_helpers import safe_str


MAX_CUSTOMER_LENGTH = 200


def _role_can_confirm(role) -> bool:
    try:
        return Permission.WORK_ITEM_MANAGE in ROLE_PERMISSIONS.get(Role(str(role)), frozenset())
    except ValueError:
        return False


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
    typed = safe_str(customer)  # passed raw to PostgreSQL, which alone decides identity
    if not typed.strip():
        raise ValidationError("A customer is required to confirm.")
    if len(" ".join(typed.split())) > MAX_CUSTOMER_LENGTH:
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

        # P2-02: the session's role is historical. Require the account's
        # current status and permission, read and share-locked here, before
        # recording a new authoritative confirmation.
        account = user_repo.lock_current_account(conn, actor.actor)
        if not account or not account["is_active"] or not _role_can_confirm(account["role"]):
            raise AuthorizationError("Your account is not currently authorized to confirm customers.")

        evidence = email_customer_evidence(
            dict(row["parsed_data"] or {}), row["source_subject"] or "", row["raw_text"] or "",
        )
        label = resolve_label_identity(conn, evidence)
        if label.status == "conflicting":
            raise ConflictError(review_reason("conflicting_customer"))
        if label.status in {"ambiguous", "unavailable"}:
            raise ConflictError(review_reason(
                "customer_ambiguous" if label.status == "ambiguous" else "lookup_unavailable"))

        # P2-01: customer-master identity is decided in PostgreSQL only; the
        # stable ID is the authority and its canonical name is persisted.
        matches = customer_confirmation_repo.find_customer_matches(conn, typed)
        if len(matches) != 1:
            raise ConflictError(review_reason("customer_not_found" if not matches else "customer_ambiguous"))
        record = matches[0]
        # An explicit label already names an identity: the confirmation must
        # be that same customer-master record (decided from the raw label).
        if label.status in {"resolved", "unmastered"} and label.customer_id != int(record["id"]):
            raise ConflictError(review_reason("customer_evidence_mismatch"))
        # A historical normalized-only label that several master records
        # could have produced: the dispatcher may confirm one of them only.
        if label.status == "unverifiable" and int(record["id"]) not in label.candidate_ids:
            raise ConflictError(review_reason("customer_evidence_mismatch"))
        customer = record["company_name"]
        normalized = customer_key(customer)

        confirmation_id = customer_confirmation_repo.insert_confirmation(
            conn, intake_id=int(work_item_id), actor=actor.actor, role=str(account["role"]),
            customer=customer, normalized_customer=normalized, customer_id=record["id"],
            evidence_fingerprint=evidence_fingerprint(row, evidence),
            evidence_status=evidence.status, claims=list(evidence.claims),
        )
    return CustomerConfirmation(True, int(work_item_id), customer, evidence.status, confirmation_id)
