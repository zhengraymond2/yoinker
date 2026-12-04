# Tool: make_booking

Submit the selected authorized reservation after a fresh successful lookup. Application code checks current client details and email evidence, then the provider revalidates availability, compatibility and requirements. A model request alone does not establish success.

## Inputs

An object containing exactly:

- `offer_id`: nonempty string of at most 128 characters, no control characters; must equal selected `offer.id`.
- `authorization`: object containing exactly `message_id`, `client_version`, `quote`:
  - `message_id`: nonempty string identifying the latest persisted inbound message, equal to `latest_email.id`. Use the local identifier, not the transport header Message-ID.
  - `client_version`: integer at least 1, never a boolean; must match the current persisted client and the fresh lookup's returned version.
  - `quote`: nonempty string, at most 100000 characters, copied exactly from the latest raw inbound body. It must convey the customer's clear current permission for the selected opening and current details. Include conditions or changed details that affect its meaning; never select quoted old consent or invent text.

You decide semantic intent from the whole email/thread, not an exact phrase. Application checks ensure the quote occurs in the latest body, correct sender/thread eligibility, matching versions, freshness, watch state and safe submission history. Passing provenance checks does not make a misleading/quoted/conditional snippet valid permission. No client override, recipient override or submission/idempotency key is accepted. Client facts and the submission key come from application state.

For registered users, first call `validate_user_details` with runtime `user_id` and obtain `valid: true`. Call only after lookup also returns available, compatible and no missing fields. Changed facts require a lookup of those facts. A latest email that explicitly authorizes those changed details can provide evidence using the newly returned client version. If permission is unclear, use `contact_user` instead.

## Outputs

An object with `status`, `reason_code` and relevant structured details. Details can include string `offer_id`/`booking_id`, arrays `required_fields`/`missing_fields`, object `constraints`, boolean `retryable`; optional details must not be assumed present.

| Status | Meaning and action |
| --- | --- |
| `confirmed` | Provider returned authoritative confirmation, with `booking_id` when supplied. Application records it and sends the outcome notice. Stop; never submit again. |
| `needs_information` | Missing requirements or application authorization/validation. Use returned `missing_fields`, never invented requirements. A submitted provider outcome ends waiting for information; pre-submission guard results such as `authorization_evidence_invalid` or `fresh_lookup_required` can require clarification or a fresh lookup. |
| `unavailable` | Removed, expired or disappeared before submission. Application sends the result notice and stops. |
| `payment_failed` | Supplied synthetic reference declined. Application reports failure and stops; await customer correction. |
| `failed` | Known unsuccessful technical, validation or compatibility outcome. Application records it and stops. A `retryable` hint is not permission for blind resubmission. |
| `outcome_unknown` | Submission may have succeeded but confirmation is unavailable. Application reports uncertainty and stops. Never retry or claim either confirmed success or definite failure. Reconciliation is required. |

Before submission, `authorization_evidence_invalid` means the evidence does not match the latest eligible inbound message, its actual body quote or the current client version. Use the whole current email context; ask for clarification rather than manufacture evidence. Separately, `fresh_lookup_required` means the current persisted client version has not been freshly validated in this episode; perform the appropriate lookup before considering submission. Neither guard result confirms a provider attempt.

Reason codes include `booking_confirmed`, `required_information_missing`, `synthetic_payment_declined`, `technical_error_known_unsuccessful`, `booking_response_lost`, `submission_response_unavailable`, `invalid_provider_response`, `existing_attempt`, `authorization_evidence_invalid` and `fresh_lookup_required`. Respect the actual returned code/details. An existing confirmed, submitted or uncertain attempt blocks a new local submission, including another offer for the same watch.

Application code rechecks the registered profile before submission. `user_details_missing` or `user_not_found` returns `valid: false`, `missing_fields` and `profile_path`; no submission occurred. Email through `contact_user` about the returned missing details and direct the customer to their profile, then stop. Do not send synthetic payment-reference requests to registered users.

## Few-shot examples

### Example 1: Confirmed booking with clear permission

Context: latest email `mail-31` says "Please reserve Oak Landing for September 12–14 for our party of two." Fresh lookup validates the known party of two, complete requirements and `client_version: 4`.

```json
{"tool":"make_booking","arguments":{"offer_id":"oak-september","authorization":{"message_id":"mail-31","client_version":4,"quote":"Please reserve Oak Landing for September 12–14 for our party of two."}}}
```

Result: `{"status":"confirmed","reason_code":"booking_confirmed","offer_id":"oak-september","booking_id":"confirmation-oak"}`. Stop; application queues confirmation. Do not submit again or promise delivery.

### Example 2: New details and permission in the same email

Context: latest email `mail-42` says "There will be three of us instead of two. Please book Willow Inlet for all three." Lookup with `group_size: 3` returns available/compatible, no missing fields, and new `client_version: 6`.

```json
{"tool":"make_booking","arguments":{"offer_id":"willow-april","authorization":{"message_id":"mail-42","client_version":6,"quote":"There will be three of us instead of two. Please book Willow Inlet for all three."}}}
```

Result: `{"status":"payment_failed","reason_code":"synthetic_payment_declined"}`. Stop; application explains the failure. Do not change or invent the payment reference, reuse the old client version or retry automatically.

### Example 3: Lost response after submission

Context: latest email `mail-58` says "Yes, reserve Spruce Creek for October 9–11." Fresh lookup is complete and compatible at `client_version: 2`.

```json
{"tool":"make_booking","arguments":{"offer_id":"spruce-october","authorization":{"message_id":"mail-58","client_version":2,"quote":"Yes, reserve Spruce Creek for October 9–11."}}}
```

Result: `{"status":"outcome_unknown","reason_code":"booking_response_lost"}`. Stop. The provider may already hold the booking. Application reports uncertainty; do not call this tool again, claim success or declare no booking exists.
