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
