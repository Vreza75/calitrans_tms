"""LC-01B.3 M-01 design evidence: synthetic contract scenarios for P2-02
(unresolved request identity) and P2-03 (SMS reconciliation).

This is a *reference model* of the contracts in LC_01B3_M01_REQUEST_LEDGER.md
(sections 4.1, 4.3, 4.6, 4.12) with one test per scenario. Revision 5: the
ledger is retained (no purge), there is no commit deadline, close is admitted at
any age after issue, and every path that returns or acknowledges an outcome
compares the stored command identity (command, aggregate type, aggregate id).
Revision 8 (simplified MVP): close always blocks an id but answers "not
executed" only after the latest recovery boundary; earlier ids with no row are
'outcome_unknown', refused for execution, and resolved only by an active manager
or administrator (U1 to U11). Revision 6/7 scenarios belong to superseded
designs and are not part of this model. It is not runtime code
and proves nothing about an implementation; it makes the required behaviour
precise and executable, and the implementation's tests (section 6, step 3)
must reproduce these scenarios against the real client, API and database.

The file is deliberately not named test_*.py, so a plain `pytest -q` at the
repository root (CI) does not collect it. Run it explicitly:
    python -m pytest -q docs/architecture/evidence/lc01b3_design/contract_scenarios.py
"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass, field

import pytest

HOUR = 3600.0
WINDOW, SKEW = 24 * HOUR, 300.0


# --------------------------------------------------------------------------- server model (section 4.1, 4.3)
@dataclass
class Row:
    kind: str                 # "command" | "closed"
    identity: tuple           # (command, aggregate type, aggregate id)
    request_hash: str | None
    result: dict | None
    admitted_at: float


MANAGER, ADMIN, FORMER = "5", "6", "7"


@dataclass
class Server:
    """Ledger semantics only: account-scoped key, admission window at the claim
    instant (command claims only), closed claims at any age, retained rows,
    identity-checked replay, close and lookup."""
    now: float = 0.0
    rows: dict = field(default_factory=dict)          # (account, rid) -> Row (committed)
    in_flight: dict = field(default_factory=dict)     # (account, rid) -> Row (admitted, uncommitted)
    executions: list = field(default_factory=list)    # business effects actually committed (never rolled back)
    permissions: dict = field(default_factory=dict)   # account -> set of commands it may run
    # Revision 8 (all part of the database except executions):
    boundaries: list = field(default_factory=list)    # recovery boundary times (the migration records the first)
    resolutions: dict = field(default_factory=dict)   # (account, rid) -> {resolution, by, evidence}
    roles: dict = field(default_factory=dict)         # account -> (role, active)

    # ---- revision 8: recovery boundary
    def before_boundary(self, rid):
        return not self.boundaries or self._issued(rid) < max(self.boundaries) + SKEW

    def _resolver(self, account):
        role, active = self.roles.get(account, (None, False))
        return active and role in ("manager", "admin")

    def record_boundary(self, operator):
        """Step 4 of the supported procedure (section 4.12)."""
        if not self._resolver(operator):
            return {"status": 403, "error": "not_authorized_for_recovery"}            # P4E14
        if self.in_flight:
            return {"status": 409, "error": "maintenance_isolation_incomplete"}      # 55P03
        latest = max([*self.boundaries, *(r.admitted_at for r in self.rows.values())], default=None)
        if latest is not None and self.now <= latest:
            return {"status": 409, "error": "ledger_clock_regression"}               # P4E09
        self.boundaries.append(self.now)
        return {"status": 200, "accepting_from": self.now + SKEW}

    def backup(self):
        return deepcopy({"rows": self.rows, "boundaries": self.boundaries, "resolutions": self.resolutions})

    def restore(self, snapshot):
        """Any restore to an earlier backup (in place, copy, logical, provider): the database returns to the
        snapshot; effects outside it (executions, provider calls) stay. No boundary is recorded by itself."""
        snap = deepcopy(snapshot)
        self.rows, self.boundaries, self.resolutions = snap["rows"], snap["boundaries"], snap["resolutions"]
        self.in_flight.clear()

    def drop_ledger(self):
        """Destructive rollback and re-application: the migration records a new first boundary."""
        self.rows, self.resolutions, self.in_flight = {}, {}, {}
        self.boundaries = [self.now]

    def restart(self):
        """Application or database restart without data loss: in-flight transactions roll back; no boundary
        (the automatic restart boundary is deferred, SD6)."""
        self.in_flight.clear()

    def resolve(self, resolver, account, rid, identity, resolution, evidence):
        if not self._resolver(resolver):
            return {"status": 403, "error": "not_authorized_for_recovery"}            # P4E14
        row = self.rows.get((account, rid))
        if row is None:
            return {"status": 409, "error": "resolution_not_applicable"}             # P4E15
        if row.identity != identity:
            return {"status": 422, "error": "request_id_reused"}                     # P4E05
        if row.kind != "closed" or row.result.get("outcome") != "unknown":
            return {"status": 409, "error": "resolution_not_applicable"}
        assert resolution in ("executed", "not_executed") and evidence.strip()
        key = (account, rid)
        if key in self.resolutions:
            return {"status": 200, "state": "already_resolved", "result": self._row_state(row, key)["result"]}
        self.resolutions[key] = {"resolution": resolution, "by": resolver, "evidence": evidence}
        return {"status": 200, "state": "resolved", "result": self._row_state(row, key)["result"]}

    def _row_state(self, row, key, closed_word="closed"):
        if row.kind == "command":
            return {"state": "committed", "result": row.result}
        if row.result.get("outcome") != "unknown":
            return {"state": closed_word, "result": row.result}
        res = self.resolutions.get(key)
        if res is None:
            return {"state": "outcome_unknown", "result": row.result}
        return {"state": "resolved", "result": {**row.result, "resolution": res["resolution"]}}

    def _authorize(self, account, command):
        if command not in self.permissions.get(account, set()):
            return {"status": 403}
        return None

    @staticmethod
    def _issued(rid):
        return rid[1]  # model ids are (nonce, issued_at)

    def _window(self, rid, limit):
        issued = self._issued(rid)
        if self.now > issued + limit:
            return {"status": 422, "error": "request_expired"}
        if self.now < issued - SKEW:
            return {"status": 422, "error": "request_clock_skew"}
        return None

    def begin_command(self, account, rid, identity, request_hash, effect):
        """Claim admitted now; the effect commits later (commit_command)."""
        refused = self._authorize(account, identity[0]) or self._window(rid, WINDOW)
        if refused:
            return refused
        key = (account, rid)
        if key in self.in_flight:
            return {"status": "waiting"}  # the real claim blocks on the unique key
        row = self.rows.get(key)
        if row:
            return self._conflict(row, identity, request_hash)
        if self.before_boundary(rid):
            return {"status": 409, "error": "request_outcome_unknown"}                # P4E07 (revision 8)
        self.in_flight[key] = Row("command", identity, request_hash, {"effect": effect}, self.now)
        return {"status": "admitted"}

    def commit_command(self, account, rid):
        key = (account, rid)
        row = self.in_flight.pop(key)   # no deadline: an admitted claim may commit at any later time
        if key in self.rows:  # a close won the key meanwhile: impossible, the close waits; kept as a guard
            raise AssertionError("two claims committed for one key")
        self.rows[key] = row
        self.executions.append((account, row.result["effect"]))
        return {"status": 200, "result": row.result}

    def rollback_command(self, account, rid):
        self.in_flight.pop((account, rid))

    def command(self, account, rid, identity, request_hash, effect):
        started = self.begin_command(account, rid, identity, request_hash, effect)
        return self.commit_command(account, rid) if started["status"] == "admitted" else started

    @staticmethod
    def _conflict(row, identity, request_hash):
        if row.identity != identity:
            return {"status": 422, "error": "request_id_reused"}          # P4E05, nothing disclosed
        if row.kind == "closed":
            return {"status": 409, "error": "request_closed"}             # P4E06
        if row.request_hash != request_hash:
            return {"status": 422, "error": "request_id_reused"}
        return {"status": 200, "result": row.result, "replayed": True}

    def close(self, account, rid, identity):
        refused = self._authorize(account, identity[0])
        if not refused and self.now < self._issued(rid) - SKEW:
            refused = {"status": 422, "error": "request_clock_skew"}       # no upper bound on a close
        if refused:
            return refused
        key = (account, rid)
        if key in self.in_flight:
            return {"status": "waiting"}                                 # the real close blocks on the unique key
        row = self.rows.get(key)
        if row:
            if row.identity != identity:
                return {"status": 422, "error": "request_id_reused"}      # P4E05, nothing disclosed
            return {"status": 200, **self._row_state(row, key, "already_closed")}
        if self.before_boundary(rid):                                     # revision 8: block, prove nothing
            self.rows[key] = Row("closed", identity, None, {"closed": True, "outcome": "unknown"}, self.now)
            return {"status": 200, "state": "outcome_unknown"}
        self.rows[key] = Row("closed", identity, None, {"closed": True}, self.now)
        return {"status": 200, "state": "closed"}

    def lookup(self, account, rid, identity):
        refused = self._authorize(account, identity[0])
        if refused:
            return refused
        row = self.rows.get((account, rid))  # never another account's row: the key includes the account
        if row is None:
            if self.before_boundary(rid):
                return {"status": 404, "state": "outcome_unknown"}         # revision 8: history may be incomplete
            return {"status": 404, "state": "no_record"}                 # not proof: an original may be in flight
        if row.identity != identity:
            return {"status": 422, "error": "request_id_reused"}
        return {"status": 200, **self._row_state(row, (account, rid))}


# --------------------------------------------------------------------------- client model (section 4.1)
SENSITIVE_FIELDS = ("message_body", "phone", "filename", "file_bytes")


def fingerprint(payload: dict) -> str:
    """Deterministic digest of the transport payload; files as digest + size."""
    canonical = dict(payload)
    if "file_bytes" in canonical:
        data = canonical.pop("file_bytes")
        canonical["file"] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
        canonical.pop("filename", None)
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class Storage(dict):
    """Same-origin browser persistence: survives dialog close, refresh, remount, sign-out."""


class PendingRegister:
    """One per mounted UI; all instances share the browser's Storage."""

    def __init__(self, storage: Storage, account_id: str):
        self.storage, self.account_id = storage, account_id

    def _key(self):
        return f"calitrans.pending.v1.{self.account_id}"

    def records(self):
        return [r for r in self.storage.get(self._key(), []) if r["account_id"] == self.account_id]

    def record(self, rid, command, payload, aggregate):
        entry = {"account_id": self.account_id, "request_id": rid, "command": command,
                 "fingerprint": fingerprint(payload), "aggregate": aggregate, "state": "submitting"}
        self.storage.setdefault(self._key(), []).append(entry)  # write-ahead: before transmission
        return entry

    def set_state(self, rid, state):
        for r in self.storage.get(self._key(), []):
            if r["request_id"] == rid:
                r["state"] = state

    def get(self, rid):
        return next(r for r in self.records() if r["request_id"] == rid)


NEW_ACTION_ALLOWED = {"committed", "expired_with_outcome", "definitively_refused", "closed_not_executed",
                      "operator_reviewed", "resolved_executed", "resolved_not_executed"}
# Revision 8: 'needs_resolution' (an outcome a manager or administrator must resolve) blocks a new action,
# so a known unresolved operation is repeated only after an authorized, audited resolution.


def identity_of(entry):
    return (entry["command"], entry["aggregate"]["type"], entry["aggregate"]["id"])


def can_start_new_action(entry) -> bool:
    return entry["state"] in NEW_ACTION_ALLOWED


def exact_retry_allowed(entry, reentered_payload) -> bool:
    return fingerprint(reentered_payload) == entry["fingerprint"]


def _settled(found, expired):
    if found["state"] == "resolved":
        return "resolved_" + found["result"]["resolution"]
    if found["state"] == "outcome_unknown":
        return "needs_resolution"
    return {"committed": "expired_with_outcome" if expired else "committed",
            "closed": "closed_not_executed", "already_closed": "closed_not_executed"}[found["state"]]


def recover(server: Server, register: PendingRegister, rid, *, close_if_unknown=False):
    """Revision-8 recovery: lookup first (identity-checked); otherwise close, which always blocks the id
    and answers "not executed" only for an id from after the latest recovery boundary. Anything else is
    'needs_resolution' until an active manager or administrator resolves it."""
    entry = register.get(rid)
    identity = identity_of(entry)
    found = server.lookup(register.account_id, rid, identity)
    if found["status"] == 403:
        return "forbidden"
    if found["status"] == 422:
        register.set_state(rid, "identity_mismatch")      # never shown as this request's outcome
        return "identity_mismatch"
    expired = server.now > rid[1] + WINDOW
    if found["status"] == 200:
        state = _settled(found, expired)
        register.set_state(rid, state)
        return state
    if found["state"] == "outcome_unknown" and not close_if_unknown:
        register.set_state(rid, "needs_resolution")
        return "needs_resolution"
    if not close_if_unknown:
        register.set_state(rid, "outcome_unknown")
        return "outcome_unknown"
    closed = server.close(register.account_id, rid, identity)
    if closed["status"] == "waiting":
        return "waiting"
    if closed["status"] == 422:
        register.set_state(rid, "identity_mismatch")
        return "identity_mismatch"
    state = _settled(closed, expired)
    register.set_state(rid, state)
    return state


# --------------------------------------------------------------------------- fixtures
ACCOUNT, OTHER = "17", "18"
CMD = "dispatch.log_communication"
PAYLOAD = {"load_id": "9007199254740993", "message_body": "Gate 4, PIN 5521", "phone": "+15555550123",
           "expected_row_revision": "12"}
IDENT = (CMD, "load", "9007199254740993")


def server_at(now=1_000_000.0):
    """An intact ledger whose history starts 60 days before `now` (the migration's boundary)."""
    return Server(now=now, permissions={ACCOUNT: {CMD, "documents.attach"}, OTHER: {CMD}},
                  boundaries=[now - 60 * 24 * HOUR],
                  roles={ACCOUNT: ("dispatcher", True), OTHER: ("dispatcher", True), MANAGER: ("manager", True),
                         ADMIN: ("admin", True), FORMER: ("manager", False)})


def submit(server, register, nonce="a", payload=PAYLOAD):
    rid = (nonce, server.now)
    register.record(rid, CMD, payload, {"type": "load", "id": payload["load_id"]})
    return rid


# --------------------------------------------------------------------------- P2-02 scenarios
def test_s0_model_sanity_exact_retry_replays_without_a_second_execution():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    rid = submit(server, reg)
    first = server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1")
    again = server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-2")
    assert first["status"] == again["status"] == 200 and again["replayed"]
    assert server.executions == [(ACCOUNT, "row-1")]


def test_s1_commit_then_lost_response_dialog_close_refresh_remount_recover_the_same_id():
    server, storage = server_at(), Storage()
    rid = submit(server, PendingRegister(storage, ACCOUNT))
    server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1")  # committed; response lost
    remounted = PendingRegister(storage, ACCOUNT)                      # dialog closed, page refreshed, remounted
    assert [r["request_id"] for r in remounted.records()] == [rid]
    assert recover(server, remounted, rid) == "committed"
    assert server.executions == [(ACCOUNT, "row-1")]                  # zero new writes


def test_s2_another_account_on_the_same_device_neither_sees_nor_resolves_it():
    server, storage = server_at(), Storage()
    rid = submit(server, PendingRegister(storage, ACCOUNT))
    server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1")
    other = PendingRegister(storage, OTHER)
    assert other.records() == []
    assert server.lookup(OTHER, rid, IDENT)["status"] == 404               # the key includes the account
    assert server.close(OTHER, rid, IDENT)["state"] == "closed"            # closes OTHER's own key only
    assert server.lookup(ACCOUNT, rid, IDENT)["state"] == "committed"      # the first account's outcome is intact
    assert PendingRegister(storage, ACCOUNT).records()                   # still recoverable by its owner


def test_s3_same_account_sign_in_recovery_and_lost_permission():
    server, storage = server_at(), Storage()
    rid = submit(server, PendingRegister(storage, ACCOUNT))
    server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1")
    signed_in_again = PendingRegister(storage, ACCOUNT)                  # token expired; same account signs in
    assert recover(server, signed_in_again, rid) == "committed"
    server.permissions[ACCOUNT] = set()                                  # role lost the permission
    assert recover(server, signed_in_again, rid) == "forbidden"


def test_s4_browser_persistence_holds_no_message_document_or_contact_content():
    storage = Storage()
    reg = PendingRegister(storage, ACCOUNT)
    upload = {"load_id": "9007199254740993", "document_type": "POD", "filename": "POD-SMITH.pdf",
              "file_bytes": b"%PDF-1.7 confidential"}
    reg.record(("u", 0.0), "documents.attach", upload, {"type": "load", "id": upload["load_id"]})
    reg.record(("m", 0.0), CMD, PAYLOAD, {"type": "load", "id": PAYLOAD["load_id"]})
    stored = json.dumps(storage)
    for secret in ("Gate 4, PIN 5521", "+15555550123", "POD-SMITH.pdf", "confidential"):
        assert secret not in stored
    assert all(set(r) == {"account_id", "request_id", "command", "fingerprint", "aggregate", "state"}
               for records in storage.values() for r in records)


def test_s5_exact_retry_only_with_the_original_inputs():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    rid = submit(server, reg)
    reg.set_state(rid, "outcome_unknown")                                # request never arrived
    entry = reg.get(rid)
    assert not exact_retry_allowed(entry, {**PAYLOAD, "message_body": "Gate 4, PIN 5512"})
    assert exact_retry_allowed(entry, dict(PAYLOAD))
    assert server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1")["status"] == 200


def test_s6_a_new_action_is_separate_and_only_after_a_definitive_state():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    rid = submit(server, reg)
    reg.set_state(rid, "outcome_unknown")
    assert not can_start_new_action(reg.get(rid))                        # unknown: retry, look up or close first
    assert recover(server, reg, rid, close_if_unknown=True) == "closed_not_executed"
    assert can_start_new_action(reg.get(rid))
    fresh = submit(server, reg, nonce="b")
    assert fresh != rid                                                  # a fresh id, labelled as a new action
    assert server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "late")["error"] == "request_closed"


def test_s7_close_while_the_original_is_in_flight_yields_one_execution():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    rid = submit(server, reg)
    assert server.begin_command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1")["status"] == "admitted"
    assert server.lookup(ACCOUNT, rid, IDENT)["state"] == "no_record"            # revision 3's blind spot
    assert recover(server, reg, rid, close_if_unknown=True) == "waiting"       # the close waits on the key
    server.now += 1
    server.commit_command(ACCOUNT, rid)
    assert recover(server, reg, rid, close_if_unknown=True) == "committed"
    assert server.executions == [(ACCOUNT, "row-1")]


def test_s8_original_arriving_after_close_never_executes():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    rid = submit(server, reg)
    reg.set_state(rid, "outcome_unknown")
    assert recover(server, reg, rid, close_if_unknown=True) == "closed_not_executed"
    server.now += 60
    assert server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1") == {"status": 409, "error": "request_closed"}
    assert server.executions == []


def test_s9_expired_with_retained_outcome_is_viewable_never_re_executed():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    rid = submit(server, reg)
    server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1")
    server.now += WINDOW + 1
    assert server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-2")["error"] == "request_expired"
    assert recover(server, reg, rid) == "expired_with_outcome"
    assert server.executions == [(ACCOUNT, "row-1")]


def test_s10_expired_without_a_record_is_resolved_definitively_by_close():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    rid = submit(server, reg)
    server.now += 30 * 24 * HOUR                                          # a month later; rows are retained
    assert recover(server, reg, rid) == "outcome_unknown"                 # lookup alone is not proof
    assert recover(server, reg, rid, close_if_unknown=True) == "closed_not_executed"
    assert can_start_new_action(reg.get(rid))


def test_s11_an_original_in_flight_for_any_time_still_resolves_to_one_execution():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    rid = submit(server, reg)
    server.begin_command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1")
    server.now += 30 * HOUR                                               # far past any assumed transaction lifetime
    assert recover(server, reg, rid, close_if_unknown=True) == "waiting"  # close admitted, waits on the key
    assert server.commit_command(ACCOUNT, rid)["status"] == 200           # no deadline: it may commit
    assert recover(server, reg, rid, close_if_unknown=True) == "expired_with_outcome"
    assert server.executions == [(ACCOUNT, "row-1")]


def test_s12_close_never_returns_another_commands_or_another_loads_outcome():
    server, storage = server_at(), Storage()
    rid = submit(server, PendingRegister(storage, ACCOUNT))
    server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1")
    for other in (("documents.attach", "load", "9007199254740993"), (CMD, "load", "9007199254740995")):
        assert server.close(ACCOUNT, rid, other) == {"status": 422, "error": "request_id_reused"}
        assert server.lookup(ACCOUNT, rid, other) == {"status": 422, "error": "request_id_reused"}
        assert server.command(ACCOUNT, rid, other, fingerprint(PAYLOAD), "x")["error"] == "request_id_reused"
    assert server.close(ACCOUNT, rid, IDENT)["state"] == "committed"


def test_s13_a_repeated_close_is_acknowledged_only_for_the_same_identity():
    server = server_at()
    rid = ("c", server.now)
    assert server.close(ACCOUNT, rid, IDENT)["state"] == "closed"
    assert server.close(ACCOUNT, rid, IDENT)["state"] == "already_closed"
    assert server.close(ACCOUNT, rid, ("documents.attach", "load", "9007199254740993"))["error"] == "request_id_reused"
    assert server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "late")["error"] == "request_closed"


def test_s14_close_waiting_for_a_concurrent_original_of_another_command_is_refused():
    server = server_at()
    rid = ("x", server.now)
    attach = ("documents.attach", "load", "9007199254740993")
    server.begin_command(ACCOUNT, rid, attach, "h-doc", "doc-1")
    assert server.close(ACCOUNT, rid, IDENT)["status"] == "waiting"
    server.commit_command(ACCOUNT, rid)
    assert server.close(ACCOUNT, rid, IDENT) == {"status": 422, "error": "request_id_reused"}
    assert server.executions == [(ACCOUNT, "doc-1")]


# --------------------------------------------------------------------------- P2-03 reconciliation model (section 4.6)
@dataclass
class Message:
    message_id: str
    request_id: str
    to: str
    body: str
    state: str = "pending"             # pending | delivered | failed | uncertain | resolved:<resolution>
    provider_sid: str | None = None
    automatic_calls: int = 0
    audit: list = field(default_factory=list)


class Reconciler:
    def __init__(self, *, callback_correlation_approved=False):
        self.messages: dict[str, Message] = {}
        self.sid_owner: dict[str, str] = {}  # partial unique index: one SID, one message
        self.callback_correlation_approved = callback_correlation_approved

    def add(self, m):
        self.messages[m.message_id] = m
        return m

    def _associate(self, m, sid, source):
        if self.sid_owner.get(sid, m.message_id) != m.message_id:
            return False
        self.sid_owner[sid] = m.message_id
        m.provider_sid, m.state = sid, "delivered"
        m.audit.append(("associated", sid, source))
        return True

    def attempt(self, m, outcome, sid=None):
        """outcome: accepted | refused | not_reached | timeout | server_error | reclaimed"""
        if m.state == "uncertain":
            raise AssertionError("no automatic call after an uncertain outcome")
        if outcome != "reclaimed":
            m.automatic_calls += 1
        if outcome == "accepted":
            self._associate(m, sid, "returned_by_this_call")
        elif outcome == "refused":
            m.state = "failed"
        elif outcome == "not_reached":
            m.state = "pending"           # provably never reached the provider: retry allowed
        else:                             # timeout, 5xx, reset after send, reclaimed processing
            m.state = "uncertain"

    def evidence(self, m, *, kind, sid=None, token_matches=False):
        """kind: list_candidates | callback | none. Candidates never associate."""
        if m.state != "uncertain":
            return m.state
        if kind == "callback" and self.callback_correlation_approved and token_matches:
            self._associate(m, sid, "verified_callback_token")
        return m.state                    # list candidates and absence change nothing

    def resolve(self, m, resolution, *, actor, evidence, sid=None, actor_role="manager"):
        allowed = {"delivered_provider_proven", "delivered_operator_confirmed",
                   "not_delivered_operator_declared", "resent_as_new_request"}
        assert resolution in allowed
        if actor_role not in ("manager", "admin"):           # revision 8, SD4
            return False
        if resolution == "delivered_provider_proven" and not self._associate(m, sid, f"operator:{actor}"):
            return False
        if resolution != "delivered_provider_proven":
            m.state = f"resolved:{resolution}"
        m.audit.append(("resolution", resolution, actor, evidence))
        return True


def test_r1_sid_returned_by_this_call_is_proof():
    rec = Reconciler()
    m = rec.add(Message("m1", "r1", "+15555550123", "Load 1 ready"))
    rec.attempt(m, "accepted", sid="SM1")
    assert m.state == "delivered" and m.provider_sid == "SM1" and m.automatic_calls == 1


def test_r2_a_single_matching_list_candidate_is_evidence_not_proof():
    rec = Reconciler()
    m = rec.add(Message("m1", "r1", "+15555550123", "Load 1 ready"))
    rec.attempt(m, "timeout")
    assert rec.evidence(m, kind="list_candidates", sid="SM9") == "uncertain"
    assert m.provider_sid is None


def test_r3_two_identical_legitimate_sends_stay_uncertain_until_specific_evidence():
    rec = Reconciler()
    a = rec.add(Message("m1", "r1", "+15555550123", "Load 1 ready"))
    b = rec.add(Message("m2", "r2", "+15555550123", "Load 1 ready"))
    for m in (a, b):
        rec.attempt(m, "timeout")
        rec.evidence(m, kind="list_candidates")
    assert (a.state, b.state) == ("uncertain", "uncertain")
    assert a.provider_sid is None and b.provider_sid is None


def test_r4_one_sid_can_belong_to_only_one_message():
    rec = Reconciler()
    a = rec.add(Message("m1", "r1", "+1", "x"))
    b = rec.add(Message("m2", "r2", "+1", "x"))
    rec.attempt(a, "accepted", sid="SM1")
    rec.attempt(b, "timeout")
    assert rec.resolve(b, "delivered_provider_proven", actor="dispatcher", evidence="console", sid="SM1") is False
    assert b.state == "uncertain"


def test_r5_absence_of_a_provider_match_proves_nothing():
    rec = Reconciler()
    m = rec.add(Message("m1", "r1", "+1", "x"))
    rec.attempt(m, "server_error")
    assert rec.evidence(m, kind="none") == "uncertain"


def test_r6_uncertain_and_reclaimed_events_get_no_second_automatic_call():
    rec = Reconciler()
    for outcome in ("timeout", "server_error", "reclaimed"):
        m = rec.add(Message(outcome, "r", "+1", "x"))
        rec.attempt(m, outcome)
        assert m.state == "uncertain"
        with pytest.raises(AssertionError):
            rec.attempt(m, "accepted", sid="SM2")
        assert m.automatic_calls <= 1


def test_r7_only_a_call_that_provably_never_reached_the_provider_is_retried():
    rec = Reconciler()
    m = rec.add(Message("m1", "r1", "+1", "x"))
    rec.attempt(m, "not_reached")
    rec.attempt(m, "accepted", sid="SM3")
    assert m.state == "delivered" and m.automatic_calls == 2   # the first never reached Twilio


def test_r8_manual_resolutions_are_audited_and_a_resend_is_a_new_request():
    rec = Reconciler()
    m = rec.add(Message("m1", "r1", "+1", "x"))
    rec.attempt(m, "timeout")
    assert rec.resolve(m, "resent_as_new_request", actor="dispatcher", actor_role="dispatcher",
                       evidence="driver did not receive") is False                  # SD4: not a dispatcher
    assert m.state == "uncertain"
    assert rec.resolve(m, "resent_as_new_request", actor="manager", evidence="driver did not receive")
    resend = rec.add(Message("m2", "r2-new", "+1", "x"))
    assert m.state == "resolved:resent_as_new_request" and resend.request_id != m.request_id
    assert m.audit[-1] == ("resolution", "resent_as_new_request", "manager", "driver did not receive")


def test_r9_callback_token_counts_only_when_its_mechanism_is_approved():
    for approved, expected in ((False, "uncertain"), (True, "delivered")):
        rec = Reconciler(callback_correlation_approved=approved)
        m = rec.add(Message("m1", "r1", "+1", "x"))
        rec.attempt(m, "timeout")
        assert rec.evidence(m, kind="callback", sid="SM4", token_matches=True) == expected


# --------------------------------------------------------------------------- R8 recovery boundary (section 4.12)
@dataclass
class OutboxEvent:
    """An outbound SMS event stored in the database, with the time it was created."""
    event_id: str
    created_at: float
    state: str = "pending"             # pending | processing | delivered | failed | uncertain
    provider_calls: int = 0


class Dispatcher:
    """Revision-8 rule: a non-terminal event created before the latest boundary may already have been sent in
    history a restore discarded, so it becomes uncertain and is never sent automatically."""

    def __init__(self, server: Server):
        self.server = server

    def run(self, events):
        latest = max(self.server.boundaries)
        for event in events:
            if event.state not in ("pending", "processing"):
                continue
            if event.created_at < latest:
                event.state = "uncertain"
                continue
            event.provider_calls += 1
            event.state = "delivered"


def supported_restore(server, snapshot, gap=SKEW + 1):
    """Section 4.12: everything stopped (in-flight transactions end), restore, record a boundary, start."""
    server.restart()
    server.restore(snapshot)
    server.now += 1
    assert server.record_boundary(MANAGER)["status"] == 200
    server.now += gap


def send(server, rid, effect):
    return server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), effect)


def test_u1_exact_boundary_equality():
    server = server_at()
    server.boundaries.append(server.now - 10.0)
    edge = server.now - 10.0 + SKEW
    assert not server.before_boundary(("a", edge)) and server.before_boundary(("b", edge - 0.001))
    assert send(server, ("a", edge), "row-a")["status"] == 200
    assert send(server, ("b", edge - 0.001), "row-b")["error"] == "request_outcome_unknown"
    assert server.close(ACCOUNT, ("b", edge - 0.001), IDENT)["state"] == "outcome_unknown"
    assert server.executions == [(ACCOUNT, "row-a")]


def test_u2_supported_restore_never_concludes_non_execution_or_re_executes():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    kept = submit(server, reg, nonce="k")
    send(server, kept, "row-kept")
    snapshot = server.backup()
    server.now += HOUR
    lost = submit(server, reg, nonce="l")
    send(server, lost, "row-lost (SMS sent)")
    supported_restore(server, snapshot)
    assert recover(server, reg, kept) == "committed"
    assert recover(server, reg, lost, close_if_unknown=True) == "needs_resolution"
    assert not can_start_new_action(reg.get(lost))
    assert send(server, lost, "row-again")["error"] == "request_closed"          # blocked by close
    assert server.resolve(MANAGER, ACCOUNT, lost, IDENT, "executed", "provider SID found")["state"] == "resolved"
    assert recover(server, reg, lost) == "resolved_executed"
    assert server.executions == [(ACCOUNT, "row-kept"), (ACCOUNT, "row-lost (SMS sent)")]


def test_u3_ledger_drop_and_recreation_starts_a_boundary():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    rid = submit(server, reg)
    send(server, rid, "row-1")
    server.drop_ledger()
    assert send(server, rid, "row-2")["error"] == "request_outcome_unknown"     # exact retry cannot run again
    assert recover(server, reg, rid, close_if_unknown=True) == "needs_resolution"
    assert server.executions == [(ACCOUNT, "row-1")]


def test_u4_intentional_repeat_only_after_an_authorized_audited_resolution():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    snapshot = server.backup()
    rid = submit(server, reg)
    send(server, rid, "row-1")
    supported_restore(server, snapshot)
    assert recover(server, reg, rid, close_if_unknown=True) == "needs_resolution"
    for who in (ACCOUNT, FORMER):                                               # dispatcher, inactive manager
        assert server.resolve(who, ACCOUNT, rid, IDENT, "not_executed", "x")["status"] == 403
    assert not can_start_new_action(reg.get(rid))
    assert server.resolve(ADMIN, ACCOUNT, rid, IDENT, "not_executed", "driver confirms nothing")["state"] == "resolved"
    assert server.resolve(MANAGER, ACCOUNT, rid, IDENT, "executed", "late")["state"] == "already_resolved"
    assert server.resolutions[(ACCOUNT, rid)] == {"resolution": "not_executed", "by": ADMIN,
                                                  "evidence": "driver confirms nothing"}
    assert recover(server, reg, rid) == "resolved_not_executed" and can_start_new_action(reg.get(rid))
    repeat = submit(server, reg, nonce="repeat")                                # a new request with a new id
    assert send(server, repeat, "row-repeat")["status"] == 200
    assert send(server, rid, "row-old")["error"] == "request_closed"            # the old id never runs


def test_u5_maintenance_isolation_and_a_restart_without_loss():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    done, aborted = submit(server, reg, nonce="d"), submit(server, reg, nonce="a")
    send(server, done, "row-1")
    server.begin_command(ACCOUNT, aborted, IDENT, fingerprint(PAYLOAD), "row-2")
    server.now += 1
    assert server.record_boundary(MANAGER)["error"] == "maintenance_isolation_incomplete"
    assert server.record_boundary(ACCOUNT)["error"] == "not_authorized_for_recovery"
    server.restart()                                                            # no data lost: no boundary (SD6)
    assert len(server.boundaries) == 1
    assert recover(server, reg, done) == "committed"
    assert recover(server, reg, aborted, close_if_unknown=True) == "closed_not_executed"   # still definitive
    assert server.executions == [(ACCOUNT, "row-1")]


def test_u6_sms_events_from_before_a_boundary_are_never_resent_automatically():
    server = server_at()
    event = OutboxEvent("e1", server.now)
    Dispatcher(server).run([event])
    assert event.provider_calls == 1                                            # sent before the restore
    snapshot = server.backup()
    snapshot_events = OutboxEvent("e1", event.created_at)                        # restored as pending
    snapshot_events.provider_calls = event.provider_calls
    supported_restore(server, snapshot)
    Dispatcher(server).run([snapshot_events])
    assert snapshot_events.state == "uncertain" and snapshot_events.provider_calls == 1
    fresh = OutboxEvent("e2", server.now)
    Dispatcher(server).run([fresh])
    assert fresh.state == "delivered"


def test_u7_offline_client_returning_after_a_restore_keeps_its_identity():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    snapshot = server.backup()
    rid = submit(server, reg)
    send(server, rid, "row-1")                                                  # response lost; client offline
    supported_restore(server, snapshot)
    server.now += 5 * 24 * HOUR
    returned = PendingRegister(storage, ACCOUNT)
    assert identity_of(returned.get(rid)) == IDENT
    assert recover(server, returned, rid, close_if_unknown=True) == "needs_resolution"
    assert send(server, rid, "row-2")["status"] in (409, 422)                   # blocked and long expired
    assert server.executions == [(ACCOUNT, "row-1")]


def test_u8_limit_a_restore_without_a_boundary_is_not_detected():
    """The stated limit (section 4.12): ungoverned restoration is unsupported. Pinned down, not guaranteed."""
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    snapshot = server.backup()
    rid = submit(server, reg)
    send(server, rid, "row-1")
    server.restore(snapshot)                                                    # no boundary recorded
    assert recover(server, reg, rid, close_if_unknown=True) == "closed_not_executed"   # wrong: row-1 ran


def test_u9_clock_regression_refuses_a_boundary():
    server = server_at()
    rid = ("r", server.now)
    send(server, rid, "row-1")
    server.now -= 60                                                            # server clock behind the ledger
    assert server.record_boundary(MANAGER)["error"] == "ledger_clock_regression"
    server.now += 120
    assert server.record_boundary(MANAGER)["status"] == 200


@pytest.mark.parametrize("seed", range(20))
def test_u10_time_rule_every_id_admitted_before_a_boundary_is_classified_before_it(seed):
    import random
    rng = random.Random(seed)
    server = server_at()
    admitted = []
    for i in range(50):
        server.now += rng.uniform(0, 600)
        rid = (f"t{i}", server.now + rng.uniform(-WINDOW + 1, SKEW))           # any skew admission allows
        if send(server, rid, f"row-{i}")["status"] == 200:
            admitted.append(rid)
    assert send(server, ("late", server.now + SKEW + 0.001), "x")["error"] == "request_clock_skew"
    server.now += rng.uniform(0.001, 60)
    assert server.record_boundary(MANAGER)["status"] == 200
    assert admitted and all(server.before_boundary(rid) for rid in admitted)


def test_u11_authorization_and_account_scope_are_preserved():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    snapshot = server.backup()
    rid = submit(server, reg)
    send(server, rid, "row-1")
    supported_restore(server, snapshot)
    assert recover(server, reg, rid, close_if_unknown=True) == "needs_resolution"
    assert server.lookup(OTHER, rid, IDENT)["state"] == "outcome_unknown"        # OTHER's own key, nothing of ACCOUNT's
    assert PendingRegister(storage, OTHER).records() == []
    attach = ("documents.attach", "load", "9007199254740993")
    assert server.resolve(MANAGER, ACCOUNT, rid, attach, "executed", "x")["error"] == "request_id_reused"
    server.permissions[ACCOUNT] = set()
    assert recover(server, reg, rid) == "forbidden"
