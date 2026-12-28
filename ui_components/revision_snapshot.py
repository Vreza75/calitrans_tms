"""LC-01B.2-P2-CLOSURE, P2-02: bind Streamlit edits to the revision opened.

The Streamlit pages read loads from `load_tms_data()`, a shared cache that
expires after 45 seconds and is cleared by any session's write. A submit is
a rerun, so reading the version from the freshly loaded row would send the
*current* revision together with the values the operator saw before - and a
concurrent change would be silently overwritten.

These helpers keep, per form and record, the snapshot taken when the
operator first saw that record: its `row_revision` and any expected values
(driver, truck, status). Submits use the snapshot, never the refreshed row.
Selecting another record replaces it; a successful save, or the operator
choosing "Reload", releases it. This module only holds UI state; the
revision check itself is the command's, inside its write transaction.
"""
from __future__ import annotations

from typing import Any

import streamlit as st

_PREFIX = "lc01b2_opened:"


def opened_snapshot(scope: str, record_id: int, current: dict[str, Any]) -> dict[str, Any]:
    """The snapshot captured when `record_id` was first shown in `scope`,
    capturing `current` now if there is none for this record (first view,
    another record selected, or released after a save or a reload)."""
    key = _PREFIX + scope
    held = st.session_state.get(key)
    if not isinstance(held, dict) or held.get("_record_id") != int(record_id):
        held = {"_record_id": int(record_id), **current}
        st.session_state[key] = held
    return held


def release_snapshot(scope: str) -> None:
    """Forget the snapshot and any stale notice (after a successful save, or
    when the operator reloads)."""
    st.session_state.pop(_PREFIX + scope, None)
    st.session_state.pop(_STALE + scope, None)


_STALE = "lc01b2_stale:"


def mark_stale(scope: str, message: str) -> None:
    """Record a refused, stale request. The snapshot is kept, so submitting
    the same form again stays refused until the operator reloads."""
    st.session_state[_STALE + scope] = message


def render_stale_notice(scope: str, *, refresh=None, key: str) -> bool:
    """On every rerun while a stale refusal is recorded: show it with a
    Reload button that releases the snapshot (the next render captures the
    current revision and a fresh form). Returns True while one is shown."""
    message = st.session_state.get(_STALE + scope)
    if not message:
        return False
    st.error(message)
    if st.button("Reload this record", key=key):
        release_snapshot(scope)
        if refresh is not None:
            refresh()
        st.rerun()
    return True
