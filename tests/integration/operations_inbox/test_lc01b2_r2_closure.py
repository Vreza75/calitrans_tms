"""LC-01B.2-R2-CLOSURE, R2-P2-01: Streamlit snapshots per record, and widgets
that restart from the current record when a snapshot is released.

Disposable PostgreSQL, synthetic data. The same scenarios fail at the
reviewed head 8e6ea09 (docs/architecture/evidence/lc01b2_r2/).

S1  Dispatch Board: two containers of a booking rendered in tabs. Each keeps
    its own snapshot across reruns; a stale save of one is refused and the
    other writer's change survives.
S2  Active Status: after "Reload this record" the form shows the current
    record, and saving from it keeps the other writer's change.
S2b Active Status: after a successful save the form follows the current
    record (control: also held at the reviewed head).
S3  Releasing one container's snapshot leaves the other container's
    snapshot and widgets alone.

R2-P2-03 (API contract): update-load, link and close return the revisions
their transaction left, so the web client re-pins to the outcome. An
all-fields-skipped update advances the work item but not the load; an
ordinary update advances both; an informed retry with the returned values
succeeds, and the held pre-mutation revisions stay stale.
"""
from __future__ import annotations

import os

import pytest
from sqlalchemy import text
from streamlit.testing.v1 import AppTest

from tests.integration.operations_inbox.test_lc01b2_concurrency import (  # noqa: F401 (fixture)
    BIG,
    LOAD,
    assert_stale,
    env,
    item_revision,
    version,
)

_HEADER = """
import streamlit as st
from application.auth.models import AuthenticatedActor, Role
from services.tms_data_service import load_tms_data, refresh_data

principal = AuthenticatedActor(actor={actor!r}, role=Role.DISPATCHER, origin={origin!r}, account_id={account_id!r})
frame = load_tms_data()
"""

_BOOKING = _HEADER + """
from pages_app.dispatch_board import render_booking_workspace
booking = frame[frame["_row_id"].astype(int).isin({ids!r})].sort_values("_row_id")
render_booking_workspace(booking, principal, refresh_callback=refresh_data)
"""

_ACTIVE_STATUS = _HEADER + """
from pages_app.active_status import render_active_status_view
st.session_state.setdefault("active_status_selected_row_id", {load_id!r})
render_active_status_view(frame, principal, refresh_callback=refresh_data)
"""

# Database tests skip without an isolated disposable PostgreSQL target, as
# in the P2 closure suite; the widget-key unit test below runs everywhere.
requires_db = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)


def _run(env, template, **kw):
    from services.tms_data_service import refresh_data

    refresh_data()
    actor = env["actor"]
    at = AppTest.from_string(
        template.format(actor=actor.actor, origin=actor.origin, account_id=actor.account_id, **kw), default_timeout=60
    )
    at.run()
    assert not at.exception, at.exception
    return at


def _box(at, label, load_id):
    """The workspace text box `label` for `load_id` (status or legacy tab)."""
    return next(w for w in at.text_input if w.label == label and f"_{load_id}_g" in (w.key or ""))


def _save(at, load_id):
    next(b for b in at.button
         if (b.key or "").split("_g")[0] in (f"save_status_{load_id}", f"legacy_save_status_{load_id}")).click().run()
    assert not at.exception, at.exception


def _other_operator_sets_truck(env, load_id, truck):
    from services.tms_data_service import refresh_data

    with env["engine"].begin() as conn:
        conn.execute(text("update loads set truck_assigned = :t where id = :i"), {"t": truck, "i": load_id})
    refresh_data()


def _truck(env, load_id):
    with env["engine"].connect() as conn:
        return conn.execute(text("select truck_assigned from loads where id = :i"), {"i": load_id}).scalar_one()


def _driver(env, load_id):
    with env["engine"].connect() as conn:
        return conn.execute(text("select driver_name from loads where id = :i"), {"i": load_id}).scalar_one()


def _snapshot(at, load_id):
    key = f"lc01b2_opened:dispatch_workspace:{load_id}"
    return at.session_state[key] if key in at.session_state else None


@requires_db
def test_s1_container_tabs_keep_their_own_snapshot(env):
    at = _run(env, _BOOKING, ids=[LOAD, BIG])
    assert _snapshot(at, LOAD)["_record_id"] == LOAD and _snapshot(at, BIG)["_record_id"] == BIG
    opened = _snapshot(at, LOAD)["row_revision"]
    at.run()  # ordinary reruns: neither workspace replaces the other's snapshot
    at.run()
    _other_operator_sets_truck(env, LOAD, "OTHER-TRUCK")
    at.run()
    assert _snapshot(at, LOAD)["row_revision"] == opened
    _box(at, "Driver Name", LOAD).set_value("Operator Driver")
    _save(at, LOAD)
    assert _truck(env, LOAD) == "OTHER-TRUCK"
    assert _driver(env, LOAD) != "Operator Driver"
    assert any("changed" in e.value.lower() for e in at.error), [e.value for e in at.error]


@requires_db
def test_s3_releasing_one_container_leaves_the_other_alone(env):
    at = _run(env, _BOOKING, ids=[LOAD, BIG])
    _box(at, "Chassis", BIG).set_value("TYPED-IN-B")
    at.run()
    big_snapshot = dict(_snapshot(at, BIG))
    _box(at, "Driver Name", LOAD).set_value("Saved In A")
    _save(at, LOAD)  # succeeds and releases A only
    assert _driver(env, LOAD) == "Saved In A"
    assert dict(_snapshot(at, BIG)) == big_snapshot
    assert _box(at, "Chassis", BIG).value == "TYPED-IN-B"
    assert at.session_state[f"lc01b2_generation:dispatch_workspace:{LOAD}"] == 1
    assert f"lc01b2_generation:dispatch_workspace:{BIG}" not in at.session_state


@requires_db
def test_s2_active_status_reload_resets_the_form_to_the_current_record(env):
    at = _run(env, _ACTIVE_STATUS, load_id=LOAD)
    _other_operator_sets_truck(env, LOAD, "OTHER-TRUCK")
    _box(at, "Driver Name", LOAD).set_value("Operator Driver")
    _save(at, LOAD)
    assert _truck(env, LOAD) == "OTHER-TRUCK"  # refused as stale
    next(b for b in at.button if b.label == "Reload this record").click().run()
    assert not at.exception, at.exception
    assert _box(at, "Truck Assigned", LOAD).value == "OTHER-TRUCK"
    assert _box(at, "Driver Name", LOAD).value != "Operator Driver"
    _box(at, "Driver Name", LOAD).set_value("Informed Driver")
    _save(at, LOAD)
    assert _truck(env, LOAD) == "OTHER-TRUCK"
    assert _driver(env, LOAD) == "Informed Driver"


@requires_db
def test_s2b_active_status_after_a_save_the_form_follows_the_current_record(env):
    at = _run(env, _ACTIVE_STATUS, load_id=LOAD)
    _box(at, "Driver Name", LOAD).set_value("First Driver")
    _save(at, LOAD)
    assert _driver(env, LOAD) == "First Driver"
    at.run()
    assert _box(at, "Driver Name", LOAD).value == "First Driver"
    _other_operator_sets_truck(env, LOAD, "OTHER-TRUCK")
    at.run()
    _box(at, "Driver Name", LOAD).set_value("Second Driver")
    _save(at, LOAD)
    assert _truck(env, LOAD) == "OTHER-TRUCK"


@pytest.mark.parametrize("released", [False, True])
def test_widget_key_changes_only_when_released(released):
    import streamlit as st

    from ui_components import revision_snapshot as rs

    original = st.session_state
    try:
        st.session_state = {}
        before = rs.widget_key("scope", 7, "driver")
        rs.opened_snapshot("scope", 7, {"row_revision": 3})
        rs.opened_snapshot("scope", 8, {"row_revision": 4})
        if released:
            rs.release_snapshot("scope", 7)
        after = rs.widget_key("scope", 7, "driver")
        other = rs.widget_key("scope", 8, "driver")
        assert (before != after) is released
        assert other == "driver_8_g0"
        assert ("lc01b2_opened:scope:7" in st.session_state) is (not released)
        assert "lc01b2_opened:scope:8" in st.session_state
    finally:
        st.session_state = original


# --- R2-P2-03: authoritative mutation outcomes ---------------------------------

def _update_load(env, fields, *, item_rev, load_rev, load_id=LOAD):
    return env["client"].post(f"/api/v1/work-items/{env['item']}/update-load", headers=env["headers"], json={
        "load_id": str(load_id), "approved_fields": fields, "fill_blank_only": True,
        "expected_row_revision": item_rev, "expected_load_row_revision": load_rev})


@requires_db
def test_all_fields_skipped_update_returns_advanced_item_and_unchanged_load(env):
    with env["engine"].begin() as conn:
        conn.execute(text("update loads set customer = 'Already' where id = :i"), {"i": LOAD})
    held_item, held_load = item_revision(env), version(env)
    first = _update_load(env, {"Customer": "Other"}, item_rev=held_item, load_rev=held_load)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["updated_fields"] == [] and body["skipped_fields"]
    assert body["load_row_revision"] == held_load == version(env)  # no load field written
    assert int(body["work_item_row_revision"]) > int(held_item)
    assert body["work_item_row_revision"] == item_revision(env)
    # Update Load stays usable: the next request with the returned values succeeds ...
    again = _update_load(env, {"Customer": "Other"}, item_rev=body["work_item_row_revision"],
                         load_rev=body["load_row_revision"])
    assert again.status_code == 200, again.text
    # ... and the pre-mutation item revision is stale.
    assert_stale(_update_load(env, {"Customer": "Other"}, item_rev=held_item, load_rev=held_load))


@requires_db
def test_ordinary_update_returns_both_advanced_revisions(env):
    with env["engine"].begin() as conn:
        conn.execute(text("update loads set customer = null where id = :i"), {"i": LOAD})
    held_item, held_load = item_revision(env), version(env)
    response = _update_load(env, {"Customer": "Filled"}, item_rev=held_item, load_rev=held_load)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["updated_fields"]
    assert body["load_row_revision"] == version(env) and int(body["load_row_revision"]) > int(held_load)
    assert body["work_item_row_revision"] == item_revision(env)
    stale_load = _update_load(env, {"Customer": "Filled"}, item_rev=body["work_item_row_revision"], load_rev=held_load)
    assert_stale(stale_load)
    assert stale_load.json()["error"]["details"]["record"] == "load"
    retry = _update_load(env, {"Customer": "Filled"}, item_rev=body["work_item_row_revision"],
                         load_rev=body["load_row_revision"])
    assert retry.status_code == 200, retry.text


@requires_db
def test_link_and_close_return_the_revisions_they_left(env):
    held_item, held_load = item_revision(env), version(env)
    link = env["client"].post(f"/api/v1/work-items/{env['item']}/link-load", headers=env["headers"], json={
        "load_id": str(LOAD), "expected_row_revision": held_item, "expected_load_row_revision": held_load})
    assert link.status_code == 200, link.text
    assert link.json()["work_item_row_revision"] == item_revision(env)
    assert link.json()["load_row_revision"] == held_load == version(env)
    close = env["client"].post(f"/api/v1/work-items/{env['item']}/close", headers=env["headers"], json={
        "reason": "done", "expected_row_revision": link.json()["work_item_row_revision"]})
    assert close.status_code == 200, close.text
    assert close.json()["work_item_row_revision"] == item_revision(env)
    assert close.json()["load_row_revision"] is None
