"""LC-01B.2-P2-CLOSURE, P2-02: bind Streamlit edits to the revision opened.

The Streamlit pages read loads from `load_tms_data()`, a shared cache that
expires after 45 seconds and is cleared by any session's write. A submit is
a rerun, so reading the version from the freshly loaded row would send the
*current* revision together with the values the operator saw before - and a
concurrent change would be silently overwritten.

These helpers keep the snapshot taken when the operator first saw a record:
its `row_revision` and any expected values (driver, truck, status). Submits
use the snapshot, never the refreshed row. A successful save, or the
operator choosing "Reload", releases it. This module only holds UI state;
the revision check itself is the command's, inside its write transaction.

LC-01B.2-R2-CLOSURE, R2-P2-01:
* A snapshot belongs to one (scope, record) pair. Pages that render several
  records of the same form at once (one dispatch workspace per container
  tab) keep one snapshot per record, instead of one per scope that each
  workspace would replace - and re-capture from the current row - on every
  rerun.
* Releasing a snapshot advances that record's generation. Forms build their
  widget keys with `widget_key`, so after a release the widgets are new and
  start from the current record. Without it, keyed widgets keep the values
  typed against the old snapshot, and the next save would send them with
  the fresh revision.
"""
from __future__ import annotations

from typing import Any

import streamlit as st

_PREFIX = "lc01b2_opened:"
_STALE = "lc01b2_stale:"
_GENERATION = "lc01b2_generation:"


def _slot(scope: str, record_id: int) -> str:
    return f"{scope}:{int(record_id)}"


def opened_snapshot(scope: str, record_id: int, current: dict[str, Any]) -> dict[str, Any]:
    """The snapshot captured when `record_id` was first shown in `scope`,
    capturing `current` now if there is none for this record (first view, or
    released after a save or a reload)."""
    key = _PREFIX + _slot(scope, record_id)
    held = st.session_state.get(key)
    if not isinstance(held, dict):
        held = {"_record_id": int(record_id), **current}
        st.session_state[key] = held
    return held


def snapshot_generation(scope: str, record_id: int) -> int:
    """How many times this record's snapshot has been released."""
    return int(st.session_state.get(_GENERATION + _slot(scope, record_id), 0))


def widget_key(scope: str, record_id: int, name: str) -> str:
    """A widget key for `name` that changes whenever the record's snapshot is
    released, so the widget restarts from the current record."""
    return f"{name}_{int(record_id)}_g{snapshot_generation(scope, record_id)}"


def release_snapshot(scope: str, record_id: int) -> None:
    """Forget the record's snapshot and stale notice (after a successful
    save, or when the operator reloads) and start new widgets for it."""
    slot = _slot(scope, record_id)
    st.session_state.pop(_PREFIX + slot, None)
    st.session_state.pop(_STALE + slot, None)
    st.session_state[_GENERATION + slot] = snapshot_generation(scope, record_id) + 1


def mark_stale(scope: str, record_id: int, message: str) -> None:
    """Record a refused, stale request. The snapshot is kept, so submitting
    the same form again stays refused until the operator reloads."""
    st.session_state[_STALE + _slot(scope, record_id)] = message


def render_stale_notice(scope: str, record_id: int, *, refresh=None, key: str) -> bool:
    """On every rerun while a stale refusal is recorded: show it with a
    Reload button that releases the snapshot (the next render captures the
    current revision and a fresh form). Returns True while one is shown."""
    message = st.session_state.get(_STALE + _slot(scope, record_id))
    if not message:
        return False
    st.error(message)
    if st.button("Reload this record", key=key):
        release_snapshot(scope, record_id)
        if refresh is not None:
            refresh()
        st.rerun()
    return True
