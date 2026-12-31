"""Shared support for the M-01 ledger integration tests (LC-01B.3A).

Destructive and privileged: these tests drop and re-create the ledger, bypass
its retention triggers and record back-dated boundaries. They therefore run
only in a database this pytest process exclusively owns (LC-01B.3A-R1):

- target authorization, before any connection, reuses the certification
  harness gate unchanged and the runner-authorization checks of
  evaluation/inbox_eval/database_target.py: an explicit single host, port and
  database, no query parameter that could re-route the connection (such as
  dbname, host or options), no libpq routing environment variable, an exact
  INBOX_CERTIFICATION_DATABASE_IDENTITY acknowledgement, and the run-scoped
  CERT_PARTITION_AUTHORIZATION that scripts/certify_partitioned.py issues for
  exactly this database. Direct pytest execution outside that runner is
  refused (a test error, never a skip of a configured target);
- after connecting, read-only: current_database() is the authorized one, the
  server is exactly the one the runner verified (CERT_PARTITION_SERVER: system
  identifier, server address and server port), the database carries the
  runner's label for that authorization, and the role is a superuser on a
  writable server. The server port may differ from the URL's only behind a
  container's published port (LC-01B.3A-R2);
- ownership, only after every check above passed: the database must be fresh
  (no user objects, extensions or database settings) and is then claimed for
  this process with a database setting holding a random per-process token,
  serialized by an advisory lock and read back in the same transaction. A
  populated, previously used or otherwise owned database is refused, and a
  refusal at any point commits nothing;
- every privileged helper re-checks all of this on the very connection that
  mutates.

Within the owned database each test gets a ledger of its own: the fixture
removes the previous test's ledger with the destructive rollback and the
runner re-applies M-01, so no cleanup ever deletes rows or rewrites boundary
identities, and the runner drops the whole database afterwards. Scratch
objects get unique names and are created with plain CREATE, so they can never
replace an existing object.

The helpers mirror the design validator
(docs/architecture/evidence/lc01b3_design/validate_m01_design_sql.py).
"""
from __future__ import annotations

import os
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import create_engine, text

from evaluation.inbox_eval import database_target as target_checks
from scripts.certify_partitioned import PARTITION_SERVER, server_identity, server_port_matches
from tests.integration.operations_inbox.harness import (
    CertificationSafetyError,
    require_scratch_database_url,
    reset_scratch_schema,
)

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


# ---------------------------------------------------------------------------------------------- owned target
OWNER_SETTING = "calitrans.m01_test_owner"
_OWNER_TOKEN = secrets.token_hex(16)          # this pytest process; tests may patch it to act as another run
_CLAIMED: set[str] = set()                    # databases this process has claimed
_CLAIM_LOCK_KEY = 0x4D30315F4F574E            # "M01_OWN": serializes concurrent claims within one database


class TargetRefused(RuntimeError):
    """The target is not a database this process exclusively owns; nothing was changed."""


def _refuse(reason: str) -> TargetRefused:
    return TargetRefused(f"M-01 destructive tests refused the target: {reason}")


@dataclass(frozen=True)
class OwnedTarget:
    """Proof that this process verified and claimed `database`; re-verified before every privileged step."""

    database: str
    port: int
    url: str = field(repr=False)
    authorization: str = field(repr=False)
    token: str = field(repr=False)
    server: str = field(repr=False)               # as the runner verified it (CERT_PARTITION_SERVER)

    def verify_target(self, conn) -> None:
        """Read-only: database, label, privileges and effective server; everything but ownership."""
        try:
            target_checks.require_current_database(conn, self.database)
            target_checks.require_runner_label(conn, self.authorization)
        except target_checks.EvaluationTargetError as exc:
            raise _refuse(str(exc)) from None
        _require_privileges(conn)
        identity, address, port = server_identity(conn)
        if identity != self.server:
            raise _refuse("the connection reached another server than the one the runner verified; nothing was changed")
        if not server_port_matches(address, port, self.port):
            raise _refuse("the server answered on another port than the authorized one; nothing was changed")

    def verify(self, conn) -> None:
        """Read-only, on the connection that is about to mutate: the target and this run's ownership of it."""
        self.verify_target(conn)
        if _database_owner(conn) != self.token:
            raise _refuse(f"{self.database} is not owned by this test run; nothing was changed")

    def engine(self, **kw):
        return create_engine(self.url, **kw)


def _require_privileges(conn) -> None:
    superuser, recovering = conn.execute(text(
        "select (select rolsuper from pg_roles where rolname = current_user), pg_is_in_recovery()")).one()
    if not superuser or recovering:
        raise _refuse("the role must be a superuser on a writable server (the fixtures bypass retention triggers "
                      "and record back-dated boundaries); nothing was changed")


def _database_owner(conn) -> str | None:
    """The owner token stored on the current database (catalog read: sessions opened before the claim
    do not see the new setting through current_setting)."""
    rows = conn.execute(text(
        "select unnest(s.setconfig) from pg_db_role_setting s join pg_database d on d.oid = s.setdatabase"
        " where d.datname = current_database() and s.setrole = 0")).scalars().all()
    prefix = OWNER_SETTING + "="
    return next((r[len(prefix):] for r in rows if r.startswith(prefix)), None)


def owned_target() -> OwnedTarget:
    """Authorize, verify and (first time) claim the runner-provisioned database; refuse anything else."""
    try:
        target, authorization = target_checks.validated_target(require_scratch_database_url())
    except CertificationSafetyError as exc:              # the harness gate, unchanged
        raise _refuse(str(exc)) from None
    except target_checks.EvaluationTargetError as exc:
        if target_checks.RUNNER_AUTHORIZATION_ENV in str(exc):
            raise _refuse(f"direct execution is not authorized - these tests run only in a database provisioned by "
                          f"{target_checks.RUNNER}, which issues {target_checks.RUNNER_AUTHORIZATION_ENV} for exactly "
                          "that database; nothing was connected or written") from None
        raise _refuse(str(exc)) from None
    server = os.environ.get(PARTITION_SERVER, "")
    if not server:
        raise _refuse(f"{PARTITION_SERVER} is missing: {target_checks.RUNNER} issues it with the authorization; "
                      "nothing was connected or written")
    owned = OwnedTarget(database=target.database, port=target.port,
                        url=target.render_as_string(hide_password=False), authorization=authorization,
                        token=_OWNER_TOKEN, server=server)
    engine = create_engine(owned.url)
    try:
        with engine.connect() as conn:
            with conn.begin():                           # one transaction: any refusal rolls the claim back
                owned.verify_target(conn)                # every target check, before the first mutation
                if owned.database not in _CLAIMED:
                    conn.execute(text("select pg_advisory_xact_lock(:k)"), {"k": _CLAIM_LOCK_KEY})
                    try:
                        target_checks.require_fresh(conn)
                    except target_checks.EvaluationTargetError as exc:
                        raise _refuse(str(exc)) from None
                    quoted = conn.execute(text("select quote_ident(current_database())")).scalar_one()
                    conn.exec_driver_sql(f"alter database {quoted} set {OWNER_SETTING} = '{owned.token}'")
                owned.verify(conn)                       # the target again, and the ownership just written
            _CLAIMED.add(owned.database)
    finally:
        engine.dispose()
    return owned


def guarded_rollback_drop(conn, owned: OwnedTarget) -> None:
    """The destructive rollback, only in the owned database, checked on the connection that runs it."""
    owned.verify(conn)
    conn.exec_driver_sql(script_body(ROLLBACK_DROP))


def guarded_rollback_retain(conn, owned: OwnedTarget) -> None:
    owned.verify(conn)
    conn.exec_driver_sql(script_body(ROLLBACK_RETAIN))


def unique_name(prefix: str) -> str:
    """A scratch object name that cannot collide with an existing object (always created with plain CREATE)."""
    return f"{prefix}_{secrets.token_hex(6)}"


TRIGGER_STATE = (
    "select t.tgname, t.tgenabled from pg_trigger t join pg_class c on c.oid = t.tgrelid"
    " where c.relname in ('command_requests', 'command_ledger_boundaries', 'command_request_resolutions')"
    " and not t.tgisinternal order by 1")


class Ledger:
    """A handle on this test's own ledger, in the database this process owns, with this test's accounts."""

    def __init__(self, owned: OwnedTarget):
        if not isinstance(owned, OwnedTarget):
            raise _refuse("a ledger handle needs a target verified and claimed by owned_target()")
        self.owned = owned
        self.url = owned.url
        self.engine = owned.engine(pool_size=10, max_overflow=10)
        tag = uuid.uuid4().hex[:10]
        with self.engine.begin() as c:                  # one transaction: an interruption leaves no account
            owned.verify(c)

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
            # The one boundary of the ledger this fixture just created; set_boundary may move only it.
            self.generation = c.execute(text(
                "select min(id) from command_ledger_boundaries having count(*) = 1"
                " and bool_and(reason = 'ledger_created' and recorded_by is null)")).scalar()
        self.accounts = [self.acct, self.other, self.mgr, self.admin, self.former]
        self._backups: dict[str, tuple[int, dict[str, int]]] = {}   # name -> (schema oid, {table: oid})

    # ------------------------------------------------------------------ lifecycle
    def cleanup(self) -> None:
        """Nothing is deleted: the next test's fixture disposes of this ledger, the runner of the database."""
        self.engine.dispose()

    def privileged(self, conn) -> None:
        """Re-verify the owned target on the connection that is about to run a privileged statement."""
        self.owned.verify(conn)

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
        """Setup only: move the first boundary of this fixture's own ledger to `at_sql` (its identity kept),
        bypassing the append-only trigger for this transaction only. Refused once the ledger holds any other
        boundary. Production records boundaries through command_ledger_record_boundary."""
        with self.engine.begin() as c:
            self.privileged(c)
            c.execute(text("set local session_replication_role = replica"))
            moved = c.execute(text(
                f"update command_ledger_boundaries set recorded_at = {at_sql} where id = :g"
                " and (select count(*) from command_ledger_boundaries) = 1 returning recorded_at"),
                {"g": self.generation}).scalar()
            if self.generation is None or moved is None:
                raise _refuse("set_boundary moves only the single first boundary of the fixture's own ledger; "
                              "existing boundaries were kept")
            return moved

    def backdated_row(self, rid, issued_ms: int, load=LOAD_ID):
        """Setup only: a completed command row admitted in the past. The stamp trigger is disabled and
        re-enabled inside one transaction, so a failure anywhere rolls both back (P3-01)."""
        with self.engine.begin() as c:
            self.privileged(c)
            c.execute(text("alter table command_requests disable trigger trg_command_requests_stamp"))
            c.execute(text(
                "insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, issued_at,"
                " created_at, command, hash_version, request_hash, result, completed_at) values ('load', :l, :a,"
                " :r, to_timestamp(:ms / 1000.0), to_timestamp(:ms / 1000.0), :cmd, 1, :h, '{\"n\": 5}'::jsonb,"
                " now())"), {"l": load, "a": self.acct, "r": rid, "ms": issued_ms, "cmd": CMD, "h": H})
            c.execute(text("set constraints all immediate"))   # run the deferred completion check now, so the
            c.execute(text("alter table command_requests enable trigger trg_command_requests_stamp"))  # table can change

    def trigger_state(self) -> dict[str, str]:
        with self.engine.connect() as c:
            return dict(c.execute(text(TRIGGER_STATE)).all())

    # ------------------------------------------------------------------ supported restore
    LEDGER_TABLES = ("command_ledger_boundaries", "command_requests", "command_request_resolutions")

    def backup_in_place(self) -> str:
        """Copy the ledger into a new, uniquely named schema (plain CREATE: never replaces an existing one).
        The handle records the schema's oid and its three tables' oids: the backup's identity."""
        schema = unique_name("m01_backup")
        with self.engine.begin() as c:
            self.privileged(c)
            c.execute(text(f"create schema {schema}"))
            for table in self.LEDGER_TABLES:
                c.execute(text(f"create table {schema}.{table} as select * from {table}"))
            oid = c.execute(text("select oid::bigint from pg_namespace where nspname = :s"), {"s": schema}).scalar_one()
            tables = dict(c.execute(text(
                "select relname, oid::bigint from pg_class where relnamespace = :n and relkind = 'r'"), {"n": oid}).all())
        self._backups[schema] = (oid, tables)
        return schema

    def restore_in_place(self, schema: str, lock_timeout: str | None = None) -> None:
        """A privileged in-place data restore into the same tables (triggers off), as section 4.12 step 3,
        from the backup this handle made; then that backup, and only it, is removed.

        The name proves nothing (LC-01B.3A-R2), and an oid checked once can be replaced before it is used
        (LC-01B.3A-R3). So, before the ledger is touched, this transaction pins the exact backup: it renames the
        schema found by its recorded oid to a fresh name, an uncommitted update of that catalog row that no other
        session can rename, drop or replace until this transaction ends, and checks the oid behind the new name;
        then it locks the three backup tables and checks their recorded oids. Every read and drop afterwards goes
        through the pinned name. Any mismatch, or any failure, rolls the whole transaction back: the ledger and
        the backup are left exactly as they were, and the backup stays restorable."""
        if schema not in self._backups:
            raise _refuse("restore_in_place restores only a backup this ledger handle made; nothing was changed")
        oid, tables = self._backups[schema]
        with self.engine.begin() as c:
            self.privileged(c)
            if lock_timeout:
                c.execute(text(f"set local lock_timeout = '{lock_timeout}'"))
            current = c.execute(text("select quote_ident(nspname) from pg_namespace where oid = :o"), {"o": oid}).scalar()
            if current is None:
                raise _refuse(f"{schema} is no longer the backup this ledger handle made; nothing was changed")
            pinned = unique_name("m01_restoring")
            c.execute(text(f"alter schema {current} rename to {pinned}"))
            if c.execute(text("select oid::bigint from pg_namespace where nspname = :p"), {"p": pinned}).scalar() != oid:
                raise _refuse(f"{schema} is no longer the backup this ledger handle made; nothing was changed")
            for table in self.LEDGER_TABLES:
                c.execute(text(f"lock table {pinned}.{table} in access exclusive mode"))
            live = dict(c.execute(text(
                "select relname, oid::bigint from pg_class where relnamespace = :n and relkind = 'r'"
                " and relname = any(:t)"), {"n": oid, "t": list(self.LEDGER_TABLES)}).all())
            if live != {t: tables[t] for t in self.LEDGER_TABLES}:
                raise _refuse(f"{schema}'s tables are no longer the ones this ledger handle made; nothing was changed")
            c.execute(text("set local session_replication_role = replica"))
            c.execute(text("truncate command_request_resolutions, command_requests, command_ledger_boundaries"))
            for table in self.LEDGER_TABLES:
                c.execute(text(f"insert into {table} overriding system value select * from {pinned}.{table}"))
            c.execute(text("drop table " + ", ".join(f"{pinned}.{t}" for t in self.LEDGER_TABLES)))
            try:                                    # only an empty schema is removed; anything another session
                with c.begin_nested():              # put in it is kept, under its original name when that is free
                    c.execute(text(f"drop schema {pinned}"))
            except Exception:  # noqa: BLE001 - dependent objects
                try:
                    with c.begin_nested():
                        c.execute(text(f"alter schema {pinned} rename to {schema}"))
                except Exception:  # noqa: BLE001 - the original name was taken meanwhile: keep the pinned name
                    pass
        del self._backups[schema]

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
        ready = threading.Event()

        def run():
            with self.engine.connect() as c:
                c.execute(text(f"set application_name = '{label}'"))
                out["pid"] = c.execute(text("select pg_backend_pid()")).scalar_one()
                c.commit()
                ready.set()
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
        ready.wait(10)
        if wait:
            out["waited"] = self.wait_for_lock(out.get("pid"))
        return thread, out

    def wait_for_lock(self, pid: int | None, timeout: float = 10.0) -> bool:
        """True once backend `pid`, in this test's database, is observed waiting on a heavyweight lock held by
        another backend (P3-02: observed, never assumed after a fixed delay)."""
        if pid is None:
            return False
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.scalar("select count(*) from pg_stat_activity where pid = :p and datname = current_database()"
                           " and wait_event_type = 'Lock' and cardinality(pg_blocking_pids(:p)) > 0", p=pid):
                return True
            time.sleep(0.005)
        return False

    def wait_for_exit(self, pid: int, timeout: float = 10.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.scalar("select count(*) from pg_stat_activity where pid = :p", p=pid):
                return True
            time.sleep(0.005)
        return False

    def open_original(self, rid):
        """An original claim admitted and left uncommitted (it holds the unique key)."""
        conn = self.engine.connect()
        tx = conn.begin()
        conn.execute(text("select * from command_request_claim(:a, :r, :cmd, 1::smallint, :h, 'load', :l)"),
                     {"a": self.acct, "r": rid, "cmd": CMD, "h": H, "l": LOAD_ID})
        return conn, tx

    def finish_original(self, conn, tx, rid, commit: bool):
        if commit:
            conn.execute(text("update command_requests set result = '{\"n\": 8}'::jsonb,"
                              " completed_at = clock_timestamp() where request_id = :r"), {"r": rid})
            tx.commit()
        else:
            tx.rollback()
        conn.close()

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


def open_ledger(*, history_from: str | None = "now() - interval '60 days'"):
    """Fixture body: in the database this process owns, replace the previous test's ledger with a fresh one,
    create this test's accounts and start history at `history_from`. Every step is safe to interrupt: the
    next call re-verifies ownership and re-applies whatever is missing."""
    owned = owned_target()
    reset_scratch_schema(owned.url)               # the runner applies anything missing (idempotent)
    engine = owned.engine()
    try:
        with engine.begin() as c:
            guarded_rollback_drop(c, owned)       # the previous test's ledger, in this process's own database
    finally:
        engine.dispose()
    reset_scratch_schema(owned.url)               # the runner re-applies M-01: one ledger_created boundary
    ledger = Ledger(owned)
    if history_from:
        ledger.set_boundary(history_from)
    return ledger
