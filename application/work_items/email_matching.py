"""Authoritative email evidence checks for work-item mutations."""
from __future__ import annotations

from typing import Any

from sqlalchemy import column, select, table

from application.exceptions import ConflictError, NotFoundError
from services.load_matching_service import email_customer_evidence, resolve_load_match
from utils.text_helpers import safe_str

EMAIL_INTAKE_SOURCES = frozenset({
    "operations_email", "operations_email_sent", "email_body", "email_combined",
})


def require_email_load_match(
    conn,
    work_item_id: int,
    *,
    approved_fields: dict[str, Any] | None = None,
    load_id: int | None = None,
) -> None:
    """Re-evaluate persisted intake evidence before an email-originated write.

    Caller-supplied identifiers cannot replace persisted evidence or turn a
    different load into an eligible update target.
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
    customer, verified = email_customer_evidence(parsed, row["source_subject"] or "", row["raw_text"] or "")
    approved_customer = safe_str(supplied.get("Customer")).strip()
    confirmed_customer = None
    if supplied and approved_customer:
        if verified or not customer:
            # Explicitly labeled (or absent) email evidence must agree with
            # the approved customer.
            if customer.casefold() != approved_customer.casefold():
                raise ConflictError("Email customer evidence does not match the approved customer.")
        else:
            # Weak sender-derived evidence yields to the dispatcher-approved
            # customer, which then scopes the lookup like verified evidence.
            confirmed_customer = approved_customer

    result = resolve_load_match(
        tokens, parsed, row["source_subject"] or "", row["raw_text"] or "", conn=conn,
        confirmed_customer=confirmed_customer,
    )
    if load_id is None and result.outcome == "no_match":
        return
    if load_id is not None and result.load_id == load_id:
        return
    raise ConflictError(f"Email load action requires review ({result.outcome}).")
