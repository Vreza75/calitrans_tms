# services/operations_attachment_service.py

from __future__ import annotations

import hashlib
import logging
import numbers
import re
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parseaddr
from io import BytesIO
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text as sa_text
from sqlalchemy.engine import Connection

from ai_agents.hybrid_document_parser import parse_document_hybrid
from config import DOCUMENT_STORAGE_DIR
from db_client import execute, read_df
from utils.text_helpers import json_dump
from utils.ttl_cache import ttl_cache
from services import inbox_evidence
from services.load_matching_service import (
    ATTACHMENT_PREVIEW_CHARS,
    CUSTOMER_PROVENANCE_VERSION,
    existing_load_columns,
)
from services.order_parser import extract_text_from_pdf
from services.operations_attachment_core import (
    OPERATIONS_ATTACHMENTS_KEY,
    OPERATIONS_PDF_ATTACHMENTS_KEY,
    coerce_json_dict,
    extract_operations_attachments,
    extract_operations_pdf_attachments,
    group_operations_source_documents,
    is_pdf_filename,
    safe_str,
)
from services.operations_field_service import (
    derive_review_state,
    extract_operational_fields,
    reconcile_parsed_sources,
    validate_field_value,
)


logger = logging.getLogger(__name__)

OPERATIONS_ORDER_FIELDS = [
    "TYPE",
    "Customer",
    "Booking Number",
    "Reference Number",
    "Container Number",
    "Container Numbers",
    "Container Qty",
    "Size",
    "Port",
    "Terminal",
    "Port PIN",
    "Warehouse",
    "Address",
    "Full Return Terminal",
    "Delivery Need Date",
    "Document Cutoff",
    "LFD",
    "Contact Name",
    "Contact Title",
    "Contact Email",
    "Contact Phone",
    "Contact Company",
    "Dispatcher Notes",
]


PARSED_TO_LOAD_COLUMN_MAP = {
    "TYPE": "type",
    "Customer": "customer",
    "Booking Number": "booking_number",
    "Reference Number": "reference_number",
    "Container Number": "container_number",
    "Size": "size",
    "Port": "port",
    "Warehouse": "warehouse",
    "Address": "address",
    "Delivery Need Date": "delivery_need_date",
    "Document Cutoff": "document_cutoff",
    "LFD": "lfd",
    "Contact Email": "contact_email",
    "Contact Phone": "contact_phone",
    "Dispatcher Notes": "dispatcher_notes",
    "Full Return Terminal": "full_return_terminal",
}


# ============================================================
# Basic helpers
#
# safe_str, coerce_json_dict, is_pdf_filename, and the attachment
# extraction/grouping functions below live in operations_attachment_core
# (framework-neutral - see that module's docstring) and are imported
# above, not redefined here, so there is exactly one implementation of
# each.
# ============================================================

_INTEGER_TEXT = re.compile(r"([+-]?)([0-9]+)")
_BIGINT_MIN, _BIGINT_MAX = -(2**63), 2**63 - 1


def _bigint_or_none(number: int) -> int | None:
    return number if _BIGINT_MIN <= number <= _BIGINT_MAX else None


def int_or_none(value: Any) -> int | None:
    if value is None:
        return None

    try:
        if pd.isna(value):
            return None
    except Exception:
        pass

    # Identifiers are PostgreSQL BIGINT: an exact integer or integer text is
    # converted exactly - never through float, which rounds above 2**53
    # (9007199254740995 would become load 9007199254740996). Other inputs
    # keep the legacy float path ("7.0" -> 7). Anything outside signed
    # BIGINT, or unparseable, is None - this helper never raises.
    if isinstance(value, numbers.Integral) and not isinstance(value, bool):
        return _bigint_or_none(int(value))

    value_text = safe_str(value)
    if not value_text:
        return None

    integer_text = _INTEGER_TEXT.fullmatch(value_text)
    if integer_text:
        sign, digits = integer_text.groups()
        significant = digits.lstrip("0") or "0"
        # Over 19 significant digits is beyond BIGINT: reject before int(),
        # which raises ValueError past Python's 4300-digit limit.
        if len(significant) > 19:
            return None
        return _bigint_or_none(int(sign + significant))

    try:
        return _bigint_or_none(int(float(value_text)))
    except Exception:
        return None


def field_count(parsed: dict) -> int:
    return sum(1 for field in OPERATIONS_ORDER_FIELDS if safe_str(parsed.get(field, "")))


def safe_storage_name(value: str, fallback: str = "file") -> str:
    name = Path(str(value or fallback)).name
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._")
    return name or fallback


def operations_attachment_storage_dir() -> Path:
    storage_dir = Path(DOCUMENT_STORAGE_DIR) / "operations_inbox"
    storage_dir.mkdir(parents=True, exist_ok=True)
    return storage_dir


# Compatibility aliases
_safe_str = safe_str
_int_or_none = int_or_none
_coerce_json_dict = coerce_json_dict
_json_dump = json_dump
_field_count = field_count
_safe_storage_name = safe_storage_name
_operations_pdf_storage_dir = operations_attachment_storage_dir
_is_pdf_filename = is_pdf_filename


# ============================================================
# Attachment text extraction
# ============================================================

def decode_text_attachment(content: bytes) -> str:
    for encoding in ["utf-8", "latin-1", "cp1252"]:
        try:
            return (content or b"").decode(encoding, errors="ignore").strip()
        except Exception:
            continue
    return ""


def extract_docx_text(content: bytes) -> str:
    try:
        with zipfile.ZipFile(BytesIO(content or b"")) as archive:
            xml_data = archive.read("word/document.xml")
    except Exception:
        return ""

    try:
        root = ET.fromstring(xml_data)
    except Exception:
        return ""

    text_nodes = []

    for node in root.iter():
        if node.tag.endswith("}t") and node.text:
            text_nodes.append(node.text)
        elif node.tag.endswith("}p"):
            text_nodes.append("\n")

    return " ".join(text_nodes).replace(" \n ", "\n").strip()


def parse_operations_pdf_bytes(content: bytes, filename: str) -> tuple[str, dict]:
    pdf_file = BytesIO(content or b"")
    pdf_file.name = filename or "attachment.pdf"

    pdf_text = extract_text_from_pdf(pdf_file)

    if not pdf_text:
        return "", {}

    hybrid_doc_result = parse_document_hybrid(
        document_text=pdf_text,
        filename=filename,
        email_subject="",
        email_body="",
        company_memory={},
    )

    parsed = dict(hybrid_doc_result.get("parsed_fields", {}) or {})
    shared = extract_operational_fields(document_text=pdf_text)
    for field, value in shared["fields"].items():
        if value not in ("", None, []):
            parsed[field] = value
    for field in OPERATIONS_ORDER_FIELDS:
        if field not in shared["fields"] and parsed.get(field) not in ("", None, []):
            if not validate_field_value(field, parsed[field], source="document", method="legacy_document_parser")[0]:
                parsed[field] = [] if field == "Container Numbers" else ""
    parsed["_field_candidates"] = shared["candidates"]
    parsed["_confidence"] = shared["confidence"]
    parsed["_candidate_conflicts"] = shared.get("conflicts", [])
    parsed["_hybrid_document_parser"] = hybrid_doc_result

    return pdf_text, parsed


def parse_operations_attachment_bytes(
    content: bytes,
    filename: str,
    content_type: str = "",
) -> tuple[str, dict]:
    filename_lower = safe_str(filename).lower()
    content_type = safe_str(content_type).lower()

    if is_pdf_filename(filename, content_type):
        return parse_operations_pdf_bytes(content, filename)

    if filename_lower.endswith(".docx") or content_type.endswith("wordprocessingml.document"):
        text = extract_docx_text(content)

        if not text:
            return "", {}

        hybrid_doc_result = parse_document_hybrid(
            document_text=text,
            filename=filename,
            email_subject="",
            email_body="",
            company_memory={},
        )

        parsed = dict(hybrid_doc_result.get("parsed_fields", {}) or {})
        shared = extract_operational_fields(document_text=text)
        for field, value in shared["fields"].items():
            if value not in ("", None, []):
                parsed[field] = value
        for field in OPERATIONS_ORDER_FIELDS:
            if field not in shared["fields"] and parsed.get(field) not in ("", None, []):
                if not validate_field_value(field, parsed[field], source="document", method="legacy_document_parser")[0]:
                    parsed[field] = [] if field == "Container Numbers" else ""
        parsed["_field_candidates"] = shared["candidates"]
        parsed["_confidence"] = shared["confidence"]
        parsed["_candidate_conflicts"] = shared.get("conflicts", [])
        parsed["_hybrid_document_parser"] = hybrid_doc_result

        return text, parsed

    if filename_lower.endswith((".txt", ".csv", ".tsv")) or content_type.startswith("text/"):
        text = decode_text_attachment(content)

        if not text:
            return "", {}

        hybrid_doc_result = parse_document_hybrid(
            document_text=text,
            filename=filename,
            email_subject="",
            email_body="",
            company_memory={},
        )

        parsed = dict(hybrid_doc_result.get("parsed_fields", {}) or {})
        shared = extract_operational_fields(document_text=text)
        for field, value in shared["fields"].items():
            if value not in ("", None, []):
                parsed[field] = value
        for field in OPERATIONS_ORDER_FIELDS:
            if field not in shared["fields"] and parsed.get(field) not in ("", None, []):
                if not validate_field_value(field, parsed[field], source="document", method="legacy_document_parser")[0]:
                    parsed[field] = [] if field == "Container Numbers" else ""
        parsed["_field_candidates"] = shared["candidates"]
        parsed["_confidence"] = shared["confidence"]
        parsed["_candidate_conflicts"] = shared.get("conflicts", [])
        parsed["_hybrid_document_parser"] = hybrid_doc_result

        return text, parsed

    return "", {}


# Compatibility aliases
_decode_text_attachment = decode_text_attachment
_extract_docx_text = extract_docx_text
_parse_operations_pdf_bytes = parse_operations_pdf_bytes
_parse_operations_attachment_bytes = parse_operations_attachment_bytes


# ============================================================
# Save / read / parse saved attachments
# ============================================================

def save_operations_attachment(
    *,
    content: bytes,
    filename: str,
    message_id: str,
    attachment_index: int,
    content_type: str = "",
) -> dict:
    content = content or b""
    safe_message = safe_storage_name(message_id, "operations_email")[:90]

    fallback_extension = ".pdf" if safe_str(content_type).lower() == "application/pdf" else ""
    safe_filename = safe_storage_name(filename, f"attachment_{attachment_index}{fallback_extension}")

    stored_path = operations_attachment_storage_dir() / f"{safe_message}_{attachment_index}_{safe_filename}"
    stored_path.write_bytes(content)

    return describe_attachment(content=content, filename=safe_filename, message_id=message_id,
                               attachment_index=attachment_index, content_type=content_type,
                               reference=str(stored_path))


def describe_attachment(*, content: bytes, filename: str, message_id: str, attachment_index: int,
                        content_type: str, reference: str) -> dict:
    """Same parser and provenance for local files and verified Inbox bytes."""
    content_sha256 = hashlib.sha256(content).hexdigest()
    safe_filename = safe_storage_name(filename, f"attachment_{attachment_index}")
    try:
        attachment_text, attachment_parsed = parse_operations_attachment_bytes(
            content,
            safe_filename,
            content_type,
        )
        parse_error = ""
    except Exception as exc:
        attachment_text = ""
        attachment_parsed = {}
        parse_error = str(exc)

    is_pdf = is_pdf_filename(safe_filename, content_type)

    return {
        "filename": safe_filename,
        "file_path": reference,
        "content_type": content_type or ("application/pdf" if is_pdf else "application/octet-stream"),
        "is_pdf": is_pdf,
        "parsed_data": attachment_parsed,
        "fields_found": field_count(attachment_parsed),
        "text_preview": attachment_text[:ATTACHMENT_PREVIEW_CHARS],
        # Candidates above keep the document's original characters
        # (raw_value) under this customer-provenance contract version.
        # Attachments without it are revalidated against text_preview (see
        # load_matching_service.attachment_customer_candidates).
        "customer_provenance_version": CUSTOMER_PROVENANCE_VERSION,
        "parse_error": parse_error,
        "size_bytes": len(content),
        "content_sha256": content_sha256,
        "source_message_id": safe_str(message_id),
        "attachment_index": int(attachment_index),
        "imported_at": datetime.now().isoformat(timespec="seconds"),
    }


def save_operations_pdf_attachment(
    *,
    content: bytes,
    filename: str,
    message_id: str,
    attachment_index: int,
) -> dict:
    return save_operations_attachment(
        content=content,
        filename=filename,
        message_id=message_id,
        attachment_index=attachment_index,
        content_type="application/pdf",
    )


@ttl_cache(ttl_seconds=900)
def read_operations_attachment_file_cached(file_path: str, modified_ns: int) -> bytes:
    return Path(file_path).read_bytes()


def read_operations_attachment_bytes(file_path: str) -> bytes:
    if file_path.startswith(inbox_evidence.PREFIX):
        return inbox_evidence.read(file_path)
    path = Path(file_path)
    return read_operations_attachment_file_cached(str(path), path.stat().st_mtime_ns)


def read_operations_pdf_bytes(file_path: str) -> bytes:
    return read_operations_attachment_bytes(file_path)


@ttl_cache(ttl_seconds=900)
def parse_operations_attachment_file_cached(
    file_path: str,
    filename: str,
    content_type: str,
    modified_ns: int,
) -> tuple[str, dict]:
    content = Path(file_path).read_bytes()
    return parse_operations_attachment_bytes(content, filename, content_type)


def parse_saved_operations_attachment(
    file_path: str,
    filename: str,
    content_type: str = "",
) -> tuple[str, dict]:
    if file_path.startswith(inbox_evidence.PREFIX):
        return parse_operations_attachment_bytes(inbox_evidence.read(file_path), filename, content_type)
    path = Path(file_path)
    return parse_operations_attachment_file_cached(
        str(path),
        filename,
        content_type,
        path.stat().st_mtime_ns,
    )


@ttl_cache(ttl_seconds=900)
def parse_operations_pdf_file_cached(
    file_path: str,
    filename: str,
    modified_ns: int,
) -> tuple[str, dict]:
    content = Path(file_path).read_bytes()
    return parse_operations_pdf_bytes(content, filename)


def parse_saved_operations_pdf(file_path: str, filename: str) -> tuple[str, dict]:
    if file_path.startswith(inbox_evidence.PREFIX):
        return parse_operations_pdf_bytes(inbox_evidence.read(file_path), filename)
    path = Path(file_path)
    return parse_operations_pdf_file_cached(str(path), filename, path.stat().st_mtime_ns)


# Compatibility aliases
_save_operations_attachment = save_operations_attachment
_save_operations_pdf_attachment = save_operations_pdf_attachment
_read_operations_pdf_file = read_operations_attachment_file_cached
_read_operations_attachment_bytes = read_operations_attachment_bytes
_read_operations_pdf_bytes = read_operations_pdf_bytes
_parse_operations_attachment_file = parse_operations_attachment_file_cached
_parse_saved_operations_attachment = parse_saved_operations_attachment
_parse_operations_pdf_file = parse_operations_pdf_file_cached
_parse_saved_operations_pdf = parse_saved_operations_pdf


# ============================================================
# Attachment extraction / merging
#
# extract_operations_attachments, extract_operations_pdf_attachments, and
# group_operations_source_documents now live in operations_attachment_core
# (imported above) - kept here only as re-exports so every existing
# `from services.operations_attachment_service import
# extract_operations_attachments` (etc.) call site keeps working.
# ============================================================


def merge_operations_order_fields(body_parsed: dict, document_parsed: dict) -> tuple[dict, list[dict], list[str]]:
    return reconcile_parsed_sources(
        coerce_json_dict(body_parsed),
        coerce_json_dict(document_parsed),
        fields=OPERATIONS_ORDER_FIELDS,
    )


def merge_operations_body_parsed_fields(current: dict, reparsed: dict) -> tuple[dict, bool]:
    updated = dict(current or {})
    reparsed = coerce_json_dict(reparsed)
    changed = False

    for field in OPERATIONS_ORDER_FIELDS:
        existing_value = safe_str(updated.get(field, ""))
        incoming_value = safe_str(reparsed.get(field, ""))

        if not incoming_value:
            continue

        should_replace = not existing_value

        if field == "Container Number" and incoming_value and existing_value.upper() != incoming_value.upper():
            incoming_notes = safe_str(reparsed.get("Dispatcher Notes", ""))
            should_replace = "container correction noted" in incoming_notes.lower()

        if should_replace:
            updated[field] = incoming_value
            changed = True

    current_notes = safe_str(updated.get("Dispatcher Notes", ""))
    incoming_notes = safe_str(reparsed.get("Dispatcher Notes", ""))

    if incoming_notes and incoming_notes.lower() not in current_notes.lower():
        updated["Dispatcher Notes"] = f"{current_notes}; {incoming_notes}".strip("; ").strip()
        changed = True

    return updated, changed


_ATTACHMENT_MERGE_IDENTITY_FIELDS = {"Contact Name", "Contact Email", "Contact Phone", "Contact Company"}


def merge_saved_attachment_fields(parsed: dict, saved_attachments: list[dict], force: bool = False) -> dict:
    """force=False (default): only fill fields that are currently blank -
    used when an attachment is first saved/imported. force=True: an
    already-populated order/route field may be replaced by a fresh
    non-blank reparse result - used both for the initial merge (the
    email-body-only parse's values are just weak fallback guesses, not
    dispatcher-confirmed, so the specialized document parser should win
    per the documented parsing precedence) and for an explicit dispatcher
    "Parse / Reparse" click. order_intake.parsed_data has no field-level
    dispatcher-confirmed tracking of its own (that lives on the separate
    pending-draft table), so this is safe to force-overwrite.

    IDENTITY FIELD POLICY (Contact Name/Email/Phone/Company) - independent
    of `force`, and independent of the order/route-field rule above:

      - blank existing value            -> may be filled by a valid document value.
      - non-blank, VALID existing value -> protected; never replaced by a
                                            document scan, regardless of `force`.
      - non-blank, INVALID existing value -> treated the same as blank: may
                                            be replaced by a valid document value.

    This is deliberately NOT pure "fill-blank-only" - an invalid existing
    value (e.g. a garbage fragment from an earlier bad parse) is no more
    trustworthy than a blank one, so it does not block a valid correction.
    The sender's own email header is a more reliable identity signal than a
    document-text scan, which can easily mis-capture an unrelated line
    (e.g. a steamship line or warehouse name) as a contact name in a
    document that has no real signature block - that is why a *valid*
    existing identity value is protected even when `force=True` forces
    every other field to accept the document's value.

    Known limitation: order_intake.parsed_data has no field-level
    dispatcher-confirmed flag (see above), so "valid existing value" is
    used as the closest safe proxy for "already trustworthy" - there is no
    way to distinguish a dispatcher-confirmed identity from an
    automatically-parsed-but-valid one at this layer. If field-level
    confirmation metadata is added to this structure in the future, this
    policy should be tightened to require it explicitly for the "protected"
    case instead of validity alone."""
    updated = dict(parsed or {})

    for attachment in saved_attachments:
        attachment_parsed = coerce_json_dict(attachment.get("parsed_data") or {})
        eligible_document_fields = dict(attachment_parsed)
        if not force:
            for field in OPERATIONS_ORDER_FIELDS:
                existing_value = updated.get(field, "")
                existing_valid = validate_field_value(
                    field,
                    existing_value,
                    source="persisted_email",
                    method="parsed_value",
                )[0]
                if existing_value and existing_valid and field != "Dispatcher Notes":
                    eligible_document_fields[field] = ""

        for field in _ATTACHMENT_MERGE_IDENTITY_FIELDS:
            existing_value = updated.get(field, "")
            existing_valid = validate_field_value(
                field,
                existing_value,
                source="persisted_email",
                method="parsed_value",
            )[0]
            if existing_value and existing_valid:
                eligible_document_fields[field] = ""

        updated, _, _ = reconcile_parsed_sources(
            updated,
            eligible_document_fields,
            fields=OPERATIONS_ORDER_FIELDS,
        )

    if saved_attachments:
        updated[OPERATIONS_ATTACHMENTS_KEY] = saved_attachments

        pdf_attachments = [
            item
            for item in saved_attachments
            if is_pdf_filename(item.get("filename", ""), item.get("content_type", "")) or bool(item.get("is_pdf"))
        ]

        if pdf_attachments:
            updated[OPERATIONS_PDF_ATTACHMENTS_KEY] = pdf_attachments

    return updated


def store_operations_parsed_data(intake_id: int, parsed_data: dict, action_required: str | None = None) -> None:
    parsed_data = dict(parsed_data or {})
    reconciliation = parsed_data.get("_reconciliation") if isinstance(parsed_data.get("_reconciliation"), dict) else {}
    review = derive_review_state(
        parsed_data,
        conflicts=list(
            dict.fromkeys(
                [
                    *(reconciliation.get("conflicts") or []),
                    *(parsed_data.get("_candidate_conflicts") or []),
                ]
            )
        ),
        parser_failures=list(parsed_data.get("_parser_failures") or []),
    )
    parsed_data["_needs_review"] = review["needs_review"]
    parsed_data["_confidence"] = review["confidence"]
    parsed_data["_review_reasons"] = review
    params = {
        "intake_id": int(intake_id),
        "parsed_data": json_dump(parsed_data),
        "action_required": action_required,
        "confidence_score": int(round(review["confidence"] * 100)),
        "needs_review": review["needs_review"],
        "review_reason": "; ".join(
            [
                *(f"Conflict: {field}" for field in review["conflicts"]),
                *(f"Missing: {field}" for field in review["missing_required_fields"]),
                *(f"Invalid: {field}" for field in review["invalid_selected_fields"]),
                *review["parser_failures"],
            ]
        ),
    }
    try:
        execute(
            """
            update order_intake
            set parsed_data = cast(:parsed_data as jsonb),
                action_required = coalesce(:action_required, action_required),
                confidence_score = :confidence_score,
                llm_review_required = :needs_review,
                llm_review_reason = :review_reason
            where id = :intake_id
            """,
            params,
        )
    except Exception:
        logger.exception(
            "operations parsed_data persistence failed",
            extra={"intake_id": int(intake_id), "stage": "store_operations_parsed_data"},
        )
        raise


# Compatibility aliases
_extract_operations_attachments = extract_operations_attachments
_extract_operations_pdf_attachments = extract_operations_pdf_attachments
_group_operations_source_documents = group_operations_source_documents
_merge_operations_order_fields = merge_operations_order_fields
_merge_operations_body_parsed_fields = merge_operations_body_parsed_fields
_merge_saved_attachment_fields = merge_saved_attachment_fields
_store_operations_parsed_data = store_operations_parsed_data


# ============================================================
# Email item matching / mailbox backfill
# ============================================================

def extract_email_address(value: str) -> str:
    parsed = parseaddr(str(value or ""))
    return parsed[1] or str(value or "").strip()


def email_received_lookup_key(value) -> str:
    if value is None:
        return ""

    try:
        if pd.isna(value):
            return ""
    except Exception:
        pass

    parsed = pd.to_datetime(value, errors="coerce", utc=True)

    if pd.isna(parsed):
        return safe_str(value)

    return parsed.isoformat()


def email_subject_match_key(value: str) -> str:
    text = safe_str(value).lower()

    while True:
        cleaned = re.sub(r"^\s*(?:re|fw|fwd)\s*:\s*", "", text, flags=re.I)
        if cleaned == text:
            break
        text = cleaned

    return re.sub(r"\s+", " ", text).strip()


def email_body_match_key(value: str) -> str:
    text = re.sub(r"\s+", " ", safe_str(value).lower()).strip()
    return text[:240]


def email_item_matches_operations_record(item: dict, record: dict) -> bool:
    item_message_id = safe_str(item.get("message_id") or item.get("id", ""))
    record_message_id = safe_str(record.get("source_message_id", ""))

    if item_message_id and record_message_id and item_message_id == record_message_id:
        return True

    item_subject = email_subject_match_key(item.get("subject", ""))
    record_subject = email_subject_match_key(record.get("source_subject", ""))

    if not item_subject or item_subject != record_subject:
        return False

    item_sender = extract_email_address(item.get("from", "")).lower()
    record_sender = extract_email_address(record.get("source_sender", "")).lower()

    if item_sender and record_sender and item_sender != record_sender:
        return False

    item_received = email_received_lookup_key(item.get("received_at"))
    record_received = email_received_lookup_key(record.get("source_received_at"))

    if item_received and record_received and item_received == record_received:
        return True

    item_body = email_body_match_key(item.get("body", ""))
    record_body = email_body_match_key(record.get("raw_text", ""))

    return bool(item_body and record_body and (item_body in record_body or record_body in item_body))


def backfill_operations_email_attachments(
    *,
    existing_record: dict,
    email_item: dict,
    message_id: str,
) -> int:
    parsed = coerce_json_dict(existing_record.get("parsed_data"))
    existing_attachments = extract_operations_attachments(parsed, existing_record)

    existing_paths = {
        safe_str(item.get("file_path", ""))
        for item in existing_attachments
    }
    existing_hashes = {
        safe_str(item.get("content_sha256", "")).lower()
        for item in existing_attachments
        if safe_str(item.get("content_sha256", ""))
    }

    new_attachments = []
    new_hashes: set[str] = set()

    for attachment_index, attachment in enumerate(email_item.get("attachments", []) or [], start=1):
        filename = safe_str(attachment.get("filename", ""))
        content = attachment.get("content") or b""
        content_type = safe_str(attachment.get("content_type", ""))

        if not filename or not content:
            continue

        content_sha256 = hashlib.sha256(content).hexdigest()
        if content_sha256 in existing_hashes or content_sha256 in new_hashes:
            continue

        saved = save_operations_attachment(
            content=content,
            filename=filename,
            message_id=message_id or f"intake-{existing_record.get('id')}",
            attachment_index=len(existing_attachments) + len(new_attachments) + attachment_index,
            content_type=content_type,
        )

        if safe_str(saved.get("file_path", "")) in existing_paths:
            continue

        saved["source_message_id"] = message_id
        saved["content_sha256"] = (
            safe_str(saved.get("content_sha256")) or content_sha256
        )
        saved["source_work_item_id"] = existing_record.get("id")
        saved["source_subject"] = safe_str(existing_record.get("source_subject"))
        saved["source_received_at"] = safe_str(existing_record.get("source_received_at"))
        saved["conversation_key"] = safe_str(existing_record.get("conversation_key"))
        saved["matched_load_id"] = existing_record.get("matched_load_id")
        new_hashes.add(content_sha256)
        new_attachments.append(saved)

    if not new_attachments:
        return 0

    merged_attachments = existing_attachments + new_attachments
    updated_parsed = merge_saved_attachment_fields(parsed, merged_attachments)
    sync_metadata = coerce_json_dict(updated_parsed.get("_email_sync"))
    sync_metadata["source_attachment_count"] = max(
        int(sync_metadata.get("source_attachment_count") or 0),
        len(email_item.get("attachments", []) or []),
    )
    sync_metadata["saved_attachment_count"] = len(merged_attachments)
    updated_parsed["_email_sync"] = sync_metadata

    primary = next(
        (
            item
            for item in merged_attachments
            if is_pdf_filename(item.get("filename", ""), item.get("content_type", ""))
        ),
        merged_attachments[0],
    )

    execute(
        """
        update order_intake
        set parsed_data = cast(:parsed_data as jsonb),
            filename = coalesce(filename, :filename),
            file_path = coalesce(file_path, :file_path),
            action_required = case
                when coalesce(action_required, '') = '' then :action_required
                else action_required
            end
        where id = :intake_id
        """,
        {
            "intake_id": int(existing_record["id"]),
            "parsed_data": json_dump(updated_parsed),
            "filename": primary.get("filename"),
            "file_path": primary.get("file_path"),
            "action_required": order_action_required_from_parsed(updated_parsed),
        },
    )

    return len(new_attachments)


def backfill_operations_pdf_attachments(
    *,
    existing_record: dict,
    email_item: dict,
    message_id: str,
) -> int:
    return backfill_operations_email_attachments(
        existing_record=existing_record,
        email_item=email_item,
        message_id=message_id,
    )


def rescan_operations_request_attachments(
    record,
    fetch_by_message_id=None,
    fetch_recent_emails=None,
    limit: int = 250,
) -> dict:
    record_dict = record.to_dict() if hasattr(record, "to_dict") else dict(record or {})

    result = {
        "checked": 0,
        "matched": 0,
        "source_attachment_count": 0,
        "saved": 0,
        "attachment_names": [],
    }

    message_id = safe_str(record_dict.get("source_message_id", ""))

    emails = []

    if message_id and callable(fetch_by_message_id):
        try:
            emails.extend(fetch_by_message_id(message_id, limit=5))
        except Exception:
            pass

    exact_matches = [
        item
        for item in emails
        if email_item_matches_operations_record(item, record_dict)
    ]

    if exact_matches:
        emails = exact_matches
    elif callable(fetch_recent_emails):
        try:
            emails = fetch_recent_emails(limit=limit)
        except Exception:
            emails = []

    result["checked"] = len(emails)

    for item in emails:
        if not email_item_matches_operations_record(item, record_dict):
            continue

        result["matched"] += 1

        attachments = item.get("attachments", []) or []
        result["source_attachment_count"] += len(attachments)

        result["attachment_names"].extend(
            [
                safe_str(attachment.get("filename", ""))
                for attachment in attachments
                if safe_str(attachment.get("filename", ""))
            ]
        )

        message_id = safe_str(item.get("message_id") or item.get("id") or record_dict.get("source_message_id", ""))

        result["saved"] += backfill_operations_email_attachments(
            existing_record=record_dict,
            email_item=item,
            message_id=message_id or f"intake-{record_dict.get('id')}",
        )

    result["attachment_names"] = sorted(set(result["attachment_names"]))

    return result


def order_action_required_from_parsed(parsed: dict) -> str:
    missing = []

    for field in ["Booking Number", "Customer", "Warehouse"]:
        if not safe_str(parsed.get(field, "")):
            missing.append(field)

    if missing:
        return "Missing order details: " + ", ".join(missing)

    return "New booking details found; review parsed fields before creating order."


# Compatibility aliases
_extract_email_address = extract_email_address
_email_received_lookup_key = email_received_lookup_key
_email_subject_match_key = email_subject_match_key
_email_body_match_key = email_body_match_key
_email_item_matches_operations_record = email_item_matches_operations_record
_backfill_operations_email_attachments = backfill_operations_email_attachments
_backfill_operations_pdf_attachments = backfill_operations_pdf_attachments
_rescan_operations_request_attachments = rescan_operations_request_attachments
_order_action_required_from_parsed = order_action_required_from_parsed


# ============================================================
# Load update / document attachment helpers
# ============================================================

def update_load_from_operations_parsed(
    load_id,
    parsed: dict,
    overwrite: bool = False,
    *,
    conn: Connection | None = None,
) -> dict:
    """`conn` is optional and defaults to None, so every existing caller
    keeps its current own-commit behavior unchanged. Pass an open
    connection (see db_client.transaction()) to run the update as part of
    a larger multi-statement business command instead."""
    load_id = int_or_none(load_id)
    parsed = coerce_json_dict(parsed)

    result = {
        "load_id": load_id,
        "updated_fields": [],
        "skipped_fields": [],
        "error": "",
    }

    if load_id is None:
        result["error"] = "Missing load id."
        return result

    load_columns = existing_load_columns()

    mapped_updates = {}

    for parsed_field, load_column in PARSED_TO_LOAD_COLUMN_MAP.items():
        if load_column not in load_columns:
            continue

        value = safe_str(parsed.get(parsed_field, ""))

        if not value:
            continue

        mapped_updates[load_column] = value

    if not mapped_updates:
        return result

    select_sql = sa_text(
        f"""
        select {", ".join(["id"] + list(mapped_updates.keys()))}
        from loads
        where id = :load_id
        limit 1
        """
    )

    try:
        if conn is not None:
            current_row = conn.execute(select_sql, {"load_id": load_id}).mappings().first()
            current = dict(current_row) if current_row is not None else None
        else:
            current_df = read_df(str(select_sql), {"load_id": load_id})
            current = current_df.iloc[0].to_dict() if not current_df.empty else None
    except Exception as exc:
        result["error"] = str(exc)
        return result

    if current is None:
        result["error"] = "Load not found."
        return result

    final_updates = {}

    for column, value in mapped_updates.items():
        existing_value = safe_str(current.get(column, ""))

        if existing_value and not overwrite:
            result["skipped_fields"].append(column)
            continue

        final_updates[column] = value

    if not final_updates:
        return result

    set_clause = ", ".join([f"{column} = :{column}" for column in final_updates.keys()])
    params = dict(final_updates)
    params["load_id"] = load_id
    update_sql = sa_text(
        f"""
        update loads
        set {set_clause},
            updated_at = now()
        where id = :load_id
        """
    )

    try:
        if conn is not None:
            conn.execute(update_sql, params)
        else:
            execute(str(update_sql), params)
    except Exception as exc:
        result["error"] = str(exc)
        return result

    result["updated_fields"] = list(final_updates.keys())
    return result


def update_load_from_operations_pdf(
    load_id,
    parsed: dict,
    overwrite: bool = False,
    *,
    conn: Connection | None = None,
) -> dict:
    return update_load_from_operations_parsed(load_id, parsed, overwrite=overwrite, conn=conn)


def attach_saved_operations_file_to_load(
    *,
    load_id,
    attachment: dict,
    document_type: str = "Operations Attachment",
) -> dict:
    load_id = int_or_none(load_id)

    result = {
        "load_id": load_id,
        "attached": False,
        "document_id": None,
        "error": "",
    }

    if load_id is None:
        result["error"] = "Missing load id."
        return result

    filename = safe_str(attachment.get("filename", ""))
    file_path = safe_str(attachment.get("file_path", ""))

    if file_path.startswith(inbox_evidence.PREFIX):
        result["error"] = "Upload this Inbox attachment separately as an official load document."
        return result
    if not filename or not file_path:
        result["error"] = "Attachment is missing filename or file path."
        return result

    try:
        execute(
            """
            insert into documents (
                load_id,
                document_type,
                filename,
                file_path,
                created_at
            )
            values (
                :load_id,
                :document_type,
                :filename,
                :file_path,
                now()
            )
            """,
            {
                "load_id": load_id,
                "document_type": document_type,
                "filename": filename,
                "file_path": file_path,
            },
        )

        result["attached"] = True
        return result

    except Exception as exc:
        result["error"] = str(exc)
        return result


def attach_saved_pdf_to_load(
    *,
    load_id,
    attachment: dict,
    document_type: str = "Operations PDF",
) -> dict:
    return attach_saved_operations_file_to_load(
        load_id=load_id,
        attachment=attachment,
        document_type=document_type,
    )


def import_uploaded_operations_attachment(
    *,
    uploaded_file,
    message_id: str,
    attachment_index: int = 1,
) -> dict:
    filename = safe_str(getattr(uploaded_file, "name", "")) or f"uploaded_attachment_{attachment_index}"
    content = uploaded_file.getvalue() if hasattr(uploaded_file, "getvalue") else uploaded_file.read()
    content_type = safe_str(getattr(uploaded_file, "type", ""))

    return save_operations_attachment(
        content=content or b"",
        filename=filename,
        message_id=message_id,
        attachment_index=attachment_index,
        content_type=content_type,
    )


# Compatibility aliases
_update_load_from_operations_parsed = update_load_from_operations_parsed
_update_load_from_operations_pdf = update_load_from_operations_pdf
_attach_saved_operations_file_to_load = attach_saved_operations_file_to_load
_attach_saved_pdf_to_load = attach_saved_pdf_to_load
_import_uploaded_operations_attachment = import_uploaded_operations_attachment
