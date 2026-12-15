"""EI-EVAL-01B evaluation conditions over the same labelled messages.

- offline:     EI-EVAL-01A semantics; every lookup blocked.
- controlled:  offline, but the classification-stage load matcher returns the
               message's correct load (or no match). Only that one call is
               replaced, as in the PR #32 review probe; the later
               customer-authority step still runs offline.
- database:    the real pipeline, unmodified, against an acknowledged
               disposable PostgreSQL database seeded per message and scenario
               (see context.py), read-only while the pipeline runs.

The pipeline is never modified. ``predict_with_context`` observes the
classification-stage ``resolve_load_match`` call (and, in the controlled
condition only, substitutes its result) and records what the pipeline
decided afterwards.
"""
from __future__ import annotations

from unittest import mock

from evaluation.inbox_eval.adapter import map_prediction, run_pipeline
from evaluation.inbox_eval.context import (
    SCENARIOS,
    Context,
    background_rows,
    expected_load_id,
    scenario_rows,
)
from evaluation.inbox_eval.dataset import Dataset, Taxonomy
from evaluation.inbox_eval.offline import database_only, offline


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def predict_with_context(item: dict, taxonomy: Taxonomy, *, match_override=None) -> dict:
    """``adapter.predict`` plus what happened at the load-matching and
    customer-authority steps. ``match_override(tokens, parsed, subject, body)``
    replaces only the classification-stage match (controlled condition)."""
    from services import load_matching_service as lms
    from services import operations_inbox_service as ops

    observed: list[dict] = []
    real = ops.resolve_load_match

    def observe(tokens, parsed=None, subject="", body="", **kwargs):
        result = (match_override(tokens, parsed, subject, body) if match_override
                  else real(tokens, parsed, subject, body, **kwargs))
        if not observed:
            # The customer evidence resolve_load_match itself computes when no
            # customer is confirmed (same call, same inputs).
            extracted = lms.extract_operational_fields(
                subject=subject, newest_message=lms.extract_latest_email_body(body, include_signature=False))
            evidence = lms.customer_evidence(parsed or {}, extracted["candidates"], has_text=bool(subject or body))
            observed.append({
                "outcome": result.outcome,
                "routing_load_id": _int(result.routing_load_id),
                "candidate_load_ids": [_int(c.get("Load ID")) for c in result.candidates],
                "customer_status": evidence.status,
                "customer_key": evidence.customer or "",
            })
        return result

    routing: list[tuple] = []
    real_routing = ops._email_load_routing

    def observe_routing(*args, **kwargs):
        result = real_routing(*args, **kwargs)
        routing.append(result)
        return result

    with mock.patch.object(ops, "resolve_load_match", observe), \
            mock.patch.object(ops, "_email_load_routing", observe_routing):
        records = run_pipeline(item)
    prediction = map_prediction(records, taxonomy)
    first = records[0]
    parsed = first.get("parsed") or {}
    errors = prediction["pipeline"]["processing_errors"]
    prediction["context"] = {
        "classification_match": observed[0] if observed else {
            "outcome": "not_called", "routing_load_id": None, "candidate_load_ids": [],
            "customer_status": "", "customer_key": ""},
        # The load the work item ends up linked to (for dispatcher review).
        "final_load_id": _int((first.get("classification") or {}).get("matched_load_id")),
        # _email_load_routing's (state, basis): "authorized" means the command
        # guard would accept a mutation now; "needs_confirmation" keeps the
        # link but requires a dispatcher's customer confirmation first.
        "routing_state": str(routing[0][1] or "") if routing else "not_called",
        "routing_basis": str(routing[0][2] or "") if routing else "",
        "customer_identity_review": str(parsed.get("_customer_identity_review") or ""),
        "read_only_rejections": sum(1 for e in errors if "read-only transaction" in str(e)),
    }
    return prediction


def _row(item: dict, prediction: dict, expected: int | None, customer: str | None) -> dict:
    return {"id": item["id"], "tags": item.get("tags", []), "gold": item["labels"],
            "expected_load_id": expected, "expected_customer": customer, "predicted": prediction}


def run_offline(dataset: Dataset, taxonomy: Taxonomy, context: Context) -> tuple[list, dict]:
    attempts: dict = {}
    rows = []
    with offline(attempts):
        for item in dataset.items:
            rows.append(_row(item, predict_with_context(item, taxonomy),
                             expected_load_id(context, item["id"], "unique"), context.message(item["id"])["customer"]))
    return rows, attempts


def run_controlled(dataset: Dataset, taxonomy: Taxonomy, context: Context) -> tuple[list, dict]:
    from services.load_matching_service import LoadMatch

    attempts: dict = {}
    rows = []
    with offline(attempts):
        for item in dataset.items:
            expected = expected_load_id(context, item["id"], "unique")

            def oracle(*_args, _expected=expected, _item=item):
                if _expected is None:
                    return LoadMatch("no_match")
                message = context.message(_item["id"])
                load = message["loads"][message["expected_load"]]
                return LoadMatch("unique_match", ({
                    "Load ID": _expected, "Match Score": 100, "Booking Number": load["booking_number"],
                    "Container Number": load.get("container_number") or "", "Customer": message["customer"]},))

            rows.append(_row(item, predict_with_context(item, taxonomy, match_override=oracle),
                             expected, context.message(item["id"])["customer"]))
    return rows, attempts


# --- database condition --------------------------------------------------------

# Tables the migrations themselves populate (append-only migration bookkeeping
# and ACL rollback evidence). The evaluator never writes to them.
MIGRATION_OWNED_TABLES = ("customer_acl_rollback_entries", "customer_acl_rollback_executions", "schema_migrations")


class ForeignDataError(RuntimeError):
    """The disposable database holds records the evaluator did not create."""

    def __init__(self, foreign: dict):
        self.foreign = foreign
        listed = ", ".join(f"{name} ({count})" for name, count in foreign.items())
        super().__init__(f"the database holds records the evaluator did not create: {listed}; "
                         "nothing was written. Use a fresh disposable database.")


def evaluator_load_keys(context: Context) -> tuple[list[int], list[str]]:
    """(id, booking_number) of every load the evaluator can seed."""
    rows = list(background_rows(context))
    for item_id in context.data["messages"]:
        for scenario in SCENARIOS:
            rows += scenario_rows(context, item_id, scenario)
    keys = sorted({(row["id"], row["booking_number"]) for row in rows})
    return [k[0] for k in keys], [k[1] for k in keys]


_EVALUATOR_LOAD = ("load_id = 'CT-' || id::text and (id, booking_number) in "
                   "(select * from unnest(cast(:ids as bigint[]), cast(:bookings as text[])))")


def foreign_data(conn, context: Context, database_name: str) -> dict:
    """Records in the database that the evaluator did not create (read-only).
    Every public table must be empty, except migration-owned tables, seed
    customers and evaluator-signature loads; and the database must carry no
    default_transaction_read_only setting of its own."""
    from sqlalchemy import text

    ids, bookings = evaluator_load_keys(context)
    foreign = {}
    for table in [row[0] for row in conn.execute(text(_FINGERPRINT_TABLES))]:
        if table in MIGRATION_OWNED_TABLES:
            continue
        if table == "customers":
            count = conn.execute(text("select count(*) from customers where not (company_name = any(:names))"),
                                 {"names": list(context.data["customers"])}).scalar()
        elif table == "loads":
            count = conn.execute(text(f"select count(*) from loads where not ({_EVALUATOR_LOAD})"),
                                 {"ids": ids, "bookings": bookings}).scalar()
        else:
            count = conn.execute(text(f'select count(*) from public."{table}"')).scalar()
        if count:
            foreign[table] = count
    setting = conn.execute(text(
        "select count(*) from pg_db_role_setting s join pg_database d on d.oid = s.setdatabase "
        "where d.datname = :db and s.setrole = 0 and array_to_string(s.setconfig, ',') like :pattern"),
        {"db": database_name, "pattern": "%default_transaction_read_only%"}).scalar()
    if setting:
        foreign["database setting default_transaction_read_only"] = setting
    return foreign


def _delete_evaluator_rows(conn, context: Context) -> None:
    from sqlalchemy import text

    ids, bookings = evaluator_load_keys(context)
    conn.execute(text(f"delete from loads where {_EVALUATOR_LOAD}"), {"ids": ids, "bookings": bookings})

_FINGERPRINT_TABLES = """
    select table_name from information_schema.tables
    where table_schema = 'public' and table_type = 'BASE TABLE' order by table_name
"""


def _fingerprint(conn) -> dict:
    """Row count and content hash of every public table, in one query."""
    from sqlalchemy import text

    tables = [row[0] for row in conn.execute(text(_FINGERPRINT_TABLES))]
    parts = [
        f"select '{t}' as t, count(*) as n, md5(coalesce(string_agg(x::text, '|' order by x::text), '')) as h "
        f"from public.\"{t}\" x"
        for t in tables
    ]
    return {row.t: (row.n, row.h) for row in conn.execute(text(" union all ".join(parts)))}


def _insert_loads(conn, rows: list[dict]) -> None:
    from sqlalchemy import text

    for row in rows:
        conn.execute(text(
            "insert into loads (id, load_id, booking_number, container_number, reference_number, customer, status) "
            "values (:id, :load_id, :booking_number, :container_number, :reference_number, :customer, 'Dispatched')"),
            {**row, "load_id": f"CT-{row['id']}"})


def run_database(dataset: Dataset, taxonomy: Taxonomy, context: Context, url: str,
                 scenarios=SCENARIOS) -> tuple[dict, dict]:
    """Run every message in every scenario against the disposable database.

    ``url`` must pass the certification harness's scratch-database gate.
    Before anything is written (migrations included), the database must hold
    no record the evaluator did not create; otherwise ForeignDataError is
    raised and nothing is written. The evaluator then writes and deletes only
    its own rows (seed customers and evaluator-signature loads), never
    truncates, keeps the database read-only while the pipeline runs, and
    fingerprints every public table before and after each message."""
    from sqlalchemy import create_engine, event, text
    from sqlalchemy.engine import make_url
    from sqlalchemy.pool import NullPool

    from tests.integration.operations_inbox.harness import (
        require_scratch_database_url,
        reset_scratch_schema,
        scratch_database,
    )

    url = require_scratch_database_url(url)
    database_name = make_url(url).database
    customers = list(context.data["customers"])
    admin = create_engine(url, poolclass=NullPool, future=True)

    @event.listens_for(admin, "connect")
    def _read_write(dbapi_connection, _record):  # seeding and cleanup only
        cursor = dbapi_connection.cursor()
        cursor.execute("set session characteristics as transaction read write")
        cursor.close()
        dbapi_connection.commit()  # end the implicit transaction begun read-only

    # Ownership check before any write, then again after the migrations.
    with admin.connect() as conn:
        foreign = foreign_data(conn, context, database_name)
    if foreign:
        admin.dispose()
        raise ForeignDataError(foreign)
    reset_scratch_schema(url)
    with admin.connect() as conn:
        foreign = foreign_data(conn, context, database_name)
    if foreign:
        admin.dispose()
        raise ForeignDataError(foreign)

    audit = {"messages_checked": 0, "mutations_detected": 0, "read_only_rejections": 0}
    results: dict = {}
    attempts_by_scenario: dict = {}
    try:
        with admin.begin() as conn:
            _delete_evaluator_rows(conn, context)
            conn.execute(text("delete from customers where company_name = any(:names)"), {"names": customers})
            for name in customers:
                conn.execute(text("insert into customers (company_name) values (:n)"), {"n": name})
            conn.execute(text(f'alter database "{database_name}" set default_transaction_read_only = on'))
            server_major = int(conn.execute(text("show server_version_num")).scalar()) // 10000
        for scenario in scenarios:
            rows, attempts = [], {}
            for item in dataset.items:
                with admin.begin() as conn:
                    _delete_evaluator_rows(conn, context)
                    _insert_loads(conn, background_rows(context) + scenario_rows(context, item["id"], scenario))
                with admin.connect() as conn:
                    before = _fingerprint(conn)
                with scratch_database(url), database_only(attempts, url):
                    prediction = predict_with_context(item, taxonomy)
                with admin.connect() as conn:
                    after = _fingerprint(conn)
                audit["messages_checked"] += 1
                if before != after:
                    audit["mutations_detected"] += 1
                audit["read_only_rejections"] += prediction["context"]["read_only_rejections"]
                rows.append(_row(item, prediction, expected_load_id(context, item["id"], scenario),
                                 context.message(item["id"])["customer"]))
            results[scenario] = rows
            attempts_by_scenario[scenario] = dict(sorted(attempts.items()))
    finally:
        with admin.begin() as conn:
            conn.execute(text(f'alter database "{database_name}" reset default_transaction_read_only'))
            _delete_evaluator_rows(conn, context)
            conn.execute(text("delete from customers where company_name = any(:names)"), {"names": customers})
        ids, bookings = evaluator_load_keys(context)
        with admin.connect() as conn:
            audit["cleanup"] = {
                "seeded_loads_remaining": conn.execute(text(f"select count(*) from loads where {_EVALUATOR_LOAD}"),
                                                       {"ids": ids, "bookings": bookings}).scalar(),
                "seeded_customers_remaining": conn.execute(
                    text("select count(*) from customers where company_name = any(:names)"),
                    {"names": customers}).scalar(),
                "read_only_default_remaining": conn.execute(text(
                    "select count(*) from pg_db_role_setting s join pg_database d on d.oid = s.setdatabase "
                    "where d.datname = :db and s.setrole = 0 "
                    "and array_to_string(s.setconfig, ',') like :pattern"),
                    {"db": database_name, "pattern": "%default_transaction_read_only%"}).scalar(),
            }
        admin.dispose()
    audit["cleanup"]["verified"] = not any(audit["cleanup"].values())
    audit["blocked_access_attempts"] = attempts_by_scenario
    audit["postgresql_major"] = server_major  # environment metadata, not a result
    return results, audit
