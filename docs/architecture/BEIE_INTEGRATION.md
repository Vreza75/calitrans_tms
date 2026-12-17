# BEIE integration

**Status: proposed (EI-ARCH-02).** The owner approved the direction in EI-ARCH-01 on 2026-12-16. This records the decision and pins contract v1. No endpoint, worker, schema change or delivery exists yet; each later phase needs its own approval.

## Decision (proposed ADR)

| | |
| --- | --- |
| Context | TMS and BEIE (Business Email Intelligent Engine) both acquire and interpret email. TMS ingestion runs on a 5-minute GitHub Actions cron, keeps no raw evidence, and cannot reach a 10-second Inbox target. |
| Decision | BEIE owns email acquisition, raw evidence, parsing, attachment processing, classification, extraction, learning and model training and inference. TMS owns customer verification, load matching, authorization and every operational action. They integrate only through versioned events and a pull-only evidence API. |
| Alternatives | Keep extending TMS email processing; share one database; call BEIE code from TMS. All three couple deployments and privileges. |
| Consequences | The two deploy and fail independently. TMS keeps a pinned copy of the contract and must re-pin on every contract change. Legacy TMS ingestion stays in service until a per-mailbox cutover, then dormant until a separately approved retirement. |

BEIE records the same decision as proposed ADR-019 in its `docs/DECISION_LOG.md`.

## Contract v1 pin

`contracts/beie/v1/` is a byte-for-byte copy of BEIE `contracts/tms/v1/`. `PIN.json` names the BEIE commit and the SHA-256 of `MANIFEST.sha256`; the manifest hashes every schema, fixture and example file. `contracts/.gitattributes` keeps the bytes identical on Windows.

The current pin is BEIE commit `5833ff3470c41b17524c5d669c875c87d54fe40f`, the `main` commit that merged BEIE PR #28 after PostgreSQL 17.12 certification of its head `6552f61`. The contract tree is identical at both commits.

| Event | Direction | Purpose |
| --- | --- | --- |
| `email.received` | BEIE to TMS | Show the message in the Inbox: headers, current reply, raw evidence ID, attachment metadata. No attachment work precedes it. |
| `email.enriched` | BEIE to TMS | Suggestions: intent, entities, customer candidates, attachment evidence and fields, with rule or model version |
| `tms.correction` | TMS to BEIE | A human correction from TMS; reviewer role only, never a name |

## Consumer boundary

`api/schemas/beie_events.py` holds strict, closed pydantic models and `parse_beie_event`. They apply the same three layers as BEIE (BEIE `docs/INTEGRATION_CONTRACT.md`):

| Layer | Rules |
| --- | --- |
| Schema | Closed models; required, nullability, patterns, lengths, bounds and enums as pinned; unknown event types and schema versions rejected |
| Wire | Full-string patterns; integers are integer tokens (never `1.0` or a boolean); numbers are finite (no `NaN` or `Infinity`) |
| Semantic | `evidence_id` equals `sha256:` + `sha256`; an intent is either asserted (primary and finite confidence) or abstained (none of primary, confidence or secondary); `attachment_index` set exactly for attachment entities |

Each problem is reported by JSON path, in the same words as BEIE's validator where the fixtures name them. The models only validate: nothing creates loads, sends email, writes the database or confirms a customer. Customer candidates stay suggestions until TMS customer verification decides. The wire layer rejects surrogate code points in strings and object member names. Ordering, duplicate and conflict handling (BEIE `INTEGRATION_CONTRACT.md`, "Delivery, ordering and idempotency") applies to the future intake, not to these models.

## Blast radius (PB-007)

| Boundary | Effect of this change |
| --- | --- |
| Runtime code paths | None. No router, command, worker or service imports the new module. |
| Database and migrations | None |
| Configuration and secrets | None |
| Dependencies | None; pydantic is already a direct dependency |
| Tests | Adds `tests/test_beie_contract.py` (offline) |

Highest-impact assumption: that the TMS models and the BEIE contract agree. `test_models_match_the_pinned_schema_facet_for_facet` compares fields, required sets, closedness, nullability, patterns, lengths, numeric bounds and enums recursively. Every shared fixture (7 valid, 27 invalid) must get the same verdict and JSON path as in BEIE, and the locked `jsonschema` package checks the pinned schema as standard Draft 2020-12.

## Not yet built

Intake endpoint and idempotent upsert on the message key (needs an approved schema change); `tms.correction` outbox handler; evidence API proxy; reconciliation; the always-on BEIE worker; shadow mode and per-mailbox cutover. Order and gates: EI-ARCH-01 section 7.
