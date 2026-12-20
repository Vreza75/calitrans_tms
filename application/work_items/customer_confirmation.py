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
from datetime import datetime

from sqlalchemy import column, select, table

from application.auth.models import AuthenticatedActor
from application.auth.permissions import Permission, require_permission
from application.auth.models import Role
from application.auth.permissions import ROLE_PERMISSIONS
from application.exceptions import AuthorizationError, ConflictError, NotFoundError, ValidationError
from application.work_items.email_matching import (
    BLOCKING_AUTHORITY_BASES,
    EMAIL_INTAKE_SOURCES,
    confirmation_ineligibility,
    resolve_customer_authority,
    lock_customer_master,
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

        # Customer-master identity is frozen from here to commit: the
        # eligibility decided below is still true when the confirmation
        # commits (no INSERT, rename, DELETE or TRUNCATE in between).
        lock_customer_master(conn)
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
        ineligible = confirmation_ineligibility(label, int(record["id"]))
        if ineligible:
            raise ConflictError(review_reason(ineligible))
        customer = record["company_name"]
        normalized = customer_key(customer)

        confirmation_id = customer_confirmation_repo.insert_confirmation(
            conn, intake_id=int(work_item_id), actor=actor.actor, role=str(account["role"]),
            customer=customer, normalized_customer=normalized, customer_id=record["id"],
            evidence_fingerprint=evidence_fingerprint(row, evidence),
            evidence_status=evidence.status, claims=list(evidence.claims),
        )
    return CustomerConfirmation(True, int(work_item_id), customer, evidence.status, confirmation_id)


# --- Read path (EI-1A-WEB-01): what the Inbox shows before a confirmation ---

CANDIDATE_LIMIT = 200

# CustomerAuthority.basis -> the state an operator sees.
_STATE_BY_BASIS = {
    "verified_label": "verified",
    "server_confirmation": "confirmed",
    "customer_unconfirmed": "needs_confirmation",
    "customer_provenance_unverified": "needs_confirmation",
    "customer_confirmation_stale": "stale",
    **{basis: "blocked" for basis in BLOCKING_AUTHORITY_BASES},
}
_CONFIRMABLE_STATES = frozenset({"needs_confirmation", "stale", "confirmed"})


@dataclass(frozen=True)
class ConfirmationCandidate:
    customer_id: int
    company_name: str
    suggested: bool
    selectable: bool  # False: another record shares the name's identity key


@dataclass(frozen=True)
class RecordedConfirmation:
    confirmation_id: int
    customer_id: int | None
    customer: str
    actor: str
    confirmed_at: datetime | None
    current: bool  # it is what authorizes now (not stale)


@dataclass(frozen=True)
class CustomerConfirmationState:
    work_item_id: int
    applicable: bool
    state: str  # verified, confirmed, needs_confirmation, stale, blocked, not_applicable
    reason: str  # the canonical authority basis
    evidence_status: str  # none, weak, verified, conflicting
    evidence_customer: str  # display only; never authorizes
    authorized_customer_id: int | None
    authorized_customer: str | None
    latest_confirmation: RecordedConfirmation | None
    candidates: tuple[ConfirmationCandidate, ...]
    candidates_truncated: bool
    can_confirm: bool


def get_customer_confirmation_state(
    work_item_id: int, *, actor: AuthenticatedActor, search: str = "",
) -> CustomerConfirmationState:
    """Read-only projection of the EI-1A customer authority for one work item.

    Every decision comes from the command path's own functions:
    resolve_customer_authority (state and authorizing customer),
    resolve_label_identity (which records the evidence could denote) and
    confirmation_ineligibility (filters every candidate). No locks, no
    writes. confirm_work_item_customer re-decides all of it under lock, so
    this only tells the operator what the command will accept now."""
    intake = table("order_intake", column("id"), column("source"), column("source_subject"),
                   column("raw_text"), column("parsed_data"))
    can_manage = _role_can_confirm(getattr(actor.role, "value", actor.role))  # session role; the command rechecks the account
    with transaction() as conn:
        row = conn.execute(
            select(intake.c.id, intake.c.source, intake.c.source_subject, intake.c.raw_text, intake.c.parsed_data)
            .where(intake.c.id == int(work_item_id))
        ).mappings().first()
        if row is None:
            raise NotFoundError(f"Work item {work_item_id} not found.")
        if row["source"] not in EMAIL_INTAKE_SOURCES:
            return CustomerConfirmationState(int(work_item_id), False, "not_applicable", "not_email", "none", "",
                                             None, None, None, (), False, False)
        intake_row = {"id": int(row["id"]), "parsed_data": dict(row["parsed_data"] or {}),
                      "source_subject": row["source_subject"] or "", "raw_text": row["raw_text"] or ""}
        try:
            return _confirmation_state(conn, intake_row, can_manage=can_manage, search=search)
        except Exception:
            # Fail closed, as the other read paths do: an outage is never
            # shown as "nothing to confirm" or as a list to pick from.
            return CustomerConfirmationState(int(work_item_id), True, "blocked", "lookup_unavailable", "none", "",
                                             None, None, None, (), False, False)


def _confirmation_state(conn, row: dict, *, can_manage: bool, search: str) -> CustomerConfirmationState:
    authority = resolve_customer_authority(conn, row)
    evidence = authority.evidence
    state = _STATE_BY_BASIS.get(authority.basis, "blocked")

    latest = customer_confirmation_repo.latest_confirmation(conn, row["id"])
    recorded = None
    if latest is not None:
        try:
            recorded_customer_id = int(latest.get("customer_id"))
        except (TypeError, ValueError):
            recorded_customer_id = None
        recorded = RecordedConfirmation(
            int(latest["id"]), recorded_customer_id, safe_str(latest.get("customer")), safe_str(latest.get("actor")),
            latest.get("created_at"), authority.basis == "server_confirmation",
        )

    candidates: tuple[ConfirmationCandidate, ...] = ()
    truncated = False
    if state in _CONFIRMABLE_STATES:
        label = resolve_label_identity(conn, evidence)
        pool = list(label.candidate_ids) if label.status == "unverifiable" else None if label.status == "none" else []
        suggested_ids: set[int] = set(label.candidate_ids) if label.status == "unverifiable" else set()
        if label.status == "none" and evidence.customer:
            status, suggested_id = customer_confirmation_repo.resolve_customer_id(conn, evidence.customer)
            if status == "resolved":
                suggested_ids.add(int(suggested_id))
        rows = customer_confirmation_repo.list_confirmation_candidates(
            conn, ids=pool, search=search, limit=CANDIDATE_LIMIT)
        truncated = len(rows) > CANDIDATE_LIMIT
        rows = rows[:CANDIDATE_LIMIT]
        listed = {int(r["id"]) for r in rows}
        missing = sorted(i for i in suggested_ids if i not in listed)
        if missing and not safe_str(search).strip():
            rows = customer_confirmation_repo.list_confirmation_candidates(conn, ids=missing) + rows
        candidates = tuple(sorted(
            (ConfirmationCandidate(int(r["id"]), r["company_name"], int(r["id"]) in suggested_ids,
                                   bool(r["unique_name"]))
             for r in rows if confirmation_ineligibility(label, int(r["id"])) is None),
            key=lambda c: not c.suggested,
        ))

    return CustomerConfirmationState(
        work_item_id=row["id"], applicable=True, state=state, reason=authority.basis,
        evidence_status=evidence.status, evidence_customer=safe_str(evidence.customer),
        authorized_customer_id=authority.customer_id, authorized_customer=authority.customer,
        latest_confirmation=recorded, candidates=candidates, candidates_truncated=truncated,
        can_confirm=can_manage and state in _CONFIRMABLE_STATES,
    )
