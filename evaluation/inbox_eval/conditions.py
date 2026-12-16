"""EI-EVAL-01B evaluation conditions over the same labelled messages.

- offline:     EI-EVAL-01A semantics; every lookup blocked.
- controlled:  offline, but the classification-stage load matcher returns the
               message's correct load (or no match). Only that one call is
               replaced, as in the PR #32 review probe; the later
               customer-authority step still runs offline.
- database:    the real pipeline, unmodified, against a fresh disposable
               database provisioned and torn down by the certified runner
               (see database_target.py), seeded per message and scenario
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
from evaluation.inbox_eval.database_target import RUNNER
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
    """Run every message in every scenario in a fresh, runner-provisioned database.

    The evaluator does not create, drop or clean up databases: the certified
    runner owns provisioning, isolation and teardown (database_target.py).
    Before any connection the target must pass database_target's checks,
    including the runner's run-scoped authorization for exactly this
    database; before any write (migrations included) it must carry the
    runner's label and be fresh. Otherwise EvaluationTargetError is raised
    and nothing is written. The run then migrates, seeds per
    message (every row in a fresh database is the evaluator's), keeps the
    database read-only while the pipeline runs, fingerprints every public
    table before and after each message, and resets its read-only setting.
    The seeded data is left for the runner's teardown; a second run in the
    same database is refused as not fresh."""
    from sqlalchemy import create_engine, event, text
    from sqlalchemy.pool import NullPool

    from evaluation.inbox_eval.database_target import (require_authorized_fresh_target, require_current_database,
                                                       validated_target)
    from tests.integration.operations_inbox.harness import reset_scratch_schema, scratch_database

    target, authorization = validated_target(url)  # before any connection
    database_name = target.database
    target_url = target.render_as_string(hide_password=False)
    admin = create_engine(target, poolclass=NullPool, future=True)
    try:
        with admin.connect() as conn:  # read-only checks, before any write
            require_authorized_fresh_target(conn, database_name, authorization)
    except Exception:
        admin.dispose()
        raise
    reset_scratch_schema(target_url)

    @event.listens_for(admin, "connect")
    def _read_write(dbapi_connection, _record):  # seeding only
        cursor = dbapi_connection.cursor()
        cursor.execute("set session characteristics as transaction read write")
        cursor.close()
        dbapi_connection.commit()  # end the implicit transaction begun read-only

    audit = {"messages_checked": 0, "mutations_detected": 0, "read_only_rejections": 0}
    results: dict = {}
    attempts_by_scenario: dict = {}
    try:
        with admin.begin() as conn:
            require_current_database(conn, database_name)  # before seeding
            for name in context.data["customers"]:
                conn.execute(text("insert into customers (company_name) values (:n)"), {"n": name})
            conn.execute(text(f'alter database "{database_name}" set default_transaction_read_only = on'))
            server_major = int(conn.execute(text("show server_version_num")).scalar()) // 10000
        for scenario in scenarios:
            rows, attempts = [], {}
            for item in dataset.items:
                with admin.begin() as conn:  # the database was fresh: every row in it is the evaluator's
                    conn.execute(text("delete from loads"))
                    _insert_loads(conn, background_rows(context) + scenario_rows(context, item["id"], scenario))
                with admin.connect() as conn:
                    before = _fingerprint(conn)
                with scratch_database(target_url), database_only(attempts, target_url):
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
            remaining = conn.execute(text(
                "select count(*) from pg_db_role_setting s join pg_database d on d.oid = s.setdatabase "
                "where d.datname = current_database()")).scalar()
        admin.dispose()
        import db_client  # the pipeline's cached engines for this database
        for key in [key for key in db_client._ENGINE_CACHE if key[0] == target_url]:
            db_client._ENGINE_CACHE.pop(key).dispose()
    # Evaluator evidence only; teardown evidence is the runner's own output.
    audit["target"] = {"fresh_before_migrations": True, "read_only_setting_reset": remaining == 0}
    audit["teardown"] = "certified runner (" + RUNNER + ")"
    audit["blocked_access_attempts"] = attempts_by_scenario
    audit["postgresql_major"] = server_major  # environment metadata, not a result
    return results, audit
