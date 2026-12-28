"""LC-01B.1-P2-CLOSURE: immutable session account identity (P2-01) and
document staging cleanup (P2-02).

Real FastAPI, real application commands, disposable PostgreSQL and an
isolated local storage root. Written against public surfaces only (HTTP
login, signed sessions, attach_load_document) so the same file reproduces
both defects at the reviewed head 17b5a14 and proves closure after it.
"""
from __future__ import annotations

import io
import os
import secrets
import threading
import time
from pathlib import Path
from unittest import mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from api.main import app
from application.auth.password import hash_password
from application.auth.session_tokens import verify_session_token
from application.exceptions import AuthorizationError
from db_client import get_engine
from repositories.user_repo import create_user
from tests.version_support import REVISION, current_load_revision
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

LOAD_ID = 5151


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
            # The shared reset restarts document ids but keeps outbox_events;
            # a stale "document_finalize:1" would swallow this test's event.
            conn.execute(text("truncate table outbox_events restart identity"))
            conn.execute(text("insert into loads (id, status, booking_number, customer) "
                              "values (:id, 'New', 'P2-CLOSURE', 'Synthetic Shipper')"), {"id": LOAD_ID})
        yield engine, TestClient(app)


def new_account(email, role="dispatcher"):
    password = secrets.token_hex(20)
    account_id = create_user(email=email, display_name=f"P2 {role}", password_hash=hash_password(password), role=role)
    return account_id, password


def login(client, email, password):
    response = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["token"]


def put_note(client, token, note):
    # LC-01B.2: sent at the load's current version (this suite tests
    # authorization, not concurrency).
    import db_client

    with db_client.transaction() as conn:
        version = current_load_revision(conn, LOAD_ID)
    return client.put(f"/api/v1/loads/{LOAD_ID}", json={"updates": {"dispatcher_notes": note},
                                                         "expected_row_revision": version},
                      headers={"Authorization": f"Bearer {token}"})


def notes(engine):
    with engine.connect() as conn:
        return conn.execute(text("select dispatcher_notes from loads where id = :i"), {"i": LOAD_ID}).scalar_one()


def email():
    return f"p2-{uuid4().hex[:10]}@example.invalid"


# --- P2-01: immutable session account identity ---------------------------------

@pytest.mark.parametrize("replacement_role", ["dispatcher", "admin"])
def test_deleted_account_session_stays_refused_after_email_reuse(env, replacement_role):
    """Equal or higher role on the replacement account must not revive the
    old session; the replacement authenticates only with its own session."""
    engine, client = env
    address = email()
    _old_id, old_password = new_account(address, "dispatcher")
    old_token = login(client, address, old_password)
    assert put_note(client, old_token, "before delete").status_code == 200

    with engine.begin() as conn:
        conn.execute(text("delete from app_users where lower(email) = lower(:e)"), {"e": address})
    _new_id, new_password = new_account(address, replacement_role)

    refused = put_note(client, old_token, "old session after reuse")
    assert refused.status_code in (401, 403), refused.text
    assert notes(engine) == "before delete"

    new_token = login(client, address, new_password)
    assert put_note(client, new_token, "replacement's own session").status_code == 200
    assert notes(engine) == "replacement's own session"
    refused_again = put_note(client, old_token, "old session still")
    assert refused_again.status_code in (401, 403)
    assert notes(engine) == "replacement's own session"


def test_deleted_account_streamlit_session_stays_refused_after_email_reuse(env):
    """The same invariant for a Streamlit session (the actor the login form
    stores, and the cookie-restored actor)."""
    from application.auth.queries import authenticate_user
    from application.auth.session_tokens import issue_session_token
    from application.loads.commands import save_load_note

    engine, _client = env
    address = email()
    _old_id, old_password = new_account(address, "dispatcher")
    streamlit_actor = authenticate_user(address, old_password)
    cookie_actor = verify_session_token(issue_session_token(streamlit_actor))
    with engine.begin() as conn:
        conn.execute(text("delete from app_users where lower(email) = lower(:e)"), {"e": address})
    new_account(address, "admin")
    for actor in (streamlit_actor, cookie_actor):
        with pytest.raises(AuthorizationError):
            save_load_note(actor=actor, load_id=LOAD_ID, note="must not land", expected_row_revision=REVISION)
    assert notes(engine) is None


def test_authorization_uses_the_original_accounts_current_status_and_role(env):
    engine, client = env
    address = email()
    account_id, password = new_account(address, "dispatcher")
    token = login(client, address, password)
    with engine.begin() as conn:
        conn.execute(text("update app_users set role = 'accounting' where id = :i"), {"i": account_id})
    assert put_note(client, token, "demoted").status_code == 403
    with engine.begin() as conn:
        conn.execute(text("update app_users set role = 'dispatcher', is_active = false where id = :i"), {"i": account_id})
    assert put_note(client, token, "disabled").status_code == 403
    with engine.begin() as conn:
        conn.execute(text("update app_users set is_active = true where id = :i"), {"i": account_id})
    assert put_note(client, token, "restored").status_code == 200
    assert notes(engine) == "restored"


def test_concurrent_role_change_on_the_original_account_is_honoured(env):
    from application.loads.commands import save_load_note

    engine, client = env
    address = email()
    account_id, password = new_account(address, "dispatcher")
    actor = verify_session_token(login(client, address, password))
    change = engine.connect()
    tx = change.begin()
    change.execute(text("update app_users set role = 'accounting' where id = :i"), {"i": account_id})
    outcome = {}

    def run():
        try:
            save_load_note(actor=actor, load_id=LOAD_ID, note="must not land", expected_row_revision=REVISION)
            outcome["r"] = "written"
        except AuthorizationError:
            outcome["r"] = "refused"

    worker = threading.Thread(target=run)
    worker.start()
    time.sleep(1.0)
    blocked = worker.is_alive()
    tx.commit()
    change.close()
    worker.join(timeout=30)
    assert blocked and outcome.get("r") == "refused"
    assert notes(engine) is None


def test_legacy_session_token_without_account_id_is_rejected(env):
    """A token signed with the right secret but carrying no account id (the
    shape issued before this change) is not silently upgraded."""
    import base64
    import json

    from application.auth import session_tokens

    engine, client = env
    address = email()
    new_account(address, "admin")
    payload = {"actor": address, "role": "admin", "exp": int(time.time()) + 600}
    body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).rstrip(b"=")
    legacy = f"{body.decode()}.{session_tokens._sign(body, session_tokens._secret())}"
    assert verify_session_token(legacy) is None
    assert client.get("/api/v1/me", headers={"Authorization": f"Bearer {legacy}"}).status_code == 401
    assert put_note(client, legacy, "legacy").status_code == 401
    assert notes(engine) is None


def test_largest_account_id_round_trips_exactly(env):
    """app_users.id is a 32-bit serial; the largest id must resolve to
    exactly that account through login, the token and the command check.
    (Ids beyond JavaScript's safe-integer range are covered at the token
    level in tests/test_session_tokens.py: the id travels as a decimal
    string and the web client never decodes the token.)"""
    engine, client = env
    largest = 2**31 - 1
    address = email()
    with engine.begin() as conn:
        conn.execute(text("insert into app_users (id, email, display_name, password_hash, role) "
                          "values (:i, :e, 'largest', :h, 'dispatcher')"),
                     {"i": largest, "e": address, "h": hash_password("largest-id-password-1")})
    try:
        token = login(client, address, "largest-id-password-1")
        assert verify_session_token(token).account_id == largest
        assert put_note(client, token, "largest id").status_code == 200
        with engine.begin() as conn:
            conn.execute(text("update app_users set is_active = false where id = :i"), {"i": largest})
        assert put_note(client, token, "largest disabled").status_code == 403
        assert notes(engine) == "largest id"
    finally:
        # app_users is not reset between tests; leave no top-id account for
        # suites sharing this database.
        with engine.begin() as conn:
            conn.execute(text("delete from app_users where id = :i"), {"i": largest})


def test_service_identities_remain_separate(env):
    from application.auth.models import AuthenticatedActor, Role
    from application.loads.commands import save_load_note

    engine, _client = env
    with pytest.raises(AuthorizationError):
        save_load_note(actor=AuthenticatedActor("system:inbox-worker", Role.ADMIN), load_id=LOAD_ID, note="x",
                       expected_row_revision=REVISION)
    assert notes(engine) is None


# --- P2-02: document staging cleanup -------------------------------------------

@pytest.fixture
def storage_root(monkeypatch, tmp_path):
    import config
    import services.document_storage_service as storage

    values = {"DOCUMENT_STORAGE_BACKEND": "local"}
    original = config.get_secret
    monkeypatch.setattr(config, "get_secret", lambda name, default=None: values.get(name, original(name, default)))
    root = tmp_path / "storage-root"
    monkeypatch.setattr(storage, "DOCUMENT_STORAGE_DIR", str(root))
    return root


def upload():
    data = io.BytesIO(b"%PDF-1.4 synthetic P2-02")
    data.name = "synthetic.pdf"
    return data


def rows(engine):
    with engine.connect() as conn:
        return (conn.execute(text("select count(*) from documents")).scalar_one(),
                conn.execute(text("select count(*) from outbox_events")).scalar_one())


def staged_files(root: Path):
    staging = root / ".staging"
    return sorted(p.name for p in staging.glob("*")) if staging.exists() else []


def human(client, role="dispatcher"):
    address = email()
    account_id, password = new_account(address, role)
    return account_id, verify_session_token(login(client, address, password))


def test_account_disabled_before_upload_creates_no_storage_artifacts(env, storage_root):
    from application.documents.commands import attach_load_document

    engine, client = env
    account_id, actor = human(client)
    with engine.begin() as conn:
        conn.execute(text("update app_users set is_active = false where id = :i"), {"i": account_id})
    with pytest.raises(AuthorizationError):
        attach_load_document(actor=actor, load_id=LOAD_ID, uploaded_file=upload())
    assert rows(engine) == (0, 0)
    assert not (storage_root / ".storage_owner").exists(), "no storage-owner marker for a rejected first request"
    assert staged_files(storage_root) == []


def _attach_with(engine, root, actor, *, after_stage=None, patch_target=None):
    import services.document_storage_service as storage
    from application.documents.commands import attach_load_document

    real_stage = storage.stage_upload

    def staging_then(*args, **kwargs):
        result = real_stage(*args, **kwargs)
        if after_stage:
            after_stage()
        return result

    patches = [mock.patch.object(storage, "stage_upload", side_effect=staging_then)]
    if patch_target:
        patches.append(mock.patch(patch_target, side_effect=RuntimeError("synthetic failure")))
    for p in patches:
        p.start()
    try:
        attach_load_document(actor=actor, load_id=LOAD_ID, uploaded_file=upload())
    finally:
        for p in patches:
            p.stop()


def test_account_revoked_between_precheck_and_final_transaction(env, storage_root):
    engine, client = env
    account_id, actor = human(client)

    def revoke():
        with engine.begin() as conn:
            conn.execute(text("update app_users set is_active = false where id = :i"), {"i": account_id})

    with pytest.raises(AuthorizationError):
        _attach_with(engine, storage_root, actor, after_stage=revoke)
    assert rows(engine) == (0, 0)
    assert staged_files(storage_root) == [], "this request's staged file must be removed"


@pytest.mark.parametrize("target", [
    "repositories.document_repo.insert_pending_document",
    "repositories.outbox_repo.enqueue_outbox_event",
])
def test_database_insert_or_outbox_failure_leaves_no_row_or_staged_file(env, storage_root, target):
    engine, client = env
    _account_id, actor = human(client)
    with pytest.raises(RuntimeError, match="synthetic failure"):
        _attach_with(engine, storage_root, actor, patch_target=target)
    assert rows(engine) == (0, 0)
    assert staged_files(storage_root) == []


def test_cleanup_removes_only_this_requests_staged_file(env, storage_root):
    """Another request's staged file and committed documents are untouched."""
    from application.documents.commands import attach_load_document

    engine, client = env
    _account_id, actor = human(client)
    document_id = attach_load_document(actor=actor, load_id=LOAD_ID, uploaded_file=upload())
    committed = sorted(p.relative_to(storage_root).as_posix() for p in storage_root.rglob("*")
                       if p.is_file() and ".staging" not in p.parts)
    other = storage_root / ".staging" / f"{uuid4().hex}.staging"
    other.write_bytes(b"another request's bytes")
    with pytest.raises(RuntimeError):
        _attach_with(engine, storage_root, actor, patch_target="repositories.document_repo.insert_pending_document")
    assert staged_files(storage_root) == [other.name]
    assert sorted(p.relative_to(storage_root).as_posix() for p in storage_root.rglob("*")
                  if p.is_file() and ".staging" not in p.parts) == committed
    with engine.connect() as conn:
        assert conn.execute(text("select status from documents where id = :i"), {"i": document_id}).scalar_one() \
            == "available"


def test_successful_upload_still_finalizes(env, storage_root):
    from application.documents.commands import attach_load_document

    engine, client = env
    _account_id, actor = human(client)
    document_id = attach_load_document(actor=actor, load_id=LOAD_ID, uploaded_file=upload())
    with engine.connect() as conn:
        status, checksum = conn.execute(text("select status, checksum from documents where id = :i"),
                                        {"i": document_id}).one()
    assert status == "available" and checksum
    assert staged_files(storage_root) == []
    assert (storage_root / ".storage_owner").exists()


def _transaction_failing(*, at: str):
    """db_client.transaction whose second use (the final write transaction;
    the first is the account pre-check) fails on open, or fails after the
    real commit (an ambiguous commit error)."""
    import contextlib

    import db_client

    real = db_client.transaction
    calls = {"n": 0}

    @contextlib.contextmanager
    def wrapped(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2 and at == "open":
            raise ConnectionError("synthetic: could not open the write transaction")
        with real(*args, **kwargs) as conn:
            yield conn
        if calls["n"] == 2 and at == "commit":
            raise ConnectionError("synthetic: commit outcome unknown")

    return mock.patch.object(db_client, "transaction", wrapped)


def test_write_transaction_that_cannot_open_removes_the_staged_file(env, storage_root):
    from application.documents.commands import attach_load_document

    engine, client = env
    _account_id, actor = human(client)
    with _transaction_failing(at="open"), pytest.raises(ConnectionError):
        attach_load_document(actor=actor, load_id=LOAD_ID, uploaded_file=upload())
    assert rows(engine) == (0, 0)
    assert staged_files(storage_root) == []


def test_ambiguous_commit_failure_keeps_the_staged_file_for_recovery(env, storage_root):
    """The commit happened but its outcome looked unknown: the staged file
    must stay, so the committed row's finalize event can still complete."""
    from application.documents.commands import attach_load_document

    engine, client = env
    _account_id, actor = human(client)
    with _transaction_failing(at="commit"), pytest.raises(ConnectionError):
        attach_load_document(actor=actor, load_id=LOAD_ID, uploaded_file=upload())
    assert rows(engine) == (1, 1)
    assert len(staged_files(storage_root)) == 1
