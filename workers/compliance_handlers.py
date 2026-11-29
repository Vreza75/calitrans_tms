# workers/compliance_handlers.py

from __future__ import annotations

"""Phase 10D-3: compliance-alert scheduled job handler. Same shape as
workers/inbox_handlers.py - a plain (payload) -> (success, error)
function, no Streamlit import, registered in workers/processor.py's
JOB_HANDLERS. The actual sweep logic (idempotent INSERT ... ON CONFLICT
DO NOTHING) lives in application/compliance/commands.py::
run_compliance_alert_sweep, not here - this module is only the
worker-runtime adapter, same split as handle_inbox_sync vs.
application/inbox/commands.py."""

from typing import Any

from utils.error_sanitizer import sanitize_exception_message


def handle_compliance_check_expirations(_payload: dict[str, Any]) -> tuple[bool, str]:
    from application.compliance.commands import run_compliance_alert_sweep

    try:
        run_compliance_alert_sweep()
    except Exception as exc:  # noqa: BLE001 - a handler bug must not crash the whole processor loop
        return False, sanitize_exception_message(exc)

    return True, ""
