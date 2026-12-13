from __future__ import annotations

import numbers
import re
import string
import unicodedata
from dataclasses import dataclass
from typing import Any

import pandas as pd

from sqlalchemy import text

from db_client import read_df
from services.email_parser import extract_latest_email_body, normalize_label_text
from services.operations_field_service import _clean, extract_operational_fields
from utils.text_helpers import safe_str


AI_LOAD_CONTEXT_COLUMNS = [
    "id",
    "load_id",
    "type",
    "booking_number",
    "reference_number",
    "container_number",
    "customer",
    "port",
    "warehouse",
    "address",
    "delivery_need_date",
    "lfd",
    "status",
    "driver_name",
    "truck_assigned",
    "chassis",
    "size",
    "steamship_line",
    "vessel_name",
    "terminal",
    "pickup_appointment",
    "delivery_appointment",
    "empty_return_location",
    "empty_return_date",
    "current_location",
    "eta",
    "live_load_status",
    "live_unload_status",
    "last_driver_update",
]

AI_LOAD_CONTEXT_LABELS = {
    "id": "Load ID",
    "load_id": "External Load ID",
    "type": "Move Type",
    "booking_number": "Booking Number",
    "reference_number": "Reference Number",
    "container_number": "Container Number",
    "customer": "Customer",
    "port": "Pickup / Port",
    "warehouse": "Delivery / Warehouse",
    "address": "Delivery Address",
    "delivery_need_date": "Delivery Need Date",
    "lfd": "LFD",
    "status": "Status",
    "driver_name": "Driver",
    "truck_assigned": "Truck",
    "chassis": "Chassis",
    "size": "Container Size",
    "steamship_line": "Steamship Line",
    "vessel_name": "Vessel",
    "terminal": "Terminal",
    "pickup_appointment": "Pickup Appointment",
    "delivery_appointment": "Delivery Appointment",
    "empty_return_location": "Empty Return Location",
    "empty_return_date": "Empty Return Date",
    "current_location": "Current Location",
    "eta": "ETA",
    "live_load_status": "Live Load Status",
    "live_unload_status": "Live Unload Status",
    "last_driver_update": "Last Driver Update",
}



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


def existing_load_columns() -> set[str]:
    try:
        df = read_df(
            """
            select column_name
            from information_schema.columns
            where table_name = 'loads'
            """
        )

        if df.empty or "column_name" not in df.columns:
            return _fallback_load_columns()

        return set(df["column_name"].astype(str).tolist())

    except Exception:
        return _fallback_load_columns()


def _fallback_load_columns() -> set[str]:
    return {
        "id",
        "load_id",
        "type",
        "booking_number",
        "reference_number",
        "container_number",
        "customer",
        "port",
        "warehouse",
        "address",
        "delivery_need_date",
        "lfd",
        "status",
        "driver_name",
        "truck_assigned",
        "chassis",
        "size",
        "updated_at",
    }


def _extract_load_id_hint(text: str) -> str:
    match = re.search(
        r"\b(?:load|order)\s*(?:id|#|number)?\s*[:#-]?\s*(\d{2,})\b",
        str(text or ""),
        re.I,
    )
    return match.group(1) if match else ""


@dataclass(frozen=True)
class LoadMatch:
    outcome: str
    candidates: tuple[dict, ...] = ()
    corroborated: bool = False

    @property
    def load_id(self) -> int | None:
        """The load a business mutation may target: verified customer scope only."""
        return self.candidates[0]["Load ID"] if self.outcome == "unique_match" else None

    @property
    def routing_load_id(self) -> int | None:
        """The load Inbox classification may route to for dispatcher review.

        Besides a verified unique match, a weak (sender-derived) customer may
        route to a single load matched by at least two independent exact
        identifiers. That never authorizes a mutation (see load_id)."""
        if self.outcome == "unique_match":
            return self.load_id
        if self.outcome == "unverified_customer" and self.corroborated and len(self.candidates) == 1:
            return self.candidates[0]["Load ID"]
        return None

    @property
    def confidence(self) -> int:
        return self.candidates[0]["Match Score"] if self.candidates else 0


_IDENTIFIERS = {
    "booking_number": ("Booking Number", 100),
    "container_number": ("Container Number", 98),
    "reference_number": ("Reference Number", 90),
}


def _normalized(value: Any) -> str:
    return safe_str(value).strip().upper()


_ASCII_UPPER = str.maketrans(string.ascii_lowercase, string.ascii_uppercase)


def customer_identity_key(value: Any) -> str:
    """Deterministic, collision-free comparison key for customer names.

    NFC (canonical equivalence only - never NFKC compatibility folding),
    whitespace collapsed, and ASCII-only case folding. Non-ASCII letters are
    compared exactly, so no locale or multi-character case mapping (for
    example "ß" -> "SS") can make two different names equal. Customer-master
    identity itself is resolved in PostgreSQL by
    repositories.customer_confirmation_repo with the same rules; this
    function only compares names that never leave Python.
    """
    normalized = unicodedata.normalize("NFC", safe_str(value))
    return " ".join(normalized.split()).translate(_ASCII_UPPER)


# Customer candidates that come from an explicit customer label in the email
# body or a document. Signature, sender-identity and sender-domain values are
# weak evidence: anyone can write them, so they never verify identity.
VERIFIED_CUSTOMER_METHODS = frozenset({"customer_label", "document_label"})
# Candidate sources ingestion-time raw customer evidence covers.
_EMAIL_TEXT_SOURCES = frozenset({"email_subject", "email_body"})


@dataclass(frozen=True)
class CustomerEvidence:
    """Every customer claim in the email with its provenance, plus a status.

    status:
      verified     exactly one distinct explicit customer/document label value
      conflicting  two or more distinct explicit label values (any order)
      weak         a customer value exists but no explicit label supports it
                   (sender domain, sender identity, signature, prose)
      none         no customer claim at all
    ``customer`` is the normalized verified value, or the weak value for
    routing; it is empty when conflicting or none. Weak, conflicting and
    none never authorize a mutation on their own.
    """
    status: str
    customer: str = ""
    claims: tuple[dict, ...] = ()
    verified_name: str = ""
    # Every distinct raw explicit-label value, so the mutation boundary can
    # re-decide distinctness in PostgreSQL (the Python key may merge values
    # that are distinct customer identities there, e.g. NBSP vs space).
    verified_raw_names: tuple[str, ...] = ()
    # (raw spelling, normalized spelling) of each distinct verified label.
    # The raw spelling comes from parsed_data["_customer_raw_evidence"]
    # (captured at ingestion from the email's original characters) when
    # present, otherwise from the candidate's raw_value/value.
    verified_labels: tuple[tuple[str, str], ...] = ()
    # Where the email's label spellings come from (see evidence_provenance):
    # "raw" (original characters kept at ingestion, or provably unchanged
    # by normalization), "unavailable" (lost; labels are weak),
    # "normalized_only" (historical record: only normalized text exists),
    # or "structured" (no email text; legacy structured callers).
    provenance: str = "raw"
    # The same labels kept apart by evidence source, so each keeps its own
    # provenance: email-text labels (subject and latest body; their
    # spellings carry ``provenance``) and document labels (persisted
    # attachments whose spelling is established per attachment, see
    # attachment_customer_candidates: independently trustworthy).
    email_labels: tuple[tuple[str, str], ...] = ()
    document_labels: tuple[tuple[str, str], ...] = ()
    # Document labels from attachments saved by earlier revisions that the
    # attachment's persisted source text could not revalidate.
    unverified_document_labels: tuple[tuple[str, str], ...] = ()


# Email-label provenances whose spellings are the email's original
# characters (or provably unchanged by normalization).
TRUSTED_EMAIL_PROVENANCE = frozenset({"raw", "structured"})


def normalized_label_key(name: Any) -> str:
    """The key under which ingestion normalization makes two customer labels
    indistinguishable: _normalize_text's character rewriting (U+00A0,
    en/em dash, U+200B), the extractor's clean-up, then the Python identity
    key. Distinct customer-master records sharing this key cannot be told
    apart from normalized text alone."""
    return customer_identity_key(_clean(normalize_label_text(safe_str(name))))


# Version of the raw customer-provenance contract ingestion writes with its
# markers (parsed_data["_customer_provenance_version"]). Bump it whenever
# raw capture or the identity-sensitive character set changes, so markers
# written under the old rules are revalidated instead of trusted:
#   1 (implicit, no version key): written by earlier revisions; the raw
#     marker could hold already-normalized names (U+200B was dropped) and
#     the "equivalent" marker ignored U+200B.
#   2: every original character kept; U+200B is identity-sensitive.
CUSTOMER_PROVENANCE_VERSION = 2


def evidence_provenance(parsed: dict | None) -> str:
    """Provenance of an email intake's customer-label spellings (see
    CustomerEvidence.provenance), from the markers ingestion records.

    Markers count only when written under the current contract version.
    Older raw or "equivalent" markers are "legacy": they prove nothing about
    the original spelling, so their labels are revalidated like normalized
    text (see application.work_items.email_matching.resolve_label_identity).
    An older "unavailable" marker already makes email labels weak."""
    parsed = parsed or {}
    current = _provenance_version(parsed) >= CUSTOMER_PROVENANCE_VERSION
    if isinstance(parsed.get("_customer_raw_evidence"), list) or parsed.get("_customer_raw_evidence_equivalent"):
        return "raw" if current else "legacy"
    if parsed.get("_customer_raw_evidence_unavailable"):
        return "unavailable"
    return "normalized_only"


def _provenance_version(parsed: dict, key: str = "_customer_provenance_version") -> int:
    try:
        return int(parsed.get(key) or 0)
    except (TypeError, ValueError):
        return 0


# Characters of attachment text persisted as text_preview by every revision
# (services.operations_attachment_service.save_operations_attachment).
ATTACHMENT_PREVIEW_CHARS = 1800


def attachment_customer_candidates(parsed: dict | None) -> list[dict]:
    """Customer candidates from the intake's persisted attachments, each
    marked with whether its spelling is the document's own
    (``_document_trusted``). They join the same evidence pool as the email's
    labels, so a document naming a different customer conflicts.

    Document provenance is decided per attachment, apart from the email's:
      - saved under the current contract (customer_provenance_version): the
        persisted candidates keep the document's characters (raw_value);
      - saved by an earlier revision, whose candidates may hold normalized
        spellings with no raw_value: revalidated against the original
        source text persisted with it (text_preview, the attachment's first
        1,800 characters) only when that preview is the complete text
        (shorter than 1,800 characters). The labels re-extracted from it are
        trusted; persisted ones it does not cover stay unverified;
      - an earlier revision with a partial (full-length) preview or no
        source text: every persisted claim stays unverified, so the
        attachment needs a dispatcher confirmation or independent trusted
        evidence. Labels read from a partial preview are not used at all
        (one may be cut at the boundary).
    Unverified document labels never establish identity; they only
    constrain it (see resolve_label_identity)."""
    candidates: list[dict] = []
    for key in ("_operations_attachments", "_operations_pdf_attachments"):
        attachments = (parsed or {}).get(key)
        for attachment in attachments if isinstance(attachments, list) else []:
            if not isinstance(attachment, dict):
                continue
            for candidate in _attachment_customer_candidates(attachment):
                if candidate not in candidates:
                    candidates.append(candidate)
    return candidates


def _attachment_customer_candidates(attachment: dict) -> list[dict]:
    attachment_parsed = attachment.get("parsed_data")
    found = attachment_parsed.get("_field_candidates") if isinstance(attachment_parsed, dict) else None
    persisted = [c for c in (found if isinstance(found, list) else [])
                 if isinstance(c, dict) and c.get("field") == "Customer"]
    if _provenance_version(attachment, "customer_provenance_version") >= CUSTOMER_PROVENANCE_VERSION:
        return [{**c, "_document_trusted": True} for c in persisted]
    # text_preview is attachment_text[:ATTACHMENT_PREVIEW_CHARS]: only a
    # shorter preview is provably the complete text. A full-length one may
    # hide claims beyond it or cut a label at its end, so it proves nothing
    # about the document's identity: its persisted claims stay unverified.
    # Completeness is judged on the stored value exactly as persisted:
    # trimming first (safe_str) would turn a full-length preview ending in
    # whitespace or a newline into a "complete" shorter one.
    stored = attachment.get("text_preview")
    preview = stored if isinstance(stored, str) else ""
    revalidated = []
    if preview.strip() and len(preview) < ATTACHMENT_PREVIEW_CHARS:
        revalidated = [
            {**c, "source": "document", "_document_trusted": True}
            for c in extract_operational_fields(document_text=preview).get("candidates", [])
            if isinstance(c, dict) and c.get("field") == "Customer"
        ]
    covered = {normalized_label_key(c.get("value")) for c in revalidated}
    return [*revalidated, *({**c, "_document_trusted": False} for c in persisted
                            if normalized_label_key(c.get("value")) not in covered)]


def customer_evidence(
    parsed: dict | None, evidence: list | None = None, *, has_text: bool = False,
) -> CustomerEvidence:
    """Classify customer evidence from the shared extractor's candidates for
    the email text plus any persisted ``_field_candidates`` (classification
    strips underscore keys, so callers re-extract from the text). With
    neither email text nor candidates (legacy or structured callers) the
    parsed customer keeps the strict behaviour and counts as verified."""
    parsed = parsed or {}
    parsed_customer = customer_identity_key(parsed.get("Customer"))
    persisted = parsed.get("_field_candidates")
    provenance = evidence_provenance(parsed)
    pool = [*(evidence or []), *(persisted if isinstance(persisted, list) else []),
            *attachment_customer_candidates(parsed)]
    claims: dict[tuple, dict] = {}
    verified_names: dict[str, str] = {}
    verified_raw: list[tuple[str, str]] = []
    other_source_labels: list[tuple[str, str]] = []  # trusted document labels
    unverified_document_labels: list[tuple[str, str]] = []
    email_label_present = False
    for c in pool:
        if not (isinstance(c, dict) and c.get("field") == "Customer" and c.get("valid")):
            continue
        value = customer_identity_key(c.get("value"))
        if not value:
            continue
        source, method = safe_str(c.get("source")), safe_str(c.get("method"))
        verified = source != "quoted_history" and method in VERIFIED_CUSTOMER_METHODS
        if verified:
            verified_names.setdefault(value, safe_str(c["value"]).strip())
            label = (safe_str(c.get("raw_value") or c["value"]).strip(), safe_str(c["value"]).strip())
            if label not in verified_raw:
                verified_raw.append(label)
            if source not in _EMAIL_TEXT_SOURCES:
                # Document labels: trusted only when their attachment's
                # spelling is established (attachment_customer_candidates).
                bucket = other_source_labels if c.get("_document_trusted") else unverified_document_labels
                if label not in bucket:
                    bucket.append(label)
            if source in _EMAIL_TEXT_SOURCES:
                email_label_present = True
        claims.setdefault((value, source, method), {
            "value": value, "source": source, "method": method, "verified": verified,
        })
    if parsed_customer:
        claims.setdefault((parsed_customer, "parser", "selected_customer"), {
            "value": parsed_customer, "source": "parser", "method": "selected_customer",
            "verified": parsed_customer in verified_names,
        })
    ordered = tuple(sorted(claims.values(), key=lambda c: (c["value"], c["source"], c["method"])))

    raw_evidence = [
        (safe_str(c.get("raw_value") or c.get("value")).strip(), safe_str(c.get("value")).strip())
        for c in (parsed.get("_customer_raw_evidence") or [])
        if isinstance(c, dict) and c.get("valid") and c.get("source") != "quoted_history"
        and c.get("method") in VERIFIED_CUSTOMER_METHODS and safe_str(c.get("value")).strip()
    ] if isinstance(parsed.get("_customer_raw_evidence"), list) else []
    if raw_evidence and verified_names:
        # The ingestion-time raw spellings replace the spellings recovered
        # from the normalized email text, which may have lost characters.
        # They cover the email subject and latest body only, so labels from
        # any other source (e.g. a document) are kept beside them: a
        # document naming a different customer still conflicts.
        verified_raw = list(dict.fromkeys([*raw_evidence, *other_source_labels, *unverified_document_labels]))
    labels = tuple(verified_raw)
    raw_names = tuple(dict.fromkeys(raw for raw, _ in labels))
    document_labels = tuple(other_source_labels)
    unverified_documents = tuple(label for label in unverified_document_labels if label not in document_labels)
    email_labels = tuple(label for label in labels
                         if label not in other_source_labels and label not in unverified_document_labels)
    by_source = {"email_labels": email_labels, "document_labels": document_labels,
                 "unverified_document_labels": unverified_documents}

    if len(verified_names) > 1:
        return CustomerEvidence("conflicting", "", ordered, "", raw_names, labels, provenance, **by_source)
    if verified_names and email_label_present and not document_labels \
            and parsed.get("_customer_raw_evidence_unavailable"):
        # The email's raw label spellings could not be kept and there is no
        # document: weak. The labels still limit who a dispatcher may
        # confirm (application.work_items.email_matching.resolve_label_identity).
        value = next(iter(verified_names))
        return CustomerEvidence("weak", value, ordered, verified_labels=labels, provenance=provenance, **by_source)
    if verified_names:
        # Each source keeps its own provenance; resolve_label_identity
        # decides which labels are trustworthy identity evidence.
        value = next(iter(verified_names))
        name = (document_labels or labels)[0][1] if (document_labels or labels) else verified_names[value]
        return CustomerEvidence("verified", value, ordered, name, raw_names, labels, provenance, **by_source)
    if not has_text and not isinstance(persisted, list):
        name = safe_str(parsed.get("Customer")).strip()
        structured = ((name, name),) if name else ()
        return CustomerEvidence(
            "verified" if parsed_customer else "none", parsed_customer, ordered, name,
            (name,) if name else (), structured, "structured", email_labels=structured,
        )
    if parsed_customer:
        return CustomerEvidence("weak", parsed_customer, ordered)
    return CustomerEvidence("none", "", ordered)


# Characters normalization changes (U+00A0 and other non-ASCII whitespace;
# en/em dash; U+200B zero width space): when one is present, normalized
# labels may name a different customer-master record than the email did.
_NORMALIZATION_SENSITIVE = re.compile(r"[^\S \t\n\r\f\v]|[\u2013\u2014\u200b]")


def raw_evidence_required(raw_body: str | None) -> bool:
    """Whether customer labels in this body can be trusted only from their
    raw spellings (see _NORMALIZATION_SENSITIVE)."""
    return bool(_NORMALIZATION_SENSITIVE.search(raw_body or ""))


def record_customer_provenance(
    parsed: dict, subject: str, raw_body: str, *, segmentation_collapsed: bool = False,
) -> list[str]:
    """Record, in ``parsed``, the customer-label provenance markers of an
    email being ingested, under CUSTOMER_PROVENANCE_VERSION. The only writer
    of these markers (ingestion); return processing errors.

    Raw customer-label evidence comes from the email's original characters
    and is kept separate from the normalized classification text (raw_text
    and parsed fields are normalized; e.g. U+00A0 -> space). Classification
    strips underscore keys; only the customer-identity path reads them."""
    errors: list[str] = []
    try:
        raw_customer = raw_customer_label_evidence(subject, raw_body)
        if raw_customer is not None and not segmentation_collapsed:
            parsed["_customer_raw_evidence"] = raw_customer
    except Exception as exc:
        errors.append(f"raw customer evidence failed: {exc}")
    if "_customer_raw_evidence" not in parsed:
        if raw_evidence_required(raw_body):
            # Without the raw spellings, normalized email labels must not
            # decide customer identity (see customer_evidence).
            parsed["_customer_raw_evidence_unavailable"] = True
        else:
            # No identity-sensitive character in the body: the normalized
            # labels are the original spellings.
            parsed["_customer_raw_evidence_equivalent"] = True
    # Markers without this version are revalidated, never trusted.
    parsed["_customer_provenance_version"] = CUSTOMER_PROVENANCE_VERSION
    return errors


def raw_customer_label_evidence(subject: str, raw_body: str) -> list[dict] | None:
    """Customer-label candidates captured from the email's original
    characters (latest message only), for persistence at ingestion as
    parsed_data["_customer_raw_evidence"]. Classification never reads it
    (underscore keys are stripped); the authoritative identity path does.
    None when the raw latest message cannot be aligned."""
    from services.email_parser import latest_message_raw_text

    raw_latest = latest_message_raw_text(raw_body)
    if raw_latest is None:
        return None
    extracted = extract_operational_fields(subject=subject or "", newest_message=raw_latest)
    # value is the label as normalized text would spell it (the fallback the
    # identity rule may use when the raw spelling names no master record);
    # raw_value is the original spelling.
    return [
        {"field": "Customer", "value": _clean(normalize_label_text(c.get("raw_value") or c.get("value"))),
         "raw_value": c.get("raw_value") or c.get("value"),
         "source": c.get("source"), "method": c.get("method"), "valid": bool(c.get("valid"))}
        for c in extracted["candidates"] if c.get("field") == "Customer"
    ]


def email_customer_evidence(parsed: dict | None, subject: str = "", body: str = "") -> CustomerEvidence:
    """customer_evidence() using the shared extractor on the email text."""
    extracted = extract_operational_fields(
        subject=subject, newest_message=extract_latest_email_body(body, include_signature=False),
    )
    return customer_evidence(parsed, extracted["candidates"], has_text=bool(subject or body))


def resolve_load_match(
    tokens: dict,
    parsed: dict | None = None,
    subject: str = "",
    body: str = "",
    *,
    conn=None,
    confirmed_customer: str | None = None,
) -> LoadMatch:
    """Resolve exact operational identifiers in customer scope.

    Retrieve all matching rows before deciding uniqueness. List-display
    limits, row recency, and weak similarity cannot break a tie.
    """
    parsed = parsed or {}
    extracted = extract_operational_fields(subject=subject, newest_message=extract_latest_email_body(body, include_signature=False))
    evidence = [*extracted["candidates"], *(parsed.get("_field_candidates") or [])]
    identifiers = {}
    for column, (field, _) in _IDENTIFIERS.items():
        values = {
            _normalized(value) for value in (tokens.get(column), parsed.get(field))
            if _normalized(value)
        }
        # Check every validated booking label before using the selected value.
        # Container lists and reference provenance remain in the parser output.
        if column == "booking_number":
            values.update(
                _normalized(candidate["value"]) for candidate in evidence
                if isinstance(candidate, dict) and candidate.get("field") == field
                and candidate.get("valid") and candidate.get("source") != "quoted_history"
                and _normalized(candidate.get("value"))
            )
        if len(values) > 1:
            return LoadMatch("conflicting_identifiers")
        if values:
            identifiers[column] = next(iter(values))

    load_id = _extract_load_id_hint(f"{subject} {body}")
    if not identifiers and not load_id:
        return LoadMatch("insufficient_evidence")

    predicates = [f"upper(btrim({column})) = :{column}" for column in identifiers]
    params = dict(identifiers)
    if load_id:
        predicates.append("(cast(id as text) = :load_id or upper(btrim(load_id)) = :load_id)")
        params["load_id"] = load_id
    sql = (
        "select id, load_id, booking_number, container_number, reference_number, customer, "
        "status, driver_name, pickup_appointment, delivery_appointment, vessel_name "
        f"from loads where {' or '.join(predicates)} order by id"
    )
    try:
        if conn is None:
            rows = read_df(sql, params).to_dict("records")
        else:
            rows = conn.execute(text(sql), params).mappings().all()
    except Exception:
        return LoadMatch("lookup_unavailable")

    if confirmed_customer is not None:
        status, customer = "verified", customer_identity_key(confirmed_customer)
    else:
        found = customer_evidence(parsed, extracted["candidates"], has_text=bool(subject or body))
        status, customer = found.status, found.customer
    if status == "conflicting":
        # Contradictory explicit customer labels: surface candidates for
        # review only - no routing, never a mutation.
        return LoadMatch("conflicting_customer", tuple(_candidates(rows, identifiers, load_id)))
    if not customer:
        return LoadMatch("unresolved_customer")
    if not rows:
        return LoadMatch("no_match")
    verified = status == "verified"

    if not verified:
        # Weak sender-derived customer: it can neither scope nor contradict.
        # Surface exact-identifier candidates for review; never choose
        # between loads, never authorize a mutation.
        candidates = _candidates(rows, identifiers, load_id)
        if not candidates:
            return LoadMatch("conflicting_identifiers")
        if len(candidates) > 1:
            return LoadMatch("ambiguous", tuple(candidates))
        return LoadMatch("unverified_customer", tuple(candidates), corroborated=len(identifiers) >= 2)

    scoped = [row for row in rows if customer_identity_key(row.get("customer")) == customer]
    if not scoped:
        if any(not customer_identity_key(row.get("customer")) for row in rows):
            return LoadMatch("unresolved_customer")
        return LoadMatch("customer_mismatch")

    candidates = _candidates(scoped, identifiers, load_id)
    if not candidates:
        return LoadMatch("conflicting_identifiers")
    return LoadMatch("unique_match" if len(candidates) == 1 else "ambiguous", tuple(candidates))


def _candidates(rows, identifiers: dict, load_id: str) -> list[dict]:
    """Rows that match every supplied exact identifier (and load-ID hint)."""
    candidates = []
    for row in rows:
        matches = [
            (field, score) for column, (field, score) in _IDENTIFIERS.items()
            if column in identifiers and _normalized(row.get(column)) == identifiers[column]
        ]
        if len(matches) != len(identifiers):
            continue
        if load_id:
            if load_id not in {str(row["id"]), _normalized(row.get("load_id"))}:
                continue
            matches.append(("Load ID", 95))
        candidates.append({
            "Load ID": int(row["id"]),
            "External Load ID": safe_str(row.get("load_id")),
            "Booking Number": safe_str(row.get("booking_number")),
            "Container Number": safe_str(row.get("container_number")),
            "Reference Number": safe_str(row.get("reference_number")),
            "Customer": safe_str(row.get("customer")),
            "Status": safe_str(row.get("status")),
            "Driver": safe_str(row.get("driver_name")),
            "Pickup Appointment": safe_str(row.get("pickup_appointment")),
            "Delivery Appointment": safe_str(row.get("delivery_appointment")),
            "Vessel": safe_str(row.get("vessel_name")),
            "Match Score": max(score for _, score in matches),
            "Match Reason": ", ".join(field for field, _ in matches),
        })
    return candidates


def find_load_match_candidates(
    tokens: dict, parsed: dict | None = None, subject: str = "", body: str = "", limit: int = 5,
) -> list[dict]:
    return list(resolve_load_match(tokens, parsed, subject, body).candidates[:limit])


def find_matching_load(
    tokens: dict, parsed: dict | None = None, subject: str = "", body: str = "",
) -> tuple[int | None, int]:
    result = resolve_load_match(tokens, parsed, subject, body)
    return result.load_id, result.confidence


def _clean_ai_context_value(value: Any) -> str:
    value_str = safe_str(value)
    if value_str.lower() in {"nan", "nat"}:
        return ""
    return value_str


def _load_context_select_columns() -> list[str]:
    columns = existing_load_columns()
    return [column for column in AI_LOAD_CONTEXT_COLUMNS if column in columns]


def _load_row_to_ai_context(row: dict) -> dict:
    context = {}

    for key, label in AI_LOAD_CONTEXT_LABELS.items():
        if key in row:
            value = _clean_ai_context_value(row.get(key))
            if value:
                context[label] = value

    return context


def _load_document_context(load_id) -> dict:
    load_id = int_or_none(load_id)
    if load_id is None:
        return {}

    try:
        docs_df = read_df(
            """
            select document_type, filename, created_at
            from documents
            where load_id = :load_id
            order by created_at desc
            limit 12
            """,
            {"load_id": load_id},
        )
    except Exception:
        return {}

    if docs_df.empty:
        return {
            "Document Count": "0",
            "POD Available": "No document found",
        }

    doc_types = [
        _clean_ai_context_value(value)
        for value in docs_df.get("document_type", pd.Series(dtype=str)).tolist()
    ]

    doc_names = [
        _clean_ai_context_value(value)
        for value in docs_df.get("filename", pd.Series(dtype=str)).tolist()
    ]

    haystack = " ".join(doc_types + doc_names).lower()

    pod_available = (
        "Yes"
        if ("pod" in haystack or "proof" in haystack or "delivery" in haystack)
        else "No document found"
    )

    return {
        "Document Count": str(len(docs_df)),
        "Document Types": ", ".join([value for value in doc_types if value][:6]),
        "POD Available": pod_available,
    }


def fetch_ai_load_context(load_id) -> dict:
    load_id = int_or_none(load_id)
    if load_id is None:
        return {}

    try:
        columns = _load_context_select_columns()

        if not columns:
            return {}

        load_df = read_df(
            f"""
            select {", ".join(columns)}
            from loads
            where id = :load_id
            limit 1
            """,
            {"load_id": load_id},
        )
    except Exception:
        return {}

    if load_df.empty:
        return {}

    context = _load_row_to_ai_context(load_df.iloc[0].to_dict())
    context.update(_load_document_context(load_id))

    return context


def _candidate_summary_from_context(context: dict) -> dict:
    keep = [
        "Load ID",
        "External Load ID",
        "Booking Number",
        "Reference Number",
        "Container Number",
        "Customer",
        "Status",
        "Pickup / Port",
        "Delivery / Warehouse",
        "Delivery Need Date",
        "LFD",
        "ETA",
        "Current Location",
        "Pickup Appointment",
        "Delivery Appointment",
        "POD Available",
    ]

    return {key: context.get(key, "") for key in keep if context.get(key)}


def find_ai_load_candidates(
    tokens: dict,
    parsed: dict,
    matched_load_id=None,
    limit: int = 5,
) -> list[dict]:
    candidate_ids: list[int] = []

    matched_load_id = int_or_none(matched_load_id)
    if matched_load_id is not None:
        candidate_ids.append(matched_load_id)

    columns = existing_load_columns()

    conditions: list[str] = []
    params: dict[str, Any] = {"limit": int(limit)}

    booking = safe_str(tokens.get("booking_number") or parsed.get("Booking Number", ""))
    container = safe_str(tokens.get("container_number") or parsed.get("Container Number", ""))
    reference = safe_str(tokens.get("reference_number") or parsed.get("Reference Number", ""))
    customer = safe_str(parsed.get("Customer", ""))

    if booking and "booking_number" in columns:
        conditions.append("lower(coalesce(booking_number, '')) like lower(:booking_like)")
        params["booking_like"] = f"%{booking}%"

    if container and "container_number" in columns:
        conditions.append("lower(coalesce(container_number, '')) like lower(:container_like)")
        params["container_like"] = f"%{container}%"

    if reference and "reference_number" in columns:
        conditions.append("lower(coalesce(reference_number, '')) like lower(:reference_like)")
        params["reference_like"] = f"%{reference}%"

    if customer and len(customer) >= 4 and "customer" in columns:
        conditions.append("lower(coalesce(customer, '')) like lower(:customer_like)")
        params["customer_like"] = f"%{customer}%"

    if conditions:
        order_clause = "updated_at desc nulls last" if "updated_at" in columns else "id desc"

        try:
            ids_df = read_df(
                f"""
                select id
                from loads
                where {" or ".join(conditions)}
                order by {order_clause}
                limit :limit
                """,
                params,
            )

            for value in ids_df.get("id", pd.Series(dtype=int)).tolist():
                value_id = int_or_none(value)
                if value_id is not None:
                    candidate_ids.append(value_id)

        except Exception:
            pass

    candidates: list[dict] = []
    seen: set[int] = set()

    for load_id in candidate_ids:
        if load_id in seen:
            continue

        seen.add(load_id)

        context = fetch_ai_load_context(load_id)

        if context:
            candidates.append(_candidate_summary_from_context(context))

        if len(candidates) >= limit:
            break

    return candidates


def build_ai_load_context(classification: dict, parsed: dict) -> tuple[dict, list[dict]]:
    matched_load_id = classification.get("matched_load_id")
    tokens = classification.get("tokens") or {}

    load_context = fetch_ai_load_context(matched_load_id) if matched_load_id is not None else {}

    load_candidates = find_ai_load_candidates(
        tokens,
        parsed,
        matched_load_id=matched_load_id,
    )

    return load_context, load_candidates


def valid_ai_suggested_load_id(ai_suggestion: dict, load_candidates: list[dict]) -> int | None:
    if not ai_suggestion or not ai_suggestion.get("success"):
        return None

    suggested = safe_str(ai_suggestion.get("suggested_load_id", ""))

    if not suggested:
        return None

    valid_ids = {
        safe_str(candidate.get("Load ID", ""))
        for candidate in load_candidates
        if safe_str(candidate.get("Load ID", ""))
    }

    if suggested not in valid_ids:
        return None

    try:
        return int(suggested)
    except Exception:
        return None