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
- *Web client precision.* The browser parses JSON numbers into JavaScript
  numbers, which hold integers exactly only up to 2^53.
  - `9007199254740993` is exact on the wire but renders as
    `9007199254740992`.
  - `WorkItemDetail.tsx` sends `load_id: Number(... matched_load_id)` in
    update-load, so it would target a rounded ID.
  - Fixing this needs the separate compatibility decision on the
    identifier contract (for example string IDs).
- *Streamlit Inbox.* `inbox_repo.load_operations_inbox_record_set` reads
  `matched_load_id` and `case_id` for many rows through `read_df`, the same
  float64 pattern. It is shared Streamlit code, outside this Web API fix.
- *Shared `int_or_none`* (`application/loads/queries.py`) still casts
  floats. It is no longer used for identifiers in the work-item queries.
- *PostgreSQL 17 wrapper.* Unavailable here (no Docker daemon).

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
