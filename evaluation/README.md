# Operations Inbox evaluation (EI-EVAL-01A, EI-EVAL-01B)

Measures the current classification and routing pipeline against labelled messages. It changes no production rule and reaches no database, mailbox or model provider.

```bash
python scripts/evaluate_inbox.py           # writes results/inbox_synthetic_v1/results.json and results.md
python scripts/evaluate_inbox.py --check   # exit 1 if results.json or results.md differ from a fresh run
```

## Layout

Each concern lives apart and changes on its own:

| Path | Holds | Changes when |
| --- | --- | --- |
| `taxonomy/inbox_v1.json` | Intents, departments, attributes and the mapping from pipeline outputs. Explained in [`docs/email_intelligence/TAXONOMY_V1.md`](../docs/email_intelligence/TAXONOMY_V1.md). | The owner approves a new taxonomy version |
| `datasets/*.jsonl` and `*.manifest.json` | Labelled messages; the manifest pins the file's SHA-256 and taxonomy version | A new dataset version is labelled ([labelling guide](../docs/email_intelligence/LABELLING_GUIDE.md)) |
| `inbox_eval/` | Loading and validation, offline guard, pipeline adapter, metrics, report | The evaluation method changes |
| `results/<dataset>/` | Generated `results.json` (full, including the confusion matrices and every item) and `results.md` (summary) | The pipeline, dataset or method changes; regenerate, never edit by hand |
| `docs/email_intelligence/analysis/<dataset>.md` | Hand-written analysis of a result: observed errors, probe evidence, unresolved causes | New evidence about a result |

## Rules

- **Synthetic is not operational.** Results on `inbox_synthetic_v1` describe the rules on invented messages. Operational accuracy needs an owner-authorized sample of real email, kept outside Git under the labelling guide's data rules.
- **Do not tune rules to the fixtures.** A rule change is judged on a held-out or new dataset version, not on the messages that motivated it.
- **Results are pinned to code.** `tests/test_inbox_eval_offline.py` re-runs the evaluation and compares it with the committed `results.json`. A change that moves any number fails until the results are regenerated and the change is reviewed in the same PR.
- **A changed dataset is a new version.** The loader rejects a dataset whose hash differs from its manifest.
- **Offline by construction.** Sockets, SQLAlchemy engines, `db_client.get_engine` and psycopg connections raise while the evaluation runs. Model-provider keys are hidden. Blocked attempts are counted in the report. Load and customer lookups therefore report unavailable. Missing load context explains only part of the observed errors; see [the analysis for inbox_synthetic_v1](../docs/email_intelligence/analysis/inbox_synthetic_v1.md).

## Context-aware evaluation (EI-EVAL-01B)

```bash
# check: a fresh PostgreSQL 17 cluster and database from the certified runner (PR #31)
bash scripts/certify_expanded_suite.sh \
    --only tests/integration/operations_inbox/test_inbox_eval_database_run.py
```

See [Regenerating results](#regenerating-results) for the write form.

Compares the same messages under three conditions, keeping the EI-EVAL-01A baseline unchanged:

- **offline:** as EI-EVAL-01A.
- **controlled:** the classification-stage load matcher returns the correct load.
- **database:** the unmodified pipeline against a seeded disposable database, in five scenarios:
    - `unique`;
    - `ambiguous`;
    - `conflicting`;
    - `unmatched`;
    - `unique_no_reference`, a sensitivity variant.

| Path | Holds |
| --- | --- |
| `datasets/inbox_synthetic_v1_context.json` and its manifest | Seed version: synthetic customers and loads, and each message's customer and referenced loads. Pinned by SHA-256 and tied to the dataset hash. |
| `inbox_eval/context.py`, `conditions.py`, `comparison.py` | Seeding plan, condition runners, metrics and report |
| `results/inbox_synthetic_v1_context/` | Generated `results.json` and `results.md` |

Database safety. The certified runner owns provisioning, isolation and teardown; the evaluator only seeds, runs and measures:

- **Runner (`scripts/certify_partitioned.py`, under `scripts/certify_expanded_suite.sh`):** verifies the cluster (system identifier read out of band, server address, superuser, no databases beyond the maintenance ones), gives each database test module its own freshly created, verified-empty database with the certification environment, strips libpq routing variables, and drops every database afterwards, verifying none remains. For each partition database it also issues a run-scoped authorization, `CERT_PARTITION_AUTHORIZATION` = `<database>:<random 256-bit hex>`: it stores only the value's SHA-256 on that database (`COMMENT ON DATABASE`, right after creating it), gives the value only to that partition's pytest process, and strips any inherited value. Teardown evidence is the runner's output (`Cleanup verified: ...`), not part of the results.
- **Evaluator boundary (`inbox_eval/database_target.py`), all before any write; a refusal exits 2 and writes nothing:**
    - the harness gate `require_scratch_database_url`;
    - a sanitized URL: explicit single host, port and database, and only db_client's QA allow-list of query parameters (`sslmode`, `connect_timeout`, `application_name`, `client_encoding`); `dbname`, `host`, `hostaddr`, `port`, `service`, `options` and others are refused, never merged;
    - exact acknowledgement: `INBOX_CERTIFICATION_DATABASE_IDENTITY` names the database exactly (database names are case-sensitive, even with the optional QA guard off);
    - no libpq routing variable (`PGHOST`, `PGHOSTADDR`, `PGPORT`, `PGDATABASE`, `PGSERVICE`, `PGSERVICEFILE`, `PGSYSCONFDIR`, `PGOPTIONS`, `PGTARGETSESSIONATTRS`, `PGLOADBALANCEHOSTS`);
    - **runner authorization, before any connection:** `CERT_PARTITION_AUTHORIZATION` must be present, well formed and name exactly this database; direct execution outside the runner (or a flag such as `1`/`true`) is refused without connecting;
    - `current_database()` is the acknowledged database;
    - read-only, after connecting: the database carries the runner's label for that authorization (a guessed or replayed value is refused);
    - **fresh target:** no user relations, routines, types, schemas, extensions or database-level settings. An ordinary shared or previously used database is refused. Row ownership is never inferred.
- **Evaluator run:** applies the migrations, seeds each message on its own, sets the database to read-only transactions while the pipeline runs, fingerprints every public table before and after each message, and resets its read-only setting. It never creates or drops databases. The seeded database is left to the runner's teardown; a second run in it is refused as not fresh.
- **Evaluator evidence in `results.json`:** `database.messages_checked`, `mutations_detected`, `read_only_rejections` and `target` (`fresh_before_migrations`, `read_only_setting_reset`); `database.teardown` names the runner that owns cleanup.
- **Network and other databases:** no network access. Engines, `db_client.get_engine` and direct psycopg connections to any other target are refused and counted. A direct connection is also refused when it carries an unrecognized parameter (`service`, `target_session_attrs`, ...), a `hostaddr` other than the allowed host's own address, a multi-host list, conflicting DSN and keyword values, or no explicit host, port and dbname. Database names are compared case-sensitively, as PostgreSQL does. libpq routing variables (`PGHOST`, `PGHOSTADDR`, `PGPORT`, `PGDATABASE`, `PGSERVICE`, `PGSERVICEFILE`, `PGSYSCONFDIR`) are removed while the guard is active.
- **Environment:** the PostgreSQL version is recorded in `environment` and excluded from `--check`, so the same results reproduce on PostgreSQL 16 and 17.

Without a database, `tests/test_inbox_eval_context_results.py` still re-checks the offline and controlled conditions. The boundary refusals run in `tests/integration/operations_inbox/test_inbox_eval_database.py` (each leaves its target exactly as found, checked by `pg_dump` hash where a compatible `pg_dump` is installed, and by a SQL snapshot). The end-to-end run is `tests/integration/operations_inbox/test_inbox_eval_database_run.py`: it validates its target, runner authorization included, before any engine exists, and skips without the runner's authorization (the runner counts a partition with no executed test as failed); an authorized database that is not labelled or not fresh fails. Running `scripts/evaluate_inbox_context.py` directly against a database exits 2 without connecting.

### Regenerating results

Only in the certified environment, from a clean worktree (the results record the commit):

```bash
EI_EVAL_CONTEXT_WRITE_RESULTS=1 bash scripts/certify_expanded_suite.sh \
    --only tests/integration/operations_inbox/test_inbox_eval_database_run.py
```

The runner provisions and removes the cluster and database; the test writes `results/inbox_synthetic_v1_context/results.json` and `results.md`. Without the variable, the same command is the `--check`.
