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
