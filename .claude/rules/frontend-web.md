---
paths:
  - "web/**"
---

# Frontend (Next.js web client)

Phase 10 foundation — see `docs/architecture/WEB_CLIENT.md` for the full
architecture and `web/README.md` for setup/scripts/layout. Streamlit is
legacy UI, not an operational fallback - Loads, Inbox, and (Phase 10B)
the Dispatch Board are live here. Remaining Streamlit-only workflows are
migration candidates, not a system of record to preserve.

`web/lib/api/generated.ts` is generated from the live FastAPI OpenAPI
schema — never hand-edit it. After any FastAPI route or schema change, run
`npm run api:generate` (from `web/`) to regenerate it.

## Mutation forms, conflict recovery, route gating, cache isolation

Lessons from Phase 10D-5B's independent review remediation
(`docs/architecture/PHASE_10D_1_QA_PREP.md`, findings B01-B05 + session-cache +
cross-origin-PATCH), generalized here and in `DEFINITION_OF_DONE.md`'s
"Web/Next.js phases additionally" so later phases apply them by default:

- **Pin the optimistic-concurrency token at first input, not at mount.**
  An untouched field always re-derives from the live prop; once the user
  has typed into any field, the pinned `expected_updated_at`/
  `expected_version` never gets silently swapped by a background
  realtime refresh. See `DriverProfileForm.tsx`/`EnrollmentPanel.tsx`/
  `VehiclePanel.tsx` for the reference pattern.
- **Superseding a current record requires an optimistic precondition.**
  Pin the current identity/version or explicit absence at first input.
  Compare against locked authoritative state before inserting or retiring
  a cycle. On a known change, preserve the draft and block submission.
- **A stale-draft 409 requires explicit discard before a new edit.**
  Identify conflict reasons from the server contract. A scheduling overlap
  keeps the proposed window editable. A reason-bearing lifecycle action
  pins the record identity and version at first input. Never
  auto-retry with a silently refreshed token. A no-draft, single-click
  action (verify/reject/toggle) doesn't need a pinned snapshot at all —
  read the version straight from the latest query data at click time.
- **Gate a page/hook on every guard together before fetching**:
  feature-visibility flag AND permission AND a validated route param
  (e.g. a positive safe-integer id) — never fetch-then-check. See
  `drivers/[id]/page.tsx`'s `canLoad` composition.
- **Clear the query-cache client (not just invalidate) on sign-out and
  on credential/role change** — a new session must never read a prior
  session's cached sensitive response. Bind transport responses to the
  originating credential generation. Ignore obsolete successes and 401s,
  including when a session reuses the same token. Exercise credential
  changes with requests and body parsing still in flight.
- **New cross-origin mutation verbs (PATCH/PUT/DELETE) go into the CORS
  allowed-methods config in the same change that adds the route** — not
  discovered later from a failed preflight.


- **Operational scheduling uses an explicit timezone.** Label the zone in
  the form, reject nonexistent wall times, and require a choice between
  repeated instants. Invalidate affected queries after a local write so
  the workflow can continue before realtime delivery.
- **A mutation that changes a *related* resource server-side must
  invalidate that resource's query too, not only its own.** A load
  transition that reaches a completion status completes its outstanding
  assignment in the same server transaction (`apply_transition` →
  `complete_assignment_for_load`) - `useTransitionLoad`'s invalidation
  had to cover `loadKeys.assignments`, not just the load's own
  list/detail/timeline, or the dispatcher's own screen silently waits on
  a realtime broadcast that doesn't exist in a mocked/disconnected
  session. Lesson from Phase 10D-5E's Codex-review E01 remediation
  (`PHASE_10D_1_QA_PREP.md`) — when adding a new mutation, check every
  query key a *different* mutation on the same aggregate already
  invalidates, not only the ones that look locally obvious.
- **Playwright E2E runs against a prebuilt server with an explicit
  worker count, not `next dev`'s own default.** `next dev` compiles each
  route on first request — under default (CPU-derived) worker
  parallelism this is the root cause of cold-start navigation flakes
  (TECH_DEBT #16 §3; Phase 10D-5E Codex-review E02). `web/playwright.config.ts`'s
  `webServer` runs `next build && next start`, and `workers` is a fixed
  number — carry this forward in any new Playwright config rather than
  reintroducing `next dev` for speed of local iteration.


### Disposable browser safety

- Route live certification fixtures through one explicit disposable DSN. Use Python's destructive-target guard on the connection that performs each direct write. Require the run token and database marker even when callers omit the DSN argument.
- Verify FastAPI with the exact seeded record and marker. Authenticate the authorized Supabase loopback gateway's project-specific TLS pin before sending the service-role credential, then verify the exact seeded event.
- Pass sample-data DSNs on stdin and redact raw, encoded and embedded credentials from subprocess diagnostics. Provision Python and its dependencies explicitly for frontend CI safety tests. Run the strict mocked PR suite with zero retries and a fresh server.
