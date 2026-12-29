"""LC-01B.2-R2-CLOSURE, R2-P2-01: Streamlit snapshot reproductions.

Each test asserts the CORRECT behaviour and FAILS at the reviewed head
8e6ea09bf2b8b4676f797f1c31d8be4b36e7e69c. Run on disposable PostgreSQL
(synthetic data) from tests/integration/operations_inbox/ at that head.
The same scenarios pass at the new head in
tests/integration/operations_inbox/test_lc01b2_r2_closure.py.

S1  two containers rendered in tabs share one snapshot slot: each rerun
    replaces A's snapshot with B's, then re-captures A from the current
    row - a stale save of A is accepted and overwrites the other writer.
S2  Active Status keeps the workspace on screen after "Reload this
    record": the keyed widgets keep the operator's old values against a
    fresh snapshot, so the next save reverts the other writer's change.
S2b the same after a successful save (snapshot released, widgets kept).
"""
from __future__ import annotations

from sqlalchemy import text
from streamlit.testing.v1 import AppTest

from tests.integration.operations_inbox.test_lc01b2_concurrency import (  # noqa: F401 (fixture)
    BIG,
    LOAD,
    env,
)

_SCRIPT = """
import streamlit as st
from application.auth.models import AuthenticatedActor, Role
from pages_app.dispatch_board import render_dispatch_workspace
from services.tms_data_service import load_tms_data

principal = AuthenticatedActor(actor={actor!r}, role=Role.DISPATCHER, origin={origin!r}, account_id={account_id!r})
frame = load_tms_data()
ids = {ids!r}
tabs = st.tabs([f"Container {{i + 1}}" for i in range(len(ids))]) if len(ids) > 1 else [st.container()]
for tab, load_id in zip(tabs, ids):
    with tab:
        render_dispatch_workspace(frame[frame["_row_id"].astype(int) == load_id].iloc[0], principal)
"""


def _app(env, ids):
    from services.tms_data_service import refresh_data

    refresh_data()
    actor = env["actor"]
    at = AppTest.from_string(_SCRIPT.format(actor=actor.actor, origin=actor.origin,
                                            account_id=actor.account_id, ids=list(ids)), default_timeout=60)
    at.run()
    assert not at.exception, at.exception
    return at


def _prefix(at, load_id):
    keys = {w.key for w in at.text_input}
    return "status" if f"status_driver_{load_id}" in keys else "legacy"


def _save(at, load_id, prefix):
    key = f"save_status_{load_id}" if prefix == "status" else f"legacy_save_status_{load_id}"
    next(b for b in at.button if b.key == key).click().run()


def _other_operator_sets_truck(env, load_id, truck):
    from services.tms_data_service import refresh_data

    with env["engine"].begin() as conn:
        conn.execute(text("update loads set truck_assigned = :t where id = :i"), {"t": truck, "i": load_id})
    refresh_data()


def _truck(env, load_id):
    with env["engine"].connect() as conn:
        return conn.execute(text("select truck_assigned from loads where id = :i"), {"i": load_id}).scalar_one()


def test_s1_container_tabs_keep_their_own_snapshot(env):
    at = _app(env, [LOAD, BIG])
    prefix = _prefix(at, LOAD)
    at.run()  # an ordinary rerun (any widget interaction)
    _other_operator_sets_truck(env, LOAD, "OTHER-TRUCK")
    at.text_input(key=f"{prefix}_driver_{LOAD}").set_value("Operator Driver")
    _save(at, LOAD, prefix)
    assert _truck(env, LOAD) == "OTHER-TRUCK", "container A's stale save overwrote the other writer's truck"


def test_s2_active_status_reload_resets_the_form_to_the_current_record(env):
    at = _app(env, [LOAD])
    prefix = _prefix(at, LOAD)
    _other_operator_sets_truck(env, LOAD, "OTHER-TRUCK")
    at.text_input(key=f"{prefix}_driver_{LOAD}").set_value("Operator Driver")
    _save(at, LOAD, prefix)
    assert _truck(env, LOAD) == "OTHER-TRUCK"  # refused as stale (closed in P2)
    next(b for b in at.button if b.label == "Reload this record").click().run()
    truck_box = next(w for w in at.text_input if w.label == "Truck Assigned" and w.key.endswith(str(LOAD))
                     or w.label == "Truck Assigned" and str(LOAD) in w.key)
    assert truck_box.value == "OTHER-TRUCK", f"after reload the form still shows {truck_box.value!r}"
    _save(at, LOAD, prefix)
    assert _truck(env, LOAD) == "OTHER-TRUCK", "the save after reload reverted the other writer's truck"


def test_s2b_active_status_after_a_save_the_form_follows_the_current_record(env):
    at = _app(env, [LOAD])
    prefix = _prefix(at, LOAD)
    at.text_input(key=f"{prefix}_driver_{LOAD}").set_value("First Driver")
    _save(at, LOAD, prefix)  # succeeds; the snapshot is released, the workspace stays (Active Status)
    at.run()
    _other_operator_sets_truck(env, LOAD, "OTHER-TRUCK")
    at.run()
    driver_box = next(w for w in at.text_input if w.label == "Driver Name" and str(LOAD) in w.key)
    driver_box.set_value("Second Driver")
    _save(at, LOAD, prefix)
    assert _truck(env, LOAD) == "OTHER-TRUCK", "a later save reverted the other writer's truck"
