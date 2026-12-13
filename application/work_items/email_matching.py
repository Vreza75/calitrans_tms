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
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import column, select, table

from application.auth.models import Role
from application.auth.permissions import ROLE_PERMISSIONS, Permission
from application.exceptions import ConflictError, NotFoundError
from repositories import customer_confirmation_repo
from services.load_matching_service import (
    VERIFIED_CUSTOMER_METHODS,
    TRUSTED_EMAIL_PROVENANCE,
    CustomerEvidence,
    customer_identity_key,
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
    """Bind a confirmation to the exact intake and evidence it was made against."""
    blob = json.dumps({
        "intake_id": int(row["id"]),
        "subject": row["source_subject"] or "",
        "raw_text": row["raw_text"] or "",
        "status": evidence.status,
        "claims": list(evidence.claims),
        "labels": [list(label) for label in evidence.verified_labels],
        "provenance": evidence.provenance,
    }, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def customer_key(value: Any) -> str:
    """The single Python customer identity key (see customer_identity_key)."""
    return customer_identity_key(value)


@dataclass(frozen=True)
class CustomerAuthority:
    """The shared authoritative customer resolution for an email intake.

    customer is the authoritative name that may authorize a mutation, or
    None; basis is "verified_label", "server_confirmation", or the reason
    nothing authorizes ("conflicting_customer", "customer_unconfirmed",
    "customer_confirmation_stale").
    """
    customer: str | None
    basis: str
    evidence: CustomerEvidence
    customer_id: int | None = None  # customer-master ID when confirmed


def authority_matches(conn, authority: CustomerAuthority, name: Any) -> bool:
    """Whether ``name`` denotes the authorizing customer. A confirmed
    customer is a customer-master record, so the comparison runs in
    PostgreSQL against that record's ID; a verified label is compared with
    the single Python identity key."""
    if authority.customer is None:
        return False
    if authority.customer_id is not None:
        return customer_confirmation_repo.customer_matches_record(conn, authority.customer_id, safe_str(name))
    return customer_confirmation_repo.same_customer_identity(conn, authority.customer, safe_str(name))


@dataclass(frozen=True)
class LabelIdentity:
    """The single customer identity named by an email's explicit labels.

    status: "none" (no verified label), "resolved" (customer_id and its
    canonical name), "unmastered" (a label naming no customer-master record;
    name is the normalized spelling), "conflicting", "ambiguous",
    "unavailable" (the customer-master lookup failed; callers fail closed)
    or "unverifiable" (historical normalized-only labels that more than one
    master record could have produced; candidate_ids lists them).
    """
    status: str
    customer_id: int | None = None
    name: str | None = None
    candidate_ids: tuple[int, ...] = ()


def resolve_label_identity(conn, evidence: CustomerEvidence) -> LabelIdentity:
    """Resolve verified customer labels to customer-master identity in
    PostgreSQL, preferring the email's raw spelling.

    For each label: the raw spelling (original characters, captured at
    ingestion) decides when it names a master record; the normalized
    spelling is used only when the raw spelling names none, so normalization
    can never move a label onto a different master record. A label naming no
    record is identified by the PostgreSQL identity key of its normalized
    spelling. Two or more distinct identities conflict; any ambiguous match
    is rejected.
    """
    if evidence.status == "conflicting":
        return LabelIdentity("conflicting")
    if evidence.status not in {"verified", "weak"} or not evidence.verified_labels:
        return LabelIdentity("none")
    # Provenance is decided per evidence source. Document labels are
    # trustworthy when their attachment's spelling is established (saved
    # under the current contract, or revalidated against its persisted
    # source text; see attachment_customer_candidates). Email labels are
    # trustworthy only when their original spelling is established
    # (TRUSTED_EMAIL_PROVENANCE); a historical normalized-only record, a
    # marker written under an older provenance contract, or a lost raw
    # spelling is never identity evidence on its own.
    email_trusted = evidence.provenance in TRUSTED_EMAIL_PROVENANCE
    trusted = (*evidence.document_labels, *(evidence.email_labels if email_trusted else ()))
    unreliable = (*(() if email_trusted else evidence.email_labels), *evidence.unverified_document_labels)
    try:
        if trusted:
            resolved = _resolve_labels(conn, trusted)
            if resolved.status != "resolved" or not unreliable:
                return resolved
            # An unreliable email label can neither override nor discard
            # the trusted identity, but it must be able to denote it.
            if resolved.customer_id not in _collision_candidates(conn, unreliable):
                return LabelIdentity("conflicting")
            return resolved
        if unreliable:
            # Never an identity, however many customer-master records match
            # today: renames, additions and deletions must not promote it.
            # It limits confirmation to the records it could be now
            # (re-checked at every command, see confirmation_ineligibility).
            return LabelIdentity("unverifiable", candidate_ids=_collision_candidates(conn, unreliable))
        return LabelIdentity("none")
    except Exception:
        # Same fail-closed rule as the exact-identifier lookup: an outage is
        # never read as "no master record".
        return LabelIdentity("unavailable")


def confirmation_ineligibility(label: LabelIdentity, customer_id: int) -> str | None:
    """Why customer-master record ``customer_id`` may not be the confirmed
    customer for evidence that resolved to ``label``, or None if it may.
    Shared by confirm_work_item_customer (when recording) and
    resolve_customer_authority (at every business command, against the
    current customer master), so a confirmation that was valid when made
    stops authorizing once its customer is no longer eligible."""
    if label.status == "conflicting":
        return "conflicting_customer"
    if label.status == "ambiguous":
        return "customer_ambiguous"
    if label.status == "unavailable":
        return "lookup_unavailable"
    # An explicit trustworthy label already names an identity: the
    # confirmation must be that same customer-master record.
    if label.status in {"resolved", "unmastered"} and label.customer_id != int(customer_id):
        return "customer_evidence_mismatch"
    # Unverified labels: only a record they could denote now.
    if label.status == "unverifiable" and int(customer_id) not in label.candidate_ids:
        return "customer_evidence_mismatch"
    return None


def _collision_candidates(conn, labels) -> tuple[int, ...]:
    """Every customer-master record any of ``labels`` could be, given that
    only its normalized spelling is trustworthy."""
    ids: set[int] = set()
    for raw, normalized in labels:
        ids.update(customer_confirmation_repo.normalization_collision_ids(conn, normalized or raw))
    return tuple(sorted(ids))


def _resolve_labels(conn, labels) -> LabelIdentity:
    identities: dict[tuple, LabelIdentity] = {}
    for raw, normalized in labels:
        status, customer_id = customer_confirmation_repo.resolve_customer_id(conn, raw)
        if status == "unresolved" and normalized and normalized != raw:
            status, customer_id = customer_confirmation_repo.resolve_customer_id(conn, normalized)
        if status == "ambiguous":
            return LabelIdentity("ambiguous")
        if status == "resolved":
            record = customer_confirmation_repo.get_customer(conn, customer_id)
            identities.setdefault(("id", customer_id),
                                  LabelIdentity("resolved", customer_id, record["company_name"]))
        else:
            key = customer_confirmation_repo.identity_key(conn, normalized or raw)
            identities.setdefault(("key", key), LabelIdentity("unmastered", None, normalized or raw))
    if len(identities) > 1:
        return LabelIdentity("conflicting")
    return next(iter(identities.values()))


def labels_conflict(conn, evidence: CustomerEvidence) -> bool:
    """Contradictory explicit customer labels, decided by customer-master
    identity in PostgreSQL (the Python evidence key can merge distinct
    identities, e.g. NBSP vs space)."""
    return resolve_label_identity(conn, evidence).status == "conflicting"


def require_load_ownership(conn, authority: CustomerAuthority, load_id: int, *, lock: bool = True) -> None:
    """The target load must belong to the authorizing customer.

    Loads store only a customer name, so its owner is resolved uniquely
    against the customer master in PostgreSQL and compared by ID with a
    confirmed customer's master ID (or with a verified label's unique master
    record). A label with no master record is compared by the PostgreSQL
    identity key. Ambiguous or unresolved ownership is rejected.
    """
    try:
        status, owner_id, stored = customer_confirmation_repo.load_customer_ownership(conn, load_id, lock=lock)
        expected = authority.customer_id
        label_status = "resolved"
        if expected is None:
            label_status, expected = customer_confirmation_repo.resolve_customer_id(conn, authority.customer)
        same_unmastered = (
            label_status == "unresolved" and status != "resolved" and bool(stored.strip())
            and customer_confirmation_repo.same_customer_identity(conn, authority.customer, stored)
        )
    except Exception:
        # An ownership lookup that fails is an outage, never "not the owner"
        # or a generic command failure (fail closed, like every other lookup).
        raise ConflictError(review_reason("lookup_unavailable"))
    if label_status == "ambiguous":
        raise ConflictError(review_reason("customer_ambiguous"))
    if label_status == "unresolved":
        if same_unmastered:
            return
        raise ConflictError(review_reason("customer_mismatch"))
    if status == "ambiguous":
        raise ConflictError(review_reason("load_customer_ambiguous"))
    if status == "unresolved":
        raise ConflictError(review_reason("load_customer_unresolved"))
    if owner_id != expected:
        raise ConflictError(review_reason("customer_mismatch"))


def _confirmation_role_authorized(role: Any) -> bool:
    try:
        return Permission.WORK_ITEM_MANAGE in ROLE_PERMISSIONS.get(Role(safe_str(role)), frozenset())
    except ValueError:
        return False


def resolve_customer_authority(conn, row) -> CustomerAuthority:
    """Resolve the authorizing customer for a locked order_intake row
    (needs id, source_subject, raw_text, parsed_data). Call under the intake
    row lock so the confirmation read is consistent with the evidence."""
    evidence = email_customer_evidence(
        dict(row["parsed_data"] or {}), row["source_subject"] or "", row["raw_text"] or "",
    )
    label = resolve_label_identity(conn, evidence)
    if label.status == "conflicting":
        return CustomerAuthority(None, "conflicting_customer", evidence)
    if label.status == "ambiguous":
        return CustomerAuthority(None, "customer_ambiguous", evidence)
    if label.status == "unavailable":
        return CustomerAuthority(None, "lookup_unavailable", evidence)
    if label.status == "resolved":
        return CustomerAuthority(label.name, "verified_label", evidence, label.customer_id)
    if label.status == "unmastered":
        return CustomerAuthority(label.name, "verified_label", evidence)
    # none, weak or unverifiable (an email label whose original spelling is
    # not established): only a dispatcher confirmation can authorize.
    unconfirmed = "customer_provenance_unverified" if label.status == "unverifiable" else "customer_unconfirmed"
    if row.get("id") is None:  # being ingested: no confirmation can exist yet
        return CustomerAuthority(None, unconfirmed, evidence)
    try:
        confirmation = customer_confirmation_repo.latest_confirmation(conn, int(row["id"]))
    except Exception:
        return CustomerAuthority(None, "lookup_unavailable", evidence)
    if confirmation is None or not _confirmation_role_authorized(confirmation.get("role")):
        # Only confirm_work_item_customer writes these rows, and it requires
        # WORK_ITEM_MANAGE; a row whose recorded role lacks it is ignored.
        return CustomerAuthority(None, unconfirmed, evidence)
    if confirmation.get("evidence_fingerprint") != evidence_fingerprint(row, evidence):
        return CustomerAuthority(None, "customer_confirmation_stale", evidence)
    # The stable customer-master ID is the authority: resolve by ID only,
    # never by re-matching a stored name.
    try:
        customer_id = int(confirmation.get("customer_id"))
    except (TypeError, ValueError):
        return CustomerAuthority(None, "customer_unconfirmed", evidence)
    try:
        record = customer_confirmation_repo.get_customer(conn, customer_id)  # row locked FOR SHARE
    except Exception:
        return CustomerAuthority(None, "lookup_unavailable", evidence)
    if record is None or confirmation_ineligibility(label, int(record["id"])) is not None:
        # Deleted, or no longer a customer the evidence could denote (e.g.
        # renamed): the confirmation was valid once but no longer is.
        return CustomerAuthority(None, "customer_confirmation_stale", evidence)
    return CustomerAuthority(record["company_name"], "server_confirmation", evidence, int(record["id"]))


BLOCKING_AUTHORITY_BASES = frozenset({"conflicting_customer", "customer_ambiguous", "lookup_unavailable"})
_CONFIRMATION_BASES = frozenset({"customer_unconfirmed", "customer_provenance_unverified",
                                 "customer_confirmation_stale"})
_OWNERSHIP_REASONS = frozenset({"customer_mismatch", "load_customer_ambiguous", "load_customer_unresolved"})
_REASON = re.compile(r"requires review \((\w+)\)")


def email_load_action_state(conn, row, load_id: int | None = None) -> tuple[str, str]:
    """(state, reason) of an email load action for read paths (Inbox routing
    at ingestion and the detail API's capability hints). Never locks or
    writes.

    For a load, it runs the command guard's own decision
    (_email_load_decision, as link and update call it, with no caller
    fields) against the load's current customer and identifiers, so a load
    whose owner or booking has since changed is not offered. Without a load
    (the create path, whose identifiers come from the booking draft) only
    the customer authority is decided.

    state: "authorized" (the command would accept it now), "not_owner"
    (another customer's load), "not_matched" (the persisted identifiers no
    longer name exactly this load), "needs_confirmation" (only a dispatcher
    confirmation can authorize) or "blocked" (contradictory or ambiguous
    evidence, or a lookup outage). Commands still re-check under lock."""
    if load_id is None:
        authority = resolve_customer_authority(conn, row)
        if authority.basis in BLOCKING_AUTHORITY_BASES:
            return "blocked", authority.basis
        if authority.customer is None:
            return "needs_confirmation", authority.basis
        return "authorized", authority.basis
    try:
        _email_load_decision(conn, row, supplied={}, load_id=load_id, lock=False)
    except ConflictError as exc:
        match = _REASON.search(str(exc))
        reason = match.group(1) if match else "lookup_unavailable"
        if reason in BLOCKING_AUTHORITY_BASES:
            return "blocked", reason
        if reason in _CONFIRMATION_BASES:
            return "needs_confirmation", reason
        if reason in _OWNERSHIP_REASONS:
            return "not_owner", reason
        return "not_matched", reason
    return "authorized", "authorized"


def _supplied_customer_labels(supplied: dict[str, Any]) -> list[tuple[str, str]]:
    """Every customer the caller's fields claim, as (raw, normalized) pairs:
    the approved Customer value and each verified Customer candidate the
    fields carry (a document's own labels, with the raw spelling the
    extractor kept before normalizing)."""
    labels: list[tuple[str, str]] = []
    approved = safe_str(supplied.get("Customer")).strip()
    if approved:
        labels.append((approved, approved))
    candidates = supplied.get("_field_candidates")
    for c in candidates if isinstance(candidates, list) else []:
        if not (isinstance(c, dict) and c.get("field") == "Customer" and c.get("valid")):
            continue
        if c.get("source") == "quoted_history" or c.get("method") not in VERIFIED_CUSTOMER_METHODS:
            continue
        value = safe_str(c.get("value")).strip()
        if value:
            labels.append((safe_str(c.get("raw_value") or value).strip(), value))
    return list(dict.fromkeys(labels))


def require_supplied_customers_match(conn, authority: CustomerAuthority, supplied: dict[str, Any]) -> None:
    """Customer claims in the caller's fields (e.g. a document's) must name
    exactly the authorizing customer. They are resolved raw-first in
    PostgreSQL like email labels, so a document naming
    "Harbor<NBSP>Logistics" cannot pass as "Harbor Logistics" just because
    its normalized value reads that way. Supplied claims can only refuse,
    never authorize."""
    labels = _supplied_customer_labels(supplied)
    if not labels:
        return
    try:
        claimed = _resolve_labels(conn, labels)
    except Exception:
        raise ConflictError(review_reason("lookup_unavailable"))
    if claimed.status == "conflicting":
        raise ConflictError(review_reason("conflicting_customer"))
    if claimed.status == "ambiguous":
        raise ConflictError(review_reason("customer_ambiguous"))
    if claimed.status == "resolved" and authority.customer_id is not None:
        matches = claimed.customer_id == authority.customer_id
    else:
        matches = authority_matches(conn, authority, claimed.name)
    if not matches:
        raise ConflictError(review_reason("customer_mismatch"))


def require_email_load_match(
    conn,
    work_item_id: int,
    *,
    approved_fields: dict[str, Any] | None = None,
    load_id: int | None = None,
) -> str | None:
    """Re-evaluate persisted intake evidence before an email-originated write.

    Caller-supplied identifiers or customers cannot replace persisted
    evidence, authorize an unverified customer, or turn a different load
    into an eligible update target. Return the authorized email customer for
    persistence, or None for non-email intakes.
    """
    intake = table("order_intake", column("id"), column("source"), column("source_subject"),
                   column("raw_text"), column("parsed_data"))
    statement = select(intake.c.id, intake.c.source, intake.c.source_subject, intake.c.raw_text,
                       intake.c.parsed_data).where(intake.c.id == work_item_id).with_for_update()
    row = conn.execute(statement).mappings().first()
    if row is None:
        raise NotFoundError(f"Work item {work_item_id} not found.")
    if row["source"] not in EMAIL_INTAKE_SOURCES:
        return None
    lock_customer_master(conn)
    return _email_load_decision(conn, row, supplied=approved_fields or {}, load_id=load_id, lock=True)


def lock_customer_master(conn) -> None:
    """Verify the customer-master write guard, then hold the customer-master
    identity lock SHARED for this command's transaction (repositories.customer_confirmation_repo
    .lock_customer_master_shared): right after the intake row lock, before
    any load or customer row lock, so customer INSERT, rename, DELETE and
    TRUNCATE cannot change the decision before it commits. A write in
    flight is waited for (bounded); then the action fails as retryable
    customer_master_busy with zero writes."""
    try:
        # First the enforcement-integrity contract: the database guard that
        # makes customer writes respect this lock must be intact, and stays
        # so until commit (require_customer_master_guard).
        customer_confirmation_repo.require_customer_master_guard(conn)
        customer_confirmation_repo.lock_customer_master_shared(conn)
    except customer_confirmation_repo.CustomerMasterGuardUnavailable as exc:
        raise ConflictError(
            "Customer-master protection is unavailable; customer-authorized actions are refused "
            "(customer_master_guard_unavailable).") from exc
    except customer_confirmation_repo.CustomerMasterBusy as exc:
        raise ConflictError("Customer master is being changed; retry the action (customer_master_busy).") from exc
    except Exception as exc:
        raise ConflictError(review_reason("lookup_unavailable")) from exc


def _email_load_decision(conn, row, *, supplied: dict[str, Any], load_id: int | None, lock: bool) -> str:
    """The single email load-action decision, shared by the command guard
    (lock=True, under the intake row lock) and email_load_action_state
    (lock=False, read paths). Return the authorized customer or raise
    ConflictError(review_reason(...))."""
    parsed = dict(row["parsed_data"] or {})
    identifiers = {key: supplied[key] for key in ("Booking Number", "Reference Number", "Container Number") if key in supplied}
    tokens = {key.lower().replace(" ", "_"): value for key, value in identifiers.items()}
    subject, body = row["source_subject"] or "", row["raw_text"] or ""

    authority = resolve_customer_authority(conn, row)
    authorizing, basis = authority.customer, authority.basis
    if basis == "lookup_unavailable":
        raise ConflictError(review_reason(basis))
    result = resolve_load_match(tokens, parsed, subject, body, conn=conn, confirmed_customer=authorizing)

    if result.outcome in _IDENTITY_BLOCKERS:
        raise ConflictError(review_reason(result.outcome))
    if authorizing is None:
        raise ConflictError(review_reason(basis))
    require_supplied_customers_match(conn, authority, supplied)

    if load_id is not None:
        # Customer ownership of the target load is decided by customer-master
        # identity in PostgreSQL, never by the Python scoping key.
        require_load_ownership(conn, authority, load_id, lock=lock)
    if load_id is None and result.outcome == "no_match":
        return authorizing
    if load_id is not None and result.load_id == load_id:
        return authorizing
    raise ConflictError(review_reason(result.outcome))
