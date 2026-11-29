---
paths:
  - "database/**"
  - "repositories/**"
  - "workers/**"
  - "scripts/**"
  - "**/*migration*"
  - "tests/integration/**"
---

# Database, Worker, and Script Safety

The root `CLAUDE.md` `#Database Safety` section states the universal
restriction — never run a destructive change without disclosing purpose,
migration SQL, database impact, existing-data impact, rollback SQL, files
affected, test plan — and two cross-cutting warnings (no migration
fragments in page files; don't treat ocean rate-sheet charges as trucking
rates). That restriction always applies here; this file adds path-specific
detail, it does not replace it.

## Migrations

Migrations in `database/` must be:

Versioned
Idempotent when practical
Documented
Committed to the repository

## Workers and scripts

`workers/` job handlers and `scripts/` (e.g. `scripts/backfill_inbox.py`,
`scripts/scrub_attachment_base64.py`) that mutate persisted data follow the
same disclosure requirement as a migration — a script that scrubs or
backfills production rows is a destructive change even without a `.sql`
file.

## Integration tests

Tests under `tests/integration/` that exercise real migrations or
repository writes must run against synthetic data and a disposable/test
database only — never a production dump or production connection string.

## Lessons from Phase 10D-2's Codex findings (`docs/architecture/PHASE_10D_1_QA_PREP.md` §U)

- A script/worker's "am I pointed at the right database" guard must
  compare the database's *resolved* identity, not a raw configured-URL
  string — a string match can be defeated by a routing-level override
  (DNS, a `host=` query parameter, a `PGHOST*` env var) that a plain
  equality check never sees.
- A batch/backfill script validates its entire input before writing
  anything. One bad record rejects the whole run; it never partially
  applies the good records and reports the bad one separately.
- If a DB-generated sequence/number can be allocated from more than one
  process (a live API path and an offline script, for example), they
  must share one explicit lock — this is a correctness requirement for
  the migration/script itself, not something a later test can retrofit.
