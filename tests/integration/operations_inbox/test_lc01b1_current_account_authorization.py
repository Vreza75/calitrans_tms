"""LC-01B.1: current-account authorization at the human command boundary.

Real application commands, real FastAPI, disposable PostgreSQL. Each of the
27 human commands is invoked with a session issued while the account was
an active admin, after the account was disabled, deleted or demoted; with a
static-token identity whose actor name matches an active admin account; and
with a service (system:) identity. Every one is refused with
AuthorizationError and leaves every table unchanged.

Also: an in-flight role change blocks a command until it commits, after
which the command sees the new role; a command's share lock makes a
concurrent disable wait; and the HTTP surface refuses a static token whose
actor matches an active account and a disabled account's still-valid
session token.
"""
from __future__ import annotations

import io
import json
import os
import secrets
import threading
import time
from unittest import mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from api.main import app
from application.auth.models import ORIGIN_STATIC_TOKEN, AuthenticatedActor, Role
from application.auth.password import hash_password
from application.auth.session_tokens import verify_session_token
from application.exceptions import AuthorizationError
from db_client import get_engine
from repositories.user_repo import create_user
from tests.version_support import current_load_revision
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

LOAD_ID = 4242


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
            conn.execute(text("""
                insert into loads (id, status, booking_number, customer)
                values (:id, 'New', 'LC01B1-BOOKING', 'Synthetic Shipper')
            """), {"id": LOAD_ID})
            item = conn.execute(text("""
                insert into order_intake (source, source_subject, raw_text, parsed_data, intake_status,
                                          request_type, conversation_key)
                values ('operations_email', 'New booking', 'Booking Number: LC01B1-1', '{}'::jsonb, 'Synced',
                        'New Booking', :k)
                returning id
            """), {"k": f"LC01B1-{uuid4().hex[:8]}"}).scalar_one()
            key = conn.execute(text("select conversation_key from order_intake where id = :i"),
                               {"i": item}).scalar_one()
        yield engine, TestClient(app), int(item), key


def account(client, role="admin"):
    """A synthetic account and a session token issued while it is active."""
    email = f"lc01b1-{role}-{uuid4().hex[:10]}@example.invalid"
    password = secrets.token_hex(20)
    create_user(email=email, display_name=f"LC-01B.1 {role}", password_hash=hash_password(password), role=role)
    login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    token = login.json()["token"]
    return email, token, verify_session_token(token)


def snapshot(engine):
    """Every row of every public table, app_users included."""
    with engine.connect() as conn:
        tables = conn.execute(text("""
            select table_name from information_schema.tables
            where table_schema = 'public' and table_type = 'BASE TABLE' order by table_name
        """)).scalars().all()
        return {t: conn.execute(text(f'select to_jsonb(r)::text from "{t}" r order by 1')).scalars().all()
                for t in tables}


def commands(item, key):
    """The 27 human commands (docs/architecture/LC_01A_COMMAND_BOUNDARY.md),
    each with arguments that pass its pre-transaction validation."""
    from application.admin import commands as admin
    from application.dispatch import commands as dispatch
    from application.documents import commands as documents
    from application.inbox import commands as inbox
    from application.loads import commands as loads
    from application.order_drafts import commands as drafts
    from application.port_houston import commands as port
    from application.work_items import commands as work_items
    from application.work_items import customer_confirmation, movement_commands

    # LC-01B.2 contract arguments. Every case here must be refused by the
    # current-account check, which runs before the version is compared.
    from tests.version_support import REVISION as V

    upload = io.BytesIO(b"%PDF-1.4 synthetic")
    upload.name = "synthetic.pdf"
    return {
        "loads.transition_load": lambda a: loads.transition_load(
            LOAD_ID, "Dispatched", actor=a, driver="D", truck="T", expected_status="New", expected_row_revision=V),
        "loads.create_load_from_work_item": lambda a: loads.create_load_from_work_item(
            item, {"Booking Number": "LC01B1-1", "Customer": "Synthetic Shipper"}, actor=a),
        "loads.update_load_from_work_item": lambda a: loads.update_load_from_work_item(
            item, LOAD_ID, {"Customer": "Changed"}, actor=a, expected_row_revision=V,
            expected_load_row_revision=V),
        "loads.mark_load_missing_info": lambda a: loads.mark_load_missing_info(
            actor=a, load_id=LOAD_ID, note="n", expected_row_revision=V),
        "loads.save_load_note": lambda a: loads.save_load_note(actor=a, load_id=LOAD_ID, note="n", expected_row_revision=V),
        "loads.verify_load_booking": lambda a: loads.verify_load_booking(actor=a, load_id=LOAD_ID, expected_row_revision=V),
        "loads.cancel_load": lambda a: loads.cancel_load(actor=a, load_id=LOAD_ID, note="n", expected_row_revision=V),
        "loads.update_load_fields": lambda a: loads.update_load_fields(
            actor=a, load_id=LOAD_ID, updates={"Customer": "Changed"}, expected_row_revision=V),
        "loads.mark_load_ready_to_dispatch": lambda a: loads.mark_load_ready_to_dispatch(
            actor=a, load_id=LOAD_ID, driver_name="D", truck="T", chassis="C", phone="5551234567", message="m",
            expected_row_revision=V),
        "dispatch.update_dispatch_assignment": lambda a: dispatch.update_dispatch_assignment(
            actor=a, load_id=LOAD_ID, updates={"Driver Name": "D"}, expected_driver="", expected_truck="",
            expected_row_revision=V),
        "dispatch.apply_legacy_status_update": lambda a: dispatch.apply_legacy_status_update(
            actor=a, load_id=LOAD_ID, updates={"Status": "Delivered"}, expected_row_revision=V),
        "dispatch.save_dispatch_progress": lambda a: dispatch.save_dispatch_progress(
            actor=a, load_id=LOAD_ID, current_location="Here", eta_value=None, live_load_status="",
            live_unload_status="", expected_row_revision=V),
        "dispatch.mark_load_ready_for_billing": lambda a: dispatch.mark_load_ready_for_billing(
            actor=a, load_id=LOAD_ID, expected_row_revision=V),
        "dispatch.log_dispatch_communication": lambda a: dispatch.log_dispatch_communication(
            actor=a, load_id=LOAD_ID, message_type="customer_note", direction="outbound", recipient="r",
            message_body="b"),
        "documents.attach_load_document": lambda a: documents.attach_load_document(
            actor=a, load_id=LOAD_ID, uploaded_file=upload),
        "admin.upsert_customer": lambda a: admin.upsert_customer(actor=a, company_name="LC01B1 Customer"),
        "admin.upsert_warehouse": lambda a: admin.upsert_warehouse(actor=a, warehouse_name="LC01B1 Warehouse"),
        "admin.upsert_carrier": lambda a: admin.upsert_carrier(actor=a, company_name="LC01B1 Carrier"),
        "admin.create_driver": lambda a: admin.create_driver(actor=a, driver_name="LC01B1 Driver"),
        "port_houston.apply_port_houston_data": lambda a: port.apply_port_houston_data(
            actor=a, load_id=LOAD_ID, updates={"Terminal": "Bayport"}, action_type="lc01b1"),
        "port_houston.apply_port_houston_extra_columns": lambda a: port.apply_port_houston_extra_columns(
            actor=a, load_id=LOAD_ID, updates={"terminal": "Bayport"}),
        "inbox.request_inbox_sync": lambda a: inbox.request_inbox_sync(actor=a),
        "order_drafts.update_order_draft": lambda a: drafts.update_order_draft(
            key, {"booking_number": "LC01B1-2"}, actor=a, expected_row_revision=V),
        "work_items.close_work_item": lambda a: work_items.close_work_item(
            item, actor=a, expected_row_revision=V),
        "work_items.link_work_item_to_load": lambda a: work_items.link_work_item_to_load(
            item, LOAD_ID, actor=a, expected_row_revision=V, expected_load_row_revision=V),
        "work_items.approve_container_movements": lambda a: movement_commands.approve_container_movements(
            actor=a, intake_id=item, conversation_key=key, expected_quantity=1),
        "work_items.confirm_work_item_customer": lambda a: customer_confirmation.confirm_work_item_customer(
            item, "Synthetic Shipper", actor=a, customer_id=1, expected_revision=0,
            expected_evidence_fingerprint="0" * 64),
    }


COMMAND_NAMES = sorted(commands(0, "k"))


def test_the_matrix_names_exactly_27_human_commands():
    assert len(COMMAND_NAMES) == 27


@pytest.fixture
def storage_ready():
    """attach_load_document checks storage before its account pre-check;
    make storage look ready and prove nothing is staged on refusal."""
    with mock.patch("services.document_storage_service.storage_owner_id", return_value="a" * 32), \
            mock.patch("services.document_storage_service.ensure_storage_available"), \
            mock.patch("services.document_storage_service.stage_upload") as stage:
        yield stage


def _refused(engine, run, actor, stage):
    before = snapshot(engine)
    with pytest.raises(AuthorizationError):
        run(actor)
    assert snapshot(engine) == before
    stage.assert_not_called()


@pytest.mark.parametrize("name", COMMAND_NAMES)
@pytest.mark.parametrize("change", ["disabled", "deleted", "demoted"])
def test_previously_issued_session_is_refused_after_the_account_changes(env, storage_ready, name, change):
    engine, client, item, key = env
    email, _token, actor = account(client)
    assert actor is not None and actor.is_human_session and actor.role is Role.ADMIN
    if change == "demoted" and name == "documents.attach_load_document":
        pytest.skip("every role holds document:attach; no demotion removes it")
    with engine.begin() as conn:
        statement = {
            "disabled": "update app_users set is_active = false where email = :e",
            "deleted": "delete from app_users where email = :e",
            "demoted": "update app_users set role = 'accounting' where email = :e",
        }[change]
        conn.execute(text(statement), {"e": email})
    _refused(engine, commands(item, key)[name], actor, storage_ready)


@pytest.mark.parametrize("name", COMMAND_NAMES)
def test_static_token_identity_matching_an_active_account_is_refused(env, storage_ready, name):
    engine, client, item, key = env
    email, _token, _actor = account(client)  # active admin account with this exact name
    static = AuthenticatedActor(actor=email, role=Role.ADMIN, origin=ORIGIN_STATIC_TOKEN)
    _refused(engine, commands(item, key)[name], static, storage_ready)


@pytest.mark.parametrize("name", COMMAND_NAMES)
@pytest.mark.parametrize("actor_name", ["system:inbox-worker", "system:inbox-scheduler", "system:outbox"])
def test_service_identities_cannot_invoke_human_commands(env, storage_ready, name, actor_name):
    engine, _client, item, key = env
    _refused(engine, commands(item, key)[name], AuthenticatedActor(actor=actor_name, role=Role.ADMIN), storage_ready)


def test_customer_confirmation_state_read_refuses_static_and_disabled_identities(env):
    from application.work_items.customer_confirmation import get_customer_confirmation_state

    engine, client, item, _key = env
    email, _token, actor = account(client, role="dispatcher")
    with pytest.raises(AuthorizationError):
        get_customer_confirmation_state(item, actor=AuthenticatedActor(email, Role.DISPATCHER, ORIGIN_STATIC_TOKEN))
    with engine.begin() as conn:
        conn.execute(text("update app_users set is_active = false where email = :e"), {"e": email})
    with pytest.raises(AuthorizationError):
        get_customer_confirmation_state(item, actor=actor)


def test_active_current_account_is_authorized(env):
    """Positive control on the same fixture: the same command and actor
    shape succeeds, and writes, while the account is active and permitted."""
    from application.loads.commands import save_load_note

    engine, client, _item, _key = env
    _email, _token, actor = account(client, role="dispatcher")
    assert save_load_note(actor=actor, load_id=LOAD_ID, note="current account ok",
                          expected_row_revision=current_load_revision(engine, LOAD_ID)).ok
    with engine.connect() as conn:
        assert conn.execute(text('select "dispatcher_notes" from loads where id = :i'),
                            {"i": LOAD_ID}).scalar_one() == "current account ok"


def test_in_flight_role_change_blocks_the_command_until_commit_then_refuses(env):
    from application.loads.commands import save_load_note

    engine, client, _item, _key = env
    email, _token, actor = account(client, role="dispatcher")
    before = snapshot(engine)
    version = current_load_revision(engine, LOAD_ID)
    outcome = {}
    change = engine.connect()
    tx = change.begin()
    change.execute(text("update app_users set role = 'accounting' where email = :e"), {"e": email})

    def run():
        try:
            save_load_note(actor=actor, load_id=LOAD_ID, note="must not land", expected_row_revision=version)
            outcome["result"] = "written"
        except AuthorizationError:
            outcome["result"] = "refused"

    worker = threading.Thread(target=run)
    worker.start()
    time.sleep(1.0)
    blocked = worker.is_alive()  # measured: waiting on the account row lock
    tx.commit()
    change.close()
    worker.join(timeout=30)
    assert blocked, "the command must wait for the uncommitted role change"
    assert outcome.get("result") == "refused"
    assert {t: rows for t, rows in snapshot(engine).items() if t != "app_users"} == \
        {t: rows for t, rows in before.items() if t != "app_users"}


def test_command_share_lock_makes_a_concurrent_disable_wait(env):
    from sqlalchemy.exc import OperationalError

    from application.auth.current import authorize_current
    from application.auth.permissions import Permission
    from db_client import transaction

    engine, client, _item, _key = env
    email, _token, actor = account(client, role="dispatcher")
    with transaction() as conn:
        authorize_current(conn, actor, Permission.LOAD_EDIT)
        with engine.connect() as other:
            other.execute(text("set lock_timeout = '500ms'"))
            with pytest.raises(OperationalError, match="lock timeout"):
                other.execute(text("update app_users set is_active = false where email = :e"), {"e": email})


def test_http_refuses_static_token_matching_active_account_and_disabled_session(env, monkeypatch):
    engine, client, _item, _key = env
    email, token, _actor = account(client, role="dispatcher")
    monkeypatch.setenv("API_AUTH_TOKENS", json.dumps([{"token": "lc01b1-static", "actor": email, "role": "dispatcher"}]))
    before = snapshot(engine)

    static = client.put(f"/api/v1/loads/{LOAD_ID}", json={"updates": {"Customer": "Changed"}, "expected_row_revision": current_load_revision(engine, LOAD_ID)},
                        headers={"Authorization": "Bearer lc01b1-static"})
    assert static.status_code == 403, static.text
    assert snapshot(engine) == before

    allowed = client.put(f"/api/v1/loads/{LOAD_ID}", json={"updates": {"Customer": "Changed"}, "expected_row_revision": current_load_revision(engine, LOAD_ID)},
                         headers={"Authorization": f"Bearer {token}"})
    assert allowed.status_code == 200, allowed.text

    with engine.begin() as conn:
        conn.execute(text("update app_users set is_active = false where email = :e"), {"e": email})
    before = snapshot(engine)
    disabled = client.put(f"/api/v1/loads/{LOAD_ID}", json={"updates": {"Customer": "Again"}, "expected_row_revision": current_load_revision(engine, LOAD_ID)},
                          headers={"Authorization": f"Bearer {token}"})
    assert disabled.status_code == 403, disabled.text
    assert snapshot(engine) == before


def test_dev_mode_env_vars_grant_nothing_over_http(env, monkeypatch):
    engine, client, _item, _key = env
    monkeypatch.setenv("API_AUTH_DEV_MODE", "true")
    monkeypatch.setenv("STREAMLIT_AUTH_DEV_MODE", "true")
    before = snapshot(engine)
    assert client.get("/api/v1/me").status_code == 401
    assert client.put(f"/api/v1/loads/{LOAD_ID}", json={"updates": {"Customer": "X"}, "expected_row_revision": current_load_revision(engine, LOAD_ID)}).status_code == 401
    assert snapshot(engine) == before
