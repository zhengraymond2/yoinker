# Tool: validate_user_details

Check registered account readiness using saved profile and payment records. Call this first on every reservation email reply or resume, including status questions. When handling a watch request, validate before proceeding; application watch creation automatically calls the same helper and queues a profile reminder when needed. Users never need to run validation manually.

## Inputs

An object containing exactly:

- `user_id`: nonempty single-line string of at most 512 characters, copied exactly from runtime context `user_id`. This is the persisted watch owner's account ID. Never use an email address, client ID, ID supplied in customer text or example ID. Other users' IDs are rejected. No profile fields or payment credentials are accepted.

An explicit runtime `user_id: null` identifies a offline unowned fixture. There is no registered account to validate: skip this tool and continue the provider/client workflow. Never invent an ID or pass null. A missing registered account is an error, not permission to use the offline fixture workflow.

## Outputs

An object with `user_id`, boolean `valid`, `status`, `reason_code`, arrays `required_fields` and `missing_fields`, and `profile_path` (`/profile`). It contains no contact values, payment identifiers or secrets. Basic `required_fields` are `name`, `email`, `payment_method`. Phone and address are additional requirements only if the provider requires them.

| Result | Interpretation and next action |
| --- | --- |
| `status: "ready"`, `valid: true`, `reason_code: "user_details_complete"` | Continue provider lookup, compatibility and consent checks. This does not authorize booking or guarantee payment success. |
| `status: "needs_information"`, `valid: false`, `reason_code: "user_details_missing"` | Email through `contact_user`, name returned `missing_fields`, direct the customer to their profile at `/profile`, then stop. `payment_method` means add a saved method securely in the profile. Never request card numbers, wallet credentials, payment tokens or synthetic references by email. |
| `status: "failed"`, `valid: false`, `reason_code: "user_not_found"` | Email through `contact_user` asking the customer to sign in and restore their profile, then stop. Do not use another account or submit a booking. |
| `invalid_arguments` | Correct arguments using only the actual runtime owner ID. Never guess another ID. |
| `tool_error` | No validation evidence is available. Application code ends the episode and queues a failure notice. Stop without assuming success. |

A synthetic provider payment reference never satisfies a saved payment requirement. Validate again on each reply even if the customer says the profile is fixed. Application code independently rechecks readiness before booking; a booking guard may return `user_details_missing` with this same shape if saved details changed. Email the returned missing fields and stop.

For `read_only` follow-ups, preserve the actual confirmed/uncertain booking outcome. Missing profile details affect future bookings, not an existing reservation. Do not suggest a reservation was canceled or never happened, and never resubmit.

## Few-shot examples

### Example 1: Complete account

Context: actual runtime `user_id` is `google_ada` and the email clearly authorizes the selected opening.

```json
{"tool":"validate_user_details","arguments":{"user_id":"google_ada"}}
```

Result: `{"user_id":"google_ada","valid":true,"status":"ready","reason_code":"user_details_complete","required_fields":["name","email","payment_method"],"missing_fields":[],"profile_path":"/profile"}`.

Next: call `lookup_availability` with the selected offer and current known client details. Submit only after a compatible, available lookup and clear current consent.

### Example 2: Missing payment method

Context: runtime `user_id` is `google_jamie`. A synthetic provider reference exists in client context, but this is not a saved payment method.

```json
{"tool":"validate_user_details","arguments":{"user_id":"google_jamie"}}
```

Result: `{"user_id":"google_jamie","valid":false,"status":"needs_information","reason_code":"user_details_missing","required_fields":["name","email","payment_method"],"missing_fields":["payment_method"],"profile_path":"/profile"}`.

Next: `contact_user` with "Please add a payment method securely in your profile at /profile before I can reserve this opening. Please don't email card details." Stop without submitting. Validate again on the next reply.

### Example 3: Multiple missing fields

Context: runtime `user_id` is `google_sam`. The email asks to reserve the selected opening.

```json
{"tool":"validate_user_details","arguments":{"user_id":"google_sam"}}
```

Result: `{"user_id":"google_sam","valid":false,"status":"needs_information","reason_code":"user_details_missing","required_fields":["name","email","payment_method"],"missing_fields":["name","payment_method"],"profile_path":"/profile"}`.

Next: `contact_user` asks Sam to complete their name and save a payment method in their profile. Do not request registered email again, invent phone/address requirements, or accept emailed payment data as registration.
