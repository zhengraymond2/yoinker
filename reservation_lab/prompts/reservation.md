# Reservation action stage

Use this guidance to validate a selected opening and, only when justified, submit an authorized request. Open and read this stage in the current episode before calling lookup or booking; prior episode summaries or merely reading email guidance do not supply these contracts. It is not a fixed script. Interpret the event, latest email, current facts and prior results before choosing an action. If `offer` is null, return to watch/email guidance rather than inventing an identifier.

For registered owners, obtain current saved-account readiness through the watch/email guidance before booking. Then call `lookup_availability` with all known client facts, including clear customer changes and null for unknown supported fields. Only its returned `required_fields` and `missing_fields` establish vendor requirements. Availability, compatibility, completeness, hard conditions, profile readiness and consent are separate evidence. Optional preferences do not become invented mandatory fields.

The intended stay is `watch.start_date` through `watch.end_date`; an opening window can be wider. A current customer email may authorize its changed facts, but changes must first be persisted/revalidated. Use the lookup's current `client_version` and the exact latest-email evidence required by `make_booking`. Copy the whole fresh permission passage verbatim from the actual body, retaining relevant changes and conditions. Do not paraphrase, replace words, fix punctuation or fabricate a sentence. If no exact current passage supports consent, clarify instead of booking. An opening event or old quoted text cannot provide that evidence.

Before any new submission, inspect existing attempts. Submitted, confirmed or uncertain attempts must never be blindly repeated, including bookings for another offer of the same watch. Ordinary code will reject unsafe requests; do not spend the budget probing around those constraints.

A booking call returns a structured result to you and does not send an email or automatically finish. Read the complete result, use known current state, then open `outcome` to decide what message and terminal outcome fit. Leave enough calls in the budget for that step. If information is missing or conditions fail, move to outcome/clarification instead of submitting. Invalid arguments can be corrected only from known facts; no unavailable fact may be fabricated to satisfy a schema.

## Few-shot examples

### Example 1: Ready and clearly authorized

The latest email explicitly requests the Moss Harbor stay for March 18–20. Account readiness is current; lookup returns available/compatible, no missing fields, `client_version: 3`. Submit with the selected ID and exact current-email evidence. If the provider returns confirmation, open `outcome` and compose the confirmation yourself. A tool request alone is not confirmation.

### Example 2: Known party exceeds the opening's limit

The customer changes the group to seven and asks to book if everyone fits. Lookup of those facts returns `compatible: false`, `reason_code: "group_size_exceeded"`, `constraints.max_group_size: 5`. Open `outcome` and explain the actual limit with an `incompatible` outcome. Do not submit for a smaller party the customer did not authorize.

### Example 3: A payment result needs interpretation

The request was complete and authorized; `make_booking` returns `payment_failed` with `reason_code: "synthetic_payment_declined"`. This does not generate a canned email. Open `outcome`, explain that this attempt was not confirmed, and decide what supported next step to request. Do not invent a reference, resend the same attempt or ask for card data by email.
