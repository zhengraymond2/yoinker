# Tool: contact_user

Queue a customer email on this episode's conversation and end the episode. Use it for questions, missing information, clarification and waiting/stopping explanations. It is the only way to send model-written customer messages.

## Inputs

An object containing exactly `message`: a nonempty string of at most 5000 characters. Application code attaches the correct conversation and recipient; recipient or conversation overrides are not accepted. General text is stripped and rejects invalid Unicode and disallowed control characters.

Ask only for vendor-returned missing fields or a necessary clarification. Use known location/dates and ordinary language. Do not expose internal identifiers, tool names, reason codes or command syntax. Do not imply an email or booking has completed when it has only been queued/requested.

## Outputs

`status: "queued"`, `conversation_id` (string), `reason_code: "message_queued"`. The outgoing message, terminal episode state and tool evidence commit together. Application state becomes `waiting_for_user` for a general question or pause, `waiting_information` when the latest lookup reports missing fields, `incompatible` for an incompatible lookup, or `unavailable` for an unavailable lookup. These labels do not parse the meaning of your email. Follow-ups preserve a known confirmed or uncertain booking state (or `closed_other_offer` when another offer holds the watch booking); they do not reopen submission. Queued is not SMTP acceptance or inbox delivery. The worker delivers separately; do not claim delivery from this result. This call ends the episode. A later customer reply creates a new bounded episode with persisted facts.

## Few-shot examples

### Example 1: Ask for one vendor-required fact

Context: latest lookup for Fern Point, May 3–5 returns `missing_fields: ["arrival_time"]`. The customer's name and phone are already known.

```json
{"tool":"contact_user","arguments":{"message":"What time do you expect to arrive at Fern Point on May 3?"}}
```

Result: `{"status":"queued","conversation_id":"thread-fern","reason_code":"message_queued"}`. Stop. Do not call lookup again while waiting or ask for the already-known phone.

### Example 2: Clarify a conditional request

Context: customer asks to book Maple Bay only if the site is wheelchair accessible; provider facts do not establish accessibility.

```json
{"tool":"contact_user","arguments":{"message":"I can't verify wheelchair accessibility for Maple Bay from the available information. Would you like to wait while you confirm that requirement?"}}
```

Result: `{"status":"queued","conversation_id":"thread-maple","reason_code":"message_queued"}`. Stop without booking. Do not invent accessibility or treat the condition as optional.

### Example 3: Explain an expired opening

Context: lookup reports `available: false`, `reason_code: "offer_expired"` for Birch Shore, November 6–8.

```json
{"tool":"contact_user","arguments":{"message":"The Birch Shore opening for November 6–8 is no longer available. No reservation has been made."}}
```

Result: `{"status":"queued","conversation_id":"thread-birch","reason_code":"message_queued"}`. Stop. Do not imply another opening has been found or that the message has reached the inbox.
