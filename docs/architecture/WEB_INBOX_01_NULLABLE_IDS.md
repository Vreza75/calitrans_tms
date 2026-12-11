# WEB-INBOX-01: Inbox list 500 on mixed nullable identifiers

Branch `fix/web-inbox-01-nullable-ids`, from master
`566abb07dc426bb05d12984c71d42f8245318ece`. This is independent of PR #29.

## Defect

`GET /api/v1/work-items` returned HTTP 500 whenever one page mixed null and
populated nullable columns.

- **Cause.** `pandas.read_sql` promotes a nullable integer column holding
  both NULL and integers to `float64`, with `NaN` for the nulls, and turns
  NULL timestamps into `NaT` when real ones are present.
- **Two failures in `application/work_items/queries.py`:**
  - `int(x) if x else None` reaches `int(NaN)`, because `NaN` is truthy, and
    raises `ValueError: cannot convert float NaN to integer`. This affected
    `matched_load_id` and, independently, `case_id`.
  - `NaT` timestamps fail Pydantic JSON serialization: on the queue
    (`source_received_at`) and in the conversation list when its messages mix
    null and real received times.
- **Effect.** The Web Inbox list failed to load in ordinary data.

## Fix

The fix keeps the SQL and changes only how rows reach the response models.

- **Exact rows at the query boundary.** `work_item_repo.list_work_items_page`
  and `work_item_repo.list_conversation_messages` return plain dicts from
  `db_client.read_records` (SQLAlchemy mappings) instead of a pandas frame.
  Nullable BIGINT identifiers arrive as `int` or `None`, and timestamps as
  `datetime` or `None`. Both functions are used only by the Web query layer.
- **Strict identifiers.** `application/work_items/queries.py` builds `id`,
  `matched_load_id` and `case_id` with `_exact_id`/`_required_id`. They
  accept only a Python or NumPy integer, or `None`. A float is refused
  (`TypeError`), never cast: a float means the value already passed through
  float64 and may be another record's ID.
- **Detail.** The detail read still uses the shared
  `inbox_repo.load_operations_inbox_record` (also used by Streamlit). A
  one-row frame keeps an `int64` or `None` column exact, and `_exact_id`
  refuses a float if that ever changes.
- **Timestamps.** `_timestamp_or_none` maps `None`/`NaN`/`NaT` to `None`.
  With exact rows, nulls arrive as `None`.

The SQL, filters, sorting, pagination, allowed actions, classification,
matching and approval are unchanged. `confidence_score` is `NOT NULL` in the
schema, and `attachment_count` is coalesced in SQL, so neither can mix
nulls. The Web API contract is unchanged: identifiers remain JSON integers.

## Review: BIGINT precision (2026-12-10)

Independent review at `024b5121f9d7eec61a8dddcaef17f9437b791081` returned
HOLD on one P2. The first fix converted the float64 values pandas produced
back to integers with `int_or_none`, so the 500 was gone but large IDs were
wrong.

**Trace** (disposable PostgreSQL, one page with `matched_load_id`
`9007199254740993` and one null row):

| Stage | Value |
|---|---|
| PostgreSQL | `9007199254740993` (`bigint`) |
| SQLAlchemy row | `9007199254740993` |
| `pandas.read_sql` frame | dtype `float64`: `9007199254740992.0`, `NaN` |
| `int_or_none` | `9007199254740992` |
| Domain model / JSON | `"matched_load_id":9007199254740992` |
| Detail (one-row frame) | dtype `int64`: `9007199254740993` |

float64 holds every integer exactly only up to 2^53. On a mixed page,
`9007199254740993` became `9007199254740992`, the ID of a different record,
and the list disagreed with the detail view. `BIGINT_MAX` came back as
`9223372036854775808`, which is not a valid BIGINT. `case_id` behaved the
same way.

**First attempt on the reviewed code**
(`test_work_item_bigint_ids.py`): **6 failed, 1 passed** (only ordinary IDs
passed). The browser BIGINT test also failed against the reviewed server
code.

**Regressions.**
- `tests/integration/operations_inbox/test_work_item_bigint_ids.py` (7,
  real FastAPI, raw JSON digits checked):
  - mixed null/populated `matched_load_id`, and mixed `case_id`, with
    `9007199254740992` and `9007199254740993` as distinct IDs;
  - signed BIGINT limits (`9223372036854775807`, `-9223372036854775808`) for
    the intake, load and case IDs, in list and detail;
  - pagination (12 rows over 2 pages, with BIGINT intake IDs across 2^53),
    the status, subject and queue filters (exact row sets), and `id` sort in
    both directions;
  - detail/list agreement;
  - nullable timestamps beside BIGINT IDs, including the conversation page;
  - ordinary IDs unchanged, with no float literal in the JSON.
- `tests/test_work_item_queries.py`: the mocks return exact rows. A float
  (`9007199254740992.0`, `NaN`, `7.0`) or a bool is refused, and NumPy
  integers and the limits are accepted.
- `web/e2e/web-inbox-nullable-live.spec.ts`: a second live test seeds
  BIGINT load and case IDs beside a null row. It checks the exact digits in
  the raw list and detail responses the browser receives, and navigates
  into each row.

**Adjacent queries inspected.**
- *Same demonstrated pattern:* none in the Web API.
- *Exact by construction:* `get_work_item_detail` (one-row frame),
  `AttachmentMeta.source_work_item_id` (from that record), the work-item
  commands' `case_id` (SQLAlchemy mapping), `job_id` (`RETURNING`).
- *Non-null primary keys only:* `application/loads/queries.py` exposes only
  `id`, which pandas keeps as exact `int64`. Its `container_sequence` and
  `container_total` are small counts, not identifiers.

**Remaining findings (not changed here).**
- *Web client precision.* **Resolved** in *Web Inbox identifier contract*
  below. The rounded ID could update the wrong load.
- *Streamlit Inbox.* `inbox_repo.load_operations_inbox_record_set` reads
  `matched_load_id` and `case_id` for many rows through `read_df`, the same
  float64 pattern. It is shared Streamlit code, outside this Web API fix.
- *Shared `int_or_none`* (`application/loads/queries.py`) still casts
  floats. It is no longer used for identifiers in the work-item queries.
- *PostgreSQL 17 wrapper.* Unavailable here (no Docker daemon).

## Web Inbox identifier contract (2026-12-10)

Approved direction: PostgreSQL identifiers stay exact Python integers inside
the server and cross the Web Inbox API as decimal strings. Starting point
`50f65814ebabba5bd13d5a94b16bf6844cde9da8`.

### Reproduction: a rounded ID updated the wrong load

Genuine Chromium, Next.js, FastAPI and disposable PostgreSQL, synthetic
records. A work item was matched to load `9007199254740995`, beside load
`9007199254740996`. In JavaScript, `Number("9007199254740995")` is
`9007199254740996`.

| | Observed at `50f6581` |
|---|---|
| Update Load request | `{"load_id":9007199254740996,...}` |
| Response | 200, `"load_id":9007199254740996` |
| Load `…996` (neighbour) | warehouse written, 1 communication row |
| Load `…995` (intended) | unchanged |
| Work item `matched_load_id` | re-linked to `…996` |

The write succeeds because this branch's base lacks PR #29's ownership
checks: `update_load_from_inbox_item` updates any `load_id` it receives,
then re-links the work item to it. **Confirmed: a silent write to the wrong
record.**

**A second, server-side cause.** Four duplicated `int_or_none` helpers
convert with `int(float(value_text))`:
- `services/operations_inbox_service.py`
- `services/load_matching_service.py`
- `services/operations_case_service.py`
- `services/operations_attachment_service.py`

So the server rounded `9007199254740995` to `…996` even when the request
was exact. The first database run of the new update test showed exactly
this. A client-only fix would not have prevented the wrong-target write.

### Identifier surface mapped

| Layer | Identifiers |
|---|---|
| Response models | `WorkItemSummaryOut.id/matched_load_id/case_id`, `WorkItemDetailOut.id/matched_load_id`, `AttachmentMetaOut.source_work_item_id`, `ConversationMessageOut.id`, `CommandResultOut.work_item_id`, `CreateLoadOut.load_id`, `UpdateLoadOut.load_id` |
| Request bodies | `UpdateLoadIn.load_id`, `LinkLoadIn.load_id` |
| Path and query | `/api/v1/work-items/{work_item_id}` and all its sub-routes; `/api/v1/attachments/{ref}/content?work_item_id=` |
| Generated types | the same fields become `string` in `web/lib/api/generated.ts` (regenerated) |
| Client | `?id=` URL selection (`page.tsx`), `useInbox.ts` hooks and mutation URLs, query keys (already `String(id)`), `WorkItemDetail.tsx` update/link payloads and inputs, `openAttachment` |

Every response and request model listed is used only by the work-items
and attachments routers.

### Correction

- **Server boundary** (`api/schemas/identifiers.py`).
  - `BigIntIdOut` is an exact `int` inside the server, serialized as a
    decimal string. A float is refused rather than serialized.
  - `BigIntIdIn` (bodies, path and query) accepts a canonical decimal
    string (`^(0|-?[1-9][0-9]{0,18})$`, one spelling per identifier), or a
    JSON integer only within ±(2^53 − 1).
  - Anything outside signed BIGINT, non-canonical (`"-0"`, `"+7"`, `"007"`,
    `"1e3"`, `" 7"`), a bool, a float, or a JSON integer beyond 2^53 − 1
    (possibly already rounded by its sender) fails validation: **422
    `VALIDATION_ERROR`**, before any query or command.
  - Errors use `PydanticCustomError`, so the 422 envelope stays
    JSON-serializable. The one exception is a JSON number that overflows
    to infinity, a pre-existing issue (see *Pre-existing: `1e309` returns
    HTTP 500*).
- **Server internals.** The four service `int_or_none` helpers convert
  exact integers and integer text exactly and never raise.
  - Integer text with more than 19 significant digits, and any result
    outside signed BIGINT, is `None`.
  - Other inputs keep the legacy float path (`"7.0"` → 7, NaN → None).
  - `int_or_none` is for readers. A business command that writes an
    identifier where `None` means something (unlink, clear) must classify
    it with a command-boundary check instead (see *Review: invalid
    identifier became an unlink*).
- **Client.**
  - `web/lib/api/identifiers.ts` (`EntityId`, `parseEntityId`) validates
    the decimal form without numeric conversion. No `Number()`,
    `parseInt()` or unary `+` touches an Inbox identifier.
  - It trims whitespace, canonicalizes `"-0"` to `"0"`, and range-checks
    with `BigInt` comparisons.
  - Realtime inbox invalidation builds the detail key from the same
    canonical form.
  - Load-ID inputs are `type="text" inputMode="numeric"`. The buttons stay
    disabled until the value is canonical.
  - URL path segments are `encodeURIComponent`-encoded.

Authorization, matching, approval, SQL filters, sorting, pagination and
nullable handling are unchanged.

### Compatibility implications

- **Breaking for JSON consumers of the Web Inbox API.** Identifier fields
  in the listed responses are now strings (`"42"`, not `42`). The only
  in-repo consumer, the Next.js client, is updated. Any external script
  reading these fields must accept strings.
- **Requests stay compatible for ordinary IDs.** JSON integers up to
  2^53 − 1 are still accepted for `load_id`. Path and query values were
  always text. Larger values must be sent as strings.
- **Unchanged:** the Loads, Dispatch, Drivers, Jobs and Auth APIs still
  return JSON integer IDs. Realtime `aggregate_id` was already a string.

### Regressions

- `tests/test_api_identifiers.py` (mocked, 47):
  - parsing accepts and rejects the listed forms, including the limits;
  - update-load passes the exact int to the command;
  - invalid body, path and query IDs return 422 with no command call;
  - responses refuse a float.
- `test_work_item_bigint_ids.py` (17, real PostgreSQL), in addition to the
  earlier list/detail/pagination/limits/timestamp cases (now asserting
  decimal strings):
  - update-load changes only load `9007199254740995`, not `…996`;
  - a rounded JSON number, a float, exponent text or 2^63 is refused by
    update-load and link-load with a whole-table zero-write snapshot;
  - link-load binds the exact large ID;
  - out-of-range path IDs are refused before PostgreSQL.
- `test_work_item_list_nullable_ids.py`: asserts the decimal-string form.
- `tests/test_service_int_or_none_exact.py` (60): the four service helpers
  are exact for large integers, integer text and NumPy integers. Legacy
  inputs are unchanged. Without the fix, 20 fail (the large-integer cases).
- Live browser (`web-inbox-nullable-live.spec.ts`, 4 tests):
  - mixed-null navigation;
  - exact list and detail digits, rendered exactly (including 2^53 + 1);
  - Update Load sends `"9007199254740995"` and only that load changes;
  - Link with a typed large ID sends it exactly, and non-canonical input
    keeps the button disabled.
- Web unit tests: `entity-id.test.ts` (adjacent IDs stay distinct in
  query keys); `open-attachment.test.ts` (an exact BIGINT `work_item_id`
  in the URL).

### Results

| Check | Result |
|---|---|
| Update Load in Chromium at `50f6581` | wrong load `…996` written, work item re-linked (above) |
| New database update test with only the API contract changed | returned `…996` (server `int_or_none`) |
| BIGINT and nullable-ID files (24) | **24 passed**, three runs |
| Live browser | **4 passed** |
| All disposable-PostgreSQL suites on this branch | **211 passed, 3 deselected** |
| Eleven Inbox CASE suites | **49 passed** |
| Authentication, session and permission tests | **256 passed, 1 skipped** |
| Full backend | **1,723 passed, 248 skipped** (includes `test_service_int_or_none_exact.py`, 60) |
| Web | tsc and eslint clean; vitest **116 passed**; `api:generate` stable |
| PostgreSQL 17 wrapper | exit 1, no Docker daemon (runs used PostgreSQL 16, `en_US.UTF-8`) |

### Remaining application-wide identifier risks (not changed here)

- **Other Web APIs.** Loads, Dispatch and their client code still send JSON
  integer IDs (`LoadSummaryOut.id`, `LoadCommandResultOut.load_id`,
  `DocumentUploadOut.document_id`, Loads routes). They are exact up to
  2^53 − 1 only. Migrating them needs its own compatibility decision.
- **Realtime `event_id`** ordering in `web/lib/realtime` is numeric.
- **Server-side float helpers** that remain:
  - `repositories/load_repo.int_or_none`, `case_repo.int_or_none` and
    `task_repo._int_or_none`;
  - `dispatch_workflow_service._int_or_none`;
  - the case key in `operations_inbox_service` (`int(float(case_id))`).
  None is on the Web Inbox update or link path; each rounds above 2^53.
- **Streamlit Inbox** record set (`read_df` float64), as noted above.
- **Unguarded load target.** `update_load_from_inbox_item` still accepts
  any `load_id`. PR #29's ownership checks are the authorization
  safeguard for that; this fix only guarantees the ID is the one the
  dispatcher saw.

## Certification follow-up: negative zero and oversized text (2026-12-10)

Independent certification of `b9fd62f6a51f629ea1d9a6dc96aaf29a0560554b`
confirmed the BIGINT correction and raised two findings. Both are fixed
here without changing the design.

**1. Negative-zero cache identity.**
- The server pattern accepted `"-0"` as work item 0.
- The client kept `"-0"` as the selected ID, so the page cached the detail
  under `["inbox", "detail", "-0"]`.
- Realtime events carry the server's canonical `aggregate_id` (`"0"`) and
  invalidated `["inbox", "detail", "0"]`, which is a different entry.

The fix:
- The strict boundary rejects `"-0"` (422).
- `parseEntityId` maps navigation `"-0"` to `"0"`, so the browser requests
  `/work-items/0`.
- Realtime inbox invalidation canonicalizes `aggregate_id` before building
  the key.

**2. Oversized decimal text in the four service helpers.** The exact branch
added in `ab1f5db` called `int(value_text)` outside the helpers' old
`try … except Exception`. Integer text beyond Python's 4,300-digit limit
raised `ValueError`, where earlier code returned `None`.

The fix:
- Integer text is measured before parsing. More than 19 significant digits
  is beyond BIGINT and returns `None` without calling `int()`.
- Leading zeros are dropped first, so a long run of zeros cannot reach the
  limit either.
- Any result outside signed BIGINT is `None`.

Exactness within BIGINT is unchanged. *Behaviour note:* non-integer text
whose value lies outside BIGINT (for example `"1e20"`) now returns `None`
instead of an integer no PostgreSQL BIGINT column could hold.

**Property tests.** Hypothesis is not in the hash-locked
`requirements-dev.lock.txt`, and the frontend has no property-testing
library, so the tests use seeded, bounded generators with the existing
tools.
- Each run draws 3,000 identifiers deterministically across the whole
  signed BIGINT domain, plus dense bands around 2^53 and both limits,
  plus boundary values. More than half are values float64 or `Number()`
  would round, so exact results show no float conversion took place.
- `tests/test_identifier_properties.py` (23):
  - exact round-trip through parsing and response serialization;
  - adjacent identifiers stay distinct;
  - one accepted spelling per identifier (`"-0"`, `"+n"`, `"0n"`, `"n.0"`,
    `"ne0"`, whitespace and Arabic-Indic digits are refused);
  - invalid and oversized input (to 6,000 digits, 500 random strings) is
    `ValueError` and HTTP 422, never another exception or a 500;
  - null serializes as null beside populated IDs;
  - for each of the four helpers: exact across the domain, distinct and
    order-preserving, never raises, and null and legacy inputs unchanged.
- `web/tests/entity-id.property.test.ts` (6): the same invariants for
  `parseEntityId` using `BigInt`, plus realtime invalidation. An event with
  the canonical `aggregate_id` invalidates the entry the page cached (via
  `"-0"` navigation for zero) and leaves the adjacent ID's entry alone.
- Live browser: navigating to `?id=-0` requests only `/api/v1/work-items/0`
  and shows work item 0. `?id=+7`, `007`, `1e3` and a 20-digit value send
  no detail request.

| Check | Reviewed `b9fd62f` | After |
|---|---|---|
| `test_identifier_properties.py` | **7 failed**, 16 passed | **23 passed**, three runs |
| Oversized helper text (4,301 digits) | `ValueError` | `None` |
| `entity-id.property.test.ts` | **3 failed**, 3 passed | **6 passed** |
| Live browser | `-0` test failed (requested `/work-items/-0`); 4 passed | **5 passed** |
| BIGINT and nullable-ID database files (24) | n/a | **24 passed**, two runs |
| All disposable-PostgreSQL suites on this branch | n/a | **211 passed, 3 deselected** |
| Eleven Inbox CASE suites | n/a | **49 passed** |
| Authentication, session and permission tests | n/a | **256 passed, 1 skipped** |
| Full backend | n/a | **1,746 passed, 248 skipped** |
| Web | n/a | tsc and eslint clean; vitest **122 passed**; `api:generate` unchanged |
| PostgreSQL 17 wrapper | n/a | exit 1, no Docker daemon (runs used PostgreSQL 16, `en_US.UTF-8`) |

## Review: invalid identifier became an unlink (2026-12-11)

Independent review of `3d7e459eacb0f9dee7a33652246352ec9fdc0f93` returned
HOLD on one confirmed shared-service write regression.

**Reproduction** (disposable PostgreSQL 16, synthetic case linked to load
2^53 + 3, complete before/after snapshots). The call was
`update_operations_case(linked_load_id="9223372036854775808", status="Closed", ...)`:

| | Result |
|---|---|
| Reviewed `3d7e459` | Returned normally. The case was closed, reassigned to Billing and **unlinked** (`linked_load_id` NULL), with 1 note, 1 owner-history row and 2 event rows committed. |
| Base `566abb0` | `DataError: bigint out of range`. Rolled back, nothing changed. |

Cause:
- `update_operations_case` converted `linked_load_id` with the non-throwing
  `int_or_none`.
- After `1b3c11f`, out-of-range text returns `None`.
- `None` is an instruction here: `linked_load_id = NULL`, an intentional
  unlink.

So an invalid supplied value became a valid-looking business change. The
same command on `566abb0` already silently unlinked on malformed input
(`"abc"`, `"0x2a"`, `True`, a 5,000-digit string), and rounded
`"-9223372036854775809"` onto an existing load. The regression added
oversized text to that pre-existing class.

**Fix at the business-command boundary** (`services/operations_case_service.py`):
- `_supplied_bigint_id(value, field=...)` classifies a supplied
  identifier:
  - **explicitly missing** → `None`, which keeps the intentional unlink.
    Missing means blank text, or any *scalar* pandas treats as missing:
    `None`, `pd.NA`, `pd.NaT`, Python and NumPy float NaN (float16, 32, 64,
    longdouble), NumPy `datetime64`/`timedelta64` NaT, and `Decimal("NaN")`.
    That is the same set `int_or_none` reads as missing. Text such as
    `"nan"` is not missing; it is malformed. Array-likes are never
    truth-tested; they are rejected. (Corrected 2026-12-11; see the
    follow-up below.)
  - **valid** (int, NumPy int, integer text, or an integral float of at
    most 2^53 − 1) → the exact int;
  - **anything else** (malformed, oversized, out of range, bool, any
    non-missing NumPy `datetime64`/`timedelta64`, a fractional, infinite or
    possibly-rounded float) → `InvalidIdentifierError` (a `ValueError`).
- `update_operations_case` runs it before opening the transaction, so a
  rejected update writes nothing.
- `int_or_none` stays non-throwing for readers. `case_id` keeps its
  existing behaviour: an unusable case id is a no-op with no writes.
- The atomic case update, status note, owner history, events, SLA and
  intake sync are unchanged. The Web Inbox string-ID contract and the
  earlier identifier and realtime fixes are untouched.

**Other mutation call sites of the four helpers** (inspected, unchanged):

| Site | Why safe |
|---|---|
| `case_id`/`load_id` guards in the case, inbox, matching and attachment services (`x = int_or_none(x); if x is None: return`) | An invalid value is a no-op: no write. |
| `get_or_create_operations_case` (`linked_load_id`) | Writes `coalesce(:linked_load_id, linked_load_id)`: `None` never unlinks. Input is the internal matcher's integer. |
| `update_load_from_inbox_item` (`load_id`) | `None` returns "Missing matched load id" before any write. The API boundary has already validated the ID. |
| `update_load_from_operations_parsed`, attachment linking (`load_id`) | Return before any write when `None`. |
| `_prepare_operations_email_record` (`matched_load_id`) | Internal classification metadata only. |
| Streamlit `ops._int_or_none(...)` | Convert values read from records, then skip when `None`. |

**Regressions** (`tests/integration/operations_inbox/test_case_linked_load_validation.py`,
31, complete snapshots of `operations_cases`, `operations_case_notes`,
`operations_case_owner_history`, `operations_case_events`, `order_intake`,
`loads`, `load_communications` and `domain_events` when present):
- **15 invalid supplied values** are rejected with zero persisted business,
  note, audit or event writes: oversized and undersized text and ints, a
  5,000-digit string, malformed, decimal, float and exponent text, hex,
  bool, fractional and infinite floats, a lossy float above 2^53, a list.
- **8 valid values** link exactly and atomically (case, note and intake
  sync together; loads and communications untouched): adjacent BIGINT
  2^53 + 4 as text, int and NumPy; BIGINT max text; BIGINT min; an
  ordinary sequence-generated ID as int, padded text and exact float.
- **6 explicitly missing values** (omitted, `None`, blank, whitespace, NaN,
  `pd.NA`) keep the intentional unlink. The intake keeps its match
  (`coalesce`), unchanged.
- A foreign-key failure inside the command rolls back everything.
- An unusable `case_id` is still a no-op.

| Check | Result |
|---|---|
| New regression file at `3d7e459` | **11 failed**, 20 passed. `"1.5"`, `"7.0"`, `"1e3"` and `7.5` passed only because truncation hit nonexistent loads. |
| New regression file at `566abb0` | **11 failed**, 20 passed (the pre-existing unlink and rounding cases above) |
| After the fix | **31 passed** |
| Focused service tests (transaction boundary, identifier properties, helper exactness, API identifiers) | **135 passed** |
| All disposable-PostgreSQL suites on this branch | **242 passed, 3 deselected**, three runs |
| Eleven Inbox CASE suites | **49 passed** |
| Live browser | **5 passed** |
| Authentication, session and permission tests | **256 passed, 1 skipped** |
| Full backend | **1,746 passed, 279 skipped** |
| Web | tsc and eslint clean; vitest **122 passed**; no client drift |
| PostgreSQL 17 wrapper | exit 1, no Docker daemon (runs used PostgreSQL 16, `en_US.UTF-8`) |

*Test-isolation note.* The first draft of the new file seeded an ordinary
load with explicit ID 42 without advancing the `loads` sequence. A later
file's sequence-generated insert collided with it
(`test_movement_approval`, `loads_pkey`). The fixture now creates the
ordinary load through the sequence; explicit IDs are only BIGINT values
the sequence never reaches.

### Follow-up: NumPy missing values (2026-12-11)

Independent review of `64eca7e6aee2cb86d64a144dc677631c6634364e` closed the
invalid-to-unlink regression but returned HOLD on one compatibility
finding. `_supplied_bigint_id` recognised missing values by identity
(`None`, `pd.NA`, `pd.NaT`) and Python `float` NaN only.

**Reproduction** (real `update_operations_case`, disposable PostgreSQL,
complete snapshots):

| Value | Previous HEAD `3d7e459` | Reviewed `64eca7e` |
|---|---|---|
| `np.float32("nan")` | intentional unlink (case link cleared, intake match kept) | `InvalidIdentifierError`, zero writes |
| `np.datetime64("NaT")` | intentional unlink | `InvalidIdentifierError`, zero writes |

**Fix (missing-value classification only).** The first check is now
`is_scalar(value) and pd.isna(value)`. Every scalar pandas treats as
missing becomes `None` (unlink), consistent with `int_or_none`.
`is_scalar` runs first, so lists, tuples, NumPy arrays (including 0-d) and
`Series` never reach `pd.isna`'s array result or an ambiguous truth test;
they are still rejected.

Everything else is unchanged:
- strict rejection of malformed, oversized, fractional, infinite, boolean
  (including `np.bool_`) and precision-unsafe values;
- exact signed BIGINT handling;
- `int_or_none`, the Web API contract, and the atomic update with
  zero-write rejection.

*Deliberately unchanged:* non-missing `np.float32` values (even integral
ones like `np.float32(12.0)`) and `Decimal` values stay rejected, as in
`64eca7e`. No in-repo caller supplies them, and float32 is exact only up
to 2^24.

**Regressions** (`test_case_linked_load_validation.py`, now 60, complete
snapshots):
- *Missing (15, unlink):* omitted, `None`, blank, whitespace, NaN,
  `pd.NA`, NumPy float16/32/64/longdouble NaN, `datetime64` NaT (generic
  and ns), `timedelta64` NaT, `pd.NaT`, `Decimal("NaN")`. Each must change
  only the case, note, history and event tables; `order_intake`, `loads`
  and `load_communications` are byte-identical.
- *Negative controls (17 new, zero writes):* `"nan"`, `"NaT"`, `"None"`,
  NumPy ±inf, `np.float64(7.5)`, `np.float32(12.0)`, `np.bool_(True)`,
  `np.uint64(2**64 - 1)`, `np.datetime64("2026-01-01")`, `pd.Timestamp`,
  `Decimal("7")`, an array of NaN, a 0-d NaN array, a list of NaN, a tuple
  of `None`, and a `Series` of NaN.
- *Positive controls (3 new, exact link):* `np.uint64(BIGINT_MAX)`,
  `np.int64` and `np.float64` ordinary IDs.

| Check | Result |
|---|---|
| Regression file at `64eca7e` | **7 failed**, 53 passed (float16/32/longdouble NaN, the three NumPy NaT forms, `Decimal("NaN")`) |
| After the fix | **60 passed** |
| Focused service tests | **135 passed** |
| All disposable-PostgreSQL suites on this branch | **271 passed, 3 deselected**, two runs |
| Eleven Inbox CASE suites | **49 passed** |
| Live browser | **5 passed** |
| Authentication, session and permission tests | **256 passed, 1 skipped** |
| Full backend | **1,746 passed, 308 skipped** |
| Web | tsc and eslint clean; vitest **122 passed**; no client drift |
| PostgreSQL 17 wrapper | exit 1, no Docker daemon (runs used PostgreSQL 16, `en_US.UTF-8`) |

### Follow-up: NumPy durations accepted as integers (2026-12-11)

Independent review of `bb8fe1176e32c8e067db0db631c3aacf9b881619` returned
HOLD on one business-command validation defect. NumPy registers
`timedelta64` as a subclass of `np.signedinteger`, so it passes
`isinstance(value, numbers.Integral)`, and `int()` of a nanosecond, month,
year or generic-unit timedelta returns the bare count.

**Reproduction** (real `update_operations_case`, disposable PostgreSQL,
with the load named by the count present, complete snapshots):

| Value at `bb8fe11` | Result |
|---|---|
| `np.timedelta64(<load>, "ns")`, `"M"`, `"Y"`, generic | Returned normally. The case was **relinked** to that load and the intake match changed; a note, owner history and events were committed. |
| `np.timedelta64(<load>, "D")` (and `us`, `ms`, `s`, `m`, `h`, `W`) | Raw `TypeError` from `int()`. No writes, but not a controlled rejection. |
| `np.timedelta64(-<load>, "ns")` | Converted to a negative ID; the foreign key failed. |

**Fix (semantic type validation only).** After the scalar missing check
(so NaT still unlinks) and before the boolean and integral branches,
`_supplied_bigint_id` rejects every `np.datetime64` and `np.timedelta64`
with `InvalidIdentifierError`. `datetime64`, `pd.Timedelta` and
`pd.Timestamp` were already rejected; they are now covered by tests.

Everything else is unchanged: Python and NumPy integers are exact (int16,
32 and 64, uint32 and 64, both BIGINT limits), and supported integer text
and safe floats still work. The missing-value unlink, strict rejection,
atomic rollback and zero-write rejection, the Web Inbox contract and the
earlier BIGINT and realtime fixes are untouched.

**Regressions** (`test_case_linked_load_validation.py`, now 98, complete
snapshots). Each temporal or unsupported value is built from the fixture's
real, sequence-generated load ID, so a wrongful conversion would visibly
relink that existing load.
- *Rejected with zero writes (25):* `timedelta64` in ns, us, ms, s, m, h,
  D, W, M, Y, generic and negative ns; `datetime64` in ns, s and D;
  `pd.Timedelta`; `pd.Timestamp`; Python `timedelta`; `Decimal`;
  `Fraction`; `complex`; `bytes`; `np.bool_`; a NumPy array; a 0-d array.
  Each must produce no relink, unlink, case note, owner history, event or
  intake change.
- *Missing controls (+2):* `timedelta64` NaT (ns) and `datetime64` NaT
  (day) still unlink.
- *Integer controls (7):* Python int, NumPy int16/32/64, uint32/64 and
  integer text link exactly.
- *Exact BIGINT boundaries (4):* NumPy int64 max and min, Python int max,
  text min.

| Check | Result |
|---|---|
| Regression file at `bb8fe11` | **12 failed**, 86 passed (every `timedelta64` unit) |
| After the fix | **98 passed** |
| Focused service tests | **135 passed** |
| All disposable-PostgreSQL suites on this branch | **309 passed, 3 deselected**, two runs |
| Eleven Inbox CASE suites | **49 passed** |
| Live browser | **5 passed** |
| Authentication, session and permission tests | **256 passed, 1 skipped** |
| Full backend | **1,746 passed, 346 skipped** |
| Web | tsc and eslint clean; vitest **122 passed**; no client drift |
| PostgreSQL 17 wrapper | exit 1, no Docker daemon (runs used PostgreSQL 16, `en_US.UTF-8`) |

## Pre-existing: `1e309` returns HTTP 500 (not fixed here)

A JSON request body containing a number that overflows a double (for
example `{"load_id": 1e309}`) returns **500 `INTERNAL_ERROR`** instead of
422.
- Python's JSON parser reads `1e309` as `inf`, and validation rejects it
  correctly.
- The 422 handler (`api/errors.py::_request_validation`) then echoes
  `exc.errors()`, including each rejected `input`, in the envelope.
- `JSONResponse` cannot encode `inf`, so it raises
  `ValueError: Out of range float values are not JSON compliant`.

This is independent of the identifier work. It reproduces on PR #30's base
`566abb0` on `/api/v1/work-items/{id}/link-load` and on the untouched Loads
route `/api/v1/loads/{id}/assign-driver` (whose field is a string). It
affects any JSON body route. No write occurs: validation fails before any
command.

A fix belongs in the shared error envelope, for example dropping or
stringifying non-finite `input` values. It is outside this PR's scope.

## Evidence

*First fix (2026-12-08). For the BIGINT precision round, see the results
below this table.*

| Check | Before (master code) | After |
|---|---|---|
| Disposable PostgreSQL, real FastAPI responses (`test_work_item_list_nullable_ids.py`) | Mixed page, case-only mixed page and pagination: `ValueError` (500); null-received pages: serialization error | **7 passed** |
| Unit tests on a real pandas mixed frame (`test_work_item_queries.py`) | 2 failed, `int(NaN)` | **10 passed** |
| Live browser to Next.js to FastAPI (`web/e2e/web-inbox-nullable-live.spec.ts`) | Search failed; API logged `ValueError` | **1 passed** |
| All disposable-PostgreSQL suites on this branch | n/a | **194 passed, 3 deselected** |
| Full backend `pytest -q` | 1,609 passed | **1,611 passed, 231 skipped** |
| Web | n/a | tsc and eslint clean; vitest **96 passed** |

**Database cases covered:**
- a matched-only page;
- an unmatched-only page;
- a mixed page;
- mixed case IDs with null received times;
- a case-ID-only mixed page;
- 12 mixed rows over 2 pages at page size 10, with status, subject, queue and
  sort filters;
- detail and conversation with a null received time.

**Browser path:** real login; 27 mixed rows over 2 pages (Next and Previous);
open a matched and an unmatched row; filter by the Existing Load Updates and
New Orders queues; every list response returns 200.

All runs used fresh, verified-empty, loopback-only PostgreSQL **16** clusters
with random credentials and verified teardown. The PostgreSQL 17 Docker
wrapper is unavailable in the authoring environment.

**BIGINT precision round (2026-12-10)**, disposable PostgreSQL 16,
`en_US.UTF-8`:

| Check | Reviewed code `024b512` | After |
|---|---|---|
| `test_work_item_bigint_ids.py` | 6 failed, 1 passed | **7 passed** |
| BIGINT and nullable-ID files (14) | n/a | **14 passed**, three runs |
| `test_work_item_queries.py` (mocks now return exact rows) | n/a | **15 passed** |
| Live browser (`web-inbox-nullable-live.spec.ts`) | BIGINT test failed; navigation passed | **2 passed** |
| All disposable-PostgreSQL suites on this branch | n/a | **201 passed, 3 deselected** |
| Eleven Inbox CASE suites | n/a | **49 passed** |
| Full backend `pytest -q` | n/a | **1,616 passed, 238 skipped** |
| Web | n/a | tsc and eslint clean; vitest **96 passed**; `api:generate` unchanged |
| PostgreSQL 17 wrapper | n/a | exit 1, no Docker daemon |

## Re-running

The live browser spec is opt-in. Start FastAPI bound to a verified disposable
database (`INBOX_CERTIFICATION_DATABASE_URL` and `..._IDENTITY`,
`CALITRANS_QA_DATABASE_IDENTITY`, `CALITRANS_ALLOW_QA_DATA`), plus
`npm run dev`, then:

```bash
cd web && WEB_INBOX_LIVE=1 WEB_INBOX_PYTHON=../.venv/bin/python WEB_INBOX_REPO_ROOT=.. \
  npx playwright test e2e/web-inbox-nullable-live.spec.ts
```

The spec seeds through `tests/integration/operations_inbox/web_inbox_browser_seed.py`,
which goes through the harness's identity checks.
