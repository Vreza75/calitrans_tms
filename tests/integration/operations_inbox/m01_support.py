"""Shared support for the M-01 ledger integration tests (LC-01B.3A).

Disposable PostgreSQL only. Every test gets its own accounts (two
dispatchers, a manager, an administrator and an inactive manager) and leaves
the ledger as it found it: the ledger is append-only by design, so cleanup
removes only this test's rows, with the retention triggers bypassed through
session_replication_role (superuser, disposable target only), and restores
the recovery boundaries recorded before the test.

The helpers mirror the design validator
(docs/architecture/evidence/lc01b3_design/validate_m01_design_sql.py).
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from tests.integration.operations_inbox.harness import require_scratch_database_url, reset_scratch_schema

MIGRATION_PATH = Path(__file__).resolve().parents[3] / "database" / "command_request_ledger_migration.sql"
MIGRATION_SQL = MIGRATION_PATH.read_text(encoding="utf-8")
APPENDIX_MARKER = "\n\n-- Rollback (owner-approved only; never executed by the migration runner)."
FORWARD = MIGRATION_SQL[: MIGRATION_SQL.index(APPENDIX_MARKER)] + "\n"
CMD = "dispatch.log_communication"
OTHER_CMD = "documents.attach"
LOAD_ID = 2**53 + 1                    # 9007199254740993: not representable as an IEEE double
OTHER_LOAD = 2**53 + 3
H = bytes(range(32))


def commented_block(name: str) -> str:
    """A rollback script as committed (commented) at the end of the migration file."""
    lines = MIGRATION_SQL.splitlines()
    start, end = lines.index(f"-- {name}: begin"), lines.index(f"-- {name}: end")
    return "\n".join(line[3:] if line.startswith("-- ") else "" for line in lines[start + 1:end]) + "\n"


def script_body(script: str) -> str:
    """The statements between the script's own begin; and commit; (run inside a caller's transaction)."""
    return script.replace("begin;", "", 1).rsplit("commit;", 1)[0]


ROLLBACK_RETAIN = commented_block("rollback-retain")
ROLLBACK_DROP = commented_block("rollback-drop")


def uuid7(at_ms: int | None = None) -> uuid.UUID:
    """RFC 9562 UUIDv7: 48-bit Unix milliseconds, version 7, variant 10."""
    ms = int(time.time() * 1000) if at_ms is None else at_ms
    rand = int.from_bytes(os.urandom(10), "big")
    value = (ms & ((1 << 48) - 1)) << 80 | 0x7 << 76 | (rand >> 68 & 0xFFF) << 64 | 0b10 << 62 | rand & ((1 << 62) - 1)
    return uuid.UUID(int=value)


def ms_ago(seconds: float) -> int:
    return int((time.time() - seconds) * 1000)


def sqlstate(exc: BaseException | None) -> str | None:
    while exc is not None:
        code = getattr(getattr(exc, "orig", None), "pgcode", None) or getattr(exc, "pgcode", None)
        if code:
            return code
        exc = exc.__cause__ or exc.__context__
    return None


class Ledger:
    """A disposable-database handle with this test's own accounts."""

    def __init__(self, url: str):
        self.url = url
        self.engine = create_engine(url, pool_size=10, max_overflow=10)
        with self.engine.connect() as c:
            if not c.execute(text("select rolsuper from pg_roles where rolname = current_user")).scalar_one():
                self.engine.dispose()
                pytest.skip("M-01 integration tests need a disposable superuser target (retention-bypass cleanup)")
        tag = uuid.uuid4().hex[:10]
        with self.engine.begin() as c:
            def account(name, role, active=True):
                return c.execute(text(
                    "insert into app_users (email, display_name, password_hash, role, is_active)"
                    " values (:e, :n, 'x', :r, :a) returning id"),
                    {"e": f"m01-{name}-{tag}@example.test", "n": f"M01 {name}", "r": role, "a": active}).scalar_one()
            self.acct = account("dispatcher", "dispatcher")
            self.other = account("other", "dispatcher")
            self.mgr = account("manager", "manager")
            self.admin = account("admin", "admin")
            self.former = account("former", "manager", active=False)
        self.accounts = [self.acct, self.other, self.mgr, self.admin, self.former]
        self.boundaries = self._boundary_snapshot()

    # ------------------------------------------------------------------ lifecycle
    def _boundary_snapshot(self):
        with self.engine.connect() as c:
            if not c.execute(text("select to_regclass('command_ledger_boundaries') is not null")).scalar_one():
                return None
            return c.execute(text("select recorded_at, reason, recorded_by, note from command_ledger_boundaries"
                                  " order by id")).all()

    def cleanup(self, restore_boundaries: bool = True) -> None:
        self.engine.dispose()
        engine = create_engine(self.url)
        try:
            with engine.begin() as c:
                c.execute(text("set local session_replication_role = replica"))
                present = c.execute(text("select to_regclass('command_requests') is not null")).scalar_one()
                if present:
                    c.execute(text("delete from command_request_resolutions where resolved_by = any(:ids)"
                                   " or ledger_id in (select id from command_requests where account_id = any(:ids))"),
                              {"ids": self.accounts})
                    c.execute(text("delete from command_requests where account_id = any(:ids)"), {"ids": self.accounts})
                    if restore_boundaries and self.boundaries is not None:
                        c.execute(text("delete from command_ledger_boundaries"))
                        for recorded_at, reason, recorded_by, note in self.boundaries:
                            c.execute(text("insert into command_ledger_boundaries (recorded_at, reason, recorded_by, note)"
                                           " values (:t, :r, :b, :n)"),
                                      {"t": recorded_at, "r": reason, "b": recorded_by, "n": note})
                    else:
                        c.execute(text("delete from command_ledger_boundaries where recorded_by = any(:ids)"),
                                  {"ids": self.accounts})
                c.execute(text("delete from app_users where id = any(:ids)"), {"ids": self.accounts})
        finally:
            engine.dispose()

    # ------------------------------------------------------------------ calls
    def fn(self, sql_text: str, **params):
        try:
            with self.engine.begin() as c:
                return tuple(c.execute(text(sql_text), params).one()), None
        except Exception as exc:  # noqa: BLE001
            return None, sqlstate(exc)

    def claim(self, rid, command=CMD, load=LOAD_ID, hsh=H, complete=True, account=None):
        with self.engine.begin() as c:
            return self.claim_in(rid, command=command, load=load, hsh=hsh, complete=complete, account=account)(c)

    def claim_err(self, rid, **kw):
        try:
            self.claim(rid, **kw)
            return None
        except Exception as exc:  # noqa: BLE001
            return sqlstate(exc)

    def close(self, rid, command=CMD, load=LOAD_ID, account=None):
        return self.fn("select * from command_request_close(:a, :r, :cmd, 'load', :l)",
                       a=account or self.acct, r=rid, cmd=command, l=load)

    def lookup(self, rid, command=CMD, load=LOAD_ID, account=None):
        return self.fn("select * from command_request_lookup(:a, :r, :cmd, 'load', :l)",
                       a=account or self.acct, r=rid, cmd=command, l=load)

    def record(self, operator, reason="restore", note="m01 integration test"):
        return self.fn("select * from command_ledger_record_boundary(:o, :r, :n)", o=operator, r=reason, n=note)

    def resolve(self, resolver, rid, resolution, evidence="provider log checked", command=CMD):
        row, code = self.fn("select * from command_request_resolve(:u, :a, :r, :cmd, 'load', :l, :res, :ev)",
                            u=resolver, a=self.acct, r=rid, cmd=command, l=LOAD_ID, res=resolution, ev=evidence)
        return row or code

    def statement_err(self, sql_text: str, **params):
        try:
            with self.engine.begin() as c:
                c.execute(text(sql_text), params)
            return None
        except Exception as exc:  # noqa: BLE001
            return sqlstate(exc)

    def scalar(self, sql_text: str, **params):
        with self.engine.connect() as c:
            return c.execute(text(sql_text), params).scalar_one()

    # ------------------------------------------------------------------ in-transaction actions
    def claim_in(self, rid, command=CMD, load=LOAD_ID, hsh=H, complete=True, account=None, result='{"n": 1}'):
        def act(c):
            row = tuple(c.execute(text("select * from command_request_claim(:a, :r, :cmd, 1::smallint, :h, 'load', :l)"),
                                  {"a": account or self.acct, "r": rid, "cmd": command, "h": hsh, "l": load}).one())
            if complete and row[0] == "claimed":
                c.execute(text("update command_requests set result = cast(:res as jsonb), completed_at = clock_timestamp()"
                               " where id = :i"), {"res": result, "i": row[1]})
            return row
        return act

    def close_in(self, rid, command=CMD, load=LOAD_ID):
        return lambda c: tuple(c.execute(text("select * from command_request_close(:a, :r, :cmd, 'load', :l)"),
                                         {"a": self.acct, "r": rid, "cmd": command, "l": load}).one())

    # ------------------------------------------------------------------ boundaries
    def set_boundary(self, at_sql: str):
        """Setup only: one boundary recorded at `at_sql`, bypassing the append-only and stamp triggers.
        Production records boundaries through command_ledger_record_boundary."""
        with self.engine.begin() as c:
            c.execute(text("set local session_replication_role = replica"))
            c.execute(text("delete from command_ledger_boundaries"))
            return c.execute(text(f"insert into command_ledger_boundaries (recorded_at, reason, note) values ({at_sql},"
                                  " 'ledger_created', 'm01 integration setup') returning recorded_at")).scalar_one()

    def latest_boundary(self):
        return self.scalar("select max(recorded_at) from command_ledger_boundaries")

    def boundary_count(self):
        return self.scalar("select count(*) from command_ledger_boundaries")

    def after_boundary_id(self, offset_ms: int = 1):
        """An id issued at or after the latest boundary + 5 minutes, never more than 5 minutes ahead of now."""
        target = int((self.latest_boundary().timestamp() + 300) * 1000) + offset_ms
        while int(time.time() * 1000) + 299_000 < target:
            time.sleep(0.05)
        return uuid7(max(target, int(time.time() * 1000)))

    def open_boundary(self):
        conn = self.engine.connect()
        tx = conn.begin()
        row = tuple(conn.execute(text("select * from command_ledger_record_boundary(:o, 'restore', 'm01 race')"),
                                 {"o": self.mgr}).one())
        return conn, tx, row

    # ------------------------------------------------------------------ inspection
    def rows_for(self, rid):
        return self.scalar("select count(*) from command_requests where request_id = :r", r=rid)

    def persisted(self, rid):
        with self.engine.connect() as c:
            row = c.execute(text("select kind, result from command_requests where request_id = :r and account_id = :a"),
                            {"r": rid, "a": self.acct}).first()
        return (row[0], row[1]) if row else None

    # ------------------------------------------------------------------ concurrency
    def run_waiting(self, label: str, action, wait=True):
        """Run `action(conn)` in its own session and transaction; return once it waits on a lock."""
        out: dict = {}

        def run():
            with self.engine.connect() as c:
                c.execute(text(f"set application_name = '{label}'"))
                c.commit()
                started = time.time()
                try:
                    with c.begin():
                        out["state"] = action(c)
                except Exception as exc:  # noqa: BLE001
                    out["state"] = sqlstate(exc)
                out["seconds"] = time.time() - started
                c.execute(text("reset all"))
                c.commit()

        thread = threading.Thread(target=run)
        thread.start()
        if wait:
            out["waited"] = self.wait_for_lock(label)
        return thread, out

    def wait_for_lock(self, label: str, timeout: float = 10.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.scalar("select count(*) from pg_stat_activity where application_name = :n"
                           " and wait_event_type = 'Lock'", n=label):
                return True
            time.sleep(0.01)
        return False

    def open_original(self, rid):
        """An original claim admitted and left uncommitted (it holds the unique key)."""
        conn = self.engine.connect()
        tx = conn.begin()
        conn.execute(text("select * from command_request_claim(:a, :r, :cmd, 1::smallint, :h, 'load', :l)"),
                     {"a": self.acct, "r": rid, "cmd": CMD, "h": H, "l": LOAD_ID})
        return conn, tx

    def finish_original(self, conn, tx, rid, commit: bool, after: float | None = None):
        def go():
            if after:
                time.sleep(after)
            if commit:
                conn.execute(text("update command_requests set result = '{\"n\": 8}'::jsonb,"
                                  " completed_at = clock_timestamp() where request_id = :r"), {"r": rid})
                tx.commit()
            else:
                tx.rollback()
            conn.close()
        if after is None:
            go()
            return None
        thread = threading.Thread(target=go)
        thread.start()
        return thread

    def timed(self, action, caller_timeout: str | None = None):
        """Run `action(conn)` in a fresh transaction; return (state or SQLSTATE, seconds)."""
        with self.engine.connect() as c:
            tx = c.begin()
            if caller_timeout:
                c.execute(text(f"set local lock_timeout = '{caller_timeout}'"))
            started = time.time()
            try:
                state = action(c)
                tx.commit()
            except Exception as exc:  # noqa: BLE001
                tx.rollback()
                state = sqlstate(exc)
            return state, time.time() - started


def open_ledger(*, restore_boundaries: bool = True, history_from: str | None = "now() - interval '60 days'"):
    """Fixture body: migrate the disposable target, create this test's accounts, start history at `history_from`."""
    url = require_scratch_database_url()
    reset_scratch_schema(url)
    ledger = Ledger(url)
    if history_from:
        ledger.set_boundary(history_from)
    return ledger
