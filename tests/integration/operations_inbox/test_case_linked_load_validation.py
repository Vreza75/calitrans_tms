"""update_operations_case: linked_load_id is validated at the command boundary.

Disposable PostgreSQL, synthetic records. A supplied but invalid identifier
must be rejected before any write. It must never be read as "missing",
because None is an instruction: it unlinks the case. An oversized
"9223372036854775808" used to become None through the non-throwing
int_or_none, so the command committed the case update (unlinked), a note,
owner history and events. Only an explicitly missing value
(omitted/None/NaN/blank) unlinks.

Every assertion compares complete persisted snapshots (every column of every
table the command touches) before and after.
"""
import datetime
import os
from decimal import Decimal
from fractions import Fraction
from uuid import uuid4

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import text

from db_client import get_engine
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

TWO_53 = 2**53
TARGET = TWO_53 + 3      # the case's current load
NEIGHBOUR = TWO_53 + 4   # adjacent BIGINT; float64 merges it with TARGET
# The ordinary load comes from the loads sequence (never an explicit small
# id, which a later test's sequence-generated insert could collide with).
ORDINARY = "ordinary"
BIGINT_MAX = 2**63 - 1
BIGINT_MIN = -(2**63)

BUSINESS_TABLES = ("operations_cases", "operations_case_notes", "operations_case_owner_history",
                   "operations_case_events", "order_intake", "loads", "load_communications")


@pytest.fixture
def env():
    url = require_scratch_database_url()
    reset_scratch_schema(url)
    reset_scratch_data(url)
    with scratch_database(url):
        engine = get_engine(url)
        with engine.begin() as conn:
            for load_id in (TARGET, NEIGHBOUR, BIGINT_MAX, BIGINT_MIN):
                conn.execute(text("insert into loads (id, booking_number, customer, status) "
                                  "values (:i, :b, 'Synthetic', 'New')"), {"i": load_id, "b": f"BK-{uuid4().hex[:8]}"})
            ordinary = conn.execute(text("insert into loads (booking_number, customer, status) "
                                         "values (:b, 'Synthetic', 'New') returning id"),
                                    {"b": f"BK-{uuid4().hex[:8]}"}).scalar_one()
            case_id = conn.execute(text("""
                insert into operations_cases (case_number, conversation_key, status, owner, priority,
                                              linked_load_id, next_action)
                values (:n, :k, 'In Review', 'Dispatch', 'Normal', :l, 'original next action') returning id
            """), {"n": f"CASE-{uuid4().hex[:8]}", "k": f"key-{uuid4().hex[:8]}", "l": TARGET}).scalar_one()
            intake_id = conn.execute(text("""
                insert into order_intake (source, source_subject, intake_status, review_status, case_id, matched_load_id)
                values ('operations_email', 'synthetic', 'Synced', 'Open', :c, :l) returning id
            """), {"c": case_id, "l": TARGET}).scalar_one()
            has_events = conn.execute(text("select to_regclass('public.domain_events') is not null")).scalar_one()
        tables = BUSINESS_TABLES + (("domain_events",) if has_events else ())
        yield engine, case_id, intake_id, tables, ordinary


def _snapshot(engine, tables):
    """Every column of every row of every table the command can touch."""
    with engine.connect() as conn:
        return {t: [tuple(r) for r in conn.execute(text(f"select * from {t} order by id")).all()] for t in tables}


def _update(case_id, **overrides):
    from services.operations_case_service import update_operations_case

    args = dict(case_id=case_id, status="Closed", owner="Billing", priority="High",
                next_action="changed next action")
    args.update(overrides)
    update_operations_case(**args)


def _case(engine, case_id):
    with engine.connect() as conn:
        return conn.execute(text("select status, owner, priority, linked_load_id, next_action "
                                 "from operations_cases where id = :i"), {"i": case_id}).one()._tuple()


def _intake_load(engine, intake_id):
    with engine.connect() as conn:
        return conn.execute(text("select matched_load_id from order_intake where id = :i"),
                            {"i": intake_id}).scalar_one()


def _notes(engine, case_id):
    with engine.connect() as conn:
        return [r[0] for r in conn.execute(text("select note_body from operations_case_notes where case_id = :i "
                                                "order by id"), {"i": case_id}).all()]


INVALID = [
    pytest.param("9223372036854775808", id="oversized-text"),
    pytest.param("-9223372036854775809", id="undersized-text"),
    pytest.param(2**63, id="oversized-int"),
    pytest.param(BIGINT_MIN - 1, id="undersized-int"),
    pytest.param("9" * 5000, id="5000-digit-text"),
    pytest.param("abc", id="malformed-text"),
    pytest.param("1.5", id="decimal-text"),
    pytest.param("7.0", id="float-text"),
    pytest.param("1e3", id="exponent-text"),
    pytest.param("0x2a", id="hex-text"),
    pytest.param(True, id="bool"),
    pytest.param(7.5, id="fractional-float"),
    pytest.param(float("inf"), id="infinite-float"),
    pytest.param(float(NEIGHBOUR), id="lossy-float-above-2^53"),
    pytest.param([NEIGHBOUR], id="list"),
    # Negative scalar/array controls next to the missing-value set: text that
    # spells a missing value, non-missing NumPy/pandas scalars, array-likes
    # (never truth-tested), and float32 (rejected even when integral).
    pytest.param("nan", id="text-nan"),
    pytest.param("NaT", id="text-NaT"),
    pytest.param("None", id="text-None"),
    pytest.param(np.float32("inf"), id="numpy-float32-inf"),
    pytest.param(np.float64("-inf"), id="numpy-float64-neg-inf"),
    pytest.param(np.float64(7.5), id="numpy-float64-fractional"),
    pytest.param(np.float32(12.0), id="numpy-float32-integral"),
    pytest.param(np.bool_(True), id="numpy-bool"),
    pytest.param(np.uint64(2**64 - 1), id="numpy-uint64-oversized"),
    pytest.param(np.datetime64("2026-01-01"), id="numpy-datetime64-value"),
    pytest.param(pd.Timestamp("2026-01-01"), id="pandas-timestamp-value"),
    pytest.param(Decimal("7"), id="decimal-value"),
    pytest.param(np.array([np.nan]), id="numpy-array-of-nan"),
    pytest.param(np.array(np.nan), id="numpy-0d-array-nan"),
    pytest.param([np.nan], id="list-of-nan"),
    pytest.param((None,), id="tuple-of-none"),
    pytest.param(pd.Series([np.nan]), id="pandas-series-of-nan"),
]


@pytest.mark.parametrize("linked_load_id", INVALID)
def test_invalid_supplied_load_id_is_rejected_with_zero_writes(env, linked_load_id):
    from services.operations_case_service import InvalidIdentifierError

    engine, case_id, intake_id, tables, _ = env
    before = _snapshot(engine, tables)
    with pytest.raises(InvalidIdentifierError):
        _update(case_id, linked_load_id=linked_load_id)
    assert _snapshot(engine, tables) == before
    assert _case(engine, case_id) == ("In Review", "Dispatch", "Normal", TARGET, "original next action")


# Temporal and other unsupported scalars, built from the fixture's real
# ordinary load id: a wrongful conversion would relink the case to that
# existing load, so the zero-write snapshot catches it. NumPy registers
# timedelta64 as a signed integer (numbers.Integral), so int() of a
# nanosecond/month/generic timedelta64 is the bare number.
UNSUPPORTED_FROM_LOAD = {
    **{f"timedelta64-{unit}": (lambda n, u=unit: np.timedelta64(n, u))
       for unit in ("ns", "us", "ms", "s", "m", "h", "D", "W", "M", "Y")},
    "timedelta64-generic": lambda n: np.timedelta64(n),
    "timedelta64-negative-ns": lambda n: np.timedelta64(-n, "ns"),
    "datetime64-ns": lambda n: np.datetime64(n, "ns"),
    "datetime64-s": lambda n: np.datetime64(n, "s"),
    "datetime64-D": lambda n: np.datetime64(n, "D"),
    "pandas-timedelta": lambda n: pd.Timedelta(n),
    "pandas-timestamp": lambda n: pd.Timestamp(n),
    "python-timedelta": lambda n: datetime.timedelta(microseconds=n),
    "decimal": lambda n: Decimal(n),
    "fraction": lambda n: Fraction(n, 1),
    "complex": lambda n: complex(n, 0),
    "bytes": lambda n: str(n).encode(),
    "numpy-bool": lambda n: np.bool_(bool(n)),
    "numpy-array": lambda n: np.array([n]),
    "numpy-0d-array": lambda n: np.array(n),
}


@pytest.mark.parametrize("kind", sorted(UNSUPPORTED_FROM_LOAD))
def test_temporal_and_unsupported_scalars_never_relink_an_existing_load(env, kind):
    from services.operations_case_service import InvalidIdentifierError

    engine, case_id, intake_id, tables, ordinary = env
    value = UNSUPPORTED_FROM_LOAD[kind](ordinary)
    before = _snapshot(engine, tables)
    with pytest.raises(InvalidIdentifierError):
        _update(case_id, linked_load_id=value)
    # No relink, unlink, case note, owner history, events or intake change.
    assert _snapshot(engine, tables) == before
    assert _case(engine, case_id) == ("In Review", "Dispatch", "Normal", TARGET, "original next action")
    assert _intake_load(engine, intake_id) == TARGET


INTEGER_CONTROLS = {
    "python-int": int,
    "numpy-int16": np.int16,
    "numpy-int32": np.int32,
    "numpy-int64": np.int64,
    "numpy-uint32": np.uint32,
    "numpy-uint64": np.uint64,
    "integer-text": str,
}


@pytest.mark.parametrize("kind", sorted(INTEGER_CONTROLS))
def test_python_and_numpy_integer_controls_link_exactly(env, kind):
    engine, case_id, intake_id, tables, ordinary = env
    _update(case_id, linked_load_id=INTEGER_CONTROLS[kind](ordinary))
    assert _case(engine, case_id) == ("Closed", "Billing", "High", ordinary, "changed next action")
    assert _intake_load(engine, intake_id) == ordinary


@pytest.mark.parametrize("value, expected", [
    pytest.param(np.int64(BIGINT_MAX), BIGINT_MAX, id="numpy-int64-max"),
    pytest.param(np.int64(BIGINT_MIN), BIGINT_MIN, id="numpy-int64-min"),
    pytest.param(BIGINT_MAX, BIGINT_MAX, id="python-int-max"),
    pytest.param(str(BIGINT_MIN), BIGINT_MIN, id="text-min"),
])
def test_exact_bigint_boundaries(env, value, expected):
    engine, case_id, intake_id, tables, _ = env
    _update(case_id, linked_load_id=value)
    assert _case(engine, case_id)[3] == expected
    assert _intake_load(engine, intake_id) == expected


@pytest.mark.parametrize("linked_load_id, expected", [
    pytest.param(str(NEIGHBOUR), NEIGHBOUR, id="adjacent-bigint-text"),
    pytest.param(NEIGHBOUR, NEIGHBOUR, id="adjacent-bigint-int"),
    pytest.param(np.int64(NEIGHBOUR), NEIGHBOUR, id="adjacent-bigint-numpy"),
    pytest.param(str(BIGINT_MAX), BIGINT_MAX, id="bigint-max-text"),
    pytest.param(BIGINT_MIN, BIGINT_MIN, id="bigint-min-int"),
    pytest.param(np.uint64(BIGINT_MAX), BIGINT_MAX, id="bigint-max-numpy-uint64"),
    pytest.param(ORDINARY, ORDINARY, id="ordinary-int"),
    pytest.param("padded-text", ORDINARY, id="ordinary-padded-text"),
    pytest.param("exact-float", ORDINARY, id="ordinary-exact-float"),
    pytest.param("numpy-int64", ORDINARY, id="ordinary-numpy-int64"),
    pytest.param("numpy-float64", ORDINARY, id="ordinary-numpy-exact-float64"),
])
def test_valid_load_id_links_exactly_and_atomically(env, linked_load_id, expected):
    engine, case_id, intake_id, tables, ordinary = env
    if expected == ORDINARY:
        linked_load_id = {ORDINARY: ordinary, "padded-text": f"  00{ordinary} ",
                          "exact-float": float(ordinary), "numpy-int64": np.int64(ordinary),
                          "numpy-float64": np.float64(ordinary)}[linked_load_id]
        expected = ordinary
    before = _snapshot(engine, tables)
    _update(case_id, linked_load_id=linked_load_id)
    after = _snapshot(engine, tables)

    assert _case(engine, case_id) == ("Closed", "Billing", "High", expected, "changed next action")
    assert _intake_load(engine, intake_id) == expected      # intake synchronized in the same command
    assert expected != TARGET or linked_load_id == TARGET   # adjacent ids never merge
    assert _notes(engine, case_id) == [
        f"Case updated to Closed; owner Billing; priority High; linked load {expected}."
    ]
    # Only the case, its note/history/events and the synced intake change.
    unchanged = {t for t in tables if before[t] == after[t]}
    assert {"loads", "load_communications"} <= unchanged
    assert len(after["operations_case_owner_history"]) == len(before["operations_case_owner_history"]) + 1


OMITTED = object()


@pytest.mark.parametrize("missing", [
    pytest.param(OMITTED, id="omitted"),
    pytest.param(None, id="explicit-none"),
    pytest.param("", id="blank-text"),
    pytest.param("   ", id="whitespace-text"),
    pytest.param(float("nan"), id="nan"),
    pytest.param(pd.NA, id="pandas-na"),
    # Every scalar pandas treats as missing - the set int_or_none and the
    # previous HEAD unlinked on.
    pytest.param(np.float16("nan"), id="numpy-float16-nan"),
    pytest.param(np.float32("nan"), id="numpy-float32-nan"),
    pytest.param(np.float64("nan"), id="numpy-float64-nan"),
    pytest.param(np.longdouble("nan"), id="numpy-longdouble-nan"),
    pytest.param(np.datetime64("NaT"), id="numpy-datetime64-nat"),
    pytest.param(np.datetime64("NaT", "ns"), id="numpy-datetime64-ns-nat"),
    pytest.param(np.timedelta64("NaT"), id="numpy-timedelta64-nat"),
    pytest.param(np.timedelta64("NaT", "ns"), id="numpy-timedelta64-ns-nat"),
    pytest.param(np.datetime64("NaT", "D"), id="numpy-datetime64-day-nat"),
    pytest.param(pd.NaT, id="pandas-nat"),
    pytest.param(Decimal("NaN"), id="decimal-nan"),
])
def test_explicitly_missing_load_id_keeps_the_intentional_unlink(env, missing):
    engine, case_id, intake_id, tables, _ = env
    before = _snapshot(engine, tables)
    if missing is OMITTED:
        _update(case_id)
    else:
        _update(case_id, linked_load_id=missing)
    after = _snapshot(engine, tables)

    # Complete snapshot: only the case and its note/history/events change;
    # the intake row, loads and communications are byte-identical.
    changed = {t for t in tables if before[t] != after[t]}
    assert changed == {"operations_cases", "operations_case_notes", "operations_case_owner_history",
                       "operations_case_events"}

    assert _case(engine, case_id) == ("Closed", "Billing", "High", None, "changed next action")
    # Unchanged pre-existing behavior: the intake keeps its match (coalesce).
    assert _intake_load(engine, intake_id) == TARGET
    assert _notes(engine, case_id) == ["Case updated to Closed; owner Billing; priority High; linked load -."]


def test_database_failure_inside_the_command_rolls_everything_back(env):
    """A well-formed but nonexistent load violates the foreign key inside the
    transaction: the case update, note, history, events and intake sync all
    roll back together (atomicity preserved)."""
    from sqlalchemy.exc import IntegrityError

    engine, case_id, intake_id, tables, _ = env
    before = _snapshot(engine, tables)
    with pytest.raises(IntegrityError):
        _update(case_id, linked_load_id=str(TWO_53 + 99))
    assert _snapshot(engine, tables) == before


def test_invalid_case_id_is_a_no_op(env):
    """Unchanged: an unusable case_id writes nothing (no case to update)."""
    engine, case_id, intake_id, tables, _ = env
    before = _snapshot(engine, tables)
    for bad in (None, "abc", "9223372036854775808"):
        _update(bad, linked_load_id=NEIGHBOUR)
    assert _snapshot(engine, tables) == before
