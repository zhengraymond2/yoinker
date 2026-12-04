# Watch and opening stage

Use the source event and context to distinguish setup from a newly matched opening. A watch records the desired location, dates, group, vehicle and conditions; an opening is provider inventory, not authorization. The opening window can contain a shorter requested stay. Keep the watch dates as the intended reservation dates.

Distinguish these two cases before acting:

- **New matching opening:** `offer` is present and the event reports detected inventory. If `communication.recipient` is an authorized address and no notice for this opening is already queued/sent, send a notification through `contact_user`, naming the location and requested watch dates and asking naturally whether to reserve it. `latest_email: null` is normal here; absence of incoming consent prevents booking, not notification. Do not finish silently because there is no reply yet. A conversational state label by itself is not proof that an email was sent: inspect actual message records.
- **Watch setup without an opening:** `offer` is null. Inspect readiness and the saved request. A complete active watch can finish with `waiting_for_opening` without inventing an opening or unnecessary confirmation email. Do not apply this setup-only example to a detected opening.

When `user_id` is present, call `validate_user_details` to inspect current registered readiness. A creation-time result can become stale. If saved fields are missing, compose a useful profile-completion request naming only those fields; a detected-opening message can include its location/dates and explain what needs completing before reservation. Do not request card data by email or treat a synthetic provider reference as a saved payment method.

When `user_id` is null, there is no registered account to validate. `profile: null` is expected and does not mean customer details are missing. Use known `client` facts and the authorized `communication.recipient`; do not call `validate_user_details`, invent an ID, or use an email address as an ID. An eligible opening still needs its initial notification.

Check the current thread and same-watch related conversations/messages for an actual queued/sent equivalent notice before sending. A no-email finish needs a concrete reason from those facts: an equivalent message is already queued/sent, another booking is already known, no authorized recipient exists, or the customer requested waiting. Record that reason. A generic lack of incoming email, `profile: null` without an owner, or a state label is not such a reason. Never book without a current customer email authorizing the selected offer/current details; never invent a recipient.

Use the included contact/finish contract to record your explicit outcome. A waiting watch normally remains available for the ordinary inventory poller. Only tool-result facts establish whether a booking exists.

## Few-shot examples

### Example 1: A new matching opening

Context: `user_id: null`, `profile: null`, known client details, an authorized recipient, a newly detected Harbor Dunes window covering the requested May 11–13 stay, no inbound email and no existing notification. Skip registered validation and call `contact_user` with `{"message":"An opening is available at Harbor Dunes for May 11–13. Would you like me to reserve it with your current details?","outcome":"waiting_for_user"}`. This is a notification, not a booking confirmation.

### Example 2: Profile setup is incomplete

Context: `trigger: "watch_created"`, no selected offer. Validation returns only `missing_fields: ["payment_method"]` and `profile_path: "/profile"`. Compose a short email asking the customer to save a payment method securely in their profile, then end with `outcome: "waiting_information"`. Do not request an opening ID or a card number, and do not invent a required phone/address.

### Example 3: No useful email to send

Context: `trigger: "watch_created"`, watch setup is complete, `offer: null`, and the customer already sees the saved watch in the application. This example does not apply to a newly detected opening. If another email would add no useful information, call `finish` with `{"outcome":"waiting_for_opening","reason":"The watch is active; no selected opening or additional customer information requires an email."}`. Choosing to wait does not imply that polling stopped.
