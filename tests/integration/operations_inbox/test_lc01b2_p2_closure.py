"""LC-01B.2-P2-CLOSURE: the four independent-review findings, closed.

Each R test is the reproduction in
docs/architecture/evidence/lc01b2_p2/repro_at_c85982c.py (which fails at
the reviewed head c85982c) restated with the M-02 row-revision contracts;
here it must pass. Disposable PostgreSQL only, synthetic data.

P2-01 timestamp/status versions  -> row revisions (R1a-R1c)
P2-02 Streamlit version source   -> the snapshot taken when the form opened (R2)
P2-03 link protects only the load -> work-item and target-load revisions (R3)
P2-04 no-op paths skip the check -> revision first, zero side effects (R4)
plus: a link racing an update-load (lock order), and obsolete requests after a
rollback and re-application of M-02 refused through the API.
"""
from __future__ import annotations

import os
import threading

import pytest
from sqlalchemy import text
from streamlit.testing.v1 import AppTest

from application.exceptions import ConflictError
from tests.integration.operations_inbox.test_lc01b2_concurrency import (  # noqa: F401 (fixture)
    BIG,
    LOAD,
    NEIGHBOUR,
    assert_stale,
    env,
    item_revision,
    snapshot,
    version,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)


def _concurrently(*calls):
    barrier = threading.Barrier(len(calls))
    results = [None] * len(calls)

    def run(i, call):
        barrier.wait()
        try:
            results[i] = call()
        except Exception as exc:  # noqa: BLE001 - recorded for the assertion
            results[i] = exc

    threads = [threading.Thread(target=run, args=(i, c)) for i, c in enumerate(calls)]
    [t.start() for t in threads]
    [t.join(timeout=60) for t in threads]
    return results


# --- P2-01 ----------------------------------------------------------------------

def test_r1a_repeated_updates_in_one_transaction_get_distinct_revisions(env):
    with env["engine"].begin() as conn:
        first = conn.execute(text("update loads set status = 'Booking Verified' where id = :i returning row_revision"),
                             {"i": LOAD}).scalar_one()
        second = conn.execute(text("update loads set status = 'Ready to Dispatch' where id = :i returning row_revision"),
                              {"i": LOAD}).scalar_one()
    assert second == first + 1


def test_r1b_work_item_status_aba_is_refused(env):
    client, headers, item = env["client"], env["headers"], env["item"]
    opened = item_revision(env)
    for status in ("Attached", "Open"):  # another writer: there and back again
        with env["engine"].begin() as conn:
            conn.execute(text("update order_intake set review_status = :s where id = :i"), {"s": status, "i": item})
    before = snapshot(env["engine"])
    response = client.post(f"/api/v1/work-items/{item}/close", headers=headers,
                           json={"reason": "", "expected_row_revision": opened})
    assert_stale(response)
    assert snapshot(env["engine"]) == before


def test_r1c_load_field_aba_is_refused(env):
    opened = version(env)
    for notes in ("someone else", ""):
        with env["engine"].begin() as conn:
            conn.execute(text("update loads set dispatcher_notes = :n where id = :i"), {"n": notes, "i": LOAD})
    before = snapshot(env["engine"])
    response = env["client"].put(f"/api/v1/loads/{LOAD}", headers=env["headers"],
                                 json={"updates": {"customer": "Mine"}, "expected_row_revision": opened})
    assert_stale(response)
    assert snapshot(env["engine"]) == before


# --- P2-02 ----------------------------------------------------------------------

_SCRIPT = """
from application.auth.models import AuthenticatedActor, Role
from pages_app.orders_management import _render_order_detail_editor
from services.tms_data_service import load_tms_data

principal = AuthenticatedActor(actor={actor!r}, role=Role.DISPATCHER, origin={origin!r}, account_id={account_id!r})
_render_order_detail_editor(load_tms_data(), {load_id}, "repro", principal)
"""


def _editor(env, load_id=LOAD):
    from services.tms_data_service import refresh_data

    refresh_data()
    actor = env["actor"]
    at = AppTest.from_string(_SCRIPT.format(actor=actor.actor, origin=actor.origin,
                                            account_id=actor.account_id, load_id=load_id))
    at.run(timeout=30)
    assert not at.exception, at.exception
    return at


def _notes(env, load_id=LOAD):
    with env["engine"].connect() as conn:
        return conn.execute(text("select dispatcher_notes from loads where id = :i"), {"i": load_id}).scalar_one()


def test_r2_stale_streamlit_form_submit_is_refused_and_reload_starts_fresh(env):
    from services.tms_data_service import refresh_data

    at = _editor(env)
    with env["engine"].begin() as conn:  # another operator saves while the form is open
        conn.execute(text("update loads set dispatcher_notes = 'OTHER OPERATOR' where id = :i"), {"i": LOAD})
    refresh_data()  # ...which clears the shared frame cache, as any session's write does
    before = snapshot(env["engine"])
    next(b for b in at.button if b.label == "Save Order Updates").click().run(timeout=30)
    assert _notes(env) == "OTHER OPERATOR"
    assert snapshot(env["engine"]) == before
    assert any("changed by someone else" in e.value for e in at.error), [e.value for e in at.error]
    # Submitting the same form again stays refused.
    next(b for b in at.button if b.label == "Save Order Updates").click().run(timeout=30)
    assert _notes(env) == "OTHER OPERATOR"
    # Reload: the snapshot is released and the form re-opens at the current revision.
    next(b for b in at.button if b.label == "Reload this record").click().run(timeout=30)
    assert not at.error
    notes_box = next(t for t in at.text_area if t.label.startswith("Dispatcher Notes"))
    assert notes_box.value == "OTHER OPERATOR"
    notes_box.set_value("OTHER OPERATOR + mine")
    next(b for b in at.button if b.label == "Save Order Updates").click().run(timeout=30)
    assert _notes(env) == "OTHER OPERATOR + mine"


def test_r2b_a_streamlit_snapshot_never_carries_to_another_load(env):
    from ui_components.revision_snapshot import opened_snapshot

    state = {}

    class _State(dict):
        pass

    import streamlit as st

    original = st.session_state
    try:
        st.session_state = _State(state)  # a plain mapping standing in for one session
        first = opened_snapshot("scope", BIG, {"row_revision": 5})
        again = opened_snapshot("scope", BIG, {"row_revision": 9})  # a refreshed row
        other = opened_snapshot("scope", NEIGHBOUR, {"row_revision": 9})  # another load selected
    finally:
        st.session_state = original
    assert first["row_revision"] == again["row_revision"] == 5
    assert other["row_revision"] == 9 and other["_record_id"] == NEIGHBOUR


# --- P2-03 ----------------------------------------------------------------------

def _link(env, load_id, *, item_rev=None, load_rev=None):
    return env["client"].post(f"/api/v1/work-items/{env['item']}/link-load", headers=env["headers"], json={
        "load_id": str(load_id),
        "expected_row_revision": item_rev or item_revision(env),
        "expected_load_row_revision": load_rev or version(env, load_id),
    })


def _matched(env):
    with env["engine"].connect() as conn:
        return conn.execute(text("select matched_load_id from order_intake where id = :i"),
                            {"i": env["item"]}).scalar_one()


def test_r3a_link_after_another_link_is_refused(env):
    opened = item_revision(env)  # operator A opens the work item and picks BIG
    b = _link(env, NEIGHBOUR)    # operator B links the same item to NEIGHBOUR
    assert b.status_code == 200, b.text
    before = snapshot(env["engine"])
    a = _link(env, BIG, item_rev=opened)
    assert_stale(a)
    assert a.json()["error"]["details"]["record"] == "work_item"  # the client re-pins the item, not the load
    assert snapshot(env["engine"]) == before
    assert _matched(env) == NEIGHBOUR


def test_r3b_competing_links_to_different_loads_only_one_wins(env):
    from fastapi.testclient import TestClient

    from api.main import app

    opened = item_revision(env)
    bodies = [{"load_id": str(t), "expected_row_revision": opened, "expected_load_row_revision": version(env, t)}
              for t in (BIG, NEIGHBOUR)]
    path = f"/api/v1/work-items/{env['item']}/link-load"
    results = _concurrently(*[
        (lambda body=body: TestClient(app).post(path, headers=env["headers"], json=body)) for body in bodies
    ])
    codes = sorted(r.status_code for r in results)
    assert codes == [200, 409], [r.text for r in results]
    winner = BIG if results[0].status_code == 200 else NEIGHBOUR
    assert _matched(env) == winner


def test_r3c_update_load_refuses_a_changed_work_item(env):
    opened = item_revision(env)
    with env["engine"].begin() as conn:
        conn.execute(text("update order_intake set action_required = 'someone else' where id = :i"),
                     {"i": env["item"]})
    before = snapshot(env["engine"])
    response = env["client"].post(f"/api/v1/work-items/{env['item']}/update-load", headers=env["headers"], json={
        "load_id": str(LOAD), "approved_fields": {"Customer": "X"},
        "expected_row_revision": opened, "expected_load_row_revision": version(env)})
    assert_stale(response)
    assert snapshot(env["engine"]) == before


def test_r3d_a_link_racing_an_update_load_serializes_without_deadlock(env):
    """Both take the intake row first (EI-1A lock order), so they serialize;
    the second sees a new work-item revision and is refused."""
    from fastapi.testclient import TestClient

    from api.main import app

    opened, load_rev = item_revision(env), version(env)
    item = env["item"]
    results = _concurrently(
        lambda: TestClient(app).post(f"/api/v1/work-items/{item}/link-load", headers=env["headers"], json={
            "load_id": str(LOAD), "expected_row_revision": opened, "expected_load_row_revision": load_rev}),
        lambda: TestClient(app).post(f"/api/v1/work-items/{item}/update-load", headers=env["headers"], json={
            "load_id": str(LOAD), "approved_fields": {"Customer": "Raced"},
            "expected_row_revision": opened, "expected_load_row_revision": load_rev}),
    )
    assert all(not isinstance(r, Exception) for r in results), results
    assert sorted(r.status_code for r in results) == [200, 409], [r.text for r in results]
    assert not any("deadlock" in r.text.lower() for r in results)


# --- P2-04 ----------------------------------------------------------------------

def _touch(env):
    with env["engine"].begin() as conn:
        conn.execute(text("update loads set dispatcher_notes = 'someone else' where id = :i"), {"i": LOAD})


def test_r4a_stale_empty_legacy_status_update_is_refused(env):
    from application.dispatch.commands import apply_legacy_status_update

    stale = version(env)
    _touch(env)
    before = snapshot(env["engine"])
    with pytest.raises(ConflictError):
        apply_legacy_status_update(actor=env["actor"], load_id=LOAD, updates={}, expected_row_revision=stale)
    assert snapshot(env["engine"]) == before
    current = version(env)
    assert apply_legacy_status_update(actor=env["actor"], load_id=LOAD, updates={},
                                      expected_row_revision=current) == int(current)
    assert snapshot(env["engine"]) == before  # a current no-op writes nothing either


def test_r4b_stale_empty_dispatch_assignment_is_refused(env):
    from application.dispatch.commands import update_dispatch_assignment

    stale = version(env)
    _touch(env)
    before = snapshot(env["engine"])
    with pytest.raises(ConflictError):
        update_dispatch_assignment(actor=env["actor"], load_id=LOAD, updates={}, expected_driver="",
                                   expected_truck="", expected_row_revision=stale)
    assert snapshot(env["engine"]) == before


def test_r4c_guarded_empty_field_update_checks_the_revision_first(env):
    from db_client import DispatchDatabaseClient
    from application.exceptions import StaleVersionError

    stale = version(env)
    _touch(env)
    before = snapshot(env["engine"])
    with pytest.raises(StaleVersionError):
        DispatchDatabaseClient().update_row_fields(LOAD, {}, expected_row_revision=stale)
    assert DispatchDatabaseClient().update_row_fields(LOAD, {}, expected_row_revision=version(env)) == int(version(env))
    assert snapshot(env["engine"]) == before


def test_r4d_stale_no_op_assignment_over_http_has_zero_side_effects(env):
    """Re-sending the driver and truck the load already has is a no-op; a
    stale one is still refused - no audit row, no domain event, nothing."""
    client, headers = env["client"], env["headers"]
    body = {"driver": "Same", "truck": "T-1", "expected_driver": "", "expected_truck": ""}
    assert client.post(f"/api/v1/loads/{LOAD}/assign-driver", headers=headers,
                       json={**body, "expected_row_revision": version(env)}).status_code == 200
    stale = version(env)
    _touch(env)
    before = snapshot(env["engine"])  # every table: status_events, domain_events, outbox, communications...
    response = client.post(f"/api/v1/loads/{LOAD}/assign-driver", headers=headers, json={
        **body, "expected_driver": "Same", "expected_truck": "T-1", "expected_row_revision": stale})
    assert_stale(response)
    assert snapshot(env["engine"]) == before


def test_r4e_stale_inbox_update_that_would_skip_every_field_writes_nothing(env):
    """fill_blank_only skips fields the load already has; the target revision
    is checked before that filtering and before the communication row."""
    with env["engine"].begin() as conn:
        conn.execute(text("update loads set customer = 'Already' where id = :i"), {"i": LOAD})
    stale = version(env)
    _touch(env)
    before = snapshot(env["engine"])
    response = env["client"].post(f"/api/v1/work-items/{env['item']}/update-load", headers=env["headers"], json={
        "load_id": str(LOAD), "approved_fields": {"Customer": "Other"}, "fill_blank_only": True,
        "expected_row_revision": item_revision(env), "expected_load_row_revision": stale})
    assert_stale(response)
    assert response.json()["error"]["details"]["record"] == "load"
    assert snapshot(env["engine"]) == before


# --- rollback / re-application safeguard, through the API -----------------------

def test_requests_held_across_an_m02_rollback_and_reapply_are_refused(env):
    from tests.integration.operations_inbox.harness import require_scratch_database_url
    from tests.integration.operations_inbox.test_m02_row_revision_migration import reapply, rollback

    client, headers = env["client"], env["headers"]
    held_load = version(env)
    held_item = item_revision(env)
    rollback(env["engine"])
    reapply(require_scratch_database_url())
    before = snapshot(env["engine"])
    assert int(version(env)) > int(held_load)
    note = client.post(f"/api/v1/loads/{LOAD}/notes", headers=headers,
                       json={"note": "obsolete", "expected_row_revision": held_load})
    close = client.post(f"/api/v1/work-items/{env['item']}/close", headers=headers,
                        json={"reason": "obsolete", "expected_row_revision": held_item})
    assert_stale(note)
    assert_stale(close)
    assert snapshot(env["engine"]) == before
