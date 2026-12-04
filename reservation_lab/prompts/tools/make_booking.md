# Tool: make_booking

Request one submission for the selected authorized stay after a fresh successful lookup. Application code validates current evidence and durable constraints; the provider then revalidates inventory/compatibility/requirements. The result returns to the model for interpretation. No customer email or business-stage decision is generated from a status code.

## Inputs

Exactly:

- `offer_id`: nonempty string of at most 128 characters, no controls; must equal selected `offer.id`.
- `authorization`: object containing exactly:
  - `message_id`: nonempty local identifier of the latest persisted inbound message, equal to `latest_email.id`; not a transport header Message-ID.
  - `client_version`: integer at least 1, never boolean; must match persisted facts and the fresh lookup's version.
  - `quote`: nonempty exact substring of the latest raw inbound body, at most 100000 characters, conveying clear current permission for the selected stay/current details. Include relevant changed facts or conditions; never select quoted old consent, omit a negation/condition or invent text.

You interpret intent from the whole context. Application checks verify provenance, freshness, current versions, registered readiness, watch state and prior attempts; they do not establish semantic consent for you. No client, recipient or idempotency-key override is accepted. A current email can authorize changed facts after those facts are revalidated. A newly detected opening with no inbound email cannot supply authorization.

Call only when lookup is available/compatible with no missing requirements, hard conditions are met and permission is clear. Existing confirmed, submitted or uncertain attempts block another local submission, including another offer of the same watch.

## Outputs

An object with `status`, `reason_code` and relevant structured details. Details can include string `offer_id`/`booking_id`, arrays `required_fields`/`missing_fields`, object `constraints`, boolean `retryable`; optional fields must not be assumed present. Inspect the actual result, then choose your next action, often opening outcome guidance and authoring a message.

| `status` | Evidence to interpret |
| --- | --- |
| `confirmed` | Authoritative provider confirmation, with `booking_id` when supplied. Do not submit again. You compose any confirmation email and explicitly finish. |
| `needs_information` | Required information, readiness or validation is missing. Use actual returned fields/details. `authorization_evidence_invalid` requires valid latest-email evidence or clarification; `fresh_lookup_required` requires fresh current validation. Neither warrants invented facts. |
| `unavailable` | Removed, expired or disappeared inventory; no successful confirmation is established by this result. Explain observed facts or finish without another email. |
| `payment_failed` | Supplied payment reference was rejected; this attempt is not confirmed. Decide an appropriate supported follow-up without requesting card data by email. |
| `failed` | Known unsuccessful technical, compatibility or validation outcome. `retryable` is not permission to blindly repeat a submission. |
| `outcome_unknown` | Submission may have succeeded but confirmation is unavailable. Preserve uncertainty and do not repeat or claim definite success/failure. No exposed tool performs external reconciliation. |

Reason codes include `booking_confirmed`, `required_information_missing`, `synthetic_payment_declined`, `technical_error_known_unsuccessful`, `booking_response_lost`, `submission_response_unavailable`, `invalid_provider_response`, `existing_attempt`, `authorization_evidence_invalid` and `fresh_lookup_required`. A readiness guard can instead return `user_details_missing` with saved-profile requirements. Use the actual details. For `existing_attempt`, compare its `offer_id` with the selected offer; do not attribute a different reservation's result to this opening.

## Few-shot examples

### Example 1: Known confirmation returns to the model

Latest email `mail-31`: "Please reserve Oak Landing for September 12–14 for our party of two." Fresh lookup validates complete details at version 4.

```json
{"tool":"make_booking","arguments":{"offer_id":"oak-september","authorization":{"message_id":"mail-31","client_version":4,"quote":"Please reserve Oak Landing for September 12–14 for our party of two."}}}
```

Result: `{"status":"confirmed","reason_code":"booking_confirmed","offer_id":"oak-september","booking_id":"confirmation-oak"}`. Open outcome guidance if needed, then choose a confirmation message with `contact_user`/`outcome: "confirmed"`, or finish if an equivalent response is already recorded. Application code does not supply the wording.

### Example 2: Changed details and payment failure

Latest email `mail-42`: "There will be three of us instead of two. Please book Willow Inlet for all three." A new compatible/complete lookup returns version 6.

```json
{"tool":"make_booking","arguments":{"offer_id":"willow-april","authorization":{"message_id":"mail-42","client_version":6,"quote":"There will be three of us instead of two. Please book Willow Inlet for all three."}}}
```

Result: `{"status":"payment_failed","reason_code":"synthetic_payment_declined"}`. Interpret this result, choose a supported explanation and terminal outcome yourself. Do not invent a replacement reference or retry automatically.

### Example 3: Lost response after submission

Latest email `mail-58` says "Yes, reserve Spruce Creek for October 9–11." Current lookup validates version 2.

```json
{"tool":"make_booking","arguments":{"offer_id":"spruce-october","authorization":{"message_id":"mail-58","client_version":2,"quote":"Yes, reserve Spruce Creek for October 9–11."}}}
```

Result: `{"status":"outcome_unknown","reason_code":"booking_response_lost"}`. Open outcome/recovery guidance as useful. You decide whether to explain uncertainty or finish without a duplicate email, but never call this tool again to discover whether the first request succeeded.
