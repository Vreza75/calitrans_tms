"""LC-01B.2 / M-02: mandatory row-revision contracts and exact identifiers.

Static and unit checks (no database). The behavioural evidence - real
PostgreSQL, stale and missing versions, zero writes, competing writers - is
tests/integration/operations_inbox/test_lc01b2_concurrency.py.
"""
from __future__ import annotations

import inspect
from unittest import mock

import pytest

from application.common.versions import require_expected, require_revision
from application.exceptions import ConflictError, NotFoundError, ValidationError
from tests.version_support import REVISION

# The LC-01A matrix (docs/architecture/LC_01A_COMMAND_BOUNDARY.md, 3.3):
# every LC-01B.2 state-update command and the contract parameters it must
# take as required keywords (no default - a caller cannot forget them).
MATRIX = {
    ("application.loads.commands", "transition_load"): ["expected_row_revision"],
    ("application.loads.commands", "update_load_fields"): ["expected_row_revision"],
    ("application.loads.commands", "save_load_note"): ["expected_row_revision"],
    ("application.loads.commands", "mark_load_missing_info"): ["expected_row_revision"],
    ("application.loads.commands", "verify_load_booking"): ["expected_row_revision"],
    ("application.loads.commands", "cancel_load"): ["expected_row_revision"],
    ("application.loads.commands", "mark_load_ready_to_dispatch"): ["expected_row_revision"],
    # P2-03: the work item's revision and the target load's.
    ("application.loads.commands", "update_load_from_work_item"):
        ["expected_row_revision", "expected_load_row_revision"],
    ("application.dispatch.commands", "update_dispatch_assignment"):
        ["expected_driver", "expected_truck", "expected_row_revision"],
    ("application.dispatch.commands", "apply_legacy_status_update"): ["expected_row_revision"],
    ("application.dispatch.commands", "save_dispatch_progress"): ["expected_row_revision"],
    ("application.dispatch.commands", "mark_load_ready_for_billing"): ["expected_row_revision"],
    ("application.work_items.commands", "close_work_item"): ["expected_row_revision"],
    ("application.work_items.commands", "link_work_item_to_load"):
        ["expected_row_revision", "expected_load_row_revision"],
    ("application.order_drafts.commands", "update_order_draft"): ["expected_row_revision"],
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


# --- revision helpers ------------------------------------------------------------

@pytest.mark.parametrize("value", [None, "", "   "])
def test_missing_revisions_are_refused_as_required(value):
    with pytest.raises(ValidationError, match="required"):
        require_revision(value)


@pytest.mark.parametrize("value", [float("nan"), 7.0, True, "07", "+7", "7.0", "-1", 0, -3, "abc", 2**63])
def test_non_integer_or_out_of_range_revisions_are_refused(value):
    with pytest.raises(ValidationError):
        require_revision(value)


def test_pandas_missing_values_are_missing_revisions():
    import pandas as pd

    for value in (pd.NaT, pd.NA):
        with pytest.raises(ValidationError):
            require_revision(value)


def test_integer_revisions_pass_exactly():
    import numpy as np

    assert require_revision(REVISION) == 7
    assert require_revision("9007199254740993") == 2**53 + 1
    assert require_revision(np.int64(42)) == 42 and type(require_revision(np.int64(42))) is int
    assert require_revision(2**63 - 1) == 2**63 - 1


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
            transition_load(1, "Dispatched", actor=actor, expected_row_revision=REVISION)
        with pytest.raises(ValidationError, match="expected_driver"):
            transition_load(1, None, actor=actor, driver="D", truck="T", expected_truck="", expected_row_revision=REVISION)
        with pytest.raises(ValidationError, match="expected_row_revision"):
            transition_load(1, "Dispatched", actor=actor, expected_status="New", expected_row_revision=None)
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
def test_dispatch_progress_write_is_guarded_by_the_revision(exists, error):
    """save_dispatch_progress's writer (LC-08-SCHEMA-01: its columns are
    created by no repository migration, so it cannot run on disposable
    PostgreSQL and is not fully certified): the revision is part of the
    UPDATE, and no matching row is a conflict or not-found."""
    from services.dispatch_data_service import _update_load_extra_fields

    conn = _Conn(exists=exists)
    with pytest.raises(error):
        _update_load_extra_fields(1, "Here", None, "", "", conn=conn, expected_row_revision=REVISION)
    assert "row_revision = :expected_row_revision returning row_revision" in conn.statements[0]


def test_dispatch_progress_requires_a_revision(accounts):
    from application.dispatch.commands import save_dispatch_progress
    from application.auth.models import Role
    from tests.auth_support import human_actor

    actor = human_actor("d@example.test", Role.DISPATCHER)
    with mock.patch("db_client.transaction") as transaction:
        with pytest.raises(ValidationError):
            save_dispatch_progress(actor=actor, load_id=1, current_location="x", eta_value=None, live_load_status="",
                                   live_unload_status="", expected_row_revision=None)
    transaction.assert_not_called()


# --- API contract --------------------------------------------------------------

def _openapi():
    from api.main import app

    return app.openapi()


@pytest.mark.parametrize("schema, fields", [
    ("TransitionLoadIn", ["expected_status", "expected_row_revision"]),
    ("AssignDriverIn", ["expected_driver", "expected_truck", "expected_row_revision"]),
    ("UpdateLoadFieldsIn", ["expected_row_revision"]),
    ("SaveLoadNoteIn", ["expected_row_revision"]),
    ("LoadNoteOnlyIn", ["expected_row_revision"]),
    ("UpdateLoadIn", ["expected_row_revision", "expected_load_row_revision"]),
    ("LinkLoadIn", ["expected_row_revision", "expected_load_row_revision"]),
    ("CloseWorkItemIn", ["expected_row_revision"]),
    ("UpdateOrderDraftIn", ["expected_row_revision"]),
])
def test_request_schemas_require_their_contract_fields(schema, fields):
    spec = _openapi()["components"]["schemas"][schema]
    for field in fields:
        assert field in spec.get("required", []), f"{schema}.{field} must be required"
        if field.endswith("row_revision"):  # an exact decimal string, never a JSON number
            assert spec["properties"][field].get("type") == "string", (schema, field)


def test_no_request_or_response_schema_uses_a_timestamp_version():
    """P2-01: updated_at / review_status are never a version contract."""
    schemas = _openapi()["components"]["schemas"]
    for name, spec in schemas.items():
        for field in spec.get("properties", {}):
            assert field not in ("expected_updated_at", "expected_review_status"), (name, field)


@pytest.mark.parametrize("schema", [
    "LoadSummaryOut", "LoadListItemOut", "LoadDetailOut", "LoadCommandResultOut", "TransitionResultOut",
    "WorkItemSummaryOut", "WorkItemDetailOut", "OrderDraftSummaryOut", "OrderDraftOut", "UpdateOrderDraftOut",
])
def test_read_and_result_models_expose_row_revision_as_a_decimal_string(schema):
    prop = _openapi()["components"]["schemas"][schema]["properties"]["row_revision"]
    kinds = [option.get("type") for option in prop.get("anyOf", [prop])]
    assert "string" in kinds and "number" not in kinds and "integer" not in kinds, (schema, prop)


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
    assert marked.json()["error"]["details"] == {"reason": "stale_version", "record": "load"}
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
            transition_load(1, "Dispatched", actor=actor, expected_status="New", expected_row_revision=REVISION)
    assert type(raised.value).__name__ == expected


@pytest.mark.parametrize("message_name, record", [
    ("LOAD_CHANGED", "load"), ("WORK_ITEM_CHANGED", "work_item"), ("DRAFT_CHANGED", "order_draft"),
])
def test_stale_details_name_the_stale_record(message_name, record):
    from api.errors import _stale_details
    from application.common import versions
    from application.exceptions import StaleVersionError

    assert _stale_details(StaleVersionError(getattr(versions, message_name))) == {
        "reason": "stale_version", "record": record}
