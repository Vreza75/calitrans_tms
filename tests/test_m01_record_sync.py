"""LC-01B.3A: the executable M-01 migration is the certified canonical SQL.

The canonical record (docs/architecture/LC_01B3_M01_REQUEST_LEDGER.md,
revision 8.2, certified in PR #42 at 9d01267, with the LC-01B.3A-R1 and R2 lock
changes to section 0) carries the forward SQL and both
rollback scripts in marked blocks. The committed migration file must carry
the forward SQL byte for byte as its only executable content, followed by the
two rollbacks as comments that uncomment to the canonical blocks exactly.
No database needed.
"""
from pathlib import Path

from scripts.run_migrations import MIGRATION_ORDER

ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = ROOT / "database" / "command_request_ledger_migration.sql"
MIGRATION = MIGRATION_PATH.read_text(encoding="utf-8")
RECORD = (ROOT / "docs" / "architecture" / "LC_01B3_M01_REQUEST_LEDGER.md").read_text(encoding="utf-8")
APPENDIX_MARKER = "\n\n-- Rollback (owner-approved only; never executed by the migration runner)."


def canonical(marker: str) -> str:
    after = RECORD[RECORD.index(f"<!-- m01:{marker} -->"):]
    start = after.index("```sql\n") + len("```sql\n")
    return after[start:after.index("\n```", start)]


def executable() -> str:
    return MIGRATION[: MIGRATION.index(APPENDIX_MARKER)]


def appendix() -> str:
    return MIGRATION[MIGRATION.index(APPENDIX_MARKER):]


def commented_block(name: str) -> str:
    lines = MIGRATION.splitlines()
    start, end = lines.index(f"-- {name}: begin"), lines.index(f"-- {name}: end")
    body = []
    for line in lines[start + 1:end]:
        assert line == "--" or line.startswith("-- "), line
        body.append(line[3:] if line.startswith("-- ") else "")
    return "\n".join(body)


def test_each_canonical_block_appears_exactly_once_in_the_record():
    for marker in ("forward", "rollback-retain", "rollback-drop"):
        assert RECORD.count(f"<!-- m01:{marker} -->") == 1, marker


def test_the_executable_sql_is_the_canonical_forward_sql_byte_for_byte():
    assert executable() == canonical("forward")


def test_everything_after_the_forward_sql_is_a_comment():
    for line in appendix().splitlines():
        assert line == "" or line.startswith("--"), line


def test_the_rollbacks_uncomment_to_the_canonical_blocks_exactly():
    assert commented_block("rollback-retain") == canonical("rollback-retain")
    assert commented_block("rollback-drop") == canonical("rollback-drop")


def test_the_runner_applies_m01_right_after_m02():
    position = MIGRATION_ORDER.index("command_request_ledger_migration.sql")
    assert MIGRATION_ORDER[position - 1] == "row_revision_migration.sql"
    assert MIGRATION_ORDER.index("app_users_migration.sql") < position


def test_the_sql_is_safe_for_the_runner_and_parameter_styles():
    # The runner sends the file through exec_driver_sql; no %-placeholders anywhere.
    assert "%" not in MIGRATION
    # The forward script registers nothing itself: the runner records the filename. It only locks the
    # tracking table (LC-01B.3A-R2), so that the runner's registration never waits for it.
    code = [line.split("--")[0].strip() for line in executable().splitlines()]
    assert [line for line in code if "schema_migrations" in line] == [
        "if to_regclass('schema_migrations') is not null then",
        "lock table schema_migrations in share row exclusive mode nowait;",
        "message = 'M-01: app_users, the retained ledger tables or schema_migrations were not available within ' || budget::text",
    ]


def test_the_certified_contract_markers_are_present():
    sql = executable()
    for marker in (
        "create table if not exists command_requests (",
        "create table if not exists command_ledger_boundaries (",
        "create table if not exists command_request_resolutions (",
        "account_id integer not null references app_users (id) on delete restrict",
        "aggregate_id bigint not null",
        "create or replace function command_request_claim(",
        "create or replace function command_request_close(",
        "create or replace function command_request_lookup(",
        "create or replace function command_ledger_record_boundary(",
        "create or replace function command_request_resolve(",
        "create or replace function command_request_enter_ledger() returns text",
        "create or replace function command_request_leave_ledger(p_prior text) returns void",
        "perform set_config('lock_timeout', '5s', true);",
        "lock table command_requests, command_request_resolutions in share mode nowait;",
        "raise exception using errcode = 'P4E16', message = 'read_committed_required';",
        # LC-01B.3A-R1 (P2-03): reapplication over a retained ledger takes its locks up front, all-or-nothing.
        "execute 'lock table ' || retained || ' in access exclusive mode nowait';",
        # LC-01B.3A-R2 (P2-02): any later lock wait, the runner's registration included, stays bounded.
        "perform set_config('lock_timeout', '30s', true);",
    ):
        assert sql.count(marker) >= 1, marker


def test_the_destructive_rollback_takes_its_deregistration_in_the_bounded_attempt():
    """LC-01B.3A-R3 (P2-03): schema_migrations and M-01's row are taken NOWAIT, all-or-nothing with app_users and
    the ledger tables, before any drop; the delete that deregisters M-01 comes last."""
    drop = canonical("rollback-drop")
    attempt = drop[drop.index("lock table app_users, command_requests"):drop.index("acquired := true;")]
    assert "lock table schema_migrations in share row exclusive mode nowait;" in attempt
    assert "where filename = 'command_request_ledger_migration.sql'\n                for update nowait;" in attempt
    assert "perform set_config('lock_timeout', '30s', true);" in drop
    assert drop.index("acquired := true;") < drop.index("drop table") < drop.index("delete from schema_migrations")
    assert canonical("rollback-retain").count("delete from schema_migrations") == 1   # the retaining rollback unchanged
