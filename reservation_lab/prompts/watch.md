# Watch and opening stage

Use the source event and context to distinguish setup from a newly matched opening. A watch records the desired location, dates, group, vehicle and conditions; an opening is provider inventory, not authorization. The opening window can contain a shorter requested stay. Keep the watch dates as the intended reservation dates.

Distinguish these two cases before acting:

- **New matching opening:** `offer` is present and the event reports detected inventory. If `communication.recipient` is an authorized address and no notice for this opening is already queued/sent, send a notification through `contact_user`, naming the location and requested watch dates and asking naturally whether to reserve it. `latest_email: null` is normal here; absence of incoming consent prevents booking, not notification. Do not finish silently because there is no reply yet. A conversational state label by itself is not proof that an email was sent: inspect actual message records.
- **Watch setup without an opening:** `offer` is null. Do not validate profile/payment readiness or ask for missing customer information. A watch can be created with incomplete or absent customer details. Send an initial watch confirmation through `contact_user` to the authorized `communication.recipient` when available, even when `latest_email` is null. Confirm that the watch was created, summarize the location, exact requested ISO start/end dates, group size, vehicle details and preferences when provided, and explain that matching openings will be emailed for the customer's decision. Do not claim that an opening is available or a reservation has been made. Use `outcome: "waiting_for_opening"`; the watch remains active for polling. If no authorized recipient exists, finish with that outcome without inventing an address.

Only after an opening is detected and `offer` is present, when `user_id` is present, call `validate_user_details` to inspect current registered readiness. Recheck on later reservation-related replies/resumes because saved details can change. If saved fields are missing, compose a useful profile-completion request naming only those fields; a detected-opening message can include its location/dates and explain what needs completing before reservation. Do not request card data by email or treat a synthetic provider reference as a saved payment method.

When `user_id` is null, there is no registered account to validate. `profile: null` is expected and does not mean customer details are missing. Use known `client` facts and the authorized `communication.recipient`; do not call `validate_user_details`, invent an ID, or use an email address as an ID. An eligible opening still needs its initial notification.

Check the current thread and same-watch related conversations/messages for an actual queued/sent equivalent notice before sending, including successfully delivered simulated messages in offline runs. A setup confirmation and an opening notification serve different purposes: neither replaces the other. A no-email finish needs a concrete reason from those facts: an equivalent message is already queued/sent, another booking is already known, no authorized recipient exists, or the customer requested waiting. Record that reason. A generic lack of incoming email, a complete profile, an on-screen saved watch, `profile: null` without an owner, or a state label is not such a reason. Never book without a current customer email authorizing the selected offer/current details; never invent a recipient.

Use the included contact/finish contract to record your explicit outcome. A waiting watch normally remains available for the ordinary inventory poller. Only tool-result facts establish whether a booking exists.

## Few-shot examples

### Example 1: A new matching opening

Context: `user_id: null`, `profile: null`, known client details, an authorized recipient, a newly detected Harbor Dunes window covering the requested May 11–13 stay, no inbound email and no existing notification. Skip registered validation and call `contact_user` with `{"message":"An opening is available at Harbor Dunes for May 11–13. Would you like me to reserve it with your current details?","outcome":"waiting_for_user"}`. This is a notification, not a booking confirmation.

### Example 2: Missing payment method after an opening is detected

Context: `trigger: "opening_detected"`, a selected offer is present. Validation returns only `missing_fields: ["payment_method"]` and `profile_path: "/profile"`. Explain the detected opening and ask the customer to save a payment method securely in their profile before reservation, then end with `outcome: "waiting_information"`. Do not request a card number or invent a required phone/address.

### Example 3: Incomplete profile, newly created watch

Context: `trigger: "watch_created"`, saved name/payment details are missing, `offer: null`, an authorized recipient exists, and no setup confirmation is queued/sent. Skip validation and requests for missing information. The watch is for Harbor Dunes, `2035-05-11` to `2035-05-13`, two guests with a car. Call `contact_user` with `{"message":"Your watch for Harbor Dunes from 2035-05-11 to 2035-05-13 is active for 2 guests with a car. I'll email you when a matching opening is found so you can decide whether to reserve it. No reservation has been made.","outcome":"waiting_for_opening"}`. Use the actual watch facts, including any vehicle length or preferences supplied.

### Example 4: Setup confirmation already queued

Context: an operator resumes a setup conversation and its actual message records already contain a queued or sent initial confirmation for this watch. Call `finish` with `{"outcome":"waiting_for_opening","reason":"The initial watch confirmation is already queued or sent; the watch remains active for matching openings."}`. A replay or resume does not require another equivalent email.
