# Reconstructed EI-1A plan and evidence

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
