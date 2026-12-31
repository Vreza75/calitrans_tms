"""M-01 (LC-01B.3A-R1): database targeting, ownership and sentinel preservation.

Regressions for the independent review of PR #43:

- P2-01: authorizing one database can never permit mutation of another. Two
  isolated synthetic databases: the runner-provisioned database this module
  owns (A) and a second one (B) the test creates beside it, named under A's
  runner prefix so the runner's leftover check would catch it, and dropped
  afterwards. Every re-routing attempt is refused and B is unchanged;
- P2-02: the destructive fixtures run only in an exclusively owned database.
  Populated, unlabelled or otherwise owned targets are refused, unrelated
  ledger rows, existing backup schemas and tables, and existing boundary
  identities survive, the destructive rollback refuses outside the owned
  database, and interrupted fixture preparation leaves nothing behind;
- P3-01: the back-dated-row fixture leaves every M-01 trigger enabled and the
  session settings at their defaults after success and after failure, and
  verify_schema reports a disabled expected trigger.

Regressions for the R1 certification (LC-01B.3A-R2):

- P2-01: a container's published port is accepted, because the runner verified
  that very server; any other effective server, or a missing one, is refused
  before anything is committed: no ownership setting, no object;
- P3-01 (R3): the backup's identity is pinned for the whole restore, so a
  session that drops, renames or replaces it while the restore waits is
  refused, nothing unrelated is restored or deleted, and a failed restore
  leaves the ledger and the backup as they were;
- P3-01: a backup is restored, and removed, only by the ledger handle that made
  it. An unrelated schema with the same prefix, another handle's backup and a
  re-created schema of the same name are refused and survive.
"""
from __future__ import annotations

import dataclasses
import hashlib
import io
import os
import secrets
import threading
import time
from contextlib import redirect_stdout

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from evaluation.inbox_eval.database_target import RUNNER_AUTHORIZATION_ENV, RUNNER_LABEL_PREFIX
from scripts.certify_partitioned import PARTITION_SERVER, server_identity
from tests.integration.operations_inbox import m01_support
from tests.integration.operations_inbox.m01_support import (
    CMD,
    H,
    LOAD_ID,
    Ledger,
    TargetRefused,
    guarded_rollback_drop,
    ms_ago,
    open_ledger,
    owned_target,
    sqlstate,
    uuid7,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

URL_VAR, IDENTITY_VAR = "INBOX_CERTIFICATION_DATABASE_URL", "INBOX_CERTIFICATION_DATABASE_IDENTITY"


def label(authorization: str) -> str:
    return RUNNER_LABEL_PREFIX + hashlib.sha256(authorization.encode()).hexdigest()


@pytest.fixture
def owned():
    return owned_target()


@pytest.fixture
def ledger():
    handle = open_ledger()
    yield handle
    handle.cleanup()


class Other:
    """Database B: created beside the owned database A, removed afterwards."""

    def __init__(self, owned):
        self.name = f"{owned.database}_x{secrets.token_hex(3)}"
        self.admin = owned.engine(isolation_level="AUTOCOMMIT")
        with self.admin.connect() as c:
            c.exec_driver_sql(f'create database "{self.name}" template template0')
        parsed = make_url(owned.url)
        self.url = parsed.set(database=self.name).render_as_string(hide_password=False)
        self.identity = f"{parsed.host}:{parsed.port}/{self.name}"
        self.engine = create_engine(self.url)

    def populate(self):
        """B as a used database: M-01 installed, a committed ledger row of an unrelated account, a second
        boundary, a backup schema and a scratch-named table, all of which must survive."""
        from scripts.run_migrations import run
        with redirect_stdout(io.StringIO()):
            assert run(self.url) == 0
        with self.engine.begin() as c:
            manager = c.execute(text(
                "insert into app_users (email, display_name, password_hash, role, is_active)"
                " values ('unrelated-manager@example.test', 'Unrelated', 'x', 'manager', true) returning id")).scalar_one()
            c.execute(text("set local session_replication_role = replica"))
            issued = ms_ago(60)
            c.execute(text(
                "insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, issued_at, created_at,"
                " command, hash_version, request_hash, result, completed_at) values ('load', :l, :a, :r,"
                " to_timestamp(:ms / 1000.0), to_timestamp(:ms / 1000.0), :cmd, 1, :h, '{\"unrelated\": true}'::jsonb,"
                " now())"), {"l": LOAD_ID, "a": manager, "r": uuid7(issued), "ms": issued, "cmd": CMD, "h": H})
        with self.engine.begin() as c:
            c.execute(text("select * from command_ledger_record_boundary(:m, 'restore', 'unrelated boundary')"),
                      {"m": manager})
            c.execute(text("create schema m01_backup; create table m01_backup.command_requests (v text);"
                           " insert into m01_backup.command_requests values ('keep');"
                           " create table m01_outbox (v text); insert into m01_outbox values ('keep')"))
        return self

    def set_label(self, authorization: str):
        with self.admin.connect() as c:
            c.execute(text(f'comment on database "{self.name}" is :l'), {"l": label(authorization)})

    def snapshot(self):
        with self.engine.connect() as c:
            exists = c.execute(text("select to_regclass('command_requests') is not null")).scalar_one()
            return {
                "ledger": [tuple(r) for r in c.execute(text(
                    "select id, account_id, request_id, result::text from command_requests order by id"))] if exists else None,
                "boundaries": [tuple(r) for r in c.execute(text(
                    "select id, recorded_at, reason, recorded_by from command_ledger_boundaries order by id"))] if exists else None,
                "backup": c.execute(text("select string_agg(v, ',') from m01_backup.command_requests")).scalar()
                if c.execute(text("select to_regclass('m01_backup.command_requests') is not null")).scalar_one() else None,
                "outbox": c.execute(text("select string_agg(v, ',') from m01_outbox")).scalar()
                if c.execute(text("select to_regclass('m01_outbox') is not null")).scalar_one() else None,
                "settings": c.execute(text("select count(*) from pg_db_role_setting s join pg_database d"
                                           " on d.oid = s.setdatabase where d.datname = current_database()")).scalar_one(),
                "relations": c.execute(text("select count(*) from pg_class where relnamespace = 'public'::regnamespace"
                                            )).scalar_one(),
            }

    def close(self):
        self.engine.dispose()
        with self.admin.connect() as c:
            c.exec_driver_sql(f'drop database if exists "{self.name}" with (force)')
        self.admin.dispose()


@pytest.fixture
def other(owned):
    database = Other(owned)
    yield database
    database.close()


def point_at(monkeypatch, url, identity, authorization):
    monkeypatch.setenv(URL_VAR, url)
    monkeypatch.setenv("MIGRATION_TEST_DATABASE_URL", url)
    monkeypatch.setenv(IDENTITY_VAR, identity)
    monkeypatch.setenv(RUNNER_AUTHORIZATION_ENV, authorization)


# ------------------------------------------------------------------------------------------------------ P2-01
def test_the_owned_target_is_the_authorized_database(owned):
    assert owned.database == make_url(os.environ[URL_VAR]).database
    assert os.environ[RUNNER_AUTHORIZATION_ENV].startswith(owned.database + ":")
    engine = owned.engine()
    with engine.connect() as c:
        owned.verify(c)                                   # identity, label, privileges and ownership
    engine.dispose()


def test_a_dbname_parameter_would_reroute_the_connection_and_is_refused(owned, other, monkeypatch):
    """The reviewed guard accepted this URL; the connection it names really lands in B."""
    other.populate()
    before = other.snapshot()
    rerouted = f"{owned.url}?dbname={other.name}"
    probe = create_engine(rerouted)
    with probe.connect() as c:
        assert c.execute(text("select current_database()")).scalar_one() == other.name
    probe.dispose()
    point_at(monkeypatch, rerouted, os.environ[IDENTITY_VAR], os.environ[RUNNER_AUTHORIZATION_ENV])
    with pytest.raises(TargetRefused, match="dbname"):
        open_ledger()
    assert other.snapshot() == before


@pytest.mark.parametrize("case", ["host parameter", "options parameter", "A's authorization for B",
                                  "forged authorization for B", "identity of A for B"])
def test_authorizing_one_database_never_permits_mutating_the_other(owned, other, monkeypatch, case):
    other.populate()
    before = other.snapshot()
    a_identity, a_authorization = os.environ[IDENTITY_VAR], os.environ[RUNNER_AUTHORIZATION_ENV]
    forged = f"{other.name}:{secrets.token_hex(32)}"
    url, identity, authorization = {
        "host parameter": (f"{owned.url}?host=/tmp", a_identity, a_authorization),
        "options parameter": (f"{owned.url}?options=-csearch_path%3Dpublic", a_identity, a_authorization),
        "A's authorization for B": (other.url, other.identity, a_authorization),
        "forged authorization for B": (other.url, other.identity, forged),
        "identity of A for B": (other.url, a_identity, forged),
    }[case]
    point_at(monkeypatch, url, identity, authorization)
    with pytest.raises(TargetRefused):
        open_ledger()
    assert other.snapshot() == before


@pytest.mark.parametrize("variable", ["PGDATABASE", "PGSERVICE", "PGOPTIONS", "PGHOSTADDR"])
def test_libpq_routing_variables_are_refused(owned, other, monkeypatch, variable):
    other.populate()
    before = other.snapshot()
    monkeypatch.setenv(variable, other.name if variable == "PGDATABASE" else "x")
    with pytest.raises(TargetRefused, match=variable):
        owned_target()
    assert other.snapshot() == before


def test_direct_execution_without_the_runners_authorization_is_refused(owned, monkeypatch):
    monkeypatch.delenv(RUNNER_AUTHORIZATION_ENV)
    with pytest.raises(TargetRefused, match="direct execution is not authorized"):
        open_ledger()


# ------------------------------------------------------------------------------------- P2-01, R1 certification
def test_a_published_container_port_is_accepted_only_as_the_verified_server(owned):
    """Under scripts/certify_expanded_suite.sh the URL's port is Docker's random one and the server's is 5432."""
    engine = owned.engine()
    with engine.connect() as c:
        identity, address, port = server_identity(c)
        owned.verify(c)
    engine.dispose()
    assert identity == os.environ[PARTITION_SERVER] == owned.server
    assert port == owned.port or address not in ("127.0.0.1", "::1")


def fresh_labelled(other, monkeypatch):
    """B as a database this run could rightfully claim: fresh, labelled and authorized."""
    authorization = f"{other.name}:{secrets.token_hex(32)}"
    other.set_label(authorization)
    point_at(monkeypatch, other.url, other.identity, authorization)
    return other.snapshot()


@pytest.mark.parametrize("case", ["missing", "another cluster", "another address", "another port"])
def test_an_unverified_server_is_refused_with_no_ownership_committed(owned, other, monkeypatch, case):
    before = fresh_labelled(other, monkeypatch)
    assert before["settings"] == 0
    system, _, endpoint = owned.server.partition("@")
    address, _, port = endpoint.rpartition(":")
    monkeypatch.setenv(PARTITION_SERVER, {
        "missing": "", "another cluster": f"{int(system) + 1}@{endpoint}", "another address": f"{system}@10.9.8.7:{port}",
        "another port": f"{system}@{address}:{int(port) - 1}"}[case])
    with pytest.raises(TargetRefused, match="is missing" if case == "missing" else "another server"):
        open_ledger()
    assert other.snapshot() == before and other.name not in m01_support._CLAIMED
    monkeypatch.setenv(PARTITION_SERVER, owned.server)       # the control: only the server check refused it
    assert owned_target().database == other.name and other.snapshot()["settings"] == 1


def test_an_undeclared_port_translation_on_a_loopback_server_is_refused(owned, other, monkeypatch):
    before = fresh_labelled(other, monkeypatch)
    monkeypatch.setattr(m01_support, "server_identity", lambda conn: (owned.server, "127.0.0.1", owned.port + 1))
    with pytest.raises(TargetRefused, match="another port"):
        open_ledger()
    assert other.snapshot() == before


@pytest.mark.parametrize("failing", ["_require_privileges", "_database_owner"])
def test_a_refusal_at_any_check_commits_no_ownership(owned, other, monkeypatch, failing):
    before = fresh_labelled(other, monkeypatch)
    real = getattr(m01_support, failing)

    def refused(conn):
        if failing == "_database_owner":
            assert real(conn) == m01_support._OWNER_TOKEN    # the very last check: the claim is written, uncommitted
        raise TargetRefused("refused by the test")

    monkeypatch.setattr(m01_support, failing, refused)
    with pytest.raises(TargetRefused, match="refused by the test"):
        owned_target()
    assert other.snapshot() == before and other.name not in m01_support._CLAIMED


# ------------------------------------------------------------------------------------------------------ P2-02
def test_a_populated_runner_labelled_database_is_refused_and_untouched(owned, other, monkeypatch):
    other.populate()
    authorization = f"{other.name}:{secrets.token_hex(32)}"
    other.set_label(authorization)                       # as if the runner had provisioned it, then it was used
    before = other.snapshot()
    point_at(monkeypatch, other.url, other.identity, authorization)
    with pytest.raises(TargetRefused, match="not fresh"):
        open_ledger()
    after = other.snapshot()
    assert after == before
    assert after["ledger"][0][3] == '{"unrelated": true}' and len(after["boundaries"]) == 2
    assert after["backup"] == "keep" and after["outbox"] == "keep"


def test_a_database_owned_by_another_run_is_refused(owned, other, monkeypatch):
    authorization = f"{other.name}:{secrets.token_hex(32)}"
    other.set_label(authorization)
    point_at(monkeypatch, other.url, other.identity, authorization)
    claimed = owned_target()                             # fresh and labelled: claimed by this run
    assert claimed.database == other.name and other.snapshot()["settings"] == 1
    monkeypatch.setattr(m01_support, "_OWNER_TOKEN", secrets.token_hex(16))   # another run, another process
    monkeypatch.setattr(m01_support, "_CLAIMED", set())
    with pytest.raises(TargetRefused, match="not fresh"):
        owned_target()
    with other.engine.connect() as c:                    # a stale proof from the other run is refused too
        with pytest.raises(TargetRefused, match="not owned by this test run"):
            dataclasses.replace(claimed, token=m01_support._OWNER_TOKEN).verify(c)


def test_the_destructive_rollback_refuses_outside_the_owned_database(owned, other, ledger):
    other.populate()
    before = other.snapshot()
    with other.engine.connect() as c:                    # the owned proof presented on B's connection
        with pytest.raises(TargetRefused, match="different database"):
            with c.begin():
                guarded_rollback_drop(c, owned)
    assert other.snapshot() == before
    stale = dataclasses.replace(owned, token=secrets.token_hex(16))
    with ledger.engine.connect() as c:                   # in A, without this run's ownership
        with pytest.raises(TargetRefused, match="not owned by this test run"):
            with c.begin():
                guarded_rollback_drop(c, stale)
    assert ledger.scalar("select to_regclass('command_requests') is not null")


def test_unrelated_committed_ledger_rows_survive_the_fixtures(ledger):
    with ledger.engine.begin() as c:
        unrelated = c.execute(text(
            "insert into app_users (email, display_name, password_hash, role, is_active)"
            f" values ('unrelated-{secrets.token_hex(4)}@example.test', 'Unrelated', 'x', 'dispatcher', true)"
            " returning id")).scalar_one()
    rid = uuid7()
    ledger.claim(rid, account=unrelated)
    def rows():
        return ledger.scalar("select count(*) from command_requests where account_id = :a", a=unrelated)
    backup = ledger.backup_in_place()
    ledger.restore_in_place(backup)                      # the restore helper keeps every row
    assert rows() == 1
    ledger.cleanup()
    assert rows() == 1                                   # cleanup deletes nothing
    assert ledger.claim(rid, account=unrelated)[0] == "replay"


def test_existing_backup_schemas_and_scratch_tables_are_never_replaced(ledger):
    with ledger.engine.begin() as c:
        c.execute(text("create schema if not exists m01_backup"))
        c.execute(text("create table m01_backup.sentinel_r1 (v text); insert into m01_backup.sentinel_r1 values ('keep')"))
        for table in ("m01_business", "m01_audit", "m01_outbox"):
            c.execute(text(f"create table if not exists {table}_sentinel_r1 (v text)"))
            c.execute(text(f"insert into {table}_sentinel_r1 values ('keep')"))
    backup = ledger.backup_in_place()
    assert backup.startswith("m01_backup_") and backup != "m01_backup"
    ledger.restore_in_place(backup)
    with pytest.raises(TargetRefused):
        ledger.restore_in_place("m01_backup")            # only a backup this handle made
    assert ledger.scalar("select string_agg(v, ',') from m01_backup.sentinel_r1") == "keep"
    for table in ("m01_business", "m01_audit", "m01_outbox"):
        assert ledger.scalar(f"select string_agg(v, ',') from {table}_sentinel_r1") == "keep"
    assert ledger.scalar("select to_regclass(:s) is null", s=f"{backup}.command_requests")


def test_existing_boundary_identities_are_kept(ledger):
    assert ledger.record(ledger.mgr, note="r1 sentinel one")[1] is None
    assert ledger.record(ledger.admin, note="r1 sentinel two")[1] is None
    def identities():
        with ledger.engine.connect() as c:
            return [tuple(r) for r in c.execute(text(
                "select id, recorded_at, reason, recorded_by, note from command_ledger_boundaries order by id"))]
    before = identities()
    assert len(before) == 3
    with pytest.raises(TargetRefused, match="existing boundaries were kept"):
        ledger.set_boundary("now() - interval '90 days'")
    backup = ledger.backup_in_place()
    ledger.restore_in_place(backup)
    assert identities() == before
    ledger.cleanup()
    assert identities() == before


def test_interrupted_fixture_preparation_leaves_nothing_behind(owned, monkeypatch):
    calls = []
    real_reset = m01_support.reset_scratch_schema

    def interrupted(url):
        calls.append(url)
        if len(calls) == 2:                              # after the previous ledger was removed
            raise RuntimeError("interrupted fixture preparation")
        return real_reset(url)

    monkeypatch.setattr(m01_support, "reset_scratch_schema", interrupted)
    with pytest.raises(RuntimeError, match="interrupted"):
        open_ledger()
    monkeypatch.setattr(m01_support, "reset_scratch_schema", real_reset)
    engine = owned.engine()
    with engine.connect() as c:
        assert c.execute(text("select to_regclass('command_requests') is null")).scalar_one()   # mid-preparation
        accounts = c.execute(text("select count(*) from app_users")).scalar_one()
    engine.dispose()
    ledger = open_ledger()                               # the next preparation re-verifies and recovers
    try:
        assert ledger.scalar("select count(*) from app_users") == accounts + 5
        assert ledger.boundary_count() == 1 and set(ledger.trigger_state().values()) == {"O"}
        with ledger.engine.connect() as c:
            ledger.owned.verify(c)                       # still this run's database
    finally:
        ledger.cleanup()


# ------------------------------------------------------------------------------------- P3-01, R1 certification
def schema_contents(ledger, schema):
    with ledger.engine.connect() as c:
        return {t: [tuple(r) for r in c.execute(text(f"select * from {schema}.{t} order by 1"))]
                for t in (*Ledger.LEDGER_TABLES, "sentinel")
                if c.execute(text("select to_regclass(:n) is not null"), {"n": f"{schema}.{t}"}).scalar_one()}


def ledger_contents(ledger):
    return schema_contents(ledger, "public")


def test_a_valid_owned_backup_is_restored_once_and_removed(ledger):
    rid = uuid7()
    ledger.set_boundary("now() - interval '1 hour'")
    ledger.claim(rid)
    before = ledger_contents(ledger)
    backup = ledger.backup_in_place()
    ledger.claim(uuid7())                                # after the backup: the restore takes it away
    ledger.restore_in_place(backup)
    assert ledger_contents(ledger) == before and ledger.claim(rid)[0] == "replay"
    assert ledger.scalar("select to_regnamespace(:s) is null", s=backup)
    with pytest.raises(TargetRefused, match="only a backup this ledger handle made"):
        ledger.restore_in_place(backup)


def test_an_unrelated_schema_with_the_backup_prefix_is_refused_and_survives(ledger):
    unrelated = m01_support.unique_name("m01_backup")    # indistinguishable by name, with the same tables
    ledger.claim(uuid7())
    with ledger.engine.begin() as c:
        c.execute(text(f"create schema {unrelated}"))
        for table in Ledger.LEDGER_TABLES:
            c.execute(text(f"create table {unrelated}.{table} as select * from {table}"))
        c.execute(text(f"create table {unrelated}.sentinel (v text)"))
        c.execute(text(f"insert into {unrelated}.sentinel values ('keep')"))
    own = ledger.backup_in_place()                       # having a backup of its own does not widen the permission
    ledger.claim(uuid7())
    schema, contents = schema_contents(ledger, unrelated), ledger_contents(ledger)
    with pytest.raises(TargetRefused, match="only a backup this ledger handle made"):
        ledger.restore_in_place(unrelated)
    assert schema_contents(ledger, unrelated) == schema and schema["sentinel"] == [("keep",)]
    assert ledger_contents(ledger) == contents and ledger.scalar("select to_regnamespace(:s) is not null", s=own)


def test_another_ledger_handles_backup_is_refused_and_survives(ledger):
    another = Ledger(ledger.owned)                       # the same run, the same database, another handle
    try:
        backup = another.backup_in_place()
        ledger.claim(uuid7())
        schema, contents = schema_contents(ledger, backup), ledger_contents(ledger)
        with pytest.raises(TargetRefused, match="only a backup this ledger handle made"):
            ledger.restore_in_place(backup)
        assert schema_contents(ledger, backup) == schema and ledger_contents(ledger) == contents
        another.restore_in_place(backup)                 # its own handle still can
        assert ledger.scalar("select to_regnamespace(:s) is null", s=backup)
    finally:
        another.cleanup()


def test_a_recreated_schema_of_the_same_name_is_refused_and_survives(ledger):
    backup = ledger.backup_in_place()
    with ledger.engine.begin() as c:
        c.execute(text(f"drop schema {backup} cascade"))
        c.execute(text(f"create schema {backup}"))
        c.execute(text(f"create table {backup}.sentinel (v text)"))
        c.execute(text(f"insert into {backup}.sentinel values ('keep')"))
    contents = ledger_contents(ledger)
    with pytest.raises(TargetRefused, match="no longer the backup"):
        ledger.restore_in_place(backup)
    assert schema_contents(ledger, backup) == {"sentinel": [("keep",)]} and ledger_contents(ledger) == contents


# ------------------------------------------------------------------------------------- P3-01, R2 certification
def hold_ledger_reader(ledger):
    """An open transaction that read the ledger: the restore's TRUNCATE waits for it."""
    conn = ledger.engine.connect()
    tx = conn.begin()
    conn.execute(text("select count(*) from command_requests"))
    return conn, tx, conn.execute(text("select pg_backend_pid()")).scalar_one()


def restore_in_background(ledger, backup, **kw):
    out: dict = {}

    def run():
        try:
            ledger.restore_in_place(backup, **kw)
            out["result"] = "restored"
        except Exception as exc:  # noqa: BLE001
            out["result"], out["error"] = "refused", exc
    thread = threading.Thread(target=run)
    thread.start()
    return thread, out


def waiting_on(ledger, blocker_pid, timeout=10.0) -> bool:
    """Observed, in this database, a backend waiting on a lock held by `blocker_pid`."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if ledger.scalar("select count(*) from pg_stat_activity where datname = current_database()"
                         " and wait_event_type = 'Lock' and :b = any(pg_blocking_pids(pid))", b=blocker_pid):
            return True
        time.sleep(0.005)
    return False


def restoring_leftovers(ledger):
    return ledger.scalar("select count(*) from pg_namespace where nspname like 'm01\\_restoring\\_%'")


@pytest.mark.parametrize("attack", ["drop and re-create", "rename away and re-create"])
def test_the_backup_cannot_be_replaced_while_the_restore_waits(ledger, attack):
    kept, lost = uuid7(), uuid7()
    ledger.claim(kept)
    backup = ledger.backup_in_place()
    ledger.claim(lost)                                   # absent from the genuine backup
    unrelated = m01_support.unique_name("m01_backup")    # an unrelated schema and sentinel nearby
    with ledger.engine.begin() as c:
        c.execute(text(f"create schema {unrelated}; create table {unrelated}.sentinel (v text);"
                       f" insert into {unrelated}.sentinel values ('keep')"))
    stage = m01_support.unique_name("m01_stage")         # the replacement, prepared beforehand: today's ledger,
    with ledger.engine.begin() as c:                     # in which `lost` survives, and a sentinel
        c.execute(text(f"create schema {stage}"))
        for table in Ledger.LEDGER_TABLES:
            c.execute(text(f"create table {stage}.{table} as select * from {table}"))
        c.execute(text(f"create table {stage}.sentinel (v text); insert into {stage}.sentinel values ('replacement')"))
    genuine, replacement = schema_contents(ledger, backup), schema_contents(ledger, stage)
    reader, rtx, reader_pid = hold_ledger_reader(ledger)
    try:
        thread, out = restore_in_background(ledger, backup)
        assert waiting_on(ledger, reader_pid), "the restore never waited on the ledger reader"
        with ledger.engine.connect() as a:               # touches only the two schemas, never the ledger
            a.execute(text("set lock_timeout = '1s'"))
            a.commit()
            with pytest.raises(Exception) as attempt:
                with a.begin():
                    if attack == "drop and re-create":
                        a.execute(text(f"drop schema {backup} cascade"))
                    else:
                        a.execute(text(f"alter schema {backup} rename to {backup}_moved"))
                    a.execute(text(f"alter schema {stage} rename to {backup}"))
        assert sqlstate(attempt.value) == "55P03"        # it waited on the pinned backup, then gave up
        assert thread.is_alive()
    finally:
        rtx.rollback()
        reader.close()
    thread.join(30)
    assert out["result"] == "restored", out
    assert ledger.rows_for(kept) == 1 and ledger.rows_for(lost) == 0          # the genuine backup, not the replacement
    assert ledger.scalar("select to_regnamespace(:s) is null", s=backup)
    assert ledger.scalar("select to_regnamespace(:s) is null", s=f"{backup}_moved")
    assert restoring_leftovers(ledger) == 0
    assert schema_contents(ledger, unrelated) == {"sentinel": [("keep",)]}
    assert schema_contents(ledger, stage) == replacement                       # the replacement, untouched
    assert ledger_contents(ledger)["command_requests"] == genuine["command_requests"]


def test_a_failed_restore_leaves_the_ledger_and_the_backup_as_they_were(ledger):
    ledger.claim(uuid7())
    backup = ledger.backup_in_place()
    ledger.claim(uuid7())
    contents, backup_contents = ledger_contents(ledger), schema_contents(ledger, backup)
    oid = ledger.scalar("select oid::bigint from pg_namespace where nspname = :s", s=backup)
    reader, rtx, reader_pid = hold_ledger_reader(ledger)
    try:
        thread, out = restore_in_background(ledger, backup, lock_timeout="300ms")
        thread.join(10)
    finally:
        rtx.rollback()
        reader.close()
    assert out["result"] == "refused" and sqlstate(out["error"]) == "55P03", out
    assert ledger_contents(ledger) == contents
    assert schema_contents(ledger, backup) == backup_contents and restoring_leftovers(ledger) == 0
    assert ledger.scalar("select oid::bigint from pg_namespace where nspname = :s", s=backup) == oid
    ledger.restore_in_place(backup)                      # still usable once the reader is gone
    assert ledger.scalar("select to_regnamespace(:s) is null", s=backup)
    assert ledger_contents(ledger)["command_requests"] == backup_contents["command_requests"]


def test_objects_another_session_added_to_the_backup_are_kept(ledger):
    backup = ledger.backup_in_place()
    with ledger.engine.begin() as c:
        c.execute(text(f"create table {backup}.sentinel (v text); insert into {backup}.sentinel values ('keep')"))
    ledger.restore_in_place(backup)
    assert schema_contents(ledger, backup) == {"sentinel": [("keep",)]} and restoring_leftovers(ledger) == 0


# ------------------------------------------------------------------------------------------------------ P3-01
def session_defaults(ledger):
    with ledger.engine.connect() as c:
        return c.execute(text("select current_setting('session_replication_role'), current_setting('lock_timeout')")
                         ).one()


def test_the_backdated_row_fixture_restores_its_trigger_after_success_and_failure(ledger):
    enabled = {name: "O" for name in ledger.trigger_state()}
    assert len(enabled) == 10
    rid = uuid7(ms_ago(30 * 3600))
    ledger.backdated_row(rid, ms_ago(30 * 3600))
    assert ledger.trigger_state() == enabled and tuple(session_defaults(ledger)) == ("origin", "0")
    with pytest.raises(Exception):
        ledger.backdated_row(rid, ms_ago(30 * 3600))     # the same id again: the insert fails mid-fixture
    assert ledger.trigger_state() == enabled and tuple(session_defaults(ledger)) == ("origin", "0")
    assert ledger.rows_for(rid) == 1
    assert ledger.claim_err(uuid7(ms_ago(30 * 3600))) == "P4E01"   # the stamp trigger is in force


def test_verify_schema_reports_a_disabled_expected_trigger(ledger):
    from scripts.verify_schema import verify
    with redirect_stdout(io.StringIO()) as healthy:
        assert verify(ledger.url) == 0
    with ledger.engine.begin() as c:
        ledger.privileged(c)
        c.execute(text("alter table command_requests disable trigger trg_command_requests_retained"))
    try:
        with redirect_stdout(io.StringIO()) as out:
            assert verify(ledger.url) == 1
        assert "trigger disabled: trg_command_requests_retained" in out.getvalue()
    finally:
        with ledger.engine.begin() as c:
            ledger.privileged(c)
            c.execute(text("alter table command_requests enable trigger trg_command_requests_retained"))
    assert "disabled" not in healthy.getvalue()
    assert ledger.trigger_state()["trg_command_requests_retained"] == "O"
