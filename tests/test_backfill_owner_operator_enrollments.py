"""Codex findings #6 (atomicity) and #7 (database safety) for
scripts/backfill_owner_operator_enrollments.py - pure validation/guard
logic, no real database needed (that's covered by the manifest's own
real-QA exercise in tests/integration/test_owner_operator_enrollment_application.py
and the 10D-1C QA session)."""
from __future__ import annotations

import csv
from pathlib import Path

import pytest

from scripts.backfill_owner_operator_enrollments import _require_verified_qa_target, run

_COLUMNS = (
    "drivers_id,driver_name,calitrans_driver_number,relationship_status,operational_availability,"
    "enrollment_started_at,enrollment_started_at_unknown,enrollment_ended_at,enrollment_ended_at_unknown,"
    "current_truck_identifier,duplicate_or_ambiguous_name,exception_notes,owner_verified"
)


def _write_manifest(tmp_path: Path, rows: list[str]) -> Path:
    path = tmp_path / "manifest.csv"
    path.write_text(_COLUMNS + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
    return path


# --- Codex finding #6: validate-before-mutate, no partial writes --------


def test_manifest_with_one_invalid_verified_row_rejects_everything_before_any_write(tmp_path, monkeypatch):
    """A good row and a bad-but-owner_verified row in the same manifest -
    the whole thing must be rejected before get_engine is ever called."""
    manifest = _write_manifest(
        tmp_path,
        [
            "1,Good Driver,10,active,active,,TRUE,,FALSE,T-1,FALSE,,TRUE",
            "2,Bad Driver,,active,active,,TRUE,,FALSE,T-2,FALSE,missing driver number,TRUE",
        ],
    )

    def _fail_if_called(*a, **k):
        raise AssertionError("get_engine must not be called when the manifest is rejected")

    monkeypatch.setattr(
        "scripts.backfill_owner_operator_enrollments._require_verified_qa_target", lambda url: "stub"
    )
    import db_client

    monkeypatch.setattr(db_client, "get_engine", _fail_if_called)

    with pytest.raises(ValueError, match="rejected"):
        run(manifest, "postgresql://stub")


def test_manifest_with_only_unverified_rows_is_a_clean_no_op(tmp_path, monkeypatch):
    """Unverified rows are a deliberate skip, not an error - distinct
    from an invalid verified row."""
    manifest = _write_manifest(
        tmp_path,
        ["3,Unverified Driver,,unknown,,,TRUE,,FALSE,,FALSE,needs review,FALSE"],
    )
    monkeypatch.setattr(
        "scripts.backfill_owner_operator_enrollments._require_verified_qa_target", lambda url: "stub"
    )

    class _FakeConn:
        def execute(self, *a, **k):
            raise AssertionError("no row should be applied")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class _FakeEngine:
        def begin(self):
            return _FakeConn()

    import db_client

    monkeypatch.setattr(db_client, "get_engine", lambda url: _FakeEngine())

    result = run(manifest, "postgresql://stub")
    assert result["applied"] == []
    assert result["skipped_unverified"] == [3]


# --- Codex finding #7: fail-closed identity verification -----------------


def test_fails_closed_when_allow_env_var_is_missing(monkeypatch):
    monkeypatch.delenv("CALITRANS_ALLOW_QA_DATA", raising=False)
    monkeypatch.delenv("CALITRANS_QA_DATABASE_IDENTITY", raising=False)

    with pytest.raises(RuntimeError, match="CALITRANS_ALLOW_QA_DATA"):
        _require_verified_qa_target("postgresql://u:p@127.0.0.1:5433/calitrans_qa")


def test_fails_closed_when_identity_env_var_is_missing(monkeypatch):
    monkeypatch.setenv("CALITRANS_ALLOW_QA_DATA", "YES_I_UNDERSTAND_QA_DATA_ONLY")
    monkeypatch.delenv("CALITRANS_QA_DATABASE_IDENTITY", raising=False)

    with pytest.raises(RuntimeError, match="CALITRANS_QA_DATABASE_IDENTITY"):
        _require_verified_qa_target("postgresql://u:p@127.0.0.1:5433/calitrans_qa")


def test_fails_closed_on_resolved_identity_mismatch_not_string_equality(monkeypatch):
    """The guard must resolve the actual identity (host/port/db) rather
    than merely comparing the raw URL string - this URL and the
    acknowledged identity look similar but do not match."""
    monkeypatch.setenv("CALITRANS_ALLOW_QA_DATA", "YES_I_UNDERSTAND_QA_DATA_ONLY")
    monkeypatch.setenv("CALITRANS_QA_DATABASE_IDENTITY", "127.0.0.1:9999/calitrans_qa")

    with pytest.raises(RuntimeError, match="does not match"):
        _require_verified_qa_target("postgresql://u:p@127.0.0.1:5433/calitrans_qa")


def test_passes_when_allow_value_and_resolved_identity_both_match(monkeypatch):
    monkeypatch.setenv("CALITRANS_ALLOW_QA_DATA", "YES_I_UNDERSTAND_QA_DATA_ONLY")
    monkeypatch.setenv("CALITRANS_QA_DATABASE_IDENTITY", "127.0.0.1:5433/calitrans_qa")

    assert _require_verified_qa_target("postgresql://u:p@127.0.0.1:5433/calitrans_qa") == "127.0.0.1:5433/calitrans_qa"


def test_guard_rejects_routing_override_before_connection(monkeypatch):
    monkeypatch.setenv("CALITRANS_ALLOW_QA_DATA", "YES_I_UNDERSTAND_QA_DATA_ONLY")
    monkeypatch.setenv("CALITRANS_QA_DATABASE_IDENTITY", "127.0.0.1:5433/calitrans_qa")
    with pytest.raises(RuntimeError):
        _require_verified_qa_target("postgresql://u:p@127.0.0.1:5433/calitrans_qa?host=example.com")
    monkeypatch.setenv("PGHOSTADDR", "192.0.2.1")
    with pytest.raises(RuntimeError):
        _require_verified_qa_target("postgresql://u:p@127.0.0.1:5433/calitrans_qa")
