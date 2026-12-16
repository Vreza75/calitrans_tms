"""Run labelled messages through the current Operations Inbox pipeline.

Uses the same per-message entry point as the scheduled worker
(services.operations_inbox_service._prepare_operations_email_records) with no
attachments and inside the offline guard. No rule is changed or bypassed: the
prediction is exactly what the pipeline computes for the message.
"""
from __future__ import annotations

from evaluation.inbox_eval.dataset import Taxonomy

RECEIVED_AT = "2026-12-15T09:00:00-06:00"
LANGUAGE_MAP = {"English": "en", "Spanish": "es", "Bilingual": "mixed"}
ENTRYPOINT = "services.operations_inbox_service._prepare_operations_email_records"


def message_for(item: dict) -> dict:
    return {
        "id": item["id"],
        "message_id": f"<{item['id']}@eval.synthetic.example>",
        "subject": item["subject"],
        "from": item["sender"],
        "body": item["body"],
        "received_at": RECEIVED_AT,
        "direction": item.get("direction", "inbound"),
        "mailbox": item.get("mailbox", ""),
        "attachments": [],
    }


def predict(item: dict, taxonomy: Taxonomy) -> dict:
    """The pipeline's outputs for one labelled item, mapped to taxonomy v1."""
    return map_prediction(run_pipeline(item), taxonomy)


def run_pipeline(item: dict) -> list[dict]:
    """The pipeline's prepared records for one labelled item (no attachments)."""
    from services import operations_inbox_service as ops

    return ops._prepare_operations_email_records(message_for(item), pre_saved_attachments=[])


def map_prediction(records: list[dict], taxonomy: Taxonomy) -> dict:
    """Map the first prepared record to taxonomy v1 (EI-EVAL-01A semantics)."""
    from services import operations_inbox_service as ops

    first = records[0]
    classification = first.get("classification") or {}
    triage = first.get("triage") or {}
    request_type = str(classification.get("request_type") or triage.get("request_type") or "")
    lane = str(triage.get("department_lane") or "")
    row = {
        "source_subject": first.get("subject", ""),
        "raw_text": first.get("latest_body", ""),
        "action_required": classification.get("action_required", "") or "",
        "request_type_clean": request_type,
    }
    priority = ops.operations_priority_label_for_row(row)
    language = ops.detect_customer_language(first.get("subject", ""), first.get("latest_body", ""))
    department = taxonomy.pipeline_department_map.get(lane, f"unmapped:{lane or 'none'}")
    return {
        "intent": taxonomy.pipeline_type_to_intent.get(request_type, f"unmapped:{request_type or 'none'}"),
        "department": department,
        "critical": priority == "Critical",
        "escalate": False,  # no escalation signal exists in the current pipeline
        "needs_review": department == "Human Review",
        "language": LANGUAGE_MAP.get(language, f"unmapped:{language}"),
        "secondary_intents": [],  # the current pipeline assigns one request type per record
        "pipeline": {
            "request_type": request_type,
            "department_lane": lane,
            "work_level": str(triage.get("work_level") or ""),
            "work_queue": str(triage.get("work_queue") or ""),
            "priority_label": priority,
            "detected_language": language,
            "confidence_score": classification.get("confidence_score"),
            "records": len(records),
            "processing_errors": list(first.get("processing_errors") or []),
        },
    }
