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
    TRUE, or the row is rejected as malformed (a blank date with no
    unknown flag set is ambiguous and is treated as a data error, not a
    silent guess).

Idempotent: a driver_id that already has a driver_enrollments row is
skipped on a re-run (reports it, does not duplicate or raise).

Reuses db_client's existing QA safety guard - refuses to run against
anything db_client._enforce_qa_database_safety() would refuse, same as
every other script in this directory.
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from sqlalchemy import text

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))


def _parse_bool(value: str) -> bool:
    return str(value or "").strip().upper() in {"TRUE", "1", "YES"}


def _parse_date_or_none(value: str) -> str | None:
    value = (value or "").strip()
    return value or None


def run(manifest_path: Path, database_url: str) -> dict:
    import db_client

    engine = db_client.get_engine(database_url)
    result = {"applied": [], "skipped_unverified": [], "skipped_already_backfilled": [], "errors": []}

    with manifest_path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))

    max_driver_number = 0

    with engine.begin() as conn:
        for row in rows:
            drivers_id = (row.get("drivers_id") or "").strip()
            if not drivers_id:
                result["errors"].append({"row": row, "reason": "missing drivers_id"})
                continue
            drivers_id = int(drivers_id)

            if not _parse_bool(row.get("owner_verified")):
                result["skipped_unverified"].append(drivers_id)
                continue

            already = conn.execute(
                text("select id from driver_enrollments where driver_id = :did"),
                {"did": drivers_id},
            ).first()
            if already is not None:
                result["skipped_already_backfilled"].append(drivers_id)
                continue

            relationship_status = (row.get("relationship_status") or "").strip().lower()
            if relationship_status == "active":
                enrollment_status = "Active"
            elif relationship_status == "historical":
                enrollment_status = "Ended"
            else:
                result["errors"].append(
                    {"row": row, "reason": f"unrecognized relationship_status {relationship_status!r}"}
                )
                continue

            availability_raw = (row.get("operational_availability") or "").strip().lower()
            availability = "Inactive" if availability_raw == "inactive" else "Active"

            driver_number_raw = (row.get("calitrans_driver_number") or "").strip()
            if not driver_number_raw:
                result["errors"].append({"row": row, "reason": "owner_verified row missing calitrans_driver_number"})
                continue
            driver_number = int(driver_number_raw)
            max_driver_number = max(max_driver_number, driver_number)

            started_at = _parse_date_or_none(row.get("enrollment_started_at"))
            started_at_unknown = _parse_bool(row.get("enrollment_started_at_unknown"))
            if started_at is None and not started_at_unknown:
                result["errors"].append({"row": row, "reason": "blank started_at without started_at_unknown=TRUE"})
                continue

            ended_at = _parse_date_or_none(row.get("enrollment_ended_at"))
            ended_at_unknown = _parse_bool(row.get("enrollment_ended_at_unknown"))
            if enrollment_status == "Ended" and ended_at is None and not ended_at_unknown:
                result["errors"].append(
                    {"row": row, "reason": "Ended enrollment with blank ended_at and ended_at_unknown not set"}
                )
                continue
            if enrollment_status == "Active" and ended_at_unknown:
                result["errors"].append({"row": row, "reason": "Active enrollment cannot have ended_at_unknown=TRUE"})
                continue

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
                    "driver_number": driver_number,
                    "started_at": started_at,
                    "started_at_unknown": started_at_unknown,
                    "ended_at": ended_at,
                    "ended_at_unknown": ended_at_unknown,
                    "status": enrollment_status,
                    "availability": availability,
                },
            ).scalar_one()

            truck_number = (row.get("current_truck_identifier") or "").strip() or None

            # E-03: an Ended enrollment's vehicle-history row is backfilled
            # as already-ended too - never left reading as "current".
            vehicle_ended_at = ended_at if enrollment_status == "Ended" else None
            vehicle_ended_at_unknown = ended_at_unknown if enrollment_status == "Ended" else False

            conn.execute(
                text(
                    """
                    insert into driver_vehicle_history
                        (enrollment_id, truck_number, started_at, started_at_unknown,
                         ended_at, ended_at_unknown, suitability_status)
                    values
                        (:enrollment_id, :truck_number, :started_at, :started_at_unknown,
                         :ended_at, :ended_at_unknown, 'Pending Verification')
                    """
                ),
                {
                    "enrollment_id": enrollment_id,
                    "truck_number": truck_number,
                    "started_at": started_at,
                    "started_at_unknown": started_at_unknown,
                    "ended_at": vehicle_ended_at,
                    "ended_at_unknown": vehicle_ended_at_unknown,
                },
            )

            result["applied"].append(drivers_id)

        if max_driver_number:
            conn.execute(
                text("select setval('driver_number_seq', :n, true)"),
                {"n": max_driver_number},
            )
            result["driver_number_seq_advanced_to"] = max_driver_number

    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--database-url", required=True)
    args = parser.parse_args(argv)

    result = run(args.manifest, args.database_url)
    import json

    print(json.dumps(result, indent=2, default=str))
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
