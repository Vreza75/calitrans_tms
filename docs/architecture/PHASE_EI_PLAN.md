# Reconstructed EI-1A plan and evidence

**Integrated with EI-PREREQ-01 on `feat/ei1a-movement-integration`
(2026-12-08); see "Integration with EI-PREREQ-01" below. Independent
certification still pending.** The original checkpoint text follows.

**Checkpoint HOLD. Independent certification pending.** This is a clean
reconstruction based on master `978ce8abdd69dac47fa155cb29b4147542bb5371`.
The original reviewed commit `b0120ec758a3be025d0e704d839f566b9694d4b4`,
its corrections, and the original review report were unavailable.

## Original independent findings

The owner supplied the following wording for the original findings. Both
remain open for independent verification against this reconstruction.

- **P1-01:** Conflicting booking labels EI-5201 and EI-5202 collapsed into one identifier, allowing an incorrect warehouse update.
- **P1-02:** Customer lookup unavailable, but a direct authenticated create-load request inserted a load, while Streamlit permitted creation.

## Baseline reproductions

| Synthetic probe | Result on the verified baseline |
| --- | --- |
| Two loads with the same exact booking and customer | Returning IDs 2 then 1 selected 2 at 100. Reversing the rows selected 1 at 100. |
| QA-BOOK-123 against an unrelated customer's X-QA-BOOK-123-Z | Selected load 3 at 100. |
| Empty query vs. injected lookup failure | Both returned `(None, 0)`. |
| Booking labels QA-BOOK-123 and QA-BOOK-456 | The match token projection returned the first. The shared field parser can retain both candidates, so the observable loss is at the matcher boundary. |
| Email-originated intake creation during injected lookup failure | The isolated writer spy received one insert call and returned a new load result. |

## Separately reproduced baseline child-creation defect

The existing CASE-006 PostgreSQL test on untouched master reported four
load IDs but persisted one child. The assertion `containers_created == 4`
received 1. This is a separate baseline finding from P1-01 and P1-02.
The checkpoint includes no child identity correction.

## Reconstructed work in progress

The resolver uses exact identifier matches with stable ordering and separates
unique, ambiguous, conflicting, mismatched customer, unresolved customer,
insufficient evidence, no-match and lookup-unavailable outcomes. It checks
valid booking-label evidence before selecting a load. Inbox classification
uses the same resolver result for its candidate list and selected load.

The current single-load guards re-evaluate the persisted email intake under
the caller's transaction for create, update and explicit link operations.
The Inbox attachment update checks the same boundary. Direct API probes
exercise conflict, unavailable lookup, tampered target, successful creation,
idempotent retry and authorized update. The comparison uses full persisted
rows from the run-owned database across the affected business tables.

## Owner decisions and remaining certification

The baseline child action calls the single-load path repeatedly with the
same `source_intake_id`. Its unique index makes all calls resolve to the
same row, and the later sequence update retags that row. The existing
`(parent_booking_key, container_sequence)` index supports a distinct
per-child identity. Decide whether one source-intake link on a representative
load plus the booking-group relationship is sufficient provenance for the
other children, or each child must retain a direct source-intake link. The
latter requires an approved change to the relationship or uniqueness model.
The reconstruction has not changed either contract or certified the child path.

Verify the exact P1-01 conflicting-label warehouse-update scenario and
the P1-02 customer-lookup outage through both the direct authenticated
API and Streamlit approval. The current PostgreSQL evidence includes an
injected load lookup interruption, so it does not independently close
the original customer-lookup finding. Genuine browser-to-FastAPI approval,
complete document and booking-group acceptance, and fresh independent
review of both P1 findings remain outstanding. In-process
FastAPI/PostgreSQL tests cover the single-load API only. No independent
certification is carried forward. EI-1B/C/D remain outside scope.

## Reproduction commands

Use an initially empty disposable PostgreSQL database bound to literal
loopback with independent identity verification. Set
`INBOX_CERTIFICATION_DATABASE_URL` and
`INBOX_CERTIFICATION_DATABASE_IDENTITY` to the scratch target and its
exact host, port and database. Set `CALITRANS_QA_DATABASE_IDENTITY` to the
same identity and `CALITRANS_ALLOW_QA_DATA=YES_I_UNDERSTAND_QA_DATA_ONLY`.
The baseline child case truncates only its own disposable test data.
Destroy the run-owned instance and volume after the run.

```bash
.venv/bin/python -m pytest -q tests/test_ei1a_email_matching.py
.venv/bin/python -m pytest -q tests/integration/operations_inbox/test_ei1a_commands.py
# Run from the verified baseline checkout on its own fresh disposable instance.
.venv/bin/python -m pytest -q tests/integration/operations_inbox/test_case_006_one_booking_four_containers.py -k exactly_four
```

Browser certification command is pending. This baseline has no committed
Stage A live browser harness.

## Technical debt

The mixed work-item list can promote nullable integer IDs (including
`matched_load_id` and `case_id`) to Pandas NaN. The truthiness checks in
`get_work_item_queue_page` may then reach `int(NaN)`. Normalize nullable
scalars before model construction in a separate change.

## Local execution log

- Initial targeted suite had 217 passes and three fixture or stub failures.
  Full-suite attempt 1 stopped at collection on a missing compatibility
  export. Attempt 2 had 1,604 passes, seven SQLite fixture failures and
  112 skips. The fixtures and compatibility export were updated. The final
  targeted run passed 231 tests.
- Final backend suite passed 1,615 with 113 skips without a configured
  database. The Starlette TestClient deprecation warning remains.
- The first new disposable PostgreSQL probe failed on the test's assumption
  about the API error envelope. The second passed. It verified a 409 with
  no database row changes on booking conflicts and lookup failure, a
  rejected mismatched update target, authorized creation and update, and
  a same-intake retry with no additional writes.
- The baseline child test failed on its first disposable invocation with
  one persisted child instead of four. Each PostgreSQL invocation verified
  an initially empty loopback PostgreSQL 17 target and removed its owned
  container and anonymous volume, including the failing invocations.

## Integration with EI-PREREQ-01 (2026-12-08)

**Branch and history.** `feat/ei1a-movement-integration` was created from
master `566abb07dc426bb05d12984c71d42f8245318ece`, which includes PR #28.
The checkpoint `746397200eb3a9979151af9eb55a22eb83804cd4` was cherry-picked
with `-x`, keeping its author; the checkpoint branch is unchanged. Only
`SESSION_HANDOFF.md` conflicted (both sides added it). Both histories are
kept verbatim. Every automatically merged test was inspected. One mocked unit
test (`test_document_or_inbox_create_cannot_write_during_lookup_outage`)
gained a slot for the new child-mode query.

**PR #28 stays authoritative.** The atomic `approve_container_movements`
command, the slot-aware schema (`source_movement_slot`, the partial unique
indexes and the immutable-identity / creation-mode trigger) and every PR #28
safeguard are unchanged. Those safeguards are authorization, request type,
lifecycle stage and status, ownership, confirmation, existing links and exact
retry. The open provenance question above is resolved by PR #28: every child
keeps a direct `source_intake_id`, distinguished by its stable slot.

**Integration changes.**
1. `create_load_from_intake_with_status`: the single-load retry matches only
   `source_movement_slot IS NULL`. If the intake already has child movements,
   the call raises `ConflictError` before any match or write. The
   checkpoint's unscoped lookup raised `MultipleResultsFound` here, which was
   reproduced.
2. Mixed modes are rejected both ways with zero writes: single after child
   (item 1) and child after single (PR #28's existing-row check). The
   database trigger remains the authority under concurrency.
3. `approve_container_movements` runs `require_email_load_match` for
   email-sourced intakes, under the existing draft-then-intake locks.
   - It runs after PR #28's checks and before the first child write.
   - The evidence passed is the confirmed draft's customer, booking and
     reference.
   - New movements require a successful `no_match`. Conflicting labels,
     `unique_match`, `ambiguous`, `customer_mismatch`, unresolved customer
     evidence and `lookup_unavailable` stop it with zero writes.
   - Exact retries return earlier and perform no lookup (asserted by
     counting resolver statements).

The resolver, parser evidence (including conflicting booking labels) and the
no-match versus lookup-unavailable distinction are the checkpoint's own
code, unchanged.

**Entry points verified.**

| Entry point | Evidence |
|---|---|
| Web (genuine browser to FastAPI) | Playwright: P1-01 update blocked; ambiguous create blocked; link to a child blocked; valid create gives one slotless load |
| Direct authenticated API | create, update and link: 409 with zero writes; single-after-child 409; retry idempotent |
| Streamlit create | `create_load_from_inbox_item` during the lookup outage: blocked, zero writes |
| Streamlit child approval | Full pending-draft panel AppTests: synthetic (PR #28) and email-sourced (blocked or approved) |
| Document attachment update | The `render_operations_pdf_panel` guard rejects an ambiguous child target |
| Explicit link | API link to a child movement: `ambiguous`, zero writes |
| Child-load creation | Four children with slots 1–4 and direct provenance; lookup-free exact retry; concurrent single-vs-child leaves exactly one mode |

**P1 reproductions** (`tests/integration/operations_inbox/test_ei1a_p1_reproductions.py`,
self-contained, run unchanged on both trees):
- **P1-01 on master `566abb0`:** the classifier collapsed EI-5201/EI-5202 to
  the EI-5201 load at score 100. The authenticated update returned 200 with
  `updated_fields: ["warehouse"]`. In the browser, Update Load received 200.
- **P1-01 on the integration:** 409 `conflicting_identifiers`, the warehouse
  stays blank, the whole-table snapshot is unchanged, and the browser
  receives 409.
- **P1-02 on master:** with the customer-scoped load lookup failing, the
  authenticated create returned 200 and inserted a load, and the Streamlit
  create path also inserted.
- **P1-02 on the integration:** both are blocked with `lookup_unavailable`
  and zero writes. The repository has no separate customer-lookup service:
  customer scope is applied inside the booking lookup, and the injected
  failure targets exactly that statement.

**Results** (disposable databases, verified empty, loopback-only, random
credentials, verified teardown):
- PostgreSQL suites, including CASE-006, movement approval, EI-1A commands,
  the P1 reproductions and the integration tests: **150 passed, 3
  deselected**.
- Browser: **4 passed** on the integration; P1-01 fails on master (200).
- Full backend: **1,620 passed, 244 skipped**; compile PASS; `pip check`
  clean.
- Web: `tsc` and `eslint` clean; vitest **96 passed**.

**Certification gaps.**
- `scripts/certify_ei_prereq01.sh` (PostgreSQL 17 in Docker) cannot run
  here: no Docker daemon or image. All database evidence is from local
  PostgreSQL 16 clusters with the wrapper's controls.
- The P1-02 outage cannot be injected into a separate live FastAPI process
  without a production test hook, so the browser suite does not cover it.
  It is covered by in-process authenticated API and Streamlit-service tests.
- Hosted CI skips every PostgreSQL-gated and live-browser test.
- Fresh independent review of P1-01/P1-02 is still required.

**Confirmed findings (not fixed here).**
- *Pre-existing, Web (P2 candidate):* `GET /api/v1/work-items` returns 500
  (`int(NaN)` in `get_work_item_queue_page`) whenever the page mixes null and
  non-null `matched_load_id` or `case_id`. Hit live during browser
  certification; the code is identical to master. This is the technical debt
  recorded above.
- *UX (P3):* the Web inbox shows every 409 as "This item changed since you
  loaded it", including evidence rejections, so the dispatcher is not told
  the item needs review. The API message carries the reason.
- *Nit:* when the email's parsed customer is missing, the guard reports a
  customer mismatch rather than `unresolved_customer`. It still fails
  closed.
- *Scope note:* there is no FastAPI route for child approval; multi-container
  approval remains Streamlit-only.
- *P3 (separate, unchanged):* a later email resets an approved draft's state.
  See "Known issue P3" in
  [EI_PREREQ_01_MOVEMENT_APPROVAL.md](EI_PREREQ_01_MOVEMENT_APPROVAL.md). No
  P1/P2 defect required touching it.

