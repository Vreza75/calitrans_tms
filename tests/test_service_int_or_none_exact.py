"""Service-layer int_or_none helpers convert BIGINT identifiers exactly.

They previously used int(float(text)), which rounds above 2**53: load
9007199254740995 became 9007199254740996 inside update_load_from_inbox_item.
Legacy non-integer inputs keep their previous behavior.
"""
from __future__ import annotations

import numpy as np
import pytest

from services import (
    load_matching_service,
    operations_attachment_service,
    operations_case_service,
    operations_inbox_service,
)

HELPERS = [m.int_or_none for m in (
    operations_inbox_service, load_matching_service, operations_case_service, operations_attachment_service,
)]
TARGET = 9007199254740995  # int(float(TARGET)) == 9007199254740996


@pytest.mark.parametrize("helper", HELPERS, ids=lambda f: f.__module__.rsplit(".", 1)[-1])
@pytest.mark.parametrize("value, expected", [
    (TARGET, TARGET), (str(TARGET), TARGET), (np.int64(TARGET), TARGET), (f" {TARGET} ", TARGET),
    (2**63 - 1, 2**63 - 1), (str(-(2**63)), -(2**63)), (7, 7), ("42", 42),
    # legacy behavior kept
    ("7.0", 7), (7.0, 7), (float("nan"), None), (None, None), ("", None), ("abc", None), (True, None),
])
def test_int_or_none_is_exact_for_integers(helper, value, expected):
    assert helper(value) == expected
