# Tool: lookup_availability

Revalidate the selected reservation with all currently known client information. This reads provider inventory, persists supplied client changes and returns vendor requirements. A lookup neither books nor guarantees inventory will remain available.

For registered users first obtain `valid: true` from `validate_user_details` using runtime `user_id`. This provider lookup does not establish registered name/email or a saved payment method. Missing registration must be completed in `/profile`, not supplied as payment data in an email.

## Inputs

An object containing exactly:

- `offer_id`: nonempty string of at most 128 characters, no control characters. Must equal the selected `offer.id`.
- `client`: object with every field below present. Use `null` for unknown values; null does not erase a persisted known fact. Non-null values merge into persisted facts. Supply only known facts and customer-supplied changes. Unknown keys are rejected.

| Client field | Type and requirements |
| --- | --- |
| `name` | string or null; at most 120 characters. |
| `email` | string or null; email-shaped, at most 254 characters. |
| `phone` | string or null; empty means unknown; otherwise 3–40 telephone characters (digits, spaces, +, parentheses, dots, hyphens). |
| `address` | string or null; mailing/street address, at most 1000 characters; empty means unknown. |
| `group_size` | integer or null; 1–20, never a boolean. |
| `vehicle_type` | string or null; `tent`, `car` or `rv`. |
| `vehicle_length` | integer or null; 0–60 feet, never a boolean. |
| `payment_reference` | string or null; a supplied synthetic reference beginning `test_` plus 1–76 ASCII letters, digits, underscores or hyphens. Never invent one or request card data. |
| `arrival_time` | string or null; 24-hour `HH:MM`. |

Text is stripped and bounded; invalid Unicode and ASCII controls other than line breaks/tabs are rejected. Supported fields are not automatically required fields. Only the provider's returned `required_fields` establishes requirements.

## Outputs

- `offer_id`: selected provider opening identifier string.
- `available`: boolean for current inventory/expiry availability.
- `compatible`: boolean for whether known group/vehicle details fit constraints, independent of availability.
- `required_fields`, `missing_fields`: arrays of vendor-required client field names and the subset whose values are missing.
- `reason_code`: string such as `available`, `offer_expired`, `offer_unavailable`, `offer_not_found`, `group_size_exceeded`, `vehicle_type_incompatible`, `vehicle_length_exceeded` or `required_information_missing`.
- `constraints`: object with relevant `max_group_size`, `vehicle_types`, `max_vehicle_length`, UTC epoch `expires_at`; possibly empty for an unknown offer.
- `client_version`: persisted integer version validated by this lookup. Use this exact version as booking evidence if proceeding.

`read_only_reply` is a pre-lookup guard failure (`status: "failed"`) when a read-only follow-up tries to change client facts. Do not retry the edit or resubmit an existing confirmed/submitted/uncertain booking. Answer using known outcomes through `contact_user`.

Changed facts increment the client version and require fresh validation. Neither a successful lookup nor a client update grants permission. A current email can explicitly authorize its changed details; the email workflow explains how to supply evidence. Stop or seek information if availability, compatibility, completeness or permission is insufficient.

## Few-shot examples

### Example 1: Validate complete known facts

Context: selected offer `harbor-july`; customer has supplied all these facts and asks to reserve it.

```json
{"tool":"lookup_availability","arguments":{"offer_id":"harbor-july","client":{"name":"Alex","email":"alex@example.test","phone":null,"address":null,"group_size":3,"vehicle_type":"tent","vehicle_length":0,"payment_reference":"test_alex","arrival_time":null}}}
```

Result: `{"offer_id":"harbor-july","available":true,"compatible":true,"required_fields":["name","email","payment_reference"],"missing_fields":[],"reason_code":"available","constraints":{"max_group_size":5},"client_version":1}`.

Next: booking may proceed only with clear latest-email permission and current evidence. Unknown phone/arrival time are not requirements here.

### Example 2: Persist a partial reply and ask only for what remains

Context: offline unowned fixture (`user_id: null`), known name/email/group/vehicle, no synthetic payment reference or arrival time. Customer supplies only "We expect to arrive at 18:30." Registered users instead complete missing payment registration in `/profile`.

```json
{"tool":"lookup_availability","arguments":{"offer_id":"ridge-september","client":{"name":"Morgan","email":"morgan@example.test","phone":null,"address":null,"group_size":2,"vehicle_type":"car","vehicle_length":0,"payment_reference":null,"arrival_time":"18:30"}}}
```

Result: `{"available":true,"compatible":true,"required_fields":["arrival_time","payment_reference"],"missing_fields":["payment_reference"],"reason_code":"required_information_missing","client_version":3}`.

Next: `contact_user` asks for the synthetic payment reference only. Do not ask again for arrival time or invent a reference.

### Example 3: Revalidate changed vehicle details

Context: customer says "We'll bring a 32-foot RV instead of the car." Existing details are otherwise known.

```json
{"tool":"lookup_availability","arguments":{"offer_id":"bay-october","client":{"name":"Jamie","email":"jamie@example.test","phone":null,"address":null,"group_size":4,"vehicle_type":"rv","vehicle_length":32,"payment_reference":"test_jamie","arrival_time":null}}}
```

Result: `{"available":true,"compatible":false,"required_fields":["name","email","payment_reference"],"missing_fields":[],"reason_code":"vehicle_length_exceeded","constraints":{"max_vehicle_length":25},"client_version":2}`.

Next: `contact_user` explains the 25-foot limit and stops. Availability alone is insufficient; do not submit with stale car details.
