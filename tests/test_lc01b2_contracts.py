"""LC-01B.2: mandatory concurrency contracts and exact identifiers.

Static and unit checks (no database). The behavioural evidence - real
PostgreSQL, stale and missing versions, zero writes, competing writers - is
tests/integration/operations_inbox/test_lc01b2_concurrency.py.
"""
from __future__ import annotations

import inspect
from unittest import mock

import pytest

from application.common.versions import missing, require_expected, require_version
from application.exceptions import ConflictError, NotFoundError, ValidationError
from tests.version_support import VERSION

# The LC-01A matrix (docs/architecture/LC_01A_COMMAND_BOUNDARY.md, 3.3):
# every LC-01B.2 state-update command and the contract parameters it must
# take as required keywords (no default - a caller cannot forget them).
MATRIX = {
    ("application.loads.commands", "transition_load"): ["expected_updated_at"],
    ("application.loads.commands", "update_load_fields"): ["expected_updated_at"],
    ("application.loads.commands", "save_load_note"): ["expected_updated_at"],
    ("application.loads.commands", "mark_load_missing_info"): ["expected_updated_at"],
    ("application.loads.commands", "verify_load_booking"): ["expected_updated_at"],
    ("application.loads.commands", "cancel_load"): ["expected_updated_at"],
    ("application.loads.commands", "mark_load_ready_to_dispatch"): ["expected_updated_at"],
    ("application.loads.commands", "update_load_from_work_item"): ["expected_updated_at"],
    ("application.dispatch.commands", "update_dispatch_assignment"):
        ["expected_driver", "expected_truck", "expected_updated_at"],
    ("application.dispatch.commands", "apply_legacy_status_update"): ["expected_updated_at"],
    ("application.dispatch.commands", "save_dispatch_progress"): ["expected_updated_at"],
    ("application.dispatch.commands", "mark_load_ready_for_billing"): ["expected_updated_at"],
    ("application.work_items.commands", "close_work_item"): ["expected_review_status"],
    ("application.work_items.commands", "link_work_item_to_load"): ["expected_updated_at"],
    ("application.order_drafts.commands", "update_order_draft"): ["expected_updated_at"],
}


def _command(module, name):
    import importlib

    return getattr(importlib.import_module(module), name)


def test_matrix_covers_the_lc01b2_commands():
    # 15 functions; transition_load serves two matrix rows (status and
    # assignment), so the matrix has 16 command rows.
    assert len(MATRIX) == 15


@pytest.mark.parametrize("key", sorted(MATRIX), ids=lambda k: k[1])
def test_contract_parameters_are_required_keywords(key):
    params = inspect.signature(_command(*key)).parameters
    for name in MATRIX[key]:
        assert name in params, f"{key[1]} lacks {name}"
        assert params[name].kind is inspect.Parameter.KEYWORD_ONLY, f"{key[1]}.{name} must be keyword-only"
        assert params[name].default is inspect.Parameter.empty, f"{key[1]}.{name} must have no default"


def test_transition_load_status_and_assignment_contracts():
    params = inspect.signature(_command("application.loads.commands", "transition_load")).parameters
    for name in ("expected_status", "expected_driver", "expected_truck"):
        assert name in params  # required per call shape, checked in the body


# --- version helpers -----------------------------------------------------------

@pytest.mark.parametrize("value", [None, "", "   ", float("nan")])
def test_missing_versions_are_detected(value):
    assert missing(value)
    with pytest.raises(ValidationError):
        require_version(value)


def test_pandas_nat_is_a_missing_version():
    import pandas as pd

    assert missing(pd.NaT)
    assert not missing(pd.Timestamp("2026-12-22T16:00:00.123456Z"))


def test_present_versions_pass_through_unchanged():
    assert require_version(VERSION) is VERSION
    assert require_version("2026-12-22T16:00:00.123456Z") == "2026-12-22T16:00:00.123456Z"


def test_expected_strings_may_be_empty_but_not_absent():
    assert require_expected("", field="expected_driver") == ""
    with pytest.raises(ValidationError):
        require_expected(None, field="expected_driver")


# --- command behaviour without a database --------------------------------------

def test_transition_status_requires_expected_status(accounts):
    from application.loads.commands import transition_load
    from tests.auth_support import human_actor
    from application.auth.models import Role

    actor = human_actor("d@example.test", Role.DISPATCHER)
    with mock.patch("services.dispatch_transition_service.apply_transition") as apply:
        with pytest.raises(ValidationError, match="expected_status"):
            transition_load(1, "Dispatched", actor=actor, expected_updated_at=VERSION)
        with pytest.raises(ValidationError, match="expected_driver"):
            transition_load(1, None, actor=actor, driver="D", truck="T", expected_truck="", expected_updated_at=VERSION)
        with pytest.raises(ValidationError, match="expected_updated_at"):
            transition_load(1, "Dispatched", actor=actor, expected_status="New", expected_updated_at=None)
    apply.assert_not_called()


class _Conn:
    """A connection whose guarded UPDATE matches no row (stale), optionally
    because the load does not exist at all."""

    dialect = type("D", (), {"name": "postgresql"})()

    def __init__(self, exists=True):
        self.exists = exists
        self.statements = []

    def execute(self, statement, params=None):
        self.statements.append(str(statement))
        result = mock.Mock()
        if "select 1 from loads" in str(statement):
            result.first.return_value = (1,) if self.exists else None
        else:
            result.first.return_value = None
        return result


@pytest.mark.parametrize("exists, error", [(True, ConflictError), (False, NotFoundError)])
def test_dispatch_progress_write_is_guarded_by_the_version(exists, error):
    """save_dispatch_progress's writer (whose columns no repository migration
    creates, so it cannot run on disposable PostgreSQL): the version is part
    of the UPDATE, and no matching row is a conflict or not-found."""
    from services.dispatch_data_service import _update_load_extra_fields

    conn = _Conn(exists=exists)
    with pytest.raises(error):
        _update_load_extra_fields(1, "Here", None, "", "", conn=conn, expected_updated_at=VERSION)
    assert "updated_at = cast(:expected_updated_at as timestamptz)" in conn.statements[0]


def test_dispatch_progress_requires_a_version(accounts):
    from application.dispatch.commands import save_dispatch_progress
    from application.auth.models import Role
    from tests.auth_support import human_actor

    actor = human_actor("d@example.test", Role.DISPATCHER)
    with mock.patch("db_client.transaction") as transaction:
        with pytest.raises(ValidationError):
            save_dispatch_progress(actor=actor, load_id=1, current_location="x", eta_value=None, live_load_status="",
                                   live_unload_status="", expected_updated_at=None)
    transaction.assert_not_called()


# --- API contract --------------------------------------------------------------

def _openapi():
    from api.main import app

    return app.openapi()


@pytest.mark.parametrize("schema, fields", [
    ("TransitionLoadIn", ["expected_status", "expected_updated_at"]),
    ("AssignDriverIn", ["expected_driver", "expected_truck", "expected_updated_at"]),
    ("UpdateLoadFieldsIn", ["expected_updated_at"]),
    ("SaveLoadNoteIn", ["expected_updated_at"]),
    ("LoadNoteOnlyIn", ["expected_updated_at"]),
    ("UpdateLoadIn", ["expected_updated_at"]),
    ("LinkLoadIn", ["expected_updated_at"]),
    ("CloseWorkItemIn", ["expected_review_status"]),
    ("UpdateOrderDraftIn", ["expected_updated_at"]),
])
def test_request_schemas_require_their_contract_fields(schema, fields):
    spec = _openapi()["components"]["schemas"][schema]
    for field in fields:
        assert field in spec.get("required", []), f"{schema}.{field} must be required"


def test_every_load_path_parameter_is_an_exact_identifier():
    spec = _openapi()
    def without_title(schema):
        return {k: v for k, v in schema.items() if k != "title"}

    exact = without_title(spec["components"]["schemas"]["LinkLoadIn"]["properties"]["load_id"])
    checked = 0
    for path, operations in spec["paths"].items():
        if not path.startswith("/api/v1/loads/{load_id}"):
            continue
        for operation in operations.values():
            for parameter in operation.get("parameters", []):
                if parameter["name"] in ("load_id", "document_id"):
                    assert without_title(parameter["schema"]) == exact, (path, parameter)
                    checked += 1
    assert checked >= 15


@pytest.mark.parametrize("schema, field", [
    ("LoadSummaryOut", "id"), ("LoadListItemOut", "id"), ("LoadDetailOut", "id"),
    ("LoadCommandResultOut", "load_id"), ("LoadCommunicationOut", "id"),
])
def test_response_load_identifiers_are_decimal_strings(schema, field):
    spec = _openapi()["components"]["schemas"][schema]["properties"][field]
    assert spec.get("type") == "string", (schema, field, spec)


# --- the stale-version signal ---------------------------------------------------

def test_stale_version_is_a_marked_conflict_in_the_api_envelope():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api.errors import register_error_handlers
    from application.exceptions import StaleVersionError

    app = FastAPI()
    register_error_handlers(app)

    @app.get("/stale")
    def stale():
        raise StaleVersionError("This load was changed by someone else since you opened it.")

    @app.get("/business")
    def business():
        raise ConflictError("Load is Completed; further operational status changes require an override.")

    client = TestClient(app)
    marked, plain = client.get("/stale"), client.get("/business")
    assert marked.status_code == plain.status_code == 409
    assert marked.json()["error"]["code"] == plain.json()["error"]["code"] == "CONFLICT"
    assert marked.json()["error"]["details"] == {"reason": "stale_version"}
    assert plain.json()["error"]["details"] == {}


def test_stale_version_remains_a_conflict_for_existing_handlers():
    from application.exceptions import StaleVersionError

    assert issubclass(StaleVersionError, ConflictError)


@pytest.mark.parametrize("stale, expected", [(True, "StaleVersionError"), (False, "ConflictError")])
def test_transition_refusals_map_stale_results_only(accounts, stale, expected):
    from application.auth.models import Role
    from application.loads.commands import transition_load
    from tests.auth_support import human_actor

    actor = human_actor("d@example.test", Role.DISPATCHER)
    result = {"ok": False, "reason": "refused", "status": "New", "closeout_stage": ""}
    if stale:
        result["stale"] = True
    with mock.patch("services.dispatch_transition_service.apply_transition", return_value=result):
        with pytest.raises(ConflictError) as raised:
            transition_load(1, "Dispatched", actor=actor, expected_status="New", expected_updated_at=VERSION)
    assert type(raised.value).__name__ == expected
