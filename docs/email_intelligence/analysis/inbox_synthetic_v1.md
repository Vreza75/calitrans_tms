# Analysis: existing-load messages classified as New Booking (inbox_synthetic_v1)

Missing load context explains only part of these errors. In a controlled probe that supplied a successful load match, 8 of the 13 messages were still classified as New Booking, and only 2 became correct.

The baseline metrics in [`results.json`](../../../evaluation/results/inbox_synthetic_v1/results.json) are unchanged. This page separates what was observed, what a controlled probe showed and what is still unexplained.

## Observed in the baseline

Measured at evaluator commit `321b954`, offline, with every load lookup blocked. 13 of the 30 messages labelled with an existing-load intent were classified as New Booking:

`appointment_change-es`, `booking_update-en`, `booking_update-es`, `cancellation-en`, `cancellation-es`, `critical-02`, `document_request-en`, `document_request-es`, `driver_issue-en`, `driver_issue-es`, `missing_information-es`, `port_issue-es`, `status_request-es`.

The original report attributed all 13 to the missing database context. That attribution was not tested and is withdrawn.

## Controlled-probe evidence

**Independent review of PR #32:** a probe that supplied a successful synthetic load match found that 8 of the 13 were still classified as New Booking.

**Reproduction at `6046163`** (PR #32 head, 2026-12-15). Method:

1. Run the same offline guard and per-message entry point as the evaluator.
2. Replace `resolve_load_match` in `services.operations_inbox_service` so it returns `LoadMatch("unique_match", ({"Load ID": 9001, "Match Score": 100},))`.
3. Record the arguments and result of the triage rule step, `_request_type_from_rules`.

The result was the same: 8 of 13.

| Message | Labelled intent | Scoring classifier | Triage with a matched load | Final type |
| --- | --- | --- | --- | --- |
| `appointment_change-es` | appointment_change | New Booking | rule fired | Appointment Update (correct) |
| `booking_update-en` | booking_update | New Booking | rule fired | Booking Update (correct) |
| `cancellation-en` | cancellation | New Booking | rule fired | Booking Update (wrong) |
| `driver_issue-en` | driver_issue | New Booking | rule fired | Booking Update (wrong) |
| `port_issue-es` | port_issue | New Booking | rule fired | Appointment Update (wrong) |
| `booking_update-es` | booking_update | New Booking | fell back to classifier | New Booking |
| `cancellation-es` | cancellation | New Booking | fell back to classifier | New Booking |
| `critical-02` | status_request | New Booking | fell back to classifier | New Booking |
| `document_request-en` | document_request | New Booking | fell back to classifier | New Booking |
| `document_request-es` | document_request | New Booking | fell back to classifier | New Booking |
| `driver_issue-es` | driver_issue | New Booking | fell back to classifier | New Booking |
| `missing_information-es` | missing_information | New Booking | fell back to classifier | New Booking |
| `status_request-es` | status_request | New Booking | fell back to classifier | New Booking |

What the probe confirms, for all 13 messages:

- `is_booking_confirmation` is true.
- The scoring classifier (`classify_customer_request`) returns New Booking through its booking-confirmation shortcut, which does not consult a load match.
- With a matched load, the triage step skips its own booking rule (`already_matched_load`).
- In 8 messages no later triage rule fires, and triage returns the classifier's New Booking as its fallback.

**Probe limits.** Only the load matcher was replaced. The later customer-authority step (`_email_load_routing`) still ran offline and cleared the match as "lookup unavailable". So the probe tests the booking rule with load context, not the full database-backed routing path.

## Unresolved causes

- **Why no triage rule fires for the 8.** Seven are Spanish; one is English. Possible explanations, **not verified message by message**:
  - the triage keyword lists may lack the Spanish wording these messages use;
  - the triage document rule needs an attachment (`DOCUMENT_TERMS` together with `attachments_present`), and the fixtures carry none.
- **Whether the scoring classifier's booking-confirmation shortcut should consult a load match.** This is a rule-design decision for the owner. Nothing is changed here.
- **The 3 messages that moved to another wrong type with a match.** Their individual rule paths were not traced.

## Next step

**Database-aware evaluation (EI-EVAL-01B).** The same dataset runs against a seeded disposable database with synthetic loads and customers, so the full matching and customer-authority path executes. It will measure what load context changes in practice. The controlled synthetic-match probe observed 8 of these 13 messages still classified as New Booking. The probe replaced only the load matcher, so the outcome on the full database-backed path is unknown until that evaluation runs.

Any rule change is then measured on a new dataset version, not on these messages.
