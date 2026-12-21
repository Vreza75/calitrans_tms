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
- *Pre-existing, Web (P2):* the Inbox list endpoint returns 500 on mixed
  nulls. It is recorded separately under "Known issue: mixed-null Inbox list"
  below.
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

## PR #29 review remediation (2026-12-08)

Independent review at `1e128c74ea478881e60c4f2212ddc8ced55d9261` returned
HOLD on two EI-1A P2 regressions. Only those two were remediated.

**Coverage gap behind both.** The integration's PostgreSQL runs covered only
CASE-006 from the Inbox case suite. All eleven `test_case_0*` suites now run
in every disposable-PostgreSQL certification. On the reviewed HEAD,
CASE-008/009 had 7 failures; on master they had none.

### P2-01: CASE-008/009 existing-load routing

**Customer provenance (traced).**
- **Sender:** `Elena Martinez <elena.martinez@example.com>`.
- **Parser:** the email body labels no customer. The parser's last-resort
  domain fallback sets `Customer = "Example"`, and the shared extractor
  records no `Customer` candidate.
- **Draft:** there is none; this is an existing-order update.
- **Persisted load:** `Gulf Coast Retail Distribution`.

**Defect.** The EI-1A resolver scoped the exact-identifier lookup by
`"Example"`. It returned `customer_mismatch`, so the email routed as a New
Booking with no load match. That fails CASE-008's `existing_load_match` and
`Update Existing Order` expectations, and the CASE-009 equivalents.

**Fix** (`services/load_matching_service.py`,
`application/work_items/email_matching.py`, classification):
- **Verified vs weak.** A customer is verified only when a valid, non-quoted
  `customer_label` or `document_label` candidate carries the same value.
  Signature, sender-identity and sender-domain values are weak. Candidates
  come from the shared extractor run on the email text (classification strips
  underscore keys) plus any persisted `_field_candidates`. With neither text
  nor candidates, the old strict behaviour applies.
- **Weak evidence neither scopes nor contradicts a match.** One load matched
  by at least two independent exact identifiers becomes `unverified_customer`
  with `corroborated=True`. Classification routes to it for dispatcher review
  through `routing_load_id`. It is never `unique_match`, so `load_id`, the
  only value a mutation accepts, stays empty.
- **Weak abstentions.** A booking-only match does not route. Several loads,
  or several customers, are `ambiguous`.
- **Mutations.** A dispatcher-approved customer replaces weak evidence and
  scopes the guard like verified evidence. If the email labels a customer, it
  must still equal the approved customer.
- **Unchanged.** Conflicting-identifier abstention and `lookup_unavailable`.
  An exact booking number alone never authorizes anything.

**Controls** (`test_ei1a_remediation.py`, real parser and classification):
- *Positive:* a weak customer routes to a corroborated single load. A labeled
  customer of the load gives `unique_match`. A dispatcher-confirmed customer
  updates its own load.
- *Negative:* a weak customer with booking only does not route. A weak
  customer across two customers' loads is `ambiguous`. A labeled other
  customer gives `customer_mismatch`. Conflicting labels and a lookup outage
  still abstain. A weak or echoed customer cannot authorize an update. A
  dispatcher-confirmed other customer cannot update the load.

All blocked cases assert an unchanged whole-table snapshot. The checkpoint
API test's "authorized update" now carries a labeled customer.

### P2-02: overlapping identical creation

**Reproduction.** The first request's transaction is held open just after
its load insert, so the second request passes the pre-lock retry check.
It then waited on the intake lock and re-matched the first request's
committed load as `unique_match`, returning 409.

**Fix** (`services/order_intake.py`). `create_load_from_intake_with_status`
takes the intake row lock first, with SQLAlchemy `with_for_update()` (the same
lock the guard, child approval and the movement trigger take). The slot-null
retry check and the child-mode rejection run after it. A genuine same-intake
retry returns the original ID with no further writes. Different-intake
business duplicates (`unique_match`), single-versus-child conflicts,
authorization and eligibility are unchanged. PR #28's schema and child
command are untouched.

**Verified.** Both overlapping requests return the same ID. There is exactly
one slot-null load, one status event and one communication, the intake is
linked once, and the domain events are identical to a sequential control
create. A different-intake duplicate gets 409 with zero writes; an
unauthorized actor gets zero writes. Three repeated runs were stable.

### Evidence

- **First attempts.**
  - Reproduction at `1e128c7`: 5 of 11 remediation tests failed. These were
    P2-02, three weak-customer routing cases and the dispatcher-confirmed
    update.
  - The first fixed run failed three ways: CASE-008/009 still failed (the
    classification projection had stripped provenance); the checkpoint API
    test's unlabeled "authorized update" was blocked; and the P2-02 event
    comparison collided across aggregate types and stale events.
  - Each was corrected as described above.
- **Disposable PostgreSQL 16:** **204 passed, 3 deselected**. This covers all
  eleven CASE suites, PR #28 movement approval, EI-1A commands, the P1
  reproductions, the integration tests and the remediation tests.
- **Live browser to FastAPI:** **4 passed**, with teardown verified.
- **Backend:** **1,620 passed, 255 skipped**; compile PASS.
- **Web:** tsc and lint clean; vitest **96 passed**.
- **Canonical `scripts/certify_ei_prereq01.sh` (PostgreSQL 17):** exit 1. No
  Docker daemon is available here.

### Remaining findings

- **Weak-customer updates in the Web UI.** The Web inbox sends the parsed
  (weak) customer back as approved, so a CASE-008-style update from the Web
  UI is refused until a customer is confirmed. The Web UI has no
  customer-confirmation control; Streamlit and the API can supply one. This
  is by design (fail-closed) and needs a product decision.
- The 409 messaging UX finding, the P3 later-email draft reset and the
  no-Web-route child approval note above are unchanged.

## PR #29 customer-authorization remediation (2026-12-08)

Review at `1b5203610ec06a8b84726e7a591c94b7d480d438` returned HOLD on three
customer-evidence P2s. Only those three were remediated.

**Findings, all reproduced on `1b52036` (the adversarial tests returned 200
where they now return 409).**
1. *Echo authorization.* With weak (sender-derived) evidence, any
   `approved_fields.Customer`, including the parser echo the Web UI always
   sends, became the confirmed scope. A load whose customer equals the
   sender-derived value could be updated; a bare `Customer` field authorized
   an update.
2. *Order-dependent conflicting labels.* With `Customer: A` and
   `Customer: B`, whichever came first counted as verified, so the
   contradiction was ignored in both orders.
3. *Weak-customer creation.* A completed empty lookup (`no_match`) let first
   creation proceed on sender-derived or absent customer evidence, through the
   API and Streamlit paths.

**Existing mechanisms reviewed.** No existing mechanism gives independently
verifiable confirmation:
- the API draft edit lets any authorized dispatcher overwrite `customer`
  without recording an actor or evidence;
- the Streamlit draft save stamps only `dispatcher_confirmed_at`;
- the parser's draft merge also writes `customer`.

**Contract.**
- **Claims and status.** `CustomerEvidence` keeps every customer claim
  (value, source, method, verified) and assigns a status: `verified` (exactly
  one distinct explicit customer or document label), `conflicting` (two or
  more, in any order), `weak` or `none`.
- **Routing.** Unchanged for weak evidence: a single load matched by at least
  two exact identifiers is routed for review (`unverified_customer`), so
  CASE-008/009 behave as before. `conflicting_customer` never routes.
- **Authorization.** Create, update, link and child approval are authorized
  only by a verified label, or by a current server-side confirmation written
  by `confirm_work_item_customer`.
  - That command requires `WORK_ITEM_MANAGE` and is exposed as
    `POST /api/v1/work-items/{id}/confirm-customer`.
  - It is stored in the existing `dispatcher_actions` table
    (`work_item_customer_confirmed`); there is no schema change, and no other
    code writes it.
  - Each confirmation records the actor, role and every claim, and is bound
    to a SHA-256 fingerprint of the subject, body and claims. If the evidence
    changes, the confirmation is rejected as `customer_confirmation_stale`.
  - Confirming is refused when the labels conflict, or when the value
    contradicts a verified label (`customer_evidence_mismatch`).
- **Client input.** `approved_fields.Customer` can only contradict the
  authorizing customer (`customer_mismatch`), never supply it. Client flags
  are ignored.
- **Ordering preserved.** `conflicting_identifiers`, `lookup_unavailable`,
  `insufficient_evidence` and `ambiguous` are still reported before customer
  authorization. P1-01 and P1-02 are unchanged.

**Adversarial coverage** (`test_ei1a_customer_authorization.py`, real
parser, FastAPI and commands; every rejection asserts an unchanged
whole-table snapshot including `dispatcher_actions`):
- an echoed customer cannot update a same-named load or link;
- client confirmation flags are ignored;
- contradictory labels in both orders block update, link, confirmation and
  create, and never route;
- weak no-match creation is blocked on the API and Streamlit paths, and child
  approval needs a confirmation;
- a valid confirmation authorizes create, update and link, with audit rows;
- a confirmed customer cannot reach another customer's load or contradict a
  label;
- accounting gets 403 and anonymous gets 401, with zero writes;
- stale evidence is rejected and re-confirming succeeds;
- a lookup outage blocks even with a valid confirmation.

Five existing tests that relied on creating from unverified customers now
label or confirm their customer.

**Results.**
- **First attempt:** 212 passed, 3 failed. The three were:
  - two test-setup errors (the contradictory-label create step sent a
    different booking, so the identifier conflict correctly fired first);
  - weak child approval, blocked earlier by PR #28's ownership check (see
    below).
- **After correcting the tests, disposable PostgreSQL 16:** **215 passed, 3
  deselected**. This covers all eleven CASE suites (**49 passed**),
  movement approval, P1 reproductions, integration, remediation and
  adversarial tests.
- **Stability:** the adversarial and concurrency files passed **22 of 22**
  three times.
- **Live browser to FastAPI:** **5 passed**. New: a weak-customer Create Load
  is refused, then an authenticated API confirmation lets the same click
  succeed with one slotless load.
- **Backend:** **1,620 passed, 266 skipped**; compile PASS; `pip check`
  clean.
- **Web:** tsc and lint clean; vitest **96 passed**; `generated.ts`
  regenerated with the new contract only.
- **Canonical `scripts/certify_ei_prereq01.sh` (PostgreSQL 17):** exit 1,
  because no Docker daemon is available here.

**Confirmed findings, not fixed here.**
- *PR #28 ownership check versus weak customers.* Resolved by the approved
  reconciliation below.
- *Web UI.* There is no customer-confirmation control yet; confirmation is
  API-only. See EI-1A-WEB-01, which can now build on this server contract.
- *Unchanged and separate:* the mixed-null Inbox list (below, and draft PR
  #30), the later-email P3, and the 409 messaging UX.

## Child-approval ownership reconciled with customer confirmation (2026-12-08)

This follows the approved direction at `49b0d781baa16603f03338f79ddefaaa2647ffb0`.

**False rejection, reproduced.**
- *Setup:* a weak sender-derived customer (`"Example"`), a draft customer
  correctly set to `Gulf Coast Retail Distribution`, and a valid server-side
  confirmation of that customer.
- *Result:* `approve_container_movements` refused with "Intake ownership
  evidence differs from the confirmed draft".
- *Cause:* the PR #28 ownership check compared the raw parsed customer with
  the draft before any authority was considered.
- *Also affected:* the same check hid the real reasons for contradictory
  labels and lookup outages. On `49b0d78`, 5 of the 16 new regressions
  failed.

**Fix.** Ownership is reconciled, not removed.
- `resolve_customer_authority` in `application/work_items/email_matching.py`
  is now the single customer resolution shared by `require_email_load_match`
  and `approve_container_movements`, read under the intake row lock.
- For email intakes:
  - contradictory explicit labels block (`conflicting_customer`);
  - a verified label or a current confirmation must equal the draft
    customer;
  - without either, a weak value that differs from the draft is still
    rejected as an ownership mismatch, and the EI-1A guard rejects the
    unconfirmed or stale case.
- Booking-number ownership, and the parsed-customer comparison for non-email
  sources, are unchanged.
- So is everything else: request type, lifecycle, link checks, lookup-outage
  and identifier checks, lookup-free and write-free exact retries, four-child
  atomicity and stable slots.

**Confirmation storage review.**

| Property | Status |
|---|---|
| Actor binding | Records the actor, role and every claim. Reads now also require the recorded role to still carry `WORK_ITEM_MANAGE`, so a row written outside the command with another role is ignored. |
| Intake binding | Rows are looked up by `intake_id`. The evidence fingerprint now includes the intake ID, so a confirmation never applies to another intake. |
| Customer validation | Internal whitespace is collapsed and blank values rejected; values over 200 characters are rejected; the value is normalized before binding. |
| Evidence freshness | The SHA-256 fingerprint covers intake ID, subject, body, status and all customer claims. Any change makes the confirmation stale. |
| Concurrent confirmations | Serialized on the intake row lock, so IDs follow commit order and the latest committed confirmation wins. Approval reads it under the same lock. |

**Regressions** (`test_ei1a_child_customer_confirmation.py`, actual
commands, whole-table zero-write snapshots):
- *Positive:* a weak customer differing from the draft is resolved by a
  confirmation into four children with stable slots, direct provenance and
  the draft customer, and the retry is lookup-free and write-free. Missing
  customer evidence plus a confirmation approves. A whitespace-normalized
  confirmation approves.
- *Negative:*
  - an unconfirmed differing weak customer;
  - a confirmation that disagrees with the draft;
  - a verified label that disagrees with the draft (confirming it is also
    refused);
  - contradictory labels in both orders (confirmation and approval);
  - booking ownership with a valid confirmation;
  - stale confirmations (differing, and same-name);
  - an unauthorized confirmer;
  - forged rows (wrong role, other intake);
  - concurrent confirmations where the latest disagrees;
  - request type and lifecycle with a valid confirmation;
  - a lookup outage with a valid confirmation;
  - invalid customer values.

**Results.**
- **Reproduction on `49b0d78`:** 5 of 16 failed. **After the fix:** 16 of 16
  on the first run; 23 with the validation cases.
- **Disposable PostgreSQL 16:** **236 passed, 3 deselected**; all eleven
  CASE suites **49 passed**.
- **Stability:** confirmation, authorization, remediation and movement
  approval passed **155 of 155** three times.
- **Live browser:** **5 passed**.
- **Backend:** **1,620 passed, 287 skipped**; compile PASS.
- **Canonical PostgreSQL 17 wrapper:** exit 1 (no Docker daemon here).

## PR #29 customer master and load persistence remediation (2026-12-09)

The review of `bfae717` reproduced two failures on disposable PostgreSQL 17.
A customer absent from the master received an authoritative confirmation.
First creation after a valid confirmation could persist a null customer when
the request omitted its Customer field.

- Confirmation resolves the selection to exactly one `customers.company_name`
  row, ignoring case and whitespace. Missing and ambiguous names are rejected
  before the confirmation audit insert. The audit records the customer ID and
  canonical name. Reuse requires a unique current master match and, for new
  confirmations, the same customer ID. Legacy confirmations remain eligible
  when their names still resolve uniquely.
- The `customer_alias` type in company memory supplies AI context. It has no
  authoritative link to a customer record, so it grants no confirmation
  authority.
- The match guard returns the authorized customer under the intake lock.
  First email-originated single-load and child creation persist that value:
  the master spelling for a server-side confirmation or the verified claim
  for explicit evidence. A supplied Customer can contradict the authority
  but cannot replace it. Child draft ownership, booking identity, exact
  retries and the existing transaction boundaries still apply.
- Current-account revalidation for session tokens and confirmation authors
  remains a separate authorization finding. Web confirmation controls,
  the mixed-null queue in PR #30 and the later-email P3 remain separate.

**Local verification.** Both original probes failed on the reviewed HEAD.
First remediation runs on disposable PostgreSQL 17 passed: canonical
prerequisite 130 passed (3 deselected), all eleven CASE suites 49 passed,
broader certification 266 passed (3 deselected), focused customer and
concurrency tests 48 passed, and live browser 5 passed. Backend regression
passed with 1,620 passed and 292 skipped. TypeScript, ESLint and all 96
frontend unit tests passed. Rejected confirmation and create tests compared
whole-table snapshots including the confirmation audit. Scoped local PASS
for both fixes. Overall EI-1A and Web readiness remain HOLD.

## PR #29 review: customer identity and stale-session remediation (2026-12-09)

Review at `3fc87a48e057f87cdd6955d5c67bcceba7a2ebd1` returned HOLD on two P2s.
Only those two were remediated.

### P2-01: Unicode customer identity collision

**Defect.**
- Python `customer_key` used `str.upper()`, which turns `ß` into `SS`.
- The customer-master query compared that key with PostgreSQL
  `upper(company_name)`, which leaves `ß` unchanged.
- So selecting "Straße Logistics" matched only "Strasse Logistics", silently
  binding the wrong master ID. The resolved name was then persisted on single
  and child loads.

**Further collisions from the same mix of normalizations.**
- Straße and Strasse labels collapsed into one "verified" customer instead of
  conflicting.
- A Straße confirmation was scoped onto the Strasse customer's load.
- A Strasse draft passed ownership against a Straße confirmation.
- Canonically equivalent NFD input was not found.
- NFC/NFD duplicate master records were not reported as ambiguous.
- A non-ASCII case variant bound silently.

**Identity contract.**
- **Authority.** The customer-master ID is the authority. Confirmations store
  it and are resolved strictly by that ID (`get_customer`), never by
  re-matching a stored name. The record's current canonical `company_name` is
  the name that authorizes and is persisted on single and child loads.
- **Selection.** Selecting a customer happens entirely in PostgreSQL
  (`find_customer_matches`). One SQL key expression is applied to both the
  stored name and the raw typed value: `normalize(…, NFC)`, whitespace
  collapsed and trimmed, and ASCII-only case folding via `translate`.
  - No Python pre-normalization feeds identity.
  - Zero matches gives `customer_not_found`; two or more give
    `customer_ambiguous`.
- **Comparisons against a confirmed customer** (approved `Customer`, draft
  customer) also run in PostgreSQL against the record's ID
  (`customer_matches_record`).
- **Python-only comparisons.** Names that never leave Python (labels, draft
  against verified label, load scoping) use the single
  `customer_identity_key`, with the same rules.
- **What is preserved and what is excluded.**
  - ASCII case and whitespace variants still match.
  - Canonically equivalent Unicode (NFC/NFD) matches.
  - Compatibility forms (NFKC, such as ligatures) and non-ASCII case variants
    do not. They fail closed with `customer_not_found` rather than risk a
    locale-dependent or multi-character case collision.
- **Unchanged.** Isolation, ownership, idempotency, routing and P1
  protections are unchanged; earlier confirmations without a `customer_id`
  are unconfirmed.

### P2-02: stale session creates a new confirmation

**Defect.** Session tokens are signed with the role at issue time and
checked statelessly for 12 hours. `confirm_work_item_customer` trusted that
role, so a disabled or demoted dispatcher could still record a new
authoritative confirmation.

**Fix.**
- The command share-locks and re-reads the caller's current `app_users` row
  (`user_repo.lock_current_account`) inside its transaction.
- It refuses (403, zero writes) unless the account exists, is active and its
  current role carries `WORK_ITEM_MANAGE`.
- The audit row records the current database role.
- A concurrent disable or role change waits on the row lock.

Service tokens and dev-mode actors have no account, so they cannot confirm.
The durable historical-confirmation policy is unchanged: a confirmation
recorded while authorized stays valid after a later account change.

### Evidence

- **Reproduction at `3fc87a4`** (18 new tests, UTF-8 PostgreSQL): **12
  failed**, all attributable to the two P2s. The first attempt also showed
  test-isolation failures, because `customers` is not in the harness reset
  set; the new file truncates it.
- **After the fix:** 18 of 18. The full certification first reported 17
  failures, all `AuthorizationError` from tests whose synthetic actors had no
  account. They now provision real active accounts through the harness's
  `ensure_app_user`.
- **Disposable PostgreSQL 16 (UTF-8, C.UTF-8):** **259 passed, 3
  deselected**. All eleven CASE suites gave **49 passed**.
- **Stability:** the identity, confirmation, authorization and remediation
  files passed **66 of 66** three times.
- **Authentication, session and permission tests:** **236 passed**.
- **Live browser:** **5 passed**.
- **Backend:** **1,620 passed, 310 skipped**; compile PASS.
- **Canonical PostgreSQL 17 wrapper:** exit 1. Docker Hub is blocked by the
  network allowlist (rechecked this session).
- **Correction to earlier evidence:** the authoring environment's earlier
  disposable clusters defaulted to `SQL_ASCII`. From this round on they are
  UTF-8, matching the `postgres:17` image, and the identity tests assert UTF-8.

## PR #29 review: load customer-ownership identity (2026-12-09)

Review at `299f6db9fc7cd5094598a08b3f7a247edea21be3` returned HOLD on one P2.

**Reproduction** (disposable PostgreSQL, UTF-8, `en_US.UTF-8`, matching the
`postgres:17` image's locale):
- *Setup:* customer A is `Harbor\u00a0Logistics` (nonbreaking space) and
  customer B is `Harbor Logistics`. Customer A is confirmed through
  `confirm_work_item_customer`, then B's load is updated without a client
  `Customer` field.
- *Result:* the update was **allowed (200)**, in both directions.
- *Same substitution elsewhere:* through link-load, the document-attachment
  guard, and three concurrent cross-customer updates (all 200). Contradictory
  A/B labels merged into one customer, and ambiguous legacy ownership was not
  detected.
- *Already safe:* child approval, whose confirmed-customer comparison already
  ran by ID in PostgreSQL.
- *Count:* 7 of the 21 new tests failed.

**Cause.** Target-load ownership was decided by `resolve_load_match`'s
scoping, which compares `loads.customer` with the authority using the Python
key. `str.split()` treats U+00A0 as whitespace, but PostgreSQL's
`[[:space:]]` (glibc) does not, so two distinct customer-master records became
interchangeable.

**Fix.** Ownership is decided at the command boundary, by customer-master
identity in PostgreSQL.
- **Ownership check.** `require_load_ownership` runs for every
  load-targeting mutation (update, link, document attachment). It runs after
  identifier, outage and ambiguity blockers and after customer authorization.
  - Loads store only a customer name, so the load's owner is resolved
    uniquely against the customer master (`load_customer_ownership`, row
    share-locked).
  - It is then compared by ID with the confirmed customer's master ID, or
    with a verified label's unique master record.
  - Ambiguous ownership gives `load_customer_ambiguous`; missing or
    unresolved ownership gives `load_customer_unresolved`; a different ID
    gives `customer_mismatch`. All are rejected with zero writes.
  - A label with no master record is compared by the PostgreSQL identity key.
- **Labels in PostgreSQL.** Comparisons between a label and another name
  (`authority_matches`) now use the PostgreSQL identity key
  (`same_customer_identity`). Contradictory labels are re-decided in
  PostgreSQL (`labels_conflict` over the raw label values now kept in
  `CustomerEvidence.verified_raw_names`), both at the guard and in the
  confirmation command.
- **No new rule.** No new normalization rule was introduced. The single SQL
  identity key decides every authoritative comparison. The Python key remains
  only for non-authoritative routing and pre-filtering, where it is a
  superset, so it can only add false rejections, never permit.
- **Unchanged:** child approval, canonical-name persistence, confirmations,
  matching, authorization and lifecycle.

**Documented behaviour (superseded 2026-12-10).** This round recorded that
the email-body extractor maps U+00A0 to a space, so an email NBSP label
"denotes the regular-space name". That was unsafe: when both spellings are
distinct customer-master records, the label named customer A but authorized
customer B. See *PR #29: raw customer-label evidence (2026-12-10)* below.

**Regressions** (`test_ei1a_customer_ownership.py`, 23, real FastAPI and
commands, whole-table zero-write snapshots):
- *Distinct master IDs:* NBSP vs space (both directions), Straße vs Strasse,
  and similar names with distinct IDs. Each covers the client `Customer`
  omitted, a contradictory client `Customer`, and link-load.
- *Same ID:* same-ID updates keeping the canonical name; canonically
  equivalent accents; an unaccented look-alike rejected.
- *Legacy ownership:* ambiguous (a later duplicate identity), and
  missing/blank/unresolved.
- *Labels:* a verified label against another customer's load and against its
  own; NBSP and space labels conflicting; email NBSP canonicalization.
- *Confirmation and outage:* stale confirmation then re-confirmation; lookup
  outage.
- *Other paths:* document-attachment guard; child approval (other space
  variant rejected, same ID approves; exact retry lookup-free and
  write-free).
- *Concurrency:* concurrent cross-customer updates all rejected; concurrent
  same-customer updates converge.

**Results.**
- **First attempt at `299f6db`:** 7 failed, as above.
- **After the fix:** 21 of 21, then 23 of 23 with the document-label cases.
  The email-NBSP cases were rewritten to persisted document labels after
  confirming that the extractor canonicalizes NBSP.
- **Disposable PostgreSQL 16, en_US.UTF-8:** **282 passed, 3 deselected**;
  all eleven CASE suites **49 passed**.
- **Stability:** the ownership, identity, confirmation, authorization and
  remediation files passed **89 of 89** three times.
- **Authentication, session and permission tests:** **236 passed**.
- **Live browser:** **5 passed**.
- **Backend:** **1,620 passed, 333 skipped**. One mocked unit test now stubs
  the two ownership repository reads.
- **Canonical PostgreSQL 17 wrapper:** exit 1 (Docker Hub is blocked by the
  network allowlist).

## PR #29: raw customer-label evidence (2026-12-10)

Investigation from `8f8cc42ec9848804e80156498a73a678bdd28406` of the
email-body NBSP normalization recorded above, through the real path: an
RFC 822 message decoded by the harness, `sync_operations_email_engine`,
extraction, classification, then the FastAPI commands.

**Normalization points.** Three layers change customer-label characters
before any identity decision:
- `email_parser._normalize_text` maps U+00A0 to a space, and dashes to `-`,
  so `order_intake.raw_text` is stored already normalized.
- `operations_field_service._clean` maps U+00A0 to a space and collapses
  Python `\s`, which includes U+2007 (FIGURE SPACE) and U+202F (NARROW NBSP).
- PostgreSQL `[[:space:]]` (glibc `en_US.UTF-8`) collapses U+2003 (EM SPACE)
  but **not** U+00A0, U+2007 or U+202F.

So `Harbor Logistics`, `Harbor Logistics` and
`Harbor Logistics` are distinct customer-master identities, but an email
label in any of them reached the authority decision as `Harbor Logistics`.

**Reproduction** (disposable PostgreSQL 16, `en_US.UTF-8`; the new tests run
against an unmodified `8f8cc42` worktree; 8 failed, 10 passed):
- *Cross-customer update:* customers A (`Harbor<NBSP|U+2007|U+202F>Logistics`)
  and B (`Harbor Logistics`). An email labelled `Customer: <A>` updated B's
  load: **200**, warehouse written. Reproduced for all three characters.
- *Wrong owner on create:* creating from an A-labelled email persisted
  `loads.customer = 'Harbor Logistics'` (B) for all three characters.
- *Contradictory labels merged:* `Customer: <A>` plus `Customer: <B>` in one
  email was not treated as conflicting.
- *Child approval:* approving A-labelled child movements against B's draft
  did not raise.

Normalization could therefore authorize, and persist, a different
customer-master identity. **The defect is demonstrated.**

**Fix.** Raw evidence is kept alongside the normalized text, and identity is
decided from it. The parser and the classification text are unchanged.
- **Raw evidence preserved.** `email_parser.latest_message_raw_text` returns
  the latest message with only structural normalization (ZWSP removal and
  `<br>` to newline). It is line-aligned with the normalized text, and
  returns `None` when alignment fails.
  - `load_matching_service.raw_customer_label_evidence` runs the unchanged
    extractor on that text.
  - `FieldCandidate.raw_value` keeps the pre-`_clean` spelling beside the
    normalized `value`.
  - Ingestion stores the result as `parsed_data._customer_raw_evidence`,
    unless segmentation collapsed. `raw_text` stays the normalized
    classification text.
- **Labels carry both spellings.** `CustomerEvidence.verified_labels` holds
  (raw, normalized) pairs. Raw pairs replace normalized ones only when the
  normalized pool also has verified names, so routing is unchanged.
- **Authoritative resolution.** `resolve_label_identity` (in
  `application/work_items/email_matching.py`) resolves each label in
  PostgreSQL:
  - The raw spelling is tried first. The normalized spelling is tried only
    when the raw spelling names no master record.
  - A resolved label becomes the stable `customer_id` and its canonical name.
  - An unmastered label is identified by the SQL identity key.
  - Two identities give `conflicting`; an ambiguous match gives `ambiguous`.
  - A lookup failure gives `unavailable`.
- **Consumers.** Every authority path uses that result:
  - `resolve_customer_authority` carries `customer_id`, so ownership and
    `authority_matches` compare by master ID.
  - `labels_conflict` and `confirm_work_item_customer`: a confirmation must
    be the label's own master record, otherwise `customer_evidence_mismatch`.
  - Child movement approval also refuses on `customer_ambiguous` and
    `lookup_unavailable`.
- **Outage fails closed.** A customer-master lookup failure returns
  `lookup_unavailable` (409, zero writes) before any further query. Before
  this fix it would have escaped as a 500.
- **Fingerprint.** `evidence_fingerprint` now includes the label pairs.
  Confirmations recorded before this change read as stale and must be made
  again. This applies to QA data only; nothing is deployed.

**Permanent customer-identity invariants.**
1. **The customer-master ID is the identity.** Every authorization,
   ownership, confirmation and persistence decision compares
   `customers.id`, resolved in PostgreSQL. Names are compared only through
   the single SQL identity key (NFC, `[[:space:]]+` collapse, `btrim`,
   ASCII-only upper).
2. **Raw evidence decides; normalized text classifies.** Normalized text
   (`raw_text`, `FieldCandidate.value`, the Python `customer_identity_key`)
   may drive classification, routing and pre-filtering only. It must never
   be the sole input to an identity decision when the raw spelling exists.
3. **Normalization may only fall back, never move.** A normalized spelling
   is consulted only when the raw spelling names no master record. It can
   never replace a raw spelling that resolves.
4. **Distinct IDs never become interchangeable.** No transformation may
   cause two records with different `customers.id` to satisfy one
   authorization. Any new normalization layer needs a regression test with
   both spellings mastered as distinct records.
5. **Contradiction and ambiguity block.** Labels resolving to two
   identities are `conflicting_customer`. A spelling matching two master
   records is `customer_ambiguous`. Neither routes or writes.
6. **Outages fail closed.** A failed customer-master or load lookup is
   `lookup_unavailable`, never "no record".
7. **The Python key is a superset only.** `customer_identity_key` may
   merge identities PostgreSQL keeps distinct (it may add false rejections,
   never permissions). It must not be used to authorize.
8. **Provenance decides how far a label can be trusted** (added
   2026-12-11). A label's original spelling is kept at ingestion, U+200B
   included. A label whose original spelling was lost cannot authorize on
   its own; it needs dispatcher confirmation. On a historical record, only
   normalized text survives, so a label authorizes only if exactly one
   customer-master record could have produced it. Provenance markers count
   only when written under the current contract version
   (`_customer_provenance_version`, `CUSTOMER_PROVENANCE_VERSION`); older
   markers are revalidated, never trusted. Losing the email's raw spelling
   downgrades only the email labels: document labels still decide, and the
   downgraded labels still limit confirmation. *Round 4:* provenance is
   kept per evidence source. An email label without established original
   spelling never establishes identity, however many customer-master
   records match it today; it only limits confirmation. Document labels
   are trusted per attachment (current contract version, or revalidated
   against the attachment's persisted source text).
11. **Customer-master changes are serialized with customer authority**
   (round 6 design, replacing round 5).
   - Every Inbox command decision holds one customer-master advisory lock
     SHARED, from right after its intake row lock to commit
     (`lock_customer_master`).
   - Customer-identity writes need it EXCLUSIVE. A statement trigger only
     tries the lock and never waits (SQLSTATE 55P03, retryable).
     Application writers wait for it, bounded, before their first row
     lock.
   - Only a historical attachment preview whose stored, untrimmed value is
     shorter than 1,800 characters is complete source evidence.
12. **Enforcement integrity** (round 7). Before reading any customer record,
   every customer-authorized command:
   - locks `customers` in ROW EXCLUSIVE mode, held to commit, which blocks
     disabling, dropping or recreating the guard trigger and TRUNCATE;
   - verifies the guard in its own transaction: the trigger exists, is
     enabled ALWAYS, has the expected events and column, and runs the
     unmodified function (`require_customer_master_guard`).

   Drift refuses the action as `customer_master_guard_unavailable` with zero
   writes. TRUNCATE of `customers` is revoked from every role.
10. **Confirmations are revalidated at every command** (round 4). The
   confirmed record must still exist and still be a customer the current
   evidence could denote (`confirmation_ineligibility`, shared by the
   confirm command and `resolve_customer_authority`). Otherwise the
   confirmation is `customer_confirmation_stale`.
9. **Every trustworthy claim joins one decision.** Email labels and
   document labels from persisted attachments form a single evidence pool.
   `resolve_customer_authority` decides it for the command guard, Inbox
   routing and the detail API's `allowed_actions` alike
   (`email_load_action_state`). For a matched load, the detail API's
   actions run the command guard's own decision (`_email_load_decision`)
   against the load's current owner and identifiers.

**Regressions** (`test_ei1a_raw_customer_evidence.py`, 19 tests, real email
ingestion through `sync_operations_email_engine` and the FastAPI commands,
whole-table zero-write snapshots):
- *Unicode whitespace:* NBSP, FIGURE SPACE and NARROW NBSP. For each, an
  A label cannot update B's load, A's own load updates, and creation
  persists A.
- *Typographic NBSP:* still matches when only the regular-space record
  exists. EM SPACE is one identity (PostgreSQL collapses it).
- *Case and accents:* ASCII case matches; a non-ASCII case difference
  (`Ölwerk`/`ölwerk`) is distinct; NFD equals NFC; an unaccented look-alike
  is distinct.
- *Compatibility characters:* a ligature is distinct (no NFKC).
- *Contradictory labels:* NBSP and space conflict when both are mastered,
  and agree when only one record exists.
- *Child approval:* uses the raw-label identity.
- *Outage:* a customer-master lookup outage blocks update and create with
  `lookup_unavailable`.

The ingestion helper asserts that each label's raw spelling is stored in
`_customer_raw_evidence`. Fixture subjects use a letters-only token,
because a mixed hex token can be extracted as a reference number. That
existing behaviour made early runs intermittently `conflicting_identifiers`.

**Results.**
- **First attempt at `8f8cc42` (new tests):** 8 failed, as above.
- **After the fix:** 19 of 19, three consecutive runs (18 of 18 six times
  before the outage test was added).
- **Disposable PostgreSQL 16, `en_US.UTF-8`:** **301 passed, 3 deselected**,
  twice. All eleven CASE suites: **49 passed**.
- **Customer-identity family** (raw evidence, ownership, identity, child
  confirmation, authorization, remediation): **108 passed**.
- **Authentication, session and permission tests:** **256 passed, 27
  skipped**.
- **Live browser:** **5 passed**.
- **Backend:** **1,620 passed, 352 skipped**. One mocked unit test now also
  stubs `get_customer`.
- **Canonical PostgreSQL 17 wrapper:** exit 1 (no Docker daemon; Docker Hub
  is blocked by the network allowlist).

## Integration of master `99e965b` (PR #30) into PR #29 (2026-12-11)

PR #30 (WEB-INBOX-01: exact BIGINT identifiers and command validation) was
certified and squash-merged to master as
`99e965b521f0248039b3f8e2bd76fe1984600921`. This merge brings it into PR #29
(`feat/ei1a-movement-integration`, checkpoint
`6e481195d8f879c8ccfa02b41bd4925ef264224c`) without rewriting history.
- Merge base: `566abb0`. Master's only new commit is `99e965b`.
- Merge: a `--no-ff` merge commit. The checkpoint stays as its first parent;
  a local tag `pr29-checkpoint-6e48119` was also recorded.

**Conflicts.**
- *Textual (1):* `docs/architecture/SESSION_HANDOFF.md`. Both branches had
  added top-level sections. Both are kept in full: master's WEB-INBOX-01
  section first, then PR #29's EI-1A section.
- *Auto-merged, reviewed by hand (5):* `api/routers/work_items.py`,
  `api/schemas/work_items.py`, `services/load_matching_service.py`,
  `services/operations_inbox_service.py` and `web/lib/api/generated.ts`.
  - The four service helpers carry master's bounded, exact `int_or_none`.
  - PR #29's raw-label evidence, label identity, ownership and the seven
    `require_email_load_match` call sites match the checkpoint.

**Semantic resolution (integration only, no new behaviour).**
- *`POST /work-items/{id}/confirm-customer` follows the Web Inbox ID
  contract.* PR #29 added this route with a plain `work_item_id: int` and
  `ConfirmCustomerOut.work_item_id`/`confirmation_id` as JSON integers.
  Master requires every Web Inbox work-item route to validate its path ID
  (`BigIntIdIn`: 422 for non-canonical or out-of-range values, before any
  command) and to return BIGINT IDs as decimal strings (`BigIntIdOut`).
  `confirmation_id` is `dispatcher_actions.id` (`bigserial`).
- *`web/lib/api/generated.ts`* is regenerated from the merged API (never
  hand-merged); the confirm-customer IDs are now `string`.

**Test adaptations** (fixtures and assertions only; no safeguard weakened):
- *`test_ei1a_commands.py`:* reads the created `load_id` as the decimal
  string the contract returns, and compares the retry as a string.
- *`test_work_item_bigint_ids.py`:* PR #30's update and link mutation tests
  used bare synthetic emails. PR #29's guard correctly refused them
  (`insufficient_evidence`).
  - They now carry legitimate EI-1A evidence: a customer-master record, the
    customer labelled in the email, loads owned by it with distinct
    PR #29-format bookings, and the email naming the target's booking.
  - Fixed subjects avoid hex tags being read as references, which gave
    intermittent `conflicting_identifiers`.
  - The snapshot now compares complete rows of `loads`,
    `load_communications`, `order_intake`, `operations_cases` and
    `dispatcher_actions`.
  - New: `test_exact_but_wrong_target_is_refused_by_the_email_load_guard`.
    An exact neighbour ID (same owner, different booking) is refused by
    update and link with zero writes. Both safeguards act together.
- *`web_inbox_browser_seed.py`:* the browser update and link rows carry the
  same evidence.
- *`web-inbox-nullable-live.spec.ts`:* tests 2 and 5 record response bodies
  from the start of the test, instead of registering `waitForResponse`
  just before an action.
  - On the merged tree those waits intermittently missed a response that
    had already rendered (timeout), or read a discarded body ("No data
    found for resource").
  - Every content assertion is unchanged. Web application code is
    identical to master.

**Safeguards verified present after the merge.**
- *PR #30 (exact identifiers):*
  - decimal-string Web Inbox IDs and strict boundary validation (no `-0`);
  - exact SQLAlchemy rows for the list queries;
  - bounded, non-throwing service helpers;
  - the `_supplied_bigint_id` command validator (missing values unlink,
    NumPy temporal values rejected);
  - client `parseEntityId` and canonical realtime invalidation.
- *PR #29 (customer identity and ownership):*
  - raw customer-label evidence and label identity resolved in PostgreSQL;
  - load ownership by customer-master ID;
  - the current-account recheck;
  - fingerprinted confirmations;
  - movement identity and idempotency.

**Results** (disposable PostgreSQL 16, `en_US.UTF-8`):

| Check | Result |
|---|---|
| First certification attempt on the merged tree | **3 failed**, 434 passed (the string contract in `test_ei1a_commands`; two PR #30 mutation tests refused by the EI-1A guard) |
| All disposable-PostgreSQL suites (both PRs) after adaptation | **438 passed, 3 deselected**, two runs |
| Eleven Inbox CASE suites | **49 passed** |
| BIGINT/nullable ID file | **18 passed**, six runs |
| EI-1A live browser (`ei1a-integration-live.spec.ts`) | **5 passed**, three runs |
| Web Inbox live browser (`web-inbox-nullable-live.spec.ts`) | first attempt 3 failed (2 refused by the guard, 1 timing); after adaptation **5 passed**, four runs |
| Authentication, session and permission tests | **256 passed, 27 skipped** |
| Full backend | **1,757 passed, 475 skipped** |
| Web | tsc and eslint clean; vitest **122 passed**; `api:generate` reproducible |
| PostgreSQL 17 wrapper | exit 1, no Docker daemon |

**Compatibility.** `confirm-customer` responses now carry `work_item_id`
and `confirmation_id` as strings, and its path ID is validated. No in-repo
client consumes the route yet (the Web confirmation UI is EI-1A-WEB-01).

**Remaining EI-1A remediation and findings (unchanged by this merge).**
- *EI-1A-WEB-01:* the Web customer-confirmation UI. It must use the
  decimal-string IDs (`EntityId`) for work items and confirmations.
  **Implemented 2026-12-20 (draft PR, see SESSION_HANDOFF.md):** a
  read-only `GET /work-items/{id}/customer-confirmation` built from
  `resolve_customer_authority`, `resolve_label_identity` and
  `confirmation_ineligibility`, plus the Inbox Customer panel. The live
  browser spec now confirms through the panel. P2 closure (2026-12-21):
  selections bind the customer ID, the observed confirmation revision and
  the evidence fingerprint; the read path rechecks the current account;
  identical retries are idempotent. Final closure (2026-12-21): the
  selection is mandatory - there is no name-only confirmation.
- *Certification:* the canonical PostgreSQL 17 wrapper cannot run here (no
  Docker daemon). These runs used disposable PostgreSQL 16.
- *P3 (separate):* a later email resets an approved draft's state.
- *UX (P3):* the Web Inbox shows every 409 as a generic conflict message.
  Since EI-1A-WEB-01, customer-authority refusals say what to do next;
  other 409s still use the generic message.
- *Carried from PR #30 (separate):*
  - the pre-existing `1e309` HTTP 500 in the shared 422 envelope;
  - numeric IDs in the Loads, Dispatch and realtime APIs;
  - the remaining repository float helpers;
  - the Streamlit record set (`read_df`);
  - duplicate React key warnings on the Loads surface with adjacent BIGINT
    fixtures (reported by independent review).

## PR #29: independent review findings reconciled (2026-12-11)

Five findings from the independent review of
`6e481195d8f879c8ccfa02b41bd4925ef264224c`, re-tested on the
master-integrated HEAD `350bee054b93dc9e1fdb43dd081662abfdba1367`. Each was
reproduced through real email ingestion (`sync_operations_email_engine`) and
the FastAPI commands on disposable PostgreSQL 16 (`en_US.UTF-8`), with
synthetic records. **All five were still open; all five are now closed.**

*Round 2 (same day):* review of `5e1c683` confirmed F3 and F5 closed and
returned F1, F2 and F4 as HOLD. See "PR #29: review round 2" below.
*Round 3 (2026-12-12):* review of `c6f8cb0` again returned F1, F2 and F4 as
HOLD. See "PR #29: review round 3" below.
*Round 4 (2026-12-12):* review of `241e9e7` closed F4 and kept F1 and F2
open. See "PR #29: review round 4" below.
*Round 5 (2026-12-12):* review of `c2ff6c4` returned HOLD on F1
(customer-master TOCTOU) and F2 (historical attachment preview). See
"PR #29: review round 5" below.
*Round 6 (2026-12-12):* review of `16327cd` returned HOLD on F1 (round-5
lock deadlock), F2 (preview trimmed before the completeness check) and the
migration. See "PR #29: review round 6" below. The round-6 design
**replaces** the round-5 migration and needs owner approval.
*Round 7 (2026-12-12):* EI1A-F1-ENFORCEMENT: guard integrity and
TRUNCATE. See "PR #29: review round 7" below. It adds a migration that
needs owner approval.
*Round 8 (2026-12-12):* EI1A-MIGRATION-ACL: the hardening migration failed
with 2BP01 on delegated TRUNCATE grants. It is now dependency-safe. See
"PR #29: review round 8" below.

| Finding | At `350bee0` | Now |
|---|---|---|
| F1 Security banner vs raw evidence | Inline banner: no raw evidence stored; an A label updated B's load (200) | **CLOSED** |
| F2 Raw email vs document customer claims | Document naming A authorized B's load | **CLOSED** |
| F3 Concurrent same-load updates | Deadlock; one command 400 `COMMAND_FAILED` | **CLOSED** |
| F4 Contradictory labels routed as actionable | A+B labels: matched B's load, "Existing Loads", `update_existing_load` offered | **CLOSED** |
| F5 Ownership lookup outage classification | 400 `COMMAND_FAILED` with the driver message | **CLOSED** |

Here A is `Harbor<U+00A0>Logistics` and B is `Harbor Logistics`, which are
distinct customer-master records in PostgreSQL.

**F1: security banner interference with raw customer evidence.**
- `extract_latest_email_body` drops "CAUTION: This email originated from
  outside…" lines. `latest_message_raw_text` required the latest message
  to be a contiguous run of body lines, so a banner *inside* it (between
  lines or after the label) failed alignment and returned `None`.
- Ingestion then stored no raw evidence, and identity fell back to the
  normalized labels: the original NBSP substitution.
- *Fix (two layers):*
  - Alignment skips security-banner lines, and only those. The pattern is
    shared with `_drop_security_banners`.
  - When raw evidence is not stored and the body contains characters
    normalization changes (non-ASCII whitespace, en/em dash), ingestion
    sets `parsed_data._customer_raw_evidence_unavailable`. `customer_evidence`
    then treats email labels as **weak**: a dispatcher confirmation is
    required, and they never authorize on their own. ASCII-only bodies are
    unaffected, because their normalized labels equal their raw labels.

**F2: conflicting raw email and document customer claims.**
- The guard compared only the normalized `approved_fields["Customer"]`.
  A document's own label `Harbor<NBSP>Logistics` normalizes to
  "Harbor Logistics", so it passed as B.
- Separately, `customer_evidence` let ingestion-time raw email evidence
  replace *every* verified label, including document-source labels.
- *Fix:*
  - `require_supplied_customers_match` resolves every supplied customer
    claim raw-first in PostgreSQL, like email labels: the approved
    `Customer` plus each verified `Customer` candidate the fields carry.
    The claims must name exactly the authorizing customer; otherwise
    `conflicting_customer`, `customer_ambiguous`, `customer_mismatch` or
    `lookup_unavailable`. Supplied claims can only refuse, never authorize.
  - Raw email evidence now replaces only `email_subject`/`email_body`
    labels; other-source labels are kept beside it.
  - `VERIFIED_CUSTOMER_METHODS` is now public (it was module-private), so
    the guard uses the same method set.

**F3: concurrent updates to the same load deadlocked.**
- `load_customer_ownership` share-locked the load (`FOR SHARE`). Two
  commands on one load both held it, then each needed a stronger lock to
  write, and PostgreSQL aborted one as a deadlock. It surfaced as a 400.
  The aborted transaction rolled back in full, so state was not corrupted,
  but the command failed spuriously and was misreported.
- *Fix:* the ownership check takes `FOR NO KEY UPDATE`, the lock the
  following UPDATE needs. The second command waits for the first to commit
  and then proceeds. Its only caller is the mutation guard.

**F4: contradictory customer labels routed as actionable existing-load
matches.**
- At ingestion, `resolve_load_match` ran without a connection and scoped
  customers by the Python key, which merges A and B. The guard, which
  resolves labels in PostgreSQL, would refuse, but routing offered the
  update.
- *Fix:* after storing raw evidence, ingestion resolves the explicit
  labels with the guard's own `resolve_label_identity`. On `conflicting`,
  `ambiguous` or `unavailable` (a failed lookup is never a clean result),
  it clears `matched_load_id`, routes to "Review", flags review, and
  records `parsed_data._customer_identity_review`. The manual `link_to_load`
  stays offered for unmatched items, and the guard refuses it with
  `conflicting_customer`.

**F5: ownership-lookup outage classification.**
- `require_load_ownership`'s lookups (`load_customer_ownership`,
  `resolve_customer_id`, `same_customer_identity`) had no outage handling.
  A database failure surfaced as 400 `COMMAND_FAILED` carrying the internal
  message.
- *Fix:* a failure in any of them raises 409 `lookup_unavailable`, before
  any write.

**Invariants upheld.**
- Conflicting customer evidence (email, document or both) cannot
  authorize.
- Missing trustworthy evidence (unalignable raw spellings) cannot silently
  establish authority.
- Refused commands write nothing (complete snapshots).
- Concurrent commands on one load serialize.
- Lookup outages are never no-match results, at the command or at
  ingestion.
- The PR #30 exact-ID safeguards and the earlier PR #29 customer-authority
  protections are unchanged.

**Regressions** (`tests/integration/operations_inbox/test_ei1a_review_findings.py`,
19, complete snapshots of loads, status events, intakes, drafts, documents,
communications, domain events, dispatcher actions, customers and users):
- *F1:* four banner placements (top, between lines, after the label,
  several), each refusing B's load and updating A's own; forced alignment
  failure refuses both until confirmation; ASCII-only control.
- *F2:* email B with document A (`conflicting_customer`); email A with
  document B (`customer_mismatch`); contradictory labels in one document;
  two consistent-document controls (agreeing, and a typographic NBSP when
  only B is mastered); a persisted document label kept beside raw email
  evidence.
- *F3:* two concurrent updates held after the ownership check both return
  200, serialized, with two communication rows.
- *F4:* A+B labels route to Review with no match and no
  `update_existing_load`, and the link is refused; a single-label control
  still routes to the existing load; an identity-lookup outage at
  ingestion routes to Review.
- *F5:* an outage in each of the three ownership lookups returns
  `lookup_unavailable` with zero writes.

| Check | Result |
|---|---|
| New regressions at `350bee0` | **13 failed**, 6 passed (the controls, plus a top banner and email-A/document-B, which already behaved) |
| After the fixes | **19 passed**, four runs |
| Combined disposable-PostgreSQL certification (both PRs) | **457 passed, 3 deselected**, three runs |
| Eleven Inbox CASE suites | **49 passed** |
| Live browser: EI-1A and Web Inbox | **5 passed** each, two runs |
| Authentication, session and permission tests | **256 passed** |
| Full backend | **1,757 passed, 494 skipped** |
| Web | tsc and eslint clean; vitest **122 passed**; `api:generate` unchanged |
| PostgreSQL 17 wrapper | exit 1, no Docker daemon |

**Still open (unchanged):**
- EI-1A-WEB-01, the Web confirmation UI (not started, per instruction);
- the PostgreSQL 17 wrapper;
- the later-email P3 and the 409 UX P3;
- the separate items carried from PR #30.

## PR #29: review round 2, F1, F2 and F4 (2026-12-11)

The independent review of `5e1c68387d3bc0ce1057c2b9ee3e6d7c378c68fd`
confirmed master integration, F3 (concurrency) and F5 (lookup outages) as
closed, and returned **HOLD** on F1, F2 and F4.

**Method.** Every reproduction and regression uses **genuine MIME
ingestion** (`tests/integration/operations_inbox/mime_ingest.py`).
Production `email_client._fetch_recent_emails` fetches the raw RFC 822
message from a fake IMAP connection and decodes it with production
`get_email_body`/`get_email_attachments`; the unchanged
`sync_operations_email_engine` then ingests it. Only the network is
replaced. Disposable PostgreSQL 16 (`en_US.UTF-8`), synthetic records.

**Reproduction at `5e1c683`:**

| Case | Result |
|---|---|
| F1: label `Harbor<U+200B>Logistics` (A), booking of `HarborLogistics` (B) | Raw evidence stored as `HarborLogistics` (the structure-only pass deleted U+200B). **Update of B's load: 200.** |
| F1: historical normalized-only record, A (`Harbor<NBSP>Logistics`) and B (`Harbor Logistics`) both mastered | **200.** Authority silently granted on an ambiguous record. |
| F2: email names B; attachment `delivery_order.txt` names A (NBSP) | Document claim persisted on the attachment and ignored. **Update: 200.** |
| F2: email names B; attachment names "Globex Freight" | Intake `Customer` became "Globex Freight", yet **update: 200.** |
| F4: sender-only (weak) evidence with a routed load | `update_existing_load` **exposed** while the command refused (`customer_unconfirmed`). |
| F4: label A routed to B's load (classifier scopes by normalized labels) | Actionable "Existing Loads" match on a load the authority does not own. |

### One shared evidence-resolution contract

There are no parallel algorithms. The evidence pool and its provenance feed
`resolve_customer_authority` (the command guard's decision). That decision
then feeds `email_load_action_state`, which adds load ownership, for
routing and capability hints.

- **Provenance** (`CustomerEvidence.provenance`, `evidence_provenance`):
  - `raw`: ingestion stored `_customer_raw_evidence`, or
    `_customer_raw_evidence_equivalent` (the body has no identity-sensitive
    character, so normalized spellings are the originals).
  - `unavailable`: `_customer_raw_evidence_unavailable`. Email labels are
    weak and need confirmation.
  - `normalized_only`: a historical record without markers.
  - `structured`: a legacy caller with no text.
- **Evidence pool:** email-text candidates, persisted `_field_candidates`,
  and the document-source `Customer` candidates of every persisted
  attachment (`attachment_customer_candidates`, under
  `_operations_attachments` and `_operations_pdf_attachments`).
- **Label identity** (`resolve_label_identity`):
  - Labels are resolved raw-first in PostgreSQL, as before. Conflicts and
    ambiguity decide first, whatever the provenance.
  - For `normalized_only` evidence, a label that could be normalizer output
    is checked against every customer-master record sharing its
    `normalized_label_key`. If more than one could have produced it, the
    result is `unverifiable` (with the candidate IDs).
  - A label still containing an identity-sensitive character is evidently
    original and is not checked.
- **Authority** (`resolve_customer_authority`): `unverifiable` takes the
  dispatcher-confirmation path, with basis `customer_provenance_unverified`.
  `confirm_work_item_customer` accepts only one of the candidate records.
- **Action state** (`email_load_action_state`): `authorized`, `not_owner`,
  `needs_confirmation` or `blocked` (`conflicting_customer`,
  `customer_ambiguous`, `lookup_unavailable`). It uses a non-locking
  ownership read (`require_load_ownership(..., lock=False)`), so F3's
  `FOR NO KEY UPDATE` stays on the command path only.

### F1: raw customer provenance (CLOSED)

- `_normalize_structure_only` no longer deletes U+200B. It applies only the
  `<br>` line change, so raw lines stay aligned and every original
  character survives.
- Raw labels carry their normalized spelling (`normalize_label_text` plus
  the extractor's clean-up) for the certified fallback: a raw spelling
  naming no master record may fall back to its normalized spelling.
- `raw_evidence_required` now also flags U+200B.
- Verified characters: U+200B, U+00A0, U+2007, U+202F and U+2013. In each
  case the label keeps its own customer, B's load is refused, and A's own
  load updates.
- Historical records:
  - **adequate provenance** (one possible master record) keeps its
    authority;
  - **ambiguous provenance** needs renewed dispatcher confirmation, limited
    to the candidate records, and is never silently authorized.
- *Behaviour change:* the earlier documented behaviour, that an email-body
  NBSP label "denotes the regular-space customer", is superseded. On a
  record without raw provenance, such a label needs confirmation. The test
  was renamed to
  `test_historical_email_body_nbsp_label_needs_dispatcher_confirmation`.

### F2: MIME attachment customer conflicts (CLOSED)

- **Trace:** MIME → `get_email_attachments` → `save_operations_attachment`
  (each attachment's own parse, including document `_field_candidates`
  with raw values) → `parsed_data._operations_attachments` (persisted) →
  `merge_saved_attachment_fields` (the document wins the `Customer` field)
  → the evidence pool (new) → routing, `allowed_actions` and every command.
- Email and document claims naming different customer-master records are
  `conflicting_customer`. They route to Review with no match, offer no load
  action, and update and link are refused with zero writes.
- Same-customer attachments, and a document label without an email label,
  authorize as before.

### F4: actionable routing (CLOSED)

- Ingestion routing uses `email_load_action_state`, the guard's own rules:
  - blocked or not-owner routes to Review with no matched load;
  - with no classifier match but a resolved authority, ingestion re-runs
    the exact-identifier match scoped to that customer
    (`resolve_load_match(..., confirmed_customer=...)`), so a raw-only
    distinction such as U+200B still routes to the customer's own load.
- The detail API offers `update_existing_load` only when the authority
  resolves and owns the matched load.
  - Blocked evidence offers no load action at all (no `create_load`).
  - Unconfirmed evidence keeps its routing hint, and offers update only
    after a valid dispatcher confirmation.
  - Manual link stays available and is refused by its command when
    evidence conflicts.

### Test-fixture fix (pre-existing)

The shared `_booking()` helpers generated `GCR-` plus six random hex
characters. About 1 in 700 had no digit (e.g. `GCR-BDCBAF`), which booking
validation correctly rejects, so a test intermittently saw
`insufficient_evidence`. All five copies now end in a digit (0 failures in
3,000 samples).

### Regressions

`test_ei1a_provenance_attachments_routing.py` (15, genuine MIME, complete
snapshots):
- *F1:* five identity-changing characters (own customer kept, other
  customer refused, own load updated); the U+200B typographic fallback;
  lost raw spelling never authorizes; an ambiguous historical record needs
  confirmation limited to its candidates, then updates; a unique historical
  record keeps authority.
- *F2:* an attachment naming the NBSP customer or another customer fails
  closed (routing, actions, update, link); a same-customer attachment and a
  document-only label authorize.
- *F4:* unconfirmed evidence offers no update until confirmation; a routed
  load owned by another customer is not actionable.

Updated:
- `test_ei1a_review_findings.py`: routing markers use the guard's basis
  names.
- `test_ei1a_customer_ownership.py`: the superseded NBSP expectation.
- A mocked unit-test stub now accepts `lock`.

| Check | Result |
|---|---|
| New regressions at `5e1c683` | **11 failed**, 4 passed (the controls) |
| After the fixes | **15 passed**; with round 1, **34 passed**, four runs |
| Combined disposable-PostgreSQL certification | **472 passed, 3 deselected**, two runs |
| Eleven Inbox CASE suites | **49 passed** |
| Live browser: EI-1A and Web Inbox | **5 passed** each, two runs |
| Authentication, session and permission tests | **256 passed** |
| Full backend | **1,757 passed, 509 skipped** |
| Web | tsc and eslint clean; vitest **122 passed**; `api:generate` unchanged |
| PostgreSQL 17 wrapper | exit 1, no Docker daemon |

**Compatibility.**
- Confirmations recorded before this change read as stale, because the
  evidence fingerprint now includes provenance, and records with
  attachments have new labels (QA data only).
- Historical records with ambiguous provenance need renewed dispatcher
  confirmation.
- HTML-only mail: production `get_email_body` strips tags and does not
  unescape entities (`&nbsp;` stays literal). That is unchanged and outside
  this scope.

**Still open (unchanged):**
- EI-1A-WEB-01 (Web confirmation UI; not started, per instruction);
- the PostgreSQL 17 wrapper;
- the later-email P3 and the 409 UX P3;
- the separate items carried from PR #30.

## PR #29: review round 3, F1, F2 and F4 (2026-12-12)

Review of `c6f8cb0d9316c098c79a4314169bfd845b239a6c` kept master
integration, F3 and F5 as passed or closed, and returned **HOLD** on F1, F2
and F4.

**Method.** The disposable database holds records written by earlier
PR #29 revisions next to records written by the current code.
`tests/integration/operations_inbox/legacy_ingest.py` runs genuine MIME
ingestion with an earlier revision's own code: a detached git worktree, run
in a subprocess against the same database. The current code then routes,
offers actions, confirms and mutates. Current-code records use
`mime_ingest.py`. The worktrees are removed after the module runs.

**Reproduction at `c6f8cb0`:**

| Case | Result |
|---|---|
| F1: label `Harbor<U+200B>Logistics` (A) ingested by round-1 code (`5e1c683`), booking of `HarborLogistics` (B) | The marker's "raw" value is `HarborLogistics`. The current code trusted it: `update_existing_load` offered, **update of B's load 200**. |
| F2: label `Harbor<NBSP>Logistics` plus a trailing line holding only U+200B, attachment naming A, booking of Globex's load. Ingested by `c6f8cb0`, and by the current code | Raw alignment failed (U+200B removal dropped a trailing line), so the email labels were marked unavailable. The downgrade discarded the attachment claim. **Confirming "Globex Freight": 200; update of Globex's load: 200.** |
| F4: email routed to B's load; the load's booking then changes | `allowed_actions` still offered `update_existing_load`; the command refused (`no_match`). |

### F1: legacy provenance (CLOSED)

- **Versioned contract.** Ingestion now writes
  `_customer_provenance_version = 2` with its markers
  (`CUSTOMER_PROVENANCE_VERSION`). Bump the version whenever raw capture or
  the identity-sensitive character set changes.
- **Older markers are "legacy".** That covers raw and "equivalent" markers
  without the current version, from any earlier revision. They prove nothing
  about the original spelling, so they are revalidated against the customer
  master:
  - A legacy label authorizes only if exactly one master record could have
    produced its normalized spelling.
  - Otherwise it is `customer_provenance_unverified`: the dispatcher must
    confirm again, and may only pick one of those records.
  - Unlike historical normalized-only records, a legacy label gets no
    "evidently original" exemption, because older capture dropped U+200B
    but kept U+00A0.
- **Original source material.** The original email body is not persisted
  (`raw_text` is the normalized latest message), so revalidation can use
  only the customer master. Attachment candidates keep their own raw
  spellings.
- **Results:**
  - A legacy record with one possible customer keeps its workflow.
  - A current record of the same email in the same database keeps
    customer A: B's load is refused and A's own load is updated.
  - Once the dispatcher reconfirms, a legacy record works again: A is
    eligible but does not own B's load, and a B confirmation authorizes B's
    load.
- **Behaviour change:** round-2 records (raw spellings correct but
  unversioned) also need renewed confirmation when ambiguous. This is QA
  data only; PR #29 was never merged.

### F2: attachment authority (CLOSED)

- **Alignment.** `latest_message_raw_text` now normalizes line by line, so
  a line holding only U+200B no longer breaks raw alignment. A fuzz run of
  80,000 synthetic bodies found no alignment failures, and no case where the
  raw latest message differed from the normalized latest message.
- **Document labels survive the downgrade.** When the email's raw spelling
  is lost, only the email labels are downgraded. Document labels from
  persisted attachments, with their raw spellings, stay verified evidence.
  - They decide the identity, constrain confirmation (`resolved` means
    confirmation must be that record), and drive routing and every command.
  - An email label whose Python key differs from a document's is
    `conflicting_customer` everywhere, with zero writes.
- **Without a document,** the downgraded email labels still limit
  confirmation. They resolve to `unverifiable` with the candidate master
  records their normalized spelling could be (basis
  `customer_provenance_unverified`), so an unrelated customer cannot be
  confirmed.
- **Routing.** Contradictory or ambiguous evidence now routes to Review even
  when the classifier routed no load. A lookup outage there changes nothing,
  since no load is matched.

### F4: allowed actions (CLOSED)

- `require_email_load_match` and `email_load_action_state` now share one
  decision, `_email_load_decision`:
  - customer authority;
  - exact-identifier match in that customer's scope;
  - supplied customer claims;
  - load ownership;
  - the match naming exactly the target load.
- The command calls it under the intake row lock, with `FOR NO KEY UPDATE`
  on the load owner (F3 unchanged). The detail API and ingestion routing
  call it with `lock=False` and no caller fields, as link and update do.
- New state `not_matched`: the persisted identifiers no longer name exactly
  this load.
- `update_existing_load` is offered only when the command would accept the
  target now.
  - A matched load that is not actionable offers close and an explicit link
    (manual review; the link command re-validates).
  - The create path keeps its authority-only hint, because its identifiers
    come from the booking draft.
- The EI-1A browser test P1-01 now asserts that the stale match is not
  offered, and that the manual link from the browser is refused with 409
  and zero writes.

### Regressions

`test_ei1a_round3_legacy_attachments_actions.py` (11 tests; records from
`5e1c683` and `c6f8cb0` next to current records; complete snapshots):
- *F1:* a legacy normalized marker cannot authorize the wrong customer;
  current records in the same database; reconfirmation; a legacy record
  with one possible customer; a round-2 marker is revalidated.
- *F2:* a round-2 alignment failure keeps the attachment claim (Globex and
  regular-space B cannot be confirmed; Globex's load is refused; A's load
  is updated); a current downgrade keeps document authority; a downgraded
  email contradicting the attachment fails closed (update, link and
  confirm); a downgrade without an attachment limits confirmation; a
  trailing zero-width line now aligns; attachment-only same-customer
  workflow.
- *F4:* a booking change suppresses update (update and link refused;
  update works again once the booking names the load); an owner change
  suppresses update.

`tests/test_ei1a_customer_provenance.py` (15 unit tests): provenance
versions, document-preserving downgrade, conflicts and alignment.

Updated tests:
- the lost-raw case now expects `customer_provenance_unverified`;
- the F3 concurrency hold now passes through the new `lock` argument;
- browser P1-01.

| Check | Result |
|---|---|
| New regressions at `c6f8cb0` | **8 failed**, 3 passed (the controls) |
| After the fixes | **11 passed**; unit tests **15 passed** |
| Combined disposable-PostgreSQL certification | **483 passed, 3 deselected**, two runs |
| Eleven Inbox CASE suites | **49 passed** |
| Live browser: EI-1A and Web Inbox | **5 passed** each, two runs |
| Authentication, session and permission tests | **256 passed** |
| Full backend | **1,772 passed, 520 skipped** |
| Web | tsc and eslint clean; vitest **122 passed**; `api:generate` unchanged |
| PostgreSQL 17 wrapper | exit 1, no Docker daemon |

F3 locking and atomicity, F5 lookup-outage handling, current-actor
authorization, movement idempotency and the PR #30 exact-ID safeguards are
unchanged; their suites are part of the combined certification.

## PR #29: review round 4, F1 and F2 with confirmation freshness (2026-12-12)

Review of `241e9e757886b9ff53a86ce56359e23f748663e0`:
- **Closed:** master integration, F3, F4 (stale-match validation) and F5.
- **Still open (P2):** F1 and F2, including confirmation freshness.

**Method.** Historical records are written by the actual older ingestion
code into the same disposable database (`legacy_ingest.py`), from two
revisions:
- `8f8cc42`, the parent of `a827826`: no raw provenance at all, and
  document candidates stored normalized with no `raw_value`;
- `5e1c683`: an unversioned raw marker that lost U+200B.

Current records use `mime_ingest.py`.

**Reproduction at `241e9e7`:**

| Case | Result |
|---|---|
| F1 rename (both revisions): label `Harbor<U+200B>Logistics`; A `Harbor<U+200B>Logistics` and B `HarborLogistics` mastered, so 409 at first; then A renamed to "Atlas Corp" | One matching record left, so the label was promoted. **Update of B's load: 200**, and `update_existing_load` offered. |
| F1 freshness: three candidate records; B confirmed; B (and its load) renamed to "Bravo Freight" | The confirmation was not revalidated. **Update: 200.** |
| F2 attachment-only (`8f8cc42`): document "Harbor<NBSP>Logistics" stored as "Harbor Logistics" | **Confirming B ("Harbor Logistics"): 200; update of B's load: 200.** |
| F2, unreliable email label plus document (`8f8cc42`) | **Confirming B: 200.** |

### F1: historical customer authority (CLOSED)

- **No authority from the current number of matches.** An email label
  without established original spelling (provenance `normalized_only`,
  `legacy` or `unavailable`) is never identity evidence, even when exactly
  one customer-master record matches it today.
  - It resolves to `unverifiable` with the records it could be now
    (`customer_provenance_unverified`).
  - Renames, additions and deletions change only who may be confirmed,
    never who is authorized.
  - The collision-count authority of rounds 2 and 3 is removed.
- **Independent evidence still decides.** A trusted label establishes
  identity: an email label of current raw provenance, or a document label
  (see F2).
- **Confirmation freshness** (`confirmation_ineligibility`, one function).
  The confirm command and `resolve_customer_authority` (every business
  command, read paths included) both check the confirmed record against
  the current evidence:
  - a trusted label requires that same record;
  - an unverified label requires one of its current candidates.

  A deleted or no-longer-eligible record makes the confirmation
  `customer_confirmation_stale`, with zero writes. Once the record is
  eligible again, the confirmation authorizes again. Exact retries of a
  valid command succeed.
- **Current records are unaffected.** Their raw labels decide as before;
  the same email from a historical revision needs confirmation.
- **Behaviour change:** every historical email record whose label alone
  used to authorize (one matching record, or an unversioned marker) now
  needs dispatcher confirmation. This supersedes the round-2 and round-3
  "one possible customer keeps authority" rule; those tests now assert
  confirmation followed by success.
- **Unmastered customers:** a historical label naming no master record
  cannot be confirmed until the record exists.

### F2: attachment authority (CLOSED)

- **Provenance per evidence source.** `CustomerEvidence` keeps three sets
  of labels apart: `email_labels` (with the email's provenance),
  `document_labels` (trusted) and `unverified_document_labels`.
  `resolve_label_identity` decides identity from the trusted labels alone.
  - Unreliable email labels and unverified document labels can neither
    downgrade, discard nor override a trusted claim.
  - They must still be able to denote it (fail closed otherwise).
  - Without any trusted claim, they only limit confirmation.
- **Document provenance per attachment** (`attachment_customer_candidates`):
  - Attachments saved now carry `customer_provenance_version`, and their
    candidates keep the document's characters (`raw_value`).
  - Attachments saved by earlier revisions are revalidated against the
    original source text persisted with them (`text_preview`, the first
    1,800 characters). The labels re-extracted from it are trusted.
  - Persisted candidates the preview does not cover stay unverified.
  - Without a preview, candidates stay unverified.
  - Only attachments carry document candidates in production; the intake's
    top-level `_field_candidates` come from the email.
- **Results:**
  - Document claims constrain confirmation (unrelated customers are
    refused with `customer_evidence_mismatch`), routing and commands.
  - Python-key contradictions between email and document fail closed as
    `conflicting_customer`, with zero writes.
  - Attachment-only and same-customer workflows work for both current and
    historical records.

### Shared contract and fixtures

- **One provenance recorder.** `record_customer_provenance` in
  `load_matching_service` is now the single writer of the email markers,
  and ingestion calls it.
- **Test fixtures.** Seeders that insert email intakes directly now call it,
  so they represent current-code records (EI-1A commands, movement
  integration, remediation, BIGINT, and both browser seeders). Seeders
  meant as historical records keep no markers.
- **Attachment fixtures.** Ownership and findings tests that seeded
  document candidates at the intake's top level now seed them on an
  attachment, which is where production stores them.

### Regressions

`test_ei1a_round4_historical_authority.py` (15 tests, cross-revision,
complete snapshots):
- rename never promotes (both revisions);
- additions and deletions never promote (both revisions);
- confirmation revalidated at every command (rename away gives stale,
  rename back works again, exact retry);
- deleted confirmed customer;
- current records beside historical ones, with an exact retry;
- historical attachment-only claim decides identity (both revisions);
- an unreliable email label cannot override the document (both revisions);
- conflicting email and document identities fail closed (both revisions);
- an unverifiable historical document only constrains confirmation;
- current attachment-only and same-customer workflows.

`tests/test_ei1a_customer_provenance.py`: 19 unit tests (4 added).

| Check | Result |
|---|---|
| New regressions at `241e9e7` | **11 failed**, 4 passed |
| After the fixes | **15 passed**; unit tests **19 passed** |
| Combined disposable-PostgreSQL certification | **498 passed, 3 deselected**, two runs |
| Eleven Inbox CASE suites | **49 passed** |
| Live browser: EI-1A and Web Inbox | **5 passed** each, two runs |
| Authentication, session and permission tests | **256 passed** |
| Full backend | **1,776 passed, 535 skipped** |
| Web | tsc and eslint clean; vitest **122 passed**; `api:generate` unchanged |
| PostgreSQL 17 wrapper | exit 1, no Docker daemon |

F3 locking, F4 stale-match protection, F5 lookup handling, actor
authorization, movement idempotency and the PR #30 exact-ID safeguards are
unchanged, and their suites are part of the combined certification. There
is no schema change.

## PR #29: review round 5, customer-master TOCTOU and historical previews (2026-12-12)

Review of `c2ff6c41214561c0bb3678219d3187dcdc018775`:
- **Closed:** master integration, F3, F4 and F5.
- **Open (P2):** F1, a customer-master TOCTOU race, and F2, partial
  historical attachment previews.

**Reproduction at `c2ff6c4`.** All runs used a disposable PostgreSQL 16
database, genuine MIME ingestion, and records written by the actual older
code (`8f8cc42`, `5e1c683`).

| Case | Result |
|---|---|
| F1, in-flight rename: a legacy label; B confirmed; an uncommitted transaction renames B and its load to "Bravo Freight"; an update is sent, then the rename commits | The command waited on B's row lock (`get_customer ... FOR SHARE`), then read the renamed row. Its normalization candidates came from the earlier snapshot, so B still looked eligible. **200: a now-ineligible customer was authorized.** |
| F1, addition or deletion during a validated confirmation | The insert of a colliding record **committed inside the validation window**. Deleting a candidate was already blocked by the existing row locks. |
| F1, rename of the label customer or the confirmed customer during a paused update, link, create or confirm | Already blocked by the existing `FOR SHARE` row locks (these tests pass at `c2ff6c4` and now pin the behaviour). |
| F2, claim beyond the 1,800-character preview with the same normalized spelling: preview `Harbor<NBSP>Logistics`, beyond it `Harbor Logistics` (both revisions) | Preview revalidation keyed by normalized spelling discarded the second claim. **Update: 200.** |
| F2, partial preview with a single claim (both revisions) | Taken as proof of the whole document. **Update: 200, with no confirmation.** |
| F2, a different customer beyond the preview; a label cut at the preview boundary | Already failed closed (`conflicting_customer`), because the older code persisted every claim. These are kept as regressions. |

The new tests fail **8 of 18** at `c2ff6c4`.

### F1: transaction-level customer authority (CLOSED)

- **Key groups.** `customer_identity_lock_key(name)` (SQL) maps every name
  that identity matching or ingestion normalization can treat as the same
  customer to one key: NFC, U+200B removed, ASCII letters and digits only,
  upper case, hashed. This is the same superset grouping as the
  normalization-candidate prefilter.
- **Decisions take shared locks.** `lock_customer_identities` takes
  `pg_advisory_xact_lock_shared` on those keys, in key order, for:
  - every evidence label spelling, in `resolve_label_identity` (so for the
    confirm command and every authority decision);
  - the confirmation's stored name and the confirmed record's current
    name, in `resolve_customer_authority`;
  - the load's stored owner name, after the load row lock, in
    `require_load_ownership`, which then re-resolves the owner;
  - the caller's supplied customer claims;
  - the typed name, in `confirm_work_item_customer`.

  Read paths take the same shared locks for a consistent view.
- **Writers take exclusive locks.** The trigger `customers_identity_lock`
  (BEFORE INSERT, DELETE, or UPDATE OF company_name) takes
  `pg_advisory_xact_lock` on the old and new keys. A write therefore waits
  for decisions in flight on those keys, and a decision waits for a write
  in flight, then sees its committed result. A confirmation invalidated by
  a write is rejected as `customer_confirmation_stale` with zero writes.
- **No table lock.** Only the affected key groups are serialized. The
  existing `FOR SHARE` row locks stay.
- **Lock order.** Intake row lock, then advisory shared locks, then the
  load row lock (F3, unchanged), then the owner's shared key. Shared locks
  never conflict with each other. A writer that updates `loads` before
  `customers` can deadlock with a command; PostgreSQL then aborts one
  transaction (fail closed, zero writes). Customer renames should update
  `customers` first.
- **Fail closed if the migration is missing.** Without the migration, the
  key function does not exist and decisions fail as `lookup_unavailable`.

**Database change: superseded in round 6.** The round-5 migration below
deadlocked and is replaced by `customer_master_lock_migration.sql` (see
round 6). Its original disclosure is kept for history.

**Round-5 database change** (`database/customer_identity_lock_migration.sql`,
since removed):
- *Purpose:* the serialization described above.
- *SQL:* one SQL function, one trigger function, one trigger; idempotent
  (`create or replace`, `drop trigger if exists`).
- *Impact:* no table, column or data change. Customer-master writes take
  two advisory locks. Inbox decisions take a few shared advisory locks.
- *Existing data:* unchanged.
- *Rollback:* `drop trigger if exists customers_identity_lock on customers;
  drop function if exists customers_identity_lock();
  drop function if exists customer_identity_lock_key(text);`. After this,
  Inbox decisions fail closed until it is reapplied.
- *Deployment:* apply before deploying this code (otherwise Inbox commands
  fail closed).
- *Files:* the migration, `scripts/run_migrations.py`,
  `tests/test_migration_runner.py`, `repositories/customer_confirmation_repo.py`,
  `application/work_items/email_matching.py`,
  `application/work_items/customer_confirmation.py`.
- *Test plan:* the combined disposable certification applies all
  migrations; `test_ei1a_round5_customer_master_concurrency.py` exercises
  the trigger against concurrent commands.

### F2: historical attachment previews (CLOSED)

- **Only a complete preview counts.** `text_preview` is
  `attachment_text[:1800]` in every revision
  (`ATTACHMENT_PREVIEW_CHARS`). Only a preview shorter than that is
  provably the complete text, and only then is a historical attachment
  revalidated from it.
- **Partial or missing previews.** A full-length preview may hide claims
  beyond it or cut a label at its end, so it proves nothing about the
  document's identity:
  - every persisted claim stays unverified (it limits confirmation; the
    dispatcher must confirm unless independent trusted evidence exists);
  - labels read from a partial preview are not used at all.
- **Unchanged paths.** Current-version attachments, which are parsed in
  full, and complete historical previews keep their workflows. Conflicting
  trusted claims fail closed.

### Regressions

`test_ei1a_round5_customer_master_concurrency.py` (7 tests). Commands are
paused by a hook right after validation, and a second connection attempts
the customer-master change with a 1.5 s `lock_timeout`:
- rename of the label customer during update and link (it waits);
- rename of the confirmed customer during confirm (it waits);
- addition and deletion during confirm (they wait);
- rename of the confirmed customer during update: it waits; once
  committed, the confirmation is stale; after a rename back, a valid exact
  retry succeeds;
- rename during create (it waits);
- an in-flight rename (customer and its load): the command waits, then is
  rejected with zero writes.

`test_ei1a_round5_historical_attachment_preview.py` (11 tests, both
historical revisions):
- a claim beyond the preview, naming another customer or with the same
  normalized spelling, is never discarded;
- a label cut at the boundary establishes nothing;
- a partial preview requires confirmation limited to the claim, then works;
- a complete historical preview keeps its workflow;
- a current long attachment is parsed in full (same customer works,
  conflicting fails closed).

Unit tests: 2 added (full-length versus complete preview).

| Check | Result |
|---|---|
| New regressions at `c2ff6c4` | **8 failed**, 10 passed |
| After the fixes | **18 passed**; unit tests **21 passed** |
| Combined disposable-PostgreSQL certification | **516 passed, 3 deselected**, two runs |
| Eleven Inbox CASE suites | **49 passed** |
| Live browser: EI-1A and Web Inbox | **5 passed** each, two runs |
| Authentication, session and permission tests | **256 passed** |
| Full backend | **1,778 passed, 553 skipped** |
| Web | tsc and eslint clean; vitest **122 passed**; `api:generate` unchanged |
| PostgreSQL 17 wrapper | exit 1, no Docker daemon |

F3 locking and atomicity, F4 stale-match protection, F5 lookup handling,
actor authorization, movement idempotency and the PR #30 exact-ID
safeguards are unchanged, and their suites are part of the combined
certification.

## PR #29: review round 6, lock architecture and preview completeness (2026-12-12)

Review of `16327cdfd0107c2454eed1aa8a36b71199dbb559`: **F1 open, F2 open,
migration HOLD, EI-1A technical HOLD.**

### Reproduction at `16327cd`

| Case | Result |
|---|---|
| F1: legacy label, B confirmed. The update holds its per-name shared advisory lock; a customer-only `update customers set company_name = 'Bravo Freight' where id = B` starts | **Deadlock.** PostgreSQL locks the target row *before* a BEFORE ROW trigger runs. So the writer held B's row and waited in the trigger for the exclusive advisory lock, while the command held the shared advisory lock and waited for B's row (`get_customer ... FOR SHARE`). PostgreSQL aborted the writer (`40P01 deadlock detected`); the command returned 200. Reordering locks inside a row trigger cannot fix this, because the row lock always comes first. |
| F2: a historical (`8f8cc42`) document whose 1,800-character preview ends in `\n`, or in a space | `safe_str` trimmed the stored preview to 1,799 characters before the completeness check, so a partial preview counted as complete. **Update: 200** (with "Harbor Logistics" beyond the preview). |

Of the new boundary regressions, 4 genuine-MIME and 3 unit tests fail at
`16327cd`. The concurrency probes target the new lock interface and do not
run there; the deadlock above is the reproduction.

### F1: lock architecture

Customer-master write paths found:
- `application.admin.commands.upsert_customer`, the live admin page:
  `insert ... on conflict (company_name) do update` of contact columns;
- `pages_app/admin.py::_upsert_customer`, the same SQL on the legacy page,
  which is not routed;
- `scripts/sample_data.py` (synthetic data).

The application never renames or deletes customers; those happen only
through SQL or the database console.

| Option | Assessment |
|---|---|
| Round 5: per-name advisory lock taken in a BEFORE ROW trigger | **Rejected.** It deadlocks, as reproduced: the row lock precedes the trigger. |
| 1. Advisory lock taken by every writer before its writes | Correct ordering, but enforced only by convention. A writer that forgets races silently. |
| 2. Statement-level BEFORE trigger that *waits* for an exclusive lock | Fires before the statement's row locks, but a writer that already holds a `loads` row (loads-before-customers) still closes a cycle with a command waiting for that row. A statement trigger also cannot see which names change, so the lock must be global. |
| 3. SERIALIZABLE transactions with bounded retry | SSI only protects transactions that all run SERIALIZABLE. The application's writers and commands run READ COMMITTED (`db_client`), so the change would be broad. Rejected. |
| **Chosen: 1 + 2 combined, with a try-only trigger** | One global advisory lock (class 742101, key 0). Commands take it SHARED, waiting up to 5 s and otherwise failing with a retryable 409 `customer_master_busy`. A statement-level BEFORE trigger (INSERT, UPDATE OF company_name, DELETE, TRUNCATE) **only tries** it EXCLUSIVE and raises 55P03 if any decision holds it. Application writers take it EXCLUSIVE first, waiting up to 5 s. |

**Why there is no cycle.** A process can only be part of a deadlock while
it is waiting for something.
- The trigger never waits.
- A cooperative writer waits only at its first statement, while it holds
  no row locks.
- A command waits for the advisory lock while holding only its intake row
  (and draft or account rows). Customer writers never touch those.
- Every lock a command waits for after taking the advisory lock (load row,
  customer rows) is held by transactions that either never wait (writers
  whose trigger fails) or never need a command's locks.

**Phantoms and group changes** (inserts, renames into or out of a group,
deletes, truncate) are all covered, because the lock is global. Updates of
other columns (contact, email, phone) are not affected.

**Scope of serialization.** Customer-identity writes and Inbox command
decisions exclude each other for the length of a command transaction
(milliseconds). Commands never block each other, and read paths (detail
view, ingestion routing) take no lock. This fits a single-dispatcher
operation; per-name granularity would need application-computed keys that
the trigger can only check, not take.

**Code:**
- `database/customer_master_lock_migration.sql`. It has a new name so a
  database that applied the round-5 file still runs it, and it drops the
  round-5 objects.
- `customer_confirmation_repo.lock_customer_master_shared` and
  `lock_customer_master_for_write` (bounded polling with
  `pg_try_advisory_xact_lock*`; `CustomerMasterBusy`).
- `email_matching.lock_customer_master`, called in
  `require_email_load_match` right after the intake row lock, and in
  `confirm_work_item_customer` after the intake and account locks. It
  covers update, link, create, document update and confirm.
- `application.admin.commands.upsert_customer`: one transaction, write
  lock first. A busy lock gives a `ConflictError`.
- The round-5 per-name calls are removed.

**Deadlock handling.** A deadlock is a controlled, retryable failure (40P01
rolls back), never a success. No probe deadlocks.

### F2: preview completeness

`text_preview` is compared to the limit exactly as stored (a string,
untrimmed) before any transformation:
- shorter than 1,800 characters: complete;
- 1,800 or longer (including a trailing newline or space, and anything over
  the limit): partial, so its claims stay unverified and nothing is read
  from it;
- a value that is not a string: no evidence.

Current-version attachments are parsed in full and unchanged. Complete
historical documents keep their workflow.

### Migration safety: `database/customer_master_lock_migration.sql`

- **Purpose:** serialize customer-identity writes with Inbox customer
  decisions, without wait cycles.
- **SQL:** one trigger function `customer_master_write_guard()` and one
  statement trigger `customers_master_write_guard`. The migration also drops
  the round-5 objects if present. It is idempotent.
- **Database impact:** no table, column, index or data change. Customer
  INSERT, UPDATE OF company_name, DELETE and TRUNCATE statements try one
  advisory lock (microseconds).
- **Existing data:** unchanged.
- **Behaviour change for writers:**
  - Under contention, a customer write outside the application fails at
    once with SQLSTATE 55P03 (retry it). The admin page waits up to 5 s,
    then asks the user to save again.
  - Renames and deletes run through SQL should begin with
    `select pg_advisory_xact_lock(742101, 0);` to wait instead.
- **Deployment:** apply the migration (`scripts/run_migrations.py`)
  *before* deploying this code. Without the trigger, Inbox commands still
  take their shared lock, but customer writes are not serialized. Nothing
  fails closed in that case, so the order matters.
- **Rollback:**
  `drop trigger if exists customers_master_write_guard on customers;
  drop function if exists customer_master_write_guard();`, then delete the
  file's row from `schema_migrations` if it is ever to be re-applied.
  Rolling back only the code is safe; rolling back only the migration
  leaves the race of round 5 open. Neither affects data.
- **Files:**
  - the migration, `scripts/run_migrations.py` and
    `tests/test_migration_runner.py`;
  - `repositories/customer_confirmation_repo.py`,
    `application/work_items/email_matching.py`,
    `application/work_items/customer_confirmation.py` and
    `application/admin/commands.py`;
  - the tests.
- **Test plan:** combined disposable certification (applies every
  migration; the runner test covers idempotency) and the concurrency probes
  below.
- **Owner approval required:** this replaces the round-5 migration design.
  PR #29 stays a draft.

### Regressions

`test_ei1a_round5_customer_master_concurrency.py` (now 9 deterministic
probes). Each write is classified as committed, busy, lock_timeout or
deadlock, and a deadlock is a failure:
- customer-only rename, delete and phantom insert during a validated update
  and link: busy at once (non-cooperative), busy after a bounded wait
  (cooperative). The command commits; an exact retry succeeds; the rename
  then commits and the confirmation becomes stale;
- renames into and out of the label's group, a phantom insert and a delete
  during a validated confirmation: busy;
- a rename during a validated create: busy;
- a loads-before-customers writer, both interleavings (the command holding
  the lock, or the writer holding the load row): the writer is busy and
  rolls back, and the command returns 200;
- a customers-then-loads cooperative writer in flight: the command waits,
  then is stale with zero writes;
- a long writer: the command fails with a retryable 409
  `customer_master_busy`, zero writes, and a retry succeeds;
- an admin `upsert_customer` during an Inbox command: it waits, then saves.

`test_ei1a_round5_historical_attachment_preview.py` (now 17): adds a
1,800-character preview ending in newline or space (both revisions, with a
claim beyond it or a single claim) and a complete 1,799-character preview.

`test_ei1a_customer_provenance.py` (now 30): boundaries 1,799, 1,800 and
1,801; trailing newline, space and mixed whitespace; a truncated label; a
preview that is not a string.

`test_phase5b_command_authorization.py`: the admin customer write takes the
lock first.

| Check | Result |
|---|---|
| Combined disposable-PostgreSQL certification | **524 passed, 3 deselected**, two runs |
| Eleven Inbox CASE suites | **49 passed** |
| Live browser: EI-1A and Web Inbox | **5 passed** each, two runs |
| Authentication, session and permission tests | **256 passed** |
| Full backend | **1,787 passed, 561 skipped** |
| Web | tsc and eslint clean; vitest **122 passed**; `api:generate` unchanged |
| PostgreSQL 17 wrapper | exit 1, no Docker daemon |

## PR #29: review round 7, customer-master enforcement integrity (2026-12-12)

Task EI1A-F1-ENFORCEMENT on `c6a18c156192734269d5cfd305734de517a75c86`.

### Reproduction at `c6a18c1` (disposable PostgreSQL 16; see the limits below)

| Finding | Result |
|---|---|
| P1: guard trigger **disabled** (`alter table customers disable trigger ...`); B confirmed; an uncommitted rename of B and its load; then an update | **200.** The shared advisory lock no longer excluded the writer. |
| P1: guard trigger **dropped**; same sequence | **200.** |
| P2: a command that has read customers and is waiting for a load row; a session that holds that load row runs `truncate customers` | **40P01 deadlock detected** (the TRUNCATE was aborted). |

Lock probe: while a session holds ROW EXCLUSIVE on `customers`:
- disabling the trigger, dropping it, dropping its function with CASCADE,
  and TRUNCATE all wait (55P03 under `lock_timeout`);
- `create or replace function` on the guard function **does not wait**;
- a `FOR SHARE` lock on its `pg_proc` row is possible only for
  superusers (it needs UPDATE on the catalog).

### Design: enforcement-integrity contract

`email_matching.lock_customer_master`, called by every customer-authorized
command right after the intake (and account) row lock, now runs
`customer_confirmation_repo.require_customer_master_guard` before taking
the shared customer-master lock:

1. **`lock table customers in row exclusive mode nowait`**, retried with a
   bounded wait (5 s, then a retryable `customer_master_busy`). It is held
   to commit.
   - ROW EXCLUSIVE is the weakest mode that conflicts with every DDL able to
     remove the guard: disabling or enabling the trigger (SHARE ROW
     EXCLUSIVE), dropping it or cascading a drop of its function (ACCESS
     EXCLUSIVE), and TRUNCATE.
   - It is compatible with INSERT, UPDATE, DELETE, reads and other commands.
   - So the trigger verified in step 2 cannot be disabled or dropped before
     this transaction commits.
2. **Catalog verification** (`customer_master_guard_drift`), in the same
   transaction:
   - the trigger `customers_master_write_guard` exists on `customers` and
     is enabled **ALWAYS** (`tgenabled = 'A'`), so it also fires under
     `session_replication_role = replica`;
   - it is a BEFORE statement trigger for INSERT, UPDATE, DELETE and
     TRUNCATE (`tgtype = 62`), limited to `company_name`, with no condition;
   - its function is `customer_master_write_guard()`: plpgsql, not
     SECURITY DEFINER, no arguments, and its body has the SHA-256 that a
     unit test pins to the migration file.

   Any drift raises `CustomerMasterGuardUnavailable`, so the action is
   refused with 409 `customer_master_guard_unavailable` and zero writes.
   `schema_migrations` and application start-up are not consulted; the
   check runs in every command transaction.
3. The shared customer-master advisory lock (round 6, unchanged).

There is no cycle. Commands queue for the table lock holding only their
intake row. Writers' DML takes ROW EXCLUSIVE, which is compatible, and the
round-6 trigger still never waits. DDL waiting for the table lock blocks
new commands behind it, and they fail retryably after 5 s.

**TRUNCATE (P2).** It is not a business workflow. The hardening migration
revokes TRUNCATE on `customers` from PUBLIC and from every role that holds
it, the owner included. PostgreSQL checks the TRUNCATE privilege *before*
requesting the ACCESS EXCLUSIVE lock, so a denied TRUNCATE (42501) never
waits and cannot deadlock. INSERT, UPDATE and DELETE privileges are
unchanged.

### Migration: `database/customer_master_guard_hardening_migration.sql` (owner approval required)

- **Purpose:** fire the guard ALWAYS, and deny TRUNCATE of customers.
- **SQL:** `alter table customers enable always trigger
  customers_master_write_guard;` plus a DO block that revokes TRUNCATE from
  PUBLIC and every grantee. Idempotent. It is registered after
  `customer_master_lock_migration.sql`.
- **Database impact:** the trigger firing mode and the `customers` ACL. No
  table, column, index or data change.
- **Deployment order:** apply `customer_master_lock_migration.sql`, then
  this file, then deploy the code. Code deployed without them refuses every
  customer-authorized Inbox action
  (`customer_master_guard_unavailable`). It fails closed.
- **Rollback:**
  `alter table customers enable trigger customers_master_write_guard;`
  (Inbox actions then refuse until re-applied), and
  `grant truncate on table customers to <role>` for any role that needs it
  back. Rolling back only the code is safe.

### Remaining limitations

- **Replacing the guard function between validation and commit** is not
  blocked: `create or replace function` takes no lock that a non-superuser
  command can hold. It requires ownership of the function. Recommended
  least privilege: install the migrations as a dedicated owner role that the
  application does not log in as. The application role then cannot alter
  the function, the trigger or the table, and any earlier replacement is
  caught by step 2.
- **Superusers** bypass privileges, so a superuser TRUNCATE (or other DDL)
  that already holds a load row can still deadlock with a command.
  PostgreSQL then aborts one transaction (40P01), with no partial writes.
  Maintenance DDL on `customers` should run with no Inbox traffic.
- **PostgreSQL 17** could not be used: Docker has no daemon here, and only
  PostgreSQL 16 is installed. All database runs are on disposable
  PostgreSQL 16 (`en_US.UTF-8`). The catalog columns and lock semantics
  used are the same in 17.

### Regressions

`test_ei1a_round7_guard_enforcement.py` (11 tests):
- six kinds of drift: trigger disabled, all triggers disabled, enabled for
  ORIGIN only, dropped, function replaced, events narrowed. Each one makes
  update, link, confirm and create refuse with zero writes; reinstalling
  the migrations restores them, and an exact retry succeeds;
- the reproduced in-flight rename with the trigger disabled: refused with
  zero writes;
- disabling the trigger, disabling all triggers, or dropping it while a
  command holds its guard: the DDL waits, and the command commits;
- an application-like non-superuser role cannot TRUNCATE (42501) but keeps
  INSERT, UPDATE and DELETE;
- a loads-first TRUNCATE by that role is denied at once (under 0.5 s), and
  the command returns 200.

`tests/test_customer_master_guard_contract.py`: the expected function hash,
trigger events and hardening statements match the migration files.

| Check | Result |
|---|---|
| Combined disposable-PostgreSQL certification | **536 passed, 3 deselected**, two runs |
| Eleven Inbox CASE suites | **49 passed** |
| Live browser: EI-1A and Web Inbox | **5 passed** each, two runs |
| Authentication, session and permission tests | **256 passed** |
| Full backend | **1,789 passed, 573 skipped** |
| Web | tsc and eslint clean; vitest **122 passed**; `api:generate` unchanged |
| PostgreSQL 17 wrapper | exit 1, no Docker daemon |

## PR #29: review round 8, dependency-safe TRUNCATE revocation (2026-12-12)

Task EI1A-MIGRATION-ACL on `b2a61c11cc8070e9df71fe2f7358de6e04ee96a7`.
Independent PostgreSQL 17 certification: `customer_master_guard_hardening_migration.sql`
failed with **2BP01** (dependent privileges exist) when a TRUNCATE grant
had been re-granted under WITH GRANT OPTION.

### Reproduction at `b2a61c1`

The failure reproduces on disposable PostgreSQL 16.15 (PostgreSQL 17 is not
available here; see the limits below). After
`grant truncate on customers to x with grant option` and, as x,
`grant truncate on customers to y`, the migration fails with
`2BP01 dependent privileges exist`, and the ACL is unchanged:
`{..., x=D*/postgres, y=D/x}`.

Two further defects in the round-7 loop:
- It revoked parents before their dependents.
- A REVOKE run by the migration role removes only grants *made by that
  role*, so delegated grants (grantor x) could never be reached. PostgreSQL
  16 also rejects `REVOKE ... GRANTED BY <other role>` ("grantor must be
  current user").

Of the new ACL tests, 5 fail at `b2a61c1` (2BP01).

### ACL design

The migration revokes **only TRUNCATE on customers, grant by grant, never
with CASCADE**:
1. **Leaves first.** It repeatedly picks the TRUNCATE entry whose grantee
   has granted TRUNCATE to no one else, in deterministic order, so no revoke
   ever has dependents.
2. **As the grantor.** `set local role <grantor>`, then
   `revoke truncate on table customers from <grantee>`, then the migration
   role is restored. This reaches delegated grants. The migration role must
   be a superuser or able to SET ROLE to each grantor.
3. **Progress guard.** After each revoke the entry must be gone. Otherwise
   the migration raises (REVOKE only warns when it revokes nothing).
4. **Leftovers** mean circular grants, so it raises. (PostgreSQL 16 refuses
   to create such a cycle; the check is defensive, and its test skips.)
5. **Effective privilege**, role inheritance included: if any non-superuser
   role can still TRUNCATE customers (`has_table_privilege` over
   `pg_roles`), it raises.
6. **Rollback.** Each revoke emits a NOTICE carrying the exact restore
   statement: `set role <grantor>; grant truncate ... [with grant option];
   reset role;`.

Unsupported configurations fail the whole file, which the runner applies
in one transaction, so nothing changes. The errors carry clear messages:
- `unsupported ACL configuration: role ... cannot revoke TRUNCATE on
  customers granted by ...`;
- circular grants;
- roles that can still TRUNCATE.

**Runtime check.** `customer_master_guard_drift` (run by every
customer-authorized command) now also refuses when the runtime role is a
non-superuser that can TRUNCATE customers, directly or through inheritance:
`runtime role can TRUNCATE customers` gives a 409 with zero writes.

**Unchanged:** INSERT, UPDATE, DELETE, SELECT and every other privilege and
grant option on customers, every other table's ACL, the trigger handling,
and the file name. Changing the file in place is safe: the reviewed version
failed transactionally, so it was never recorded in `schema_migrations`.
Where it did succeed (no delegated grants), the end state is the same.

### Tests

`test_customer_master_acl_migration.py` (9 tests: 8 pass, 1 skips). It runs
the file exactly as the runner does: one transaction, through the DB-API
driver, as a superuser or as a non-superuser login role.
- direct grants, including PUBLIC: only TRUNCATE is removed; other entries,
  other tables and DML are intact;
- delegated chains (owner → x → y → z with grant option) beside an INSERT
  delegation, which keeps its grant option;
- inherited TRUNCATE through a group role: removed, and DML through the
  group stays;
- a repeated run: no notices, no change;
- a non-superuser owner that can act as the grantor: installs;
- a non-superuser owner that cannot act as the grantor: 42501 with a clear
  message, and the ACL and trigger are unchanged;
- circular grants (skipped: PostgreSQL refuses to create them);
- a populated upgrade (business data and a pre-migration ACL): install,
  zero business-data changes, an exact rollback from the notices, reinstall
  through the real runner, and a second runner pass that skips;
- runtime: an application login role regaining TRUNCATE (inherited) is
  guard drift, and the migration removes it again.

| Check | Result |
|---|---|
| Migration-specific tests (ACL, round-7 enforcement, runner) | **31 passed, 1 skipped** |
| Combined disposable-PostgreSQL certification | **544 passed, 1 skipped, 3 deselected**, two runs |
| Eleven Inbox CASE suites | **49 passed** |
| Live browser: EI-1A and Web Inbox | **5 passed** each, two runs |
| Authentication, session and permission tests | **256 passed** |
| Full backend | **1,789 passed, 582 skipped** |
| Web | tsc and eslint clean; vitest **122 passed**; `api:generate` unchanged |
| PostgreSQL 17 wrapper | exit 1, no Docker daemon |

### Deployment requirements

- Run the migrations as a **superuser**, or as the table owner able to
  `SET ROLE` to every role that has granted TRUNCATE on customers.
  Otherwise the migration stops with an "unsupported ACL configuration"
  error and changes nothing.
- The application must connect as a **non-superuser** role: superusers
  bypass privileges and cannot be denied TRUNCATE.
- Keep the migration's NOTICE output (it is the exact rollback for the
  ACL).
- Order: `customer_master_lock_migration.sql`, then this file, then the
  code.

### Remaining limitations

- PostgreSQL 17 could not be run here (no Docker daemon; only 16 is
  installed). The catalog functions used (`aclexplode`, `acldefault`,
  `has_table_privilege`, `SET ROLE`) behave the same in 17. PostgreSQL 17's
  MAINTAIN privilege (`pg_maintain`) does not include TRUNCATE.
- The circular-grant check cannot be exercised, because PostgreSQL refuses
  to create such grants.
- The round-7 limitations stand: concurrent replacement of the guard
  function by its owner, and superuser DDL.

## CTMS-DB-MIGRATION-RECOVERY: post-merge certification findings (2026-12-13)

Base: `master` @ `7b97194507e54bcdb15c710163d8ec8c72a3d5d7` (PR #29 merged).
Branch: `fix/db-migration-recovery`. EI-1A architecture unchanged.

### Finding 1 (P2): durable ACL rollback evidence

**First attempt at `7b97194`.** The runner applies
`customer_master_guard_hardening_migration.sql` and commits it. The rollback
GRANT statements exist only as PostgreSQL NOTICEs, which
`scripts/run_migrations.py` discards. Nothing durable records the
pre-migration ACL. Of the 13 ACL tests, 7 fail at `7b97194` (no evidence
tables); the rest error in fixtures that need them.

**Design (in the migration itself, no runner change):**
- Two tables, `customer_acl_rollback_executions` (one row per execution)
  and `customer_acl_rollback_entries` (one row per ACL entry), created if
  missing.
- **Before changing anything**, the migration's DO block records:
  - the complete pre-migration ACL: every grantor, grantee (`PUBLIC`
    included), privilege and grant option, from
    `aclexplode(coalesce(relacl, acldefault(...)))`;
  - the raw stored `relacl` (null when it is the default ACL);
  - the table owner and the guard trigger's prior `tgenabled`;
  - `xact_id = pg_current_xact_id()`. This ties the evidence to the exact
    execution: the runner writes the `schema_migrations` row in the same
    transaction, so its `xmin` equals the evidence's transaction id.
- **Evidence must exist before commit.** The block checks that the entry
  count matches, and at the end that every revoked entry is covered. Both
  run inside the migration's single transaction, so the evidence commits
  with the change or not at all. A failed migration leaves no evidence
  and no change (tested).
- **Protection.**
  - Statement-level BEFORE UPDATE/DELETE/TRUNCATE triggers (ENABLE
    ALWAYS) make both tables append-only for every role, superusers
    included.
  - All grants on them are revoked. The migration fails if any
    non-superuser login role other than the owner could still modify
    them; predefined `pg_*` roles are checked through their members.
- **Operator workflow:** `scripts/restore_customer_acl.py`. It shows a plan
  by default; `--apply` restores. It reads the latest execution that
  revoked something (or `--execution`), reports whether the linked
  `schema_migrations` row belongs to the same transaction, then in one
  transaction:
  - re-grants each revoked TRUNCATE entry as its original grantor, parents
    before dependents;
  - restores the trigger's firing mode;
  - deletes the migration's `schema_migrations` row;
  - **verifies that the ACL and the trigger mode equal the evidence
    exactly.** Otherwise it rolls back and changes nothing.

  The evidence is kept.

Tests (`test_customer_master_acl_migration.py`, now 14):
- the runner installs complete evidence in the same transaction;
- a failed installation leaves no evidence and no change;
- the evidence is append-only for everyone, and a non-superuser
  application role cannot insert into or update it;
- the operator workflow: plan, then apply, gives an exact restoration of
  the ACL and trigger mode with zero business-data changes, and the runner
  reinstalls (new execution), restores again and reinstalls again;
- restoration refuses when the current ACL has drifted;
- the earlier ACL cases (direct, delegated, inherited, non-superuser owner,
  rejected configurations).

Tests that act as a non-superuser migration owner now also give it
ownership of the evidence objects, as a real migration role has.

**Impact.**
- The migration file is changed in place. A database that already applied
  the round-8 version has no evidence; its rollback needs that run's
  NOTICE output.
- Two new tables, one function and two triggers. No change to the
  customers table or its data.

### Finding 2 (certification): expanded PostgreSQL suite

**Reproduction.** The whole test tree ran in **one** pytest session against
**one** disposable PostgreSQL 16 database, with the certification
environment (QA mode, `MIGRATION_TEST_DATABASE_URL` equal to the Inbox
database). Host timezone: America/Chicago. Result: **8 failed, 105
errors**. The independent report saw 3 failures and 62 errors, presumably
under a UTC host, where the timezone defect below is invisible. Every one
was classified:

| # | Count | Cause | Class |
|---|---|---|---|
| A | 73 errors and failures (15 modules) | QA mode (`CALITRANS_ALLOW_QA_DATA`), exported process-wide by the certification runner, makes `db_client`'s guard refuse the unit tests' private SQLite URLs ("missing a host or database name"). The guard is correct. | Test harness: environment leak |
| B | 26 errors (outbox, worker-job and domain-event lifecycle tests) | The tests split migration files on `;`, and those files contain semicolons inside comments, so a comment-only chunk was sent ("can't execute an empty query"). Latent since August; these PostgreSQL classes were never in a certification list. | Test defect |
| C | 10 errors (`test_load_query_repo`) | Its PostgreSQL fixture drops `loads` and reloads `schema.sql` alone, but inserts migration-added columns (`invoice_status`) and cannot drop `loads` once `schema.sql`'s own foreign keys exist. It fails even on its own fresh database. | Test defect (since August) |
| D | 4 failures (migration-runner verify, two SMS-gate tests, URL-safety caching) | Knock-on effects of B (a failed re-creation left `domain_events` and `outbox_events` missing) and of A's leaked QA identity. | Test harness |
| E | 2 failures (`reclaim_uses_claimed_at_not_created_at`, outbox and worker jobs) | **Product defect.** `reclaim_stuck_processing` (outbox, worker jobs and domain events) passed `datetime.utcnow()`, a naive value that PostgreSQL reads in the session's TimeZone. Outside UTC, every in-flight claim looked stale (west of UTC: duplicate side effects) or stale claims looked fresh (east of UTC: stuck work). The same code passes under `TZ=UTC` and fails under America/Chicago. | Product |
| F | 3 failures, seen only in per-module isolation (`test_communications_schema`, `test_db_client_column_exists`) | They assume a migrated database left behind by earlier modules. | Test harness (hidden ordering dependency) |

**Fixes.** Tests were not weakened and no guard was relaxed:
- **A:** `tests/unit_database.leave_qa_mode(monkeypatch)` is called by each
  fixture that targets a private SQLite file (20 sites). QA mode stays on
  for every PostgreSQL test. The URL-safety caching test clears the
  inherited QA identity for itself. The canonical
  `certify_ei_prereq01.sh` no longer needs its `-k` deselection of two
  add-row tests (the same root cause); they now run.
- **B:** the four fixtures apply the migration file in one call, as the
  runner does.
- **C:** the fixture runs the migrations (idempotent) and resets its three
  tables with `truncate ... restart identity cascade`.
- **E:** the cutoff is now `datetime.now(timezone.utc) - older_than` in all
  three repositories. A new regression test per repository runs the
  reclaim under `set local timezone` America/Chicago (a fresh claim is not
  reclaimed) and Asia/Tokyo (a stale claim is). 6 of the new tests fail on
  `7b97194` even on a UTC host.
- **F:** a module-scoped fixture runs the migrations first.
- **Isolation:** `scripts/certify_partitioned.py` runs every
  database-backed module in its own pytest process against its own
  freshly created, verified-empty database (dropped afterwards), and every
  other module once with no database or QA variables.
  `scripts/certify_expanded_suite.sh` starts a disposable **PostgreSQL 17**
  container (same controls as `certify_ei_prereq01.sh`) and runs it.

**Results after the fixes (disposable PostgreSQL 16):**

| Check | Result |
|---|---|
| Single-session expanded suite (the reviewer's method) | **2,374 passed, 1 skipped, 0 failed, 0 errors** |
| Partitioned expanded suite (`certify_partitioned.py`) | **50 of 50 partitions passed** |
| Combined disposable certification (no deselection) | **551 passed, 1 skipped** |
| Eleven Inbox CASE suites | **49 passed** |
| Live browser: EI-1A and Web Inbox | **5 passed** each, two runs |
| Authentication, session and permission tests | **256 passed** |
| Full backend | **1,789 passed** |
| Web | tsc and eslint clean; vitest **122 passed**; `api:generate` unchanged |
| PostgreSQL 17 (`certify_ei_prereq01.sh`, `certify_expanded_suite.sh`) | **not run: no Docker daemon** (exit 1) |

**Remaining blocker:** the PostgreSQL 17 canonical certification cannot run
in this environment. Both PostgreSQL 17 scripts need Docker.

## CTMS-DB-RECOVERY-REVIEW: ARCH-31-01, -02 and -03 (2026-12-13)

Review of PR #31 at `7e7449f61b5d1af5bafa8438ec860a5fc74132a6`. The
recovery logic, timezone corrections, database guards and EI-1A safeguards
are unchanged.

### ARCH-31-01: evidence must belong to the installed execution

**Before:** `restore_customer_acl.py` took the latest execution that revoked
anything (or any `--execution`). It printed whether a `schema_migrations`
row came from the same transaction, but **restored either way**.

**Now** it accepts only the *installed* execution: the evidence row whose
transaction wrote the migration's `schema_migrations` row, checked two
ways:
- its 32-bit transaction id equals that row's `xmin`;
- a new column, `transaction_started_at` (`now()`), equals the row's
  `applied_at`. Both are the same transaction start.

Everything else is refused **before any change**, in plan and apply mode
alike:
- no `schema_migrations` row (not installed);
- an `--execution` other than the installed one, for example evidence from
  a manual re-run outside the runner;
- more than one claimant;
- an altered installation record (the association no longer matches;
  reported as legacy);
- incomplete evidence.

### ARCH-31-02: legacy installations without evidence

An installation is **legacy** when its `schema_migrations` row exists but
the evidence tables are absent, or none of their executions matches it. A
round-8 / `7b97194` installation is legacy, for example. Policy:
- Detect it: `restore_customer_acl.py --status` reports
  `legacy_without_evidence` and exits **2**.
- **Never fabricate.** No ACL history is synthesized, and nothing is
  written.
- Refuse restoration, again with exit 2 and a message that points to the
  installation's own NOTICE output or another authoritative ACL record for
  a manual rollback.
- Re-applying the migration through the runner is not automatic (the file
  is recorded as applied). Evidence for such a database exists only if an
  operator deliberately rolls back manually and re-installs, at which
  point the new installation records its own evidence.

### ARCH-31-03: partitioned certification safety

`scripts/certify_partitioned.py`:
- **Verifies the cluster before any database operation**
  (`verify_cluster`):
  - the cluster's `pg_control_system()` system identifier must equal
    `CERT_CLUSTER_SYSTEM_IDENTIFIER`, which the wrapper reads out of band
    from the cluster it started (`docker exec ... psql` over the
    container's local socket; locally, `pg_controldata`);
  - the server address of the admin connection is loopback;
  - the role is a superuser;
  - only the maintenance databases exist (the cluster is fresh);
  - the major version is `CERT_EXPECTED_POSTGRES_MAJOR` (17 in
    `certify_expanded_suite.sh`).

  A rejected cluster gets no CREATE or DROP.
- **Always cleans up.** Each partition database is recorded before it is
  created and dropped in a `finally`. The run's own `finally` drops every
  recorded database again and verifies that none with the run's prefix
  remains. This covers exceptions, `KeyboardInterrupt` and SIGTERM/SIGHUP,
  which are converted to `SystemExit` so the `finally` blocks run. A
  leftover database fails the run.
- **Rejects zero-test partitions.** Each pytest process writes JUnit XML.
  A partition passes only with exit code 0 *and* at least one executed
  (non-skipped) test. "Nothing collected" (exit 5), "everything skipped"
  (missing database wiring) and a missing report all fail, and so does a
  run with no partitions.

### Regressions

| Area | Tests |
|---|---|
| ARCH-31-01 | Another execution (a manual re-run) refused, then the installed one restores exactly; an altered `applied_at` refused (legacy, exit 2); a missing installation refused (exit 1); no change in every refusal |
| ARCH-31-02 | A genuine legacy installation (the `7b97194` file applied as the runner does), with the evidence tables absent and present: status 2, plan and apply refused, ACL, trigger and business data unchanged, nothing fabricated |
| ARCH-31-03 | `tests/test_certify_partitioned.py` (18, no database): every identity rejection; a rejected cluster gets no CREATE or DROP; outcomes for exit 5, all-skipped, failure and a missing report; cleanup after RuntimeError, KeyboardInterrupt and SystemExit(143); a leftover database fails the run; no partitions fails |

| Check | Result |
|---|---|
| Migration-specific tests (ACL, runner, guard contract) | **29 passed, 1 skipped** |
| Partitioned expanded suite (identity verified, cleanup verified) | **50 of 50 partitions passed** |
| Combined disposable certification | **555 passed, 1 skipped** |
| Eleven Inbox CASE suites | **49 passed** |
| Live browser: EI-1A and Web Inbox | **5 passed** each, two runs |
| Authentication, session and permission tests | **256 passed** |
| Full backend | **1,807 passed** |
| Web | tsc and eslint clean; vitest **122 passed**; `api:generate` unchanged |
| PostgreSQL 17 | **not run: no Docker daemon** |

## CTMS-DB-RECOVERY-FINAL: ARCH-31-01 concurrency and ARCH-31-03 networking (2026-12-13)

Independent testing of PR #31 at `04eb43644f594ee3fb3be2980681f58e33d07fe2`
on PostgreSQL 17.12 found two remaining defects. ARCH-31-02 (legacy
installations) is unchanged, and so is everything else certified before.

### ARCH-31-01: the ACL cannot change between capture and commit

**Root cause.** `GRANT` and `REVOKE` take **no relation lock**. Every table
lock mode on `customers`, up to ACCESS EXCLUSIVE, still lets a concurrent
`GRANT TRUNCATE` commit (probed on PostgreSQL 16.15). They update the
table's `pg_class` row instead. Between the evidence capture and the revoke
loop, another session could therefore move TRUNCATE from one role to
another. The final check compared only a **count** of revoke steps with the
number of recorded TRUNCATE entries, so a swap kept the count, and the
recorded rollback evidence was wrong.

**Fix** (`database/customer_master_guard_hardening_migration.sql`, main DO
block):
1. **Freeze the ACL first (step 0).** The migration re-grants the owner a
   privilege it already holds. This leaves the ACL unchanged but updates the
   `pg_class` row, which the transaction then holds until it ends.
   - A concurrent `GRANT`/`REVOKE` on `customers` waits for the migration's
     commit (and then fails with "tuple concurrently updated").
   - A `GRANT`/`REVOKE` already in flight makes the migration wait and then
     fail, with nothing changed and no evidence.
   - This works for a non-superuser owner too: an owner can always grant.
     Locking the catalog row directly (`FOR UPDATE` on `pg_class`) is
     superuser-only.
   - If the owner holds no privilege on its own table, the migration
     refuses with `42501` ("unsupported ACL configuration").
2. **Exact tuples, not counts.** Grants are compared as sets of
   (grantor, grantee, privilege, grantable), using mutual containment plus
   equal cardinality, which is independent of collation. The migration
   raises unless all of these hold:
   - the ACL is the same before and after the freeze (otherwise
     `40001`, "retry");
   - the recorded entries are exactly the frozen ACL;
   - the grants the loop revoked are exactly the recorded TRUNCATE grants;
   - the ACL at the end is exactly the recorded non-TRUNCATE grants.

   Any mismatch rolls back the whole transaction, evidence included.

The schema is unchanged (no new table or column); only the DO block
changed. The file still contains no `%`.

### ARCH-31-03: the Docker wrapper rejected its own container

**Root cause.** A connection through Docker's published loopback port
reaches PostgreSQL over the bridge network, so `inet_server_addr()`
reports the container's bridge address (for example `172.17.0.2`). The
server-address check accepted only `127.0.0.1` or `::1`.

**Fix.**
- `scripts/certify_expanded_suite.sh` reads the container's own address
  out of band with `docker inspect`. It requires exactly one IPv4 network
  and exports it as `CERT_EXPECTED_SERVER_ADDRESS`.
- `scripts/certify_partitioned.py` accepts a loopback server address or
  **exactly** that declared address. The declared value must be a single
  private, non-loopback, non-wildcard, non-multicast IP; otherwise the run
  fails before connecting.
- Every other identity and safety check is unchanged:
  - the system identifier, read out of band, must match;
  - the admin URL host must be loopback;
  - the role must be a superuser;
  - the cluster must be fresh;
  - the major version must match;
  - partition cleanup and its verification still run;
  - zero-test partitions still fail.
- The variable is stripped from partition environments.

**Reproduced locally.** PostgreSQL 16 listened only on a private address
(`192.0.2.2`), behind a loopback port forwarder, the way Docker publishes
ports (a local harness kept outside the repository):
- without the declaration, the run is rejected, which is the reported
  defect;
- with a wrong declaration, the run is rejected;
- with the container's address, the full suite passes.

### Regressions

| Area | Tests |
|---|---|
| ARCH-31-01 | `test_concurrent_grant_swap_after_capture_waits_for_commit`: the migration is paused after capture; a TRUNCATE swap (x to y) now waits (55P03 under `lock_timeout`), and the evidence equals the pre-migration tuples exactly. **It fails on `04eb436`: the swap commits.** `test_concurrent_grant_swap_in_flight_at_capture_never_yields_wrong_evidence`: when a swap is in flight, the migration either fails atomically (and a retry records the committed ACL) or records exactly the committed ACL; it never records the pre-swap tuples. |
| ARCH-31-03 | `tests/test_certify_partitioned.py` (37, no database): the declared bridge address is accepted; an undeclared or another container's address is rejected; with a declared address, every other rejection still applies; invalid declarations (public, wildcard, loopback, multicast, CIDR, garbage) are refused before any connection; a non-loopback admin URL is refused; `main` passes the variable; partitions never inherit it |

| Check | Result |
|---|---|
| Migration-specific tests (ACL, runner, guard contract, round-7 enforcement) | **43 passed, 1 skipped** |
| Partitioned expanded suite **through the bridge emulation** (identity verified, cleanup verified) | **50 of 50 partitions passed** (2,423 tests executed) |
| Combined disposable certification | **557 passed, 1 skipped** |
| Eleven Inbox CASE suites | **49 passed** |
| Live browser: EI-1A and Web Inbox | **5 passed** each, two runs |
| Authentication and authorization test modules (`tests/*auth*.py`) | **145 passed** |
| Full backend | **1,826 passed**, 598 skipped |
| Web | tsc and eslint clean; vitest **122 passed**; `api:generate` unchanged |
| PostgreSQL 17 (`certify_expanded_suite.sh`) | **not run: no Docker daemon** (exit 1 at `docker create`) |

## ARCH-31-04: rollback restores only the original principals (2026-12-14)

Finding from independent PostgreSQL 17 certification of PR #31 at
`7ebe9e073bd5fbd3c169cfbc34f9f6c726ee2f83`: an original grantee was
renamed and its former name given to another role. The rollback then
granted TRUNCATE to the replacement role and returned success.

### Reproduced first, at `7ebe9e0` (PostgreSQL 16.15)

- The migration was installed through the runner, with PUBLIC, a direct
  grant and the delegated chain owner → x → y.
- y (OID 22798) was renamed, and a new role (OID 22801) took the name y.
- `restore_customer_acl.py --apply` **exited 0**. The customers ACL gained
  `(grantor x OID 22797, grantee 22801, TRUNCATE)`: the replacement role.
- Its verification passed because it compared names.
- All seven new regressions failed on that revision.

### Cause

The evidence recorded role **names** only. The restore tool granted by
name, acted "as" grantors by name, and verified the result by name. A name
is not a stable identity: `ALTER ROLE ... RENAME` keeps the OID, and a new
role can take the freed name.

### Fix

**Evidence** (`database/customer_master_guard_hardening_migration.sql`;
schema change, disclosed below):
- The executions row also records `database_oid`, `table_oid` and
  `table_owner_oid`.
- Every entry also records `grantor_oid` and `grantee_oid` (0 for PUBLIC),
  next to the names at capture.
- The migration's own exact-tuple checks (freeze, evidence, revoked set,
  final ACL; ARCH-31-01) now compare OIDs, not names.

**Restore** (`scripts/restore_customer_acl.py`) runs the same identity
validation **before plan and before apply**, in its own transaction.
Every recorded identity must still be what it was at capture:
- the database OID matches, so evidence carried into another database is
  refused;
- `customers` has the recorded OID, and its owner has the recorded OID;
- every grantor, grantee and the table owner still exists **with the same
  OID under the recorded name**. Any of these is refused:
  - renamed (same OID, other name);
  - deleted (OID gone);
  - replaced (another OID now holds the name; the message names both);
- PUBLIC must be recorded consistently: the name `PUBLIC` if and only if
  OID 0. PUBLIC grants are restored as PUBLIC.

A refusal exits **1** with **zero writes**, in plan mode as well as apply
mode. No grant is ever made to a role that merely carries a recorded name.

**Apply:**
- It plans by OID: the grant-option holders, and parents before dependants
  in delegated chains.
- It grants as each validated grantor.
- It verifies the resulting ACL **by OID** against the evidence and
  re-validates the identities before commit. Any mismatch rolls everything
  back, so even a rename racing the restore cannot leave a grant on
  another role.

**Older evidence:**
- Evidence without identity (installed by PR #31 up to `7ebe9e0`) is
  refused: "no role identity".
- The file adds the identity columns to existing evidence tables
  (`add column if not exists`), so a reinstall works on them. Old rows keep
  nulls and are never used.

**Status:** `--status` also reports an identity failure (exit 1).

**Unchanged:**
- ARCH-31-02 legacy detection: an installation without evidence still
  exits 2, and nothing is synthesized.
- The installed-execution binding (ARCH-31-01).
- The ACL freeze and exact checks.
- Append-only, owner-only evidence.
- Every certification safeguard (ARCH-31-03).

### No override: recovery when identities changed

There is no automated override. If the tool refuses because of identity,
an operator restores manually:
- read the installed execution's evidence (names **and** OIDs) and the
  installation's NOTICE output;
- decide, with the owner's authorization, which current roles legitimately
  stand for the recorded ones;
- grant as those grantors, in one transaction;
- remove the `schema_migrations` row.

Renaming a role back to its recorded name (same OID) makes the automated
restore usable again.

### pg_dump/pg_restore and cluster changes

Role and table OIDs are local to a cluster:
- `pg_dumpall` and `pg_restore` recreate roles and tables with new OIDs;
- a restored database also has a new database OID.

Evidence carried by such a copy is therefore refused, by database, table
or role identity. That is intended: the copy's principals are not proven
to be the original ones. Evidence is valid only in the database and
cluster where it was captured, so use the manual procedure above.
In-place operation keeps the evidence usable:
- minor-version updates and restarts change no OID;
- `pg_upgrade` is designed to carry role and table OIDs over, and database
  OIDs too from PostgreSQL 15 on. **Not verified here:** after an upgrade,
  run `restore_customer_acl.py --status` before relying on the evidence.

The residual risk is a role dropped and recreated under the same name
receiving the very same OID. That needs the 32-bit OID counter to wrap
back to exactly that value, and is not defended further.

### Migration disclosure (schema change)

| Item | Detail |
|---|---|
| Purpose | Stable principal identity in the rollback evidence (ARCH-31-04) |
| SQL | `customer_acl_rollback_executions`: `database_oid oid`, `table_oid oid`, `table_owner_oid oid`. `customer_acl_rollback_entries`: `grantor_oid oid`, `grantee_oid oid`. Created with the tables; existing tables get them via `alter table ... add column if not exists`. All nullable: older rows have no identity and are refused. |
| Database impact | Five nullable columns on two evidence tables. No business table, index or data change. The customers ACL change is as before. |
| Existing data | Older evidence rows are kept unchanged (append-only) with nulls in the new columns. |
| Rollback SQL | Rollback of the ACL change itself: `scripts/restore_customer_acl.py`. The columns can stay. To remove them (only together with the whole evidence feature): `alter table customer_acl_rollback_entries drop column grantor_oid, drop column grantee_oid; alter table customer_acl_rollback_executions drop column database_oid, drop column table_oid, drop column table_owner_oid;`. This runs as the table owner; the append-only triggers do not block DDL. |
| Files | `database/customer_master_guard_hardening_migration.sql`, `scripts/restore_customer_acl.py`, `tests/integration/operations_inbox/test_customer_master_acl_migration.py`, this document, `SESSION_HANDOFF.md` |
| Test plan | Below. **Owner approval still required before any installation.** |

### Regressions (`test_customer_master_acl_migration.py`)

| Case | Expectation |
|---|---|
| Grantee renamed | plan and apply refused ("renamed"); ACL by OID, trigger mode and `schema_migrations` unchanged |
| Name reused by another role (the finding) | refused; the replacement role has no ACL entry and no TRUNCATE |
| Grantor renamed, then replaced | both refused; the replacement grantor is never acted as |
| Role deleted | refused ("no longer exists") |
| Table owner replaced | refused |
| Unchanged roles: delegated chain, direct grant, PUBLIC | evidence holds the right OIDs (PUBLIC = 0); plan and apply succeed; ACL equal by OID and by name; reinstall works |
| Evidence without identity columns | refused ("role identity") |
| Real `7ebe9e0` installation | refused, no writes; after a manual rollback the current file reinstalls on the old tables (old row kept, nulls) and restores by identity |
| Legacy installation (ARCH-31-02) | unchanged: exit 2, nothing synthesized |

| Check | Result |
|---|---|
| Migration-specific tests (ACL, runner, guard contract, round-7 enforcement) | **51 passed, 1 skipped** |
| Partitioned expanded suite through the bridge emulation (identity and cleanup verified) | **50 of 50 partitions passed** (2,431 tests executed) |
| Combined disposable certification | **561 passed, 1 skipped** |
| Eleven Inbox CASE suites | **49 passed** |
| Live browser: EI-1A and Web Inbox | **5 passed** each, two runs |
| Auth/authorization modules plus `test_certify_partitioned.py` | **182 passed** |
| Full backend | **1,826 passed** |
| Web | tsc and eslint clean; vitest **122 passed**; `api:generate` unchanged |
| PostgreSQL 17 (`certify_expanded_suite.sh`) | **not run: no Docker daemon** (exit 1) |

### ARCH-31-04 test closure (2026-12-14)

The seven review probes run against `324950d` are now permanent
regressions in `test_customer_master_acl_migration.py`. The test change is
the only code change: no product code and no schema.

| Test | Covers |
|---|---|
| `test_restore_refuses_a_deleted_grantor` | a grantor dropped after the migration: refused ("no longer exists"), no writes |
| `test_restore_refuses_evidence_from_another_database` | a recorded database OID different from this one, which is how pg_dump/pg_restore or a cluster change appears: refused, no writes |
| `test_restore_refuses_a_replaced_customers_table` | a recorded table OID different from the current `customers`: refused, no writes |
| `test_status_reports_an_identity_failure` | `--status` exits 0 while identities hold, and 1 with "identity check failed" after a rename |
| `test_renaming_a_role_without_truncate_also_blocks_restore` | the strict renaming rule below |
| `test_rename_race_during_apply_is_rolled_back_by_the_identity_recheck` | a grantee renamed, and its name taken, after validation and planning: the pre-commit identity re-check rolls everything back |
| `test_rename_race_during_apply_is_rolled_back_by_oid_verification_alone` | the same race with that re-check disabled: the OID comparison of the restored ACL alone rolls back the grant that reached the replacement role |

The database- and table-OID tests simulate foreign evidence as a
superuser: they lift the append-only trigger for one UPDATE and restore
the original value afterwards. The race tests inject the rename between
planning and granting by wrapping the tool's `plan` function.

### Strict renaming behavior

The restore validates **every principal named in the evidence**:
- the table owner;
- every grantor;
- every grantee, including roles whose grants the migration never touched
  (for example a role holding only SELECT on `customers`).

**Renaming any of them blocks the whole automated rollback** until the
role is renamed back, or an operator recovers manually. The restore never
partially applies.

This is deliberate. The final verification compares the complete ACL by
OID, and a rename is exactly the event that makes a name-based plan
unsafe. Operators should therefore avoid renaming database roles while
this migration is installed. If a rename is needed, run
`restore_customer_acl.py --status` first, and again afterwards, to see
the effect.

### Residual operational limitations

1. **No automated override.** When an identity changed, recovery is manual
   (above) and needs the owner's authorization.
2. **Evidence is local to one database in one cluster.** After pg_dump,
   pg_restore, pg_dumpall or a move to another cluster, the evidence is
   refused, by design. It is usually already rejected earlier by the
   installation binding (ARCH-31-01), because the copied
   `schema_migrations` row has a different transaction id.
3. **`pg_upgrade` is not verified here.** It is designed to keep role,
   table and (from PostgreSQL 15) database OIDs. Run `--status` after an
   upgrade before relying on the evidence.
4. **OID wraparound.** A role dropped and recreated under the same name
   that receives the very same OID passes validation. This requires the
   32-bit OID counter to wrap back to exactly that value, and is not
   defended further.
5. **Superusers can alter the evidence.** The append-only triggers stop
   every role, but a superuser can disable them, as the tests above do on
   purpose. The evidence is protected against mistakes and
   non-superusers, not against a superuser acting deliberately.
6. **PostgreSQL 17 is not certified here.** All of the above was run on
   PostgreSQL 16.15. PostgreSQL 17 adds the MAINTAIN table privilege to
   default ACLs; the code compares privileges generically, but that is
   untested here.

| Check (PostgreSQL 16.15) | Result |
|---|---|
| Migration-specific tests (ACL, runner, guard contract, round-7 enforcement) | **58 passed, 1 skipped** (circular grants: refused by this PostgreSQL version) |
| Combined disposable certification | **568 passed, 1 skipped** |
| Full backend | **1,826 passed** |

## Known issue: mixed-null Inbox list (pre-existing, P2)

**Resolved on master by PR #30 (`99e965b`) and now merged into PR #29.** See
[WEB_INBOX_01_NULLABLE_IDS.md](WEB_INBOX_01_NULLABLE_IDS.md). The original
record follows.

*Recorded separately; not part of the EI-1A remediation.*

**Symptom.** `GET /api/v1/work-items` returns 500 when one page mixes null and
non-null `matched_load_id` or `case_id`. Pandas promotes the nulls to `NaN`,
which is truthy, so `get_work_item_queue_page` reaches `int(NaN)`. The Web
Inbox list then fails to load.

**Origin.** The code is identical on master `566abb0`. It was hit live during
browser certification. Detail views opened with `?id=` still work.

**Proposed fix (separate change).** Normalize nullable scalars before model
construction, with a regression test over a mixed page.

