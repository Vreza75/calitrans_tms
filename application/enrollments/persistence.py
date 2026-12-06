"""Shared transaction-scoped numbering and legacy roster projection."""
from sqlalchemy import text


def lock_driver_number_allocation(conn) -> None:
    # Must be acquired before driver/enrollment row locks on all numbering paths.
    conn.execute(text("select pg_advisory_xact_lock(1042711444, 10)"))


def sync_roster_projection(conn, driver_id: int) -> None:
    """Reflect only an active enrollment's current truck in the legacy roster."""
    conn.execute(text("""
        update drivers d set
          status = case when e.status = 'Active' and e.availability = 'Active'
                              and nullif(btrim(v.truck_number), '') is not null
                        then 'Active'
                        when e.status = 'Ended' then 'Historical' else 'Inactive' end,
          truck_number = case when e.status = 'Active' then v.truck_number else null end
        from driver_enrollments e
        left join driver_vehicle_history v on v.enrollment_id = e.id
          and v.ended_at is null and not v.ended_at_unknown
        where d.id = :driver_id and e.id = (
          select e2.id from driver_enrollments e2 where e2.driver_id = d.id
          order by (e2.status = 'Active') desc, e2.id desc limit 1
        )
    """), {"driver_id": driver_id})
