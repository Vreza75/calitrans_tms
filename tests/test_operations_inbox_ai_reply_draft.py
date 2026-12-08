"""_ops_extract_ai_reply_draft must stay directly callable - no LLM call, no
database access, no Streamlit script context - since the pending draft panel
calls it synchronously while rendering (see tests/integration/operations_inbox/
test_movement_approval.py's full-panel AppTest for the panel-level regression
this helper's missing `def` boundary caused)."""
from __future__ import annotations

from pages_app.operations_inbox import _ops_extract_ai_reply_draft


def test_returns_empty_string_for_non_dict_input() -> None:
    assert _ops_extract_ai_reply_draft(None) == ""
    assert _ops_extract_ai_reply_draft("not a dict") == ""


def test_returns_empty_string_when_no_known_key_has_a_value() -> None:
    assert _ops_extract_ai_reply_draft({"success": True}) == ""


def test_reads_direct_reply_keys_in_priority_order() -> None:
    assert _ops_extract_ai_reply_draft({"reply_draft": " hello "}) == "hello"
    assert _ops_extract_ai_reply_draft({"reply_body": "hi there"}) == "hi there"


def test_falls_back_to_nested_reply_object() -> None:
    assert _ops_extract_ai_reply_draft({"reply": {"body": "nested body"}}) == "nested body"
    assert _ops_extract_ai_reply_draft({"reply": {"text": "nested text"}}) == "nested text"


def test_nested_reply_object_without_usable_key_returns_empty_string() -> None:
    assert _ops_extract_ai_reply_draft({"reply": {"other": "x"}}) == ""
