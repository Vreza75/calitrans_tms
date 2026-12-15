# Operations Inbox evaluation (EI-EVAL-01A)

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
