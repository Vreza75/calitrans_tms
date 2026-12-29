"""LC-01B.2: exact identifiers and mandatory command-specific concurrency.

Real FastAPI, real application commands, disposable PostgreSQL. Covers:

* exact BIGINT load identifiers above 2**53, on adjacent rows, through every
  load read projection and a write, with non-canonical spellings refused;
* `row_revision` (M-02) as the version token: an exact decimal string,
  one new value per write;
* missing contracts -> 422 and stale contracts -> 409, both with zero
  writes, for every LC-01B.2 command reachable over HTTP;
* a stale request that "already looks done" is still refused;
* competing concurrent updates: exactly one wins;
* version discrimination under repeated and concurrent writes (measured);
* the Streamlit chain (assignment, then transition from its new version);
* PR #40 safeguards keep precedence (current-account authorization).
"""
from __future__ import annotations

import os
import secrets
import threading
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from api.main import app
from application.auth.password import hash_password
from application.auth.session_tokens import verify_session_token
from application.exceptions import ConflictError, ValidationError
from db_client import get_engine
from repositories.user_repo import create_user
from tests.integration.operations_inbox.harness import (
    require_scratch_database_url,
    reset_scratch_data,
    reset_scratch_schema,
    scratch_database,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

BIG = 2**53 + 1          # 9007199254740993 - rounds to 2**53 as a float
NEIGHBOUR = 2**53 + 2    # 9007199254740994 - adjacent, distinct record
ROUNDED = 2**53          # 9007199254740992 - what a float would name
LOAD = 6161              # an ordinary load for contract tests


@pytest.fixture
def env(monkeypatch):
    url = require_scratch_database_url()
    reset_scratch_schema(url)
    reset_scratch_data(url)
    monkeypatch.setenv("SESSION_SECRET_KEY", secrets.token_hex(32))
    monkeypatch.delenv("API_AUTH_TOKENS", raising=False)
    with scratch_database(url):
        engine = get_engine(url)
        with engine.begin() as conn:
            conn.execute(text("truncate table outbox_events restart identity"))
            for load_id, booking in ((LOAD, "LC01B2-LOAD"), (BIG, "LC01B2-BIG"), (NEIGHBOUR, "LC01B2-NEIGHBOUR"),
                                     (ROUNDED, "LC01B2-ROUNDED")):
                conn.execute(text(
                    "insert into loads (id, type, status, booking_number, customer, driver_name, truck_assigned) "
                    "values (:id, 'Import', 'Ready to Dispatch', :b, 'Synthetic Shipper', '', '')"
                ), {"id": load_id, "b": booking})
            item = conn.execute(text(
                "insert into order_intake (source, source_subject, raw_text, parsed_data, intake_status, "
                "request_type, conversation_key, review_status) values ('manual', 'Booking update', 'x', "
                "'{}'::jsonb, 'Synced', 'Booking Update', :k, 'Open') returning id"
            ), {"k": f"LC01B2-{uuid4().hex[:8]}"}).scalar_one()
            key = conn.execute(text("select conversation_key from order_intake where id = :i"), {"i": item}).scalar_one()
            conn.execute(text(
                "insert into order_intake_drafts (conversation_key, draft_status, booking_number) "
                "values (:k, 'Pending', 'LC01B2-DRAFT')"
            ), {"k": key})
        client = TestClient(app)
        email = f"lc01b2-{uuid4().hex[:10]}@example.invalid"
        password = secrets.token_hex(20)
        create_user(email=email, display_name="LC-01B.2 dispatcher", password_hash=hash_password(password),
                    role="dispatcher")
        login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert login.status_code == 200, login.text
        token = login.json()["token"]
        yield {
            "engine": engine, "client": client, "item": int(item), "key": key, "email": email,
            "headers": {"Authorization": f"Bearer {token}"}, "actor": verify_session_token(token),
        }


def snapshot(engine):
    with engine.connect() as conn:
        tables = conn.execute(text(
            "select table_name from information_schema.tables "
            "where table_schema = 'public' and table_type = 'BASE TABLE' order by table_name"
        )).scalars().all()
        return {t: conn.execute(text(f'select to_jsonb(r)::text from "{t}" r order by 1')).scalars().all()
                for t in tables}


def detail(env, load_id=LOAD):
    response = env["client"].get(f"/api/v1/loads/{load_id}/detail", headers=env["headers"])
    assert response.status_code == 200, response.text
    return response.json()


def version(env, load_id=LOAD):
    """The load's row revision as the API serves it (a decimal string)."""
    return detail(env, load_id)["row_revision"]


def item_revision(env):
    response = env["client"].get(f"/api/v1/work-items/{env['item']}", headers=env["headers"])
    assert response.status_code == 200, response.text
    return response.json()["row_revision"]


def touch(engine, load_id=LOAD, notes="someone else's edit"):
    """Another writer's change, landing after the operator opened the load."""
    with engine.begin() as conn:
        conn.execute(text("update loads set dispatcher_notes = :n where id = :id"), {"n": notes, "id": load_id})


# --- exact identifiers ---------------------------------------------------------

def test_adjacent_bigint_load_ids_round_trip_exactly_through_every_projection(env):
    client, headers = env["client"], env["headers"]
    for load_id in (BIG, NEIGHBOUR):
        body = detail(env, load_id)
        assert body["id"] == str(load_id) and isinstance(body["id"], str)
        summary = client.get(f"/api/v1/loads/{load_id}", headers=headers).json()
        assert summary["id"] == str(load_id)
    page = client.get("/api/v1/loads/search?search=LC01B2-&limit=50", headers=headers).json()
    ids = {item["id"] for item in page["items"]}
    assert {str(BIG), str(NEIGHBOUR), str(ROUNDED)} <= ids
    listed = client.get("/api/v1/loads?limit=100", headers=headers).json()
    assert {str(BIG), str(NEIGHBOUR)} <= {item["id"] for item in listed}


def test_communication_ids_above_2_pow_53_stay_exact(env):
    with env["engine"].begin() as conn:
        conn.execute(text(
            "insert into dispatch_messages (id, load_id, message_type, direction, message_body) "
            "values (:id, :load, 'customer_note', 'internal', 'exact')"
        ), {"id": BIG, "load": BIG})
    page = env["client"].get(f"/api/v1/loads/{BIG}/communications", headers=env["headers"]).json()
    assert [message["id"] for message in page["items"]] == [str(BIG)]


def test_a_write_to_a_bigint_load_changes_only_that_load(env):
    engine, client, headers = env["engine"], env["client"], env["headers"]
    neighbours_before = (detail(env, NEIGHBOUR), detail(env, ROUNDED))
    response = client.post(f"/api/v1/loads/{BIG}/notes", headers=headers,
                           json={"note": "exact id", "expected_row_revision": version(env, BIG)})
    assert response.status_code == 200, response.text
    assert response.json()["load_id"] == str(BIG)
    assert detail(env, BIG)["dispatcher_notes"] == "exact id"
    assert (detail(env, NEIGHBOUR), detail(env, ROUNDED)) == neighbours_before


@pytest.mark.parametrize("spelling", ["09007199254740993", "+9007199254740993", "9007199254740993.0", "9.007e15"])
def test_non_canonical_load_id_spellings_are_refused(env, spelling):
    before = snapshot(env["engine"])
    assert env["client"].get(f"/api/v1/loads/{spelling}/detail", headers=env["headers"]).status_code == 422
    response = env["client"].post(f"/api/v1/loads/{spelling}/notes", headers=env["headers"],
                                  json={"note": "alias", "expected_row_revision": version(env, BIG)})
    assert response.status_code == 422
    assert snapshot(env["engine"]) == before


# --- row revision token ---------------------------------------------------------

def test_row_revisions_are_exact_decimal_strings_and_advance_once_per_write(env):
    token = version(env)
    assert isinstance(token, str) and token.isdigit()
    response = env["client"].post(f"/api/v1/loads/{LOAD}/notes", headers=env["headers"],
                                  json={"note": "exact", "expected_row_revision": token})
    assert response.status_code == 200, response.text
    new_token = response.json()["row_revision"]
    assert new_token == str(int(token) + 1)
    assert new_token == version(env)  # the response's revision is the one the next read shows


def test_row_revisions_above_2_pow_53_round_trip_exactly(env):
    with env["engine"].begin() as conn:
        conn.execute(text("alter table loads disable trigger trg_loads_row_revision"))
        conn.execute(text("update loads set row_revision = :r where id = :id"), {"r": 2**53 + 1, "id": LOAD})
        conn.execute(text("alter table loads enable trigger trg_loads_row_revision"))
    assert version(env) == "9007199254740993"
    adjacent = env["client"].post(f"/api/v1/loads/{LOAD}/notes", headers=env["headers"],
                                  json={"note": "x", "expected_row_revision": "9007199254740992"})
    assert_stale(adjacent)  # 2^53 is a different revision, not a rounding of this one
    ok = env["client"].post(f"/api/v1/loads/{LOAD}/notes", headers=env["headers"],
                            json={"note": "y", "expected_row_revision": "9007199254740993"})
    assert ok.status_code == 200 and ok.json()["row_revision"] == "9007199254740994", ok.text


@pytest.mark.parametrize("spelling", ["07", "+7", "7.0", "-1", "0", " 7", 7.5, True])
def test_non_canonical_revisions_are_refused(env, spelling):
    before = snapshot(env["engine"])
    response = env["client"].post(f"/api/v1/loads/{LOAD}/notes", headers=env["headers"],
                                  json={"note": "alias", "expected_row_revision": spelling})
    assert response.status_code == 422, response.text
    assert snapshot(env["engine"]) == before


# --- the HTTP contract matrix --------------------------------------------------

def _requests(env, v, w=None):
    """Every LC-01B.2 command reachable over HTTP: (name, method, path, body
    with all contract fields, contract field names). `v` is the load's
    revision, `w` the work item's (current unless given)."""
    item = env["item"]
    if w is None:
        w = item_revision(env) if "client" in env else "1"
    return [
        ("update_load_fields", "put", f"/api/v1/loads/{LOAD}",
         {"updates": {"customer": "Changed"}, "expected_row_revision": v}, ["expected_row_revision"]),
        ("save_load_note", "post", f"/api/v1/loads/{LOAD}/notes",
         {"note": "n", "expected_row_revision": v}, ["expected_row_revision"]),
        ("mark_load_missing_info", "post", f"/api/v1/loads/{LOAD}/mark-missing-info",
         {"note": "n", "expected_row_revision": v}, ["expected_row_revision"]),
        ("verify_load_booking", "post", f"/api/v1/loads/{LOAD}/verify-booking",
         {"note": "n", "expected_row_revision": v}, ["expected_row_revision"]),
        ("cancel_load", "post", f"/api/v1/loads/{LOAD}/cancel",
         {"note": "n", "expected_row_revision": v}, ["expected_row_revision"]),
        ("transition_load (status)", "post", f"/api/v1/loads/{LOAD}/transition",
         {"new_status": "Cancelled", "expected_status": "Ready to Dispatch", "expected_row_revision": v},
         ["expected_status", "expected_row_revision"]),
        ("transition_load (assignment)", "post", f"/api/v1/loads/{LOAD}/assign-driver",
         {"driver": "D", "truck": "T", "expected_driver": "", "expected_truck": "", "expected_row_revision": v},
         ["expected_driver", "expected_truck", "expected_row_revision"]),
        ("link_work_item_to_load", "post", f"/api/v1/work-items/{item}/link-load",
         {"load_id": str(LOAD), "expected_row_revision": w, "expected_load_row_revision": v},
         ["expected_row_revision", "expected_load_row_revision"]),
        ("update_load_from_work_item", "post", f"/api/v1/work-items/{item}/update-load",
         {"load_id": str(LOAD), "approved_fields": {"Customer": "Changed"}, "expected_row_revision": w,
          "expected_load_row_revision": v},
         ["expected_row_revision", "expected_load_row_revision"]),
    ]


REQUEST_NAMES = [name for name, *_ in _requests({"item": 0}, "v")]


@pytest.mark.parametrize("name", REQUEST_NAMES)
def test_missing_contract_fields_are_refused_with_no_writes(env, name):
    _, method, path, body, fields = next(r for r in _requests(env, version(env)) if r[0] == name)
    for field in fields:
        before = snapshot(env["engine"])
        partial = {k: v for k, v in body.items() if k != field}
        response = getattr(env["client"], method)(path, headers=env["headers"], json=partial)
        assert response.status_code == 422, (field, response.text)
        assert snapshot(env["engine"]) == before


def assert_stale(response):
    """409, marked as a stale version (api/errors.py) so the browser shows
    "refreshed - review and try again" for it and nothing else."""
    assert response.status_code == 409, response.text
    assert response.json()["error"]["details"].get("reason") == "stale_version", response.text


@pytest.mark.parametrize("name", REQUEST_NAMES)
def test_stale_requests_are_refused_with_409_and_no_writes(env, name):
    stale = version(env)
    touch(env["engine"])  # someone else's write lands after the operator opened the load
    _, method, path, body, _fields = next(r for r in _requests(env, stale) if r[0] == name)
    before = snapshot(env["engine"])
    response = getattr(env["client"], method)(path, headers=env["headers"], json=body)
    assert_stale(response)
    assert snapshot(env["engine"]) == before


@pytest.mark.parametrize("name", REQUEST_NAMES)
def test_current_requests_succeed(env, name):
    _, method, path, body, _fields = next(r for r in _requests(env, version(env)) if r[0] == name)
    response = getattr(env["client"], method)(path, headers=env["headers"], json=body)
    assert response.status_code == 200, response.text


def test_stale_expected_status_is_refused_even_with_a_current_version(env):
    before = snapshot(env["engine"])
    response = env["client"].post(f"/api/v1/loads/{LOAD}/transition", headers=env["headers"], json={
        "new_status": "Cancelled", "expected_status": "New", "expected_row_revision": version(env)})
    assert_stale(response)
    assert snapshot(env["engine"]) == before


def test_stale_expected_assignment_is_refused_even_with_a_current_version(env):
    before = snapshot(env["engine"])
    response = env["client"].post(f"/api/v1/loads/{LOAD}/assign-driver", headers=env["headers"], json={
        "driver": "D", "truck": "T", "expected_driver": "Someone", "expected_truck": "",
        "expected_row_revision": version(env)})
    assert_stale(response)
    assert snapshot(env["engine"]) == before


def test_work_item_close_requires_and_checks_the_row_revision(env):
    client, headers, item = env["client"], env["headers"], env["item"]
    opened = item_revision(env)
    before = snapshot(env["engine"])
    assert client.post(f"/api/v1/work-items/{item}/close", headers=headers, json={"reason": "x"}).status_code == 422
    stale = client.post(f"/api/v1/work-items/{item}/close", headers=headers,
                        json={"reason": "x", "expected_row_revision": str(int(opened) - 1 or 99)})
    assert_stale(stale)
    assert snapshot(env["engine"]) == before
    ok = client.post(f"/api/v1/work-items/{item}/close", headers=headers,
                     json={"reason": "x", "expected_row_revision": opened})
    assert ok.status_code == 200, ok.text
    retry = client.post(f"/api/v1/work-items/{item}/close", headers=headers,
                        json={"reason": "x", "expected_row_revision": opened})
    assert_stale(retry)  # a retry after success is not reported as success


def test_order_draft_update_requires_and_checks_the_draft_version(env):
    client, headers, item = env["client"], env["headers"], env["item"]
    draft = client.get(f"/api/v1/work-items/{item}/draft", headers=headers).json()
    assert draft["exists"] and draft["row_revision"]
    path = f"/api/v1/work-items/{item}/draft"
    before = snapshot(env["engine"])
    assert client.put(path, headers=headers, json={"fields": {"booking_number": "B2"}}).status_code == 422
    assert snapshot(env["engine"]) == before
    ok = client.put(path, headers=headers,
                    json={"fields": {"booking_number": "B2"}, "expected_row_revision": draft["row_revision"]})
    assert ok.status_code == 200, ok.text
    assert ok.json()["row_revision"] == str(int(draft["row_revision"]) + 1)
    before = snapshot(env["engine"])
    stale = client.put(path, headers=headers,
                       json={"fields": {"booking_number": "B3"}, "expected_row_revision": draft["row_revision"]})
    assert_stale(stale)
    assert snapshot(env["engine"]) == before


# --- matching state is never proof of success ----------------------------------

def test_a_business_refusal_is_not_marked_stale(env):
    """An invalid transition with a current view is a 409 the operator must
    resolve differently (override, sequencing) - not a stale version."""
    client, headers = env["client"], env["headers"]
    before = snapshot(env["engine"])
    response = client.post(f"/api/v1/loads/{LOAD}/transition", headers=headers, json={
        "new_status": "Completed", "expected_status": "Ready to Dispatch", "expected_row_revision": version(env)})
    assert response.status_code == 409, response.text
    assert "reason" not in response.json()["error"]["details"], response.text
    assert snapshot(env["engine"]) == before


def test_a_stale_cancel_of_an_already_cancelled_load_is_refused(env):
    client, headers = env["client"], env["headers"]
    opened = version(env)
    first = client.post(f"/api/v1/loads/{LOAD}/cancel", headers=headers, json={"expected_row_revision": opened})
    assert first.status_code == 200
    before = snapshot(env["engine"])
    retry = client.post(f"/api/v1/loads/{LOAD}/cancel", headers=headers, json={"expected_row_revision": opened})
    assert_stale(retry)  # the load is Cancelled, but this request's view is stale
    assert snapshot(env["engine"]) == before


def test_a_stale_transition_to_the_current_status_is_refused(env):
    client, headers = env["client"], env["headers"]
    opened = version(env)
    body = {"new_status": "Cancelled", "expected_status": "Ready to Dispatch", "expected_row_revision": opened}
    assert client.post(f"/api/v1/loads/{LOAD}/transition", headers=headers, json=body).status_code == 200
    before = snapshot(env["engine"])
    assert_stale(client.post(f"/api/v1/loads/{LOAD}/transition", headers=headers, json=body))
    assert snapshot(env["engine"]) == before


def test_a_stale_assignment_matching_the_current_driver_is_refused(env):
    client, headers = env["client"], env["headers"]
    opened = version(env)
    body = {"driver": "Same Driver", "truck": "T-1", "expected_driver": "", "expected_truck": "",
            "expected_row_revision": opened}
    assert client.post(f"/api/v1/loads/{LOAD}/assign-driver", headers=headers, json=body).status_code == 200
    before = snapshot(env["engine"])
    assert_stale(client.post(f"/api/v1/loads/{LOAD}/assign-driver", headers=headers, json=body))
    assert snapshot(env["engine"]) == before


# --- concurrency ---------------------------------------------------------------

def _race(functions):
    barrier = threading.Barrier(len(functions))
    outcomes = [None] * len(functions)

    def run(i, fn):
        barrier.wait()
        try:
            fn()
            outcomes[i] = "ok"
        except ConflictError:
            outcomes[i] = "conflict"
        except Exception as exc:  # noqa: BLE001 - recorded for the assertion message
            outcomes[i] = repr(exc)

    threads = [threading.Thread(target=run, args=(i, fn)) for i, fn in enumerate(functions)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    return outcomes


@pytest.mark.parametrize("round_", range(5))
def test_competing_field_updates_exactly_one_wins(env, round_):
    from application.loads.commands import update_load_fields

    actor, opened = env["actor"], version(env)
    outcomes = _race([
        lambda: update_load_fields(actor=actor, load_id=LOAD, updates={"customer": "A"}, expected_row_revision=opened),
        lambda: update_load_fields(actor=actor, load_id=LOAD, updates={"customer": "B"}, expected_row_revision=opened),
    ])
    assert sorted(outcomes) == ["conflict", "ok"], outcomes
    winner = "A" if outcomes[0] == "ok" else "B"
    assert detail(env)["customer"] == winner


@pytest.mark.parametrize("round_", range(5))
def test_competing_status_transitions_exactly_one_wins(env, round_):
    from application.loads.commands import transition_load

    actor, opened = env["actor"], version(env)
    outcomes = _race([
        lambda: transition_load(LOAD, "Cancelled", actor=actor, expected_status="Ready to Dispatch",
                                expected_row_revision=opened),
        lambda: transition_load(LOAD, "Cancelled", actor=actor, expected_status="Ready to Dispatch",
                                expected_row_revision=opened),
    ])
    assert sorted(outcomes) == ["conflict", "ok"], outcomes
    with env["engine"].connect() as conn:
        events = conn.execute(text(
            "select count(*) from status_events where load_id = :id and new_status = 'Cancelled'"), {"id": LOAD}
        ).scalar_one()
    assert events == 1


@pytest.mark.parametrize("round_", range(5))
def test_competing_assignments_exactly_one_wins(env, round_):
    from application.loads.commands import transition_load

    actor, opened = env["actor"], version(env)
    outcomes = _race([
        lambda: transition_load(LOAD, None, actor=actor, driver="Driver A", truck="T-A", expected_driver="",
                                expected_truck="", expected_row_revision=opened),
        lambda: transition_load(LOAD, None, actor=actor, driver="Driver B", truck="T-B", expected_driver="",
                                expected_truck="", expected_row_revision=opened),
    ])
    assert sorted(outcomes) == ["conflict", "ok"], outcomes
    assert detail(env)["driver_name"] == ("Driver A" if outcomes[0] == "ok" else "Driver B")


def test_repeated_writes_produce_consecutive_revisions_and_retire_every_old_one(env):
    """Measured: 200 chained writes, each from the version the previous one
    returned. Every version is distinct, and every superseded version is
    refused."""
    from application.loads.commands import save_load_note

    actor = env["actor"]
    versions = [version(env)]
    for i in range(200):
        versions.append(save_load_note(actor=actor, load_id=LOAD, note=f"n{i}",
                                       expected_row_revision=versions[-1]).row_revision)
    assert [int(v) for v in versions] == list(range(int(versions[0]), int(versions[0]) + 201))
    for old in versions[:-1:20]:
        with pytest.raises(ConflictError):
            save_load_note(actor=actor, load_id=LOAD, note="stale", expected_row_revision=old)
    assert detail(env)["dispatcher_notes"] == "n199"


def test_concurrent_writers_from_distinct_versions_never_share_a_version(env):
    """Measured: 8 threads x 25 chained writes on 8 loads at once; all 200
    resulting versions are distinct per load, and every write lands."""
    from application.loads.commands import save_load_note

    actor = env["actor"]
    with env["engine"].begin() as conn:
        ids = [conn.execute(text(
            "insert into loads (type, status, booking_number) values ('Import', 'New', :b) returning id"
        ), {"b": f"LC01B2-C{i}"}).scalar_one() for i in range(8)]
    results = {load_id: [] for load_id in ids}
    errors = []

    def writer(load_id):
        try:
            current = version(env, load_id)
            for i in range(25):
                current = save_load_note(actor=actor, load_id=load_id, note=f"{i}",
                                         expected_row_revision=current).row_revision
                results[load_id].append(current)
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc))

    threads = [threading.Thread(target=writer, args=(load_id,)) for load_id in ids]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert errors == []
    for load_id, versions in results.items():
        assert len(versions) == 25 and len(set(versions)) == 25


# --- Streamlit chain and command-level contracts --------------------------------

def test_streamlit_assignment_then_transition_chains_from_the_new_version(env):
    from application.dispatch.commands import update_dispatch_assignment
    from application.loads.commands import transition_load

    actor, opened = env["actor"], version(env)
    new_version = update_dispatch_assignment(actor=actor, load_id=LOAD, updates={"Chassis": "CH-9"},
                                             expected_driver="", expected_truck="", expected_row_revision=opened)
    assert new_version is not None and str(new_version) != str(opened)
    with pytest.raises(ConflictError):  # the page's original version is now stale
        transition_load(LOAD, "Cancelled", actor=actor, expected_status="Ready to Dispatch",
                        expected_row_revision=opened)
    result = transition_load(LOAD, "Cancelled", actor=actor, expected_status="Ready to Dispatch",
                             expected_row_revision=new_version)
    assert result.ok and result.status == "Cancelled"


def test_streamlit_page_frame_supplies_a_usable_revision(env):
    """The Streamlit pages take `row_revision` from the frame
    DispatchDatabaseClient.rows_to_dataframe() builds (through the snapshot
    in ui_components/revision_snapshot.py): an exact integer, so a current
    page write succeeds and a page whose frame predates another write is
    refused."""
    import numbers

    from application.loads.commands import update_load_fields
    from db_client import DispatchDatabaseClient

    def selected():
        frame = DispatchDatabaseClient().rows_to_dataframe()
        return frame[frame["_row_id"].astype(str) == str(LOAD)].iloc[0]

    page = selected()
    assert isinstance(page.get("row_revision"), numbers.Integral)
    assert str(int(page.get("row_revision"))) == version(env)
    update_load_fields(actor=env["actor"], load_id=LOAD, updates={"customer": "From Page"},
                       expected_row_revision=page.get("row_revision"))
    before = snapshot(env["engine"])
    with pytest.raises(ConflictError):  # the same page, not refreshed, is now stale
        update_load_fields(actor=env["actor"], load_id=LOAD, updates={"customer": "Again"},
                           expected_row_revision=page.get("row_revision"))
    assert snapshot(env["engine"]) == before
    update_load_fields(actor=env["actor"], load_id=LOAD, updates={"customer": "Refreshed"},
                       expected_row_revision=selected().get("row_revision"))


@pytest.mark.parametrize("command", [
    "update_dispatch_assignment", "apply_legacy_status_update", "save_dispatch_progress",
    "mark_load_ready_for_billing", "mark_load_ready_to_dispatch",
])
def test_streamlit_only_commands_refuse_missing_and_stale_versions(env, command):
    from application.dispatch import commands as dispatch
    from application.loads import commands as loads

    if command == "save_dispatch_progress":
        pytest.skip(
            "pre-existing schema drift: no repository migration creates loads.current_location/eta/"
            "live_load_status/live_unload_status/last_driver_update; contract covered in "
            "tests/test_lc01b2_contracts.py"
        )
    actor = env["actor"]
    calls = {
        "update_dispatch_assignment": lambda v: dispatch.update_dispatch_assignment(
            actor=actor, load_id=LOAD, updates={"Chassis": "C"}, expected_driver="", expected_truck="",
            expected_row_revision=v),
        "apply_legacy_status_update": lambda v: dispatch.apply_legacy_status_update(
            actor=actor, load_id=LOAD, updates={"Status": "Delivered"}, expected_row_revision=v),
        "save_dispatch_progress": lambda v: dispatch.save_dispatch_progress(
            actor=actor, load_id=LOAD, current_location="Here", eta_value=None, live_load_status="",
            live_unload_status="", expected_row_revision=v),
        "mark_load_ready_for_billing": lambda v: dispatch.mark_load_ready_for_billing(
            actor=actor, load_id=LOAD, expected_row_revision=v),
        "mark_load_ready_to_dispatch": lambda v: loads.mark_load_ready_to_dispatch(
            actor=actor, load_id=LOAD, driver_name="D", truck="T", chassis="C", phone="5551234567",
            message="m", expected_row_revision=v),
    }
    before = snapshot(env["engine"])
    with pytest.raises(ValidationError):
        calls[command](None)
    stale = version(env)
    touch(env["engine"])
    before = snapshot(env["engine"])
    with pytest.raises(ConflictError):
        calls[command](stale)
    assert snapshot(env["engine"]) == before
    calls[command](version(env))  # a current version still succeeds


# --- PR #40 safeguards keep precedence -----------------------------------------

def test_a_disabled_account_is_refused_before_any_version_check(env):
    engine, client, headers = env["engine"], env["client"], env["headers"]
    current = version(env)
    with engine.begin() as conn:
        conn.execute(text("update app_users set is_active = false where lower(email) = lower(:e)"),
                     {"e": env["email"]})
    before = snapshot(engine)
    response = client.post(f"/api/v1/loads/{LOAD}/notes", headers=headers,
                           json={"note": "n", "expected_row_revision": current})
    assert response.status_code == 403
    assert snapshot(engine) == before
