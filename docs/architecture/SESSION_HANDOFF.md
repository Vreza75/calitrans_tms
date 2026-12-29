# Session Handoff

## LC-01B.3-M01-R5-DESIGN-CLOSURE (2026-12-29)

Revision 5 of the M-01 design (PR #42, draft, design only) resolves the two findings held against revision 4 (`a661a7d`):
- **R5-1:** the commit deadline was bypassable with `SET CONSTRAINTS ... IMMEDIATE`, so it is removed. The MVP **retains every ledger row**: no purge, `DELETE` and `TRUNCATE` refused. Close is admitted at any age and serializes on the unique key.
- **R5-2:** close could return another command's or load's outcome. Every row now stores `(command, aggregate_type, aggregate_id)`, and database functions for claim, close and lookup compare it on every path (`P4E05`).

Evidence: both findings reproduced at `a661a7d`; revision 5 meets all 9 probes and passes 45 of 45 validator checks (17.12 and 16.15); 24 contract scenarios. New decisions: R5-D1 (retention without purge, superseding the 7-day retention and 25-hour guard) and R5-D2 (identity rule). Record: section 10 of `LC_01B3_M01_REQUEST_LEDGER.md`.

## LC-01B.3-M01-DESIGN-P2-CLOSURE (2026-12-29)

**Revision 4 (completion).** Built on the owner's revision 3 (`ac5dd1d`).
- **Residual gaps closed** (found by probes D and E at revision 3):
  - a one-hour commit deadline after admission (`P4E04`), so the 25-hour guard is sound;
  - a content-free **close** for unresolved request IDs, which serializes with an in-flight original and forecloses the ID, so a late original gets 409 `request_closed`.
- **SMS evidence:** one SID per message (partial unique index proposed for step 5); absence proves nothing; audited operator resolutions; a reclaimed `processing` event becomes `uncertain`.
- **Evidence:** 40 of 40 SQL checks on 17.12 and 16.15; probes reproduce the defect at `e219f10` and close at revision 4; 21 synthetic contract scenarios.
- **New owner decisions:** N1 (commit deadline), N2 (close), N3 (SID index).

Revision 3 of [LC_01B3_M01_REQUEST_LEDGER.md](LC_01B3_M01_REQUEST_LEDGER.md) addresses the three independent P2 design findings from review of `e219f10`: a single database claim-admission instant, durable account-bound pending request identity, and unambiguous SMS provider correlation. The prior SQL admitted a claim 0.202 seconds after expiry; the revised embedded SQL passed 32/32 checks on disposable PostgreSQL 17.12 UTF8, including authorization before expiry followed by claim afterward, completion after timely admission, exact boundaries, and expired conflict attempts. See [P2 evidence](evidence/lc01b3_design/p2_closure_pg17.txt). Client and SMS scenarios remain design acceptance criteria, not runtime implementation. No migration, runner, application or provider code changed. Independent review is next; the remaining owner decisions are recorded in section 8 of the canonical design.

## LC-01B.3-DESIGN and DESIGN-REVIEW (2026-12-29)

The M-01 durable command-request ledger design is in [LC_01B3_M01_REQUEST_LEDGER.md](LC_01B3_M01_REQUEST_LEDGER.md), revision 2. It is on branch `design/lc-01b-3-m01-request-ledger` from `dcad062` (master after PR #41), with a draft PR open for independent design review. **Design only:** no migration file, no `MIGRATION_ORDER` entry, no application change.

- **Owner decisions D1 to D10 recorded** (section 8). D1 is subject to the independent review; D3 is modified.
- **Retention:**
  - request IDs are UUIDv7, accepted within 24 h of issue (5 min future skew);
  - the database refuses expired claims and refuses to delete a row before issue + 25 h;
  - 7-day purge, no tombstones (section 4.7).
- **Storage, measured:** 395 bytes per ledger row against 95 per tombstone.
- **Delivery:** guarantees G1 to G6 are separate from command idempotency. Twilio's message create documents no idempotency key (D5, verified), so delivery uses at most one automatic send plus reconciliation (D4).
- **Events:** the four time-window keys become revision-bound occurrence keys (D10).
- **SQL validation:** 28 of 28 checks on disposable PostgreSQL 17.12 and 16.15 (`docs/architecture/evidence/lc01b3_design/`).

## LC-01B.2-R4-TIMEOUT-CLOSURE (2026-12-29)

The fourth review of PR #41 at `1de3e0b` returned HOLD with one P2. The M-02 lock-acquisition loop checked its deadline only after failed attempts, slept a fixed 50 ms, and accepted a late success. This was reproduced on PostgreSQL 17.12 (20 ms budget, success at 58 to 65 ms).

- **Fix:** `database/row_revision_migration.sql`, forward and rollback (identical block). One budget (`lock_timeout`, else 30 s) counted from the transaction's start, with elapsed time summed from non-negative clock steps. Expiry is checked before and after every attempt, and back-off is capped at what remains. On expiry: 55P03, and the transaction rolls back with nothing changed.
- **Tests:** `tests/integration/operations_inbox/test_m02_lock_budget.py` (T1 to T6, both directions). `tests/test_m02_record_sync.py` now also checks the loop's structure. Test helpers reset pooled-connection settings, because `lock_timeout` is now the migration's budget.
- **Record:** [M02_ROW_REVISIONS.md](M02_ROW_REVISIONS.md), section 1C. Evidence: `docs/architecture/evidence/lc01b2_r4/`.
- Needs independent review.

## LC-01B.2-R3-DEADLOCK-CLOSURE (2026-12-29)

The third review of PR #41 at `658898e` returned HOLD with one P2. The M-02 migration's blocking `lock table loads, order_intake, order_intake_drafts` could deadlock with a link command holding its intake row. This is reproduced on PostgreSQL 17.12, together with the rollback, fresh-apply, drafts-first and mixed-order variants.

- **Fix:** `database/row_revision_migration.sql`, forward and rollback. All three tables are taken with NOWAIT, all or nothing, in a subtransaction; the script retries with none held, bounded by `lock_timeout` (30 s when unset). On refusal it raises 55P03 and changes nothing. No application code changed.
- **Not a reorder:** a blocking lock in business order still deadlocks with the movement-identity trigger's `loads` then `order_intake` order (evidence in `docs/architecture/evidence/lc01b2_r3/`).
- **Tests:** `tests/integration/operations_inbox/test_m02_lock_order.py` (L1 to L7), M8a's wait helper, the rollback parser, and `tests/test_m02_record_sync.py`, which keeps the record's SQL verbatim with the file.
- **Record:** [M02_ROW_REVISIONS.md](M02_ROW_REVISIONS.md), section 1B.
- Still tracked separately: LC-08-SCHEMA-01, AUTH-READ-01, backup restoration and the legacy Streamlit inbox bypass.
- Needs independent review.

## LC-01B.2-R2-CLOSURE (2026-12-28)

The second independent review of PR #41 at `8e6ea09` returned HOLD. It confirmed the original four P2 findings closed and raised three P2 findings and one P3, now closed on the same branch with the M-02 architecture retained. The canonical record is [M02_ROW_REVISIONS.md](M02_ROW_REVISIONS.md), section 1A.

- **R2-P2-01:** Streamlit snapshots are per record, with a release generation in the widget keys (`ui_components/revision_snapshot.py`, `pages_app/dispatch_board.py`).
- **R2-P2-02:** the M-02 rollback takes `ACCESS EXCLUSIVE` on the three tables, in the forward order, before sampling the floor. The forward migration takes the same locks first.
- **R2-P2-03:** inbox mutations return the revisions they left, and the web re-pins to them.
- **R2-P3-01:** the browser mock enforces both revision contracts.
- Reproductions at `8e6ea09`: `docs/architecture/evidence/lc01b2_r2/`. Closure tests: `tests/integration/operations_inbox/test_lc01b2_r2_closure.py`, M8a and M8b in `test_m02_row_revision_migration.py`, and `web/e2e/lc01b2-version-isolation.spec.ts`.
- Still tracked separately: LC-08-SCHEMA-01, AUTH-READ-01, backup restoration (manual procedure) and the legacy Streamlit inbox bypass.
- Needs independent review; the implementer cannot certify it.

## LC-01B.2-P2-CLOSURE: M-02 row revisions (2026-12-28)

The independent review of PR #41 at `c85982c` was HOLD with four P2 findings, now closed on the same branch. The canonical record is [M02_ROW_REVISIONS.md](M02_ROW_REVISIONS.md).

- **Migration M-02** (`database/row_revision_migration.sql`, owner-approved, disposable databases only) adds a trigger-maintained BIGINT `row_revision` to `loads`, `order_intake` and `order_intake_drafts`, plus `row_revision_floor` as the rollback/reapply safeguard. It is certified on PostgreSQL 16.15 and 17.12.
- All version contracts use `expected_row_revision`. Inbox link and update-load also send `expected_load_row_revision`. Revisions are checked before no-op filtering and side effects. Streamlit binds every submit to the revision captured when the form was opened.
- Reproductions at `c85982c`, with their output, are in `docs/architecture/evidence/lc01b2_p2/`. Closure tests are in `tests/integration/operations_inbox/test_lc01b2_p2_closure.py`.
- **Outstanding:** LC-08-SCHEMA-01 (`save_dispatch_progress` columns have no migration; not fully certified). The direct Streamlit inbox call to `update_load_from_inbox_item` does not send revisions. AUTH-READ-01 and the residual static coverage guard P3 remain.
- The remediation needs independent review; the implementer cannot certify it.

## LC-01B.2 Exact identifiers and mandatory concurrency (2026-12-22)

Branch `feat/lc-01b-2-identifiers-concurrency` from master `c819caf` (PR #40 squash). Design, coverage matrix and limitations: [LC_01A_COMMAND_BOUNDARY.md](LC_01A_COMMAND_BOUNDARY.md), section 0A.

- All 16 matrix rows (15 commands) require their contract: `expected_updated_at`, plus `expected_status` (transition) or the expected driver and truck (assignment); `close_work_item` requires `expected_review_status`. Missing → 422 before any transaction; stale → 409 with `details.reason = "stale_version"` (`StaleVersionError`, a `ConflictError`) and no write. Checked inside the write transaction; the inbox target-load check runs after the EI-1A email guard to keep its lock order.
- `updated_at` is the version token (existing triggers). **No migration.**
- Load ids are exact decimal strings in every request and response; the load read projections use `read_records`. Web types regenerated.
- Web pins versions when a record is opened or selected, keeps stale explanations per record across refresh and reload, and mounts record state per id. Streamlit callers pass the frame's `updated_at`; no new Streamlit functionality.
- Behaviour change: two writers at the same version → `[200, 409]` (F3 and the same-customer convergence test updated).
- Limitation: `save_dispatch_progress` columns have no repository migration (pre-existing drift), so its stale case is certified with a mocked connection only.
- **Gate B1 closed** on the owner's confirmation. **AUTH-READ-01** and the **residual static coverage guard P3** stay separate follow-ups.

## LC-01B.1 Shared current-account authorization (2026-12-21)

Branch `feat/lc-01b-1-authorization` from master `d31679f` (PR #39 merge). Design and coverage matrix: [LC_01A_COMMAND_BOUNDARY.md](LC_01A_COMMAND_BOUNDARY.md), section 0.

- `application/auth/current.py::authorize_current` runs first inside the write transaction of all 27 human commands. It checks the session role, then the human-session origin, then the share-locked current account and its current role.
- `AuthenticatedActor.origin` separates signed human sessions from static `API_AUTH_TOKENS` identities. Every static token is refused by human commands, even one whose actor matches an active account. Service entry points are unchanged and take no human actor.
- Development mode is removed in the API and Streamlit, for reads and writes. Tests use synthetic accounts (`tests/auth_support.py`, real `app_users` rows on disposable PostgreSQL).
- Customer confirmation uses the shared helper; PR #39 safeguards are unchanged.
- The new PostgreSQL matrix found that `create_load_from_work_item` and `update_load_from_work_item` turned refusals into `CommandFailedError`; fixed.
- No migration. **Open gate B1:** production static-token usage is unknown and must be confirmed by the owner before merge.
- **P2 closure (independent review of 17b5a14):**
  - P2-01: sessions are bound to the immutable `app_users.id`; email reuse cannot revive them; tokens without an id are invalid, so every user signs in once more after deploy.
  - P2-02: the attach pre-check runs before any storage access, and a write transaction that fails before its commit is attempted removes that request's staged file.
  - P3-01: the coverage guard only counts checks that always run before the first transaction, with nothing after a `return` or `raise`.
  - Evidence: `tests/integration/operations_inbox/test_lc01b1_p2_closure.py`, where 11 of 16 tests fail at 17b5a14.
  - The independent review of the remediation found a test-support defect (F1: synthetic ids broke a PR #39 test when suites share one database). All explicit-id test accounts now go through `provision_synthetic_account`, which keeps the id sequence above them. Shared-database runs pass in both orders.

## EI-1A-WEB-01-FINAL-P3-CLOSURE (2026-12-21)

R5-01: the Customer panel is keyed by work item, so a choice and its captured state never carry over. R5-02: a refused confirmation clears the choice, the reason stays visible, and the same customer can be chosen again from refreshed state. R5-03: the test helper no longer sends an implicit id 0; there are direct customer-not-found tests and empty or whitespace-only name tests. There is no contract, authorization or schema change.

## EI-1A-WEB-01-FINAL-CLOSURE (2026-12-21)

The owner decided to make the protected confirmation contract mandatory and to close the three remaining P3s from the P2 review.

- **Mandatory contract.** `POST /work-items/{id}/confirm-customer` requires `customer` (the name exactly as presented), `customer_id`, `expected_revision` and `expected_evidence_fingerprint`. A missing or incomplete request gets 422. `confirm_work_item_customer` requires the same values, and the name-only path is gone.
  - Callers: the API router is the only production caller (the Web Inbox uses it). There are no Streamlit, service, worker or script callers.
  - The integration tests now build the request with `harness.protected_confirmation()` / `protected_confirmation_kwargs()`, which reproduce what the Web client sends.
  - Tests whose point was that a variant spelling (case, whitespace, NFD) confirms the canonical record now assert that it is refused (`customer_identity_changed`) and that the exact presented name binds. Ambiguity is still refused (`customer_ambiguous`).
- **R-02.** The identical-retry shortcut also requires the latest confirmation's recorded role to still grant confirmation, as `resolve_customer_authority` does; otherwise the request is recorded anew.
- **R-03.** The panel binds the chosen customer to the revision and fingerprint on screen *when it was chosen*. Confirm sends that snapshot, never a refreshed one. If the item changes afterwards, the panel says so and the server refuses the stale choice.
- **R-04.** The confirmation-state tests clear the customer master per test (it is not among the harness's reset tables), and the exact-set candidate assertions are restored.
- **Unchanged:** current-account authorization (read path and command), transactional validation, customer-master locking, idempotency. There is no schema change.

## EI-1A-WEB-01-P2-CLOSURE (2026-12-21)

The independent review of PR #39 at `1d9c33f` returned HOLD with P2-01, P2-02, P2-03 and P3-01. Each was reproduced on that head with its own API, then closed with no schema change:

- **P2-01, stable identity.** `confirm-customer` accepts a *selection*: `customer_id`, `expected_revision` and `expected_evidence_fingerprint`, all three or none. Under the existing locks, the selected record is read by ID. The request is refused with `customer_identity_changed` unless `customer` is still that record's exact name and that name still identifies only that record. A rename, or an old name given to another record, can't redirect the confirmation.
- **P2-02, concurrency.** The read model returns `confirmation_revision` (the latest confirmation ID, or "0" when none) and `evidence_fingerprint` (the existing `evidence_fingerprint`). Both are checked inside the confirm transaction, after the work-item row lock, which serializes confirmations. A mismatch is refused with `customer_confirmation_conflict` or `customer_evidence_changed`, and the current confirmation is kept.
- **P2-03, current account.** The read path share-locks and re-reads the account with `lock_current_account`. A disabled or unknown account gets 403. An account whose current role can't confirm gets no candidates and `can_confirm: false`.
- **P3-01, idempotent retries.** A request with the same customer ID, evidence fingerprint and actor as the latest confirmation returns it (`recorded: false`) instead of adding history. A different customer, changed evidence or a different actor is still recorded.
- **Contract:** a `customer`-only request keeps the original typed-name contract. `test_ei1a_customer_identity.py::test_client_supplied_customer_id_and_role_are_ignored` asserted that a stray `customer_id` was ignored. It now asserts that one can't steer the confirmation (422 alone, 409 when mismatched), and it was renamed.
- **Web:** the panel sends the full selection from the state on screen and has wording for the three new reasons. A refusal now stays visible after the refreshed state closes the picker. This was found by the two-operator browser test.

## EI-1A-WEB-01 Web customer confirmation (2026-12-20)

Branch `feat/ei-1a-web-01` from master `7859e56` (PR #38 merge). Follows [TMS_ARCH_03_DIRECTION.md](TMS_ARCH_03_DIRECTION.md).

- **Backend (read-only, additive):** `GET /api/v1/work-items/{id}/customer-confirmation` returns:
  - the item's customer-authority state: `verified`, `confirmed`, `needs_confirmation`, `stale`, `blocked` or `not_applicable`, with the canonical reason;
  - the authorized customer and the latest recorded confirmation;
  - the customer-master records a confirmation may name now.

  Every decision reuses `resolve_customer_authority`, `resolve_label_identity` and `confirmation_ineligibility`. A lookup failure reads as `blocked / lookup_unavailable`. All IDs are decimal strings. The existing `confirm-customer` command is unchanged and re-decides everything under lock. There is no schema change and no migration.
- **Web:** a Customer panel in the Inbox work item, with:
  - the state and the reason in plain words;
  - suggested and eligible customers as radio rows, with ambiguous names disabled;
  - an explicit Confirm action, gated on `can_confirm`;
  - refresh of the detail, the confirmation state and the lists after a confirmation;
  - a re-read on refusal.
- **Finding fixed in the web client:** Create and Update sent `parsed_data` as `approved_fields`. Its sender-derived `Customer` contradicts a confirmed different customer and was refused as `customer_mismatch`. They now send the server's authorized customer.
- **Phones:** the Inbox grid used `1fr` below 960 px, which widened the page to its widest child (about 740 px on a phone). It is now `minmax(0, 1fr)`, CSS only.
- **Tests:**
  - `tests/integration/operations_inbox/test_ei1a_web_confirmation_state.py`
  - `web/tests/customer-confirmation-panel.test.tsx`
  - `web/e2e/inbox-customer-confirmation.spec.ts`
  - `web/e2e/ei1a-integration-live.spec.ts`: the weak-customer test now confirms through the panel, and four live tests were added. The spec signs in once and reuses the session because of the API's 5-per-minute login limit.
- **Next:** independent review, then owner decision on merge. PostgreSQL 17 certification still cannot run here (no Docker).

## DOC-ACCESS-01 web preview and download of load documents (2026-12-19)

Branch `feat/doc-access-01` from master `9576012` (PR #37 merge). The owner accepted TMS-ARCH-03 in the same instruction; it is recorded with the reconciled roadmap in [TMS_ARCH_03_DIRECTION.md](TMS_ARCH_03_DIRECTION.md).

- **Adds:** Preview (PDF and images) and Download (every available document) in the Load Workspace Documents tab, through PR #37's content route. Also: per-row busy and error states, a processing note with a 4 s re-check while anything is pending, and a failed-upload note. `openAttachment` (Inbox) and the new `openLoadDocument` share one fetch helper (`openProtectedContent`) but keep their own routes and authorization.
- **Safety:** preview renders only allowlisted types (anything else becomes opaque bytes); download always saves opaque bytes under a cleaned filename; the blank preview tab opens inside the click and is closed on any refusal.
- **Mobile:** below 640 px the app shell stacks its navigation above the content (CSS only; desktop unchanged). Before this, the fixed sidebar pushed page content off-screen on phones.
- **Also:** `web/lib/api/generated.ts` regenerated; it had not yet picked up PR #37's content route.
- **Not done:** no Streamlit buttons (Streamlit is being retired), D1 email attachment durability, storage activation. The live Inbox attachment spec (`e2e/inbox-attachment-link.spec.ts`) needs the owner's synthetic-account stack and was not run here.
- **Next:** independent review, then owner decision on merge.

## ATTACH-DURABILITY-01 durable document storage (2026-12-18)

Branch `feat/attach-durability-01` from master `da10899`. Owner-approved design (local and private Supabase backends, `supabase:` references in `documents.file_path`, authorized content API). Project-native equivalents of toolkit PB-001, PB-002 and PB-007. Details: [DOCUMENT_LIFECYCLE.md](DOCUMENT_LIFECYCLE.md).

- **Adds:** `services/object_storage.py` (reusable, never-overwrite local and Supabase backends with timeouts and bounded retries; reference validation), recovering `finalize`, `application/documents/queries.py` and `GET /api/v1/loads/{load_id}/documents/{document_id}/content`.
- **Default unchanged:** local storage. No schema change, no dependency, no live bucket, no migration of existing documents; D1 email attachments untouched.
- **PR #36 P3s:** P3-1 (overwrite window) and P3-2 (misleading message) closed; P3-3 tests kept, race injection moved to the new window.
- **Review HOLD remediated (2026-12-18):** redirects refused and `SUPABASE_URL` reduced to a validated HTTPS origin (P2-01); no-follow, descriptor-relative opens for staged and local files, single-link staged files (P2-02); read-back verification after an upload whose responses were all lost (P2-03); one wall-clock deadline for timeouts, retries and backoff, 20 s inside the upload request, recovery only with 10 s left (P2-04); redundant staging removed after verification (P3-01).
- **Accepted P3s from the remediation review (deferred):** the deadline is not a hard bound within one trickling transfer (docs corrected); the staging folder is opened without `O_NOFOLLOW` after its symlink check; staging removal and temp cleanup are path-based, and opening a FIFO planted at a stored name would block (add `O_NONBLOCK`).
- **Recovery closure (2026-12-18):** upload-triggered recovery now claims only older events with local storage references; older `supabase:` events are left for explicit owner-scoped recovery with the full budget, so repeated uploads can no longer exhaust their attempts through shortened request budgets (regression: six uploads on slow but working storage leave the older event at 0 attempts). Retry accounting unchanged. Remote older events now wait for an operator or the document host's explicit recovery.
- **Next:** owner decision on merge; owner creates the private bucket and a server-side secret key before switching `DOCUMENT_STORAGE_BACKEND=supabase`; then DOC-ACCESS-01 (Streamlit and web buttons).

## DOC-FINALIZE-01 document finalize on the staging host (2026-12-18)

Branch `feat/doc-finalize-01` from master `8a08778` (PR #36, draft). Project-native equivalents of toolkit PB-001, PB-002 and PB-007. Details: [DOCUMENT_LIFECYCLE.md](DOCUMENT_LIFECYCLE.md).

- **Fix (EI-EVID-01 D4):** an upload is finalized on the host that staged it, right after the commit; the scheduled outbox runner skips `document.file.finalize` (`HOST_LOCAL_EVENT_TYPES`).
- **Review HOLD remediated (2026-12-18):**
    - **P2-01 storage ownership:** each storage root has a stable id in `<DOCUMENT_STORAGE_DIR>/.storage_owner` (created atomically). Uploads stamp it on the event; every host-local claim (by key, recovery, `--include-host-local-events`) requires `payload.storage_owner` to match, inside the locked claim. No or invalid identity fails closed: the upload is refused before any write and nothing host-local is claimed. Events without an owner (enqueued before this fix) are never claimed automatically and stay `pending` for an operator.
    - **P2-02 stale claims:** outbox `mark_delivered/retry/skipped/failed` are fenced by the claim's `claimed_at` + `attempt_count` (as in PR #35's worker fencing); a stale attempt records `superseded` and writes no status projection or realtime event. Result and projection commit in one transaction.
- **Not done:** durable storage (files stay on the app host's disk), a document download route, PostgreSQL 17.12 certification (no Docker here).
- **Next:** independent review of the remediation, then owner decision on merge.

## EI-ARCH-02 BEIE integration contract v1 (2026-12-16)

Branch `feat/ei-arch-02-contract` from master `a19646c`. Owner approved EI-ARCH-01 (all ten decisions, with conditions) on 2026-12-16; this is the first approved task. Project-native equivalents of toolkit PB-005, PB-006 and PB-007.

- **What it adds:** the pinned BEIE contract (`contracts/beie/v1`, BEIE merge commit `5833ff3`, BEIE PR #28 merged) and strict consumer models in `api/schemas/beie_events.py`. Details and blast radius: [BEIE_INTEGRATION.md](BEIE_INTEGRATION.md).
- **What it does not do:** no endpoint, database change, worker or delivery. Nothing calls the new module.
- **Next, each separately authorized, in order:** re-pin after the BEIE merge; hosting comparison and staging instructions; the TMS D4 document-finalize fix, the D1 interim attachment fix and the CSV importer deprecation as separate tasks; the read-only live inventory once connection details arrive.

## EI-EVAL-01B context-aware evaluation (2026-12-15)

Branch `feat/ei-eval-01b` from master `f3c054c`. Requirements reference: EI-GAP-01 and taxonomy v1. Project-native equivalents of toolkit PB-001, PB-002, PB-003 and PB-005; the toolkit is not adopted.

- **What it does:** `python scripts/evaluate_inbox_context.py` compares offline, controlled-match and database-aware conditions on the 71 synthetic messages. It needs an acknowledged disposable PostgreSQL database; details are in [evaluation/README.md](../../evaluation/README.md).
- **Results** ([results.md](../../evaluation/results/inbox_synthetic_v1_context/results.md)):
    - Intent accuracy: 39.4% offline, 42.2% controlled, 40.8% database.
    - Routing accuracy: 60.6% in all three.
    - Messages referring to a load and called New Booking: 13, 8 and 11 of 33.
    - Correct load links: 17 of 33 in the database condition, all `needs_confirmation`, none authorized.
- **Analysis:** observations and hypotheses are in [analysis/inbox_synthetic_v1_context.md](../email_intelligence/analysis/inbox_synthetic_v1_context.md).
- **Unchanged:** the EI-EVAL-01A baseline (reproduced exactly) and every production rule. The run made 0 mutations, and cleanup was verified.
- **Review HOLD remediated (2026-12-15):**
    - **P2-01 (final, `8319612`, `7a6290a`):** the evaluator creates, uses and drops a fresh `calitrans_ineval_disposable_<token>` database and never writes to the acknowledged one; it no longer infers row ownership from values. The driver guard refuses unrecognized or conflicting routing (`hostaddr`, `service`, multi-host, routing variables). The first round's signature-based ownership check (`db3b3c0`) was replaced: matching-signature operator records were deleted at `241fd44`.
    - **P2-02:** the PostgreSQL version is environment metadata, excluded from `--check`.
    - **Simplification (Option B, owner-approved 2026-12-15):** the evaluator-owned database lifecycle (`7a6290a`, `a947559`, `c4a7a80`) is replaced by the certified runner from PR #31 (`scripts/certify_partitioned.py` under `scripts/certify_expanded_suite.sh`). The evaluator keeps the hardened driver guard, URL validation, exact acknowledgement and routing-variable refusal, and requires a fresh target; it no longer creates, labels or drops databases.
    - **P2-03:** the analysis states that only `appointment_change-es` was fixed by the controlled match.
    - Metrics and predictions are unchanged. PostgreSQL 17 has not been run here.

## EI-EVAL-01A synthetic evaluation baseline (2026-12-15)

Branch `feat/ei-eval-01a` from master `a18e0f4`. Requirements reference: the accepted EI-GAP-01 assessment. Project-native equivalents of toolkit PB-005, PB-001 and PB-003; the toolkit is not adopted.

- **Taxonomy v1** (owner-approved 2026-12-15): [docs/email_intelligence/TAXONOMY_V1.md](../email_intelligence/TAXONOMY_V1.md), with a bilingual [labelling guide](../email_intelligence/LABELLING_GUIDE.md).
- **Evaluation:** `python scripts/evaluate_inbox.py`, with layout and rules in [evaluation/README.md](../../evaluation/README.md). It is offline (database and network blocked and counted) and changes no production rule.
- **Synthetic baseline** (71 messages, evaluator commit `321b954`): intent accuracy 39.4%, macro F1 0.345, routing accuracy 60.6%, critical recall 25.0%, escalation recall 0%, false-archive rate 0%. Full results are in [evaluation/results/inbox_synthetic_v1/results.md](../../evaluation/results/inbox_synthetic_v1/results.md).
- **Not operational accuracy.** Labels need an owner or independent spot-check.
- **P2 closed (2026-12-15).** 13 of 30 existing-load messages were classified as New Booking. In a controlled probe with a successful load match, 8 of the 13 stayed New Booking and only 2 became correct. Missing load context is therefore only a partial cause. Observed errors, probe evidence and unresolved causes are in [analysis/inbox_synthetic_v1.md](../email_intelligence/analysis/inbox_synthetic_v1.md). Metrics and results.json are unchanged. `--check` now also validates results.md.

## WEB-INBOX-01 (2026-12-08)

The draft branch `fix/web-inbox-01-nullable-ids` (from master `566abb0`)
fixes the pre-existing HTTP 500 in `GET /api/v1/work-items` on pages that mix
null and populated `matched_load_id`/`case_id` (`int(NaN)`) or received times
(`NaT`).

- **Change:** response-model construction only; no change to SQL,
  classification, matching or approval.
- **Results:** disposable PostgreSQL 194 passed; live browser 1 passed;
  backend 1,611 passed, 231 skipped.
- **Still outstanding:** the PostgreSQL 17 wrapper.
- **Separate from PR #29.**

**BIGINT precision (2026-12-10).** Review at `024b512` returned HOLD on one
P2. On a mixed page, `pandas.read_sql` held the nullable BIGINT columns as
float64, so `9007199254740993` was returned as `9007199254740992`.

- The two Web list queries now return exact SQLAlchemy rows
  (`db_client.read_records`).
- Identifier builders accept only integers or `None`, and refuse floats.
- The JSON integer contract is unchanged.

Evidence:
- First attempt at `024b512`: 6 failed.
- After the fix: disposable PostgreSQL 16, 201 passed (CASE suites 49).
- Browser: 2 passed.
- Backend: 1,616 passed, 238 skipped.
- Web: vitest 96 passed.

**Web Inbox identifier contract (2026-12-10).** Reproduced in Chromium at
`50f6581`: Update Load sent `9007199254740996` for matched load
`9007199254740995`. The neighbouring load was written and the work item
re-linked to it. Four service `int_or_none` helpers also rounded through
`float`.

- Web Inbox BIGINT IDs now cross the API as decimal strings and stay exact
  ints internally.
- Invalid or out-of-range IDs return 422 before any command.
- The service helpers convert exactly.
- The client never applies `Number()` to an identifier.
- **Compatibility:** Web Inbox response IDs are now JSON strings. Request
  JSON integers up to 2^53 − 1 are still accepted.

Evidence:
- Browser: 4 passed.
- Disposable PostgreSQL 16: 211 passed (CASE suites 49).
- Backend: 1,723 passed.
- Web: vitest 116 passed.

Still open:
- the PostgreSQL 17 wrapper;
- integer IDs in the Loads, Dispatch and realtime APIs;
- the remaining repository float helpers;
- the Streamlit record set.

**Certification follow-up (2026-12-10).** Certification of `b9fd62f`
confirmed the BIGINT correction and raised two findings, both fixed.

1. **Negative zero.** `"-0"` was accepted and cached under a different key
   from realtime's `"0"`. The strict boundary now rejects it, browser
   navigation canonicalizes it to `"0"`, and realtime invalidation uses the
   canonical key.
2. **Oversized text.** The four service helpers raised `ValueError` past
   4,300 digits. They now never raise, and anything beyond BIGINT is
   `None`.

Seeded property tests (no new dependency):
- Python: 23 (7 failed on `b9fd62f`).
- Web: 6 (3 failed on `b9fd62f`).

Other results:
- Browser: 5 passed.
- Disposable PostgreSQL 16: 211 passed (CASE suites 49).
- Backend: 1,746 passed.
- Web: vitest 122 passed.

Documented separately, not fixed: the pre-existing `1e309` HTTP 500 in the
shared 422 envelope (reproduces on `566abb0`).

**Invalid identifier became an unlink (2026-12-11).** Review of `3d7e459`
returned HOLD.

- **Defect:** `update_operations_case(linked_load_id="9223372036854775808")`
  committed a closed, reassigned and unlinked case with a note, history
  and events. On `566abb0`, PostgreSQL rejected the value and rolled back.
- **Fix:** `_supplied_bigint_id` at the command boundary.
  - Explicitly missing (None/NaN/blank) still unlinks.
  - Valid values are exact.
  - Anything else raises `InvalidIdentifierError` before any write.
  - `int_or_none` stays non-throwing for readers.
- **Other helper call sites:** inspected, all no-op or `coalesce` on
  `None`.

Evidence:
- New snapshot tests: 31 (11 fail on `3d7e459`, 11 on `566abb0`).
- Disposable PostgreSQL 16: 242 passed (CASE suites 49).
- Browser: 5 passed.
- Backend: 1,746 passed.
- Web: vitest 122 passed.

**NumPy missing values (2026-12-11).** Review of `64eca7e` returned HOLD.

- **Defect:** `np.float32("nan")` and `np.datetime64("NaT")` raised
  `InvalidIdentifierError` where `3d7e459` unlinked.
- **Fix:** missing is now any scalar for which `pd.isna` is true (the same
  set as `int_or_none`); array-likes are still rejected. All other rules
  are unchanged.

Evidence:
- Snapshot tests: 60 (7 fail on `64eca7e`).
- Disposable PostgreSQL 16: 271 passed (CASE suites 49).
- Browser: 5 passed.
- Backend: 1,746 passed.
- Web: vitest 122 passed.

**NumPy durations (2026-12-11).** Review of `bb8fe11` returned HOLD.

- **Defect:** `np.timedelta64(7, "ns")` (and the `M`, `Y` and generic
  units) passed the integral check and relinked the case to load 7. Other
  units raised a raw `TypeError`.
- **Fix:** every non-missing `datetime64`/`timedelta64` is rejected before
  the integral branch. NaT still unlinks, and integers stay exact.

Evidence:
- Snapshot tests: 98 (12 fail on `bb8fe11`).
- Disposable PostgreSQL 16: 309 passed (CASE suites 49).
- Browser: 5 passed.
- Backend: 1,746 passed.
- Web: vitest 122 passed.

See [WEB_INBOX_01_NULLABLE_IDS.md](WEB_INBOX_01_NULLABLE_IDS.md).

## EI-1A + EI-PREREQ-01 integration (2026-12-08)

**ARCH-31-04 test closure (2026-12-14).**
- **Tests:** the seven review probes are now permanent regressions:
  - a deleted grantor;
  - foreign database and table OIDs;
  - `--status` reporting an identity failure;
  - a renamed role without TRUNCATE;
  - the rename race during apply, under both safeguards.
- **Documented:** the strict renaming behavior (renaming any recorded
  role blocks the whole rollback) and six residual limitations.
- **Unchanged:** no product code and no schema.
- **Still open:** PostgreSQL 17 certification and owner approval.

**ARCH-31-04 role identity (2026-12-14).**
- **Finding:** a rollback granted TRUNCATE to a role that had taken a
  renamed grantee's name. Reproduced at `7ebe9e0`: exit 0, with the
  replacement role (OID 22801) in the ACL.
- **Evidence:** it now records database, table, owner, grantor and
  grantee OIDs (PUBLIC = 0).
- **Restore:** `restore_customer_acl.py` validates every identity before
  plan and apply. It refuses renamed, deleted or replaced roles, a replaced
  table or owner, another database, and evidence without identity (exit 1,
  no writes). It verifies the restored ACL by OID.
- **No override:** recovery in those cases is manual.
- **Schema change:** five nullable columns on the two evidence tables.
  Owner approval is pending.

Details: "ARCH-31-04" in [PHASE_EI_PLAN.md](PHASE_EI_PLAN.md).

**CTMS-DB-RECOVERY-FINAL (2026-12-13).**
- **ARCH-31-01:** GRANT/REVOKE take no table lock. The hardening
  migration now freezes the customers ACL row first, with an owner
  self-grant that changes nothing and is held to commit, so concurrent
  ACL changes wait or make it fail atomically. It also verifies exact
  (grantor, grantee, privilege, grantable) tuples instead of counts.
  There is a grant-swap regression.
- **ARCH-31-03:** the Docker wrapper declares its container's bridge
  address (`CERT_EXPECTED_SERVER_ADDRESS`, from `docker inspect`). The
  partitioned runner accepts loopback or exactly that private address;
  all other identity and safety checks are unchanged.
- **Status:** PR #31 stays draft. Owner approval of the migration is
  pending, and PostgreSQL 17 cannot run here.

Details: "CTMS-DB-RECOVERY-FINAL" in [PHASE_EI_PLAN.md](PHASE_EI_PLAN.md).

**CTMS-DB-RECOVERY-REVIEW (2026-12-13).**
- **ARCH-31-01:** `restore_customer_acl.py` accepts only the installed
  execution (its transaction wrote the `schema_migrations` row: `xmin`
  plus `applied_at` = `transaction_started_at`). Anything else is refused
  before any change.
- **ARCH-31-02:** an installation without matching evidence is legacy:
  `--status` and `--apply` exit 2, and nothing is synthesized.
- **ARCH-31-03:** `certify_partitioned.py` verifies the cluster's system
  identifier out of band (plus loopback, superuser, fresh, major) before
  any database operation, always drops and verifies its partition
  databases, and fails partitions that execute no test.

Details: "CTMS-DB-RECOVERY-REVIEW" in [PHASE_EI_PLAN.md](PHASE_EI_PLAN.md).

**CTMS-DB-MIGRATION-RECOVERY (2026-12-13)**, branch
`fix/db-migration-recovery` from master `7b97194`.

- **Finding 1:** the hardening migration now records the complete
  pre-migration customers ACL and trigger mode in append-only evidence
  tables, in the same transaction as its `schema_migrations` row.
  `scripts/restore_customer_acl.py` restores it exactly (plan, then
  `--apply`, verified, otherwise rolled back).
- **Finding 2:** the expanded PostgreSQL suite gave 8 failures and 105
  errors in one shared session. Root causes:
  - environment leak of QA mode into SQLite unit tests;
  - naive `;` SQL splitting;
  - a load-query fixture broken since August;
  - hidden migrated-schema dependencies;
  - one **product** defect: reclaim cutoffs were naive UTC and depended on
    the session TimeZone. It is now fixed with timezone-aware cutoffs.

  The single-session run now passes (2,374), and the new partitioned
  runner `scripts/certify_partitioned.py` (PostgreSQL 17 wrapper:
  `scripts/certify_expanded_suite.sh`) gives each database module its
  own fresh database: 50 of 50 partitions.

**Blocker:** PostgreSQL 17 needs Docker, which is unavailable here.

Details: "CTMS-DB-MIGRATION-RECOVERY" in [PHASE_EI_PLAN.md](PHASE_EI_PLAN.md).

**Review round 8: dependency-safe TRUNCATE revocation (2026-12-12).**
The hardening migration failed with 2BP01 on delegated TRUNCATE grants
(reproduced on PostgreSQL 16). It now:
- revokes TRUNCATE on customers grant by grant, leaves first, acting as
  each grantor through SET ROLE, with no CASCADE;
- verifies progress and that no non-superuser role can still TRUNCATE
  (inheritance included);
- fails the whole transaction with a clear "unsupported ACL configuration"
  message otherwise;
- prints exact rollback statements.

Commands also treat a runtime role that can TRUNCATE customers as guard
drift. Deployment requirements: migrations run as a superuser (or as an
owner able to SET ROLE to each grantor); the application connects as a
non-superuser.

Evidence:
- ACL tests: 8 passed, 1 skipped (5 fail at `b2a61c1`).
- Combined certification: 544 passed.
- Browser: 5 and 5 passed.

Details: "PR #29: review round 8" in [PHASE_EI_PLAN.md](PHASE_EI_PLAN.md).

**Review round 7: customer-master enforcement integrity (2026-12-12).**
Reproduced at `c6a18c1`: with the guard trigger disabled or dropped, an
in-flight rename let an update commit (200); a loads-first TRUNCATE
deadlocked (40P01).
- Every customer-authorized command now locks `customers` in ROW EXCLUSIVE
  mode, which blocks disabling or dropping the trigger and TRUNCATE until
  commit. It then verifies the guard from the catalogs: trigger enabled
  ALWAYS, its events and column, and the function body hash. Drift is a
  409 `customer_master_guard_unavailable` with zero writes.
- New migration `customer_master_guard_hardening_migration.sql`: ENABLE
  ALWAYS, and TRUNCATE revoked from every role. **Owner approval
  required.**
- Limitation: a concurrent `create or replace function` by the function's
  owner is not lockable; it needs a dedicated migration-owner role.

Evidence:
- Combined certification: 536 passed.
- Browser: 5 and 5 passed.
- Backend: 1,789 passed.

Details: "PR #29: review round 7" in [PHASE_EI_PLAN.md](PHASE_EI_PLAN.md).

**Review round 6: lock architecture and preview completeness
(2026-12-12).** Review of `16327cd` returned HOLD on F1, F2 and the
migration.
- **F1:** the round-5 row trigger deadlocked a customer-only rename against
  an update (the row lock precedes a BEFORE ROW trigger). It is replaced by
  `customer_master_lock_migration.sql`. Inbox commands hold one global
  advisory lock SHARED from right after the intake lock; a statement
  trigger only *tries* it EXCLUSIVE (55P03, retryable); the admin writer
  waits for it first. There is no wait cycle.
- **F2:** preview completeness is judged on the stored, untrimmed value.

The new migration replaces the round-5 one and **needs owner approval**.
Apply it before deploying this code. PR #29 stays a draft.

Evidence:
- Combined certification: 524 passed.
- Browser: 5 and 5 passed.
- Backend: 1,787 passed.

Details: "PR #29: review round 6" in [PHASE_EI_PLAN.md](PHASE_EI_PLAN.md).

**Review round 5: customer-master TOCTOU and historical previews
(2026-12-12).** Review of `c2ff6c4` returned HOLD on F1 and F2. Both are
reproduced and now closed:
- **F1:** an in-flight customer rename made a stale candidate set authorize
  a now-ineligible customer (200). Inbox decisions now take shared advisory
  locks per customer-identity key group, and customer-master writes take
  exclusive ones through a trigger (round-5 migration, superseded in round 6).
- **F2:** a full-length (1,800-character) historical preview no longer
  proves a document's identity; only a complete preview revalidates.

Evidence:
- New tests: 18 (8 fail on `c2ff6c4`).
- Combined certification: 516 passed.
- Browser: 5 and 5 passed.
- Backend: 1,778 passed.

Details: "PR #29: review round 5" in [PHASE_EI_PLAN.md](PHASE_EI_PLAN.md).

**Review round 4: F1 and F2 with confirmation freshness (2026-12-12).**
Review of `241e9e7` closed F4 and kept F1 and F2 open. Both were reproduced
with records written by the actual older ingestion code (`8f8cc42`,
`5e1c683`) in the same disposable database, and are now closed:
- **F1:** a historical email label never authorizes, whatever the current
  number of matching customer-master records; it only limits confirmation.
  Confirmations are revalidated against the current evidence at every
  command (`confirmation_ineligibility`); a renamed-away or deleted
  customer is `customer_confirmation_stale`.
- **F2:** provenance is kept per source. Attachments are trusted per
  attachment (current version, or revalidated against their persisted
  `text_preview`), so unreliable email labels cannot override them.

Evidence:
- New tests: 15 (11 fail on `241e9e7`).
- Combined certification: 498 passed.
- Browser: 5 and 5 passed.
- Backend: 1,776 passed.

Details: "PR #29: review round 4" in [PHASE_EI_PLAN.md](PHASE_EI_PLAN.md).

**Review round 3: F1, F2 and F4 (2026-12-12).** Review of `c6f8cb0`
returned HOLD on F1, F2 and F4. All were reproduced with records written by
earlier revisions (git worktrees ingesting genuine MIME into the same
disposable database) and are now closed:
- **F1:** provenance markers are versioned (`_customer_provenance_version`).
  Older markers are revalidated against the customer master, never trusted.
- **F2:** losing the email's raw spelling downgrades only the email labels.
  Attachment claims still decide, and the downgraded labels limit
  confirmation. A line holding only U+200B no longer breaks raw alignment.
- **F4:** detail `allowed_actions` runs the command guard's own decision
  against the load's current owner and booking.

Evidence:
- New tests: 11 (8 fail on `c6f8cb0`), plus 15 unit tests.
- Combined certification: 483 passed.
- Browser: 5 and 5 passed.
- Backend: 1,772 passed.

Details: "PR #29: review round 3" in [PHASE_EI_PLAN.md](PHASE_EI_PLAN.md).

**Review round 2: F1, F2 and F4 (2026-12-11).** Review of `5e1c683` kept
F3 and F5 closed and returned HOLD on F1, F2 and F4. All were reproduced
through genuine MIME ingestion and are now closed:
- **F1:** U+200B was deleted from the "raw" spelling, so an A label updated
  B's load. Original characters are now all kept. Historical records with
  ambiguous provenance need renewed confirmation, limited to the possible
  records.
- **F2:** attachment customer claims were persisted but ignored. They now
  join the evidence pool; conflicts fail closed with zero writes.
- **F4:** routing and `allowed_actions` now use the guard's own decision
  (`email_load_action_state`). `update_existing_load` appears only when
  authority resolves and owns the load.

Evidence:
- New tests: 15 (11 fail on `5e1c683`).
- Combined disposable PostgreSQL 16: 472 passed (CASE suites 49).
- Browser: 5 and 5 passed.
- Backend: 1,757 passed.
- Web: vitest 122 passed.

Details: "PR #29: review round 2" in [PHASE_EI_PLAN.md](PHASE_EI_PLAN.md).

**Review findings reconciled (2026-12-11).** All five findings from the
review of `6e48119` were still reproducible on `350bee0`, and are now
closed:
- **F1:** inline security banners no longer drop raw evidence; unalignable
  raw evidence makes the labels weak.
- **F2:** document customer claims are resolved raw-first and must match
  the authority; document labels are kept beside raw email evidence.
- **F3:** the ownership check locks the load `FOR NO KEY UPDATE`, so
  concurrent updates serialize instead of deadlocking.
- **F4:** labels resolving to more than one identity route to Review with
  no matched load.
- **F5:** ownership-lookup outages return `lookup_unavailable`.

Evidence:
- New tests: 19 (13 fail on `350bee0`).
- Combined disposable PostgreSQL 16: 457 passed (CASE suites 49).
- Browser: 5 and 5 passed.
- Backend: 1,757 passed.
- Web: vitest 122 passed.

Details: "PR #29: independent review findings reconciled" in
[PHASE_EI_PLAN.md](PHASE_EI_PLAN.md).

**Master `99e965b` (PR #30) merged into PR #29 (2026-12-11).**
- *Conflicts:* one textual (this file; both sections kept). The
  confirm-customer route was aligned with master's Web Inbox ID contract
  (validated path ID, string `work_item_id`/`confirmation_id`), and the
  generated types were regenerated.
- *Test adaptations:* PR #30's mutation tests and browser rows now carry
  legitimate EI-1A customer and booking evidence, because PR #29's guard
  correctly refused bare emails. A new test checks that an exact but wrong
  target is refused with zero writes. Two browser waits were made
  race-free.

Evidence:
- Disposable PostgreSQL 16: 438 passed, twice (CASE suites 49).
- Browser: EI-1A 5 passed, Web Inbox 5 passed (four runs).
- Backend: 1,757 passed.
- Web: vitest 122 passed.

Remaining:
- EI-1A-WEB-01 (must use string IDs);
- the PostgreSQL 17 wrapper;
- the later-email P3;
- the 409 UX;
- PR #30's separate carried items.

Details: "Integration of master `99e965b`" in
[PHASE_EI_PLAN.md](PHASE_EI_PLAN.md).

**Raw customer-label evidence (2026-12-10).** Investigated from `8f8cc42`
through real email ingestion. Demonstrated: ingestion and extraction turn
U+00A0, U+2007 and U+202F into a space, but PostgreSQL keeps them distinct.
An email labelled with customer A (`Harbor<NBSP>Logistics`) therefore updated
customer B's load (`Harbor Logistics`, 200), created loads owned by B, and
merged contradictory A/B labels.

- Ingestion stores each customer label's raw spelling in
  `parsed_data._customer_raw_evidence`. `raw_text` stays the normalized
  classification text, and the parser is unchanged.
- `resolve_label_identity` resolves labels in PostgreSQL, raw spelling
  first. The normalized spelling is a fallback only when the raw one names
  no record. Authority carries the master `customer_id`.
- A customer-master lookup outage fails closed (`lookup_unavailable`).
- The permanent customer-identity invariants are in
  [PHASE_EI_PLAN.md](PHASE_EI_PLAN.md), *PR #29: raw customer-label evidence*.

Evidence:
- First attempt at `8f8cc42`: 8 failed.
- After the fix: 19 of 19, three runs.
- Disposable PostgreSQL 16, en_US.UTF-8: 301 passed, twice (CASE suites 49).
- Authentication tests: 256 passed.
- Browser: 5 passed.
- Backend: 1,620 passed, 352 skipped.

Still open: the PostgreSQL 17 wrapper (no Docker daemon here) and the Web
confirmation UI (EI-1A-WEB-01). Confirmations recorded before this change
read as stale, because the fingerprint now includes the label spellings
(QA data only).

**Load customer-ownership remediation (2026-12-09).** Review at `299f6db`
returned HOLD on one P2: confirming the NBSP customer authorized updating the
regular-space customer's load. The Python scoping key treated U+00A0 as
whitespace.

- The target load's customer now resolves uniquely to a customer-master ID
  in PostgreSQL and is compared by ID.
- Ambiguous and unresolved ownership are rejected.
- Label comparisons and label conflicts are decided in PostgreSQL.

Evidence:
- Disposable PostgreSQL 16, en_US.UTF-8: 282 passed (CASE suites 49).
- Browser: 5 passed.
- Backend: 1,620 passed, 333 skipped.

Still open: the PostgreSQL 17 wrapper (Docker Hub blocked here) and the Web
confirmation UI.

**Customer identity and stale-session remediation (2026-12-09).** Review at
`3fc87a4` returned HOLD on two P2s; both are fixed.

- **P2-01:** the customer-master ID is the authority. Selection and
  confirmed-customer comparisons run in PostgreSQL with one NFC, whitespace
  and ASCII-case key, so Straße no longer binds Strasse. Ambiguity is
  rejected, and loads persist the canonical name.
- **P2-02:** a new confirmation requires the caller's current active,
  authorized `app_users` account; historical confirmations are unchanged.

Evidence:
- Disposable PostgreSQL 16 (UTF-8): 259 passed (CASE suites 49).
- Browser: 5 passed.
- Authentication tests: 236 passed.
- Backend: 1,620 passed, 310 skipped.

Still open: the PostgreSQL 17 wrapper (Docker Hub blocked here) and the Web
confirmation UI (EI-1A-WEB-01).


**Customer master and load persistence (2026-12-09).** Dispatcher
confirmation now requires a unique customer-master match and records its
ID and canonical name. First email-originated single and child creation
persist the customer returned by the shared authority guard. See the
remediation entry in [PHASE_EI_PLAN.md](PHASE_EI_PLAN.md). Current-account
authorization and Web readiness remain open.

**Child-approval ownership reconciled (2026-12-08).** A valid server-side
customer confirmation now resolves weak or missing customer evidence in
`approve_container_movements`, through the shared
`resolve_customer_authority`.

- The confirmation must equal the draft customer.
- Contradictory labels, stale or forged confirmations, and a differing
  unconfirmed weak value stay blocked.
- Confirmation storage is hardened: the recorded role is re-checked, the
  fingerprint binds the intake, and customer values are validated.

Evidence:
- Disposable PostgreSQL 16: 236 passed (CASE suites 49).
- Browser: 5 passed.
- Backend: 1,620 passed, 287 skipped.

Still open: the PostgreSQL 17 wrapper (no Docker here) and the Web
confirmation control (EI-1A-WEB-01).

**PR #29 customer-authorization remediation (2026-12-08).** Review at
`1b52036` returned HOLD on three P2s: echoed weak customers authorized
mutations, conflicting customer labels depended on their order, and
weak-customer first creation was allowed. All three are fixed.

- Customer evidence keeps every claim with its provenance, and routing is
  separated from authorization.
- Mutations require a single verified label, or a server-side confirmation
  (`POST /api/v1/work-items/{id}/confirm-customer`, `WORK_ITEM_MANAGE`,
  stored in `dispatcher_actions` and bound to the evidence).
- `approved_fields.Customer` never authorizes on its own.

Evidence:
- Disposable PostgreSQL 16: 215 passed (all eleven CASE suites).
- Browser: 5 passed.
- Backend: 1,620 passed, 266 skipped.

Still open:
- the PostgreSQL 17 wrapper (no Docker here);
- the PR #28 ownership check against weak customers (needs a decision);
- the Web confirmation control (EI-1A-WEB-01).

**PR #29 review remediation (2026-12-08).** Review at `1e128c7` returned
HOLD on two EI-1A P2s; both are fixed.

- **P2-01 (CASE-008/009):** customer evidence is now classified by
  provenance. Weak sender-derived customers route for review only when at
  least two exact identifiers corroborate one load, and they never authorize
  a mutation. Labeled or dispatcher-confirmed customers scope matching.
- **P2-02:** the single-load create locks the intake before its slot-null
  retry check, so an overlapping identical request returns the original
  load.

Evidence:
- Disposable PostgreSQL 16, including all eleven CASE suites: 204 passed.
- Browser: 4 passed.
- Backend: 1,620 passed, 255 skipped.
- Web: tsc and lint clean; vitest 96 passed.

Still open:
- the PostgreSQL 17 Docker wrapper (no Docker here);
- a product decision on confirming weak customers in the Web UI;
- the separately recorded pre-existing mixed-null Inbox list P2.

Details: "PR #29 review remediation" in [PHASE_EI_PLAN.md](PHASE_EI_PLAN.md).

**Draft integration branch `feat/ei1a-movement-integration`, local HOLD.**
- Base: master `566abb0` (includes PR #28).
- The EI-1A checkpoint `7463972` was cherry-picked with its history
  preserved; the checkpoint branch is untouched.
- PR #28's child approval and slot-aware schema stay authoritative.
- Single-load retries are slot-scoped. Mixed child/single modes are rejected
  without writes.
- EI-1A matching is enforced inside `approve_container_movements` before
  first-approval writes. Exact retries do no lookup.

P1-01 and P1-02 reproduce on master and are closed here (API, Streamlit and
browser for P1-01; API and Streamlit for P1-02).

Evidence:
- Disposable PostgreSQL 16: 150 passed.
- Browser to FastAPI: 4 passed.
- Backend: 1,620 passed, 244 skipped.
- Web: tsc and lint clean; vitest 96 passed.

Still outstanding:
- the PostgreSQL 17 Docker wrapper (no Docker here);
- independent P1 review;
- the pre-existing Web list `int(NaN)` 500;
- the 409 messaging UX finding;
- the separately documented P3.

Details: "Integration with EI-PREREQ-01" in [PHASE_EI_PLAN.md](PHASE_EI_PLAN.md).
No merge, deployment, persistent QA, PR #19/#27 change or EI-1B/C/D.

## EI-PREREQ-01

The dedicated branch `feat/ei-prereq-01-movement-identity` is based on
`978ce8abdd69dac47fa155cb29b4147542bb5371`. See the
[approval contract and deployment plan](EI_PREREQ_01_MOVEMENT_APPROVAL.md).
The existing [EI-1A checkpoint](https://github.com/Vreza75/calitrans_tms/tree/746397200eb3a9979151af9eb55a22eb83804cd4)
retains its separate HOLD. The prerequisite does not close P1-01 or P1-02.
Phase 10D history and PR #19/#27 are separate.

**PR #28 review remediation (2026-12-07).** Independent review at reviewed
HEAD `a87b9b205` returned HOLD on two findings; both remediated on this
branch - see [EI_PREREQ_01_MOVEMENT_APPROVAL.md](EI_PREREQ_01_MOVEMENT_APPROVAL.md)'s
"PR #28 review remediation" entry for full detail. P1: the pending draft
panel's `ai_suggestion` `NameError` (missing `_ops_extract_ai_reply_draft`
function boundary) is fixed and covered by a full-panel `AppTest`. P2:
`approve_container_movements` can no longer write children for a cancelled
draft or a rejected/duplicate/cancelled intake - lifecycle state is checked
before any business write, with tests for the cancelled/rejected/duplicate
states plus a valid-first-approval-then-exact-retry case.

Local implementation PASS: compile clean, full backend `pytest -q` is
**1,609 passed, 127 skipped** (no regressions vs. the prior 1,604/120
baseline; the 7 new PostgreSQL-gated cases skip the same way every other
case in `test_movement_approval.py` does without a scratch database).
**Disposable PostgreSQL certification (`scripts/certify_ei_prereq01.sh`) is
still outstanding** - Docker Desktop's Linux engine would not come up in
this session's environment (persistent `500 Internal Server Error` through
two full restarts), so the new P2 lifecycle tests and the new full-panel
AppTest have not yet run against a live disposable PostgreSQL instance.
This is an environment limitation, not a result - do not treat it as a
pass. Next session: retry `bash scripts/certify_ei_prereq01.sh` once Docker
Desktop is healthy, and record the real pass/fail counts here before
calling this remediation closed.

**PR #28 second remediation (2026-12-07).** Review at `32d32c7` returned
HOLD on the remaining P2 (incomplete lifecycle denylist, unprotected existing
links). `approve_container_movements` now uses an explicit allowlist of
persisted pending states for first approval, rejects any existing
intake/draft load pointer or intake load communication, and verifies the
complete committed mapping and pointers before returning IDs on retry - see
"PR #28 second remediation" in
[EI_PREREQ_01_MOVEMENT_APPROVAL.md](EI_PREREQ_01_MOVEMENT_APPROVAL.md).
Full backend: 1,609 passed, 178 skipped. Disposable PostgreSQL (local
PostgreSQL 16 cluster, Docker Hub unreachable): 84 passed, 3 deselected -
this also supersedes the outstanding item above, since the earlier P1/P2
cases are part of that run. The PostgreSQL 17 Docker wrapper is still
unexecuted for this change. Next: independent re-review; consider the P3
draft-upsert status reset noted in that document.

**PR #28 third remediation (2026-12-08).** Review at `90ee8af` returned HOLD
on one P2: approval ignored `request_type`. `approve_container_movements`
now requires a persisted `New Booking` or `Pending Order Reply` on the
approving intake and on the draft's origin and latest intakes. The check runs
under the existing locks, before any write, and exact retries are unchanged.
See "PR #28 third remediation" in
[EI_PREREQ_01_MOVEMENT_APPROVAL.md](EI_PREREQ_01_MOVEMENT_APPROVAL.md).
Full backend: 1,609 passed, 209 skipped. Disposable PostgreSQL 16: 115 passed.

**Still open:**
- `scripts/certify_ei_prereq01.sh` (PostgreSQL 17 Docker) has not run;
  every container registry is blocked here. Run it where Docker Hub is
  reachable.
- The separately documented P3 later-email draft reset.

**PR #28 fourth remediation (2026-12-08).** Reproduced with the real
dispatcher save plus a revisit of the original booking email: the revisit
persists `request_stage = 'Initial Order Request'` on a confirmed draft, and
approval was refused. That canonical pending stage is now eligible; no other
check changed. 15 regressions were added (see "PR #28 fourth remediation" in
[EI_PREREQ_01_MOVEMENT_APPROVAL.md](EI_PREREQ_01_MOVEMENT_APPROVAL.md)).
Disposable PostgreSQL 16: 130 passed. Full backend: 1,609 passed, 224
skipped.

**Still open:**
- the PostgreSQL 17 Docker wrapper run;
- the separately documented P3 later-email draft reset.

Restrictions unchanged: no merge, no EI-1A start, no production/persistent
QA access, no PR #19/#27 change, no EI-1B/C/D.

## EI-1A reconstruction

**Checkpoint HOLD. Independent certification pending.** The dedicated
branch `feat/email-intelligence-ei1a-reconstructed` records the
reconstruction from master `978ce8abdd69dac47fa155cb29b4147542bb5371`.
[PHASE_EI_PLAN.md](PHASE_EI_PLAN.md) preserves the original P1-01 and P1-02
findings, the separately reproduced baseline four-child defect, local
test evidence, reproduction commands and the unresolved child provenance
decision. Exact P1 certification, genuine browser approvals, and complete
document and booking-group acceptance remain outstanding.

The separate Phase 10D handoff remains on its existing branch. This
reconstruction does not alter Phase 10D history or PR #19/#27.
