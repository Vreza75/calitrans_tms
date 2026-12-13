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
    ... --execution <uuid>   # a specific execution (default: the latest one that revoked anything)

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
# pg_trigger.tgenabled -> the statement that sets it.
TRIGGER_MODES = {
    "O": "enable trigger",
    "A": "enable always trigger",
    "R": "enable replica trigger",
    "D": "disable trigger",
}

CURRENT_ACL = """
    select pg_get_userbyid(a.grantor) as grantor,
           case when a.grantee = 0 then 'PUBLIC' else pg_get_userbyid(a.grantee) end as grantee,
           a.privilege_type as privilege, a.is_grantable as is_grantable
    from pg_class c, aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) as a
    where c.oid = 'customers'::regclass
"""


def _ident(conn, name: str) -> str:
    return conn.execute(text("select quote_ident(:n)"), {"n": name}).scalar_one()


def _grantee_sql(conn, grantee: str) -> str:
    return "public" if grantee == "PUBLIC" else _ident(conn, grantee)


def load_evidence(conn, execution: str | None) -> tuple[dict, list[dict]]:
    if execution:
        header = conn.execute(text("select * from customer_acl_rollback_executions where execution_id = :e"),
                              {"e": execution}).mappings().first()
    else:
        header = conn.execute(text("""
            select x.* from customer_acl_rollback_executions x
            where exists (select 1 from customer_acl_rollback_entries e
                          where e.execution_id = x.execution_id and e.revoked_by_migration)
            order by x.captured_at desc limit 1
        """)).mappings().first()
    if header is None:
        raise SystemExit("No rollback evidence found for the requested execution.")
    entries = conn.execute(text("""
        select grantor, grantee, privilege, is_grantable, revoked_by_migration
        from customer_acl_rollback_entries where execution_id = :e order by position
    """), {"e": header["execution_id"]}).mappings().all()
    if len(entries) != header["entry_count"]:
        raise SystemExit("Rollback evidence is incomplete (entry count mismatch); refusing to restore.")
    return dict(header), [dict(e) for e in entries]


def plan(conn, header: dict, entries: list[dict]) -> list[tuple[dict, str]]:
    """Ordered (entry, statement) pairs: each revoked TRUNCATE entry still
    missing, after the entries that give its grantor the grant option."""
    current = {(r["grantor"], r["grantee"], r["privilege"], r["is_grantable"])
               for r in conn.execute(text(CURRENT_ACL)).mappings()}
    owner = header["table_owner"]
    holds_option = {r[1] for r in current if r[2] == "TRUNCATE" and r[3]} | {owner}
    pending = [e for e in entries if e["revoked_by_migration"]
               and (e["grantor"], e["grantee"], e["privilege"], e["is_grantable"]) not in current]
    ordered: list[tuple[dict, str]] = []
    while pending:
        ready = [e for e in pending if e["grantor"] in holds_option]
        if not ready:
            raise SystemExit("Cannot order the TRUNCATE grants for restoration (no grantor holds the grant option).")
        for entry in ready:
            statement = (f"grant truncate on table customers to {_grantee_sql(conn, entry['grantee'])}"
                         + (" with grant option" if entry["is_grantable"] else ""))
            ordered.append((entry, statement))
            if entry["is_grantable"]:
                holds_option.add(entry["grantee"])
            pending.remove(entry)
    return ordered


def restore(database_url: str, *, execution: str | None = None, apply: bool = False) -> int:
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn, conn.begin() as transaction:
            header, entries = load_evidence(conn, execution)
            link = conn.execute(text("""
                select exists (select 1 from schema_migrations
                               where filename = :m and xmin::text = (cast(cast(:x as text) as bigint) % 4294967296)::text)
            """), {"m": header["migration"], "x": str(header["xact_id"])}).scalar_one()
            steps = plan(conn, header, entries)
            mode = header["guard_trigger_enabled"]
            print(f"Execution {header['execution_id']} ({header['migration']}, captured {header['captured_at']} "
                  f"by {header['captured_by']}); recorded schema_migrations row from the same transaction: "
                  f"{'yes' if link else 'no'}")
            for entry, statement in steps:
                print(f"  as {entry['grantor']}: {statement};")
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

            restored = {(r["grantor"], r["grantee"], r["privilege"], r["is_grantable"])
                        for r in conn.execute(text(CURRENT_ACL)).mappings()}
            expected = {(e["grantor"], e["grantee"], e["privilege"], e["is_grantable"]) for e in entries}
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
    except (SystemExit, RuntimeError) as exc:
        print(f"FAIL  {exc}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--execution", help="rollback evidence execution_id (default: latest that revoked anything)")
    parser.add_argument("--apply", action="store_true", help="restore (default: print the plan only)")
    args = parser.parse_args(argv)
    return restore(args.database_url, execution=args.execution, apply=args.apply)


if __name__ == "__main__":
    raise SystemExit(main())
