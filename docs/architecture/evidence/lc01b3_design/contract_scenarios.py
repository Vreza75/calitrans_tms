"""LC-01B.3 M-01 design evidence: synthetic contract scenarios for P2-02
(unresolved request identity) and P2-03 (SMS reconciliation).

This is a *reference model* of the contracts in LC_01B3_M01_REQUEST_LEDGER.md
(sections 4.1, 4.3, 4.6) with one test per scenario. Revision 5: the ledger is
retained (no purge), there is no commit deadline, close is admitted at any age
after issue, and every path that returns or acknowledges an outcome compares
the stored command identity (command, aggregate type, aggregate id). Revision 6
adds continuity segments (section 4.10): after any restart, restore or ledger
re-creation a missing row is never proof, and unverifiable requests go to an
operator. Revision 7 adds the deployment marker, the supported maintenance
procedure, and explicit generations (section 4.11; T12 to T16). It is not
runtime code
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


# --------------------------------------------------------------------------- server model (section 4.1, 4.3, 4.10)
@dataclass
class Row:
    kind: str                 # "command" | "closed"
    identity: tuple           # (command, aggregate type, aggregate id)
    request_hash: str | None
    result: dict | None
    admitted_at: float
    generation: str | None = None


@dataclass
class Epoch:
    generation: str
    certified_at: float
    instance: int             # the running server instance (start time, timeline, system identifier, database)
    ledger: int               # the ledger tables' incarnation (relation OIDs)
    kind: str = "certification"   # "certification" | "invalidation" (revision 7)


DEPLOYED = object()   # "the marker this application deployment is configured with" (revision 7)


@dataclass
class Server:
    """Ledger semantics only: account-scoped key, admission window at the claim
    instant (command claims only), closed claims at any age, retained rows,
    identity-checked replay, close and lookup; revision 6 continuity segments:
    a certification binds the ledger to one server instance and one ledger
    incarnation, and only an id issued in the current segment can execute or
    be closed without a row."""
    now: float = 0.0
    rows: dict = field(default_factory=dict)          # (account, rid) -> Row (committed)
    in_flight: dict = field(default_factory=dict)     # (account, rid) -> Row (admitted, uncommitted)
    executions: list = field(default_factory=list)    # business effects actually committed (never rolled back)
    permissions: dict = field(default_factory=dict)   # account -> set of commands it may run
    operators: set = field(default_factory=set)       # accounts authorized to reconcile
    epochs: list = field(default_factory=list)        # certifications, newest last (part of the database)
    reconciliations: dict = field(default_factory=dict)  # (account, rid) -> report (part of the database)
    instance: int = 1
    ledger: int = 1
    _generations: int = 0
    # Revision 7: the deployment setting COMMAND_LEDGER_GENERATION, held outside the database. No restore
    # touches it; only the operator changes it, as a step of the supported maintenance procedure.
    app_marker: str | None = None

    # ---- continuity segments
    def trust(self):
        if not self.epochs:
            return "uncertified_missing", None, None
        latest = self.epochs[-1]
        if latest.kind == "invalidation":
            return "invalidated", latest.generation, None
        if (latest.instance, latest.ledger) != (self.instance, self.ledger):
            return "uncertified_boundary", latest.generation, None
        return "trusted", latest.generation, latest.certified_at + SKEW

    def generation(self):
        """What the ledger-status endpoint gives this deployment to stamp on new request ids: the current
        generation only when the ledger is trusted and the deployment's marker is current (revision 7)."""
        state, generation, _ = self.trust()
        return generation if state == "trusted" and self.app_marker == generation else None

    def _boundary_row(self, operator, expected_generation, kind):
        latest = self.epochs[-1].generation if self.epochs else None
        if latest != expected_generation:
            return None, {"status": 409, "error": "ledger_certification_conflict"}    # P4E10
        if operator not in self.operators:
            return None, {"status": 403}
        self._generations += 1
        epoch = Epoch(f"{kind[0]}{self._generations}-i{self.instance}-l{self.ledger}", self.now, self.instance,
                      self.ledger, kind)
        self.epochs.append(epoch)
        return epoch, None

    def invalidate(self, operator, expected_generation):
        """Revision 7: the mandatory first step of destructive maintenance; closes the segment at once."""
        epoch, refused = self._boundary_row(operator, expected_generation, "invalidation")
        return refused or {"status": 200, "generation": epoch.generation}

    def certify(self, operator, expected_generation):
        latest = self.epochs[-1].generation if self.epochs else None
        if latest == expected_generation and self.trust()[0] == "trusted":
            return {"status": 409, "error": "ledger_invalidation_required"}          # P4E13 (revision 7)
        epoch, refused = self._boundary_row(operator, expected_generation, "certification")
        return refused or {"status": 200, "generation": epoch.generation,
                           "accepting_from": epoch.certified_at + SKEW}

    def _continuity(self, rid, generation, marker=DEPLOYED):
        state, current, accepting_from = self.trust()
        if state != "trusted":
            return state
        marker = self.app_marker if marker is DEPLOYED else marker
        if marker is None:
            return "marker_missing"
        if marker != current:
            return "marker_mismatch"
        if generation is None:
            return "generation_missing"
        # The generation decides; the issue time can only refuse, never admit (revision 7).
        if generation != current or self._issued(rid) < accepting_from:
            return "unverifiable"
        return "in_segment"

    # ---- events outside the ledger's control
    def restart(self):
        """Server restart, crash recovery or failover: transactions in flight die; committed rows survive."""
        self.instance += 1
        self.in_flight.clear()

    def app_restart(self):
        """Application process restart: its open transactions roll back; the database instance is unchanged."""
        self.in_flight.clear()

    def backup(self):
        return deepcopy({"rows": self.rows, "epochs": self.epochs, "reconciliations": self.reconciliations})

    def restore(self, snapshot):
        """Restore to an earlier backup: everything in the database returns to the snapshot, on a new instance.
        Effects outside the database (executions, provider calls) and the deployment marker stay."""
        self.restore_in_place(snapshot)
        self.instance += 1

    def restore_in_place(self, snapshot):
        """Revision 7: a privileged in-place data restore - same instance, same tables, fingerprint unchanged."""
        snap = deepcopy(snapshot)
        self.rows, self.epochs, self.reconciliations = snap["rows"], snap["epochs"], snap["reconciliations"]
        self.in_flight.clear()

    def drop_ledger(self):
        """Destructive rollback and re-application: the ledger tables are dropped and re-created empty."""
        self.rows, self.epochs, self.reconciliations = {}, [], {}
        self.ledger += 1
        self.in_flight.clear()

    # ---- commands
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

    def _governed(self, rid, generation, marker=DEPLOYED):
        continuity = self._continuity(rid, generation, marker)
        if continuity == "generation_missing":
            return continuity, {"status": 422, "error": "request_generation_missing"}    # P4E12 (revision 7)
        if continuity not in ("in_segment", "unverifiable"):
            return continuity, {"status": 503, "error": "ledger_uncertified"}            # P4E08
        return continuity, None

    def begin_command(self, account, rid, identity, request_hash, effect, generation=None, marker=DEPLOYED):
        """Claim admitted now; the effect commits later (commit_command)."""
        refused = self._authorize(account, identity[0])
        if refused:
            return refused
        continuity, refused = self._governed(rid, generation, marker)
        refused = refused or self._window(rid, WINDOW)
        if refused:
            return refused
        key = (account, rid)
        row = self.rows.get(key)
        if row:
            return self._conflict(row, identity, request_hash)
        if continuity == "unverifiable":
            return {"status": 409, "error": "ledger_continuity_unverifiable"}            # P4E07
        if key in self.in_flight:
            return {"status": "waiting"}  # the real claim blocks on the unique key
        self.in_flight[key] = Row("command", identity, request_hash, {"effect": effect}, self.now, self.generation())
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

    def command(self, account, rid, identity, request_hash, effect, generation=None, marker=DEPLOYED):
        started = self.begin_command(account, rid, identity, request_hash, effect, generation, marker)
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

    @staticmethod
    def _row_state(row, closed_word):
        if row.kind == "closed" and "reconciled" in row.result:
            return "reconciled"
        return closed_word if row.kind == "closed" else "committed"

    def close(self, account, rid, identity, generation=None, marker=DEPLOYED):
        refused = self._authorize(account, identity[0])
        continuity = None
        if not refused:
            continuity, refused = self._governed(rid, generation, marker)
        if not refused and self.now < self._issued(rid) - SKEW:
            refused = {"status": 422, "error": "request_clock_skew"}       # no upper bound on a close
        if refused:
            return refused
        key = (account, rid)
        row = self.rows.get(key)
        if row is None and continuity == "unverifiable":
            return {"status": 409, "error": "ledger_continuity_unverifiable"}            # P4E07
        if row is None and key in self.in_flight:
            return {"status": "waiting"}                                 # the real close blocks on the unique key
        if row:
            if row.identity != identity:
                return {"status": 422, "error": "request_id_reused"}      # P4E05, nothing disclosed
            return {"status": 200, "state": self._row_state(row, "already_closed"), "result": row.result}
        self.rows[key] = Row("closed", identity, None, {"closed": True}, self.now, self.generation())
        return {"status": 200, "state": "closed"}

    def lookup(self, account, rid, identity, generation=None, marker=DEPLOYED):
        """Read-only. A legacy record with no generation gets a surviving outcome or 'unverifiable'."""
        refused = self._authorize(account, identity[0])
        if refused:
            return refused
        row = self.rows.get((account, rid))  # never another account's row: the key includes the account
        if row is None:
            if self._continuity(rid, generation, marker) == "in_segment":
                return {"status": 404, "state": "no_record"}             # not proof: an original may be in flight
            return {"status": 404, "state": "unverifiable"}              # no row can be proof for this id
        if row.identity != identity:
            return {"status": 422, "error": "request_id_reused"}
        return {"status": 200, "state": self._row_state(row, "closed"), "result": row.result}

    # ---- operator reconciliation
    def report(self, account, rid, identity, generation=None, marker=DEPLOYED):
        refused = self._authorize(account, identity[0])
        if refused:
            return refused
        if self._continuity(rid, generation, marker) not in ("in_segment", "unverifiable", "generation_missing"):
            return {"status": 503, "error": "ledger_uncertified"}
        found = self.lookup(account, rid, identity, generation, marker)
        if found.get("state") != "unverifiable":
            return found
        report = self.reconciliations.setdefault((account, rid), {"identity": identity, "resolution": None})
        if report["identity"] != identity:
            return {"status": 422, "error": "request_id_reused"}
        return {"status": 202, "state": "reported", "resolution": report["resolution"]}

    def reconcile(self, operator, account, rid, identity, resolution, evidence, marker=DEPLOYED):
        if operator not in self.operators:
            return {"status": 403}
        if self._continuity(rid, None, marker) != "generation_missing":       # trusted, with a current marker
            return {"status": 503, "error": "ledger_uncertified"}
        report = self.reconciliations.get((account, rid))
        if report is None:
            return {"status": 409, "error": "reconciliation_not_reported"}               # P4E11
        if report["identity"] != identity:
            return {"status": 422, "error": "request_id_reused"}
        if report["resolution"] is not None:
            return {"status": 200, "state": "already_reconciled"}
        key = (account, rid)
        if key in self.in_flight:
            return {"status": "waiting"}                                 # the closed row waits on the unique key
        row = self.rows.get(key)
        if row:
            report.update(resolution="record_found", evidence=evidence, by=operator)
            return {"status": 200, "state": "record_found", "result": row.result}
        outcome = {"closed": True, "reconciled": resolution}
        self.rows[key] = Row("closed", identity, None, outcome, self.now, self.generation())
        report.update(resolution=resolution, evidence=evidence, by=operator)
        return {"status": 200, "state": "reconciled", "result": outcome}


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

    def record(self, rid, command, payload, aggregate, generation=None):
        # generation: the ledger generation the server reported when the id was issued (revision 6);
        # None for records written before it, or when the server reported none.
        entry = {"account_id": self.account_id, "request_id": rid, "command": command,
                 "fingerprint": fingerprint(payload), "aggregate": aggregate, "generation": generation,
                 "state": "submitting"}
        self.storage.setdefault(self._key(), []).append(entry)  # write-ahead: before transmission
        return entry

    def set_state(self, rid, state):
        for r in self.storage.get(self._key(), []):
            if r["request_id"] == rid:
                r["state"] = state

    def get(self, rid):
        return next(r for r in self.records() if r["request_id"] == rid)


NEW_ACTION_ALLOWED = {"committed", "expired_with_outcome", "definitively_refused", "closed_not_executed",
                      "operator_reviewed", "reconciled_executed", "reconciled_not_executed"}
# Revision 6 states that keep the id pending and block a new action: awaiting_ledger_certification
# (the ledger is uncertified; nothing can be decided yet) and needs_reconciliation (an operator must
# decide from evidence outside the ledger).


def identity_of(entry):
    return (entry["command"], entry["aggregate"]["type"], entry["aggregate"]["id"])


def can_start_new_action(entry) -> bool:
    return entry["state"] in NEW_ACTION_ALLOWED


def exact_retry_allowed(entry, reentered_payload) -> bool:
    return fingerprint(reentered_payload) == entry["fingerprint"]


def _reconciled_state(result):
    return "reconciled_executed" if result["reconciled"] == "executed" else "reconciled_not_executed"


def _needs_reconciliation(server, register, rid, identity, generation):
    reported = server.report(register.account_id, rid, identity, generation)
    if reported["status"] == 503:
        state = "awaiting_ledger_certification"
    elif reported["status"] == 422:
        state = "identity_mismatch"
    else:
        state = "needs_reconciliation"
    register.set_state(rid, state)
    return state


def recover(server: Server, register: PendingRegister, rid, *, close_if_unknown=False):
    """Revision-6 recovery: lookup first (identity-checked); 'unverifiable' is reported for
    operator reconciliation and never closed; otherwise close, admitted at any age, is the only
    definitive answer - and only inside the current continuity segment."""
    entry = register.get(rid)
    identity, generation = identity_of(entry), entry.get("generation")
    found = server.lookup(register.account_id, rid, identity, generation)
    if found["status"] == 403:
        return "forbidden"
    if found["status"] == 422:
        register.set_state(rid, "identity_mismatch")      # never shown as this request's outcome
        return "identity_mismatch"
    expired = server.now > rid[1] + WINDOW
    if found["status"] == 200:
        if found["state"] == "reconciled":
            state = _reconciled_state(found["result"])
        else:
            state = {"committed": "expired_with_outcome" if expired else "committed",
                     "closed": "closed_not_executed"}[found["state"]]
        register.set_state(rid, state)
        return state
    if found["state"] == "unverifiable":
        return _needs_reconciliation(server, register, rid, identity, generation)
    if not close_if_unknown:
        register.set_state(rid, "outcome_unknown")
        return "outcome_unknown"
    closed = server.close(register.account_id, rid, identity, generation)
    if closed["status"] == "waiting":
        return "waiting"
    if closed["status"] == 422:
        register.set_state(rid, "identity_mismatch")
        return "identity_mismatch"
    if closed["status"] == 503:
        register.set_state(rid, "awaiting_ledger_certification")
        return "awaiting_ledger_certification"
    if closed["status"] == 409:                           # the segment changed between lookup and close
        return _needs_reconciliation(server, register, rid, identity, generation)
    if closed["state"] == "reconciled":
        state = _reconciled_state(closed["result"])
    else:
        state = "committed" if closed["state"] == "committed" else "closed_not_executed"
    register.set_state(rid, state)
    return state


# --------------------------------------------------------------------------- fixtures
ACCOUNT, OTHER = "17", "18"
CMD = "dispatch.log_communication"
PAYLOAD = {"load_id": "9007199254740993", "message_body": "Gate 4, PIN 5521", "phone": "+15555550123",
           "expected_row_revision": "12"}
IDENT = (CMD, "load", "9007199254740993")


OPERATOR = "5"


def server_at(now=1_000_000.0):
    """An intact ledger: certified on this instance 60 days before `now`."""
    server = Server(now=now - 60 * 24 * HOUR, permissions={ACCOUNT: {CMD, "documents.attach"}, OTHER: {CMD}},
                    operators={OPERATOR})
    server.app_marker = server.certify(OPERATOR, None)["generation"]
    server.now = now
    return server


def submit(server, register, nonce="a", payload=PAYLOAD):
    rid = (nonce, server.now)
    register.record(rid, CMD, payload, {"type": "load", "id": payload["load_id"]}, server.generation())
    return rid


# --------------------------------------------------------------------------- P2-02 scenarios
def test_s0_model_sanity_exact_retry_replays_without_a_second_execution():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    rid = submit(server, reg)
    first = server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1", generation=server.generation())
    again = server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-2", generation=server.generation())
    assert first["status"] == again["status"] == 200 and again["replayed"]
    assert server.executions == [(ACCOUNT, "row-1")]


def test_s1_commit_then_lost_response_dialog_close_refresh_remount_recover_the_same_id():
    server, storage = server_at(), Storage()
    rid = submit(server, PendingRegister(storage, ACCOUNT))
    server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1", generation=server.generation())  # committed; response lost
    remounted = PendingRegister(storage, ACCOUNT)                      # dialog closed, page refreshed, remounted
    assert [r["request_id"] for r in remounted.records()] == [rid]
    assert recover(server, remounted, rid) == "committed"
    assert server.executions == [(ACCOUNT, "row-1")]                  # zero new writes


def test_s2_another_account_on_the_same_device_neither_sees_nor_resolves_it():
    server, storage = server_at(), Storage()
    rid = submit(server, PendingRegister(storage, ACCOUNT))
    server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1", generation=server.generation())
    other = PendingRegister(storage, OTHER)
    assert other.records() == []
    assert server.lookup(OTHER, rid, IDENT, generation=server.generation())["status"] == 404               # the key includes the account
    assert server.close(OTHER, rid, IDENT, generation=server.generation())["state"] == "closed"            # closes OTHER's own key only
    assert server.lookup(ACCOUNT, rid, IDENT, generation=server.generation())["state"] == "committed"      # the first account's outcome is intact
    assert PendingRegister(storage, ACCOUNT).records()                   # still recoverable by its owner


def test_s3_same_account_sign_in_recovery_and_lost_permission():
    server, storage = server_at(), Storage()
    rid = submit(server, PendingRegister(storage, ACCOUNT))
    server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1", generation=server.generation())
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
    assert all(set(r) == {"account_id", "request_id", "command", "fingerprint", "aggregate", "generation", "state"}
               for records in storage.values() for r in records)


def test_s5_exact_retry_only_with_the_original_inputs():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    rid = submit(server, reg)
    reg.set_state(rid, "outcome_unknown")                                # request never arrived
    entry = reg.get(rid)
    assert not exact_retry_allowed(entry, {**PAYLOAD, "message_body": "Gate 4, PIN 5512"})
    assert exact_retry_allowed(entry, dict(PAYLOAD))
    assert server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1", generation=server.generation())["status"] == 200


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
    assert server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "late", generation=server.generation())["error"] == "request_closed"


def test_s7_close_while_the_original_is_in_flight_yields_one_execution():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    rid = submit(server, reg)
    assert server.begin_command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1", generation=server.generation())["status"] == "admitted"
    assert server.lookup(ACCOUNT, rid, IDENT, generation=server.generation())["state"] == "no_record"            # revision 3's blind spot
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
    assert server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1", generation=server.generation()) == {"status": 409, "error": "request_closed"}
    assert server.executions == []


def test_s9_expired_with_retained_outcome_is_viewable_never_re_executed():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    rid = submit(server, reg)
    server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1", generation=server.generation())
    server.now += WINDOW + 1
    assert server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-2", generation=server.generation())["error"] == "request_expired"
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
    server.begin_command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1", generation=server.generation())
    server.now += 30 * HOUR                                               # far past any assumed transaction lifetime
    assert recover(server, reg, rid, close_if_unknown=True) == "waiting"  # close admitted, waits on the key
    assert server.commit_command(ACCOUNT, rid)["status"] == 200           # no deadline: it may commit
    assert recover(server, reg, rid, close_if_unknown=True) == "expired_with_outcome"
    assert server.executions == [(ACCOUNT, "row-1")]


def test_s12_close_never_returns_another_commands_or_another_loads_outcome():
    server, storage = server_at(), Storage()
    rid = submit(server, PendingRegister(storage, ACCOUNT))
    server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1", generation=server.generation())
    for other in (("documents.attach", "load", "9007199254740993"), (CMD, "load", "9007199254740995")):
        assert server.close(ACCOUNT, rid, other, generation=server.generation()) == {"status": 422, "error": "request_id_reused"}
        assert server.lookup(ACCOUNT, rid, other, generation=server.generation()) == {"status": 422, "error": "request_id_reused"}
        assert server.command(ACCOUNT, rid, other, fingerprint(PAYLOAD), "x", generation=server.generation())["error"] == "request_id_reused"
    assert server.close(ACCOUNT, rid, IDENT, generation=server.generation())["state"] == "committed"


def test_s13_a_repeated_close_is_acknowledged_only_for_the_same_identity():
    server = server_at()
    rid = ("c", server.now)
    assert server.close(ACCOUNT, rid, IDENT, generation=server.generation())["state"] == "closed"
    assert server.close(ACCOUNT, rid, IDENT, generation=server.generation())["state"] == "already_closed"
    assert server.close(ACCOUNT, rid, ("documents.attach", "load", "9007199254740993"), generation=server.generation())["error"] == "request_id_reused"
    assert server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "late", generation=server.generation())["error"] == "request_closed"


def test_s14_close_waiting_for_a_concurrent_original_of_another_command_is_refused():
    server = server_at()
    rid = ("x", server.now)
    attach = ("documents.attach", "load", "9007199254740993")
    server.begin_command(ACCOUNT, rid, attach, "h-doc", "doc-1", generation=server.generation())
    assert server.close(ACCOUNT, rid, IDENT, generation=server.generation())["status"] == "waiting"
    server.commit_command(ACCOUNT, rid)
    assert server.close(ACCOUNT, rid, IDENT, generation=server.generation()) == {"status": 422, "error": "request_id_reused"}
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

    def resolve(self, m, resolution, *, actor, evidence, sid=None):
        allowed = {"delivered_provider_proven", "delivered_operator_confirmed",
                   "not_delivered_operator_declared", "resent_as_new_request"}
        assert resolution in allowed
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
    assert rec.resolve(m, "resent_as_new_request", actor="dispatcher", evidence="driver did not receive")
    resend = rec.add(Message("m2", "r2-new", "+1", "x"))
    assert m.state == "resolved:resent_as_new_request" and resend.request_id != m.request_id
    assert m.audit[-1] == ("resolution", "resent_as_new_request", "dispatcher", "driver did not receive")


def test_r9_callback_token_counts_only_when_its_mechanism_is_approved():
    for approved, expected in ((False, "uncertain"), (True, "delivered")):
        rec = Reconciler(callback_correlation_approved=approved)
        m = rec.add(Message("m1", "r1", "+1", "x"))
        rec.attempt(m, "timeout")
        assert rec.evidence(m, kind="callback", sid="SM4", token_matches=True) == expected


# --------------------------------------------------------------------------- R6 recovery boundaries (section 4.10)
@dataclass
class OutboxEvent:
    """An outbound delivery event (SMS) stored in the database with its segment."""
    event_id: str
    generation: str
    state: str = "pending"             # pending | processing | delivered | failed | uncertain
    provider_calls: int = 0


class Dispatcher:
    """Revision-6 dispatch rule: only events of the current trusted segment are sent automatically;
    a non-terminal event from an earlier segment may already have been sent in lost history."""

    def __init__(self, server: Server):
        self.server = server

    def run(self, events):
        current = self.server.generation()
        for event in events:
            if event.state not in ("pending", "processing"):
                continue
            if current is None:
                continue                              # uncertified: nothing is sent
            if event.generation != current:
                event.state = "uncertain"             # no automatic call; operator reconciliation (D4)
                continue
            event.provider_calls += 1
            event.state = "delivered"


def recertify(server, gap=SKEW + 1):
    """After a detected boundary (restart, restore to a new instance, re-created ledger): an operator certifies
    the running instance and every deployment's marker is set to the new generation (revision 7)."""
    state, generation, _ = server.trust()
    assert state != "trusted", state
    done = server.certify(OPERATOR, generation)
    assert done["status"] == 200, done
    server.app_marker = done["generation"]
    server.now += gap
    return done["generation"]


def supported_maintenance(server, work, gap=SKEW + 1):
    """Revision 7, the supported procedure for destructive maintenance on the running instance:
    1 invalidate, 2 move every deployment's marker off the old generation, 3 the work (an in-place restore,
    a data repair), 4 invalidate again if the work brought a certification back, 5 certify a new generation,
    6 set every deployment's marker to it."""
    assert server.invalidate(OPERATOR, server.trust()[1])["status"] == 200
    server.app_marker = None
    work()
    if server.trust()[0] == "trusted":                       # the work restored a certification
        assert server.certify(OPERATOR, server.trust()[1])["error"] == "ledger_invalidation_required"
        assert server.invalidate(OPERATOR, server.trust()[1])["status"] == 200
    return recertify(server, gap)


def send(server, reg, rid, effect, **kw):
    """The client sends the request with the generation it stored when the id was minted."""
    return server.command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), effect, reg.get(rid)["generation"], **kw)


def test_t0_lost_history_is_never_read_as_proof_of_non_execution():
    """The R6 finding against b52fb62 (probe_m01_r6.py reproduces it on the revision-5 model): after a
    destructive rollback or a restore, recovery closed the id as 'not executed' and allowed a new action."""
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    snapshot = server.backup()
    rid = submit(server, reg)
    send(server, reg, rid, "row-1 (SMS sent)")
    server.restore(snapshot)                                          # the row is lost; the SMS is not
    recertify(server)
    assert recover(server, reg, rid, close_if_unknown=True) == "needs_reconciliation"
    assert not can_start_new_action(reg.get(rid))
    assert send(server, reg, rid, "row-2")["error"] == "ledger_continuity_unverifiable"
    assert server.close(ACCOUNT, rid, IDENT, reg.get(rid)["generation"])["error"] == "ledger_continuity_unverifiable"
    assert server.executions == [(ACCOUNT, "row-1 (SMS sent)")]


def test_t1_intact_ledger_keeps_revision_5_behaviour():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    done, unknown = submit(server, reg, nonce="d"), submit(server, reg, nonce="u")
    send(server, reg, done, "row-1")
    server.now += 30 * 24 * HOUR                                      # same segment, a month later
    assert recover(server, reg, done) == "expired_with_outcome"
    assert recover(server, reg, unknown, close_if_unknown=True) == "closed_not_executed"   # still definitive
    assert server.executions == [(ACCOUNT, "row-1")]


def test_t2_ledger_drop_and_recreation():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    rid = submit(server, reg)
    send(server, reg, rid, "row-1")
    server.drop_ledger()                                              # destructive rollback, then re-application
    assert server.trust()[0] == "uncertified_missing"
    assert send(server, reg, submit(server, reg, nonce="n"), "x")["status"] == 503   # uncertified: refused first
    assert server.close(ACCOUNT, rid, IDENT, reg.get(rid)["generation"])["status"] == 503
    assert recover(server, reg, rid, close_if_unknown=True) == "awaiting_ledger_certification"
    recertify(server)
    assert recover(server, reg, rid, close_if_unknown=True) == "needs_reconciliation"
    assert send(server, reg, rid, "row-2")["error"] == "ledger_continuity_unverifiable"
    assert server.executions == [(ACCOUNT, "row-1")]


def test_t3_restoration_to_an_earlier_backup():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    kept = submit(server, reg, nonce="k")
    send(server, reg, kept, "row-kept")
    snapshot = server.backup()
    server.now += HOUR
    lost = submit(server, reg, nonce="l")
    send(server, reg, lost, "row-lost")
    server.now += HOUR
    server.restore(snapshot)
    assert server.trust()[0] == "uncertified_boundary"               # the restored certification does not match
    assert server.lookup(ACCOUNT, kept, IDENT, reg.get(kept)["generation"])["state"] == "committed"   # reads work
    recertify(server)
    assert recover(server, reg, kept) == "committed"
    assert recover(server, reg, lost, close_if_unknown=True) == "needs_reconciliation"
    assert server.reconcile(OPERATOR, ACCOUNT, lost, IDENT, "executed", "load history shows it")["state"] == "reconciled"
    assert recover(server, reg, lost) == "reconciled_executed"
    assert send(server, reg, lost, "row-again")["error"] == "request_closed"
    assert server.executions == [(ACCOUNT, "row-kept"), (ACCOUNT, "row-lost")]


def test_t4_offline_client_returning_after_restoration_keeps_its_identity():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    snapshot = server.backup()
    rid = submit(server, reg)
    send(server, reg, rid, "row-1")                                   # response lost; the client goes offline
    server.now += 3 * 24 * HOUR
    server.restore(snapshot)
    recertify(server)
    other_client = PendingRegister(Storage(), ACCOUNT)
    send(server, other_client, submit(server, other_client, nonce="z"), "row-z")
    server.now += 4 * 24 * HOUR                                       # the client returns a week later
    returned = PendingRegister(storage, ACCOUNT)
    entry = returned.get(rid)
    assert (entry["account_id"], identity_of(entry), entry["generation"]) == (ACCOUNT, IDENT, "c1-i1-l1")
    assert recover(server, returned, rid, close_if_unknown=True) == "needs_reconciliation"
    assert not can_start_new_action(returned.get(rid))
    assert server.reconciliations[(ACCOUNT, rid)]["identity"] == IDENT   # the operator sees the same identity
    server.reconcile(OPERATOR, ACCOUNT, rid, IDENT, "not_executed", "driver and log confirm nothing sent")
    assert recover(server, returned, rid) == "reconciled_not_executed"
    assert can_start_new_action(returned.get(rid))


def test_t5_missing_or_unknown_recovery_generation():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    server.drop_ledger()                                              # server side: no certification at all
    assert server.trust()[0] == "uncertified_missing" and server.generation() is None
    assert server.lookup(ACCOUNT, ("q", server.now), IDENT)["state"] == "unverifiable"
    generation = recertify(server)
    in_segment = ("s", server.now)
    unknown = server.command(ACCOUNT, in_segment, IDENT, fingerprint(PAYLOAD), "x", generation="g-unknown")
    assert unknown["error"] == "ledger_continuity_unverifiable"       # client side: unknown generation
    assert server.command(ACCOUNT, in_segment, IDENT, fingerprint(PAYLOAD), "row-s", generation)["status"] == 200


def test_t6_previously_committed_external_effect_is_not_repeated():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    snapshot = server.backup()
    rid = submit(server, reg)
    send(server, reg, rid, "row-1")
    event = OutboxEvent("e1", server.generation())
    Dispatcher(server).run([event])                                   # the SMS reached the provider
    assert event.provider_calls == 1
    restored_event = OutboxEvent("e1", event.generation)              # the restore brings it back as pending
    restored_event.provider_calls = event.provider_calls
    server.restore(snapshot)
    Dispatcher(server).run([restored_event])
    assert restored_event.provider_calls == 1 and restored_event.state == "pending"   # uncertified: nothing sent
    recertify(server)
    Dispatcher(server).run([restored_event])
    assert restored_event.state == "uncertain" and restored_event.provider_calls == 1  # never sent again automatically
    assert recover(server, reg, rid, close_if_unknown=True) == "needs_reconciliation"
    server.reconcile(OPERATOR, ACCOUNT, rid, IDENT, "executed", "provider SID found for this message")
    assert recover(server, reg, rid) == "reconciled_executed"
    fresh = OutboxEvent("e2", server.generation())
    Dispatcher(server).run([fresh])
    assert fresh.state == "delivered" and server.executions == [(ACCOUNT, "row-1")]


def test_t7_application_restart_without_ledger_loss_is_not_a_boundary():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    done, aborted = submit(server, reg, nonce="d"), submit(server, reg, nonce="a")
    send(server, reg, done, "row-1")
    server.begin_command(ACCOUNT, aborted, IDENT, fingerprint(PAYLOAD), "row-2", reg.get(aborted)["generation"])
    generation = server.generation()
    server.app_restart()                                              # the in-flight transaction rolls back
    assert server.trust()[0] == "trusted" and server.generation() == generation
    remounted = PendingRegister(storage, ACCOUNT)
    assert recover(server, remounted, done) == "committed"
    assert recover(server, remounted, aborted, close_if_unknown=True) == "closed_not_executed"
    assert server.executions == [(ACCOUNT, "row-1")]


def test_t8_maintenance_interrupted_before_certification_stays_closed():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    rid = submit(server, reg)
    gen = reg.get(rid)["generation"]
    snapshot = server.backup()
    server.restore(snapshot)                                          # restored; certification not yet done
    restored_generation = server.trust()[1]
    attempt = deepcopy(server)
    attempt.certify(OPERATOR, restored_generation)                    # interrupted: the transaction never commits
    server.now += 2 * HOUR
    assert server.trust()[0] == "uncertified_boundary"
    assert send(server, reg, rid, "x")["status"] == 503
    assert server.close(ACCOUNT, rid, IDENT, gen)["status"] == 503
    assert recover(server, reg, rid, close_if_unknown=True) == "awaiting_ledger_certification"
    assert server.certify(OPERATOR, "g-stale")["error"] == "ledger_certification_conflict"
    recertify(server)
    assert recover(server, reg, rid, close_if_unknown=True) == "needs_reconciliation"
    assert server.executions == []


def test_t9_a_lossless_database_restart_is_still_a_boundary():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    done, unknown = submit(server, reg, nonce="d"), submit(server, reg, nonce="u")
    send(server, reg, done, "row-1")
    server.restart()                                                  # indistinguishable from a snapshot restore
    assert server.trust()[0] == "uncertified_boundary"
    recertify(server)
    assert recover(server, reg, done) == "committed"
    assert recover(server, reg, unknown, close_if_unknown=True) == "needs_reconciliation"   # fail closed


def test_t10_reconciliation_waits_for_an_original_still_in_flight():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    rid = submit(server, reg)
    server.begin_command(ACCOUNT, rid, IDENT, fingerprint(PAYLOAD), "row-1", reg.get(rid)["generation"])
    supported_maintenance(server, lambda: None)                       # a maintenance boundary while it runs
    assert recover(server, reg, rid, close_if_unknown=True) == "needs_reconciliation"
    assert server.reconcile(OPERATOR, ACCOUNT, rid, IDENT, "not_executed", "no SMS")["status"] == "waiting"
    server.commit_command(ACCOUNT, rid)
    found = server.reconcile(OPERATOR, ACCOUNT, rid, IDENT, "not_executed", "no SMS")
    assert found["state"] == "record_found" and recover(server, reg, rid) == "committed"
    assert server.executions == [(ACCOUNT, "row-1")]


def test_t11_reconciliation_preserves_account_command_and_aggregate_authorization():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    snapshot = server.backup()
    rid = submit(server, reg)
    gen = reg.get(rid)["generation"]
    send(server, reg, rid, "row-1")
    server.restore(snapshot)
    recertify(server)
    assert server.report(OTHER, rid, IDENT, gen)["state"] == "reported"   # OTHER's own key: discloses nothing of ACCOUNT's
    assert PendingRegister(storage, OTHER).records() == []
    assert recover(server, reg, rid) == "needs_reconciliation"
    attach = ("documents.attach", "load", "9007199254740993")
    assert server.report(ACCOUNT, rid, attach, gen)["error"] == "request_id_reused"
    assert server.reconcile(OPERATOR, ACCOUNT, rid, attach, "executed", "x")["error"] == "request_id_reused"
    assert server.reconcile(ACCOUNT, ACCOUNT, rid, IDENT, "executed", "self-approval")["status"] == 403
    server.permissions[ACCOUNT] = set()
    assert recover(server, reg, rid) == "forbidden"                    # authorization before any state


# --------------------------------------------------------------------------- R7 maintenance boundary (section 4.11)
def test_t12_limit_in_place_restore_outside_the_supported_procedure_is_not_detected():
    """The stated limit (section 4.11): a privileged in-place restore that skips the procedure keeps the
    fingerprint and the deployment marker, so the restored certification looks current. This test pins
    the limit down; it is not a guarantee."""
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    snapshot = server.backup()
    rid = submit(server, reg)
    send(server, reg, rid, "row-1")
    server.restore_in_place(snapshot)
    assert server.trust()[0] == "trusted"
    assert recover(server, reg, rid, close_if_unknown=True) == "closed_not_executed"   # wrong: row-1 ran


def test_t13_in_place_restore_inside_the_supported_procedure_never_concludes_non_execution():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    kept = submit(server, reg, nonce="k")
    send(server, reg, kept, "row-kept")
    snapshot = server.backup()
    lost = submit(server, reg, nonce="l")
    send(server, reg, lost, "row-lost")
    observed = {}

    def restore():
        server.restore_in_place(snapshot)
        observed["trust"] = server.trust()[0]                         # the old certification is back ...
        observed["close"] = server.close(ACCOUNT, lost, IDENT, reg.get(lost)["generation"])   # ... but no marker
        observed["recover"] = recover(server, reg, lost, close_if_unknown=True)

    supported_maintenance(server, restore)
    assert observed == {"trust": "trusted", "close": {"status": 503, "error": "ledger_uncertified"},
                        "recover": "awaiting_ledger_certification"}
    assert recover(server, reg, kept) == "committed"
    assert recover(server, reg, lost, close_if_unknown=True) == "needs_reconciliation"
    assert send(server, reg, lost, "row-again")["error"] == "ledger_continuity_unverifiable"
    server.reconcile(OPERATOR, ACCOUNT, lost, IDENT, "executed", "provider SID found")
    assert recover(server, reg, lost) == "reconciled_executed"
    assert server.executions == [(ACCOUNT, "row-kept"), (ACCOUNT, "row-lost")]


def test_t14_every_interruption_of_the_procedure_fails_closed():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    rid = submit(server, reg)
    gen = reg.get(rid)["generation"]
    snapshot = server.backup()
    assert server.invalidate(OPERATOR, gen)["status"] == 200         # step 1 only
    assert send(server, reg, rid, "x")["status"] == 503               # every deployment, marker still current
    server.app_marker = None                                          # step 2
    server.restore_in_place(snapshot)                                 # step 3; then the operator is interrupted
    server.now += 24 * HOUR
    assert server.trust()[0] == "trusted"                             # the restored certification ...
    assert send(server, reg, rid, "x")["status"] == 503               # ... is unusable without a marker
    assert recover(server, reg, rid, close_if_unknown=True) == "awaiting_ledger_certification"
    assert server.certify(OPERATOR, gen)["error"] == "ledger_invalidation_required"   # step 4 cannot be skipped
    server.invalidate(OPERATOR, gen)
    attempt = deepcopy(server)
    attempt.certify(OPERATOR, server.trust()[1])                      # step 5 interrupted: never commits
    assert server.trust()[0] == "invalidated"
    new = server.certify(OPERATOR, server.trust()[1])["generation"]   # step 5
    assert send(server, reg, rid, "x")["status"] == 503               # step 6 not done: no deployment has `new`
    server.app_marker = "a-mistyped-generation"
    assert send(server, reg, rid, "x")["status"] == 503
    server.app_marker = new
    server.now += SKEW + 1
    assert recover(server, reg, rid, close_if_unknown=True) == "needs_reconciliation"
    assert server.executions == []


def test_t15_a_deployment_left_on_the_old_marker_is_refused():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    snapshot = server.backup()
    rid = submit(server, reg)
    old = reg.get(rid)["generation"]
    send(server, reg, rid, "row-1")
    assert server.invalidate(OPERATOR, old)["status"] == 200
    stale = {"marker": old}                                           # a second deployment not yet updated
    assert server.close(ACCOUNT, rid, IDENT, old, **stale)["status"] == 503   # refused by the invalidation
    server.app_marker = None
    server.restore_in_place(snapshot)
    server.invalidate(OPERATOR, server.trust()[1])
    recertify(server)
    assert server.close(ACCOUNT, rid, IDENT, old, **stale)["status"] == 503   # stale marker after the procedure
    assert recover(server, reg, rid, close_if_unknown=True) == "needs_reconciliation"


def test_t16_missing_generation_fails_closed_and_legacy_recovery_is_read_only():
    server, storage = server_at(), Storage()
    reg = PendingRegister(storage, ACCOUNT)
    fresh = ("f", server.now)                                         # in the segment by issue time
    assert server.command(ACCOUNT, fresh, IDENT, fingerprint(PAYLOAD), "x")["error"] == "request_generation_missing"
    assert server.close(ACCOUNT, fresh, IDENT)["error"] == "request_generation_missing"
    assert server.executions == [] and (ACCOUNT, fresh) not in server.rows
    assert server.lookup(ACCOUNT, fresh, IDENT)["state"] == "unverifiable"   # never inferred from issue time
    kept = submit(server, reg, nonce="k")
    send(server, reg, kept, "row-k")
    assert server.lookup(ACCOUNT, kept, IDENT)["state"] == "committed"        # legacy read-only recovery
    legacy = PendingRegister(Storage(), ACCOUNT)
    legacy.record(fresh, CMD, PAYLOAD, {"type": "load", "id": PAYLOAD["load_id"]})   # written before revision 7
    assert recover(server, legacy, fresh, close_if_unknown=True) == "needs_reconciliation"   # never closed
    server.reconcile(OPERATOR, ACCOUNT, fresh, IDENT, "not_executed", "nothing sent")
    assert recover(server, legacy, fresh) == "reconciled_not_executed"
    stale = server.command(ACCOUNT, ("s", server.now), IDENT, fingerprint(PAYLOAD), "x", "c0-stale")
    assert stale["error"] == "ledger_continuity_unverifiable"
    assert server.executions == [(ACCOUNT, "row-k")]
