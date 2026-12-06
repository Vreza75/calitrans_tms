-- Approval is deliberately absent until a separate business/regulatory decision.
-- The singleton also represents an explicitly approved empty requirements set.
create table if not exists compliance_requirement_configuration (
    singleton boolean primary key default true check (singleton),
    approved boolean not null default false
);
insert into compliance_requirement_configuration (singleton, approved)
values (true, false) on conflict (singleton) do nothing;

-- Any change to the requirements invalidates the previous approval.
create or replace function invalidate_compliance_requirement_approval()
returns trigger language plpgsql as $$
begin
    update compliance_requirement_configuration set approved = false where singleton;
    return null;
end;
$$;
drop trigger if exists trg_invalidate_compliance_requirement_approval on compliance_item_types;
create trigger trg_invalidate_compliance_requirement_approval
after insert or delete or update of is_mandatory_for_dispatch on compliance_item_types
for each statement execute function invalidate_compliance_requirement_approval();
