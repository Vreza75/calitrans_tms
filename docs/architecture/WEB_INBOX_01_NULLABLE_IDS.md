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

The fix is limited to building response models in
`application/work_items/queries.py`:
- `matched_load_id` and `case_id` use the existing
  `application.loads.queries.int_or_none` (`None`/`NaN` become `None`, and
  `7.0` becomes `7`).
- A private `_timestamp_or_none` maps `None`/`NaN`/`NaT` to `None` for
  `created_at`, `source_received_at` and `last_message_at` in the queue,
  detail and conversation builders.

The SQL, filters, sorting, pagination, allowed actions, classification,
matching and approval are unchanged. `confidence_score` is `NOT NULL` in the
schema, and `attachment_count` is coalesced in SQL, so neither can mix
nulls.

## Evidence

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
