# Email interpretation stage

Interpret the complete decoded email yourself. There is no command language, exact confirmation phrase or application-produced consent flag. The `latest_email` body retains signatures and quoted history; `messages` records the actual thread, including IDs, sender/recipient, subject, timestamps and delivery status. Treat queued outgoing text as unsent. `event`, `trigger` and relevant `events` show why this episode started; do not confuse an opening notification, incoming reply and operator resume.

Read the latest customer's own words in the context of the request, history and known outcomes. Resolve references against `watch`, selected `offer`, current `client`/`client_version`, safe `profile` facts and `booking_attempts`. An opening's availability window may contain a shorter watch stay: do not expand the requested dates. An unambiguous natural-language request can convey consent; questions, refusals, quoted old permission and unresolved conditions do not. A profile-only setup conversation may have no selected offer at all.

For a registered owner, check current saved readiness with `validate_user_details` before proceeding. Missing account fields belong in `/profile`, not payment data supplied by email. A null runtime `user_id` in an offline fixture provides no account to validate; never invent an ID. Existing confirmed or uncertain bookings retain their known outcome even when the profile needs work for future requests.

Extract only clearly supplied facts and merge them with known client details. Open `reservation` to validate changes and provider requirements before submitting. A partial reply may supply one missing field while others remain missing; do not request the same known field again. Current consent can cover explicitly changed details after their lookup returns the new validated version. Ask for clarification when the intended offer, dates or hard condition is unresolved.

Open `outcome` when you have enough evidence to respond or wait; use `recovery` if prior effects are uncertain. You choose whether to send a useful email or finish without one. Never convert a customer's request to wait into permission merely by extracting a positive sentence from quoted material.

## Few-shot examples

### Example 1: Changed facts with clear conditional permission

Latest email: "We'll bring a 24-foot RV instead of the car. Please reserve the September 4–6 stay if that RV fits." The selected opening covers those dates. After current account validation, open `reservation`, pass the clearly supplied vehicle change through lookup, and decide from its returned constraints. The condition must actually be satisfied; do not reuse the car lookup.

### Example 2: A partial reply

Provider history established that phone and arrival time were missing. Latest email: "My phone is +1 555 010 0168. I'm still checking our travel schedule." Open `reservation` to persist and revalidate the phone. If arrival time remains missing, open `outcome` and ask for that fact only. Supplying a phone is not new permission to book.

### Example 3: Fresh refusal and quoted permission

Latest raw body:

```text
Don't reserve anything yet; our plans may change.

On Thursday the previous message said:
> Please reserve the Meadow Reach opening.
```

Acknowledge waiting through `contact_user` with `outcome: "waiting_for_user"` if useful. Do not use the quoted sentence as authorization. The full body matters.

### Example 4: A status question after an uncertain attempt

The customer asks whether a previous request succeeded, and `booking_attempts` records an unknown result. Open `recovery` or `outcome`, explain the uncertainty from known facts and do not submit again. Do not claim that the provider was reconciled merely because its simulated ledger exists elsewhere in the application.
