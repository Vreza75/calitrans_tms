# LC-01A: Operational command-boundary design

**Initiative:** LOAD-LIFECYCLE-01. **Base:** `d31679f004fce8c4a3eea9f430c896b55bc576e8` (master after PR #39). **Status:** design closed (LC-01A-DESIGN-CLOSURE, 2026-12-21), with owner decisions recorded below. **LC-01B.1 merged** (PR #40, squash `c819caf`; see section 0). **LC-01B.2 implemented** on branch `feat/lc-01b-2-identifiers-concurrency` (see section 0A), with the **P2 closure** replacing timestamp versions by M-02 row revisions (section 0B). LC-01B.3 not started. **References:** LOAD-LIFECYCLE-01A assessment, [TMS_ARCH_03_DIRECTION.md](TMS_ARCH_03_DIRECTION.md), PR #39.

## Decisions

| # | Decision | Consequence |
| --- | --- | --- |
| 1 | Human operator authorization and system or integration identities are separate. There is no blanket service bypass. | Human commands re-read the current account. Service work runs only through named, scoped entry points. |
| 2 | No development-mode authorization bypass for human mutations. | Development and tests use authenticated synthetic accounts. Disposable fixtures stay. |
| 3 | Existing governed Streamlit callers are adapted temporarily to the mandatory contracts. | No new Streamlit features. Direct-write retirement stays in LC-02, LC-03 and LC-14. |
| 4 | Matching current state never proves that an identical request succeeded earlier. | Retry semantics are defined per command. Durable request identifiers are used where a retry cannot be proven from an audit record. |
| 5 | LC-01B is delivered as three PRs (LC-01B.1 to LC-01B.3). | Each PR gets its own independent review. |

## 0. LC-01B.1 implementation status

LC-01B.1 delivers the shared current-account authorization and the human/service identity boundary. No migration, no LC-01B.2 or LC-01B.3 work, no new Streamlit functionality.

### 0.1 What changed

- **Identity origin.** `AuthenticatedActor` carries `origin`: `human_session` (Streamlit login and session cookie, signed API session tokens from `POST /api/v1/auth/login`), `static_token` (`API_AUTH_TOKENS`) or `unspecified` (default; service code and anything else). Only `human_session` qualifies for a human command.
- **Immutable session account identity (P2-01 closure).** A human session carries the immutable `app_users.id` of the account that signed in (`AuthenticatedActor.account_id`; in a signed token, `uid` as a canonical decimal string, so no JavaScript consumer can round it). The account is found by that id, never by email, so deleting an account and reusing its email, with any role, cannot revive the old session. A token or Streamlit principal without an id is invalid and is not upgraded.
- **Shared helper.** `application/auth/current.py`: `authorize_current(conn, actor, permission)` checks the session role (`require_permission`, existing messages), then the human-session origin and account id, then share-locks that exact account (`user_repo.lock_current_account(conn, account_id)`) and refuses a missing or disabled account, an account whose email no longer matches the session, or a current role without the permission. `authorizer(actor, permission)` binds it for services that own their transaction. `current_account` and `role_has_permission` are the shared pieces.
- **All 27 human commands** call it as the first statement inside the transaction that performs their operational write (matrix in 0.2). Commands that previously wrote without a transaction now open one around the check and the write. Commands whose write lives in a service pass `authorize=authorizer(...)`, and the service calls it first inside its own transaction.
- **Stricter than the design for static tokens.** Section 2.2 refused a static token with no matching account. LC-01B.1 refuses every static token, including one whose actor name matches an active account (task requirement; tested).
- **Development mode removed** for reads and writes, in the API and in Streamlit (decision B2 resolved: removed entirely). `API_AUTH_DEV_MODE` and `STREAMLIT_AUTH_DEV_MODE` are ignored.
- **Customer confirmation** now uses the shared helper. `confirm_work_item_customer` calls `authorize_current` first in its transaction (account lock now precedes the work-item row lock, the same order as every other human command). `get_customer_confirmation_state` uses `current_account` and `role_has_permission`, keeping its semantics: a disabled, deleted or static identity gets 403; a demoted one gets no candidates and `can_confirm=false`. The PR #39 safeguards (mandatory id, revision and fingerprint; audit-proven idempotency) are unchanged.
- **Defect found and fixed by the new matrix:** `create_load_from_work_item` and `update_load_from_work_item` wrapped every service exception in `CommandFailedError`, which would have turned an in-transaction account refusal into a generic failure instead of 403. `AuthorizationError` now passes through.
- **Service entry points unchanged.** `request_scheduled_inbox_sync`, the worker (`system:inbox-worker`), the outbox processor and the job scripts take no human actor and never call these commands.

### 0.2 Command coverage matrix

"First in tx" means `authorize_current` is the first statement inside the transaction that holds the command's operational write. "Pre-check" means an extra check before non-database side effects.

| # | Command | Permission(s) | Where the check runs |
| --- | --- | --- | --- |
| 1 | `loads.transition_load` | DISPATCH_TRANSITION | `apply_transition(authorize=...)`: first in its tx, before the row lock |
| 2 | `loads.create_load_from_work_item` | WORK_ITEM_MANAGE | `create_load_from_inbox_item(authorize=...)`: first in its tx |
| 3 | `loads.update_load_from_work_item` | WORK_ITEM_MANAGE | `update_load_from_inbox_item(authorize=...)`: first in its tx |
| 4 | `loads.mark_load_missing_info` | LOAD_EDIT | `_update_load_fields_with_event`: first in tx |
| 5 | `loads.save_load_note` | LOAD_EDIT | same |
| 6 | `loads.verify_load_booking` | LOAD_VERIFY | same |
| 7 | `loads.cancel_load` | LOAD_CANCEL | same |
| 8 | `loads.update_load_fields` | LOAD_EDIT | same |
| 9 | `loads.mark_load_ready_to_dispatch` | LOAD_READY_TO_DISPATCH and DRIVER_MESSAGE_SEND | first in tx (both), before the load write, message row and SMS outbox event |
| 10 | `dispatch.update_dispatch_assignment` | DISPATCH_TRANSITION | new tx: check, then `update_row_fields(conn=...)` |
| 11 | `dispatch.apply_legacy_status_update` | DISPATCH_TRANSITION | same |
| 12 | `dispatch.save_dispatch_progress` | DISPATCH_TRANSITION | new tx: check, then `_update_load_extra_fields(conn=...)` |
| 13 | `dispatch.mark_load_ready_for_billing` | DISPATCH_TRANSITION | new tx: check, then `update_row_fields(conn=...)` |
| 14 | `dispatch.log_dispatch_communication` | DISPATCH_COMMUNICATION_LOG | new tx: check, then `_insert_dispatch_message(conn=...)` |
| 15 | `documents.attach_load_document` | DOCUMENT_ATTACH | pre-check before any storage access (no owner marker, root or staged file for a refused request), and first in the write tx; if the write tx fails before its commit is attempted (cannot open, check, insert or outbox failure), this request's staged file is removed; an ambiguous commit failure keeps it for recovery (P2-02 closure) |
| 16 | `admin.upsert_customer` | MASTER_DATA_EDIT | first in tx, before the customer-master lock |
| 17 | `admin.upsert_warehouse` | MASTER_DATA_EDIT | new tx: check, then the existing SQL |
| 18 | `admin.upsert_carrier` | MASTER_DATA_EDIT | same |
| 19 | `admin.create_driver` | MASTER_DATA_EDIT | same |
| 20 | `port_houston.apply_port_houston_data` | PORT_DATA_APPLY | new tx: check, then `update_row_fields(conn=...)`; the best-effort sync-log insert stays after commit, as before |
| 21 | `port_houston.apply_port_houston_extra_columns` | PORT_DATA_APPLY | new tx: check, then `_update_load_columns_if_present(conn=...)` |
| 22 | `inbox.request_inbox_sync` | WORK_ITEM_MANAGE | first in tx, before the job enqueue |
| 23 | `order_drafts.update_order_draft` | WORK_ITEM_MANAGE | `update_order_draft_fields(authorize=...)`: first in its tx |
| 24 | `work_items.close_work_item` | WORK_ITEM_MANAGE | first in tx |
| 25 | `work_items.link_work_item_to_load` | WORK_ITEM_MANAGE | first in tx |
| 26 | `work_items.approve_container_movements` | WORK_ITEM_MANAGE | first in tx, before the draft row lock |
| 27 | `work_items.confirm_work_item_customer` | WORK_ITEM_MANAGE | first in tx (shared helper) |
| read | `work_items.get_customer_confirmation_state` | (projection) | `current_account` first in its tx |

Tests:

- `tests/test_lc01b1_command_coverage.py` pins the matrix at 27 by static analysis. After P3-01 it only counts a check that always runs before the command's first transaction. Walking the straight-line code in order, it must reach one of these before any `return` or `raise`, and before any other `with transaction()` block (including one nested in a branch, loop or handler of an earlier statement):
  - `authorize_current` as the first statement of a `with transaction()` block (imports aside, also inside a leading `try`);
  - an unconditional `authorize=authorizer(...)` argument;
  - an unconditional call to a module helper that satisfies the same rule.

  When that point is an authorized transaction, every later transaction must also start with the check, so a pre-check never covers a later write. A check inside if/else, a loop, an except handler, a short-circuit or a conditional expression, after the first statement, after a `return` or `raise`, or after another transaction, fails. The four services that receive the callback must run `if authorize is not None: authorize(conn)` first in their first transaction. Verified with 24 synthetic cases and seven mutations of the real code (each fails the guard), including removal of attach's final-transaction check. It also unit-tests the helper and account-id binding. The behavioural PostgreSQL tests remain the primary evidence.
- `tests/integration/operations_inbox/test_lc01b1_p2_closure.py` (disposable PostgreSQL, isolated local storage) covers:
  - a deleted account replaced by the same email at an equal or higher role: the old API and Streamlit sessions stay refused, and the replacement works with its own session;
  - demotion, disablement and restore of the original account, and a concurrent role change on it;
  - a legacy token without an account id, which is rejected;
  - the largest 32-bit account id, round-tripped exactly;
  - document attach: an account disabled before upload (no row, outbox event, owner marker or staged file); revocation between pre-check and the final transaction; an insert or outbox failure, or a write transaction that cannot open (no row, event or staged file);
  - an ambiguous commit failure, which keeps the staged file for recovery;
  - cleanup that removes only this request's file;
  - a successful upload that still finalizes.

  11 of its 16 tests fail at the reviewed head `17b5a14`, reproducing both P2 defects; all pass after the fix. Test accounts use deterministic synthetic ids, inserted only through `tests/auth_support.py::provision_synthetic_account`, which keeps the `app_users` id sequence above them. Suites sharing one database are unaffected in either order. Measured in one database: the whole `operations_inbox` directory plus the related root-level files passes with the directory first and with the root-level files first, and so do the pairs that failed in review.
- `tests/integration/operations_inbox/test_lc01b1_current_account_authorization.py` runs on disposable PostgreSQL. For each of the 27 commands it checks five refusals:
  - a session issued while the account was an active admin, after the account was disabled;
  - the same session after the account was deleted;
  - the same session after the account was demoted (skipped for `attach_load_document`, which every role may do);
  - a static-token identity whose actor matches an active admin account;
  - three `system:` identities.

  Each refusal raises `AuthorizationError`, leaves every row of every public table unchanged, and stages no document bytes. The file also covers:
  - a positive control;
  - an in-flight role change, which blocks the command until commit and is then honoured;
  - a command's share lock, which makes a concurrent disable wait;
  - HTTP: 403 for a static token matching an active account and for a disabled account's still-valid session;
  - HTTP: 401 with both dev-mode variables set.

### 0.3 Remaining ungoverned direct-write paths (inventory, not certified)

These write without passing through a human command. LC-01B.1 does not change or certify them; they keep at most a session-role check.

| Path | What it writes | Check today | Scheduled |
| --- | --- | --- | --- |
| Legacy `POST /loads` (`api/main.py`) | creates loads | route role only | LC-02 / LC-14 |
| `pages_app/documents.py` PDF intake `add_row` | creates loads | none (function recorded as dead code by the mutation scanner) | LC-14 |
| `pages_app/orders_management.py`, 9 direct `update_row_fields` calls | status, notes, booking review fields | none (functions recorded as unreachable by the mutation scanner) | LC-02 / LC-03 |
| `pages_app/port_houston_integration.py`, 2 direct `update_row_fields` calls | core load fields | `require_permission` on the Streamlit session role; **no current-account check** | LC-02 |
| Streamlit Operations Inbox private service calls: `_update_operations_case`, `_set_operations_case_status`, `_save_load_communication`, `_save_operations_email_reply`, `_send_smtp_email` (direct SMTP), and `create_load_from_inbox_item` called directly from the page | case status, communications, replies, outbound email, load creation | EI-1A guards in the service; no application permission or account check | LC-03 / LC-07 |
| `ui_components/operation_case_panel.py` case writes | case records | none | LC-03 |
| Read routes (all `/api/v1` GETs) | none (reads) | session role until token expiry; no account re-read | later |

### 0.4 Deployment limitations and gates

- **B1 (closed, owner-confirmed 2026-12-22; see 0A.5):** from LC-01B.1 on, every static-token identity is refused by every human command. Production configuration was not inspected; the closure is the owner's confirmation.
- **Every existing session ends at deployment (P2-01).** API session tokens and Streamlit session cookies issued before this change carry no account id and are rejected, not upgraded; in-memory Streamlit principals without an id are dropped. Every user signs in once more. Tokens issued after deployment carry the id.
- **Email changes:** a session whose account's email no longer matches the session's actor is refused (fail closed). The repository has no email-change path today; if one is added, affected users sign in again.
- **Read paths are not account-bound:** read routes and `/me` still accept a valid session token for a deleted or disabled account until it expires (12 hours), with the token's historical role, and `/me` looks up the display name by email (after email reuse it shows the new account's name). No write is possible: every human command refuses such a session. Unchanged from the reviewed head; outside the command-authorization scope.
- **Local development and QA** need a synthetic account (`scripts/create_admin_user.py`). Any environment that relied on `API_AUTH_DEV_MODE` or `STREAMLIT_AUTH_DEV_MODE` now gets a login screen or 401.
- **Promotion needs a fresh session:** the session role is still checked first, so a promoted account must sign in again to use its new permission. Demotion and disablement take effect on the next command.
- **No account cache:** each human command adds one indexed, share-locked `app_users` read inside its existing or new transaction.

## 0B. LC-01B.2-P2-CLOSURE: row revisions (supersedes 0A's version tokens)

The independent review of PR #41 at `c85982cc0622fa95251ff27810d5efd597f512a5` returned HOLD with four P2 findings. All four are closed. The canonical record (design, forward and rollback SQL, test plan, acceptance criteria) is [M02_ROW_REVISIONS.md](M02_ROW_REVISIONS.md).

- **Version tokens are row revisions.** `loads`, `order_intake` and `order_intake_drafts` carry a trigger-maintained BIGINT `row_revision`. Every contract that section 0A describes with `expected_updated_at` or `expected_review_status` now uses `expected_row_revision`. `updated_at` is an audit timestamp only. Migration M-02 was approved by the owner on 2026-12-28.
- **P2-03:** `link_work_item_to_load` and `update_load_from_work_item` also require the work item's revision (`expected_row_revision`), with the target load's as `expected_load_row_revision`.
- **P2-04:** revisions are compared before no-op filtering and before any audit row, communication, domain event or outbox write.
- **P2-02:** the Streamlit pages bind every submit to the revision captured when the form or workspace was opened (`ui_components/revision_snapshot.py`).
- **Stale 409s** now name their record (`details.record`), so the web re-pins only the stale one.
- **LC-08-SCHEMA-01** (outstanding, separate): `save_dispatch_progress` writes `loads` columns no repository migration creates, so it is not fully certified (L1 below).

**LC-01B.2-R2-CLOSURE.** The second review at `8e6ea09bf2b8b4676f797f1c31d8be4b36e7e69c` (HOLD) confirmed the four P2 findings closed. It raised three P2 findings and one P3, all closed on the same branch with the M-02 architecture retained (M02_ROW_REVISIONS.md, section 1A):

- **R2-P2-01:** Streamlit snapshots are kept per (scope, record), so simultaneously rendered container tabs no longer share one. A release advances the record's generation, which the widget keys carry, so the form restarts from the current record (dispatch workspace and Active Status).
- **R2-P2-02:** the M-02 rollback locks the three tables, in the forward migration's order, before sampling the floor.
- **R2-P2-03:** update-load, link and close return the revisions they left (`work_item_row_revision`, `load_row_revision`). The web re-pins to them, so Update Load stays usable after an update that skipped every field.
- **R2-P3-01:** the browser mock enforces both the work-item and target-load contracts.

**LC-01B.2-R3-DEADLOCK-CLOSURE.** The third review at `658898efa88f39e9ad44a58eebae4c0f66a92935` (HOLD) reproduced a deadlock between the M-02 migration's blocking table locks and the link command. The command holds its intake row and then needs `loads`; the migration held `loads` while waiting for `order_intake`. Business commands do not share one table order: the movement-identity trigger goes `loads` then `order_intake`, and joins are unordered. So the migration and its rollback now take all three tables with NOWAIT, all or nothing, retrying with none held and bounded by `lock_timeout` (30 s when unset). They can no longer be part of a deadlock. No command changed; EI-1A's order is as above. See M02_ROW_REVISIONS.md, section 1B.

**LC-01B.2-R4-TIMEOUT-CLOSURE.** The fourth review at `1de3e0b35bca201ea2ed2bc385594e2c9e606b09` (HOLD) showed the acquisition loop could finish past its budget, acquiring after 66 ms against 20 ms. The loop now enforces one budget from the transaction's start, with elapsed time that never decreases. It checks expiry before and after every attempt, caps each back-off at what remains, and refuses with 55P03, rolling everything back. Migration SQL and tests only (M02_ROW_REVISIONS.md, section 1C).

The rest of section 0A stands as the record of LC-01B.2 itself. Where it says `updated_at`, version or `expected_review_status`, read row revision.

## 0A. LC-01B.2 implementation status

LC-01B.2 delivers exact load identifiers and the mandatory concurrency contracts from the section 3.3 matrix. **No migration** (the existing `updated_at` triggers are the version tokens; M-02 stays optional), no LC-01B.3 request ledger, no new state-transition rules, no new Streamlit functionality. Base `c819cafe7a453e812778e38b38aed13c10096ff6`.

### 0A.1 What changed

- **Version tokens** (`application/common/versions.py`): `require_version` rejects a missing token (None, blank, NaT) as a `ValidationError` (422); `lock_load_at_version` compares `updated_at = cast(:expected as timestamptz)` under the load row lock. The token is opaque: compared only for equality, by PostgreSQL, inside the write's own transaction.
- **`StaleVersionError`** (`application/exceptions.py`) is a `ConflictError` (still 409; every existing handler unchanged). The API marks it `details.reason = "stale_version"`, so a client shows "refreshed, review and try again" only for a stale view and never for a business refusal (invalid transition, customer authority, ambiguity).
- **Writes return their new version** (`update_row_fields ... returning updated_at`, `apply_transition`, the draft update), so a Streamlit page can chain an assignment and a transition, and the web re-pins after its own write.
- **Lock order kept (EI-1A).** For `update_load_from_work_item` and `link_work_item_to_load` the target-load version is checked *after* the email guard, so the order stays intake row, customer master, then load row. An unknown load is still 404 before any customer decision.
- **Exact identifiers:** every load id in requests (path parameters, `BigIntIdIn`) and responses (`BigIntIdOut`) is a canonical decimal string. The load read projections (`list_loads_page`, `get_load_detail_row`, timeline, communications, `list_loads`, `get_load`, `get_order_draft`) moved from `read_df` (pandas float promotion) to `read_records`. Web types regenerated; the web keeps ids as `EntityId` strings (`parseEntityId` on the route).
- **Web:** versions are pinned when the operator opens a control or selects a record (`lib/state/useOpenedVersion.ts`, `lib/state/usePinnedLoadVersion.ts`), never swapped by a realtime refresh. After a stale refusal the control waits for the refreshed record before allowing a retry. Explanations persist per record in `sessionStorage` (`lib/state/conflictNotices.ts`, `components/ConflictNotice.tsx`) across refresh, remount and reload. The load workspace is mounted per load id and the inbox detail per work item (`key`), so nothing carries between records. The inbox shows the target load it will write to (`TargetLoadPreview`).
- **Streamlit:** the governed callers in `dispatch_board.py` and `orders_management.py` pass `selected_load.get("updated_at")` (a full-precision pandas `Timestamp` from `rows_to_dataframe()`) and show conflicts as errors. No UI change.

### 0A.2 Command coverage matrix

All 16 matrix rows (15 functions; `transition_load` serves two). "Required" means a keyword-only parameter with no default and a required API field; a missing value is 422 before any transaction; a stale value is 409 `stale_version` with nothing written.

| # | Command | Contract | Checked where (inside the write transaction) | Callers adapted | Tests |
| --- | --- | --- | --- | --- | --- |
| 1 | `transition_load` (status) | `expected_status`, `expected_updated_at` | `apply_transition`: version and raw status compared under the load row lock | API, Streamlit, web `TransitionMenu` | U1, U2, P1-P5, P9, W1, W2 |
| 2 | `transition_load` (assignment) | `expected_driver`, `expected_truck`, `expected_updated_at` | same, assignment compared under the lock | API `assign-driver`, web `AssignDriverDialog` | U1, U2, P1-P5, W1, W2 |
| 3 | `update_dispatch_assignment` | `expected_driver`, `expected_truck`, `expected_updated_at` | locked assignment read, then guarded `update_row_fields` | Streamlit | U1, P7, P9 |
| 4 | `update_load_fields` | `expected_updated_at` | guarded `update_row_fields` (`... and updated_at = :expected`) | API, Streamlit, web `EditForm` | U1, P1-P4, P8 |
| 5 | `save_load_note` | `expected_updated_at` | guarded `update_row_fields` | API, web `NotesEditor` | U1, P1-P3, P6 |
| 6 | `mark_load_missing_info` | `expected_updated_at` | guarded `update_row_fields` | API, Streamlit, web `QuickActions` | U1, P1-P3 |
| 7 | `verify_load_booking` | `expected_updated_at` | guarded `update_row_fields` | API, Streamlit, web `QuickActions` | U1, P1-P3, W1 |
| 8 | `cancel_load` | `expected_updated_at` | guarded `update_row_fields` | API, Streamlit, web `QuickActions` | U1, P1-P3 |
| 9 | `mark_load_ready_to_dispatch` | `expected_updated_at` | guarded `update_row_fields` before any SMS outbox write | Streamlit | U1, P7 |
| 10 | `apply_legacy_status_update` | `expected_updated_at` | guarded `update_row_fields` | Streamlit | U1, P7 |
| 11 | `save_dispatch_progress` | `expected_updated_at` | guarded `_update_load_extra_fields` (`... and updated_at = cast(...)`) | Streamlit | U1, U3 (see limitation L1) |
| 12 | `mark_load_ready_for_billing` | `expected_updated_at` | guarded `update_row_fields` | Streamlit | U1, P7 |
| 13 | `update_load_from_work_item` | `expected_updated_at` of the target load | `lock_load_at_version` after the EI-1A email guard | API, web `WorkItemDetail` | U1, P1-P3, EI suites, W1 |
| 14 | `link_work_item_to_load` | `expected_updated_at` of the target load | `lock_load_at_version` (share) after the EI-1A email guard | API, web `WorkItemDetail` | U1, P1-P3, EI suites, W1, W3 |
| 15 | `close_work_item` | `expected_review_status` | work-item row locked, status compared | API, web `WorkItemDetail` | U1, P1, P2 |
| 16 | `update_order_draft` | `expected_updated_at` (draft) | guarded draft `UPDATE ... returning updated_at` | API | U1, P1, P2 |

Tests: **U1** `tests/test_lc01b2_contracts.py` (signature guard, OpenAPI required fields, exact-id path and response schemas, stale marker); **U2** the command unit suites; **U3** the mocked `save_dispatch_progress` guard; **P1-P8** `tests/integration/operations_inbox/test_lc01b2_concurrency.py` on disposable PostgreSQL: P1 missing → 422 and P2 stale → 409 `stale_version`, each with an unchanged snapshot; P3 current → 200; P4 competing writers (5 rounds per command class); P5 "matching state is not proof" (stale cancel of a cancelled load, stale transition to the current status, stale same-driver assignment, close retry); P6 200 chained and 8 × 25 concurrent writes give distinct versions; P7 Streamlit-only commands refuse missing and stale versions; P8 the Streamlit page frame's `Timestamp` round trip; P9 the Streamlit assignment-then-transition chain from the returned version. **W1** `web/e2e/lc01b2-version-isolation.spec.ts` (desktop and phone); **W2** `web/tests/lc01b2-version-pinning.test.tsx`; **W3** `web/e2e/web-inbox-nullable-live.spec.ts` (live). **EI suites:** the EI-1A integration suites now send the current target version.

### 0A.3 Behaviour changes to note

- Two operators who opened a load at the same version can no longer both succeed: the second is refused (409) with no write. `test_f3_concurrent_updates_of_one_load_serialize_without_deadlock` and `test_concurrent_same_customer_updates_converge` now assert `[200, 409]`. Before LC-01B.2 both returned 200 and the last writer won.
- A retry after a successful state update is refused as stale, never reported as success (decision 4).
- Every API request to the 16 commands without its contract field is 422. Clients must send the version they displayed.

### 0A.4 Limitations

- **L1 = LC-08-SCHEMA-01, `save_dispatch_progress` schema drift (pre-existing, outstanding):** no repository migration creates `loads.current_location`, `eta`, `live_load_status`, `live_unload_status` or `last_driver_update`, so this command cannot run on a disposable database built from the repository schema. Its version guard is certified by a unit test with a mocked connection (U3) and its missing-version refusal on PostgreSQL (P7); the stale case on PostgreSQL is skipped with this reason. Resolving the drift needs a migration and owner approval; none was made.
- **L2** Timestamp versions are equality-only and not monotonic; two writes collide only if their transactions start in the same microsecond (section 3.1). M-02 stays optional.
- **L3** Read paths stay unaccount-bound (AUTH-READ-01, below).
- **L4** The Streamlit pages hold the frame they rendered; a stale page is refused with the conflict message and the operator refreshes. No Streamlit UI was added.

### 0A.5 Gates and follow-ups

- **Gate B1: closed (owner-confirmed, 2026-12-22).** The owner confirmed the production static-token question for LC-01B.1. The earlier read-only assessment had found no repository evidence either way; this record rests on the owner's confirmation, not on inspection of production configuration.
- **AUTH-READ-01 (separate follow-up):** read routes and `/me` are not account-bound (section 0.4). Not part of LC-01B.2.
- **Residual static coverage guard P3 (separate follow-up):** the remaining P3 limitation of `tests/test_lc01b1_command_coverage.py` from the PR #40 review. LC-01B.2 adds a separate signature guard for its contracts and does not change that guard.
- **Correction:** section 5 previously listed 8 Streamlit callers of `close_work_item`. Those calls are the UI helper `ui_components/operations_inbox_state.close_work_item(st.session_state)`, not the command; the command's only production caller is the API.

## 1. Command inventory

There are 27 human application commands. At the LC-01A base all of them enforced role permissions, but only `confirm_work_item_customer` re-read the current account (the "Account" column below is the base state; since LC-01B.1 every command re-reads it, see 0.2). Five set status outside the state machine. More than 20 Streamlit writes and one legacy API route bypass the application layer.

Abbreviations used in the table:

- **S, A:** Streamlit and API call sites.
- **Version:** the concurrency guard.
- **Retry:** today's retry behaviour.
- **Session:** only the role in the 12-hour signed token is checked.

| Command | S / A | Account | Version today | Retry today | State rules | Verdict |
| --- | --- | --- | --- | --- | --- | --- |
| `confirm_work_item_customer` | 0 / 1 | Re-read, share-locked | Mandatory revision and fingerprint | Audit-proven (same customer, evidence, actor, role) | Customer authority | **Reference** |
| `create_load_from_work_item` | via service / 1 | Session | EI-1A guard, intake row lock | Durable: `ux_loads_source_intake_id` | EI-1A | Partial |
| `update_load_from_work_item`, `link_work_item_to_load` | 0 / 1-2 | Session | EI-1A guard | None | EI-1A | Partial |
| `close_work_item` | 8 / 2 | Session | None | None | Work-item status | Partial |
| `update_order_draft` | 0 / 1 | Session | None | None | Not applicable | Partial |
| `approve_container_movements` | 1 / 0 | Session | Expected quantity, row lock | Durable: source movement unique index | Movement rules | Partial |
| `transition_load` | 1 / 2 | Session | Expected driver and truck (assignment); **none for status** | None | `validate_transition` | Partial |
| `update_load_fields` | 1 / 1 | Session | Optional `expected_updated_at` | Time-bucketed event key | Governed fields rejected at the API | Partial |
| `save_load_note` | 0 / 1 | Session | Optional | Time-bucketed event key | Not applicable | Partial |
| `mark_load_missing_info`, `verify_load_booking`, `cancel_load` | 1 each / 1 each | Session | None | None | **Bypassed** | Ungoverned state |
| `update_dispatch_assignment` | 1 / 0 | Session | Optional | None | Not applicable | Partial |
| `apply_legacy_status_update` | 1 / 0 | Session | Optional | None | **Bypassed** | Ungoverned state |
| `save_dispatch_progress` | 1 / 0 | Session | None | None | Not applicable | Partial |
| `mark_load_ready_for_billing` | 1 / 0 | Session | None | None | **Bypassed** | Ungoverned state |
| `mark_load_ready_to_dispatch` | 1 / 0 | Session | Optional | SMS: content plus time window | Command preconditions | Partial |
| `log_dispatch_communication` | 5 / 1 | Session | Not applicable | None (a retry adds a row) | Not applicable | Partial |
| `attach_load_document` | 2 / 1 | Session | Not applicable | None (a retry adds a document); finalize fenced | Document lifecycle | Partial |
| `request_inbox_sync` | 1 / 1 | Session | Not applicable | Durable: worker job key | Not applicable | Partial |
| `upsert_customer`, `upsert_warehouse`, `upsert_carrier`, `create_driver` | 1 each / 0 | Session | None | Upsert by name | Customer master lock (customers only) | Partial |
| `apply_port_houston_data`, `apply_port_houston_extra_columns` | 1-2 / 0 | Session | None | None | Column allowlist | Partial |

These paths bypass the application layer entirely:

- legacy `POST /loads` (`api/main.py`);
- the Streamlit PDF intake `add_row`;
- 9 direct `update_row_fields` calls in `orders_management.py`, which write status, notes and booking review fields;
- 2 direct `update_row_fields` calls in `port_houston_integration.py`;
- private Operations Inbox service functions called from pages: case status and updates, load communications, email replies, and **direct SMTP sends**.

## 2. Identity model

### 2.1 Static API-token caller inventory

No credential values were read or recorded; only references to `API_AUTH_TOKENS` were searched.

| Caller | Inbound to the TMS API? | Needs mutation? | Finding |
| --- | --- | --- | --- |
| Next.js web client | Yes, with a signed **session** token backed by `app_users` | Yes | Not a static token. Covered by the human current-account check |
| GitHub Actions `process-jobs.yml` (inbox sync enqueue, worker jobs, outbox) | **No.** Runs `scripts/*` against `DATABASE_URL` directly | Yes, as `system:` actors | Not an API caller. Already a service identity |
| Outbound clients (`services/object_storage.py`, `port_houston_client.py`, `operations_ai.py`, `realtime/publisher.py`) | No. The TMS calls other services | Not applicable | Outbound credentials, out of scope |
| Repository tests (14 files enable dev mode; several use fixture tokens) | Yes, synthetic | Yes | Move to synthetic accounts (decision 2) |
| Any production `API_AUTH_TOKENS` entry | Unknown. Deployment configuration is not in the repository | Unknown | **Owner check (B1):** list each configured entry's actor name and role only (never the token) and say what calls it |

Conclusion: no first-party code depends on a static token for mutations. Any configured production token is either unused or belongs to an undocumented integration.

### 2.2 Design

- **Human commands** (all 27 above) accept only an `AuthenticatedActor` whose actor names an active `app_users` account. `authorize_current(conn, actor, permission)` re-reads it inside the transaction. A static token with no matching account, the dev-mode actor and any `system:` actor are all refused (403).
- **Service identities** keep the existing pattern: a named `system:<purpose>` actor, a **separate entry point** that never accepts an operator actor, and its own guards (advisory lock, claim fencing, job key). Examples are `system:inbox-scheduler`, `system:inbox-worker` and the outbox processor.
- **Future integrations** (BEIE, Motive, QuickBooks, Port Houston) each get one named identity with an explicit scope list, such as `beie:evidence.write` or `qb:invoice.status`. Each scope is accepted only by that integration's dedicated entry points, never by human commands.
    - Configuration adds `kind: "service"` and `scopes` to the out-of-band token entry; no schema is needed.
    - Every write records the service actor name.
    - This is designed now and built with the first integration (BEIE-INTAKE-01). LC-01B.1 only guarantees that service and static identities cannot reach human commands.

### 2.3 Development mode

- `API_AUTH_DEV_MODE` and `STREAMLIT_AUTH_DEV_MODE` stop authorizing any human mutation. Under `authorize_current`, the `dev-mode` actor has no account, so it fails closed. LC-01B.1 also adds an explicit refusal with a clear message.
- Resolved in LC-01B.1: dev mode is removed entirely, for reads and writes, leaving one authentication path.
- Local development uses `scripts/create_admin_user.py` against a local or QA database.
- Tests use the existing synthetic pattern: `create_user` + `POST /auth/login` + bearer, as in `tests/integration/operations_inbox`. Route tests that mock the command layer are unaffected.

## 3. Concurrency and idempotency

### 3.1 `loads.updated_at` verification

| Property | Result | How it was established |
| --- | --- | --- |
| Column and precision | `timestamptz not null`, microseconds | `database/schema.sql`; measured |
| Trigger | `trg_loads_updated_at` sets `now()` before **every** update, including updates that change nothing | Measured on disposable PostgreSQL 16 |
| Same transaction | Two updates share one value (`now()` is the transaction start time) | Measured |
| Ordering | **Not monotonic:** a transaction that starts earlier and commits later writes an older timestamp. An equality check still detects the change | Measured |
| Collision | Two writes collide only if two transactions start in the same microsecond | Reasoned; acceptable for LC-01B |
| API round trip | `read_df` (pandas) → pydantic keeps microseconds and offset; a JSON round trip is exact | Measured: `2026-12-21T19:03:00.123456Z` |
| Browser round trip | The web stores and returns the exact string and never parses it into a `Date`, which would truncate to milliseconds (`EditForm`, `NotesEditor`) | Code read |

Conclusion: `updated_at` is a valid **equality** version token. It must stay opaque: never parsed, compared by order, or reformatted.

There is a related exact-ID hazard. `get_load_detail_row` used `read_df`, and pandas turns nullable BIGINT columns into floats. LC-01B.2 moved it and the other load read projections to `read_records` (section 0A.1).

A strictly monotonic version (a `row_version bigint` incremented by the trigger) is optional migration M-02, not required.

### 3.2 Retry semantics by command class

- **State update** (status, assignment, fields, schedule): the mandatory expected version gives exactly one write. A retry after success gets **409 with the current state**, never a reported success. The client shows the current state and does not assume its own request won.
- **Audit-proven retry:** success without a write (`recorded: false`) only where an audit record proves the same request: same actor, same parameters, and evidence that is still current. Customer confirmation and multi-container approval already do this.
- **Creation, append, external delivery:** a durable client-generated `request_id`. A retry returns the original result, a different `request_id` is a new request, and a reused `request_id` with different parameters is refused (422).

### 3.3 Command-specific matrix

The class column uses U for state update, C for creation, A for append and X for external delivery.

| Command | Class | Mandatory concurrency contract | Retry semantics | Durable request ID | Package |
| --- | --- | --- | --- | --- | --- |
| `transition_load` (status) | U | `expected_status` plus `expected_updated_at` | 409 with state | No | LC-01B.2 |
| `transition_load` (assignment), `update_dispatch_assignment` | U | Expected driver and truck plus `expected_updated_at` | 409 with state | No | LC-01B.2 |
| `update_load_fields` | U | `expected_updated_at` | 409 with state | No | LC-01B.2 |
| `mark_load_missing_info`, `verify_load_booking`, `cancel_load` | U | `expected_updated_at` (state rules arrive in LC-02) | 409 with state | No | LC-01B.2 |
| `apply_legacy_status_update`, `save_dispatch_progress`, `mark_load_ready_for_billing` | U | `expected_updated_at` | 409 with state | No | LC-01B.2 (Streamlit callers); later redesigned in LC-02, LC-08, LC-13 |
| `mark_load_ready_to_dispatch` | U + X | `expected_updated_at` | Load write: 409 with state. SMS: `request_id` replaces the content-plus-time-window key | **Yes** (SMS) | LC-01B.3 (key); LC-06 (web) |
| `save_load_note` | U today; A after LC-02 | `expected_updated_at` | 409 with state; becomes append with `request_id` in LC-02 | Yes, in LC-02 | LC-01B.2, LC-02 |
| `log_dispatch_communication` | A | Not applicable | Original result on retry | **Yes** | LC-01B.3 |
| `attach_load_document` | A | Not applicable | Original document on retry (the client generates an upload ID) | **Yes** | LC-01B.3 |
| `close_work_item` | U | Expected work-item status | 409 with state | No | LC-01B.2 |
| `update_order_draft` | U | Expected draft version (draft `updated_at`) | 409 with state | No | LC-01B.2 |
| `create_load_from_work_item`, `approve_container_movements` | C | Existing EI-1A and quantity guards | Existing durable unique indexes | Existing | Unchanged |
| `update_load_from_work_item`, `link_work_item_to_load` | U | Existing EI-1A guard plus `expected_updated_at` of the target load | 409 with state | No | LC-01B.2 |
| `confirm_work_item_customer` | U | Unchanged (reference) | Audit-proven | No | Unchanged |
| `request_inbox_sync` | X (enqueue) | Not applicable | Existing job key | Existing | Unchanged |
| Master data upserts, Port Houston apply | U | Out of LC-01B scope (account check only) | Unchanged | No | LC-01B.1 (account) |
| Manual booking (new) | C | Not applicable | Original load on retry | **Yes** | LC-04 |
| Customer status email (new) | X | Not applicable | One send per `request_id` | **Yes** | LC-07 |

### 3.4 Event keys

Domain and outbox events emitted by guarded state updates use a deterministic key bound to the resulting version (`<command>:<aggregate_id>:<new updated_at>`) instead of `time_bucketed_key`. Append and delivery events use `request_id`.

## 4. Migration requirements

Each item needs separate owner approval with purpose, SQL, database impact, existing-data impact, rollback SQL, affected files and test plan. Nothing here is implemented.

| ID | Migration | Needed by | Required? |
| --- | --- | --- | --- |
| M-01 | `command_requests` ledger: `request_id uuid`, `actor text`, `command text`, `aggregate_id bigint`, `request_hash text`, `result jsonb`, `created_at`; unique `(actor, request_id)`. One reusable table instead of per-table key columns | LC-01B.3, LC-02, LC-04, LC-07 | **Yes**, before LC-01B.3 |
| M-02 | `loads.row_version bigint`, incremented by the existing trigger | Only if strict monotonic versions are wanted | Optional; not recommended now |
| M-03 | `loads.customer_id bigint references customers(id)`, nullable. `loads.customer` text kept as the historical name snapshot. Backfill only exact canonical matches and report the rest | LC-04 | Yes, before LC-04 |

**M-01 design (LC-01B.3-DESIGN; owner decisions recorded 2026-12-29, D1 subject to independent design review):** [LC_01B3_M01_REQUEST_LEDGER.md](LC_01B3_M01_REQUEST_LEDGER.md) supersedes the M-01 row above. The ledger binds the immutable `account_id` (`app_users.id`), not an actor name; it stores a canonical request hash and only the outcome's identifiers; it is written in the command's own transaction after current-account authorization; and it covers three commands now (`log_dispatch_communication`, `attach_load_document`, `mark_load_ready_to_dispatch`). M-02 was implemented as row revisions in PR #41.

## 5. LC-01B delivery plan

| PR | Scope | Schema | Depends on |
| --- | --- | --- | --- |
| **LC-01B.1** Shared authorization and identity boundaries | Items listed below | None | None |
| **LC-01B.2** Exact identifiers, mandatory concurrency, caller compatibility | Items listed below | None | LC-01B.1 |
| **LC-01B.3** Command-specific retry protection and certification | Items listed below | **M-01** | LC-01B.2 and M-01 approval |

**LC-01B.1:**

- `authorize_current` and `role_has_permission`, extracted from customer confirmation;
- applied inside the transaction to all 27 human commands;
- `system:`, static-token-without-account and dev-mode actors refused for human mutations;
- customer confirmation refactored onto the shared helper with identical behaviour;
- tests moved to synthetic accounts.

**LC-01B.2:**

- `BigIntIdOut` for every load ID in responses, and `read_records` for the load detail;
- the web uses `EntityId` for load IDs; types regenerated;
- mandatory contracts from the matrix, in both the API schema and the command signature;
- the web sends versions captured when a dialog opens, keyed per load;
- the Streamlit call sites below adapted;
- `updated_at` round-trip tests.

**LC-01B.3:**

- `request_id` for `log_dispatch_communication`, `attach_load_document` and the dispatch SMS;
- deterministic event keys;
- 409-with-state semantics certified;
- the full certification run.

If M-01 is not approved, LC-01B.3 is limited to deterministic event keys and certification, and the append and delivery commands wait.

**Streamlit call sites adapted in LC-01B.2** (passing the version or status already shown on the page; no UI change):

- `dispatch_board.py`: `transition_load`, `update_dispatch_assignment`, `apply_legacy_status_update`, `save_dispatch_progress`, `mark_load_ready_for_billing`, `log_dispatch_communication` (5), `attach_load_document`;
- `orders_management.py`: `update_load_fields`, `mark_load_missing_info`, `verify_load_booking`, `cancel_load`, `mark_load_ready_to_dispatch`;
- ~~`operations_inbox.py`, `operations_inbox_state.py`, `email_imports.py`: `close_work_item` (8)~~ corrected in 0A.5: these are the UI helper, not the command;
- `documents.py`: `attach_load_document`.

The direct `update_row_fields` writes are left as they are until LC-02 and LC-03 remove them.

## 6. LC-01B.1 acceptance criteria

1. **Shared helper:** `authorize_current` runs inside each command's transaction before its first write, using `lock_current_account` (by immutable account id since LC-01B.1-P2-01). It is called by all 27 human commands, verified by a repository-wide test that fails if a human command module mutates without it.
2. **Current authority:** for every command, an account disabled, demoted to a role without the permission, or deleted **after its session was issued** is refused (403) with no rows written. A reinstated account works again. A concurrent role change waits on the share lock and is honoured.
3. **Identity separation:** these actors are refused by every human command:
    - a `system:` actor;
    - a static token whose actor has no active account;
    - the `dev-mode` actor.

   The scheduler, worker and outbox entry points keep working unchanged: certification of the inbox sync, worker and outbox suites passes.
4. **No bypass:** with `API_AUTH_DEV_MODE=true` or `STREAMLIT_AUTH_DEV_MODE=true`, no human mutation succeeds. A grep shows no remaining authorization shortcut keyed on dev mode for mutations.
5. **Unchanged behaviour:** customer confirmation's 37 EI-1A integration files, panel unit tests and live browser specs pass unchanged. Role-permission errors keep their current messages and HTTP codes.
6. **Fixtures:** tests that mutate use synthetic accounts (`create_user` + login). Disposable PostgreSQL fixtures are unchanged. No test depends on dev mode for a mutation.
7. **Certification:**
    - the full disposable-PostgreSQL certification passes;
    - the full backend suite, `vitest`, `tsc`, `eslint` and `next build` pass;
    - the mocked and live browser specs pass;
    - hosted CI passes at the exact head;
    - an independent review covers the diff from a fixed base to a fixed head, plus a repository-wide search for human mutations without `authorize_current`.

## 7. Reusable code

| Need | Reuse |
| --- | --- |
| Current account | `repositories/user_repo.py::lock_current_account`; `customer_confirmation.py::_role_can_confirm` |
| Row lock and transitions | `services/dispatch_transition_service.py::apply_transition`; `services/dispatch_stages.py::validate_transition` |
| Version | `loads.updated_at` trigger; `db_client.update_row_fields(expected_updated_at=...)` |
| Audit-proven retries | `confirm_work_item_customer`; `approve_container_movements` |
| Durable keys | `ux_loads_source_intake_id`; source movement unique index; `ON CONFLICT (idempotency_key)` in `domain_event_repo`, `outbox_repo`, `worker_job_repo` |
| Exact IDs | `BigIntIdIn` and `BigIntIdOut`; `read_records`; web `EntityId` |
| Service identity | `system:inbox-scheduler` and `system:inbox-worker`; worker and outbox claim fencing |
| Errors | `AuthorizationError` → 403, `ConflictError` → 409 (`StaleVersionError` adds `details.reason = "stale_version"`), `ValidationError` and `PydanticCustomError` → 422 |
| Tests | `tests/integration/operations_inbox/harness.py` (disposable PostgreSQL, synthetic accounts); live browser specs |

## 8. Blockers and open decisions

| ID | Item | Effect | Needed from |
| --- | --- | --- | --- |
| B1 | Production `API_AUTH_TOKENS` entries (actor and role only) | **Every** static-token entry loses human-command access in LC-01B.1, even one whose actor matches an account | **Closed:** owner-confirmed 2026-12-22 |
| B2 | Dev mode read-only access | **Resolved:** removed entirely in LC-01B.1 (task scope item 5) | Done |
| B3 | M-01 approval | Gates LC-01B.3 append and delivery protection | Owner |
| B4 | M-03 approval | Gates LC-04 | Owner |
| B5 | Streamlit Inbox direct SMTP and case writes | Outside the boundary until LC-03 or LC-07 | Scheduled |

## 9. Roadmap by milestone

The package IDs from the LOAD-LIFECYCLE-01A assessment are unchanged.

| Milestone | Packages | Exit criterion |
| --- | --- | --- |
| M1 Command integrity | LC-01 (01A design; 01B.1, 01B.2, 01B.3), LC-02, LC-03 | Every human mutation is current-authorized and guarded, with explicit transitions; legacy and direct writes are gone |
| M2 Booking management | LC-04 (M-03, M-01), LC-05 | Single and multi-container bookings without email |
| M3 Dispatch management | LC-06, LC-07 (M-01) | Dispatch complete in the web; delivery through the outbox |
| M4 Load execution | LC-08, LC-09, LC-10 | Milestones, schedule changes and exceptions guarded and audited |
| M5 Documentation | LC-11 | The POD is identifiable and can be required |
| M6 Closeout and billing readiness | LC-12, LC-13 | Operational completion (Completed plus `closeout_stage`) is separate from accounting completion (`invoice_status`, later QuickBooks via BILLING-01) |
| M7 Operator acceptance and Streamlit retirement | Acceptance run, LC-14 | Full lifecycle in Next.js with Streamlit closed |

No milestone depends on an external integration. BEIE owns email intelligence; TMS owns operational authority.

## Evidence

- **Static reading** at the base commit: `application/`, `api/auth.py`, `api/routers/`, `api/main.py`, `services/dispatch_transition_service.py`, `services/operations_inbox_service.py`, `db_client.py`, `database/*.sql`, `pages_app/`, `ui_components/`, `.github/workflows/`.
- **Measured** on a throwaway PostgreSQL 16: trigger behaviour, same-transaction values, non-monotonic ordering, precision. Also a pandas-to-pydantic round trip.
- **Not inspected:** production configuration, including tokens, SMS and email. No test suites were run for LC-01A; LC-01B.1 results are in its PR.
