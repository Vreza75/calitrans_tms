"""Non-sensitive, transactional owner-operator cache invalidations."""
from uuid import uuid4

from realtime.events import publish_event


def emit_change(conn, event_type: str, aggregate_type: str, aggregate_id: int | str, **metadata) -> None:
    publish_event(conn=conn, event_type=event_type, aggregate_type=aggregate_type,
                  aggregate_id=str(aggregate_id), idempotency_key=str(uuid4()), metadata=metadata)
