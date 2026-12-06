"""Non-sensitive, transactional owner-operator cache invalidations."""
from uuid import uuid4

from sqlalchemy import text
from realtime.events import publish_event


def emit_change(conn, event_type: str, aggregate_type: str, aggregate_id: int | str, **metadata) -> None:
    if event_type == "driver.eligibility_changed":
        # Do not acquire eligibility's earlier locks after a mutation already
        # holds a vehicle/item/type lock. This snapshot uses the same evaluator
        # without locks; the event is an invalidation, not an authorization.
        from application.compliance.queries import _evaluate_dispatch_eligibility
        ids = ([int(metadata["driver_id"])] if "driver_id" in metadata else
               list(conn.execute(text("select id from drivers order by id")).scalars()))
        for driver_id in ids:
            eligible = _evaluate_dispatch_eligibility(driver_id, conn=conn, lock=False).eligible
            publish_event(conn=conn, event_type=event_type, aggregate_type="driver", aggregate_id=str(driver_id),
                          idempotency_key=str(uuid4()), metadata={"driver_id": driver_id, "eligible": eligible})
        return
    publish_event(conn=conn, event_type=event_type, aggregate_type=aggregate_type,
                  aggregate_id=str(aggregate_id), idempotency_key=str(uuid4()), metadata=metadata)
