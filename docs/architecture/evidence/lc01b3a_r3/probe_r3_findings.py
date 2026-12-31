"""LC-01B.3A-R3: measure the two findings of the R2 certification at whichever head is checked out.

Prints observations; it asserts nothing about the outcome, so the same file runs before and after the fix.
Run from the repository root under a disposable wrapper, in a runner-provisioned database, for example:

    PGBIN=/opt/pg17-12/bin PGMAJOR=17 bash pg_partitioned_v.sh "$PWD" \
        --only docs/architecture/evidence/lc01b3a_r3/probe_r3_findings.py -- -s

P2-03: M-01's destructive rollback with its deregistration blocked (a table lock on schema_migrations, or an
uncommitted change to M-01's row), under the default and a shortened caller lock_timeout.
P3-01: an in-place restore waiting on a ledger reader while another session drops, or renames away, the backup and
puts a replacement prepared beforehand (today's ledger plus a sentinel table) under its name.
Uses INBOX_CERTIFICATION_DATABASE_URL as issued by scripts/certify_partitioned.py.
"""
import sys
import threading
import time

import pytest
from sqlalchemy import text

from tests.integration.operations_inbox import m01_support as support

FILE = "command_request_ledger_migration.sql"


def say(line):
    print("PROBE " + line, file=sys.__stdout__, flush=True)


def account_check_seconds(ledger):
    """How long one command-style account check (FOR SHARE on app_users) takes; None if refused within 1 s."""
    with ledger.engine.connect() as c:
        c.execute(text("set lock_timeout = '1s'"))
        c.commit()
        t0 = time.monotonic()
        try:
            with c.begin():
                c.execute(text("select 1 from app_users where id = :i for share"), {"i": ledger.acct})
            return time.monotonic() - t0
        except Exception:  # noqa: BLE001
            return None


@pytest.mark.parametrize("blocker", ["table lock", "row lock"])
@pytest.mark.parametrize("caller_timeout, observe", [(None, 35.0), ("500ms", 5.0)])
def test_p2_03_destructive_rollback_with_its_deregistration_blocked(blocker, caller_timeout, observe):
    ledger = support.open_ledger(history_from=None)
    with ledger.engine.connect() as c:
        say(f"server {c.execute(text('show server_version')).scalar()}")
    holder = ledger.engine.connect()
    htx = holder.begin()
    holder.execute(text({
        "table lock": "lock table schema_migrations in share mode",
        "row lock": f"update schema_migrations set filename = filename where filename = '{FILE}'",
    }[blocker]))
    out = {}

    def run():
        with ledger.engine.connect() as c:
            out["pid"] = c.execute(text("select pg_backend_pid()")).scalar_one()
            c.commit()
            tx = c.begin()
            if caller_timeout:
                c.execute(text(f"set local lock_timeout = '{caller_timeout}'"))
            t0 = time.monotonic()
            try:
                support.guarded_rollback_drop(c, ledger.owned)
                tx.commit()
                out["result"] = "rolled back (ledger dropped)"
            except Exception as exc:  # noqa: BLE001
                tx.rollback()
                out["result"] = f"refused {support.sqlstate(exc)}: " + str(getattr(exc, "orig", exc)).splitlines()[0][:110]
            out["seconds"] = time.monotonic() - t0

    thread = threading.Thread(target=run)
    thread.start()
    checks, held_samples, samples = [], 0, 0
    deadline = time.monotonic() + observe
    while thread.is_alive() and time.monotonic() < deadline:
        samples += 1
        held_samples += ledger.scalar(
            "select count(*) from pg_locks l join pg_class c on c.oid = l.relation where l.pid = :p and l.granted"
            " and c.relname = 'app_users' and l.mode = 'AccessExclusiveLock'", p=out.get("pid", -1))
        checks.append(account_check_seconds(ledger))
        time.sleep(0.2)
    alive = thread.is_alive()
    wait = ledger.scalar("select coalesce(wait_event_type || '/' || wait_event, 'none') from pg_stat_activity"
                         " where pid = :p", p=out.get("pid", -1)) if alive else None
    refused_checks = sum(1 for s in checks if s is None)
    slowest = max((s for s in checks if s is not None), default=None)
    say(f"P2-03 [{blocker}, lock_timeout={caller_timeout or 'default'}] after {observe:.0f}s still running={alive}"
        f"{f' (waiting {wait})' if alive else ''}; app_users ACCESS EXCLUSIVE held in {held_samples}/{samples} samples;"
        f" account checks refused {refused_checks}/{len(checks)}, slowest succeeded "
        f"{'-' if slowest is None else f'{slowest:.2f}s'}")
    htx.rollback()
    holder.close()
    thread.join(60)
    say(f"P2-03 [{blocker}, lock_timeout={caller_timeout or 'default'}] outcome after {out['seconds']:.1f}s: {out['result']}")
    present = ledger.scalar("select to_regclass('command_requests') is not null")
    registered = ledger.scalar(f"select count(*) from schema_migrations where filename = '{FILE}'")
    say(f"P2-03 [{blocker}, lock_timeout={caller_timeout or 'default'}] afterwards: ledger present={present},"
        f" M-01 registered={registered}")
    ledger.cleanup()


@pytest.mark.parametrize("attack", ["drop and re-create", "rename away and re-create"])
def test_p3_01_backup_replaced_while_the_restore_waits(attack):
    ledger = support.open_ledger()
    kept, lost = support.uuid7(), support.uuid7()
    ledger.claim(kept)
    backup = ledger.backup_in_place()
    ledger.claim(lost)                              # absent from the genuine backup
    stage = support.unique_name("m01_stage")        # the replacement, prepared beforehand from today's ledger
    with ledger.engine.begin() as c:
        c.execute(text(f"create schema {stage}"))
        for table in ledger.LEDGER_TABLES:
            c.execute(text(f"create table {stage}.{table} as select * from {table}"))
        c.execute(text(f"create table {stage}.sentinel_r3 (v text); insert into {stage}.sentinel_r3 values ('keep')"))
    reader = ledger.engine.connect()
    rtx = reader.begin()
    reader.execute(text("select count(*) from command_requests"))
    reader_pid = reader.execute(text("select pg_backend_pid()")).scalar_one()
    out = {}

    def restore():
        try:
            ledger.restore_in_place(backup)
            out["result"] = "restored"
        except Exception as exc:  # noqa: BLE001
            out["result"] = f"refused: {str(exc).splitlines()[0][:120]}"

    thread = threading.Thread(target=restore)
    thread.start()
    deadline = time.monotonic() + 10
    waiting = False
    while time.monotonic() < deadline and not waiting:
        waiting = bool(ledger.scalar("select count(*) from pg_stat_activity where datname = current_database()"
                                     " and wait_event_type = 'Lock' and :r = any(pg_blocking_pids(pid))", r=reader_pid))
        time.sleep(0.01)
    with ledger.engine.connect() as a:               # put the replacement, in which `lost` survives, under the name
        a.execute(text("set lock_timeout = '2s'"))
        a.commit()
        t0 = time.monotonic()
        try:
            with a.begin():
                if attack == "drop and re-create":
                    a.execute(text(f"drop schema {backup} cascade"))
                else:
                    a.execute(text(f"alter schema {backup} rename to {backup}_moved"))
                a.execute(text(f"alter schema {stage} rename to {backup}"))
            attacked = f"replaced the backup in {time.monotonic() - t0:.2f}s"
        except Exception as exc:  # noqa: BLE001
            attacked = f"refused {support.sqlstate(exc)} after {time.monotonic() - t0:.2f}s"
    rtx.rollback()
    reader.close()
    thread.join(30)
    replacement_restored = bool(ledger.rows_for(lost))
    say(f"P3-01 [{attack}] restore was waiting on the reader={waiting}; other session: {attacked}; restore: {out['result']}")
    say(f"P3-01 [{attack}] replacement data restored={replacement_restored}; genuine row present={bool(ledger.rows_for(kept))};"
        f" schema named {backup} exists={ledger.scalar('select to_regnamespace(:s) is not null', s=backup)};"
        f" its sentinel exists={ledger.scalar('select to_regclass(:s) is not null', s=f'{backup}.sentinel_r3')};"
        f" renamed original exists={ledger.scalar('select to_regnamespace(:s) is not null', s=f'{backup}_moved')};"
        f" replacement still staged={ledger.scalar('select to_regnamespace(:s) is not null', s=stage)}")
    ledger.cleanup()
