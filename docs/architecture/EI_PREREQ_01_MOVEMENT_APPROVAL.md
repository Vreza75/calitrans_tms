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

## PR #28 review remediation (2026-12-07)

Independent review of PR #28 at reviewed HEAD `a87b9b205` returned HOLD on
two findings, scoped to a fix-only remediation (no EI-1A work, no PR #19/#27
change, no production or persistent-QA access).

**P1 - pending draft panel crash.** `_ops_extract_ai_reply_draft`'s body had
been left inside `_render_active_pending_order_draft_panel` without its own
`def` line, so the panel executed that dead code on every open render and
referenced `ai_suggestion`, which does not exist in that scope - a `NameError`
whenever the pending-draft expander was open. Fixed in
`pages_app/operations_inbox.py` by giving the orphaned block its own
top-level `_ops_extract_ai_reply_draft(ai_suggestion)` function, ending
`_render_active_pending_order_draft_panel` where its logic actually stops
(after `_render_container_movement_approval(...)`). The extracted helper
needs no database access and no LLM call, so the reply workflow stays
callable in isolation - see
`tests/test_operations_inbox_ai_reply_draft.py` (5 cases, no fixtures).
The full panel - not only the extracted approval button - is now exercised
end-to-end by
`tests/integration/operations_inbox/test_movement_approval.py::test_full_pending_draft_panel_renders_without_crash_and_approves_as_dispatcher`,
an `AppTest` run against `_render_active_pending_order_draft_panel` itself
(forcing the lazy expander open), covering the accounting-denied path and
the dispatcher-approved path with four created children. The existing
narrower `_render_container_movement_approval`-only AppTest is unchanged.

**P2 - cancelled work could be approved.** `_approve_locked` in
`application/work_items/movement_commands.py` never inspected the draft's or
intake's lifecycle state, so a draft marked `Cancelled` or an intake marked
`review_status = 'Order Cancelled'` (or `intake_status` of `Rejected`/
`Duplicate`) could still have its containers approved and children written.
Fixed by selecting `intake_status`/`review_status` on the intake row (the
prior `select` list omitted both) and rejecting all three ineligible states
with a `ConflictError` at the top of `_approve_locked`, before the
quantity/confirmation gate and before the existing-children lookup - so
nothing is written for any ineligible state, and a later legitimate retry of
an already-approved (non-cancelled) booking is unaffected. Covered by
`test_ineligible_lifecycle_state_rejects_approval_with_zero_writes`
(parametrized: cancelled draft, rejected intake, duplicate intake, cancelled
review status, and all three combined) and
`test_valid_first_approval_then_exact_retry_is_idempotent`, both asserting
`state(booking)` is unchanged by the rejected calls.

**Regression evidence.**
- `python -m compileall app.py pages_app services ui_components repositories database utils ai_agents ai_core application scripts tests` - PASS.
- Full backend suite: `pytest -q` - **1,609 passed, 127 skipped** (1,604
  passed, 120 skipped at the prior documented baseline; the delta is the 5
  new no-database `_ops_extract_ai_reply_draft` unit tests - the 7 new
  PostgreSQL-gated cases in `test_movement_approval.py` skip without
  `INBOX_CERTIFICATION_DATABASE_URL`, same as every other case in that file).
- Disposable PostgreSQL certification (`scripts/certify_ei_prereq01.sh`):
  **not executed this pass.** Docker Desktop's Linux engine would not come
  up in this environment - `docker version` returned a persistent `500
  Internal Server Error` against `dockerDesktopLinuxEngine` through two full
  process restarts (~15 minutes). This is a local environment limitation,
  not a code or test result, and it is not silently claimed as a pass:
  the new P1/P2 tests above are written and present in
  `test_movement_approval.py` (confirmed by local syntax/compile check and
  by the rest of that file's existing cases continuing to pass whenever a
  scratch database is available), but they have not yet been run against a
  live disposable PostgreSQL instance. CI does not substitute for this -
  `.github/workflows/pr-validation.yml`'s backend job runs plain `pytest -q`
  with no Postgres service and no `INBOX_CERTIFICATION_DATABASE_URL`, so the
  same cases skip there too. Disposable PostgreSQL certification remains an
  outstanding action item before this remediation can be called a full
  PASS, not just a local implementation PASS.

Local implementation PASS (compile + full non-database backend suite).
Disposable PostgreSQL certification HOLD (environment-blocked, not
attempted-and-failed). Independent review remains pending.

## PR #28 second remediation: explicit approval eligibility (2026-12-07)

Independent review at `32d32c7abddcf79c0cb3253b3a921f990e842e9e` returned
HOLD on one remaining P2: the lifecycle denylist added above was incomplete
(closed, archived, attached, exported, quote/order created, `Created Load`,
completed drafts and unknown values all still approved) and existing
intake-to-load links were not protected. Scope: first-approval eligibility
and existing-link protection only.

**Persisted lifecycle map (from the repository's writers).**

| Meaning | `order_intake_drafts.draft_status` / `request_stage` | `order_intake.intake_status` | `order_intake.review_status` |
|---|---|---|---|
| Eligible, pending | `Awaiting Document Parse` (default), `Needs Details`, `Ready To Create`, `Ready for Order Review`, `Pending Review`, `Waiting Customer` / stage null, `New Booking`, `Initial Order Request`, `Pending Order Reply`, `Dispatcher Confirmed Draft` | `Synced` (email sync), `Needs Review`, `Ready to Create Load`, `Needs Customer Info`, `Needs Appointment` | `Open`, `Needs Review`, `Waiting on Customer`, `Waiting Customer` |
| Completed / already created | `Created`, `Container Work Orders Created` / stage `Order Created`, `Container Work Orders Created` | `Created Load` | `Order Created`, `Quote Created`, `Attached` |
| Closed | - | - | `Closed` (close command, reply-and-close, cleanup, outbound sent copies) |
| Historical / archived / exported | - | - | legacy `Archived`, `Exported` |
| Cancelled / rejected / duplicate | `Cancelled` | `Rejected`, `Duplicate` | `Order Cancelled` |
| Unknown / inconsistent | anything else, including blank | anything else | anything else, including blank |

**First approval** (no load yet carries this intake or booking group) now
requires every lifecycle value to be in the eligible row - an allowlist, so
unknown values fail closed - and rejects any preexisting
`order_intake.linked_load_id`, `order_intake.matched_load_id`,
`order_intake_drafts.created_load_id`, nonzero `containers_created`, or a
`load_communications` row tying the intake to a load. None of these pointers
is ever overwritten. Valid pending drafts still approve as before.

**Exact retry** (loads already exist) is evaluated before the lifecycle gate,
because a committed approval is by definition no longer pending. It returns
the saved IDs with zero writes only when: every matching load belongs to this
intake and group; the slots are exactly 1..N with `container_sequence = slot`
and `container_total = N`; N equals the draft's confirmed `container_qty`
and the caller's expected quantity; the intake shows `Created Load` /
`Order Created`, `linked_load_id = matched_load_id = slot 1` and the same
conversation key; and the draft shows `created_load_id = slot 1`,
`containers_created = N` and `Container Work Orders Created`. Anything
foreign, partial, legacy or drifted is a `ConflictError` with zero writes.
Draft `created_from_intake_id` / `last_intake_id` are not required to match on
retry, because the existing contract test lets follow-up mail move them.

All checks run after the existing draft-then-intake `FOR UPDATE` locks and
before any business write. Movement identity, the database trigger, atomic
rollback, provenance, retention and the single-load path are unchanged.

**Regressions** (`tests/integration/operations_inbox/test_movement_approval.py`,
whole-table before/after snapshots of loads, status events, communications,
documents, intakes and drafts): closed via the canonical `close_work_item`;
archived/historical; attached/exported; quote/order created; `Created Load`;
completed and cancelled drafts and stages; unknown and blank values; manual
attachment via the canonical `link_work_item_to_load`; six mismatched-pointer
cases; seven valid pending first approvals (including `Synced`); exact retry;
thirteen tampered-retry cases plus a quantity-mismatch retry.

**Evidence.**
- Reproduction at `32d32c7` against a disposable database: 44 of the new
  cases failed (bypass confirmed); the 6 valid-approval cases also failed
  because of a test selector bug, corrected before implementation.
- First run after the fix: 79 passed, 3 failed. CASE-006 exposed that email
  sync persists `intake_status = 'Synced'`, which the first allowlist
  omitted (fail-closed, zero writes); one assertion regex was case-sensitive.
  After adding `Synced` and fixing the regex: **84 passed, 3 deselected**.
- Compile PASS. Full backend `pytest -q`: **1,609 passed, 178 skipped** (the
  51 extra skips are the new PostgreSQL-gated cases).
- Disposable PostgreSQL: Docker Hub was unreachable from this environment
  (network allowlist), so `scripts/certify_ei_prereq01.sh`'s `postgres:17`
  container could not be pulled. The same test selection ran against a
  run-owned local PostgreSQL **16** cluster with the wrapper's controls
  (fresh empty database verified, loopback-only random port, random
  credentials, fixture identity binding, verified teardown). The PostgreSQL 17
  wrapper itself has not been executed for this change.

**Remaining findings (not fixed, outside this scope).**
- The draft upsert in `pages_app/operations_inbox.py` (`on conflict
  (conversation_key) do update`) overwrites `draft_status`, `request_stage`
  and `last_intake_id` without a `created_load_id is null` guard. A follow-up
  email can therefore reset an approved draft to `Ready To Create` /
  `Needs Details`. First approval stays blocked (`created_load_id` is set),
  but a later retry then reports a conflict instead of the saved IDs, and the
  panel shows a misleading status. Recommended P3 follow-up.
- `order_intake.request_type` (for example `Quote Request`, `Cancellation`)
  is not part of the eligibility policy; the panel's visibility rules are the
  only gate there.
- `operations_cases.linked_load_id` is not checked; a case can group several
  intakes, so it is not treated as an intake-to-load relationship.
- Hosted CI still skips every PostgreSQL-gated case.

## PR #28 third remediation: request-type eligibility (2026-12-08)

Independent review at `90ee8af26394542864770c13028a44a0bc071b0a` returned
HOLD on one confirmed P2: `approve_container_movements` never consulted
`order_intake.request_type`, so an intake reclassified through the real
classification writer as `Quote Request`, `Cancellation`, `Booking Update`,
`Billing` or `POD Request` still produced child loads. The draft panel's
visibility predicate (`queue == 'New Orders'`, a new-order `work_type`, or
any subject containing "new booking") was the only gate.

**Writers and normalisation (inspected).**
- Email sync inserts the triage result; triage only emits
  `KNOWN_REQUEST_TYPES` constants (`services/operations_email_triage_service.py`).
- `update_intake_classification` (service and repository copies) writes the
  value it is given; the Inbox calls it with a `REQUEST_TYPES` value.
- The Inbox render path persists `New Booking` for a true new-booking email
  and `Pending Order Reply` when a customer reply is merged into the pending
  draft.
- `effective_operations_request_type_for_row` only ever downgrades a stored
  `New Booking` for display; it never upgrades another type. `Pending Order
  Draft` / `Pending Order Ready` are recognised by UI routing but written by
  no code path. The column is `NOT NULL DEFAULT 'Needs Classification'`.

**Rule.** First approval requires the approving intake's persisted
`request_type` to be exactly `New Booking` or `Pending Order Reply`
(surrounding whitespace ignored). Every distinct intake the draft records as
`created_from_intake_id` or `last_intake_id` must also be eligible; those rows
are read `FOR SHARE` after the existing draft-then-intake `FOR UPDATE` locks,
and a missing row is a conflict. The check runs before any first-approval
write and never converts a type. The command has no request-type parameter,
so neither a caller nor UI-derived classification can supply one. Exact
retries are unchanged and still return saved IDs with zero writes, even after
a later reclassification. Lifecycle and existing-link protections are
unchanged.

**Regressions** (all through the real `update_intake_classification`,
whole-table before/after snapshots of loads, status events, communications,
documents, intakes and drafts):
- the five demonstrated types;
- 16 unsupported values: the other `REQUEST_TYPES`, UI-only labels,
  `Needs Classification`, case variants and blank;
- the schema default;
- a "New Booking" subject over a persisted `Quote Request`;
- four inconsistent-source cases (`Cancellation` / `Quote Request` on the
  draft's origin or latest intake);
- legitimate `New Booking` and `Pending Order Reply` approvals;
- exact retry after a later reclassification;
- a signature guard.

The fixture intake now carries `New Booking`, as the real sync and render
path would.

**Evidence.**
- Reproduction at `90ee8af`: all 27 bypass/unsupported cases failed
  (children created); the legitimate cases passed.
- First run after the fix: 114 passed, 1 failed. The null-type test was
  invalid because the column is `NOT NULL`; it was replaced with a
  schema-default test. Then **115 passed, 3 deselected**.
- Compile PASS. Full backend `pytest -q`: **1,609 passed, 209 skipped**.
- `scripts/certify_ei_prereq01.sh` (PostgreSQL 17 in Docker) **could not run**
  in this environment. Docker Hub, `mirror.gcr.io`, `public.ecr.aws`, `ghcr.io`
  and `quay.io` are all blocked by the network allowlist. The figures above
  come from the same test selection on a run-owned local PostgreSQL 16 cluster
  with the wrapper's controls.

**New finding: approval-stage false rejection (from the second remediation).** *Resolved below.*
`update_pending_order_draft_fields` persists `request_stage = 'Initial Order
Request'` when a non-reply email's fields are merged. Its only guard is
`created_load_id is null`, so the merge also runs on drafts the dispatcher has
already confirmed. `ELIGIBLE_DRAFT_STAGES` omits that value. A confirmed new
booking can therefore be refused (fail-closed, zero writes) after its
original email is re-rendered. This was not changed here because it is
outside the request-type scope. Recommended fix: add `Initial Order Request`
to the stage allowlist, with a regression test through that writer.

## Known issue P3: later email resets an approved draft's state

*Documented only; not corrected in the P2 remediations.*

`_ops_upsert_pending_order_draft` in `pages_app/operations_inbox.py` uses
`on conflict (conversation_key) do update` to set `draft_status`,
`request_stage` and `last_intake_id` from the incoming email, with no
`created_load_id is null` guard.

**Effect.** When a later email on an approved booking's conversation is
processed, an approved draft (`Container Work Orders Created`) can revert to
`Ready To Create` / `Needs Details`, and `last_intake_id` moves to the new
email.

**Impact.**
- A second approval stays blocked, because `created_load_id` and
  `containers_created` are kept.
- An exact retry after that email reports a conflict instead of the saved
  IDs.
- The draft panel shows a misleading pending status.
- The draft's latest-intake pointer no longer names the approving intake.

**Proposed correction** (separate change):
- keep `draft_status`, `request_stage` and `last_intake_id` when
  `created_load_id is not null`;
- add a regression test through the real upsert after approval.

## PR #28 fourth remediation: `Initial Order Request` stage (2026-12-08)

Scope: only the stage false rejection recorded above. This is not the P3
later-email reset.

**Reproduced with the real workflow at `8b44124`.**
1. The panel's dispatcher save (`update_pending_order_draft_fields(...,
   request_stage="Dispatcher Confirmed Draft", dispatcher_confirmed=True)`)
   confirms the draft with quantity 4.
2. Revisiting the original booking email runs the page's own
   `_ops_pending_draft_fields_from_parsed` and stage expression through the
   same writer. That persists `request_stage = 'Initial Order Request'`,
   keeps `dispatcher_confirmed_at` and the quantity, and sets
   `draft_status = 'Ready for Order Review'`.
3. Approval was then refused with *"Booking draft stage 'Initial Order
   Request' is not eligible for approval."*

**Fix.** `Initial Order Request` is a canonical pending stage written by the
canonical draft-merge writer, so it joins `ELIGIBLE_DRAFT_STAGES`. No other
rule changed. Confirmation (`dispatcher_confirmed_at` plus the expected
quantity), ownership, authorization, request-type, lifecycle and
existing-link checks are as before. Stage still never substitutes for
confirmation.

**Regressions** (15; a `revisited` fixture drives confirm-then-revisit
through the real writer):
- the confirmed draft approves after a revisit;
- an unconfirmed draft that was revisited stays blocked on confirmation;
- the five ineligible request types stay blocked;
- cancelled, closed, order-created, `Created Load` and rejected intakes, and
  a cancelled draft, stay blocked;
- a linked intake stays blocked;
- an exact retry after another revisit returns the same IDs with zero writes.

Rejected cases assert unchanged whole-table snapshots.

**Evidence.**
- Baseline at `8b44124`: 8 of the new cases failed. One was the reproduction
  itself; the other seven failed because the stage rejection masked the
  expected reason.
- After the fix: disposable PostgreSQL 16, **130 passed, 3 deselected**.
- Compile PASS. Full backend: **1,609 passed, 224 skipped**.
- `scripts/certify_ei_prereq01.sh` (PostgreSQL 17 in Docker) has still not
  run: the canonical image is unavailable here, and no alternative downloads
  were attempted.

## EI-1A integration (2026-12-08)

On `feat/ei1a-movement-integration`, first approval also runs the EI-1A email
evidence guard (`require_email_load_match`). It runs under the same locks,
after every check above and before the first child write, and new movements
require a successful `no_match`. Exact retries are unchanged and perform no
lookup. Single-load retries in `services/order_intake.py` are scoped to
`source_movement_slot IS NULL`, and an intake with child movements rejects
single-load creation. See "Integration with EI-PREREQ-01" in
[PHASE_EI_PLAN.md](PHASE_EI_PLAN.md). The P3 later-email draft reset above is
unchanged.

**Customer authorization (2026-12-08).** For email-sourced intakes, first
approval also requires a verified customer label or a current server-side
customer confirmation (`confirm_work_item_customer`). The draft's
`dispatcher_confirmed_at` alone no longer authorizes creation on
sender-derived or absent customer evidence. For email
intakes, the customer half of the ownership check now uses the same
authoritative resolution: contradictory labels block, and a verified label
or a current confirmation must equal the draft customer. Without one, a
differing weak value is still rejected. Booking ownership and non-email
sources are unchanged.
See "PR #29 customer-authorization remediation" in
[PHASE_EI_PLAN.md](PHASE_EI_PLAN.md).

A customer confirmation resolves to a unique master record and binds its
customer ID and canonical name. First email-originated child approval
persists the customer returned by the authority guard. The confirmed draft
must still agree with that customer and retain the same booking ownership.

**Customer identity (2026-12-09).** Child approval compares the draft
customer with a confirmed customer by the customer-master ID, in
PostgreSQL. Children persist that record's canonical name. Straße and
Strasse are distinct customers. See "PR #29 review: customer identity and
stale-session remediation" in [PHASE_EI_PLAN.md](PHASE_EI_PLAN.md).

**Load ownership (2026-12-09).** Load-targeting mutations (update, link,
document attachment) resolve the target load's customer uniquely against the
customer master in PostgreSQL and compare master IDs. Child approval already
compared confirmed customers by ID and is unchanged. See "PR #29 review: load
customer-ownership identity" in [PHASE_EI_PLAN.md](PHASE_EI_PLAN.md).

**Raw customer labels (2026-12-10).** Email customer labels are resolved to
a customer-master ID in PostgreSQL from their raw spelling, stored at
ingestion, not from normalized text. Child approval therefore compares the
draft customer with the label's own master record. It also refuses on
`customer_ambiguous` and `lookup_unavailable`. See "PR #29: raw
customer-label evidence" in [PHASE_EI_PLAN.md](PHASE_EI_PLAN.md).

