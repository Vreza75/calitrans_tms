"""Server-side record of a dispatcher's explicit customer confirmation for an
email work item (EI-1A). Stored in the existing dispatcher_actions table;
application.work_items.customer_confirmation is the only writer of this
action type, so a row here is authoritative server state, never client input.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import unicodedata
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from utils.text_helpers import safe_str

ACTION_TYPE = "work_item_customer_confirmed"
ACTION_STATUS = "Confirmed"


def _identity_key_sql(expression: str) -> str:
    """Customer identity key computed in PostgreSQL: NFC normalization
    (canonical equivalence only), whitespace collapsed and trimmed,
    ASCII-only case folding. Mirrors services.load_matching_service.
    customer_identity_key, but customer-master identity is decided here,
    with both sides of every comparison normalized by the same engine."""
    return (
        "translate(btrim(regexp_replace(normalize(" + expression + ", NFC), '[[:space:]]+', ' ', 'g')), "
        "'abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ')"
    )


# Customer-master identity lock, shared with
# database/customer_master_lock_migration.sql (class, key).
CUSTOMER_MASTER_LOCK = (742101, 0)
# Bounded wait for the lock before a retryable failure.
CUSTOMER_MASTER_LOCK_WAIT_SECONDS = 5.0


class CustomerMasterBusy(RuntimeError):
    """The customer-master lock could not be taken within the bounded wait.
    Retryable: nothing was written."""


class CustomerMasterGuardUnavailable(RuntimeError):
    """The database guard that serializes customer-master writes is
    missing, disabled or altered: customer authority cannot be trusted to
    hold until commit, so no customer-authorized mutation may proceed."""


# The required guard, exactly as the migrations install it:
# customer_master_lock_migration.sql (trigger and function) and
# customer_master_guard_hardening_migration.sql (ENABLE ALWAYS).
GUARD_TRIGGER = "customers_master_write_guard"
GUARD_FUNCTION = "customer_master_write_guard"
# SHA-256 of the guard function body (pg_proc.prosrc). A unit test keeps it
# equal to the migration file's body.
GUARD_FUNCTION_SHA256 = "da57b1d5fabae76c30048a37de0d794ebb032aaac36c8d0c9dac5bbcc6f903d6"
# Statement-level (no ROW bit 1) BEFORE (2) INSERT (4) DELETE (8)
# UPDATE (16) TRUNCATE (32).
GUARD_TRIGGER_TYPE = 2 | 4 | 8 | 16 | 32


def customer_master_guard_drift(conn) -> str | None:
    """Why the customer-master write guard is not intact, or None. Read
    from the catalogs in the caller's transaction: the trigger must exist on
    customers, fire ALWAYS, be the BEFORE statement trigger for INSERT,
    UPDATE OF company_name, DELETE and TRUNCATE, and run the unmodified
    plpgsql guard function; and the runtime role must not be able to
    TRUNCATE customers."""
    row = conn.execute(text("""
        select t.tgenabled::text as enabled, t.tgtype::int as type, t.tgqual is null as unconditional,
               t.tgattr::text = (select attnum::text from pg_attribute
                                 where attrelid = 'customers'::regclass
                                   and attname = 'company_name') as columns_ok,
               p.proname as function, p.prosrc as source, l.lanname as language,
               p.prosecdef as security_definer, p.pronargs as arguments
        from pg_trigger t
        join pg_proc p on p.oid = t.tgfoid
        join pg_language l on l.oid = p.prolang
        where t.tgrelid = 'customers'::regclass and t.tgname = :trigger and not t.tgisinternal
    """), {"trigger": GUARD_TRIGGER}).mappings().first()
    if row is None:
        return "guard trigger missing"
    if row["enabled"] != "A":
        return f"guard trigger not enabled ALWAYS ({row['enabled']})"
    if row["type"] != GUARD_TRIGGER_TYPE or not row["unconditional"] or not row["columns_ok"]:
        return "guard trigger definition altered"
    if (row["function"] != GUARD_FUNCTION or row["language"] != "plpgsql" or row["security_definer"]
            or row["arguments"] != 0
            or hashlib.sha256((row["source"] or "").encode("utf-8")).hexdigest() != GUARD_FUNCTION_SHA256):
        return "guard function altered"
    # Least privilege (customer_master_guard_hardening_migration.sql): the
    # runtime role must not be able to TRUNCATE customers, inherited
    # privileges included. A superuser cannot be restricted by privileges;
    # the application must not connect as one (deployment requirement).
    if conn.execute(text("""
        select not r.rolsuper and has_table_privilege(current_user, 'customers', 'TRUNCATE')
        from pg_roles r where r.rolname = current_user
    """)).scalar():
        return "runtime role can TRUNCATE customers"
    return None


def require_customer_master_guard(conn, wait_seconds: float | None = None) -> None:
    """For an Inbox customer-authority decision, before it reads any
    customer-master record: lock customers in ROW EXCLUSIVE mode, then
    verify the guard (customer_master_guard_drift).

    ROW EXCLUSIVE is the weakest table lock that conflicts with every DDL
    able to remove the guard: disabling or enabling the trigger (SHARE ROW
    EXCLUSIVE), dropping the trigger or cascading a drop of its function
    (ACCESS EXCLUSIVE) and TRUNCATE (ACCESS EXCLUSIVE). It does not conflict with
    INSERT, UPDATE, DELETE or reads (themselves ROW EXCLUSIVE or weaker),
    nor with other decisions. Held to commit, the verified trigger cannot
    be dropped or disabled before this transaction ends. Waits for in-flight
    DDL (bounded), then raises CustomerMasterBusy; raises
    CustomerMasterGuardUnavailable on drift."""
    deadline = time.monotonic() + (CUSTOMER_MASTER_LOCK_WAIT_SECONDS if wait_seconds is None else wait_seconds)
    while True:
        try:
            with conn.begin_nested():
                conn.execute(text("lock table customers in row exclusive mode nowait"))
            break
        except DBAPIError as exc:
            if getattr(getattr(exc, "orig", None), "pgcode", None) != "55P03":
                raise
            if time.monotonic() >= deadline:
                raise CustomerMasterBusy("customer master is busy; retry") from exc
            time.sleep(0.05)
    drift = customer_master_guard_drift(conn)
    if drift:
        raise CustomerMasterGuardUnavailable(drift)


def _take_customer_master_lock(conn, function: str, wait_seconds: float | None) -> None:
    deadline = time.monotonic() + (CUSTOMER_MASTER_LOCK_WAIT_SECONDS if wait_seconds is None else wait_seconds)
    while True:
        if conn.execute(text(f"select {function}(:class, :key)"),
                        {"class": CUSTOMER_MASTER_LOCK[0], "key": CUSTOMER_MASTER_LOCK[1]}).scalar_one():
            return
        if time.monotonic() >= deadline:
            raise CustomerMasterBusy("customer master is busy; retry")
        time.sleep(0.05)


def lock_customer_master_shared(conn, wait_seconds: float | None = None) -> None:
    """For an Inbox customer-authority decision: hold the customer-master
    lock SHARED until the transaction ends. Take it right after the intake
    row lock and before any load or customer row lock. Decisions never
    block each other; customer-identity writes (INSERT, rename, DELETE,
    TRUNCATE) cannot run while it is held, and a write in flight is waited
    for (bounded) and then seen. Raises CustomerMasterBusy."""
    _take_customer_master_lock(conn, "pg_try_advisory_xact_lock_shared", wait_seconds)


def lock_customer_master_for_write(conn, wait_seconds: float | None = None) -> None:
    """For a customer-master writer: take the lock EXCLUSIVE as the first
    statement of its transaction, waiting (bounded) for in-flight Inbox
    decisions. Without it, the customers_master_write_guard trigger fails
    the write at once (SQLSTATE 55P03) while a decision holds the lock.
    Raises CustomerMasterBusy."""
    _take_customer_master_lock(conn, "pg_try_advisory_xact_lock", wait_seconds)


def find_customer_matches(conn, customer: str) -> list:
    """Customer-master records whose identity key equals the typed name's.
    Returns at most two rows so callers can reject ambiguity."""
    return conn.execute(text(f"""
        select id, company_name from customers
        where {_identity_key_sql('company_name')} = {_identity_key_sql('cast(:name as text)')}
        order by id
        limit 2
        for share
    """), {"name": customer}).mappings().all()


def list_confirmation_candidates(
    conn, *, ids: list[int] | None = None, search: str = "", limit: int = 200,
) -> list[dict[str, Any]]:
    """Customer-master records offered for explicit confirmation (EI-1A-WEB-01,
    read path, no locks): every record, or only ``ids``, filtered by a
    case-insensitive name substring, ordered by name. ``unique_name`` is
    False when another record shares the name's identity key (confirm by
    name would be refused as customer_ambiguous). Returns up to ``limit``+1
    rows so callers can report truncation. Eligibility itself is decided by
    application.work_items.email_matching.confirmation_ineligibility."""
    if ids is not None and not ids:
        return []
    key = _identity_key_sql("c.company_name")
    where, params = [], {"limit": int(limit) + 1}
    if ids is not None:
        where.append("c.id = any(cast(:ids as bigint[]))")
        params["ids"] = [int(i) for i in ids]
    term = " ".join(safe_str(search).split())
    if term:
        where.append("strpos(lower(c.company_name), lower(:term)) > 0")
        params["term"] = term[:200]
    rows = conn.execute(text(f"""
        select c.id, c.company_name,
               (select count(*) from customers o where {_identity_key_sql('o.company_name')} = {key}) = 1
                   as unique_name
        from customers c
        {"where " + " and ".join(where) if where else ""}
        order by lower(c.company_name), c.id
        limit :limit
    """), params).mappings().all()
    return [dict(row) for row in rows]


def get_customer(conn, customer_id: int):
    """The customer-master record (stable ID and canonical name), locked."""
    return conn.execute(text("""
        select id, company_name from customers where id = :id for share
    """), {"id": int(customer_id)}).mappings().first()


def customer_matches_record(conn, customer_id: int, name: str) -> bool:
    """Whether ``name`` denotes exactly this customer-master record, decided
    in PostgreSQL by the same identity key."""
    return conn.execute(text(f"""
        select exists (
            select 1 from customers
            where id = :id and {_identity_key_sql('company_name')} = {_identity_key_sql('cast(:name as text)')}
        )
    """), {"id": int(customer_id), "name": name}).scalar_one()


def resolve_customer_id(conn, name: str | None) -> tuple[str, int | None]:
    """Resolve a stored customer name to exactly one customer-master ID, in
    PostgreSQL: ("resolved", id), ("unresolved", None) or ("ambiguous", None)."""
    if not (name or "").strip():
        return "unresolved", None
    matches = find_customer_matches(conn, name)
    if not matches:
        return "unresolved", None
    if len(matches) > 1:
        return "ambiguous", None
    return "resolved", int(matches[0]["id"])


def load_customer_ownership(conn, load_id: int, *, lock: bool = True) -> tuple[str, int | None, str]:
    """(status, customer-master ID, stored name) for a load's customer.
    Loads store only a customer name, so ownership is resolved uniquely
    against the customer master.

    Only mutation guards call this, so the load row is locked FOR NO KEY
    UPDATE - the lock the following UPDATE needs. A FOR SHARE lock here let
    two concurrent commands on one load both hold it and then deadlock when
    each upgraded to write; now the second waits for the first to commit."""
    # lock=False only for read paths (routing and capability hints) that
    # never write the load.
    stored = conn.execute(text("select customer from loads where id = :id" + (" for no key update" if lock else "")),
                          {"id": int(load_id)}).scalar_one_or_none()
    status, customer_id = resolve_customer_id(conn, stored)
    return status, customer_id, stored or ""


def normalization_collision_ids(conn, name: str) -> list[int]:
    """IDs of customer-master records that ingestion normalization makes
    indistinguishable from ``name`` (same normalized_label_key). Prefiltered
    in PostgreSQL by the record's ASCII letters and digits after NFC and
    U+200B removal - normalization only rewrites or removes non-alphanumeric
    characters, so records sharing the key share that sequence - then
    decided by the exact Python key. More than one ID means normalized text
    alone cannot say which customer an email named."""
    from services.load_matching_service import normalized_label_key

    key = normalized_label_key(name)
    if not key:
        return []
    ascii_alnum = re.sub(r"[^A-Za-z0-9]", "", unicodedata.normalize("NFC", (name or "").replace("\u200b", ""))).upper()
    rows = conn.execute(text("""
        select id, company_name from customers
        where upper(regexp_replace(normalize(replace(company_name, U&'\\200B', ''), NFC), '[^A-Za-z0-9]', '', 'g'))
              = :ascii_alnum
    """), {"ascii_alnum": ascii_alnum}).all()
    return sorted(int(row.id) for row in rows if normalized_label_key(row.company_name) == key)


def same_customer_identity(conn, first: str, second: str) -> bool:
    """Whether two names are the same customer identity under the single
    PostgreSQL identity key (used where neither side is a master record)."""
    return conn.execute(text(
        f"select {_identity_key_sql('cast(:a as text)')} = {_identity_key_sql('cast(:b as text)')}"
    ), {"a": first or "", "b": second or ""}).scalar_one()


def identity_key(conn, name: str) -> str:
    """The PostgreSQL customer identity key of a name (single rule)."""
    return conn.execute(text(f"select {_identity_key_sql('cast(:n as text)')}"), {"n": name or ""}).scalar_one()


def distinct_identity_count(conn, names) -> int:
    """How many distinct customer identities a set of names denotes, decided
    by the PostgreSQL identity key."""
    names = [n for n in (names or []) if (n or "").strip()]
    if not names:
        return 0
    return conn.execute(text(f"""
        select count(distinct {_identity_key_sql('name')})
        from unnest(cast(:names as text[])) as name
    """), {"names": names}).scalar_one()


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
