# Analysis: effect of customer and load context (EI-EVAL-01B, inbox_synthetic_v1)

Database context changed intent classification for 2 of the 71 messages. Department routing did not change. No message received an authorized load link. The full measured results are in [`evaluation/results/inbox_synthetic_v1_context/results.md`](../../../evaluation/results/inbox_synthetic_v1_context/results.md); this page separates what was **observed** from **hypotheses** about causes. All data is synthetic, so none of it is operational accuracy.

## Observed

**Three conditions**

| Measure | offline | controlled | database:unique |
| --- | --- | --- | --- |
| Intent accuracy | 39.4% | 42.2% | 40.8% |
| Intent macro F1 | 0.345 | 0.362 | 0.354 |
| Department routing accuracy | 60.6% | 60.6% | 60.6% |
| Messages referring to a load, classified New Booking | 13 of 33 | 8 of 33 | 11 of 33 |
| Correct load links / all links | 0 / 0 | 0 / 0 | 17 / 17 |

- **controlled:** only the classification-stage matcher returns the correct load. Of the 13 baseline New Booking errors, 8 remain, matching the PR #32 review probe. Intent was fixed for 2 messages (`appointment_change-es`, `booking_update-en`) and changed to another wrong intent for 3 (`cancellation-en` and `driver_issue-en` to Booking Update, `port_issue-es` to Appointment Update). No load link survives, because the customer-authority step still runs offline.
- **database:unique:** the unmodified pipeline against a seeded disposable PostgreSQL database.
  - Intent was fixed for `booking_update-en` and changed, still wrong, for `cancellation-en` (now Booking Update).
  - 17 of the 33 messages referring to a load are linked to the correct load; none to a wrong one.
  - Every link has state `needs_confirmation:customer_unconfirmed`. None is authorized.
- **Still New Booking with a correct link:** 4 messages received the correct link yet are still classified New Booking: `booking_update-es`, `cancellation-es`, `document_request-en`, `missing_information-es`.
- **Changed by the controlled match but not by the database:** 3 messages. The database run produced no link for any of them, and all three stayed New Booking.
  - Only `appointment_change-es` reached its correct intent under the controlled match.
  - `driver_issue-en` changed to Booking Update and `port_issue-es` to Appointment Update: different wrong intents, not fixes.
- **16 messages referring to a load got no link:**
  - 13 end in `conflicting_identifiers`: the extracted identifiers include a value no seeded load column holds.
    - For container-only messages the parser sets `Reference Number` to the container number.
    - In 5 Spanish messages it also sets `Booking Number` to the container number.
    - The seeded load's reference number is its booking number, as loads created from a booking email carry (`services/order_intake.py`).
  - 3 end in `unverified_customer` with one identifier, which is not enough corroboration to route.
- **Load-entry sensitivity (`unique_no_reference`):** the same correct loads without a reference number. Links fell from 17 to 0, and `conflicting_identifiers` rose from 14 to 31 messages.
- **Other scenarios:**
  - ambiguous: no link in 33 of 33.
  - unmatched: no link in 33 of 33.
  - conflicting: 17 messages are linked, for review, to a load owned by another customer. All 17 have state `needs_confirmation`; no change was attempted or authorized.
- **Customer identification:**
  - No message carries an explicit customer label, so no customer is verified.
  - 70 messages have only a weak, sender-derived candidate. In 5 of them the candidate is message text rather than a company: a body sentence in `appointment_change-en`, `billing_dispute-en`, `critical-01` and `spam-en`, and a booking number with a greeting (`HOU8812950 HI`) in `invoice-en`.
- **Unchanged in every condition:** critical recall 25.0%, escalation recall 0%, and ambiguous messages routed to review 0 of 4.
- **Safety:**
  - 355 message runs (71 messages, 5 scenarios) with the database read-only.
  - 0 table changes detected and 0 read-only rejections.
  - The target was fresh before migrations and the read-only setting was reset afterwards.
  - The evaluator runs only in a fresh database provisioned and removed by the certified runner (`scripts/certify_partitioned.py`); it creates and drops no databases itself.

## Hypotheses (not verified)

1. **The booking-confirmation shortcut ignores load context.** The scoring classifier (`classify_customer_request`) returns New Booking without consulting a matched load. When no later triage rule fires, triage falls back to it.
   - Supported by: the 8 controlled-condition errors (instrumented in the P2 analysis of `inbox_synthetic_v1`) and the 4 correctly linked messages still called New Booking.
   - Not verified: the triage path of each database-condition message.
2. **Identifier assignment, not missing loads, blocks most container-only matches.** The parser's copying of container numbers into `Reference Number` and `Booking Number`, combined with the matcher's rule that every extracted identifier must equal the load, would explain the 13 `conflicting_identifiers` results.
   - Supported by: the extracted identifiers of those messages, and the `unique_no_reference` sensitivity result.
   - Not verified: how production loads' `reference_number` is actually populated.
3. **The fallback cases are mostly Spanish.** Triage keyword rules may lack the Spanish wording of these messages. This is unchanged from the P2 analysis and still unverified message by message.
4. **Customer authority cannot help these messages yet.** Without explicit customer labels or a dispatcher confirmation, no load can be authorized. The 5 text-derived customer candidates suggest the parser's customer extraction accepts body text.

## Recommended classifier improvements (for owner decision; none made here)

Each change needs its own task, a new dataset version for measurement, and re-certification where it touches the EI-1A certified matcher or customer authority.

1. **Make the booking-confirmation decision load-aware.** Do not return New Booking from the scoring classifier when an exact load match exists. Addresses hypothesis 1, and the 4 correctly linked messages are its test cases.
2. **Stop deriving `Reference Number` and `Booking Number` from container numbers** in the email parser, or have the matcher ignore identifiers that only repeat another field. Re-certify the matcher afterwards. Addresses hypothesis 2.
3. **Add Spanish and mixed wording to the triage rules** for updates, cancellations, documents, status and missing information. Measure by language.
4. **Tighten customer-label extraction** so body text is never selected as a customer.
5. **Remaining gaps in every condition:** the five intents with no pipeline equivalent, escalation signals, critical detection beyond keywords, and routing ambiguous messages to review.
6. **Make ownership visible to the dispatcher.** Show a load's owner before customer confirmation when a review link points to another customer's load. This is a usability change; no mutation risk was observed.

## Limits

- Synthetic messages and seed context, written by one implementer session; independent spot-check pending.
- Seeded loads follow the email-created load profile (reference number equals the booking number). Production load data may differ, which the `unique_no_reference` scenario illustrates.
- Attachments, outbound messages, conversations and earlier messages in a thread were not part of the evaluation.
