# EI-PREREQ-01 movement identity and atomic approval

Owner-approved Option B. Baseline `978ce8abdd69dac47fa155cb29b4147542bb5371`.
This prerequisite targets master independently of the EI-1A HOLD checkpoint.

## Contract

Single intake loads use a null movement slot and preserve the existing
one-load retry result. Manual loads can omit intake provenance. Child
approvals allocate slots 1 through the dispatcher-confirmed quantity
stored on the booking draft. Each saved row carries the originating intake
FK, immutable slot, booking-group key, initial display sequence and
movement total. Physical container assignment does not alter this identity.
The stable result maps every approved slot to its saved load ID. A separate
list identifies loads newly inserted during this invocation.

The Streamlit Container Work Orders button calls the application command.
The permission gate precedes the draft or intake lookup. The transaction
locks the draft first and the intake second. The database trigger also takes
the intake lock for inserts with provenance, serializing the single-load
writer with the child writer. Existing child ownership is checked against
the intake and group before returning a retry mapping. The initial approval
checks the draft anchors and any available stored intake ownership evidence.
Existing legacy, partial, mixed-mode and foreign booking-group records
require review before a new approval can write.

Load rows and creation audits, representative intake links, the source
document when present, the inbound approval communication and draft
progress commit as one transaction. Slot 1 represents the booking wherever
a legacy field accepts only one load ID. Duplicate approvals return the
saved mapping without replaying those effects. The database rejects
changes to child provenance, slot, group, sequence or total. It also
prevents the existing intake FK's delete action from clearing new child
provenance. The patch does not reclassify historical child-shaped rows or
introduce a policy for reconciling partial legacy approvals.

## Deployment and rollback

The migration runner applies `source_movement_identity_migration.sql` after
the multi-container and intake-idempotency migrations. Its preflight
checks the current intake and booking unique indexes and the validated
intake foreign key. It adds the nullable slot and its check, replaces
the source-only index with a slot-null partial index, and adds the
child partial unique index and identity trigger. The group index remains.
All existing rows retain null movement slots.

Quiesce intake writers before applying the migration and keep them
quiescent until all instances use the slot-aware insert. Old writers'
`ON CONFLICT` predicate cannot infer the replacement partial index.
Runtime migrations or deploying the new writers to the old schema are
outside this rollout. Inventory the Web single-load command, Streamlit
approval and other `DispatchDatabaseClient.add_row` callers before enablement.
The migration does not rebuild historical provenance.

Before any slot-bearing child exists, reverting requires an exclusive
loads-table lock and a verified zero-child check in the same transaction.
Remove the new trigger and function, drop the two slot-aware indexes,
restore `ux_loads_source_intake_id` with its original non-null source
predicate, remove the new check and column, and remove only this
migration's tracking row. Restore the old writer before re-enabling it.
If any slot-bearing child exists, stop the rollback. The old unique
index cannot represent the new rows. Disable new approvals, retain the
data and expanded schema, and roll forward. Do not delete children or
clear provenance to recover writer compatibility.

## Reproduction

Install the locked Python dependencies in `.venv`. On Linux with Docker
and OpenSSL, from the repository root:

```bash
.venv/bin/python -m pip install --require-hashes -r requirements-dev.lock.txt
.venv/bin/python -m pytest -q
bash scripts/certify_ei_prereq01.sh
```

The PostgreSQL wrapper creates and verifies a fresh loopback-only instance,
binds the existing fixture safety controls to its identity, and verifies
removal of its container and volume. It exercises the actual Streamlit
button with AppTest and a role-bearing session, plus independent PostgreSQL
connections for concurrent approvals. The AppTest is an in-process UI
interaction. It does not exercise interactive browser authentication.
The child and single-load lookup and SQL failure tests operate on the
run-owned database. Broader EI-1A classifier and customer lookup
certification remains separate.

## Local verification

- The original CASE-006 regression had reproduced one persisted child for
  four reported IDs at the baseline. The first implementation PostgreSQL
  run passed 11 cases, and the next passed 12 with the Streamlit button test.
- The first consolidated wrapper run passed 25 and errored on three SQLite
  fixtures because the PostgreSQL-only QA guard rejected their URLs. The
  wrapper now selects the PostgreSQL cases. The final run passed 26 and
  deselected those three SQLite cases. Both failed and successful wrapper
  runs verified removal of the owned container and volume.
- The targeted backend run passed 24 with three PostgreSQL-gated skips.
  The final full backend run passed 1,604 with 120 skips without a database.
  The existing TestClient deprecation warning remains.
- Disposable checks covered a populated legacy schema upgrade, preflight
  rejection, four direct provenance links, concurrent and repeated child
  approvals, concurrent mixed-mode rejection, stable results after draft
  parser reordering and container assignment, zero writes on denied access
  and lookup outage, rollback after child and audit insertion, single-load
  retries, manual rows, and source-deletion protection.

Local prerequisite PASS. Independent review and deployment remain pending.
