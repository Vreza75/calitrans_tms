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
# needs an acknowledged disposable PostgreSQL database (the certification harness's gate)
INBOX_CERTIFICATION_DATABASE_URL=... INBOX_CERTIFICATION_DATABASE_IDENTITY=... \
    python scripts/evaluate_inbox_context.py [--check]
```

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

Database safety:

- **Gate:** the URL must pass `require_scratch_database_url`.
- **Own database, never the acknowledged one:** the acknowledged database is never read or written. Its connection only creates a new database, `calitrans_ineval_disposable_<random token>`, from `template0` on the same server, labelled with the token. Row ownership is never inferred from customer names, booking numbers or load IDs.
- **Sanitized connection:** both connection URLs are rebuilt from the acknowledged URL's validated host, port, user and database. A query parameter outside db_client's QA allow-list (`sslmode`, `connect_timeout`, `application_name`, `client_encoding`), such as `dbname`, `host`, `hostaddr`, `port`, `service` or `options`, exits 2 with nothing written. `current_database()` must equal the expected name before migrations and before seeding.
- **Exact acknowledgement and routing:** at the evaluator boundary, `INBOX_CERTIFICATION_DATABASE_IDENTITY` must name the database exactly (database names are case-sensitive, even with the optional QA guard off). Before the first connection the run refuses any libpq routing variable (`PGHOST`, `PGHOSTADDR`, `PGPORT`, `PGDATABASE`, `PGSERVICE`, `PGSERVICEFILE`, `PGSYSCONFDIR`, `PGOPTIONS`, `PGTARGETSESSIONATTRS`, `PGLOADBALANCEHOSTS`), and the administrative connection must report the acknowledged server address, port and database.
- **Fail closed before any write:** an existing database of that name (targets are never reused) or a role without `CREATEDB` exits 2 with nothing written. The new database must be empty and on the same server instance (postmaster start time, port, version and, where readable, system identifier).
- **QA guard:** when `CALITRANS_ALLOW_QA_DATA` is on, its single identity must name the acknowledged database; it is moved to the evaluator's database while the pipeline runs and restored afterwards. Any other identity is refused.
- **Schema:** the run applies the migrations in its own database.
- **Seeding:** each message is seeded on its own.
- **Read-only:** the database is set to read-only transactions while the pipeline runs.
- **Fingerprints:** every public table is fingerprinted before and after each message.
- **Cleanup:** after success or any failure, the run drops its database (`WITH (FORCE)`) only when it recorded the database's oid and that oid still holds the name, then verifies the oid is gone. If the oid is unknown, or the database was renamed or replaced, nothing is dropped and cleanup is reported unresolved: as a note on the original failure, or as a failure (exit 1) of an otherwise successful run.
- **Network and other databases:** no network access. Engines, `db_client.get_engine` and direct psycopg connections to any other target are refused and counted. A direct connection is also refused when it carries an unrecognized parameter (`service`, `target_session_attrs`, ...), a `hostaddr` other than the allowed host's own address, a multi-host list, conflicting DSN and keyword values, or no explicit host, port and dbname. Database names are compared case-sensitively, as PostgreSQL does. libpq routing variables (`PGHOST`, `PGHOSTADDR`, `PGPORT`, `PGDATABASE`, `PGSERVICE`, `PGSERVICEFILE`, `PGSYSCONFDIR`) are removed while the guard is active.
- **Environment:** the PostgreSQL version is recorded in `environment` and excluded from `--check`, so the same results reproduce on PostgreSQL 16 and 17.

Without a database, `tests/test_inbox_eval_context_results.py` still re-checks the offline and controlled conditions; the full check and the ownership regressions run in `tests/integration/operations_inbox/test_inbox_eval_database.py`, which need a role with `CREATEDB` on the disposable server.
