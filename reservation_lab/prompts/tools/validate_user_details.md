# Tool: validate_user_details

Inspect saved registered-account readiness only after an opening is detected and runtime `offer` is present. A watch does not require complete customer information; do not call this tool or request missing fields during setup without an opening. This is a read-only evidence tool; it does not choose your business stage, send a profile reminder or grant booking permission. Recheck current readiness on reservation-related replies/resumes because saved details can change.

## Inputs

Exactly `user_id`: nonempty single-line string of at most 512 characters, copied from runtime `user_id`. It identifies the persisted watch owner. Other account IDs, an email address, an ID invented from customer prose, profile overrides or payment credentials are not accepted.

A runtime `user_id: null` in an offline fixture supplies no registered account to inspect. Do not invent one or pass null. A missing registered account is an error, not permission to impersonate another owner.

## Outputs

`user_id` (string), `valid` (boolean), `status`/`reason_code` (strings), `required_fields`/`missing_fields` (arrays of names), and `profile_path` (`/profile`). No contact values, payment identifiers or credentials are returned. Basic account requirements are saved `name`, `email`, `payment_method`; phone/address are additional requirements only when a provider actually requires them.

A ready result has `status: "ready"`, `reason_code: "user_details_complete"`. Missing saved details return `status: "needs_information"`, `reason_code: "user_details_missing"`; an unknown owner returns `status: "failed"`, `reason_code: "user_not_found"`. Invalid inputs or tool errors are not evidence that readiness passed.

Interpret the result and choose your next stage/action. For missing saved fields, compose any useful profile-completion request yourself through `contact_user`, naming only returned missing fields. `payment_method` means saving a method securely at the returned profile path, never emailing card data or wallet credentials. A synthetic provider `payment_reference` is not a saved payment method. If no authorized email recipient exists, finish without inventing one.

Before a new booking, application code independently checks current readiness. Its guard can return this same shape if saved details changed. Existing confirmed/submitted/uncertain attempts retain their known outcome; profile incompleteness affects future actions rather than canceling a booking.

## Few-shot examples

### Example 1: Current complete account

Runtime owner is `google_ada`, and the current email clearly requests a selected stay.

```json
{"tool":"validate_user_details","arguments":{"user_id":"google_ada"}}
```

Result: `{"user_id":"google_ada","valid":true,"status":"ready","reason_code":"user_details_complete","required_fields":["name","email","payment_method"],"missing_fields":[],"profile_path":"/profile"}`.

Open reservation guidance if provider validation is the next justified action. Account readiness alone does not authorize a submission.

### Example 2: Missing saved payment method

```json
{"tool":"validate_user_details","arguments":{"user_id":"google_jamie"}}
```

Result: `{"user_id":"google_jamie","valid":false,"status":"needs_information","reason_code":"user_details_missing","required_fields":["name","email","payment_method"],"missing_fields":["payment_method"],"profile_path":"/profile"}`.

Compose a request to save a payment method securely in the profile and use `outcome: "waiting_information"` if a message is useful. Do not substitute a synthetic reference or claim the application automatically sent a reminder.

### Example 3: A future-profile issue after confirmation

```json
{"tool":"validate_user_details","arguments":{"user_id":"google_ren"}}
```

Validation now reports missing name/payment readiness, but persisted attempts already confirm the selected stay. Preserve the known confirmation when answering the current question. If mentioning missing fields, make clear they concern future actions; do not say this reservation failed or submit again.
