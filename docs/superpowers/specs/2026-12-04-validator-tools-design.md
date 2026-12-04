# User validation tools

Expose `validate_user_details(user_id)` to the reservation agent. Read the saved
account and saved payment record, rather than treating model-provided facts or a
synthetic provider payment reference as registration. Require name, email and a
saved payment method. Phone and address remain provider-specific requirements.
Return a small structured result: user ID, status, validity, required/missing
fields, reason code and profile path. Never return payment identifiers or secrets.

Validate automatically when a signed-in user creates a watch. Keep the watch and
queue an ordinary outbox email directing them to complete their profile if details
are missing and an email recipient exists. Without email, persist the validation
result so the caller can display it; never invent a destination.

Expose the owner ID from persisted watch state as `user_id` in agent context.
Before handling a reservation reply, the agent calls the validator with that ID.
Only the watch owner is accessible. An incomplete result means email the user via
`contact_user`, name the missing fields and point to `/profile`, then stop. Never
collect card information over email. A valid result permits the normal provider
lookup and consent workflow; validation itself does not authorize booking.

Application booking guards independently recheck current account completeness
before a new submission. Missing or removed payment records therefore stop a
booking even if the model skips validation or a profile changes during an episode.
Confirmed or uncertain attempts retain their existing status. Legacy unowned
local fixtures retain their current workflow, since they have no registered user.

Tests cover complete/incomplete/unknown users, blank fields, saved-payment privacy,
ownership, automatic watch checks and queued notices, episode call order, bypass
attempts, payment removal, recovery after profile completion, duplicate events and
the actual model-adapter tool/prompt contract. No live email or payment calls.
