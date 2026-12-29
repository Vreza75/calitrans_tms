"""LC-01B.2-P2-CLOSURE: reproductions of P2-01..P2-04 at the reviewed head.

Evidence script, not part of the test suite: it uses the *reviewed head's*
contracts (expected_updated_at / expected_review_status), which the closure
removes. Every test asserts the CORRECT behaviour, so each one FAILS at
c85982cc0622fa95251ff27810d5efd597f512a5, demonstrating the defect. The
closure tests at the new head are in
tests/integration/operations_inbox/test_lc01b2_p2_closure.py.

How it was run (disposable PostgreSQL 16, synthetic data):
    git worktree add /tmp/wt-repro c85982cc0622fa95251ff27810d5efd597f512a5
    cp docs/architecture/evidence/lc01b2_p2/repro_at_c85982c.py \
       /tmp/wt-repro/tests/integration/operations_inbox/
    pg_run_cmd.sh /tmp/wt-repro .venv/bin/python -m pytest -v \
       tests/integration/operations_inbox/repro_at_c85982c.py
Output: repro_at_c85982c.txt (same folder).
"""
from __future__ import annotations

import threading

from sqlalchemy import text
from streamlit.testing.v1 import AppTest

from tests.integration.operations_inbox.test_lc01b2_concurrency import (  # noqa: F401 (fixture)
    BIG,
    LOAD,
    NEIGHBOUR,
    env,
    snapshot,
    version,
)


# --- P2-01: timestamp and status versions -------------------------------------

def test_r1a_repeated_updates_in_one_transaction_get_distinct_versions(env):
    """A version must change on every write. updated_at is the transaction
    start time, so two writes in one transaction share one value."""
    with env["engine"].begin() as conn:
        conn.execute(text("update loads set status = 'Booking Verified' where id = :i"), {"i": LOAD})
        first = conn.execute(text("select updated_at from loads where id = :i"), {"i": LOAD}).scalar_one()
        conn.execute(text("update loads set status = 'Ready to Dispatch' where id = :i"), {"i": LOAD})
        second = conn.execute(text("select updated_at from loads where id = :i"), {"i": LOAD}).scalar_one()
    assert first != second, f"both writes carry the same version {first.isoformat()}"


def test_r1b_work_item_status_aba_is_refused(env):
    """Open -> Attached -> Open by another writer after the operator opened
    the item: their close must be refused as stale."""
    client, headers, item = env["client"], env["headers"], env["item"]
    opened = client.get(f"/api/v1/work-items/{item}", headers=headers).json()["review_status"]
    for status in ("Attached", "Open"):
        with env["engine"].begin() as conn:
            conn.execute(text("update order_intake set review_status = :s where id = :i"), {"s": status, "i": item})
    response = client.post(f"/api/v1/work-items/{item}/close", headers=headers,
                           json={"reason": "", "expected_review_status": opened})
    assert response.status_code == 409, f"stale close accepted: {response.status_code} {response.text}"


# --- P2-02: Streamlit version swapped by a refresh -------------------------------

_SCRIPT = """
from application.auth.models import AuthenticatedActor, Role
from pages_app.orders_management import _render_order_detail_editor
from services.tms_data_service import load_tms_data

principal = AuthenticatedActor(actor={actor!r}, role=Role.DISPATCHER, origin={origin!r}, account_id={account_id!r})
_render_order_detail_editor(load_tms_data(), {load_id}, "repro", principal)
"""


def test_r2_stale_streamlit_form_submit_is_refused(env):
    """The operator opens the order editor; another operator saves a change
    (which refreshes the shared frame cache); the first operator then
    submits. The submit must be refused, not overwrite the other change."""
    from services.tms_data_service import refresh_data

    actor = env["actor"]
    refresh_data()
    at = AppTest.from_string(_SCRIPT.format(actor=actor.actor, origin=actor.origin,
                                            account_id=actor.account_id, load_id=LOAD))
    at.run(timeout=30)
    assert not at.exception, at.exception
    # Another operator saves while the form is open (any write clears the cache).
    with env["engine"].begin() as conn:
        conn.execute(text("update loads set dispatcher_notes = 'OTHER OPERATOR' where id = :i"), {"i": LOAD})
    refresh_data()
    next(b for b in at.button if b.label == "Save Order Updates").click().run(timeout=30)
    with env["engine"].connect() as conn:
        notes = conn.execute(text("select dispatcher_notes from loads where id = :i"), {"i": LOAD}).scalar_one()
    assert notes == "OTHER OPERATOR", f"the other operator's change was overwritten (now {notes!r})"


# --- P2-03: link checks only the target load ------------------------------------

def test_r3a_link_after_another_link_is_refused(env):
    """Operator A opens the work item and picks load BIG; operator B links
    the same item to NEIGHBOUR; A's link (with BIG's current version) must
    be refused because the work item changed."""
    client, headers, item = env["client"], env["headers"], env["item"]
    b = client.post(f"/api/v1/work-items/{item}/link-load", headers=headers,
                    json={"load_id": str(NEIGHBOUR), "expected_updated_at": version(env, NEIGHBOUR)})
    assert b.status_code == 200, b.text
    a = client.post(f"/api/v1/work-items/{item}/link-load", headers=headers,
                    json={"load_id": str(BIG), "expected_updated_at": version(env, BIG)})
    assert a.status_code == 409, f"second link accepted: {a.status_code}; item now linked to {a.text}"


def test_r3b_competing_links_to_different_loads_only_one_wins(env):
    client, headers, item = env["client"], env["headers"], env["item"]
    bodies = [{"load_id": str(target), "expected_updated_at": version(env, target)} for target in (BIG, NEIGHBOUR)]
    barrier, codes = threading.Barrier(2), []

    def attempt(body):
        barrier.wait()
        codes.append(client.post(f"/api/v1/work-items/{item}/link-load", headers=headers, json=body).status_code)

    threads = [threading.Thread(target=attempt, args=(body,)) for body in bodies]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(codes) == [200, 409], f"both links accepted: {codes}"


# --- P2-04: no-op paths skip the check -------------------------------------------

def test_r4a_stale_empty_legacy_status_update_is_refused(env):
    """apply_legacy_status_update returns before its transaction when the
    page found nothing to change, so a stale request is never checked.
    (An empty update_load_fields is refused as input validation, 422, with
    no side effects - not a P2-04 defect.)"""
    import pytest

    from application.dispatch.commands import apply_legacy_status_update
    from application.exceptions import ConflictError

    stale = version(env)
    with env["engine"].begin() as conn:
        conn.execute(text("update loads set status = 'Cancelled' where id = :i"), {"i": LOAD})
    before = snapshot(env["engine"])
    with pytest.raises(ConflictError):
        apply_legacy_status_update(actor=env["actor"], load_id=LOAD, updates={}, expected_updated_at=stale)
    assert snapshot(env["engine"]) == before


def test_r4b_stale_empty_dispatch_assignment_is_refused(env):
    import pytest

    from application.dispatch.commands import update_dispatch_assignment
    from application.exceptions import ConflictError

    stale = version(env)
    with env["engine"].begin() as conn:
        conn.execute(text("update loads set driver_name = 'Someone Else' where id = :i"), {"i": LOAD})
    with pytest.raises(ConflictError):
        update_dispatch_assignment(actor=env["actor"], load_id=LOAD, updates={}, expected_driver="",
                                   expected_truck="", expected_updated_at=stale)
