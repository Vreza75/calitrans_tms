"""Roll back database/customer_master_guard_hardening_migration.sql from its
recorded rollback evidence (CTMS-DB-MIGRATION-RECOVERY).

The migration records, in the transaction that changes anything, the
complete pre-migration customers ACL and the guard trigger's firing mode
(customer_acl_rollback_executions / customer_acl_rollback_entries). This
tool restores exactly that state:

  * re-grants every TRUNCATE entry the migration revoked, each as its
    original grantor (PostgreSQL records the role that runs GRANT as the
    grantor), parents before the grants that depend on them;
  * restores the guard trigger's firing mode;
  * removes the migration's schema_migrations row, so the runner can
    re-apply it later;
  * verifies, in the same transaction, that the customers ACL (every
    grantor, grantee, privilege and grant option) and the trigger mode
    equal the evidence exactly - otherwise it rolls back and changes
    nothing.

The evidence itself is append-only and is kept.

Usage:
    python scripts/restore_customer_acl.py --database-url "postgresql://..."            # plan only
    python scripts/restore_customer_acl.py --database-url "postgresql://..." --apply    # restore
    python scripts/restore_customer_acl.py --database-url "postgresql://..." --status   # evidence status
    ... --execution <uuid>   # must be the installed execution (it is used by default)

Only the evidence of the *installed* execution is accepted: the execution
whose transaction wrote the migration's schema_migrations row (xmin) and
whose transaction start equals that row's applied_at. Anything else -
no installation, other executions, an incomplete record - is refused
before any change (ARCH-31-01). An installation without such evidence
(applied before evidence capture existed) is reported as legacy, exit
code 2, and is never restored from synthesized history (ARCH-31-02).

Only the original database principals are restored to (ARCH-31-04). The
evidence records the database, table and table-owner OIDs and every
grantor's and grantee's role OID (0 for PUBLIC) next to the names. Before
both plan and apply, every recorded identity must still be exactly that
role under that name: a renamed, deleted or replaced role (another role
now holding a recorded name), a replaced table or owner, or evidence from
another database (pg_dump/pg_restore, another cluster) is refused with no
write, exit 1. Evidence recorded without role identity is refused too.
There is no override; recovery in those cases is manual (PHASE_EI_PLAN.md,
ARCH-31-04). The restored ACL is verified by role OID, so a grant can never
land on a replacement role.

Run it as a superuser, or as a role that can SET ROLE to every original
grantor. Inbox customer-authorized commands refuse to run after a
rollback (they require the guard to fire ALWAYS) until the migration is
re-applied. Exit code 0 on success, 1 on failure. Never prints the URL's
credentials.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from sqlalchemy import create_engine, text

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

MIGRATION = "customer_master_guard_hardening_migration.sql"
TRIGGER = "customers_master_write_guard"
# Exit code for an installation without rollback evidence (ARCH-31-02).
LEGACY_EXIT = 2
# pg_trigger.tgenabled -> the statement that sets it.
TRIGGER_MODES = {
    "O": "enable trigger",
    "A": "enable always trigger",
    "R": "enable replica trigger",
    "D": "disable trigger",
}

# The current customers ACL by role identity (OIDs; 0 is PUBLIC).
CURRENT_ACL = """
    select a.grantor::oid::bigint as grantor_oid, a.grantee::oid::bigint as grantee_oid,
           a.privilege_type as privilege, a.is_grantable as is_grantable
    from pg_class c, aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) as a
    where c.oid = 'customers'::regclass
"""
IDENTITY_COLUMNS = {
    "customer_acl_rollback_executions": {"database_oid", "table_oid", "table_owner_oid"},
    "customer_acl_rollback_entries": {"grantor_oid", "grantee_oid"},
}


def _key(row) -> tuple[int, int, str, bool]:
    return (int(row["grantor_oid"]), int(row["grantee_oid"]), row["privilege"], bool(row["is_grantable"]))


def _ident(conn, name: str) -> str:
    return conn.execute(text("select quote_ident(:n)"), {"n": name}).scalar_one()


def _grantee_sql(conn, grantee: str) -> str:
    return "public" if grantee == "PUBLIC" else _ident(conn, grantee)


class EvidenceRejected(Exception):
    """The evidence cannot be used to restore the installed migration."""


class IdentityRejected(EvidenceRejected):
    """A recorded principal, the table or the database is no longer the
    one the evidence was captured from (ARCH-31-04)."""


class LegacyInstallation(EvidenceRejected):
    """The migration is installed but no rollback evidence belongs to that
    installation (installed before evidence capture existed)."""


def installation_status(conn) -> tuple[str, dict | None]:
    """Classify the installed hardening migration against its evidence.

    Returns (status, execution header):
      not_installed           no schema_migrations row for the migration;
      legacy_without_evidence installed, but the evidence tables are absent
                              or hold no execution of that installation;
      ambiguous               more than one execution claims it;
      installed_with_evidence exactly one execution belongs to it.
    The association is exact: the execution's transaction id must be the
    transaction that wrote the schema_migrations row (its xmin), and its
    transaction start time must equal the row's applied_at."""
    installed = conn.execute(text(
        "select xmin::text as xid, applied_at from schema_migrations where filename = :m"
    ), {"m": MIGRATION}).mappings().first()
    if installed is None:
        return "not_installed", None
    if conn.execute(text("select to_regclass('customer_acl_rollback_executions') is null "
                         "or to_regclass('customer_acl_rollback_entries') is null")).scalar_one():
        return "legacy_without_evidence", None
    matches = conn.execute(text("""
        select * from customer_acl_rollback_executions
        where migration = :m
          and (cast(cast(xact_id as text) as bigint) % 4294967296)::text = :xid
          and transaction_started_at = :applied_at
    """), {"m": MIGRATION, "xid": installed["xid"], "applied_at": installed["applied_at"]}).mappings().all()
    if not matches:
        return "legacy_without_evidence", None
    if len(matches) > 1:
        return "ambiguous", None
    return "installed_with_evidence", dict(matches[0])


def load_evidence(conn, execution: str | None) -> tuple[dict, list[dict]]:
    """The evidence of the *installed* execution, or EvidenceRejected."""
    status, header = installation_status(conn)
    if status == "installed_with_evidence" and not _identity_columns_present(conn):
        raise IdentityRejected(_NO_IDENTITY)
    if status == "not_installed":
        raise EvidenceRejected(f"{MIGRATION} is not installed (no schema_migrations row); nothing to restore.")
    if status == "legacy_without_evidence":
        raise LegacyInstallation(
            f"{MIGRATION} is installed without rollback evidence (installed before evidence capture, or the "
            "evidence was removed). No ACL history is synthesized. Restore manually from the installation's "
            "own NOTICE output or another authoritative ACL record; see PHASE_EI_PLAN.md, ARCH-31-02.")
    if status == "ambiguous":
        raise EvidenceRejected("More than one evidence execution claims the installed migration; refusing to restore.")
    if execution and str(header["execution_id"]) != str(execution):
        raise EvidenceRejected(
            f"Execution {execution} is not the installed execution ({header['execution_id']}); refusing to restore.")
    entries = conn.execute(text("""
        select grantor, grantee, grantor_oid::bigint as grantor_oid, grantee_oid::bigint as grantee_oid,
               privilege, is_grantable, revoked_by_migration
        from customer_acl_rollback_entries where execution_id = :e order by position
    """), {"e": header["execution_id"]}).mappings().all()
    if len(entries) != header["entry_count"]:
        raise EvidenceRejected("Rollback evidence is incomplete (entry count mismatch); refusing to restore.")
    entries = [dict(e) for e in entries]
    if (any(header.get(c) is None for c in IDENTITY_COLUMNS["customer_acl_rollback_executions"])
            or any(e["grantor_oid"] is None or e["grantee_oid"] is None for e in entries)):
        raise IdentityRejected(_NO_IDENTITY)
    return header, entries


_NO_IDENTITY = ("The installed execution's evidence has no role identity (recorded before ARCH-31-04): the "
                "original principals cannot be proven, so nothing is restored. Recover manually; see "
                "PHASE_EI_PLAN.md, ARCH-31-04.")


def _identity_columns_present(conn) -> bool:
    found = conn.execute(text("""
        select table_name, column_name from information_schema.columns
        where table_schema = current_schema() and table_name in ('customer_acl_rollback_executions',
                                                                  'customer_acl_rollback_entries')
    """)).all()
    present = {(t, c) for t, c in found}
    return all((t, c) in present for t, cols in IDENTITY_COLUMNS.items() for c in cols)


def validate_identities(conn, header: dict, entries: list[dict]) -> None:
    """Every identity the evidence names must still be exactly what it was
    at capture (ARCH-31-04); IdentityRejected otherwise. Read-only."""
    problems: list[str] = []
    here = conn.execute(text("""
        select (select oid::bigint from pg_database where datname = current_database()) as database_oid,
               c.oid::bigint as table_oid, c.relowner::bigint as owner_oid, pg_get_userbyid(c.relowner) as owner
        from pg_class c where c.oid = 'customers'::regclass
    """)).mappings().one()
    if int(header["database_oid"]) != here["database_oid"]:
        problems.append(f"the evidence was recorded in another database (OID {header['database_oid']}, this one is "
                        f"{here['database_oid']}); role and table identities do not survive pg_dump/pg_restore or a "
                        "cluster change")
    if int(header["table_oid"]) != here["table_oid"]:
        problems.append(f"customers is not the recorded table (OID {header['table_oid']}, now {here['table_oid']})")
    if int(header["table_owner_oid"]) != here["owner_oid"]:
        problems.append(f"the customers owner changed: recorded {header['table_owner']} "
                        f"(OID {header['table_owner_oid']}), now {here['owner']} (OID {here['owner_oid']})")

    principals = {(header["table_owner"], int(header["table_owner_oid"]))}
    for e in entries:
        principals.add((e["grantor"], int(e["grantor_oid"])))
        if (e["grantee"] == "PUBLIC") != (int(e["grantee_oid"]) == 0):
            problems.append(f"inconsistent PUBLIC entry in the evidence: {e['grantee']} (OID {e['grantee_oid']})")
        elif e["grantee"] != "PUBLIC":
            principals.add((e["grantee"], int(e["grantee_oid"])))
    roles = conn.execute(text("select oid::bigint, rolname from pg_roles")).all()
    by_oid = {oid: name for oid, name in roles}
    by_name = {name: oid for oid, name in roles}
    for name, oid in sorted(principals):
        holder = by_name.get(name)
        reused = (f"; the name {name} now belongs to another role (OID {holder})"
                  if holder is not None and holder != oid else "")
        if oid not in by_oid:
            problems.append(f"role {name} (OID {oid}) no longer exists{reused}")
        elif by_oid[oid] != name:
            problems.append(f"role {name} (OID {oid}) was renamed to {by_oid[oid]}{reused}")
    if problems:
        raise IdentityRejected(
            "The recorded principals are not the current ones; nothing is restored and nothing was written. "
            "Grants are never made to a role that merely carries a recorded name. "
            + "; ".join(problems) + ". See PHASE_EI_PLAN.md, ARCH-31-04.")


def plan(conn, header: dict, entries: list[dict]) -> list[tuple[dict, str]]:
    """Ordered (entry, statement) pairs: each revoked TRUNCATE entry still
    missing, after the entries that give its grantor the grant option."""
    current = {_key(r) for r in conn.execute(text(CURRENT_ACL)).mappings()}
    holds_option = {r[1] for r in current if r[2] == "TRUNCATE" and r[3]} | {int(header["table_owner_oid"])}
    pending = [e for e in entries if e["revoked_by_migration"] and _key(e) not in current]
    ordered: list[tuple[dict, str]] = []
    while pending:
        ready = [e for e in pending if int(e["grantor_oid"]) in holds_option]
        if not ready:
            raise SystemExit("Cannot order the TRUNCATE grants for restoration (no grantor holds the grant option).")
        for entry in ready:
            statement = (f"grant truncate on table customers to {_grantee_sql(conn, entry['grantee'])}"
                         + (" with grant option" if entry["is_grantable"] else ""))
            ordered.append((entry, statement))
            if entry["is_grantable"]:
                holds_option.add(int(entry["grantee_oid"]))
            pending.remove(entry)
    return ordered


def restore(database_url: str, *, execution: str | None = None, apply: bool = False) -> int:
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn, conn.begin() as transaction:
            header, entries = load_evidence(conn, execution)
            validate_identities(conn, header, entries)          # before plan and apply alike
            steps = plan(conn, header, entries)
            mode = header["guard_trigger_enabled"]
            print(f"Execution {header['execution_id']} ({header['migration']}, captured {header['captured_at']} "
                  f"by {header['captured_by']}): the installed execution (same transaction as its "
                  "schema_migrations row)")
            for entry, statement in steps:
                print(f"  as {entry['grantor']} (OID {entry['grantor_oid']}): {statement};"
                      f"  -- grantee OID {entry['grantee_oid']}")
            print(f"  trigger {TRIGGER}: restore firing mode {mode!r}")
            if not apply:
                print("Plan only; nothing changed. Re-run with --apply to restore.")
                transaction.rollback()
                return 0

            migration_role = conn.execute(text("select current_user")).scalar_one()
            for entry, statement in steps:
                conn.exec_driver_sql(f"set local role {_ident(conn, entry['grantor'])}")
                conn.exec_driver_sql(statement)
                conn.exec_driver_sql(f"set local role {_ident(conn, migration_role)}")
            if mode in TRIGGER_MODES:
                conn.exec_driver_sql(f"alter table customers {TRIGGER_MODES[mode]} {TRIGGER}")
            conn.execute(text("delete from schema_migrations where filename = :m"), {"m": header["migration"]})

            # By role identity: a grant that reached any other role than the
            # recorded one (OID) is a mismatch and rolls everything back.
            restored = {_key(r) for r in conn.execute(text(CURRENT_ACL)).mappings()}
            expected = {_key(e) for e in entries}
            validate_identities(conn, header, entries)          # still the same principals at commit
            current_mode = conn.execute(text(
                "select tgenabled::text from pg_trigger where tgrelid = 'customers'::regclass and tgname = :t"
            ), {"t": TRIGGER}).scalar()
            if restored != expected or (mode is not None and current_mode != mode):
                raise RuntimeError(
                    "Restored state differs from the evidence; rolled back. "
                    f"Missing: {sorted(expected - restored)}; extra: {sorted(restored - expected)}; "
                    f"trigger mode {current_mode!r} (expected {mode!r}).")
        print(f"Restored {len(steps)} TRUNCATE grant(s) and the trigger mode; the customers ACL equals the evidence.")
        return 0
    except LegacyInstallation as exc:
        print(f"LEGACY  {exc}", file=sys.stderr)
        return LEGACY_EXIT
    except (EvidenceRejected, SystemExit, RuntimeError) as exc:
        print(f"FAIL  {exc}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()


def status(database_url: str) -> int:
    """Report the installation's evidence status; 0 when restorable,
    LEGACY_EXIT for a legacy installation, 1 otherwise."""
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn:
            state, header = installation_status(conn)
            identity = None
            if state == "installed_with_evidence":
                try:
                    validate_identities(conn, *load_evidence(conn, None))
                except EvidenceRejected as exc:
                    identity = str(exc)
        print(state + (f" (execution {header['execution_id']})" if header else ""))
        if identity:
            print(f"identity check failed: {identity}")
            return 1
        return {"installed_with_evidence": 0, "legacy_without_evidence": LEGACY_EXIT}.get(state, 1)
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--execution", help="must be the installed execution's id (default: the installed execution)")
    parser.add_argument("--apply", action="store_true", help="restore (default: print the plan only)")
    parser.add_argument("--status", action="store_true", help="report the installation's evidence status only")
    args = parser.parse_args(argv)
    if args.status:
        return status(args.database_url)
    return restore(args.database_url, execution=args.execution, apply=args.apply)


if __name__ == "__main__":
    raise SystemExit(main())
