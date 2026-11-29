"""Phase 10D-2 backfill: populate driver_enrollments/driver_vehicle_history
from a reviewed manifest CSV (docs/architecture/PHASE_10D_1_BACKFILL_MANIFEST_TEMPLATE.csv
is the blank owner-completion template; this script reads any manifest
matching that column shape - synthetic or, eventually, the real one).

See docs/architecture/PHASE_10D_DRIVER_EQUIPMENT_PLAN.md Sec2.13 for the
mapping rules this implements:
  - relationship_status 'active'    -> enrollment status 'Active'
  - relationship_status 'historical' -> enrollment status 'Ended' (never 'Active')
  - owner_verified != TRUE           -> skipped entirely, no row inserted
  - a blank date is never invented - the matching *_unknown flag must be
    TRUE, or the row is rejected as malformed.

Codex finding #6 (atomicity): the entire manifest is validated BEFORE any
database write. A row with owner_verified != TRUE is legitimately
skipped - that is a design choice, not an error. A row WITH
owner_verified = TRUE that fails validation is a data error: the whole
manifest is rejected, zero rows written, not a partial apply with that
one row silently dropped into an "errors" list while others commit.

Codex finding #7 (database safety): _require_verified_qa_target() fails
closed - CALITRANS_ALLOW_QA_DATA and CALITRANS_QA_DATABASE_IDENTITY must
both be explicitly set and the identity must match the *resolved*
target (db_client.database_identity(), not a raw string compare)
BEFORE any connection is opened. Missing authorization is rejected, not
treated as "guard inactive, proceed anyway" (db_client's own guard is a
no-op when CALITRANS_ALLOW_QA_DATA is unset, by design, for every normal
production/dev run that never opts in - a destructive backfill script
must not inherit that permissiveness).

Codex finding #8 (vehicle data preservation): any legacy vin/
license_plate/truck_year/truck_make/truck_weight/truck_value already on
the driver's row is copied into the initial driver_vehicle_history row
- the legacy drivers row itself is never written by this script.

Codex findings #1/#2 (sequence integrity): driver_number_seq is only
ever advanced forward (greatest(manifest max, current last_value)),
never set backward - a second backfill run, or a normal enrollment
created via nextval() between two backfill runs, cannot be regressed by
this script.
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from pathlib import Path

from sqlalchemy import text

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

_QA_ALLOW_ENV_VAR = "CALITRANS_ALLOW_QA_DATA"
_QA_ALLOW_VALUE = "YES_I_UNDERSTAND_QA_DATA_ONLY"
_QA_IDENTITY_ENV_VAR = "CALITRANS_QA_DATABASE_IDENTITY"


def _require_verified_qa_target(database_url: str) -> str:
    """Fail-closed identity check, before any connection. Returns the
    resolved identity string on success; raises RuntimeError otherwise."""
    import db_client

    allow_value = os.environ.get(_QA_ALLOW_ENV_VAR, "")
    if allow_value != _QA_ALLOW_VALUE:
        raise RuntimeError(
            f"Refusing to run: {_QA_ALLOW_ENV_VAR} must be explicitly set to the exact "
            f"acknowledgement value before this script will touch any database."
        )

    expected_identity = os.environ.get(_QA_IDENTITY_ENV_VAR, "")
    if not expected_identity:
        raise RuntimeError(f"Refusing to run: {_QA_IDENTITY_ENV_VAR} must be set.")

    resolved_identity = db_client.database_identity(database_url)
    if resolved_identity != expected_identity:
        raise RuntimeError(
            f"Refusing to run: resolved target identity {resolved_identity!r} does not match "
            f"the acknowledged {_QA_IDENTITY_ENV_VAR}={expected_identity!r}."
        )
    return resolved_identity


def _parse_bool(value: str) -> bool:
    return str(value or "").strip().upper() in {"TRUE", "1", "YES"}


def _parse_date_or_none(value: str) -> str | None:
    value = (value or "").strip()
    return value or None


def _validate_row(row: dict) -> tuple[dict | None, str | None]:
    """Returns (parsed_fields, None) if valid, or (None, error_reason) if
    invalid. Does not touch the database - pure validation, used in the
    pre-mutation validation pass."""
    relationship_status = (row.get("relationship_status") or "").strip().lower()
    if relationship_status == "active":
        enrollment_status = "Active"
    elif relationship_status == "historical":
        enrollment_status = "Ended"
    else:
        return None, f"unrecognized relationship_status {relationship_status!r}"

    availability_raw = (row.get("operational_availability") or "").strip().lower()
    availability = "Inactive" if availability_raw == "inactive" else "Active"

    driver_number_raw = (row.get("calitrans_driver_number") or "").strip()
    if not driver_number_raw:
        return None, "owner_verified row missing calitrans_driver_number"
    try:
        driver_number = int(driver_number_raw)
    except ValueError:
        return None, f"calitrans_driver_number {driver_number_raw!r} is not an integer"

    started_at = _parse_date_or_none(row.get("enrollment_started_at"))
    started_at_unknown = _parse_bool(row.get("enrollment_started_at_unknown"))
    if started_at is None and not started_at_unknown:
        return None, "blank started_at without started_at_unknown=TRUE"

    ended_at = _parse_date_or_none(row.get("enrollment_ended_at"))
    ended_at_unknown = _parse_bool(row.get("enrollment_ended_at_unknown"))
    if enrollment_status == "Ended" and ended_at is None and not ended_at_unknown:
        return None, "Ended enrollment with blank ended_at and ended_at_unknown not set"
    if enrollment_status == "Active" and ended_at_unknown:
        return None, "Active enrollment cannot have ended_at_unknown=TRUE"

    try:
        drivers_id = int((row.get("drivers_id") or "").strip())
    except ValueError:
        return None, "missing or non-integer drivers_id"

    return {
        "drivers_id": drivers_id,
        "driver_number": driver_number,
        "enrollment_status": enrollment_status,
        "availability": availability,
        "started_at": started_at,
        "started_at_unknown": started_at_unknown,
        "ended_at": ended_at,
        "ended_at_unknown": ended_at_unknown,
        "truck_number": (row.get("current_truck_identifier") or "").strip() or None,
    }, None


def run(manifest_path: Path, database_url: str) -> dict:
    import db_client

    _require_verified_qa_target(database_url)

    with manifest_path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))

    to_apply: list[dict] = []
    skipped_unverified: list[int] = []
    invalid: list[dict] = []
    for row in rows:
        drivers_id_raw = (row.get("drivers_id") or "").strip()
        if not _parse_bool(row.get("owner_verified")):
            if drivers_id_raw:
                skipped_unverified.append(int(drivers_id_raw))
            continue

        parsed, reason = _validate_row(row)
        if reason is not None:
            invalid.append({"drivers_id": drivers_id_raw, "reason": reason})
            continue
        to_apply.append(parsed)

    # Codex finding #6: any owner_verified row that fails validation
    # rejects the ENTIRE manifest - no connection is even opened, so
    # there is nothing to roll back; this is a harder guarantee than a
    # transaction rollback would be.
    if invalid:
        raise ValueError(f"Manifest rejected - {len(invalid)} owner_verified row(s) failed validation: {invalid}")

    engine = db_client.get_engine(database_url)
    result = {"applied": [], "skipped_unverified": skipped_unverified, "skipped_already_backfilled": [], "errors": []}
    max_driver_number = 0

    with engine.begin() as conn:
        for fields in to_apply:
            drivers_id = fields["drivers_id"]

            already = conn.execute(
                text("select id from driver_enrollments where driver_id = :did"),
                {"did": drivers_id},
            ).first()
            if already is not None:
                result["skipped_already_backfilled"].append(drivers_id)
                continue

            max_driver_number = max(max_driver_number, fields["driver_number"])

            enrollment_id = conn.execute(
                text(
                    """
                    insert into driver_enrollments
                        (driver_id, driver_number, started_at, started_at_unknown,
                         ended_at, ended_at_unknown, status, availability)
                    values
                        (:driver_id, :driver_number, :started_at, :started_at_unknown,
                         :ended_at, :ended_at_unknown, :status, :availability)
                    returning id
                    """
                ),
                {
                    "driver_id": drivers_id,
                    "driver_number": fields["driver_number"],
                    "started_at": fields["started_at"],
                    "started_at_unknown": fields["started_at_unknown"],
                    "ended_at": fields["ended_at"],
                    "ended_at_unknown": fields["ended_at_unknown"],
                    "status": fields["enrollment_status"],
                    "availability": fields["availability"],
                },
            ).scalar_one()

            # Codex finding #8: copy whatever legacy vehicle attributes
            # already exist on the driver's row into the initial
            # history record - the drivers row itself is never written
            # here, only read.
            legacy_vehicle = conn.execute(
                text("select vin, license_plate, truck_year, truck_make, truck_weight, truck_value "
                     "from drivers where id = :id"),
                {"id": drivers_id},
            ).mappings().first()

            vehicle_ended_at = fields["ended_at"] if fields["enrollment_status"] == "Ended" else None
            vehicle_ended_at_unknown = fields["ended_at_unknown"] if fields["enrollment_status"] == "Ended" else False

            conn.execute(
                text(
                    """
                    insert into driver_vehicle_history
                        (enrollment_id, truck_number, vin, license_plate, truck_year, truck_make,
                         truck_weight, truck_value, started_at, started_at_unknown,
                         ended_at, ended_at_unknown, suitability_status)
                    values
                        (:enrollment_id, :truck_number, :vin, :license_plate, :truck_year, :truck_make,
                         :truck_weight, :truck_value, :started_at, :started_at_unknown,
                         :ended_at, :ended_at_unknown, 'Pending Verification')
                    """
                ),
                {
                    "enrollment_id": enrollment_id,
                    "truck_number": fields["truck_number"],
                    "vin": legacy_vehicle["vin"] if legacy_vehicle else None,
                    "license_plate": legacy_vehicle["license_plate"] if legacy_vehicle else None,
                    "truck_year": legacy_vehicle["truck_year"] if legacy_vehicle else None,
                    "truck_make": legacy_vehicle["truck_make"] if legacy_vehicle else None,
                    "truck_weight": legacy_vehicle["truck_weight"] if legacy_vehicle else None,
                    "truck_value": legacy_vehicle["truck_value"] if legacy_vehicle else None,
                    "started_at": fields["started_at"],
                    "started_at_unknown": fields["started_at_unknown"],
                    "ended_at": vehicle_ended_at,
                    "ended_at_unknown": vehicle_ended_at_unknown,
                },
            )

            result["applied"].append(drivers_id)

        if max_driver_number:
            # Codex findings #1/#2: forward-only. Never regress the
            # sequence even if a normal nextval()-issued enrollment
            # (created between two backfill runs) already advanced it
            # past this manifest's max.
            conn.execute(
                text(
                    "select setval('driver_number_seq', "
                    "greatest(:n, (select last_value from driver_number_seq)))"
                ),
                {"n": max_driver_number},
            )
            result["driver_number_seq_advanced_to_at_least"] = max_driver_number

    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--database-url", required=True)
    args = parser.parse_args(argv)

    import json

    try:
        result = run(args.manifest, args.database_url)
    except ValueError as exc:
        print(json.dumps({"rejected": str(exc)}, indent=2))
        return 1

    print(json.dumps(result, indent=2, default=str))
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
