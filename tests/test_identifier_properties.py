"""Property tests for exact BIGINT identifiers (Web Inbox boundary and the
four service-layer int_or_none helpers).

Generated, bounded and deterministic: a seeded random.Random draws
identifiers across the whole signed BIGINT domain plus dense bands where
float64 loses integers (around 2**53 and the BIGINT limits). No extra
dependency (Hypothesis is not in the hash-locked requirements); each
property runs over SAMPLE_SIZE generated values on every run, the same
values every time, so a failure is reproducible from the seed.

Invariants:
- exact round-trip across the supported domain (no float conversion);
- distinct identifiers stay distinct;
- one canonical representation per identifier ("-0", "+7", "007", ... are
  refused at the strict boundary);
- invalid and oversized input is a controlled rejection (ValueError /
  HTTP 422 / None), never another exception;
- null stays null.
"""
from __future__ import annotations

import random

import numpy as np
import pytest

from api.schemas.identifiers import BIGINT_MAX, BIGINT_MIN, parse_identifier
from api.schemas.work_items import CommandResultOut
from services import (
    load_matching_service,
    operations_attachment_service,
    operations_case_service,
    operations_inbox_service,
)

SEED = 20261210
SAMPLE_SIZE = 3000
TWO_53 = 2**53

HELPERS = [m.int_or_none for m in (
    operations_inbox_service, load_matching_service, operations_case_service, operations_attachment_service,
)]
HELPER_IDS = [f.__module__.rsplit(".", 1)[-1] for f in HELPERS]


def _identifiers(rng: random.Random, count: int) -> list[int]:
    fixed = [0, 1, -1, 2, -2, TWO_53 - 1, TWO_53, TWO_53 + 1, -(TWO_53 + 1), BIGINT_MAX, BIGINT_MAX - 1,
             BIGINT_MIN, BIGINT_MIN + 1]
    fixed += [sign * (2**k + delta) for k in range(1, 63) for delta in (-1, 0, 1) for sign in (1, -1)]
    drawn = []
    while len(drawn) < count:
        band = rng.randrange(4)
        if band == 0:
            drawn.append(rng.randint(BIGINT_MIN, BIGINT_MAX))                 # whole domain
        elif band == 1:
            drawn.append(rng.choice((1, -1)) * rng.randint(TWO_53 - 10**6, TWO_53 + 10**6))  # float64 edge
        elif band == 2:
            drawn.append(rng.randint(BIGINT_MAX - 10**6, BIGINT_MAX))           # upper limit
        else:
            drawn.append(rng.randint(BIGINT_MIN, BIGINT_MIN + 10**6))           # lower limit
    return [n for n in fixed if BIGINT_MIN <= n <= BIGINT_MAX] + drawn


IDENTIFIERS = _identifiers(random.Random(SEED), SAMPLE_SIZE)


def test_the_sample_exercises_float64_loss():
    """The properties below are meaningful only if float would fail them."""
    lossy = [n for n in IDENTIFIERS if int(float(n)) != n]
    assert len(lossy) > SAMPLE_SIZE // 2


# --- strict API boundary --------------------------------------------------

def test_boundary_round_trip_is_exact_and_canonical():
    for n in IDENTIFIERS:
        text = str(n)
        assert parse_identifier(text) == n
        # Response serialization emits the one canonical spelling.
        wire = CommandResultOut(ok=True, work_item_id=n, work_item_row_revision=n).model_dump(mode="json")["work_item_id"]
        assert wire == text
        assert parse_identifier(wire) == n


def test_boundary_keeps_distinct_identifiers_distinct():
    ordered = sorted(set(IDENTIFIERS))
    texts = [str(n) for n in ordered]
    assert len(set(texts)) == len(ordered)
    for low, high in zip(ordered, ordered[1:]):
        if high == low + 1:  # adjacent: the case float64 merges above 2**53
            assert parse_identifier(str(low)) != parse_identifier(str(high))


def _noncanonical_spellings(n: int) -> list[str]:
    text = str(n)
    digits = text.lstrip("-")
    sign = "-" if n < 0 else ""
    spellings = [f"+{text}", f" {text}", f"{text} ", f"{text}.0", f"{text}e0", f"{sign}0{digits}",
                 f"{sign}00{digits}", f"{text}\n", f"١{digits}", f"{sign}{digits}_"]
    if n == 0:
        spellings += ["-0", "-00", "+0"]
    return spellings


def test_boundary_accepts_exactly_one_spelling_per_identifier():
    rng = random.Random(SEED + 1)
    for n in [0, *rng.sample(IDENTIFIERS, 400)]:
        for spelling in _noncanonical_spellings(n):
            with pytest.raises(ValueError):
                parse_identifier(spelling)


def _oversized_and_invalid(rng: random.Random) -> list[object]:
    values: list[object] = [str(BIGINT_MAX + 1), str(BIGINT_MIN - 1), BIGINT_MAX + 1, BIGINT_MIN - 1,
                            float("inf"), float("nan"), 1e309, "1e309", "", "-", "--1", None, True, [], {}]
    for length in (20, 21, 64, 400, 4300, 4301, 6000):
        values.append("9" * length)
        values.append("-" + "9" * length)
        values.append("1" + "0" * (length - 1))
    alphabet = "0123456789+-. eE_x١"
    values += ["".join(rng.choice(alphabet) for _ in range(rng.randint(1, 30))) for _ in range(500)]
    return values


def test_boundary_rejects_invalid_and_oversized_input_in_a_controlled_way():
    for value in _oversized_and_invalid(random.Random(SEED + 2)):
        try:
            parsed = parse_identifier(value)
        except ValueError:
            continue  # controlled rejection (PydanticCustomError is a ValueError)
        # Only a canonical in-range identifier may parse.
        assert isinstance(value, (str, int)) and str(parsed) == str(value)
        assert BIGINT_MIN <= parsed <= BIGINT_MAX


def test_boundary_rejection_is_http_422_never_500(monkeypatch, accounts):
    from api.routers import work_items as router_module
    from tests.auth_support import session_client

    def never(*args, **kwargs):
        raise AssertionError("must not run for an invalid identifier")

    monkeypatch.setattr(router_module, "get_work_item_detail", never)
    client = session_client(accounts, raise_server_exceptions=False)
    for raw in ["-0", "-00", "+7", "007", "9" * 20, "9" * 4301, str(BIGINT_MAX + 1), "1e3", "%20", "x"]:
        response = client.get(f"/api/v1/work-items/{raw}")
        assert response.status_code == 422, (raw, response.status_code)


def test_null_stays_null_at_the_boundary():
    from api.schemas.loads import CreateLoadOut, UpdateLoadOut
    from api.schemas.work_items import AttachmentMetaOut

    for model in (CreateLoadOut(ok=False, load_id=None), UpdateLoadOut(ok=False, load_id=None, work_item_row_revision=1, load_row_revision=1)):
        body = model.model_dump(mode="json")
        assert body["load_id"] is None
        assert '"load_id":null' in model.model_dump_json()
    meta = AttachmentMetaOut(filename="f", content_type="t", is_pdf=False, attachment_ref="r")
    assert meta.model_dump(mode="json")["source_work_item_id"] is None
    rng = random.Random(SEED + 4)
    for n in rng.sample(IDENTIFIERS, 200):  # populated beside null: string, never a number
        assert UpdateLoadOut(ok=True, load_id=n, work_item_row_revision=n, load_row_revision=1).model_dump(mode="json")["load_id"] == str(n)


# --- service-layer helpers ------------------------------------------------

@pytest.mark.parametrize("helper", HELPERS, ids=HELPER_IDS)
def test_helpers_round_trip_exactly_across_the_domain(helper):
    for n in IDENTIFIERS:
        assert helper(n) == n
        assert helper(str(n)) == n
        assert helper(np.int64(n)) == n
        assert helper(f"  {n}  ") == n


@pytest.mark.parametrize("helper", HELPERS, ids=HELPER_IDS)
def test_helpers_keep_distinct_identifiers_distinct(helper):
    ordered = sorted(set(IDENTIFIERS))
    converted = [helper(str(n)) for n in ordered]
    assert converted == ordered  # injective and order-preserving


@pytest.mark.parametrize("helper", HELPERS, ids=HELPER_IDS)
def test_helpers_never_raise_on_invalid_or_oversized_input(helper):
    rng = random.Random(SEED + 3)
    for value in _oversized_and_invalid(rng) + ["0" * 6000 + "42", "-" + "0" * 6000]:
        result = helper(value)  # must not raise
        assert result is None or (isinstance(result, int) and BIGINT_MIN <= result <= BIGINT_MAX), (value, result)
    for oversized in (BIGINT_MAX + 1, BIGINT_MIN - 1, str(BIGINT_MAX + 1), "9" * 6000, 10**400):
        assert helper(oversized) is None
    assert helper("0" * 6000 + "42") == 42  # leading zeros never reach int()'s digit limit


@pytest.mark.parametrize("helper", HELPERS, ids=HELPER_IDS)
def test_helpers_keep_null_null_and_legacy_inputs(helper):
    for null in (None, "", "   ", float("nan"), np.nan):
        assert helper(null) is None
    assert (helper("7.0"), helper(7.0), helper(True), helper("abc")) == (7, 7, None, None)
