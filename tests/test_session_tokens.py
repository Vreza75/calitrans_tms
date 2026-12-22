from __future__ import annotations

import time

import pytest

from application.auth.models import ORIGIN_HUMAN_SESSION, AuthenticatedActor, Role
from application.auth.session_tokens import issue_session_token, verify_session_token


@pytest.fixture(autouse=True)
def _session_secret(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET_KEY", "test-secret-key-do-not-use-in-prod")


def test_issue_then_verify_round_trips_the_actor() -> None:
    actor = AuthenticatedActor(actor="dispatcher@calitranscorp.com", role=Role.DISPATCHER, origin=ORIGIN_HUMAN_SESSION, account_id=7)
    token = issue_session_token(actor)

    resolved = verify_session_token(token)

    assert resolved == actor
    assert resolved.is_human_session  # LC-01B.1: signed sessions are human sessions


def test_verify_rejects_tampered_payload() -> None:
    actor = AuthenticatedActor(actor="dispatcher@calitranscorp.com", role=Role.DISPATCHER, origin=ORIGIN_HUMAN_SESSION, account_id=7)
    token = issue_session_token(actor)
    payload_b64, _, signature = token.rpartition(".")

    tampered = f"{payload_b64}x.{signature}"

    assert verify_session_token(tampered) is None


def test_verify_rejects_tampered_signature() -> None:
    actor = AuthenticatedActor(actor="dispatcher@calitranscorp.com", role=Role.DISPATCHER, origin=ORIGIN_HUMAN_SESSION, account_id=7)
    token = issue_session_token(actor)
    payload_b64, _, signature = token.rpartition(".")

    tampered = f"{payload_b64}.{signature[:-1]}x"

    assert verify_session_token(tampered) is None


def test_verify_rejects_expired_token() -> None:
    actor = AuthenticatedActor(actor="dispatcher@calitranscorp.com", role=Role.DISPATCHER, origin=ORIGIN_HUMAN_SESSION, account_id=7)
    token = issue_session_token(actor, ttl_seconds=1)

    # Wide margin (not 1.0-1.x seconds) - avoids flaking on a loaded CI/
    # dev machine where scheduler jitter can eat into a tight buffer.
    time.sleep(3)

    assert verify_session_token(token) is None


def test_verify_rejects_garbage_token() -> None:
    assert verify_session_token("not-a-real-token") is None
    assert verify_session_token("") is None


def test_issue_fails_closed_when_secret_not_configured(monkeypatch) -> None:
    monkeypatch.delenv("SESSION_SECRET_KEY", raising=False)
    actor = AuthenticatedActor(actor="dispatcher@calitranscorp.com", role=Role.DISPATCHER, origin=ORIGIN_HUMAN_SESSION, account_id=7)

    with pytest.raises(RuntimeError):
        issue_session_token(actor)


def test_verify_returns_none_when_secret_not_configured(monkeypatch) -> None:
    actor = AuthenticatedActor(actor="dispatcher@calitranscorp.com", role=Role.DISPATCHER, origin=ORIGIN_HUMAN_SESSION, account_id=7)
    token = issue_session_token(actor)

    monkeypatch.delenv("SESSION_SECRET_KEY", raising=False)

    assert verify_session_token(token) is None


def test_verify_rejects_unknown_role_in_payload() -> None:
    import base64
    import json
    import time as time_module

    from application.auth import session_tokens as session_tokens_module

    payload = {"actor": "someone@calitranscorp.com", "role": "superuser", "exp": int(time_module.time()) + 3600}
    payload_b64 = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).rstrip(b"=")
    signature = session_tokens_module._sign(payload_b64, session_tokens_module._secret())
    forged_token = f"{payload_b64.decode('ascii')}.{signature}"

    assert verify_session_token(forged_token) is None


# --- LC-01B.1-P2-01: sessions are bound to an immutable account id ------------

def _signed(payload: dict) -> str:
    import base64
    import json

    from application.auth import session_tokens as module

    body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).rstrip(b"=")
    return f"{body.decode('ascii')}.{module._sign(body, module._secret())}"


def _payload(**extra) -> dict:
    import time as time_module

    return {"actor": "dispatcher@calitranscorp.com", "role": "dispatcher", "exp": int(time_module.time()) + 3600, **extra}


def test_token_carries_the_account_id_as_a_decimal_string() -> None:
    import base64
    import json

    token = issue_session_token(AuthenticatedActor("d@example.test", Role.DISPATCHER, ORIGIN_HUMAN_SESSION, account_id=42))
    body = token.rpartition(".")[0]
    payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    assert payload["uid"] == "42" and isinstance(payload["uid"], str)


def test_account_ids_beyond_javascript_safe_integers_round_trip_exactly() -> None:
    for account_id in (2**53 + 1, 2**63 - 1):
        token = issue_session_token(AuthenticatedActor("d@example.test", Role.DISPATCHER, ORIGIN_HUMAN_SESSION,
                                                       account_id=account_id))
        assert verify_session_token(token).account_id == account_id


def test_legacy_token_without_account_id_is_invalid() -> None:
    assert verify_session_token(_signed(_payload())) is None


@pytest.mark.parametrize("uid", [7, 7.0, True, None, "", "0", "-7", "07", "7 ", "1e3", "0x7", str(2**63)])
def test_non_canonical_account_ids_are_invalid(uid) -> None:
    assert verify_session_token(_signed(_payload(uid=uid))) is None


@pytest.mark.parametrize("account_id", [None, 0, -1, True])
def test_no_token_is_issued_without_a_real_account_id(account_id) -> None:
    with pytest.raises(ValueError):
        issue_session_token(AuthenticatedActor("d@example.test", Role.DISPATCHER, ORIGIN_HUMAN_SESSION,
                                               account_id=account_id))
