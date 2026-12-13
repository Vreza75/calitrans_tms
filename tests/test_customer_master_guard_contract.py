"""The customer-master guard the Inbox commands verify must be exactly the
one the migrations install (EI-1A review round 7)."""
import hashlib
import re
from pathlib import Path

from repositories import customer_confirmation_repo as repo

DATABASE = Path(__file__).resolve().parents[1] / "database"


def test_expected_guard_function_hash_matches_the_migration():
    sql = (DATABASE / "customer_master_lock_migration.sql").read_text(encoding="utf-8")
    body = re.search(r"create or replace function customer_master_write_guard\(\) returns trigger\s+"
                     r"language plpgsql as \$\$(.*?)\$\$;", sql, re.S).group(1)
    assert hashlib.sha256(body.encode("utf-8")).hexdigest() == repo.GUARD_FUNCTION_SHA256
    assert f"{repo.CUSTOMER_MASTER_LOCK[0]}, {repo.CUSTOMER_MASTER_LOCK[1]}" in body


def test_expected_trigger_matches_the_migrations():
    lock = (DATABASE / "customer_master_lock_migration.sql").read_text(encoding="utf-8")
    hardening = (DATABASE / "customer_master_guard_hardening_migration.sql").read_text(encoding="utf-8")
    assert "before insert or update of company_name or delete or truncate on customers" in lock
    assert "for each statement execute function customer_master_write_guard()" in lock
    assert repo.GUARD_TRIGGER_TYPE == 2 | 4 | 8 | 16 | 32          # statement-level, no ROW bit
    assert f"enable always trigger {repo.GUARD_TRIGGER}" in hardening
    assert "revoke truncate on table customers" in hardening
