-- Install with the slot-aware writers while intake approvals are quiesced.
-- The migration runner applies this file in one transaction.
do $$
begin
    if not exists (
        select 1 from pg_index i join pg_class c on c.oid = i.indexrelid
        where i.indrelid = 'loads'::regclass and c.relname = 'ux_loads_source_intake_id'
          and i.indisunique and i.indisvalid and i.indnkeyatts = 1
          and pg_get_indexdef(i.indexrelid, 1, true) = 'source_intake_id'
          and pg_get_expr(i.indpred, i.indrelid) = '(source_intake_id IS NOT NULL)'
    ) or not exists (
        select 1 from pg_index i join pg_class c on c.oid = i.indexrelid
        where i.indrelid = 'loads'::regclass and c.relname = 'idx_loads_parent_booking_container_sequence'
          and i.indisunique and i.indisvalid and i.indnkeyatts = 2
          and pg_get_expr(i.indpred, i.indrelid) = '(parent_booking_key IS NOT NULL)'
          and pg_get_indexdef(i.indexrelid, 1, true) = 'parent_booking_key'
          and pg_get_indexdef(i.indexrelid, 2, true) = 'container_sequence'
    ) or not exists (
        select 1 from pg_constraint c join pg_attribute a
          on a.attrelid = c.conrelid and a.attname = 'source_intake_id'
        where c.conrelid = 'loads'::regclass and c.contype = 'f'
          and c.confrelid = 'order_intake'::regclass and c.convalidated
          and c.conkey = array[a.attnum] and c.confdeltype = 'n'
    ) then
        raise exception 'Unexpected intake or booking-group uniqueness. Check prerequisite migrations.';
    end if;
end $$;

alter table loads add column source_movement_slot integer;
alter table loads add constraint loads_source_movement_identity_valid check (
    source_movement_slot is null or (
        source_intake_id is not null
        and source_movement_slot between 1 and 10
        and parent_booking_key is not null and btrim(parent_booking_key) <> ''
        and container_sequence is not null and container_total is not null
        and source_movement_slot <= container_total
    )
);

drop index ux_loads_source_intake_id;
create unique index ux_loads_source_intake_id on loads (source_intake_id)
    where source_intake_id is not null and source_movement_slot is null;
create unique index ux_loads_source_intake_movement on loads (source_intake_id, source_movement_slot)
    where source_intake_id is not null and source_movement_slot is not null;

create function guard_load_source_movement_identity() returns trigger language plpgsql as $$
begin
    if tg_op = 'UPDATE' then
        if new.source_movement_slot is distinct from old.source_movement_slot
           or (old.source_movement_slot is not null and (
               new.source_intake_id is distinct from old.source_intake_id
               or new.parent_booking_key is distinct from old.parent_booking_key
               or new.container_sequence is distinct from old.container_sequence
               or new.container_total is distinct from old.container_total
           )) then
            raise exception 'Approved movement identity is immutable' using errcode = '23514';
        end if;
        if new.source_intake_id is not distinct from old.source_intake_id then
            return new;
        end if;
    end if;

    if new.source_intake_id is not null then
        perform id from order_intake where id = new.source_intake_id for update;
        if exists (
            select 1 from loads where source_intake_id = new.source_intake_id
            and (
                (source_movement_slot is null) <> (new.source_movement_slot is null)
                or (source_movement_slot is not null and parent_booking_key is distinct from new.parent_booking_key)
            )
        ) then
            raise exception 'Intake already has another load creation mode or booking group' using errcode = '23514', constraint = 'loads_source_creation_mode';
        end if;
    end if;
    return new;
end;
$$;

create trigger trg_loads_source_movement_identity
before insert or update of source_intake_id, source_movement_slot, parent_booking_key, container_sequence, container_total
on loads for each row execute function guard_load_source_movement_identity();
