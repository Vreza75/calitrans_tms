"""Scheduled producer for Phase 10D-3's 90/60/30-day compliance expiration
alerts: enqueues one compliance.check_expirations worker job per day. The
standalone counterpart of scripts/enqueue_inbox_sync.py - same durable
worker_jobs queue, same scripts/process_worker_jobs.py processing step.
Needs only DATABASE_URL.

The underlying sweep (application/compliance/commands.py::
run_compliance_alert_sweep) is itself idempotent (INSERT ... ON CONFLICT
DO NOTHING against driver_compliance_alerts' unique(compliance_item_id,
threshold_days) constraint) - this script's own idempotency key just
collapses repeated same-day scheduler fires into one job, it is not the
correctness mechanism.

Usage:
    python scripts/enqueue_compliance_alerts.py enqueue

Exit codes: 0 when a job was queued or already exists for today
(idempotent, not an error); 1 only on an actual failure.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

_SYSTEM_ACTOR = "system:compliance-alert-scheduler"


def _idempotency_key(*, today: date | None = None) -> str:
    return f"compliance.check_expirations:{(today or date.today()).isoformat()}"


def _cmd_enqueue(_args: argparse.Namespace) -> int:
    from db_client import transaction
    from repositories.worker_job_repo import enqueue_job

    with transaction() as conn:
        job_id = enqueue_job(
            conn=conn,
            job_type="compliance.check_expirations",
            aggregate_type="compliance_alert_sweep",
            aggregate_id="daily",
            payload={},
            idempotency_key=_idempotency_key(),
            actor=_SYSTEM_ACTOR,
        )
    print(f"compliance.check_expirations queued (job_id={job_id}).")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="command", required=True)

    enqueue_parser = subparsers.add_parser("enqueue", help="Enqueue one compliance.check_expirations job for today.")
    enqueue_parser.set_defaults(func=_cmd_enqueue)

    args = parser.parse_args()
    try:
        return args.func(args)
    except Exception as exc:  # noqa: BLE001 - a producer failure must surface a non-zero code, sanitized
        from utils.error_sanitizer import sanitize_exception_message

        print(f"compliance.check_expirations {args.command} failed: {sanitize_exception_message(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
