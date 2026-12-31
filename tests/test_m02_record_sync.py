"""LC-01B.2-R3: the canonical M-02 record carries the forward and rollback
SQL exactly as committed in the migration file, so documentation and the
SQL that runs cannot drift apart. No database needed."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = (ROOT / "database" / "row_revision_migration.sql").read_text(encoding="utf-8")
RECORD = (ROOT / "docs" / "architecture" / "M02_ROW_REVISIONS.md").read_text(encoding="utf-8")


def _forward() -> str:
    return MIGRATION[: MIGRATION.index("-- Rollback (run only after")].rstrip()


def _rollback() -> str:
    lines = MIGRATION.splitlines()
    start, end = lines.index("-- begin;"), lines.index("-- commit;")
    return "\n".join(line[3:] if line.startswith("-- ") else line[2:] for line in lines[start : end + 1])


def test_record_carries_the_forward_sql_verbatim():
    assert "```sql\n" + _forward() + "\n```" in RECORD


def test_record_carries_the_rollback_sql_verbatim():
    assert "```sql\n" + _rollback() + "\n```" in RECORD


def test_both_directions_take_the_tables_all_or_nothing_without_blocking():
    statement = "lock table order_intake_drafts, order_intake, loads in access exclusive mode nowait;"
    assert _forward().count(statement) == 1
    assert _rollback().count(statement) == 1
    assert "exception when lock_not_available" in _forward() and "exception when lock_not_available" in _rollback()
    # No blocking table lock remains anywhere in the file.
    blocking = [line for line in MIGRATION.splitlines() if "lock table" in line.lower() and "nowait" not in line]
    assert blocking == [], blocking


def test_both_directions_enforce_one_budget_before_and_after_every_attempt():
    """LC-01B.2-R4: one budget from the transaction's start, elapsed time that
    never decreases, expiry checked before and after every attempt, and
    back-off sleeps capped at what remains."""
    for direction in (_forward(), _rollback()):
        block = direction[direction.index("do $$"):]
        block = block[: block.index("$$;", 5) + 3]
        assert block.count("exit when elapsed >= budget;") == 2
        assert block.count("elapsed := elapsed + greatest(tick - mark, interval '0');") == 2
        assert "mark timestamptz := now();" in block
        assert "perform pg_sleep(least(0.05, extract(epoch from budget - elapsed)));" in block
        assert "pg_sleep(0.05)" not in block
        # The first check precedes the lock attempt, the second follows it,
        # and success returns only after the second.
        first, attempt, second, success = (block.index("exit when elapsed >= budget;"),
                                           block.index("lock table"),
                                           block.rindex("exit when elapsed >= budget;"),
                                           block.index("if acquired then"))
        assert first < attempt < second < success
        assert "errcode = 'lock_not_available'" in block


def test_registration_is_in_the_same_attempt_and_later_waits_have_a_local_default():
    for direction, deregister in ((_forward(), False), (_rollback(), True)):
        attempt = direction.split("acquired := false;", 1)[1].split("acquired := true;", 1)[0]
        assert "lock table schema_migrations in share row exclusive mode nowait;" in attempt
        if deregister:
            assert ("perform 1 from schema_migrations where filename = 'row_revision_migration.sql' "
                    "for update nowait;") in " ".join(attempt.split())
        success = direction.split("if acquired then", 1)[1].split("return;", 1)[0]
        assert "if current_setting('lock_timeout') = '0' then" in success
        assert "perform set_config('lock_timeout', '30s', true);" in success
