"""Server-side record of a dispatcher's explicit customer confirmation for an
email work item (EI-1A). Stored in the existing dispatcher_actions table;
application.work_items.customer_confirmation is the only writer of this
action type, so a row here is authoritative server state, never client input.
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

ACTION_TYPE = "work_item_customer_confirmed"
ACTION_STATUS = "Confirmed"


def find_customer_matches(conn, customer: str) -> list:
    """Find exact customer-master matches, ignoring case and whitespace."""
    return conn.execute(text("""
        select id, company_name from customers
        where upper(btrim(regexp_replace(company_name, '[[:space:]]+', ' ', 'g'))) = :name
        order by id
        limit 2
        for share
    """), {"name": " ".join(customer.split()).upper()}).mappings().all()


def insert_confirmation(
    conn, *, intake_id: int, actor: str, role: str, customer: str, normalized_customer: str,
    evidence_fingerprint: str, evidence_status: str, claims: list[dict[str, Any]], customer_id: int,
) -> int:
    metadata = {
        "customer_id": customer_id,
        "customer": customer,
        "normalized_customer": normalized_customer,
        "evidence_fingerprint": evidence_fingerprint,
        "evidence_status": evidence_status,
        "claims": claims,
        "role": role,
    }
    return conn.execute(text("""
        insert into dispatcher_actions (action_type, action_status, action_summary, intake_id, actor, metadata)
        values (:type, :status, :summary, :intake, :actor, cast(:metadata as jsonb))
        returning id
    """), {
        "type": ACTION_TYPE, "status": ACTION_STATUS, "intake": intake_id, "actor": actor,
        "summary": f"Customer confirmed: {customer}", "metadata": json.dumps(metadata, default=str),
    }).scalar_one()


def latest_confirmation(conn, intake_id: int) -> dict[str, Any] | None:
    row = conn.execute(text("""
        select id, actor, metadata, created_at from dispatcher_actions
        where intake_id = :intake and action_type = :type and action_status = :status
        order by id desc limit 1
    """), {"intake": intake_id, "type": ACTION_TYPE, "status": ACTION_STATUS}).mappings().first()
    if row is None:
        return None
    metadata = row["metadata"]
    if isinstance(metadata, str):
        metadata = json.loads(metadata)
    return {"id": row["id"], "actor": row["actor"], "created_at": row["created_at"], **(metadata or {})}
